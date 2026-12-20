"""Security guards for hwpx-fill-mcp: path confinement, zip-bomb, XXE, and atomic writes."""

from __future__ import annotations

import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Callable

from lxml import etree

MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_ZIP_ENTRIES = 2000
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # 200 MB
MAX_COMPRESSION_RATIO = 100.0
MIN_RATIO_CHECK_BYTES = 10 * 1024  # Only check compression ratio above 10 KB

_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_DRIVE_REL_RE = re.compile(r"^[a-zA-Z]:(?![\\/])")
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_SYSTEM_SYMLINK_ROOTS = frozenset({"/tmp", "/var", "/etc", "/bin", "/sbin", "/lib", "/lib64"})

# Detect DOCTYPE / ENTITY in UTF-8/ASCII and UTF-16 LE/BE
_XXE_FORBIDDEN_ASCII_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XXE_FORBIDDEN_UTF16LE_RE = re.compile(
    rb"<\x00!\x00(?:[Dd]\x00[Oo]\x00[Cc]\x00[Tt]\x00[Yy]\x00[Pp]\x00[Ee]|[Ee]\x00[Nn]\x00[Tt]\x00[Ii]\x00[Tt]\x00[Yy])\x00"
)
_XXE_FORBIDDEN_UTF16BE_RE = re.compile(
    rb"\x00<\x00!(?:\x00[Dd]\x00[Oo]\x00[Cc]\x00[Tt]\x00[Yy]\x00[Pp]\x00[Ee]|\x00[Ee]\x00[Nn]\x00[Tt]\x00[Ii]\x00[Tt]\x00[Yy])"
)


