"""Core KS X 6101 HWPX inspection, lossless filling, extraction, and validation engine."""

from __future__ import annotations

import copy
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from .security import (
    SecurityError,
    atomic_write_file,
    parse_xml_safe,
    safe_read_zip_entries,
    validate_path,
)

HWPX_MIMETYPE = b"application/hwp+zip"
HWPX_EXTENSIONS = frozenset({".hwpx"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp"})
MAX_TABLE_ROWS = 5000
_XML10_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
XML_SPACE_ATTR = "{http://www.w3.org/XML/1998/namespace}space"

# Matches {{key}}, {{#items}}, {{/items}} with clean identifier keys
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\-가-힣]+)\s*\}\}")
_ANY_BRACES_RE = re.compile(r"\{\{\s*([#/]?[A-Za-z0-9_.\-가-힣]+)\s*\}\}")
_BLOCK_START_RE = re.compile(r"\{\{\s*#([A-Za-z0-9_.\-가-힣]+)\s*\}\}")
_BLOCK_END_RE = re.compile(r"\{\{\s*/([A-Za-z0-9_.\-가-힣]+)\s*\}\}")

_NON_TEXT_RUN_CHILDREN = frozenset({"tbl", "pic", "ctrl", "equation", "container", "rect", "line", "ellipse"})

_IMAGE_MAGIC: list[tuple[bytes, str, str]] = [
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (b"\xff\xd8\xff", "jpg", "image/jpeg"),
    (b"GIF87a", "gif", "image/gif"),
    (b"GIF89a", "gif", "image/gif"),
    (b"BM", "bmp", "image/bmp"),
]


def _local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _ns_of(tag: Any) -> str:
    if isinstance(tag, str) and tag.startswith("{") and "}" in tag:
        return tag[1 : tag.index("}")]
    return ""


def _direct_children(elem: etree._Element, local_name: str) -> list[etree._Element]:
    return [c for c in elem if isinstance(c.tag, str) and _local(c.tag) == local_name]


def _iter_by_local(elem: etree._Element, local_name: str) -> list[etree._Element]:
    return [e for e in elem.iter() if isinstance(e.tag, str) and _local(e.tag) == local_name]


def _section_names(entries: dict[str, bytes]) -> list[str]:
    names = [
        k
        for k in entries
        if re.fullmatch(r"Contents/section\d+\.xml", k, flags=re.IGNORECASE)
    ]
    def _sort_key(name: str) -> tuple[int, str]:
        m = re.search(r"(\d+)", name)
        return (int(m.group(1)) if m else 0, name)
    return sorted(names, key=_sort_key)


@dataclass
class _TextSegment:
    run: etree._Element
    t_elem: etree._Element
    text: str
    start: int
    end: int


def _collect_paragraph_segments(p_elem: etree._Element) -> list[list[_TextSegment]]:
    """Collect contiguous text-segment groups within direct <hp:run> children of <hp:p>.

    A non-text control (<hp:tbl>, <hp:pic>, <hp:ctrl>, etc.) splits groups so
    we never merge placeholders across embedded controls.
    """
    groups: list[list[_TextSegment]] = []
    current: list[_TextSegment] = []
    offset = 0

    for child in p_elem:
        if not isinstance(child.tag, str):
            continue
        lname = _local(child.tag)
        if lname != "run":
            continue

        # Walk direct children of <hp:run>
        for rchild in child:
            if not isinstance(rchild.tag, str):
                continue
            rlname = _local(rchild.tag)
            if rlname == "t":
                # Check if <hp:t> has nested non-text children (rare, e.g., <hp:tab/>)
                txt = rchild.text or ""
                seg = _TextSegment(
                    run=child,
                    t_elem=rchild,
                    text=txt,
                    start=offset,
                    end=offset + len(txt),
                )
                current.append(seg)
                offset += len(txt)
            elif rlname in _NON_TEXT_RUN_CHILDREN:
                if current:
                    groups.append(current)
                    current = []
                    offset = 0

    if current:
        groups.append(current)
    return groups


def _paragraph_plain_text(p_elem: etree._Element) -> str:
    """Extract concatenated text from direct <hp:run>/<hp:t> of a paragraph."""
    parts: list[str] = []
    for child in p_elem:
        if not isinstance(child.tag, str) or _local(child.tag) != "run":
            continue
        for rchild in child:
            if not isinstance(rchild.tag, str):
                continue
            rl = _local(rchild.tag)
            if rl == "t":
                if rchild.text:
                    parts.append(rchild.text)
                # Include inline children inside <hp:t> like <hp:lineBreak/>, <hp:tab/>
                for sub in rchild:
                    sl = _local(sub.tag)
                    if sl == "lineBreak":
                        parts.append("\n")
                    elif sl == "tab":
                        parts.append("\t")
                    elif sl == "fwSpace":
                        parts.append("\u3000")
                    elif sl == "nbSpace":
                        parts.append("\u00a0")
                    elif sl == "hyphen":
                        parts.append("-")
                    if sub.tail:
                        parts.append(sub.tail)
            elif rl == "lineBreak":
                parts.append("\n")
            elif rl == "tab":
                parts.append("\t")
    return "".join(parts)


def _remove_linesegarray(p_elem: etree._Element) -> None:
    """Remove direct <hp:linesegarray> from a modified <hp:p> so Hangul recalculates layout."""
    for child in list(p_elem):
        if isinstance(child.tag, str) and _local(child.tag) == "linesegarray":
            p_elem.remove(child)


def _sanitize_xml_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _XML10_ILLEGAL_RE.sub("", text)


def _set_t_text_safe(t_elem: etree._Element, text: str) -> None:
    """Set text on <hp:t>, sanitizing XML 1.0 control chars, normalizing CRLF, and preserving whitespace."""
    text = _sanitize_xml_text(text)
    # Clear existing inline children inside <hp:t> only if replacing full text
    for sub in list(t_elem):
        t_elem.remove(sub)

    if "\n" not in text:
        t_elem.text = text
    else:
        ns = _ns_of(t_elem.tag)
        lb_tag = f"{{{ns}}}lineBreak" if ns else "lineBreak"
        lines = text.split("\n")
        t_elem.text = lines[0]
        for line in lines[1:]:
            lb = etree.SubElement(t_elem, lb_tag)
            lb.tail = line

    if text != text.strip() or "  " in text:
        t_elem.set(XML_SPACE_ATTR, "preserve")
    elif XML_SPACE_ATTR in t_elem.attrib:
        del t_elem.attrib[XML_SPACE_ATTR]


