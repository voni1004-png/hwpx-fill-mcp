"""hwpx-fill-mcp v0.2.0 pre-submission tools.

- hwpx_xref_excel: cross-check quantities, unit prices and amounts in HWPX tables
  and labelled body totals against an XLSX/CSV statement, with optional sync into
  a NEW .hwpx copy.
- hwpx_submission_audit: KS X 6101 checks + table arithmetic + unreplaced fields +
  broken images + Korean personal-information detection, with an optional masked
  copy.
- hwpx_batch_fill: generate one .hwpx per CSV/XLSX row from a {{placeholder}}
  template.

Inputs are never modified; every output is a new file.
"""

from __future__ import annotations

import csv
import secrets
import string as _string
import datetime as _dt
import hashlib
import io
import os
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from lxml import etree

from . import engine as E
from . import pii as PII
from .security import (
    SecurityError,
    atomic_write_file,
    parse_xml_safe,
    safe_read_zip_entries,
    validate_path,
)

SCHEMA_VERSION = "1.0"
DATA_EXTENSIONS = frozenset({".xlsx", ".xlsm", ".csv"})
MAX_DATA_ROWS = 5000
MAX_BATCH_DOCS = 2000

_NEXT_ERR = {
    "FILE_NOT_FOUND": "Check that the path exists and is spelled correctly, then retry.",
    "INVALID_EXTENSION": "Pass a local file with a supported extension (.hwpx, .xlsx, .csv).",
    "INVALID_HWPX": "The .hwpx could not be read as a KS X 6101 ZIP package; re-save it from Hancom Office as .hwpx.",
    "INVALID_XLSX": "The spreadsheet could not be read; re-save it as .xlsx or export it as .csv.",
    "INVALID_CSV": "The CSV could not be decoded; save it as UTF-8 or CP949.",
    "OUTPUT_EXISTS": "Choose another output path, or pass overwrite=true to replace the previous output (inputs are never overwritten).",
    "WOULD_OVERWRITE_SOURCE": "Choose an output path different from every input file.",
    "OUTPUT_REQUIRED": "Pass output_path (sync), masked_output_path, or output_dir for the new file(s).",
    "INVALID_ARGUMENT": "Fix the argument named in the message and retry.",
    "NO_STATEMENT_TABLE": "No table with 수량/단가/금액 style headers was found in the spreadsheet; pass sheet_name or check the header row.",
    "NO_HWPX_TABLE": "No table with 수량/단가/금액 style headers was found in the HWPX; check the document or header names.",
    "KEY_COLUMN_NOT_FOUND": "Pass key_column with a column header that exists in the data (for example a parcel id).",
    "PATH_OUTSIDE_ALLOWED_DIRS": "Use a path inside HWPX_ALLOWED_DIRS or extend that allow-list.",
    "OPENPYXL_MISSING": "Install openpyxl (a dependency of hwpx-fill-mcp) or pass a .csv statement.",
}


class ToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _finish(res: dict[str, Any], ok_step: str) -> dict[str, Any]:
    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    out.update(res)
    if res.get("ok"):
        out.setdefault("next_step", ok_step)
    else:
        err = res.get("error")
        code = err.get("code") if isinstance(err, dict) else err
        out["error_code"] = code or "ERROR"
        out.setdefault("next_step", _NEXT_ERR.get(code or "", "Check the error code and message, fix the input, then retry."))
    return out