class SecurityError(ValueError):
    """Raised when a file path, archive, or XML payload violates security policy."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


def _get_allowed_dirs() -> list[Path]:
    raw = os.environ.get("HWPX_ALLOWED_DIRS", "").strip()
    if not raw:
        return []
    dirs: list[Path] = []
    for part in raw.split(os.pathsep):
        part = part.strip()
        if not part:
            continue
        dirs.append(Path(part).expanduser().resolve())
    return dirs


def _is_link_or_junction(p: Path) -> bool:
    if p.is_symlink():
        return True
    is_junc = getattr(p, "is_junction", None)
    if callable(is_junc):
        try:
            if is_junc():
                return True
        except OSError:
            pass
    return False


def validate_path(
    raw_path: str | os.PathLike[str],
    *,
    must_exist: bool = True,
    is_output: bool = False,
    allowed_extensions: frozenset[str] | None = None,
) -> Path:
    """Validate file path against traversal, URLs, UNC, symlinks/junctions, extensions, and HWPX_ALLOWED_DIRS."""
    if not isinstance(raw_path, (str, os.PathLike)):
        raise SecurityError("INVALID_PATH", "Path must be a string.")
    s = str(raw_path).strip()
    if not s or "\x00" in s:
        raise SecurityError("INVALID_PATH", "Path is empty or contains null bytes.")

    # Reject URLs (http://, file://, ftp://, etc.)
    if _URL_SCHEME_RE.match(s):
        raise SecurityError("URL_PATH_FORBIDDEN", f"URL paths are not allowed: {s}")

    # Reject UNC / network paths
    if s.startswith("\\\\") or s.startswith("//"):
        raise SecurityError("UNC_PATH_FORBIDDEN", f"UNC/network paths are not allowed: {s}")

    # Reject Windows drive-relative paths (C:foo.hwpx) and NTFS ADS (file.hwpx:stream)
    if _DRIVE_REL_RE.match(s):
        raise SecurityError("INVALID_PATH", f"Drive-relative path is forbidden: {s}")
    colon_check = s[2:] if (len(s) >= 2 and s[1] == ":" and s[0].isalpha()) else s
    if ":" in colon_check:
        raise SecurityError("INVALID_PATH", f"Colon/ADS stream syntax is forbidden in path: {s}")

    # Reject explicit '..' traversal segments before resolving
    norm_parts = s.replace("\\", "/").split("/")
    if ".." in norm_parts:
        raise SecurityError("PATH_TRAVERSAL", f"Path traversal ('..') is forbidden: {s}")

    # Reject Windows reserved device names
    for seg in norm_parts:
        stem = seg.split(".", 1)[0].upper()
        if stem in _WIN_RESERVED_NAMES:
            raise SecurityError("INVALID_PATH", f"Reserved device name forbidden: {seg}")

    p = Path(s).expanduser()

    # Reject symlink/junction on target itself
    if _is_link_or_junction(p):
        raise SecurityError("SYMLINK_FORBIDDEN", f"Symlinks/junctions are not allowed: {s}")

    check_p = p if p.is_absolute() else Path.cwd() / p

    # Check symlinks in non-system ancestor directories (avoids false positives on macOS /tmp -> /private/tmp)
    for parent in [check_p, *check_p.parents]:
        if str(parent) in _SYSTEM_SYMLINK_ROOTS:
            continue
        if parent.exists() and _is_link_or_junction(parent):
            raise SecurityError("SYMLINK_FORBIDDEN", f"Symlink/junction in path ancestry is forbidden: {parent}")

    resolved = check_p.resolve()

    # Enforce allowed extensions if specified
    if allowed_extensions is not None:
        ext = resolved.suffix.lower()
        if ext not in allowed_extensions:
            raise SecurityError(
                "INVALID_EXTENSION",
                f"File extension '{ext or '(none)'}' is not allowed; expected one of {sorted(allowed_extensions)}.",
            )

    # Enforce HWPX_ALLOWED_DIRS if configured
    allowed_dirs = _get_allowed_dirs()
    if allowed_dirs:
        permitted = False
        for base in allowed_dirs:
            try:
                resolved.relative_to(base)
                permitted = True
                break
            except ValueError:
                continue
        if not permitted:
            raise SecurityError(
                "PATH_OUTSIDE_ALLOWED_DIRS",
                f"Path '{resolved}' is outside HWPX_ALLOWED_DIRS.",
            )

    if must_exist:
        if not resolved.exists():
            raise SecurityError("FILE_NOT_FOUND", f"File does not exist: {resolved}")
        if not resolved.is_file():
            raise SecurityError("NOT_A_FILE", f"Path is not a regular file: {resolved}")
        size = resolved.stat().st_size
        if size > MAX_FILE_BYTES:
            raise SecurityError(
                "FILE_TOO_LARGE",
                f"File size ({size} bytes) exceeds maximum allowed {MAX_FILE_BYTES} bytes (50 MB).",
            )
    elif is_output:
        if resolved.exists() and resolved.is_dir():
            raise SecurityError("OUTPUT_IS_DIR", f"Output path is a directory: {resolved}")
        if not resolved.parent.exists():
            raise SecurityError(
                "OUTPUT_DIR_MISSING",
                f"Output parent directory does not exist: {resolved.parent}",
            )

    return resolved


def _validate_zip_entry_name(name: str) -> None:
    if not name or "\x00" in name:
        raise SecurityError("ZIP_SLIP", f"Invalid ZIP entry name: {name!r}")
    if name.startswith("/") or name.startswith("\\") or ":" in name:
        raise SecurityError("ZIP_SLIP", f"Absolute or drive-prefixed path in ZIP entry: {name}")
    parts = name.replace("\\", "/").split("/")
    if ".." in parts:
        raise SecurityError("ZIP_SLIP", f"Path traversal in ZIP entry: {name}")


def safe_read_zip_entries(
    file_path: Path,
) -> tuple[list[zipfile.ZipInfo], dict[str, bytes]]:
    """Safely read a ZIP/HWPX archive with streaming zip-bomb, zip-slip, and duplicate-entry checks."""
    size = file_path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise SecurityError(
            "FILE_TOO_LARGE",
            f"Archive size ({size} bytes) exceeds 50 MB limit.",
        )

    try:
        zf = zipfile.ZipFile(file_path, "r")
    except zipfile.BadZipFile as exc:
        raise SecurityError("ZIP_CORRUPT", f"Not a valid ZIP/HWPX archive: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise SecurityError(
                "ZIP_BOMB_ENTRIES",
                f"Archive contains {len(infos)} entries, exceeding limit of {MAX_ZIP_ENTRIES}.",
            )

        entries: dict[str, bytes] = {}
        total_uncompressed = 0
        chunk_size = 64 * 1024

        for info in infos:
            _validate_zip_entry_name(info.filename)
            if info.is_dir():
                continue

            if info.filename in entries:
                raise SecurityError(
                    "ZIP_DUPLICATE_ENTRY",
                    f"Duplicate ZIP entry detected (smuggling risk): '{info.filename}'.",
                )

            if info.file_size > MAX_UNCOMPRESSED_BYTES:
                raise SecurityError(
                    "ZIP_BOMB_SIZE",
                    f"Entry '{info.filename}' declares {info.file_size} bytes (> 200 MB limit).",
                )
            if (
                info.file_size >= MIN_RATIO_CHECK_BYTES
                and info.compress_size > 0
                and (info.file_size / info.compress_size) > MAX_COMPRESSION_RATIO
            ):
                ratio = info.file_size / info.compress_size
                raise SecurityError(
                    "ZIP_BOMB_RATIO",
                    f"Entry '{info.filename}' compression ratio ({ratio:.1f}x) exceeds {MAX_COMPRESSION_RATIO}x limit.",
                )

            # Stream read actual decompressed bytes to guard against spoofed headers
            chunks: list[bytes] = []
            entry_bytes = 0
            try:
                with zf.open(info, "r") as stream:
                    while True:
                        chunk = stream.read(chunk_size)
                        if not chunk:
                            break
                        entry_bytes += len(chunk)
                        total_uncompressed += len(chunk)
                        if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
                            raise SecurityError(
                                "ZIP_BOMB_TOTAL",
                                f"Total uncompressed size exceeds {MAX_UNCOMPRESSED_BYTES} bytes (200 MB).",
                            )
                        if entry_bytes >= MIN_RATIO_CHECK_BYTES:
                            if info.compress_size <= 0:
                                raise SecurityError(
                                    "ZIP_BOMB_RATIO",
                                    f"Entry '{info.filename}' has zero compress_size with {entry_bytes} decompressed bytes.",
                                )
                            ratio = entry_bytes / info.compress_size
                            if ratio > MAX_COMPRESSION_RATIO:
                                raise SecurityError(
                                    "ZIP_BOMB_RATIO",
                                    f"Streamed compression ratio ({ratio:.1f}x) for '{info.filename}' exceeds {MAX_COMPRESSION_RATIO}x.",
                                )
                        chunks.append(chunk)
            except zipfile.BadZipFile as exc:
                raise SecurityError("ZIP_CORRUPT", f"Corrupt entry '{info.filename}': {exc}") from exc

            entries[info.filename] = b"".join(chunks)

    return infos, entries


def parse_xml_safe(data: bytes, part_name: str = "<xml>") -> etree._Element:
    """Parse XML bytes strictly forbidding DOCTYPE/ENTITY (XXE, UTF-8 & UTF-16) and external network access."""
    if (
        _XXE_FORBIDDEN_ASCII_RE.search(data)
        or _XXE_FORBIDDEN_UTF16LE_RE.search(data)
        or _XXE_FORBIDDEN_UTF16BE_RE.search(data)
    ):
        raise SecurityError(
            "XXE_FORBIDDEN",
            f"Forbidden DOCTYPE/ENTITY declaration detected in '{part_name}'.",
        )
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        recover=False,
    )
    try:
        return etree.fromstring(data, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise ValueError(f"Malformed XML in '{part_name}': {exc}") from exc


def atomic_write_file(output_path: Path, writer: Callable[[Path], None]) -> None:
    """Write output atomically via a temp file in the destination directory."""
    fd, tmp_name = tempfile.mkstemp(
        prefix=".hwpx_tmp_",
        suffix=".hwpx",
        dir=str(output_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        writer(tmp_path)
        os.replace(tmp_path, output_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