def _run_has_non_text_children(run_elem: etree._Element) -> bool:
    for child in run_elem:
        if isinstance(child.tag, str) and _local(child.tag) != "t":
            return True
    return False


def _replace_placeholders_in_paragraph(
    p_elem: etree._Element,
    values: dict[str, Any],
    *,
    strip_markers: set[str] | None = None,
) -> tuple[int, list[str]]:
    """Replace {{key}} placeholders across potentially split <hp:run>/<hp:t> segments.

    Preserves the charPrIDRef of the first <hp:run> in each matched span.
    Returns (replaced_count, unresolved_keys).
    """
    replaced_count = 0
    unresolved: list[str] = []
    modified = False

    groups = _collect_paragraph_segments(p_elem)
    for group in groups:
        if not group:
            continue
        full_text = "".join(seg.text for seg in group)
        if "{{" not in full_text:
            continue

        matches = list(_ANY_BRACES_RE.finditer(full_text))
        if not matches:
            continue

        # Process matches right-to-left so character offsets stay valid
        for m in reversed(matches):
            raw_key = m.group(1)
            span_start, span_end = m.start(), m.end()

            replacement: str | None = None
            if raw_key.startswith("#") or raw_key.startswith("/"):
                marker_name = raw_key[1:]
                if strip_markers and marker_name in strip_markers:
                    replacement = ""
                else:
                    continue
            else:
                if raw_key in values and values[raw_key] is not None:
                    replacement = str(values[raw_key])
                elif raw_key in values and values[raw_key] is None:
                    replacement = ""
                else:
                    if raw_key not in unresolved:
                        unresolved.append(raw_key)
                    continue

            # Find all segments overlapping [span_start, span_end)
            touched: list[int] = []
            for idx, seg in enumerate(group):
                if seg.end > span_start and seg.start < span_end:
                    touched.append(idx)
            if not touched:
                continue

            first_idx = touched[0]
            last_idx = touched[-1]
            first_seg = group[first_idx]
            last_seg = group[last_idx]

            prefix = first_seg.text[: max(0, span_start - first_seg.start)]
            suffix = last_seg.text[max(0, span_end - last_seg.start) :]

            if first_idx == last_idx:
                new_text = prefix + replacement + suffix
                first_seg.text = new_text
                _set_t_text_safe(first_seg.t_elem, new_text)
            else:
                # Put prefix + replacement in the first segment (keeps its charPrIDRef)
                first_new = prefix + replacement
                first_seg.text = first_new
                _set_t_text_safe(first_seg.t_elem, first_new)

                # Clear intermediate segments
                for mid_idx in touched[1:-1]:
                    mid_seg = group[mid_idx]
                    mid_seg.text = ""
                    _set_t_text_safe(mid_seg.t_elem, "")

                # Keep suffix in last segment (keeps its own charPrIDRef if suffix non-empty)
                last_seg.text = suffix
                _set_t_text_safe(last_seg.t_elem, suffix)

            # Recompute offsets for remaining left-hand matches
            cur = 0
            for seg in group:
                seg.start = cur
                seg.end = cur + len(seg.text)
                cur = seg.end

            if not (raw_key.startswith("#") or raw_key.startswith("/")):
                replaced_count += 1
            modified = True

        # Clean up completely emptied subsequent <hp:run> elements that have no non-text children
        if modified:
            seen_runs: set[int] = set()
            for seg in group[1:]:
                run = seg.run
                if id(run) in seen_runs:
                    continue
                seen_runs.add(id(run))
                if _run_has_non_text_children(run):
                    continue
                t_children = _direct_children(run, "t")
                if t_children and all((t.text or "") == "" and len(t) == 0 for t in t_children):
                    parent = run.getparent()
                    if parent is not None:
                        parent.remove(run)

    if modified:
        _remove_linesegarray(p_elem)

    return replaced_count, unresolved


def _find_placeholders_in_element(root: etree._Element) -> tuple[list[str], list[str]]:
    """Find all {{key}} placeholders and {{#marker}} repeating markers inside an XML subtree."""
    placeholders: list[str] = []
    markers: list[str] = []
    seen_p: set[str] = set()
    seen_m: set[str] = set()

    for p in _iter_by_local(root, "p"):
        groups = _collect_paragraph_segments(p)
        for group in groups:
            full_text = "".join(seg.text for seg in group)
            if "{{" not in full_text:
                continue
            for m in _BLOCK_START_RE.finditer(full_text):
                name = m.group(1)
                if name not in seen_m:
                    seen_m.add(name)
                    markers.append(name)
            for m in _PLACEHOLDER_RE.finditer(full_text):
                key = m.group(1)
                if key not in seen_p:
                    seen_p.add(key)
                    placeholders.append(key)

    return placeholders, markers


def _cell_text(tc_elem: etree._Element) -> str:
    texts: list[str] = []
    for p in _iter_by_local(tc_elem, "p"):
        # Avoid descending into nested tables inside a cell
        parent = p.getparent()
        inside_nested_tbl = False
        while parent is not None and parent is not tc_elem:
            if _local(parent.tag) == "tbl":
                inside_nested_tbl = True
                break
            parent = parent.getparent()
        if inside_nested_tbl:
            continue
        t = _paragraph_plain_text(p)
        if t:
            texts.append(t)
    return " ".join(texts).strip()


def _get_cell_addr(tc_elem: etree._Element) -> tuple[int | None, int | None]:
    for child in tc_elem:
        if isinstance(child.tag, str) and _local(child.tag) == "cellAddr":
            try:
                col = int(child.get("colAddr", ""))
                row = int(child.get("rowAddr", ""))
                return col, row
            except ValueError:
                return None, None
    return None, None