def _err(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _guard(fn):
    def wrapper(*a: Any, **kw: Any) -> dict[str, Any]:
        try:
            return fn(*a, **kw)
        except ToolError as exc:
            return _finish(_err(exc.code, exc.message), "")
        except SecurityError as exc:
            return _finish(_err(exc.code, exc.message), "")
        except Exception as exc:  # never leak tracebacks
            return _finish(_err("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}"), "")
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _input(path: Any, exts: frozenset[str]) -> Path:
    if not isinstance(path, (str, os.PathLike)) or not str(path).strip():
        raise ToolError("INVALID_ARGUMENT", "A file path string is required.")
    return validate_path(str(path), must_exist=True, allowed_extensions=exts)


def _output(path: Any, sources: list[Path], ext: str, overwrite: bool) -> Path:
    if not isinstance(path, (str, os.PathLike)) or not str(path).strip():
        raise ToolError("OUTPUT_REQUIRED", "An output path is required.")
    out = validate_path(str(path), must_exist=False, is_output=True, allowed_extensions=frozenset({ext}))
    for s in sources:
        if out == s.resolve() or _same_file(out, s):
            raise ToolError("WOULD_OVERWRITE_SOURCE", f"Output path is an input file: {out.name}")
    if out.is_symlink():
        raise SecurityError("SYMLINK_FORBIDDEN", "Refusing to write through a symlink.")
    if out.exists() and not overwrite:
        raise ToolError("OUTPUT_EXISTS", f"Output already exists: {out.name}")
    return out


def _free_path(cand: Path) -> Path:
    n = 2
    base = cand
    while cand.exists() or cand.is_symlink():
        cand = base.with_name(f"{base.stem}_{n}{base.suffix}")
        n += 1
    return cand


# ------------------------------------------------------------------ HWPX model
@dataclass
class Para:
    elem: etree._Element
    text: str
    location: str
    context: str = ""


@dataclass
class Cell:
    elem: etree._Element
    row: int
    col: int
    col_span: int
    row_span: int
    text: str


@dataclass
class Table:
    index: int
    section: str
    elem: etree._Element
    rows: list[list[Cell]] = field(default_factory=list)


@dataclass
class Doc:
    path: Path
    ordered_names: list[str]
    entries: dict[str, bytes]
    roots: dict[str, etree._Element]
    sections: list[str]


def load_doc(path: Path) -> Doc:
    try:
        infos, entries = safe_read_zip_entries(path)
    except SecurityError:
        raise
    except Exception as exc:
        raise ToolError("INVALID_HWPX", f"Cannot read HWPX archive: {exc}") from exc
    sections = E._section_names(entries)
    if not sections:
        raise ToolError("INVALID_HWPX", "No Contents/section*.xml found.")
    roots: dict[str, etree._Element] = {}
    for s in sections:
        try:
            roots[s] = parse_xml_safe(entries[s], s)
        except (SecurityError, ValueError) as exc:
            raise ToolError("INVALID_HWPX", f"Cannot parse {s}: {exc}") from exc
    return Doc(path, [i.filename for i in infos if not i.is_dir()], entries, roots, sections)


def _cell_paras(tc: etree._Element) -> list[etree._Element]:
    out = []
    for p in E._iter_by_local(tc, "p"):
        parent = p.getparent()
        nested = False
        while parent is not None and parent is not tc:
            if E._local(parent.tag) == "tbl":
                nested = True
                break
            parent = parent.getparent()
        if not nested:
            out.append(p)
    return out


def _propagate_spans(grid: list[list[str]], spans: list[tuple[int, int, int, int]]) -> None:
    """Copy merged-cell text into the covered grid positions (spans: row, col, rowspan, colspan)."""
    for r, c, rs, cs in spans:
        if r >= len(grid) or c >= len(grid[r]):
            continue
        v = grid[r][c]
        if not v:
            continue
        numeric = parse_number(v) is not None
        for rr in range(r, min(r + rs, len(grid))):
            if numeric and rr != r:
                continue  # a vertically merged amount/quantity counts once
            for cc in range(c, min(c + cs, len(grid[rr]))):
                if not grid[rr][cc]:
                    grid[rr][cc] = v


def read_tables(doc: Doc) -> list[Table]:
    tables: list[Table] = []
    idx = 0
    for sec in doc.sections:
        for tbl in E._iter_by_local(doc.roots[sec], "tbl"):
            t = Table(idx, sec, tbl)
            for r_i, tr in enumerate(E._direct_children(tbl, "tr")):
                row: list[Cell] = []
                running = 0
                for tc in E._direct_children(tr, "tc"):
                    col, rowaddr = E._get_cell_addr(tc)
                    cs, rs = E._get_cell_span(tc)
                    c = col if col is not None else running
                    running = c + cs
                    row.append(Cell(tc, rowaddr if rowaddr is not None else r_i, c, cs, rs, E._cell_text(tc)))
                t.rows.append(row)
            tables.append(t)
            idx += 1
    return tables


def _inside(elem: etree._Element, names: set[str], stop: etree._Element) -> bool:
    p = elem.getparent()
    while p is not None and p is not stop:
        if E._local(p.tag) in names:
            return True
        p = p.getparent()
    return False


def _table_header_texts(tbl: etree._Element) -> dict[int, str]:
    """Column index -> concatenated text of the first two rows of that column (header labels)."""
    out: dict[int, list[str]] = {}
    for r_i, tr in enumerate(E._direct_children(tbl, "tr")[:2]):
        running = 0
        for tc in E._direct_children(tr, "tc"):
            col, _ = E._get_cell_addr(tc)
            cs, _rs = E._get_cell_span(tc)
            c = col if col is not None else running
            running = c + cs
            for k in range(c, c + cs):
                out.setdefault(k, []).append(E._cell_text(tc))
    return {k: " ".join(v) for k, v in out.items()}


def read_paragraphs(doc: Doc) -> list[Para]:
    """All paragraphs (body, tables, headers, footers, text boxes) with locations and label context.

    Para.text is para_model(...)[0], identical to E._paragraph_plain_text(p), so offsets
    found in Para.text can be passed straight to replace_span.
    """
    out: list[Para] = []
    in_cell: list[bool] = []
    for sec in doc.sections:
        root = doc.roots[sec]
        tables = E._iter_by_local(root, "tbl")
        tbl_counter = {id(t): i for i, t in enumerate(tables)}
        header_cache: dict[int, dict[int, str]] = {}
        for p_i, p in enumerate(E._iter_by_local(root, "p")):
            text = para_model(p)[0]
            loc = f"{sec}:p[{p_i}]"
            ctx = ""
            cell = False
            anc = p.getparent()
            tc = None
            while anc is not None:
                if E._local(anc.tag) == "tc":
                    tc = anc
                    break
                anc = anc.getparent()
            if tc is not None:
                cell = True
                tr = tc.getparent()
                tbl = tr.getparent() if tr is not None else None
                while tbl is not None and E._local(tbl.tag) != "tbl":
                    tbl = tbl.getparent()
                col, row = E._get_cell_addr(tc)
                tno = tbl_counter.get(id(tbl), -1) if tbl is not None else -1
                loc = f"{sec}:table[{tno}]:row[{row}]:col[{col}]"
                parts = []
                if tr is not None:
                    parts.append(" ".join(E._cell_text(x) for x in E._direct_children(tr, "tc")))
                if tbl is not None and col is not None and (row or 0) > 0:
                    if id(tbl) not in header_cache:
                        header_cache[id(tbl)] = _table_header_texts(tbl)
                    hdr = header_cache[id(tbl)].get(col, "")
                    if hdr:
                        parts.append(hdr)
                ctx = " ".join(parts)
            elif _inside(p, {"header"}, root):
                loc = f"{sec}:header:p[{p_i}]"
            elif _inside(p, {"footer"}, root):
                loc = f"{sec}:footer:p[{p_i}]"
            out.append(Para(p, text, loc, ctx))
            in_cell.append(cell)
    # previous paragraph as extra context only when it is a short label line ending with ':'
    for i in range(1, len(out)):
        if not out[i].context and not in_cell[i]:
            prev = out[i - 1].text.strip()
            if prev and len(prev) <= 30 and prev.endswith((":", "：")):
                out[i].context = prev
    return out


def _serialize(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def save_doc(doc: Doc, out: Path, changed: set[str]) -> None:
    entries = dict(doc.entries)
    for s in changed:
        entries[s] = _serialize(doc.roots[s])

    def writer(tmp: Path) -> None:
        E._write_hwpx_zip(tmp, doc.ordered_names, entries)
        with zipfile.ZipFile(tmp) as zf:
            bad = zf.testzip()
            if bad:
                raise ToolError("WRITE_ERROR", f"Corrupt entry after write: {bad}")

    atomic_write_file(out, writer)


def _section_of(doc: Doc, elem: etree._Element) -> str:
    root = elem.getroottree().getroot()
    for s, r in doc.roots.items():
        if r is root:
            return s
    return ""


def replace_span(p: etree._Element, start: int, end: int, replacement: str) -> bool:
    """Replace characters [start, end) of a paragraph's text (E._paragraph_plain_text offsets).

    Works across split runs and keeps the first touched run's charPrIDRef. Returns False
    (without changes) if the span crosses an inline control such as <hp:tab/>.
    """
    text, slots = para_model(p)
    if start < 0 or end > len(text) or start > end:
        return False
    touched = [s for s in slots if s.end > start and s.start < end]
    if not touched:
        # empty span or span inside a slot boundary: insert into the slot containing start
        touched = [s for s in slots if s.start <= start <= s.end]
        if not touched or start != end:
            return False
        touched = touched[:1]
    covered = sum(min(s.end, end) - max(s.start, start) for s in touched)
    if covered != end - start:
        return False  # span crosses a non-editable inline control
    first, last = touched[0], touched[-1]
    if first is last:
        t = _slot_get(first)
        _slot_set(first, t[: start - first.start] + replacement + t[end - first.start:])
    else:
        ft = _slot_get(first)
        _slot_set(first, ft[: max(0, start - first.start)] + replacement)
        for mid in touched[1:-1]:
            _slot_set(mid, "")
        lt = _slot_get(last)
        _slot_set(last, lt[max(0, end - last.start):])
    E._remove_linesegarray(p)
    return True


def para_is_simple(p: etree._Element) -> bool:
    text, slots = para_model(p)
    return "".join(_slot_get(s) for s in slots) == text


def set_cell_text(cell: Cell, new_text: str) -> bool:
    """Replace the whole text of a cell (first non-empty paragraph keeps the value).

    Returns False without changing anything if the text cannot be replaced safely
    (e.g. it contains tabs/line breaks).
    """
    paras = _cell_paras(cell.elem)
    if not paras:
        return False
    texts = [para_model(p)[0] for p in paras]
    nonempty = [i for i, t in enumerate(texts) if t.strip()]
    if nonempty:
        for i in nonempty:
            if not para_is_simple(paras[i]):
                return False
        done = False
        for i in nonempty:
            t = texts[i]
            lead = len(t) - len(t.lstrip())
            trail_end = len(t.rstrip())
            if not done:
                done = replace_span(paras[i], lead, trail_end, new_text)
                if not done:
                    return False
            else:
                replace_span(paras[i], lead, trail_end, "")
        return done
    # empty cell: put text into an existing <hp:t> or create one in the first run
    p = paras[0]
    ts = E._iter_by_local(p, "t")
    if ts:
        E._set_t_text_safe(ts[0], new_text)
        return True
    runs = E._direct_children(p, "run")
    if not runs:
        return False
    ns = E._ns_of(p.tag)
    t = etree.Element(f"{{{ns}}}t" if ns else "t")
    t.text = new_text
    runs[0].insert(0, t)
    return True


# ------------------------------------------------------------------ paragraph text model
class _Slot:
    """A piece of paragraph text stored in one XML node attribute ('text' or 'tail')."""

    __slots__ = ("node", "attr", "start", "end")

    def __init__(self, node: etree._Element, attr: str, start: int, end: int) -> None:
        self.node, self.attr, self.start, self.end = node, attr, start, end


def para_model(p: etree._Element) -> tuple[str, list[_Slot]]:
    """Return (text, slots) where text is exactly E._paragraph_plain_text(p).

    Inline controls (<hp:tab/>, <hp:lineBreak/>, ...) contribute characters to the text
    but are not editable slots; a replacement never spans across them.
    """
    parts: list[str] = []
    slots: list[_Slot] = []
    pos = 0

    def add(txt: str, node: etree._Element | None, attr: str) -> None:
        nonlocal pos
        if not txt:
            return
        parts.append(txt)
        if node is not None:
            slots.append(_Slot(node, attr, pos, pos + len(txt)))
        pos += len(txt)

    inline = {"lineBreak": "\n", "tab": "\t", "fwSpace": "\u3000", "nbSpace": "\u00a0", "hyphen": "-"}
    for child in p:
        if not isinstance(child.tag, str) or E._local(child.tag) != "run":
            continue
        for rc in child:
            if not isinstance(rc.tag, str):
                continue
            rl = E._local(rc.tag)
            if rl == "t":
                add(rc.text or "", rc, "text")
                for sub in rc:
                    sl = E._local(sub.tag)
                    if sl in inline:
                        add(inline[sl], None, "")
                    add(sub.tail or "", sub, "tail")
            elif rl in ("lineBreak", "tab"):
                add(inline[rl], None, "")
    return "".join(parts), slots


def _slot_get(s: _Slot) -> str:
    return (s.node.text if s.attr == "text" else s.node.tail) or ""


def _slot_set(s: _Slot, v: str) -> None:
    if s.attr == "text":
        s.node.text = v
    else:
        s.node.tail = v


# ------------------------------------------------------------------ numbers
_UNIT_TAIL_RE = re.compile(r"\s*(천원|만원|원|㎡|m2|m²|m|㎥|m3|ha|a|본|주|개|식|kg|t|톤|km|EA|ea)?\s*\.?\s*$")
_NUM_FULL_RE = re.compile(r"^\s*([△▲\-−(]?)\s*[₩￦]?\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*\)?\s*$")


def parse_number(text: Any) -> Decimal | None:
    """Parse a Korean-formatted number cell. Returns None if not a pure number."""
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float, Decimal)):
        try:
            v = Decimal(str(text))
        except InvalidOperation:
            return None
        return v if v.is_finite() else None
    s = str(text).strip()
    if not s:
        return None
    um = _UNIT_TAIL_RE.search(s)
    unit = um.group(1) if um else None
    s2 = s[: um.start()] if um else s
    s2 = s2.strip()
    if s2.startswith("(") != s2.endswith(")"):
        return None
    m = _NUM_FULL_RE.match(s2)
    if not m:
        return None
    sign, whole, frac = m.groups()
    neg = sign in ("△", "▲", "-", "−") or (sign == "(" and s2.rstrip().endswith(")"))
    try:
        v = Decimal(whole.replace(",", "") + ("." + frac if frac else ""))
    except InvalidOperation:
        return None
    if unit == "천원":
        v *= 1000
    elif unit == "만원":
        v *= 10000
    return -v if neg else v


