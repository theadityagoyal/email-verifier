"""Shared, positional CSV and Excel parsing for verification and export."""
import codecs
import csv
import io
import os
import re
from zipfile import ZipFile, is_zipfile
from pathlib import Path

import pandas as pd

from models.tenant import current_org

# The project root is bind-mounted at /app in Compose; the container root is ephemeral.
UPLOAD_BASE_DIR = Path(__file__).resolve().parents[1] / "uploads_data"


def upload_directory():
    org = current_org.get()
    # Keep historical paths for the migrated organization.
    return UPLOAD_BASE_DIR if org in (None, 1) else UPLOAD_BASE_DIR / f"org-{org}"


def local_upload_path(folder, filename):
    for part in (folder, filename):
        if not part or part in {".", ".."} or "/" in part or chr(92) in part:
            raise ValueError("Invalid upload path")
    return upload_directory() / folder / filename


SUPPORTED_EXTENSIONS = [".csv", ".xlsx", ".xls"]

# Encodings tried in order for CSV files that aren't valid UTF-8.
_CSV_ENCODINGS = ["utf-8-sig", "cp1252", "latin-1"]


class FileReadError(ValueError):
    """Raised when an uploaded file can't be parsed into a DataFrame.
    Callers (API endpoints, background jobs) are responsible for turning
    this into whatever error shape they need (HTTPException, job failure, ...)."""
    pass


def is_supported_filename(filename: str) -> bool:
    filename_lower = (filename or "").lower()
    return any(filename_lower.endswith(ext) for ext in SUPPORTED_EXTENSIONS)


def sanitize_filename(filename: str) -> str:
    """
    Sanitize a client-provided filename for safe filesystem use.

    - Strips any path components (dirname, .., /, \\)
    - Keeps only the basename
    - Removes control characters and other unsafe chars
    - Limits length to 255 chars (common FS limit)
    - Falls back to "upload" if result is empty

    This is intentionally strict — the original filename is stored in the
    Job record (job.file_name) for display/download purposes, but the
    actual file on disk uses this sanitized version.
    """
    if not filename:
        return "upload"

    # Get basename only — strips any path separators and .. sequences
    basename = os.path.basename(filename)

    # Replace any remaining non-printable/control chars and path separators
    # with underscore. Keep alphanumeric, dot, hyphen, underscore.
    # Also strip leading dots (hidden files).
    sanitized = re.sub(r'[^\w.\-]', '_', basename).lstrip('.')

    # Limit length (most filesystems have 255 byte/char limit per component)
    if len(sanitized) > 255:
        name, ext = os.path.splitext(sanitized)
        sanitized = name[:255 - len(ext)] + ext

    return sanitized or "upload"


# Bound both source dimensions and the expanded XLSX archive before allocating a frame.
MAX_ROWS = 1_048_576
MAX_COLUMNS = 4096
MAX_CELLS = 10_000_000
MAX_EXPANDED = 256 * 1024 * 1024


def _check_shape(rows, columns):
    if rows > MAX_ROWS or columns > MAX_COLUMNS or rows * columns > MAX_CELLS:
        raise FileReadError("Spreadsheet exceeds the row, column or cell limit.")


def _check_workbook(content):
    data = io.BytesIO(content)
    if not is_zipfile(data):
        # xlrd can read the first sheet on demand without constructing a DataFrame.
        import xlrd
        with xlrd.open_workbook(file_contents=content, on_demand=True) as book:
            first = book.sheet_by_index(0)
            _check_shape(first.nrows, first.ncols)
        return
    from defusedxml.ElementTree import iterparse
    from openpyxl.utils.cell import coordinate_to_tuple
    with ZipFile(data) as archive:
        entries = archive.infolist()
        if len(entries) > 10000 or sum(i.file_size for i in entries) > MAX_EXPANDED:
            raise FileReadError("Expanded Excel workbook exceeds the size limit.")
        for entry in entries:
            if not (entry.filename.startswith("xl/worksheets/") and entry.filename.endswith(".xml")):
                continue
            with archive.open(entry) as sheet:
                # Excel dimensions can be absent or inaccurate. Inspect actual sparse coordinates.
                rows = width = cells = 0
                for event, elem in iterparse(sheet, events=("start", "end"), forbid_dtd=True):
                    tag = elem.tag.rsplit("}", 1)[-1]
                    if event == "end":
                        elem.clear()
                        continue
                    if tag == "row":
                        rows = max(rows + 1, int(elem.get("r", 0)))
                        cells = 0
                    elif tag == "c":
                        cells += 1
                        row, col = coordinate_to_tuple(elem.get("r")) if elem.get("r") else (rows, cells)
                        width = max(width, col, cells)
                        _check_shape(max(rows, row), width)


class SheetRows:
    """Replayable rows for column detection and exports without buffering CSV rows."""

    def __init__(self, source):
        self.source = source
        self.header = next(self._records(), None)
        if self.header is None:
            raise FileReadError("File is empty.")
        _check_shape(1, len(self.header))

    def _records(self):
        try:
            rows = iter(self.source())
            for row in rows:
                # A comma-only header still names positional columns.
                if (isinstance(row, list) and len(row) > 1) or any(cell.strip() for cell in row):
                    yield list(row)
                    break
            yield from rows
        except csv.Error as exc:
            raise FileReadError("Malformed CSV: check quoting and field lengths.") from exc

    def __iter__(self):
        records = self._records()
        next(records)
        for i, row in enumerate(records, 2):
            _check_shape(i, len(self.header))
            if len(row) > len(self.header):
                raise FileReadError(f"Row {i} has extra columns. Quote cells containing commas.")
            yield row


def sheet_rows(content: bytes, filename: str) -> SheetRows:
    name = (filename or "").lower()
    if name.endswith(".csv"):
        for encoding in _CSV_ENCODINGS:
            try:
                decoder = codecs.getincrementaldecoder(encoding)()
                for offset in range(0, len(content), 65536):
                    decoder.decode(content[offset:offset + 65536])
                decoder.decode(b"", final=True)
                break
            except UnicodeDecodeError:
                continue

        def records():
            with io.TextIOWrapper(io.BytesIO(content), encoding=encoding, newline="") as stream:
                yield from csv.reader(stream, strict=True)

        return SheetRows(records)
    if name.endswith((".xlsx", ".xls")):
        try:
            _check_workbook(content)
            frame = pd.read_excel(io.BytesIO(content), header=None, dtype=str, keep_default_na=False)
        except FileReadError:
            raise
        except Exception as exc:
            raise FileReadError("Could not read this Excel workbook.") from exc
        return SheetRows(lambda: frame.itertuples(index=False, name=None))
    raise FileReadError(f"Unsupported file format. Only {', '.join(SUPPORTED_EXTENSIONS)} accepted.")


def read_upload_file(content: bytes, filename: str) -> pd.DataFrame:
    rows = sheet_rows(content, filename)
    # Give duplicate labels unique internal names. Exports keep the original header.
    columns = []
    used = set()
    suffixes = {}
    for name in rows.header:
        label = name
        suffix = suffixes.get(name, 1)
        while label in used:
            label = f"{name}.{suffix}"
            suffix += 1
        suffixes[name] = suffix
        columns.append(label)
        used.add(label)
    return pd.DataFrame.from_records(
        (row if len(row) == len(columns) else list(row) + [""] * (len(columns) - len(row))
         for row in rows if row),
        columns=columns,
    )