def _set_cell_row_addr(tc_elem: etree._Element, new_row: int) -> None:
    for child in tc_elem:
        if isinstance(child.tag, str) and _local(child.tag) == "cellAddr":
            child.set("rowAddr", str(new_row))
            return


def _get_cell_span(tc_elem: etree._Element) -> tuple[int, int]:
    for child in tc_elem:
        if isinstance(child.tag, str) and _local(child.tag) == "cellSpan":
            try:
                col_span = int(child.get("colSpan", "1"))
                row_span = int(child.get("rowSpan", "1"))
                return max(1, col_span), max(1, row_span)
            except ValueError:
                return 1, 1
    return 1, 1


def _set_cell_row_span(tc_elem: etree._Element, new_row_span: int) -> None:
    for child in tc_elem:
        if isinstance(child.tag, str) and _local(child.tag) == "cellSpan":
            child.set("rowSpan", str(new_row_span))
            return


def _get_cell_size(tc_elem: etree._Element) -> tuple[int | None, int | None]:
    for child in tc_elem:
        if isinstance(child.tag, str) and _local(child.tag) == "cellSz":
            try:
                w = int(child.get("width", ""))
                h = int(child.get("height", ""))
                return w, h
            except ValueError:
                return None, None
    return None, None


def _parse_manifest_images(entries: dict[str, bytes]) -> list[dict[str, Any]]:
    images: list[dict[str, Any]] = []
    manifest_by_href: dict[str, dict[str, str]] = {}

    if "Contents/content.hpf" in entries:
        try:
            root = parse_xml_safe(entries["Contents/content.hpf"], "Contents/content.hpf")
            for item in _iter_by_local(root, "item"):
                href = item.get("href", "")
                if href.lower().startswith("bindata/"):
                    manifest_by_href[href] = {
                        "id": item.get("id", ""),
                        "href": href,
                        "media_type": item.get("media-type", ""),
                    }
        except (SecurityError, ValueError):
            pass

    seen_hrefs: set[str] = set()
    for href, meta in manifest_by_href.items():
        seen_hrefs.add(href)
        present = href in entries
        images.append(
            {
                "id": meta["id"],
                "href": href,
                "media_type": meta["media_type"],
                "exists_in_zip": present,
                "size_bytes": len(entries[href]) if present else 0,
            }
        )

    for name, data in sorted(entries.items()):
        if name.lower().startswith("bindata/") and name not in seen_hrefs:
            images.append(
                {
                    "id": Path(name).stem,
                    "href": name,
                    "media_type": "",
                    "exists_in_zip": True,
                    "size_bytes": len(data),
                }
            )

    return images


def inspect_hwpx(file_path: str) -> dict[str, Any]:
    """Inspect a .hwpx template and return placeholders, repeating markers, tables, images, and issues."""
    try:
        path = validate_path(file_path, must_exist=True, allowed_extensions=HWPX_EXTENSIONS)
        infos, entries = safe_read_zip_entries(path)
    except SecurityError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}

    sections = _section_names(entries)
    all_placeholders: list[str] = []
    seen_p: set[str] = set()
    all_markers: list[str] = []
    seen_m: set[str] = set()
    tables_info: list[dict[str, Any]] = []
    has_header = False
    has_footer = False
    structural_issues: list[str] = []

    if not infos or "mimetype" not in entries:
        structural_issues.append("MISSING_MIMETYPE")
    else:
        if infos[0].filename != "mimetype":
            structural_issues.append("INVALID_MIMETYPE_ORDER")
        m_info = next((i for i in infos if i.filename == "mimetype"), None)
        if m_info and m_info.compress_type != zipfile.ZIP_STORED:
            structural_issues.append("INVALID_MIMETYPE_COMPRESSION")
        if entries.get("mimetype") != HWPX_MIMETYPE:
            structural_issues.append("INVALID_MIMETYPE_CONTENT")

    for req in ("META-INF/container.xml", "Contents/content.hpf", "Contents/header.xml"):
        if req not in entries:
            structural_issues.append(f"MISSING_REQUIRED_PART:{req}")
    if not sections:
        structural_issues.append("MISSING_REQUIRED_PART:Contents/section*.xml")

    tbl_global_idx = 0
    for sec_name in sections:
        try:
            root = parse_xml_safe(entries[sec_name], sec_name)
        except (SecurityError, ValueError) as exc:
            return {"ok": False, "error": "PARSE_ERROR", "message": str(exc)}

        if _iter_by_local(root, "header"):
            has_header = True
        if _iter_by_local(root, "footer"):
            has_footer = True

        p_list, m_list = _find_placeholders_in_element(root)
        for key in p_list:
            if key not in seen_p:
                seen_p.add(key)
                all_placeholders.append(key)
        for mk in m_list:
            if mk not in seen_m:
                seen_m.add(mk)
                all_markers.append(mk)

        # Inspect tables
        for tbl in _iter_by_local(root, "tbl"):
            trs = _direct_children(tbl, "tr")
            row_cnt_attr = tbl.get("rowCnt")
            col_cnt_attr = tbl.get("colCnt")
            header_preview: list[str] = []
            if trs:
                header_preview = [_cell_text(tc) for tc in _direct_children(trs[0], "tc")]

            tbl_placeholders: list[str] = []
            tbl_marker: str | None = None
            template_row_idx: int | None = None
            has_merged = False

            for r_idx, tr in enumerate(trs):
                tcs = _direct_children(tr, "tc")
                for tc in tcs:
                    cs, rs = _get_cell_span(tc)
                    if cs > 1 or rs > 1:
                        has_merged = True
                row_p, row_m = _find_placeholders_in_element(tr)
                if row_m and tbl_marker is None:
                    tbl_marker = row_m[0]
                    template_row_idx = r_idx
                if row_p:
                    for k in row_p:
                        if k not in tbl_placeholders:
                            tbl_placeholders.append(k)
                    if template_row_idx is None:
                        template_row_idx = r_idx

            if row_cnt_attr is not None:
                try:
                    if int(row_cnt_attr) != len(trs):
                        structural_issues.append(
                            f"TABLE_ROWCNT_MISMATCH:{sec_name}:table[{tbl_global_idx}]"
                        )
                except ValueError:
                    structural_issues.append(
                        f"TABLE_ROWCNT_MISMATCH:{sec_name}:table[{tbl_global_idx}]"
                    )

            tables_info.append(
                {
                    "index": tbl_global_idx,
                    "section": sec_name,
                    "rows": len(trs),
                    "cols": int(col_cnt_attr) if (col_cnt_attr and col_cnt_attr.isdigit()) else len(header_preview),
                    "header_preview": header_preview,
                    "placeholder_keys": tbl_placeholders,
                    "marker": tbl_marker,
                    "template_row_index": template_row_idx,
                    "has_merged_cells": has_merged,
                }
            )
            tbl_global_idx += 1

    images = _parse_manifest_images(entries)

    return {
        "ok": True,
        "file_path": str(path),
        "section_count": len(sections),
        "sections": sections,
        "has_header": has_header,
        "has_footer": has_footer,
        "placeholders": all_placeholders,
        "repeating_markers": all_markers,
        "tables": tables_info,
        "images": images,
        "structural_issues": structural_issues,
    }