def format_like(value: Decimal, like: str) -> str:
    """Format value using the thousands separator / decimals / unit suffix of ``like``."""
    src = (like or "").strip()
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)", src)
    if m:
        unit = re.sub(r"^\s*\)\s*", "", src[m.end():])
        if unit.startswith("천원"):
            value = value / Decimal(1000)
        elif unit.startswith("만원"):
            value = value / Decimal(10000)
    suffix = src[m.end():] if m else ""
    prefix = src[: m.start()] if m else ""
    paren = prefix.rstrip().endswith("(") and src.rstrip().endswith(")")
    prefix = re.sub(r"[△▲\-−(]+\s*$", "", prefix)
    if paren:
        suffix = re.sub(r"^\s*\)", "", suffix)
    dec = 0
    comma = True
    if m:
        num = m.group(1)
        comma = "," in num
        dec = len(num.split(".")[1]) if "." in num else 0
    if dec:
        q = value.quantize(Decimal(1).scaleb(-dec), rounding=ROUND_HALF_UP)
    elif value == value.to_integral_value():
        q = value.quantize(Decimal(1))
    else:
        q = value.normalize()
        ex = q.as_tuple().exponent
        dec = max(0, -ex) if isinstance(ex, int) else 0
    s = f"{q:,.{dec}f}" if comma else f"{q:.{dec}f}"
    if value < 0:
        body = s.lstrip("-")
        return f"{prefix}({body}){suffix}" if paren else f"{prefix}-{body}{suffix}"
    return f"{prefix}{s.lstrip('-')}{suffix}"


def num_out(v: Decimal | None) -> Any:
    if v is None:
        return None
    return int(v) if v == v.to_integral_value() else float(v)


def _norm(s: Any) -> str:
    return re.sub(r"[\s\u00a0\u3000]+", "", str(s if s is not None else "")).lower()


def _norm_key(s: Any) -> str:
    t = _norm(s)
    return re.sub(r"^\(?\d{1,3}[.)]\)?", "", t)


# ------------------------------------------------------------------ statement tables
ROLE_HEADERS: dict[str, tuple[str, ...]] = {
    "qty": ("수량", "물량", "qty", "quantity"),
    "unit_price": ("단가", "단위가격", "unitprice", "unit_price"),
    "amount": ("금액", "합계금액", "공급가액", "amount"),
}
KEY_HEADERS = ("품명", "품목", "품목명", "명칭", "항목", "공종", "내역", "시설명", "구분", "item", "name", "description")
TOTAL_WORDS = ("합계", "총계", "총합계", "계", "소계", "total", "sum")


def _strip_parens(h: str) -> str:
    return re.sub(r"\(.*?\)|\[.*?\]", "", h)


def _role_of(header: str) -> str | None:
    h = _strip_parens(_norm(header))
    for role, names in ROLE_HEADERS.items():
        if h in names:
            return role
    return None


def _is_key_header(header: str) -> bool:
    return _strip_parens(_norm(header)) in KEY_HEADERS


def _is_total_label(text: str) -> bool:
    t = _strip_parens(_norm(text))
    if t in TOTAL_WORDS:
        return True
    if len(t) <= 12 and (t.endswith("합계") or t.endswith("소계") or t.endswith("총계")):
        return True
    return t.startswith(("합계", "총계", "총합계")) and len(t) <= 12


@dataclass
class SRow:
    key: str
    label: str
    values: dict[str, Decimal | None]
    raw: dict[str, str]
    row_no: int
    is_total: bool


@dataclass
class STable:
    source: str
    header_row: int
    key_col: int
    cols: dict[str, int]
    rows: list[SRow]
    table_index: int | None = None
    cells: dict[tuple[int, str], Cell] = field(default_factory=dict)


def _detect_header(grid: list[list[str]], max_scan: int = 15) -> tuple[int, dict[str, int], int] | None:
    for r in range(min(len(grid), max_scan)):
        roles: dict[str, int] = {}
        key_col = -1
        for c, val in enumerate(grid[r]):
            role = _role_of(val)
            if role and role not in roles:
                roles[role] = c
            elif key_col < 0 and _is_key_header(val):
                key_col = c
        if roles and ("amount" in roles or "qty" in roles):
            if key_col < 0:
                first_num = min(roles.values())
                for c in range(first_num):
                    if _norm(grid[r][c]) and _norm(grid[r][c]) not in ("번호", "no", "no.", "연번"):
                        key_col = c
                        break
            if key_col >= 0:
                return r, roles, key_col
    return None


def _detect_header_pair(grid: list[list[str]]) -> tuple[int, dict[str, int], int] | None:
    """Two-row headers: role names may sit on the row below the key header (merged header cells)."""
    det = _detect_header(grid)
    if det is not None:
        return det
    for r in range(min(len(grid) - 1, 15)):
        width = max(len(grid[r]), len(grid[r + 1]))
        merged = []
        for c in range(width):
            a = grid[r][c] if c < len(grid[r]) else ""
            b = grid[r + 1][c] if c < len(grid[r + 1]) else ""
            # a key header on the upper row (품명) wins over a lower sub-header such as 단위
            merged.append(a if _is_key_header(a) else (b if _norm(b) else a))
        d2 = _detect_header([merged])
        if d2 is not None:
            return (r + 1, d2[1], d2[2])
    return None


def _grid_to_stable(grid: list[list[str]], source: str) -> STable | None:
    det = _detect_header_pair(grid)
    if det is None:
        return None
    hr, roles, key_col = det
    rows: list[SRow] = []
    first_num = min(roles.values())
    for r in range(hr + 1, len(grid)):
        row = grid[r]
        if not any(_norm(x) for x in row):
            continue
        label = row[key_col] if key_col < len(row) else ""
        is_total = any(_is_total_label(x) for x in row[: max(first_num, 1)] if parse_number(x) is None)
        vals: dict[str, Decimal | None] = {}
        raw: dict[str, str] = {}
        for role, c in roles.items():
            txt = row[c] if c < len(row) else ""
            raw[role] = txt
            vals[role] = parse_number(txt)
        if not is_total and not _norm(label):
            continue
        if is_total and all(v is None for v in vals.values()):
            continue
        if is_total:
            tl = next((x for x in row[: first_num + 1] if _is_total_label(x)), label)
            label = tl
        rows.append(SRow("__total__" if is_total else _norm_key(label), str(label).strip(), vals, raw, r, is_total))
    return STable(source, hr, key_col, roles, rows)


def _hwpx_tables(doc: Doc) -> list[STable]:
    out: list[STable] = []
    for t in read_tables(doc):
        width = max((max((c.col + c.col_span for c in row), default=0) for row in t.rows), default=0)
        grid: list[list[str]] = []
        cellmap: dict[int, dict[int, Cell]] = {}
        spans: list[tuple[int, int, int, int]] = []
        for r_i, row in enumerate(t.rows):
            line = [""] * width
            cellmap[r_i] = {}
            for c in row:
                if c.col < width:
                    line[c.col] = c.text
                    cellmap[r_i][c.col] = c
                    if c.col_span > 1 or c.row_span > 1:
                        spans.append((r_i, c.col, c.row_span, c.col_span))
            grid.append(line)
        _propagate_spans(grid, spans)
        st = _grid_to_stable(grid, f"{t.section}:table[{t.index}]")
        if st is None:
            continue
        st.table_index = t.index
        for sr in st.rows:
            for role, c in st.cols.items():
                cell = cellmap.get(sr.row_no, {}).get(c)
                if cell is not None:
                    st.cells[(sr.row_no, role)] = cell
        out.append(st)
    return out


def _cell_display(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, Decimal):
        return str(int(v)) if v == v.to_integral_value() else format(v, "f")
    if isinstance(v, (_dt.datetime, _dt.date)):
        return v.isoformat()
    return str(v)


def _arith(expr: str) -> Decimal | None:
    import ast

    def ev(node: ast.AST) -> Decimal:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Decimal(str(node.value))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = ev(node.operand)
            return v if isinstance(node.op, ast.UAdd) else -v
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            return a / b
        raise ValueError("unsupported")

    try:
        return ev(ast.parse(expr, mode="eval"))
    except Exception:
        return None


def _eval_formula(f: str, cached: Any, formula: Any, depth: int = 0) -> Any:
    """Evaluate simple formulas (SUM over a range, cell refs, + - * /, ROUND) lacking cached values."""
    if depth > 20:
        return None
    try:
        import openpyxl.utils as U
    except ImportError:
        return None
    expr = f[1:].strip()
    REF = r"\$?[A-Z]{1,3}\$?\d+"

    def cellval(rr: int, cc: int) -> Decimal | None:
        v = cached(rr, cc)
        if v is None:
            ff = formula(rr, cc)
            if isinstance(ff, str) and ff.startswith("="):
                v = _eval_formula(ff, cached, formula, depth + 1)
        if v is None:
            return Decimal(0)
        try:
            return Decimal(str(v))
        except InvalidOperation:
            return None

    def rng(a: str, b: str) -> list[Decimal]:
        r1, c1 = U.coordinate_to_tuple(a.replace("$", ""))
        r2, c2 = U.coordinate_to_tuple(b.replace("$", ""))
        out: list[Decimal] = []
        for rr in range(min(r1, r2), max(r1, r2) + 1):
            for cc in range(min(c1, c2), max(c1, c2) + 1):
                v = cellval(rr, cc)
                if v is None:
                    raise ValueError
                out.append(v)
        return out

    def sub_sum(m: re.Match[str]) -> str:
        return "(" + str(sum(rng(m.group(1), m.group(2)), Decimal(0))) + ")"

    bad = {"x": False}

    def sub_ref(m: re.Match[str]) -> str:
        rr, cc = U.coordinate_to_tuple(m.group(0).replace("$", ""))
        v = cellval(rr, cc)
        if v is None:
            bad["x"] = True
            return "0"
        return "(" + str(v) + ")"

    try:
        digits = None
        while True:
            rm = re.search(r"ROUND\(", expr, flags=re.IGNORECASE)
            if not rm:
                break
            pdepth = 0
            end = -1
            commas: list[int] = []
            for i in range(rm.end() - 1, len(expr)):
                ch = expr[i]
                if ch == "(":
                    pdepth += 1
                elif ch == ")":
                    pdepth -= 1
                    if pdepth == 0:
                        end = i
                        break
                elif ch == "," and pdepth == 1:
                    commas.append(i)
            if end < 0 or len(commas) != 1 or not re.fullmatch(r"\s*-?\d+\s*", expr[commas[0] + 1:end]):
                return None
            inner_val = _eval_formula("=" + expr[rm.end():commas[0]], cached, formula, depth + 1) if depth < 8 else None
            if inner_val is None:
                return None
            q = inner_val.quantize(Decimal(1).scaleb(-int(expr[commas[0] + 1:end])), rounding=ROUND_HALF_UP)
            expr = expr[:rm.start()] + "(" + format(q, "f") + ")" + expr[end + 1:]
        expr2 = re.sub(rf"SUM\(\s*({REF})\s*:\s*({REF})\s*\)", sub_sum, expr, flags=re.IGNORECASE)
        expr3 = re.sub(REF, sub_ref, expr2)
        if bad["x"] or not re.fullmatch(r"[\d\.\+\-\*/\(\) ]+", expr3):
            return None
        result = _arith(expr3)
        if result is None:
            return None
        if digits is not None:
            result = result.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
        return result
    except Exception:
        return None


