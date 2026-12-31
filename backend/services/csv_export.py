"""CSV output shared by workspace and developer APIs."""
import csv
from pathlib import Path
from tempfile import SpooledTemporaryFile
from urllib.parse import quote

from fastapi.responses import Response, StreamingResponse
from utils.file_utils import sanitize_filename


def csv_attachment(filename):
    stem = Path(sanitize_filename(filename)).stem or "upload"
    name = stem + ".csv"
    if name.isascii():
        return f'attachment; filename="{name}"'
    return "attachment; filename=export.csv; filename*=UTF-8''" + quote(name, safe="")


def spreadsheet_cell(value):
    """Neutralize formulas in untrusted text without converting numeric cells."""
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def safe_record(row):
    return {key: spreadsheet_cell(value) for key, value in row.items()}


async def _csv_export(db, statement, fields, serialize, filename, scalar):
    # Finish the cursor first and spill large exports to disk, keeping RAM bounded.
    output = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+", encoding="utf-8", newline="")
    try:
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        result = await db.stream(statement.execution_options(yield_per=500))
        try:
            async for batch in (result.scalars() if scalar else result).partitions(500):
                writer.writerows(safe_record(serialize(item)) for item in batch)
        finally:
            await result.close()
        small = output.tell() <= 256 * 1024
        output.seek(0)
    except BaseException:
        output.close()
        raise

    headers = {"Content-Disposition": csv_attachment(filename), "Cache-Control": "no-store"}
    if small:
        with output:
            return Response(output.read(), media_type="text/csv", headers=headers)

    def chunks():
        with output:
            while part := output.read(65536):
                yield part

    return StreamingResponse(chunks(), media_type="text/csv", headers=headers)