def _clone_and_fill_table_rows(
    tbl: etree._Element,
    template_row_idx: int,
    rows_data: list[dict[str, Any]],
    *,
    marker_name: str | None = None,
) -> tuple[int, list[str]]:
    """Clone a template <hp:tr> in a table, fill each row, and recalculate rowCnt/cellAddr/rowSpan."""
    if len(rows_data) > MAX_TABLE_ROWS:
        raise ValueError(f"TABLE_ROWS_LIMIT: {len(rows_data)} rows exceeds MAX_TABLE_ROWS ({MAX_TABLE_ROWS}).")
    trs = _direct_children(tbl, "tr")
    if template_row_idx < 0 or template_row_idx >= len(trs):
        raise ValueError(f"Template row index {template_row_idx} out of range (rows={len(trs)}).")

    template_tr = trs[template_row_idx]

    # Guard: check if template row itself starts a vertical merge (rowSpan > 1)
    for tc in _direct_children(template_tr, "tc"):
        _, rs = _get_cell_span(tc)
        if rs > 1:
            raise ValueError(
                f"VERTICAL_MERGE_BROKEN: Template row {template_row_idx} starts a vertical merge (rowSpan={rs})."
            )

    delta = len(rows_data) - 1  # number of added rows (can be -1 if rows_data is empty)

    # Adjust any span-through cells from rows ABOVE template_row_idx
    if delta != 0:
        for r_idx in range(template_row_idx):
            for tc in _direct_children(trs[r_idx], "tc"):
                _, rs = _get_cell_span(tc)
                if rs > 1 and (r_idx + rs) > template_row_idx:
                    new_rs = rs + delta
                    if new_rs < 1:
                        raise ValueError("VERTICAL_MERGE_BROKEN: Cannot shrink rowSpan below 1.")
                    _set_cell_row_span(tc, new_rs)

    insert_pos = list(tbl).index(template_tr)
    tbl.remove(template_tr)

    replaced_total = 0
    unresolved_all: list[str] = []
    strip_set = {marker_name} if marker_name else set()

    for i, row_vals in enumerate(rows_data):
        cloned = copy.deepcopy(template_tr)
        target_row_idx = template_row_idx + i
        for tc in _direct_children(cloned, "tc"):
            _set_cell_row_addr(tc, target_row_idx)
            for p in _iter_by_local(tc, "p"):
                # Avoid nested tables
                parent = p.getparent()
                in_nested = False
                while parent is not None and parent is not tc:
                    if _local(parent.tag) == "tbl":
                        in_nested = True
                        break
                    parent = parent.getparent()
                if in_nested:
                    continue
                cnt, unres = _replace_placeholders_in_paragraph(
                    p,
                    row_vals,
                    strip_markers=strip_set,
                )
                replaced_total += cnt
                for u in unres:
                    if u not in unresolved_all:
                        unresolved_all.append(u)
                # Always drop stale linesegarray in cloned rows
                _remove_linesegarray(p)

        tbl.insert(insert_pos + i, cloned)

    # Shift rowAddr on all subsequent original rows
    if delta != 0:
        updated_trs = _direct_children(tbl, "tr")
        for r_idx in range(template_row_idx + len(rows_data), len(updated_trs)):
            for tc in _direct_children(updated_trs[r_idx], "tc"):
                _set_cell_row_addr(tc, r_idx)

    # Recalculate rowCnt attribute on <hp:tbl>
    final_trs = _direct_children(tbl, "tr")
    tbl.set("rowCnt", str(len(final_trs)))

    return replaced_total, unresolved_all


def _detect_image_format(data: bytes) -> tuple[str, str] | None:
    for sig, ext, mime in _IMAGE_MAGIC:
        if data.startswith(sig):
            return ext, mime
    return None


def _replace_images(
    entries: dict[str, bytes],
    images: dict[str, str],
) -> list[dict[str, Any]]:
    """Replace BinData images by manifest ID or href, updating content.hpf if extension/MIME changes."""
    replaced: list[dict[str, Any]] = []
    hpf_root: etree._Element | None = None
    hpf_modified = False

    if "Contents/content.hpf" in entries:
        hpf_root = parse_xml_safe(entries["Contents/content.hpf"], "Contents/content.hpf")

    for target_key, img_path_str in images.items():
        img_path = validate_path(img_path_str, must_exist=True, allowed_extensions=IMAGE_EXTENSIONS)
        img_bytes = img_path.read_bytes()
        fmt = _detect_image_format(img_bytes)
        if fmt is None:
            raise ValueError(
                f"UNSUPPORTED_IMAGE_FORMAT: '{img_path.name}' is not a valid PNG/JPEG/GIF/BMP image."
            )
        new_ext, new_mime = fmt

        # Locate target in manifest or BinData entries
        matched_item: etree._Element | None = None
        old_href: str | None = None
        item_id = target_key

        if hpf_root is not None:
            for item in _iter_by_local(hpf_root, "item"):
                iid = item.get("id", "")
                href = item.get("href", "")
                if target_key == iid or target_key == href or target_key == Path(href).name:
                    matched_item = item
                    old_href = href
                    item_id = iid or Path(href).stem
                    break

        if old_href is None:
            # Fallback: search entries directly
            for k in entries:
                if k.lower().startswith("bindata/") and (
                    k == target_key or Path(k).stem == target_key or Path(k).name == target_key
                ):
                    old_href = k
                    item_id = Path(k).stem
                    break

        if old_href is None:
            raise ValueError(f"MISSING_BINDATA: Image slot '{target_key}' not found in template.")

        old_ext = Path(old_href).suffix.lstrip(".").lower()
        if old_ext == new_ext:
            new_href = old_href
        else:
            parent_dir = str(Path(old_href).parent).replace("\\", "/")
            new_href = f"{parent_dir}/{Path(old_href).stem}.{new_ext}"
            if old_href in entries:
                del entries[old_href]

        entries[new_href] = img_bytes

        if matched_item is not None:
            matched_item.set("href", new_href)
            matched_item.set("media-type", new_mime)
            hpf_modified = True

        replaced.append(
            {
                "id": item_id,
                "old_href": old_href,
                "new_href": new_href,
                "media_type": new_mime,
                "size_bytes": len(img_bytes),
            }
        )

    if hpf_modified and hpf_root is not None:
        entries["Contents/content.hpf"] = etree.tostring(
            hpf_root,
            xml_declaration=True,
            encoding="UTF-8",
            standalone=True,
        )

    return replaced