def _read_xlsx(path: Path, sheet_name: str | None) -> tuple[list[tuple[str, list[list[str]]]], list[str]]:
    try:
        import openpyxl
    except ImportError as exc:
        raise ToolError("OPENPYXL_MISSING", "openpyxl is required to read .xlsx files.") from exc
    try:
        wb_v = openpyxl.load_workbook(path, data_only=True)
        wb_f = openpyxl.load_workbook(path, data_only=False)
    except Exception as exc:
        raise ToolError("INVALID_XLSX", f"Cannot open spreadsheet: {type(exc).__name__}") from exc
    notes: list[str] = []
    sheets: list[tuple[str, list[list[str]]]] = []
    try:
        names = list(wb_v.sheetnames)
        if sheet_name is not None:
            if sheet_name not in names:
                raise ToolError("INVALID_ARGUMENT", f"sheet_name '{sheet_name}' not found; sheets: {names}")
            names = [sheet_name]
        for n in names:
            wv, wf = wb_v[n], wb_f[n]

            def cached(rr: int, cc: int, wv: Any = wv) -> Any:
                return wv.cell(rr, cc).value

            def formula(rr: int, cc: int, wf: Any = wf) -> Any:
                return wf.cell(rr, cc).value

            grid: list[list[str]] = []
            uncached = 0
            max_r = min(wv.max_row or 0, MAX_DATA_ROWS + 50)
            if (wv.max_row or 0) > max_r:
                notes.append(f"sheet '{n}': only the first {max_r} of {wv.max_row} rows were read")
            max_c = min(wv.max_column or 0, 200)
            for r in range(1, max_r + 1):
                line: list[str] = []
                for c in range(1, max_c + 1):
                    v = wv.cell(r, c).value
                    f = wf.cell(r, c).value
                    if v is None and isinstance(f, str) and f.startswith("="):
                        v = _eval_formula(f, cached, formula)
                        if v is None:
                            uncached += 1
                    line.append(_cell_display(v))
                grid.append(line)
            for mr in wf.merged_cells.ranges:
                if mr.min_row - 1 < len(grid) and mr.min_col - 1 < len(grid[mr.min_row - 1]):
                    v0 = grid[mr.min_row - 1][mr.min_col - 1]
                    if v0:
                        numeric0 = parse_number(v0) is not None
                        for rr in range(mr.min_row, mr.max_row + 1):
                            if numeric0 and rr != mr.min_row:
                                continue  # a vertically merged amount/quantity counts once
                            for cc in range(mr.min_col, mr.max_col + 1):
                                if rr - 1 < len(grid) and cc - 1 < len(grid[rr - 1]) and not grid[rr - 1][cc - 1]:
                                    grid[rr - 1][cc - 1] = v0
            if uncached:
                notes.append(f"sheet '{n}': {uncached} formula cell(s) could not be evaluated; open and save the workbook in Excel so cached values exist")
            sheets.append((n, grid))
    finally:
        wb_v.close()
        wb_f.close()
    return sheets, notes


def _read_csv(path: Path) -> list[list[str]]:
    data = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "cp949"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ToolError("INVALID_CSV", "CSV is neither UTF-8 nor CP949.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;|")
    except csv.Error:
        dialect = csv.excel
    return [list(r) for r in csv.reader(io.StringIO(text), dialect)]


def _statement_tables(path: Path, sheet_name: str | None) -> tuple[list[STable], list[str]]:
    if path.suffix.lower() == ".csv":
        sheets, notes = [(path.name, _read_csv(path))], []
    else:
        sheets, notes = _read_xlsx(path, sheet_name)
    out: list[STable] = []
    for name, grid in sheets:
        st = _grid_to_stable(grid, name)
        if st is not None:
            out.append(st)
    return out, notes


# ------------------------------------------------------------------ xref
ROLE_KO = {"qty": "수량", "unit_price": "단가", "amount": "금액"}
_BODY_TOTAL_RE = re.compile(
    r"(총\s*합\s*계\s*금?\s*액?|합\s*계\s*금\s*액|총\s*액|총\s*계|합\s*계)\s*(?:금액)?\s*[:：=]?\s*[₩￦]?\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?!\d)(?!\s*(?:천원|만원|개|본|주|명|건|식|%|㎡|m2|ha|일|개월|년))"
)
_BODY_SUBTOTAL_BEFORE_RE = re.compile(r"(소\s*계|부분|재료비|노무비|경\s*비|부가\s*(?:가치)?세|공급가액|국비|도비|시비|군비|지방비|자부담|포함)\s*$")


def _close(a: Decimal, b: Decimal, tol: Decimal) -> bool:
    return abs(a - b) <= tol


def _body_totals(doc: Doc) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for para in read_paragraphs(doc):
        if ":table[" in para.location:
            continue
        for m in _BODY_TOTAL_RE.finditer(para.text):
            before = para.text[: m.start()]
            if _BODY_SUBTOTAL_BEFORE_RE.search(before[-12:]):
                continue  # subtotal / VAT / cost-category totals are not the grand total
            label = re.sub(r"\s+", "", m.group(1))
            num = m.group(2).replace(",", "") + ("." + m.group(3) if m.group(3) else "")
            out.append({
                "label": label,
                "value": Decimal(num),
                "raw": m.group(0),
                "num_span": (m.start(2), m.end(3) if m.group(3) else m.end(2)),
                "para": para,
                "location": para.location,
            })
    return out


def _index_rows(rows: list[SRow]) -> tuple[dict[str, list[SRow]], list[SRow]]:
    idx: dict[str, list[SRow]] = {}
    totals: list[SRow] = []
    for r in rows:
        if r.is_total:
            totals.append(r)
        else:
            idx.setdefault(r.key, []).append(r)
    return idx, totals


def _grand_total(totals: list[SRow]) -> SRow | None:
    if not totals:
        return None
    non_sub = [t for t in totals if "소계" not in _norm(t.label)]
    return (non_sub or totals)[-1]