def _write_hwpx_zip(
    dest_path: Path,
    ordered_names: list[str],
    entries: dict[str, bytes],
) -> None:
    """Write a KS X 6101 compliant ZIP: mimetype first & ZIP_STORED, rest ZIP_DEFLATED."""
    with zipfile.ZipFile(dest_path, "w") as zf:
        # 1. mimetype MUST be entry 0, uncompressed (ZIP_STORED)
        zi = zipfile.ZipInfo("mimetype")
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, HWPX_MIMETYPE)

        written: set[str] = {"mimetype"}
        # Preserve original entry order for existing parts
        for name in ordered_names:
            if name in written or name not in entries:
                continue
            zf.writestr(name, entries[name], compress_type=zipfile.ZIP_DEFLATED)
            written.add(name)

        # Write any newly added entries (e.g., renamed BinData extension)
        for name in sorted(entries.keys()):
            if name in written:
                continue
            zf.writestr(name, entries[name], compress_type=zipfile.ZIP_DEFLATED)
            written.add(name)


def fill_hwpx(
    template_path: str,
    output_path: str,
    values: dict[str, Any] | None = None,
    tables: dict[str, list[dict[str, Any]]] | list[dict[str, Any]] | None = None,
    images: dict[str, str] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Losslessly fill placeholders, clone dynamic table rows, and optionally replace BinData images."""
    values = values or {}
    try:
        tpl_path = validate_path(template_path, must_exist=True, allowed_extensions=HWPX_EXTENSIONS)
        out_path = validate_path(output_path, must_exist=False, is_output=True, allowed_extensions=HWPX_EXTENSIONS)
        if tpl_path.resolve() == out_path.resolve():
            return {
                "ok": False,
                "error": "OVERWRITE_TEMPLATE_FORBIDDEN",
                "message": "output_path must be different from template_path to preserve the source template.",
            }
        infos, entries = safe_read_zip_entries(tpl_path)
    except SecurityError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}

    ordered_names = [info.filename for info in infos if not info.is_dir()]
    sections = _section_names(entries)
    if not sections:
        return {
            "ok": False,
            "error": "MISSING_REQUIRED_PART",
            "message": "No Contents/section*.xml found in template.",
        }

    # Normalize table specs into lookup structures
    table_by_marker: dict[str, list[dict[str, Any]]] = {}
    table_by_index: dict[int, list[dict[str, Any]]] = {}
    if isinstance(tables, dict):
        for k, rows in tables.items():
            if isinstance(k, str) and k.isdigit():
                table_by_index[int(k)] = rows
            else:
                table_by_marker[str(k)] = rows
    elif isinstance(tables, list):
        for spec in tables:
            if not isinstance(spec, dict):
                continue
            rows = spec.get("rows", [])
            if "table_index" in spec:
                table_by_index[int(spec["table_index"])] = rows
            elif "marker" in spec:
                table_by_marker[str(spec["marker"])] = rows

    replaced_placeholders = 0
    cloned_tables: list[dict[str, Any]] = []
    tbl_global_idx = 0

    try:
        for sec_name in sections:
            root = parse_xml_safe(entries[sec_name], sec_name)

            # Step 1: Pre-collect table clone targets before DOM mutation (safe for nested tables)
            pending_clones: list[tuple[int, etree._Element, int, list[dict[str, Any]], str | None]] = []
            for tbl in list(_iter_by_local(root, "tbl")):
                trs = _direct_children(tbl, "tr")
                matched_rows: list[dict[str, Any]] | None = None
                matched_marker: str | None = None
                template_row_idx: int | None = None

                # Check by table index first
                if tbl_global_idx in table_by_index:
                    matched_rows = table_by_index[tbl_global_idx]
                    # Find first row with marker or placeholders
                    for r_idx, tr in enumerate(trs):
                        rp, rm = _find_placeholders_in_element(tr)
                        if rm:
                            matched_marker = rm[0]
                            template_row_idx = r_idx
                            break
                        if rp and template_row_idx is None:
                            template_row_idx = r_idx
                else:
                    # Check by repeating marker {{#name}}
                    for r_idx, tr in enumerate(trs):
                        _, rm = _find_placeholders_in_element(tr)
                        for mk in rm:
                            if mk in table_by_marker:
                                matched_rows = table_by_marker[mk]
                                matched_marker = mk
                                template_row_idx = r_idx
                                break
                        if matched_rows is not None:
                            break

                    # Fallback: match by placeholder key overlap if marker not embedded
                    if matched_rows is None and table_by_marker:
                        for mk, rows in table_by_marker.items():
                            if not rows or not isinstance(rows[0], dict):
                                continue
                            row_keys = set(rows[0].keys())
                            for r_idx, tr in enumerate(trs):
                                rp, _ = _find_placeholders_in_element(tr)
                                if rp and (set(rp) & row_keys):
                                    matched_rows = rows
                                    matched_marker = mk
                                    template_row_idx = r_idx
                                    break
                            if matched_rows is not None:
                                break

                if matched_rows is not None and template_row_idx is not None:
                    pending_clones.append((tbl_global_idx, tbl, template_row_idx, matched_rows, matched_marker))

                tbl_global_idx += 1

            for t_idx_cur, tbl_elem, tpl_r_idx, m_rows, m_marker in pending_clones:
                cnt, _ = _clone_and_fill_table_rows(
                    tbl_elem,
                    tpl_r_idx,
                    m_rows,
                    marker_name=m_marker,
                )
                replaced_placeholders += cnt
                cloned_tables.append(
                    {
                        "table_index": t_idx_cur,
                        "section": sec_name,
                        "marker": m_marker,
                        "rows_written": len(m_rows),
                        "final_row_count": len(_direct_children(tbl_elem, "tr")),
                    }
                )

            # Step 2: Replace remaining placeholders across body, headers, footers, and tables
            for p in _iter_by_local(root, "p"):
                cnt, _ = _replace_placeholders_in_paragraph(p, values)
                replaced_placeholders += cnt

            entries[sec_name] = etree.tostring(
                root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone=True,
            )

        # Step 3: Optional BinData image replacements
        replaced_images: list[dict[str, Any]] = []
        if images:
            replaced_images = _replace_images(entries, images)

    except (SecurityError, ValueError) as exc:
        code = exc.code if isinstance(exc, SecurityError) else "FILL_ERROR"
        msg = exc.message if isinstance(exc, SecurityError) else str(exc)
        return {"ok": False, "error": code, "message": msg}

    # Step 4: Scan output XMLs for any unresolved placeholders
    unresolved: list[str] = []
    seen_u: set[str] = set()
    for sec_name in sections:
        root = parse_xml_safe(entries[sec_name], sec_name)
        rem_p, rem_m = _find_placeholders_in_element(root)
        for k in rem_p:
            if k not in seen_u:
                seen_u.add(k)
                unresolved.append(k)
        for mk in rem_m:
            tag = f"#{mk}"
            if tag not in seen_u:
                seen_u.add(tag)
                unresolved.append(tag)

    if strict and unresolved:
        return {
            "ok": False,
            "error": "UNRESOLVED_PLACEHOLDERS",
            "message": f"Strict mode failed: {len(unresolved)} unresolved placeholder(s) remain.",
            "unresolved_placeholders": unresolved,
        }

    # Step 5: Atomic KS X 6101 ZIP write
    try:
        atomic_write_file(
            out_path,
            lambda tmp: _write_hwpx_zip(tmp, ordered_names, entries),
        )
    except OSError as exc:
        return {"ok": False, "error": "WRITE_ERROR", "message": str(exc)}

    return {
        "ok": True,
        "template_path": str(tpl_path),
        "output_path": str(out_path),
        "replaced_count": replaced_placeholders,
        "tables_filled": cloned_tables,
        "images_replaced": replaced_images,
        "unresolved_placeholders": unresolved,
    }


def _table_to_2d(tbl: etree._Element) -> list[list[str]]:
    rows_out: list[list[str]] = []
    for tr in _direct_children(tbl, "tr"):
        row_cells = [_cell_text(tc) for tc in _direct_children(tr, "tc")]
        rows_out.append(row_cells)
    return rows_out


def _table_to_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    max_cols = max(len(r) for r in rows)
    if max_cols == 0:
        return ""

    def _esc(cell: str) -> str:
        return cell.replace("|", "\\|").replace("\n", " ")

    norm = [r + [""] * (max_cols - len(r)) for r in rows]
    lines = [
        "| " + " | ".join(_esc(c) for c in norm[0]) + " |",
        "| " + " | ".join("---" for _ in range(max_cols)) + " |",
    ]
    for r in norm[1:]:
        lines.append("| " + " | ".join(_esc(c) for c in r) + " |")
    return "\n".join(lines)


def extract_text_hwpx(
    file_path: str,
    output_format: str = "markdown",
    include_tables: bool = True,
) -> dict[str, Any]:
    """Deterministically extract headers, paragraphs, tables, and footers from a .hwpx file."""
    fmt = output_format.lower().strip()
    if fmt not in ("markdown", "json"):
        return {
            "ok": False,
            "error": "INVALID_FORMAT",
            "message": f"format must be 'markdown' or 'json', got '{output_format}'.",
        }

    try:
        path = validate_path(file_path, must_exist=True, allowed_extensions=HWPX_EXTENSIONS)
        _, entries = safe_read_zip_entries(path)
    except SecurityError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}

    sections = _section_names(entries)
    if not sections:
        return {
            "ok": False,
            "error": "MISSING_REQUIRED_PART",
            "message": "No Contents/section*.xml found.",
        }

    sections_data: list[dict[str, Any]] = []
    md_blocks: list[str] = []

    for s_idx, sec_name in enumerate(sections):
        try:
            root = parse_xml_safe(entries[sec_name], sec_name)
        except (SecurityError, ValueError) as exc:
            return {"ok": False, "error": "PARSE_ERROR", "message": str(exc)}

        headers: list[str] = []
        footers: list[str] = []
        paragraphs: list[str] = []
        tables_2d: list[list[list[str]]] = []

        for hdr in _iter_by_local(root, "header"):
            for p in _iter_by_local(hdr, "p"):
                t = _paragraph_plain_text(p).strip()
                if t:
                    headers.append(t)

        for ftr in _iter_by_local(root, "footer"):
            for p in _iter_by_local(ftr, "p"):
                t = _paragraph_plain_text(p).strip()
                if t:
                    footers.append(t)

        if len(sections) > 1:
            md_blocks.append(f"## Section {s_idx + 1}")

        if headers:
            md_blocks.append("> [Header] " + " / ".join(headers))

        # Walk top-level paragraphs of section
        for p in _direct_children(root, "p"):
            txt = _paragraph_plain_text(p).strip()
            if txt:
                paragraphs.append(txt)
                md_blocks.append(txt)

            # Extract direct tables hosted inside this paragraph's runs
            if include_tables:
                for run in _direct_children(p, "run"):
                    for tbl in _direct_children(run, "tbl"):
                        grid = _table_to_2d(tbl)
                        tables_2d.append(grid)
                        md_tbl = _table_to_markdown(grid)
                        if md_tbl:
                            md_blocks.append(md_tbl)

        if footers:
            md_blocks.append("> [Footer] " + " / ".join(footers))

        sections_data.append(
            {
                "section": sec_name,
                "headers": headers,
                "paragraphs": paragraphs,
                "tables": tables_2d if include_tables else [],
                "footers": footers,
            }
        )

    result: dict[str, Any] = {
        "ok": True,
        "file_path": str(path),
        "format": fmt,
        "section_count": len(sections),
    }
    if fmt == "markdown":
        result["content"] = "\n\n".join(md_blocks)
    else:
        result["sections"] = sections_data
    return result


def _estimate_visual_width_units(text: str) -> float:
    """Estimate approximate visual width in HWPUNIT (10pt font: ~1000 HWPUNIT/CJK, ~550/ASCII)."""
    width = 0.0
    for ch in text:
        if ord(ch) > 127:
            width += 1000.0
        else:
            width += 550.0
    return width


def validate_hwpx(file_path: str) -> dict[str, Any]:
    """Run KS X 6101 structural and quality validation gate with actionable fix_hint items."""
    issues: list[dict[str, Any]] = []

    def add_issue(
        code: str,
        severity: str,
        location: str,
        message: str,
        fix_hint: str,
    ) -> None:
        issues.append(
            {
                "code": code,
                "severity": severity,
                "location": location,
                "message": message,
                "fix_hint": fix_hint,
            }
        )

    try:
        path = validate_path(file_path, must_exist=True, allowed_extensions=HWPX_EXTENSIONS)
        infos, entries = safe_read_zip_entries(path)
    except SecurityError as exc:
        add_issue(
            exc.code,
            "error",
            str(file_path),
            exc.message,
            "Provide a valid, non-symlink local .hwpx path within HWPX_ALLOWED_DIRS (<=50MB, no zip-bomb).",
        )
        return {
            "ok": True,
            "file_path": str(file_path),
            "gate_passed": False,
            "error_count": 1,
            "warning_count": 0,
            "issues": issues,
        }

    # 1. mimetype checks (entry 0, ZIP_STORED, exact content)
    if not infos or "mimetype" not in entries:
        add_issue(
            "MISSING_MIMETYPE",
            "error",
            "archive",
            "Missing required 'mimetype' entry.",
            "Repack the .hwpx using hwpx_fill so 'mimetype' is written first with ZIP_STORED.",
        )
    else:
        if infos[0].filename != "mimetype":
            add_issue(
                "INVALID_MIMETYPE_ORDER",
                "error",
                "mimetype",
                f"'mimetype' must be the first ZIP entry (index 0), but found '{infos[0].filename}'.",
                "Repack the .hwpx archive with 'mimetype' written as entry 0.",
            )
        mime_info = next((i for i in infos if i.filename == "mimetype"), None)
        if mime_info and mime_info.compress_type != zipfile.ZIP_STORED:
            add_issue(
                "INVALID_MIMETYPE_COMPRESSION",
                "error",
                "mimetype",
                f"'mimetype' must use ZIP_STORED (0), but found compress_type={mime_info.compress_type}.",
                "Write 'mimetype' with zipfile.ZIP_STORED (no compression) per KS X 6101.",
            )
        if entries.get("mimetype") != HWPX_MIMETYPE:
            add_issue(
                "INVALID_MIMETYPE_CONTENT",
                "error",
                "mimetype",
                f"'mimetype' content must be 'application/hwp+zip', got {entries.get('mimetype')!r}.",
                "Set 'mimetype' exact bytes to b'application/hwp+zip' with no trailing newline.",
            )

    # 2. Required parts existence
    required_parts = [
        "META-INF/container.xml",
        "Contents/content.hpf",
        "Contents/header.xml",
    ]
    for req in required_parts:
        if req not in entries:
            add_issue(
                "MISSING_REQUIRED_PART",
                "error",
                req,
                f"Required KS X 6101 part '{req}' is missing.",
                f"Restore '{req}' from the original valid .hwpx template.",
            )

    sections = _section_names(entries)
    if not sections:
        add_issue(
            "MISSING_REQUIRED_PART",
            "error",
            "Contents/section*.xml",
            "No Contents/section*.xml found in archive.",
            "Ensure at least Contents/section0.xml exists in the .hwpx archive.",
        )

    # 3. XML well-formedness & XXE check across all XML/HPF parts
    parsed_xml: dict[str, etree._Element] = {}
    for name, data in entries.items():
        if name.lower().endswith((".xml", ".hpf")):
            try:
                parsed_xml[name] = parse_xml_safe(data, name)
            except SecurityError as exc:
                add_issue(
                    exc.code,
                    "error",
                    name,
                    exc.message,
                    "Remove DOCTYPE/ENTITY declarations from XML parts.",
                )
            except ValueError as exc:
                add_issue(
                    "XML_MALFORMED",
                    "error",
                    name,
                    str(exc),
                    "Regenerate the file from a valid template via hwpx_fill so all XML entities are properly escaped.",
                )

    # 4. Manifest BinData references check
    manifest_ids: dict[str, str] = {}
    if "Contents/content.hpf" in parsed_xml:
        hpf_root = parsed_xml["Contents/content.hpf"]
        for item in _iter_by_local(hpf_root, "item"):
            iid = item.get("id", "")
            href = item.get("href", "")
            if href.lower().startswith("bindata/"):
                manifest_ids[iid] = href
                if href not in entries:
                    add_issue(
                        "MISSING_BINDATA",
                        "error",
                        f"Contents/content.hpf:{iid}",
                        f"Manifest references '{href}' which is missing from the ZIP archive.",
                        f"Include '{href}' in the archive or replace image '{iid}' via hwpx_fill(images=...).",
                    )

    # 5. Per-section semantic, table, BinData reference, and overflow checks
    for sec_name in sections:
        root = parsed_xml.get(sec_name)
        if root is None:
            continue

        # 5a. Unresolved placeholders (including split runs)
        rem_p, rem_m = _find_placeholders_in_element(root)
        for key in rem_p:
            add_issue(
                "UNRESOLVED_PLACEHOLDER",
                "error",
                sec_name,
                f"Unresolved placeholder '{{{{{key}}}}}' remains in {sec_name}.",
                f"Pass '{key}' in hwpx_fill(values=...) (use '' if intentionally blank).",
            )
        for mk in rem_m:
            add_issue(
                "UNRESOLVED_PLACEHOLDER",
                "error",
                sec_name,
                f"Unresolved repeating block marker '{{{{#{mk}}}}}' remains in {sec_name}.",
                f"Pass '{mk}' rows in hwpx_fill(tables={{'{mk}': [...]}}).",
            )

        # 5b. Binary image references in section XML
        for img_elem in _iter_by_local(root, "img"):
            ref_id = img_elem.get("binaryItemIDRef")
            if ref_id:
                href = manifest_ids.get(ref_id)
                if not href or href not in entries:
                    add_issue(
                        "MISSING_BINDATA",
                        "error",
                        f"{sec_name}:img[{ref_id}]",
                        f"Image reference binaryItemIDRef='{ref_id}' has no matching file in BinData/.",
                        f"Verify '{ref_id}' exists in Contents/content.hpf and BinData/.",
                    )

        # 5c. Table integrity: rowCnt vs direct <hp:tr>, cellAddr/@rowAddr, cell_overflow_risk
        for t_idx, tbl in enumerate(_iter_by_local(root, "tbl")):
            trs = _direct_children(tbl, "tr")
            row_cnt_attr = tbl.get("rowCnt")
            if row_cnt_attr is not None:
                try:
                    declared = int(row_cnt_attr)
                    if declared != len(trs):
                        add_issue(
                            "TABLE_ROWCNT_MISMATCH",
                            "error",
                            f"{sec_name}:table[{t_idx}]",
                            f"Table rowCnt='{declared}' does not match actual <hp:tr> count ({len(trs)}).",
                            "Regenerate the table with hwpx_fill so rowCnt is automatically recalculated.",
                        )
                except ValueError:
                    add_issue(
                        "TABLE_ROWCNT_MISMATCH",
                        "error",
                        f"{sec_name}:table[{t_idx}]",
                        f"Table rowCnt='{row_cnt_attr}' is not a valid integer.",
                        "Set <hp:tbl rowCnt> to match the exact number of direct <hp:tr> elements.",
                    )

            for r_idx, tr in enumerate(trs):
                for c_idx, tc in enumerate(_direct_children(tr, "tc")):
                    col_addr, row_addr = _get_cell_addr(tc)
                    if row_addr is not None and row_addr != r_idx:
                        add_issue(
                            "CELL_ADDR_MISMATCH",
                            "error",
                            f"{sec_name}:table[{t_idx}]:row[{r_idx}]:cell[{c_idx}]",
                            f"Cell rowAddr={row_addr} does not match actual row index {r_idx}.",
                            "Regenerate the table with hwpx_fill so <hp:cellAddr rowAddr> is shifted accurately.",
                        )
                    if col_addr is not None and col_addr < 0:
                        add_issue(
                            "CELL_ADDR_MISMATCH",
                            "error",
                            f"{sec_name}:table[{t_idx}]:row[{r_idx}]:cell[{c_idx}]",
                            f"Cell colAddr={col_addr} is negative.",
                            "Ensure all <hp:cellAddr colAddr> values are >= 0.",
                        )

                    # Cell overflow risk heuristic (warning only)
                    cell_w, cell_h = _get_cell_size(tc)
                    if cell_w and cell_w > 0:
                        text = _cell_text(tc)
                        if text:
                            est_w = _estimate_visual_width_units(text)
                            usable_w = max(cell_w * 0.85, 1000.0)
                            est_lines = est_w / usable_w
                            # Check against fixed height if provided, or excessive wrapping (> 4 lines in narrow cell)
                            if cell_h and cell_h > 0:
                                max_lines = max(1.0, (cell_h * 0.85) / 1400.0)
                                if est_lines > max_lines * 2.0 and len(text) >= 20:
                                    add_issue(
                                        "CELL_OVERFLOW_RISK",
                                        "warning",
                                        f"{sec_name}:table[{t_idx}]:row[{r_idx}]:cell[{c_idx}]",
                                        f"Text ({len(text)} chars, ~{est_lines:.1f} lines) may overflow fixed cell ({cell_w}x{cell_h} HWPUNIT).",
                                        "Shorten the text, insert line breaks, or widen/auto-expand the table cell in the template.",
                                    )
                            elif est_lines > 5.0 and len(text) >= 30:
                                add_issue(
                                    "CELL_OVERFLOW_RISK",
                                    "warning",
                                    f"{sec_name}:table[{t_idx}]:row[{r_idx}]:cell[{c_idx}]",
                                    f"Long text ({len(text)} chars) in narrow cell (width={cell_w} HWPUNIT) may wrap excessively.",
                                    "Consider shortening the value or widening the column.",
                                )

    error_count = sum(1 for i in issues if i["severity"] == "error")
    warning_count = sum(1 for i in issues if i["severity"] == "warning")

    return {
        "ok": True,
        "file_path": str(path),
        "gate_passed": error_count == 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "issues": issues,
    }


def check_credits() -> dict[str, Any]:
    """Return local free-mode status and upcoming hosted batch/PDF conversion info."""
    return {
        "ok": True,
        "mode": "local_free",
        "credits_remaining": "unlimited",
        "local_features": [
            "hwpx_inspect",
            "hwpx_fill",
            "hwpx_extract_text",
            "hwpx_validate",
            "hwpx_xref_excel",
            "hwpx_submission_audit",
            "hwpx_batch_fill",
        ],
        "hosted_addons_roadmap": {
            "status": "coming_soon",
            "planned_features": [
                "Batch HWPX generation API (1,000+ documents)",
                "High-fidelity HWPX -> PDF / PNG visual rendering",
                "Legacy binary .hwp -> .hwpx conversion",
            ],
        },
        "note": "Running in local open-source mode at $0 cost. No API key required.",
    }