@_guard
def xref_excel(
    hwpx_path: str,
    statement_path: str,
    sheet_name: str | None = None,
    sync: bool = False,
    output_path: str | None = None,
    tolerance: float = 0,
    check_body_totals: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Cross-check HWPX quantities/unit prices/amounts against an XLSX or CSV statement."""
    hp = _input(hwpx_path, E.HWPX_EXTENSIONS)
    sp = _input(statement_path, DATA_EXTENSIONS)
    try:
        tol = Decimal(str(tolerance))
    except InvalidOperation as exc:
        raise ToolError("INVALID_ARGUMENT", "tolerance must be a number.") from exc
    if not tol.is_finite() or tol < 0:
        raise ToolError("INVALID_ARGUMENT", "tolerance must be a finite number >= 0.")
    if sync and not output_path:
        raise ToolError("OUTPUT_REQUIRED", "sync=true writes a new .hwpx copy; pass output_path.")
    out_path = _output(output_path, [hp, sp], ".hwpx", overwrite) if (sync and output_path) else None
    before = {str(hp): _sha256(hp), str(sp): _sha256(sp)}

    doc = load_doc(hp)
    htables = _hwpx_tables(doc)
    if not htables:
        raise ToolError("NO_HWPX_TABLE", "No HWPX table with 품명 + 수량/단가/금액 headers found.")
    stables, notes = _statement_tables(sp, sheet_name)
    if not stables:
        raise ToolError("NO_STATEMENT_TABLE", "No spreadsheet table with 품명 + 수량/단가/금액 headers found.")

    # Pair each HWPX table with the statement table that shares the most item names (1:1 when possible).
    def _keys(t: STable) -> set[str]:
        return {r.key for r in t.rows if not r.is_total}

    pair: dict[int, STable] = {}
    free = list(range(len(stables)))
    for hi, ht in enumerate(htables):
        pool = free if free else list(range(len(stables)))
        best = max(pool, key=lambda si: (len(_keys(ht) & _keys(stables[si])), -si))
        pair[hi] = stables[best]
        if best in free:
            free.remove(best)
    paired_statement_ids = {id(v) for v in pair.values()}
    s_roles = set()
    for st in stables:
        s_roles |= set(st.cols)
    # statement grand totals of paired tables, for body-total comparison
    paired_totals = [_grand_total(_index_rows(st.rows)[1]) for st in stables if id(st) in paired_statement_ids]
    paired_totals = [t for t in paired_totals if t is not None]
    s_gt: SRow | None = None
    if paired_totals:
        if len(paired_totals) == 1:
            s_gt = paired_totals[0]
        else:
            amt = [t.values.get("amount") for t in paired_totals]
            if all(a is not None for a in amt):
                s_gt = SRow("__total__", "합계", {"amount": sum(amt, Decimal(0))}, {}, -1, True)
    used_rows: set[int] = set()

    findings: list[dict[str, Any]] = []
    matched = 0
    compared = 0
    changes: list[dict[str, Any]] = []
    changed_sections: set[str] = set()

    def add(code: str, severity: str, location: str, message: str, fix_hint: str, **extra: Any) -> None:
        f = {"code": code, "severity": severity, "location": location, "message": message, "fix_hint": fix_hint}
        f.update(extra)
        findings.append(f)

    def sync_cell(ht: STable, row_no: int, role: str, sv: Decimal, loc: str, item: str) -> bool:
        if not (sync and out_path is not None):
            return False
        cell = ht.cells.get((row_no, role))
        if cell is None:
            return False
        new_txt = format_like(sv, cell.text)
        old = cell.text
        if not set_cell_text(cell, new_txt):
            return False
        changed_sections.add(ht.source.split(":")[0])
        changes.append({"location": loc, "item": item, "field": role, "old": old, "new": new_txt})
        return True

    for hi, ht in enumerate(htables):
        st_pair = pair[hi]
        s_idx, s_tot_pair = _index_rows(st_pair.rows)
        s_gt_pair = _grand_total(s_tot_pair)
        _h_idx, h_totals = _index_rows(ht.rows)
        common_roles = [r for r in ("qty", "unit_price", "amount") if r in ht.cols and r in st_pair.cols]
        occ: dict[str, int] = {}
        consumed: dict[str, int] = {}
        for hr in ht.rows:
            if hr.is_total:
                continue
            n = occ.get(hr.key, 0)
            occ[hr.key] = n + 1
            cands = s_idx.get(hr.key)
            loc = ht.source + ":row[" + str(hr.row_no) + "]"
            if not cands or n >= len(cands):
                add("XREF_MISSING_IN_STATEMENT", "warning", loc,
                    "HWPX item '" + hr.label + "' is not in the statement.",
                    "Check the item name spelling or add the item to the statement.", item=hr.label)
                continue
            sr = cands[n]
            used_rows.add(id(sr))
            matched += 1
            for role in common_roles:
                hv, sv = hr.values.get(role), sr.values.get(role)
                if hv is None and sv is None:
                    continue
                compared += 1
                if hv is None or sv is None:
                    add("XREF_VALUE_UNREADABLE", "warning", loc + ":" + role,
                        "'" + hr.label + "' " + ROLE_KO[role] + ": HWPX='" + hr.raw.get(role, "") + "', statement='" + sr.raw.get(role, "") + "' - one side is not a number.",
                        "Check for text in a numeric cell.", item=hr.label, field=role)
                    continue
                if not _close(hv, sv, tol):
                    synced = sync_cell(ht, hr.row_no, role, sv, loc + ":" + role, hr.label)
                    add("XREF_VALUE_MISMATCH", "error", loc + ":" + role,
                        "'" + hr.label + "' " + ROLE_KO[role] + " differs: HWPX=" + str(num_out(hv)) + " vs statement=" + str(num_out(sv)) + " (diff " + str(num_out(hv - sv)) + ").",
                        "Correct the HWPX value, or run with sync=true to write a copy using the statement values.",
                        item=hr.label, field=role, hwpx_value=num_out(hv), statement_value=num_out(sv),
                        statement_row=sr.row_no + 1, synced=synced)
        h_gt = _grand_total(h_totals)
        s_gt = s_gt_pair
        if h_gt is not None and s_gt is not None:
            for role in common_roles:
                hv, sv = h_gt.values.get(role), s_gt.values.get(role)
                if hv is None or sv is None or role == "unit_price":
                    continue
                compared += 1
                if not _close(hv, sv, tol):
                    loc = ht.source + ":row[" + str(h_gt.row_no) + "]:" + role
                    synced = sync_cell(ht, h_gt.row_no, role, sv, loc, h_gt.label)
                    add("XREF_TOTAL_MISMATCH", "error", loc,
                        "Table total " + ROLE_KO[role] + " differs: HWPX=" + str(num_out(hv)) + " vs statement=" + str(num_out(sv)) + ".",
                        "Recompute the total from the statement, or run with sync=true.",
                        field=role, hwpx_value=num_out(hv), statement_value=num_out(sv), synced=synced)

    for st in stables:
        if id(st) not in paired_statement_ids:
            notes.append("statement table '" + st.source + "' was not paired with any HWPX table")
            continue
        for sr in st.rows:
            if sr.is_total or id(sr) in used_rows:
                continue
            add("XREF_MISSING_IN_HWPX", "warning", "statement:" + st.source + ":row[" + str(sr.row_no + 1) + "]",
                "Statement item '" + sr.label + "' is not in the HWPX table.",
                "Add the item to the HWPX table or confirm it is intentionally excluded.", item=sr.label)

    s_gt = None
    if paired_totals:
        if len(paired_totals) == 1:
            s_gt = paired_totals[0]
        else:
            amt = [t.values.get("amount") for t in paired_totals]
            if all(a is not None for a in amt):
                s_gt = SRow("__total__", "합계", {"amount": sum(amt, Decimal(0))}, {}, -1, True)
    body_checked = 0
    if check_body_totals and s_gt is not None and s_gt.values.get("amount") is not None:
        sv = s_gt.values["amount"]
        body_mismatch: list[dict[str, Any]] = []
        for bt in _body_totals(doc):
            body_checked += 1
            if sv is not None and not _close(bt["value"], sv, tol):
                bt["synced"] = False
                body_mismatch.append(bt)
        if sync and out_path is not None and sv is not None:
            for bt in sorted(body_mismatch, key=lambda x: -x["num_span"][0]):
                para: Para = bt["para"]
                a, b = bt["num_span"]
                raw_num = para_model(para.elem)[0][a:b]
                new_num = format_like(sv, raw_num)
                if replace_span(para.elem, a, b, new_num):
                    bt["synced"] = True
                    changed_sections.add(_section_of(doc, para.elem))
                    changes.append({"location": bt["location"], "item": bt["label"], "field": "body_total",
                                    "old": raw_num, "new": new_num})
        for bt in body_mismatch:
            synced = bt["synced"]
            add("XREF_BODY_TOTAL_MISMATCH", "error", bt["location"],
                "Body text '" + bt["label"] + "' says " + str(num_out(bt["value"])) + " but the statement total is " + str(num_out(sv)) + ".",
                "Update the body total sentence, or run with sync=true.",
                hwpx_value=num_out(bt["value"]), statement_value=num_out(sv), synced=synced)

    sync_info: dict[str, Any] | None = None
    if sync and out_path is not None:
        save_doc(doc, out_path, changed_sections)
        sync_info = {"output_path": str(out_path), "changes_applied": len(changes), "changes": changes}
        unsynced = [f for f in findings if f["code"].startswith("XREF_MISSING")]
        if unsynced:
            sync_info["not_synced"] = str(len(unsynced)) + " missing-item finding(s) cannot be synced automatically."

    errors = sum(1 for f in findings if f["severity"] == "error")
    warnings = sum(1 for f in findings if f["severity"] == "warning")
    res: dict[str, Any] = {
        "ok": True,
        "hwpx_path": str(hp),
        "statement_path": str(sp),
        "matched": errors == 0 and warnings == 0,
        "summary": {
            "hwpx_tables": [t.source for t in htables],
            "statement_tables": [t.source for t in stables],
            "items_matched": matched,
            "values_compared": compared,
            "body_totals_checked": body_checked,
            "error_count": errors,
            "warning_count": warnings,
        },
        "findings": findings,
        "notes": notes,
        "inputs_unchanged": before == {str(hp): _sha256(hp), str(sp): _sha256(sp)},
    }
    if sync_info is not None:
        res["sync"] = sync_info
        step = "Open the synced copy and re-run hwpx_xref_excel on it to confirm; missing items must be fixed manually."
    elif res["matched"]:
        step = "HWPX and statement agree. Run hwpx_submission_audit next for structure, arithmetic and personal-information checks."
    else:
        step = "Review findings; fix the HWPX or statement, or re-run with sync=true and output_path to write a corrected HWPX copy."
    return _finish(res, step)


# ------------------------------------------------------------------ submission audit
_UNREPLACED_RES: list[tuple[str, re.Pattern[str]]] = [
    ("placeholder", re.compile(r"\{\{\s*[#/]?[^{}]{1,80}?\s*\}\}")),
    ("weak_placeholder", re.compile(r"(?<!\{)\{\s*[A-Za-z_가-힣][\w.\-가-힣 ]{0,60}\s*\}(?!\})")),
    ("placeholder", re.compile(r"\$\{\s*[^{}]{1,80}?\s*\}")),
    ("weak_placeholder", re.compile(r"<<\s*[^<>]{1,80}?\s*>>")),
    ("placeholder", re.compile(r"\[\[\s*[^\[\]]{1,80}?\s*\]\]")),
    ("placeholder", re.compile(r"%%\s*[A-Za-z_가-힣][\w.\-가-힣 ]{0,60}\s*%%")),
    ("blank_marker", re.compile(r"[○◯〇□_]{0,2}○○○|[○◯]{2,}|_{4,}")),
]


def _image_problem(name: str, data: bytes) -> str | None:
    if not data:
        return "empty file"
    ext = Path(name).suffix.lower().lstrip(".")
    fmt = E._detect_image_format(data)
    if fmt is None:
        if ext in ("png", "jpg", "jpeg", "gif", "bmp"):
            return "content is not a valid PNG/JPEG/GIF/BMP image"
        return None  # other embedded objects (ole etc.) are not checked
    kind = fmt[0]
    if ext in ("jpg", "jpeg") and kind != "jpg":
        return "extension ." + ext + " but content is " + kind
    if ext in ("png", "gif", "bmp") and kind != ext:
        return "extension ." + ext + " but content is " + kind
    if kind == "png" and b"IEND" not in data[-32:]:
        return "PNG is truncated (missing IEND)"
    if kind == "jpg" and not data.rstrip(b"\x00").endswith(b"\xff\xd9"):
        return "JPEG is truncated (missing end marker)"
    return None


def _arith_findings(doc: Doc, tol: Decimal, add: Any) -> dict[str, int]:
    stats = {"tables_checked": 0, "rows_checked": 0}
    for ht in _hwpx_tables(doc):
        cols = ht.cols
        stats["tables_checked"] += 1
        data_rows = [r for r in ht.rows if not r.is_total]
        if "qty" in cols and "unit_price" in cols and "amount" in cols:
            for r in data_rows:
                q, p, a = r.values.get("qty"), r.values.get("unit_price"), r.values.get("amount")
                if q is None or p is None or a is None:
                    continue
                stats["rows_checked"] += 1
                exp = q * p
                rounded = exp.quantize(Decimal(1), rounding=ROUND_HALF_UP)
                if not (_close(a, exp, tol) or (a == a.to_integral_value() and _close(a, rounded, tol))):
                    add("TABLE_LINE_AMOUNT_MISMATCH", "error",
                        ht.source + ":row[" + str(r.row_no) + "]:amount",
                        "'" + r.label + "': 수량 " + str(num_out(q)) + " x 단가 " + str(num_out(p)) + " = " + str(num_out(exp)) + " but 금액 is " + str(num_out(a)) + ".",
                        "Fix the 금액 cell to 수량 x 단가 (or correct 수량/단가).",
                        item=r.label, expected=num_out(exp), actual=num_out(a))
        if "amount" in cols:
            totals = [r for r in ht.rows if r.is_total]
            gt = _grand_total(totals)
            if gt is not None and gt.values.get("amount") is not None:
                # sum data rows; if subtotals exist, sum only subtotals to avoid double counting
                subs = [r for r in totals if "소계" in _norm(r.label) and r.values.get("amount") is not None]
                subs_ok = True
                if subs:
                    blocks = _subtotal_blocks(ht)
                    for sr in subs:
                        block = blocks.get(sr.row_no, [])
                        bsum = sum((r.values["amount"] for r in block if r.values.get("amount") is not None), Decimal(0))
                        stats["rows_checked"] += 1
                        if not _close(sr.values["amount"], bsum, tol):
                            subs_ok = False
                            add("TABLE_SUBTOTAL_MISMATCH", "error",
                                ht.source + ":row[" + str(sr.row_no) + "]:amount",
                                "Subtotal 금액 " + str(num_out(sr.values["amount"])) + " does not equal the sum of the rows above it " + str(num_out(bsum)) + ".",
                                "Recompute the subtotal row.", expected=num_out(bsum), actual=num_out(sr.values["amount"]))
                all_lines = sum((r.values["amount"] for r in data_rows if r.values.get("amount") is not None), Decimal(0))
                stats["rows_checked"] += 1
                tv = gt.values["amount"]
                if subs and subs_ok:
                    # verified subtotals + rows outside any subtotal block (e.g. VAT, overhead added after subtotals)
                    sub_sum = sum((r.values["amount"] for r in subs), Decimal(0))
                    covered = _rows_covered_by_subtotals(ht)
                    extra = sum((r.values["amount"] for r in data_rows if r.row_no not in covered and r.values.get("amount") is not None), Decimal(0))
                    candidates = [sub_sum, sub_sum + extra]
                else:
                    candidates = [all_lines]
                s = min(candidates, key=lambda c: abs((tv or Decimal(0)) - c))
                if tv is not None and not any(_close(tv, c, tol) for c in candidates):
                    add("TABLE_SUM_MISMATCH", "error",
                        ht.source + ":row[" + str(gt.row_no) + "]:amount",
                        "Total 금액 " + str(num_out(tv)) + " does not equal the sum of " + ("subtotals" if subs else "line amounts") + " " + str(num_out(s)) + ".",
                        "Recompute the total row.", expected=num_out(s), actual=num_out(tv))
            if gt is not None and "qty" in cols and gt.values.get("qty") is not None:
                qs = sum((r.values["qty"] for r in data_rows if r.values.get("qty") is not None), Decimal(0))
                qv = gt.values["qty"]
                if qv is not None and not _close(qv, qs, tol):
                    add("TABLE_SUM_MISMATCH", "warning",
                        ht.source + ":row[" + str(gt.row_no) + "]:qty",
                        "Total 수량 " + str(num_out(qv)) + " does not equal the sum of line quantities " + str(num_out(qs)) + ".",
                        "Recompute the total quantity (ignore if units differ between lines).",
                        expected=num_out(qs), actual=num_out(qv))
    return stats


def _subtotal_blocks(ht: STable) -> dict[int, list[Any]]:
    """Map each 소계 row number to the data rows since the previous subtotal (or table start)."""
    blocks: dict[int, list[Any]] = {}
    pending: list[Any] = []
    for r in ht.rows:
        if r.is_total and "소계" in _norm(r.label):
            blocks[r.row_no] = list(pending)
            pending = []
        elif not r.is_total:
            pending.append(r)
    return blocks


def _rows_covered_by_subtotals(ht: STable) -> set[int]:
    """Row numbers of data rows that precede a 소계 row (since the previous subtotal/header)."""
    covered: set[int] = set()
    pending: list[int] = []
    for r in ht.rows:
        if r.is_total and "소계" in _norm(r.label):
            covered.update(pending)
            pending = []
        elif not r.is_total:
            pending.append(r.row_no)
    return covered


def _scan_pii(doc: Doc, types: set[str] | None, min_conf: str) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for para in read_paragraphs(doc):
        if not para.text:
            continue
        for f in PII.scan_text(para.text, para.context, types):
            if PII.CONF_RANK[f.confidence] < PII.CONF_RANK.get(min_conf, 1):
                continue
            raw = para.text[f.start:f.end]
            hits.append({"para": para, "start": f.start, "end": f.end, "type": f.type,
                         "confidence": f.confidence, "masked": PII.mask_value(raw, f.type), "raw": raw})
    return hits


def _mask_paragraph(para: Para, spans: list[dict[str, Any]]) -> int:
    n = 0
    for h in sorted(spans, key=lambda x: -x["start"]):
        if replace_span(para.elem, h["start"], h["end"], h["masked"]):
            n += 1
    return n


def _mask_text_string(text: str, types: set[str] | None, min_conf: str, context: str = "") -> tuple[str, int]:
    hits = [f for f in PII.scan_text(text, context, types) if PII.CONF_RANK[f.confidence] >= PII.CONF_RANK.get(min_conf, 1)]
    n = 0
    for f in sorted(hits, key=lambda x: -x.start):
        text = text[: f.start] + PII.mask_value(text[f.start:f.end], f.type) + text[f.end:]
        n += 1
    return text, n


def _other_part_texts(doc: Doc) -> list[tuple[str, str]]:
    """Text fragments of non-section parts: preview text, metadata XML (text, tail, attributes)."""
    out: list[tuple[str, str]] = []
    for name in sorted(doc.entries):
        low = name.lower()
        if low.startswith("contents/section"):
            continue
        if low.startswith("preview/") and low.endswith(".txt"):
            data = doc.entries[name]
            for enc in ("utf-8", "utf-16"):
                try:
                    out.append((name, data.decode(enc)))
                    break
                except UnicodeDecodeError:
                    pass
        elif low.endswith((".hpf", ".rdf")) or low.endswith(".xml"):
            try:
                root = parse_xml_safe(doc.entries[name], name)
            except (SecurityError, ValueError):
                continue
            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                for frag in (el.text, el.tail, *el.attrib.values()):
                    if frag and frag.strip():
                        out.append((name, frag))
    return out


def _is_preview_part(name: str) -> bool:
    return name.lower().startswith("preview/")


def _mask_other_parts(doc: Doc, types: set[str] | None, min_conf: str) -> tuple[int, list[str]]:
    """Mask PII in non-section parts: Preview/PrvText.txt and metadata XML (content.hpf etc.).

    Preview/PrvImage.png (page thumbnail) is dropped because it can show the original text.
    Returns (masked_count, removed_part_names).
    """
    count = 0
    removed: list[str] = []
    for name in list(doc.entries):
        low = name.lower()
        if low == "preview/prvimage.png" or (low.startswith("preview/") and low.endswith((".png", ".jpg", ".jpeg", ".bmp", ".gif"))):
            removed.append(name)
            continue
        if low.startswith("preview/"):
            # preview text cache can hold context-gated PII; it is regenerated by the editor
            removed.append(name)
        elif low.endswith((".hpf", ".rdf")) or (low.endswith(".xml") and not low.startswith("contents/section")):
            try:
                root = parse_xml_safe(doc.entries[name], name)
            except (SecurityError, ValueError):
                continue
            changed = False
            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                if el.text and el.text.strip():
                    new, n = _mask_text_string(el.text, types, min_conf, el.text)
                    if n:
                        el.text = new
                        count += n
                        changed = True
                if el.tail and el.tail.strip():
                    new, n = _mask_text_string(el.tail, types, min_conf, el.tail)
                    if n:
                        el.tail = new
                        count += n
                        changed = True
                for k, v in list(el.attrib.items()):
                    new, n = _mask_text_string(v, types, min_conf, v)
                    if n:
                        el.attrib[k] = new
                        count += n
                        changed = True
            if changed:
                doc.entries[name] = _serialize(root)
    for name in removed:
        doc.entries.pop(name, None)
    doc.ordered_names = [n for n in doc.ordered_names if n not in removed]
    return count, removed


def _package_contains_any(path: Path, needles: list[str]) -> list[str]:
    """Return needles that still appear in any text-like ZIP entry (utf-8/utf-16) or raw bytes."""
    found: list[str] = []
    if not needles:
        return found
    with zipfile.ZipFile(path) as zf:
        blobs: list[str] = []
        for info in zf.infolist():
            data = zf.read(info.filename)
            for enc in ("utf-8", "utf-16-le", "utf-16-be"):
                try:
                    blobs.append(data.decode(enc, errors="ignore"))
                except Exception:
                    pass
    for nd in needles:
        variants = {nd, re.sub(r"\D", "", nd)} - {""}
        for b in blobs:
            if any(v in b for v in variants if len(v) >= 6 or v == nd):
                found.append(nd)
                break
    return found


def _default_masked_path(hp: Path) -> Path:
    return _free_path(hp.with_name(hp.stem + "_masked.hwpx"))


@_guard
def submission_audit(
    file_path: str,
    masked_output_path: str | None = None,
    write_masked_copy: bool = False,
    detect_pii: bool = True,
    pii_types: list[str] | None = None,
    min_confidence: str = "medium",
    tolerance: float = 0,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Pre-submission audit: KS X 6101 structure, table arithmetic, unreplaced fields, broken images, PII."""
    hp = _input(file_path, E.HWPX_EXTENSIONS)
    before = _sha256(hp)
    try:
        tol = Decimal(str(tolerance))
    except InvalidOperation as exc:
        raise ToolError("INVALID_ARGUMENT", "tolerance must be a number.") from exc
    if not tol.is_finite() or tol < 0:
        raise ToolError("INVALID_ARGUMENT", "tolerance must be a finite number >= 0.")
    if min_confidence not in PII.CONF_RANK:
        raise ToolError("INVALID_ARGUMENT", "min_confidence must be low, medium or high.")
    types: set[str] | None = None
    if pii_types is not None:
        bad = [t for t in pii_types if t not in PII.PII_TYPES]
        if bad:
            raise ToolError("INVALID_ARGUMENT", "Unknown pii_types: " + ", ".join(bad) + ". Valid: " + ", ".join(PII.PII_TYPES))
        types = set(pii_types)
    want_copy = bool(masked_output_path) or bool(write_masked_copy)
    out_path: Path | None = None
    if want_copy:
        cand = masked_output_path if masked_output_path else str(_default_masked_path(hp))
        out_path = _output(cand, [hp], ".hwpx", overwrite)

    findings: list[dict[str, Any]] = []

    def add(code: str, severity: str, location: str, message: str, fix_hint: str, category: str = "structure", **extra: Any) -> None:
        f = {"code": code, "severity": severity, "category": category, "location": location,
             "message": message, "fix_hint": fix_hint}
        f.update(extra)
        findings.append(f)

    # 1. KS X 6101 structural gate (existing validator)
    v = E.validate_hwpx(str(hp))
    for i in v.get("issues", []):
        if i["code"] == "UNRESOLVED_PLACEHOLDER":
            continue  # handled by the unreplaced-field scan below (covers split runs too)
        findings.append({"code": i["code"], "severity": i["severity"], "category": "ks_x_6101",
                         "location": i["location"], "message": i["message"], "fix_hint": i["fix_hint"]})

    try:
        doc = load_doc(hp)
    except ToolError as exc:
        errors = sum(1 for f in findings if f["severity"] == "error")
        return _finish({"ok": True, "file_path": str(hp), "gate_passed": False,
                        "summary": {"error_count": errors, "warning_count": len(findings) - errors},
                        "findings": findings, "notes": [exc.message]},
                       "Fix the structural errors first; content checks need a readable package.")

    # 2. table arithmetic
    arith = _arith_findings(doc, tol, lambda *a, **k: add(*a, category="arithmetic", **k))

    # 3. unreplaced fields
    paras = read_paragraphs(doc)
    unreplaced = 0
    for para in paras:
        text = para.text
        if not text:
            continue
        taken: list[tuple[int, int]] = []
        for kind, rx in _UNREPLACED_RES:
            for m in rx.finditer(text):
                if any(m.start() < e and s < m.end() for s, e in taken):
                    continue
                taken.append((m.start(), m.end()))
                unreplaced += 1
                sev = "error" if kind == "placeholder" else "warning"
                shown = _mask_text_string(m.group(0), None, "low", para.text + " " + para.context)[0]
                add("UNREPLACED_FIELD" if kind == "placeholder" else ("POSSIBLE_UNREPLACED_FIELD" if kind == "weak_placeholder" else "BLANK_MARKER"), sev, para.location,
                    "Unreplaced field '" + shown + "' remains." if kind == "placeholder" else ("Possible unreplaced field '" + shown + "' remains." if kind == "weak_placeholder" else "Blank marker '" + shown + "' remains."),
                    "Fill the field (hwpx_fill / hwpx_batch_fill) or delete the marker.", category="fields")

    # 4. broken images
    broken = 0
    for name, data in sorted(doc.entries.items()):
        if not name.lower().startswith("bindata/"):
            continue
        prob = _image_problem(name, data)
        if prob:
            broken += 1
            add("BROKEN_IMAGE", "error", name, "Embedded image '" + name + "': " + prob + ".",
                "Replace the image with hwpx_fill(images=...) using a valid PNG/JPEG.", category="images")

    # 5. personal information
    pii_hits: list[dict[str, Any]] = []
    other_hits: list[dict[str, Any]] = []
    if detect_pii:
        pii_hits = _scan_pii(doc, types, min_confidence)
        for h in pii_hits:
            add("PII_DETECTED", "error", h["para"].location,
                "Possible personal information (" + h["type"] + ", " + h["confidence"] + "): " + h["masked"],
                "Mask it: re-run with write_masked_copy=true to write a masked copy, then review.",
                category="pii", pii_type=h["type"], confidence=h["confidence"], masked_preview=h["masked"])
        for part, frag in _other_part_texts(doc):
            for f in PII.scan_text(frag, frag, types):
                if PII.CONF_RANK[f.confidence] < PII.CONF_RANK.get(min_confidence, 1):
                    continue
                raw = frag[f.start:f.end]
                other_hits.append({"raw": raw, "type": f.type})
                hint = ("The masked copy drops Preview/* parts." if part.lower().startswith("preview/")
                        else "The masked copy masks metadata XML; review it before submission.")
                add("PII_DETECTED", "error", part,
                    "Possible personal information (" + f.type + ", " + f.confidence + ") outside the document body: " + PII.mask_value(raw, f.type),
                    hint, category="pii", pii_type=f.type, confidence=f.confidence,
                    masked_preview=PII.mask_value(raw, f.type))

    masked_info: dict[str, Any] | None = None
    if out_path is not None:
        by_para: dict[int, list[dict[str, Any]]] = {}
        for h in pii_hits:
            by_para.setdefault(id(h["para"].elem), []).append(h)
        changed: set[str] = set()
        count = 0
        for group in by_para.values():
            para = group[0]["para"]
            n = _mask_paragraph(para, group)
            if n:
                count += n
                changed.add(_section_of(doc, para.elem))
        raw_values = [h["raw"] for h in pii_hits] + [h["raw"] for h in other_hits]
        if detect_pii:
            other_count, removed_parts = _mask_other_parts(doc, types, min_confidence)
        else:
            other_count, removed_parts = 0, []
        count += other_count
        save_doc(doc, out_path, changed)
        # verify by re-opening the masked copy: section scan + raw-value search across ALL package parts
        re_doc = load_doc(out_path)
        remaining = _scan_pii(re_doc, types, min_confidence)
        remaining = [h for h in remaining if "*" not in h["para"].text[h["start"]:h["end"]]]
        leaked = _package_contains_any(out_path, raw_values)
        failed_spans = len(pii_hits) - (count - other_count)
        masked_info = {
            "output_path": str(out_path),
            "masked_count": count,
            "verified_clean": len(remaining) == 0 and not leaked and failed_spans <= 0,
            "remaining_after_mask": len(remaining),
            "raw_values_left_in_package": len(leaked),
            "masked_outside_sections": other_count,
            "removed_preview_parts": removed_parts,
            "unmasked_spans": max(failed_spans, 0),
        }

    by_cat: dict[str, int] = {}
    for f in findings:
        by_cat[f["category"]] = by_cat.get(f["category"], 0) + 1
    errors = sum(1 for f in findings if f["severity"] == "error")
    warnings = sum(1 for f in findings if f["severity"] == "warning")
    res: dict[str, Any] = {
        "ok": True,
        "file_path": str(hp),
        "gate_passed": errors == 0,
        "summary": {
            "error_count": errors,
            "warning_count": warnings,
            "by_category": by_cat,
            "tables_checked": arith["tables_checked"],
            "arithmetic_rows_checked": arith["rows_checked"],
            "unreplaced_fields": unreplaced,
            "broken_images": broken,
            "pii_findings": len(pii_hits) + len(other_hits),
        },
        "findings": findings,
        "input_unchanged": before == _sha256(hp),
    }
    if masked_info is not None:
        res["masked_copy"] = masked_info
    if masked_info is not None:
        step = "Review the masked copy (masked_copy.output_path); names and addresses written in words are not detected automatically."
    elif errors:
        step = "Fix each error using its fix_hint; for PII_DETECTED re-run with write_masked_copy=true, then audit again."
    elif warnings:
        step = "No blocking errors; review warnings before submission."
    else:
        step = "All checks passed."
    return _finish(res, step)


# ------------------------------------------------------------------ batch fill
def _read_rows(path: Path, sheet_name: str | None) -> tuple[list[str], list[dict[str, str]]]:
    if path.suffix.lower() == ".csv":
        grid = _read_csv(path)
    else:
        sheets, _notes = _read_xlsx(path, sheet_name)
        grid = sheets[0][1] if sheets else []
    header_i = None
    for i, row in enumerate(grid[:20]):
        if sum(1 for x in row if _norm(x)) >= 1:
            header_i = i
            break
    if header_i is None:
        raise ToolError("INVALID_ARGUMENT", "The data file has no header row.")
    headers = [str(h).strip() for h in grid[header_i]]
    rows: list[dict[str, str]] = []
    for row in grid[header_i + 1:]:
        if not any(_norm(x) for x in row):
            continue
        rows.append({h: (row[i] if i < len(row) else "") for i, h in enumerate(headers) if h})
        if len(rows) > MAX_BATCH_DOCS:
            raise ToolError("INVALID_ARGUMENT", "Too many data rows (max " + str(MAX_BATCH_DOCS) + ").")
    return [h for h in headers if h], rows


_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def crypto_token() -> str:
    return secrets.token_hex(4)


def _safe_name(s: str) -> str:
    s = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", s).strip().strip(".")
    s = s[:120] or "item"
    stem = s[:-5] if s.lower().endswith(".hwpx") else s
    if stem.split(".", 1)[0].upper() in _WIN_RESERVED:
        s = "_" + s
    return s


def _output_dir(path: Any, template: Path, create: bool = True) -> Path:
    if not isinstance(path, (str, os.PathLike)) or not str(path).strip():
        raise ToolError("OUTPUT_REQUIRED", "output_dir is required.")
    s = str(path)
    if ".." in s.replace("\\", "/").split("/"):
        raise SecurityError("PATH_TRAVERSAL", "Path traversal ('..') is forbidden.")
    d = Path(s).expanduser()
    d = d if d.is_absolute() else Path.cwd() / d
    if d.is_symlink():
        raise SecurityError("SYMLINK_FORBIDDEN", "Symlinks are not allowed for output_dir.")
    if not d.exists():
        if not d.parent.exists():
            raise ToolError("INVALID_ARGUMENT", "Parent of output_dir does not exist: " + str(d.parent))
        # validate parent via a probe file path
        validate_path(str(d.parent / "probe.hwpx"), must_exist=False, is_output=True, allowed_extensions=E.HWPX_EXTENSIONS)
        if create:
            d.mkdir()
        return d.resolve() if create else d
    if not d.is_dir():
        raise ToolError("INVALID_ARGUMENT", "output_dir is not a directory.")
    validate_path(str(d / "probe.hwpx"), must_exist=False, is_output=True, allowed_extensions=E.HWPX_EXTENSIONS)
    return d.resolve()


@_guard
def batch_fill(
    template_path: str,
    data_path: str,
    output_dir: str,
    filename_pattern: str | None = None,
    key_column: str | None = None,
    sheet_name: str | None = None,
    field_map: dict[str, str] | None = None,
    strict: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Generate one .hwpx per data row from a {{placeholder}} template (CSV or XLSX rows)."""
    tp = _input(template_path, E.HWPX_EXTENSIONS)
    dp = _input(data_path, DATA_EXTENSIONS)
    before = {str(tp): _sha256(tp), str(dp): _sha256(dp)}
    info = E.inspect_hwpx(str(tp))
    if not info.get("ok"):
        raise ToolError("INVALID_HWPX", str(info.get("message") or info.get("error")))
    placeholders: list[str] = list(info.get("placeholders") or [])
    markers: list[str] = list(info.get("repeating_markers") or [])

    headers, rows = _read_rows(dp, sheet_name)
    if not rows:
        raise ToolError("INVALID_ARGUMENT", "The data file has a header but no data rows.")
    fmap = dict(field_map or {})
    for ph, col in fmap.items():
        if col not in headers:
            raise ToolError("INVALID_ARGUMENT", "field_map column '" + col + "' not in data headers: " + ", ".join(headers))
    col_for = {ph: fmap.get(ph, ph) for ph in placeholders}
    missing_cols = sorted({c for c in col_for.values() if c not in headers})

    if key_column is not None and key_column not in headers:
        raise ToolError("KEY_COLUMN_NOT_FOUND", "key_column '" + key_column + "' not in data headers: " + ", ".join(headers))
    if filename_pattern:
        if "/" in filename_pattern or "\\" in filename_pattern:
            raise ToolError("INVALID_ARGUMENT", "filename_pattern must be a file name, not a path.")
        try:
            parsed = list(_string.Formatter().parse(filename_pattern))
        except ValueError as exc:
            raise ToolError("INVALID_ARGUMENT", "filename_pattern is malformed: " + str(exc)) from exc
        for _lit, fname, _spec, _conv in parsed:
            if fname is None:
                continue
            if not fname or any(ch in fname for ch in ".["):
                raise ToolError("INVALID_ARGUMENT", "filename_pattern fields must be plain column names.")
            if fname not in headers and fname != "_row":
                raise ToolError("INVALID_ARGUMENT", "filename_pattern field '" + fname + "' not in data headers.")
    od = _output_dir(output_dir, tp)

    outputs: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for i, row in enumerate(rows, start=1):
        values = {ph: row.get(col, "") for ph, col in col_for.items() if col in headers}
        if filename_pattern:
            try:
                fmt_row = dict(row)
                fmt_row["_row"] = i
                name = _string.Formatter().vformat(filename_pattern, (), fmt_row)
            except (KeyError, IndexError, ValueError) as exc:
                failures.append({"row": i, "error": "BAD_FILENAME_PATTERN", "message": str(exc)})
                continue
        elif key_column:
            name = tp.stem + "_" + str(row.get(key_column, ""))
        else:
            name = tp.stem + "_" + f"{i:03d}"
        name = _safe_name(name)
        if not name.lower().endswith(".hwpx"):
            name += ".hwpx"
        base = name
        k = 2
        while name in used_names:
            name = base[:-5] + "_" + str(k) + ".hwpx"
            k += 1
        used_names.add(name)
        target = od / name
        if target.resolve() == tp.resolve() or _same_file(target, tp):
            failures.append({"row": i, "error": "WOULD_OVERWRITE_SOURCE", "message": name})
            continue
        if target.exists() and not overwrite:
            failures.append({"row": i, "error": "OUTPUT_EXISTS", "message": name})
            continue
        if target.is_symlink():
            failures.append({"row": i, "error": "SYMLINK_FORBIDDEN", "message": name})
            continue
        if target.resolve().parent != od:
            failures.append({"row": i, "error": "PATH_TRAVERSAL", "message": name})
            continue
        tmp_target = target if not target.exists() else od / (".batch_tmp_" + crypto_token() + "_" + name)
        res = E.fill_hwpx(str(tp), str(tmp_target), values=values, strict=strict)
        if not res.get("ok"):
            failures.append({"row": i, "error": str(res.get("error")), "message": str(res.get("message", "")),
                             "unresolved_placeholders": res.get("unresolved_placeholders", [])})
            if tmp_target != target and tmp_target.exists():
                tmp_target.unlink()
            continue
        if tmp_target != target:
            os.replace(tmp_target, target)
        outputs.append({"row": i, "output_path": str(target),
                        "unresolved_placeholders": res.get("unresolved_placeholders", [])})

    res_out: dict[str, Any] = {
        "ok": True,
        "template_path": str(tp),
        "data_path": str(dp),
        "output_dir": str(od),
        "rows_total": len(rows),
        "generated_count": len(outputs),
        "failed_count": len(failures),
        "template_placeholders": placeholders,
        "missing_columns": missing_cols,
        "outputs": outputs,
        "failures": failures,
        "inputs_unchanged": before == {str(tp): _sha256(tp), str(dp): _sha256(dp)},
    }
    if markers:
        res_out["repeating_markers_note"] = "Template has repeating table markers " + ", ".join(markers) + "; batch_fill fills scalar placeholders only."
    if missing_cols and strict:
        step = "Some placeholder columns are missing from the data (missing_columns); add them or pass field_map, then re-run."
    elif failures:
        step = "Check failures; fix data or choose another output_dir / overwrite=true, then re-run."
    else:
        step = "Run hwpx_submission_audit on a sample of generated files before submission."
    return _finish(res_out, step)
