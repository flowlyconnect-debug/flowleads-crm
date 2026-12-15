"""Reads an uploaded table (CSV or Excel .xlsx) the way people really save them.

CSV: semicolon, comma or tab; UTF-8, UTF-16 ("Unicode text") or Windows-1252;
any line ending; Excel's "sep=;" line; title rows above the header.
XLSX: the first sheet with content, read with the standard library only.

Every row remembers its number in the file (`FileRow.line`), so an error message
points to the same row the user sees in Excel."""

from __future__ import annotations

import codecs
import csv
import io
import re
import zipfile
from datetime import datetime, timedelta
from xml.etree import ElementTree

MAX_FILE_BYTES = 5 * 1024 * 1024
_MAX_UNZIPPED = 60 * 1024 * 1024
_MAX_COLUMNS = 200
_HEADER_SEARCH_ROWS = 10
_DELIMITERS = (";", ",", "\t")

# the default (128 kB) raised a bare csv.Error on one long cell
csv.field_size_limit(MAX_FILE_BYTES)


class TableFileError(ValueError):
    """Message is shown to the user."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class FileRow(dict):
    """{column: text} of one row; `line` = its row number in the file."""

    line: int = 0


def read_upload(upload) -> bytes:
    """The uploaded file's bytes. Too big is an error: cutting the file would
    silently lose its last rows."""
    data = upload.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise TableFileError("Tiedosto on liian suuri (enintään 5 Mt). Jaa se pienempiin osiin.")
    return data


def read_table(data: bytes, column_for) -> tuple[list[str], list[str | None], list[FileRow]]:
    """(header cells, their columns, rows). `column_for(header cell)` gives the
    canonical column name or None. The header is the row with the most known
    columns among the first rows."""
    if not data or not data.strip():
        raise TableFileError("Tiedosto on tyhjä.")

    if data.startswith(b"PK\x03\x04"):
        grids = [_xlsx_grid(data)]
    elif data.startswith(b"\xd0\xcf\x11\xe0"):
        raise TableFileError(
            "Vanhaa Excel-muotoa (.xls) tai salasanalla suojattua tiedostoa ei voi lukea. "
            "Tallenna tiedosto muodossa .xlsx tai CSV."
        )
    else:
        grids = _csv_grids(_decode(data))

    best = None  # (known columns, grid, position of the header)
    for grid in grids:
        filled = [i for i, (_, cells) in enumerate(grid) if any(cells)][:_HEADER_SEARCH_ROWS]
        for position in filled:
            known = len({column_for(cell) for cell in grid[position][1] if cell} - {None})
            if best is None or known > best[0]:
                best = (known, grid, position)
    if best is None:
        raise TableFileError("Tiedosto on tyhjä.")

    _, grid, position = best
    header = grid[position][1]
    columns = [column_for(cell) if cell else None for cell in header]
    rows: list[FileRow] = []
    for line, cells in grid[position + 1 :]:
        if not any(cells):
            continue
        row = FileRow()
        row.line = line
        for column, cell in zip(columns, cells):
            # first matching column wins when two headers map to the same field
            if column and cell and column not in row:
                row[column] = cell
        rows.append(row)
    return header, columns, rows


# --- CSV ----------------------------------------------------------------------


def _decode(data: bytes) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
    return text.replace("\x00", "")  # Postgres refuses NUL characters


def _csv_grids(text: str) -> list[list[tuple[int, list[str]]]]:
    """The file split with each possible delimiter; the caller picks the one
    whose header makes sense."""
    hint = re.match(r"\s*\"?sep=(.)\"?[^\S\r\n]*(?:\r\n|\r|\n)", text, re.IGNORECASE)
    if hint:
        text = text[hint.end() :]  # Excel does not show this line, so it has no row number
    delimiters = (hint.group(1),) if hint else _DELIMITERS
    grids = []
    for delimiter in delimiters:
        # newline="" keeps \r, \n and \r\n for the csv module to handle
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        try:
            grids.append([(n, [cell.strip() for cell in cells]) for n, cells in enumerate(reader, start=1)])
        except csv.Error:
            continue
    if not grids:
        raise TableFileError("Tiedostoa ei voitu lukea CSV-muodossa. Tallenna se uudelleen muodossa .xlsx tai CSV UTF-8.")
    return grids


# --- XLSX ---------------------------------------------------------------------


def _xlsx_grid(data: bytes) -> list[tuple[int, list[str]]]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > _MAX_UNZIPPED:
                raise TableFileError("Excel-tiedosto on liian suuri. Jaa se pienempiin osiin.")
            names = set(archive.namelist())
            if "xl/workbook.xml" not in names:
                raise TableFileError("Tiedosto ei ole Excel-taulukko (.xlsx) eikä CSV.")
            strings = _shared_strings(archive) if "xl/sharedStrings.xml" in names else []
            formats = _cell_formats(archive) if "xl/styles.xml" in names else []
            epoch, sheets = _workbook(archive)
            for sheet in sheets:
                if sheet not in names:
                    continue
                grid = _sheet_grid(_xml(archive, sheet), strings, formats, epoch)
                if any(any(cells) for _, cells in grid):
                    return grid
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, ValueError, IndexError, RuntimeError) as exc:
        if isinstance(exc, TableFileError):
            raise
        raise TableFileError("Excel-tiedostoa ei voitu lukea. Tallenna se uudelleen muodossa .xlsx tai CSV.") from exc
    raise TableFileError("Tiedosto on tyhjä.")


def _xml(archive: zipfile.ZipFile, name: str):
    content = archive.read(name)
    if b"<!DOCTYPE" in content[:2000]:  # Excel never writes one; blocks entity tricks
        raise TableFileError("Excel-tiedostoa ei voitu lukea.")
    root = ElementTree.fromstring(content)
    for element in root.iter():  # names without their namespace
        element.tag = element.tag.rsplit("}", 1)[-1]
    return root


def _text(element) -> str:
    """Text of a string item, without phonetic hints (rPh)."""
    parts = []
    for child in element:
        if child.tag == "t":
            parts.append(child.text or "")
        elif child.tag == "r":
            parts.extend(t.text or "" for t in child if t.tag == "t")
    return "".join(parts)


def _shared_strings(archive) -> list[str]:
    return [_text(item) for item in _xml(archive, "xl/sharedStrings.xml") if item.tag == "si"]


def _workbook(archive) -> tuple[datetime, list[str]]:
    """(date epoch, visible sheets' file names in order)."""
    workbook = _xml(archive, "xl/workbook.xml")
    properties = workbook.find("workbookPr")
    is_1904 = properties is not None and properties.get("date1904") in ("1", "true")
    targets = {
        rel.get("Id"): rel.get("Target", "") for rel in _xml(archive, "xl/_rels/workbook.xml.rels")
    }
    sheets = []
    for sheet in workbook.iter("sheet"):
        if sheet.get("state", "visible") != "visible":
            continue
        rel_id = next((value for key, value in sheet.attrib.items() if key.endswith("}id")), None)
        target = targets.get(rel_id, "")
        sheets.append(target.lstrip("/") if target.startswith("/") else f"xl/{target}")
    return (datetime(1904, 1, 1) if is_1904 else datetime(1899, 12, 30)), sheets


def _cell_formats(archive) -> list[str]:
    """Per cell style: "date", "percent" or ""."""
    styles = _xml(archive, "xl/styles.xml")
    custom = {int(f.get("numFmtId", 0)): f.get("formatCode", "") for f in styles.iter("numFmt")}

    def kind(number: int) -> str:
        if number in custom:
            code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", custom[number]).lower()
            if "%" in code:
                return "percent"
            return "date" if re.search(r"[dy]", code) else ""
        if 14 <= number <= 17 or number == 22:
            return "date"
        return "percent" if number in (9, 10) else ""

    cell_xfs = styles.find("cellXfs")
    return [kind(int(xf.get("numFmtId", 0))) for xf in cell_xfs] if cell_xfs is not None else []


def _sheet_grid(sheet, strings, formats, epoch) -> list[tuple[int, list[str]]]:
    grid = []
    line = 0
    for row in sheet.iter("row"):
        line = int(row.get("r") or line + 1)
        cells: list[str] = []
        for cell in row:
            if cell.tag != "c":
                continue
            index = _column_index(cell.get("r")) if cell.get("r") else len(cells)
            if index >= _MAX_COLUMNS:
                break
            cells.extend([""] * (index + 1 - len(cells)))
            cells[index] = _cell_text(cell, strings, formats, epoch).replace("\x00", "").strip()
        grid.append((line, cells))
    return grid


def _column_index(reference: str) -> int:
    index = 0
    for letter in re.match(r"[A-Z]+", reference).group():
        index = index * 26 + ord(letter) - 64
    return index - 1


def _cell_text(cell, strings, formats, epoch) -> str:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inline = cell.find("is")
        return _text(inline) if inline is not None else ""
    value = cell.findtext("v") or ""
    if not value or kind == "e":  # #N/A and other formula errors count as empty
        return ""
    if kind == "s":
        return strings[int(value)]
    if kind != "n":
        return value
    number = float(value)
    style = int(cell.get("s", 0))
    form = formats[style] if style < len(formats) else ""
    if form == "date" and 0 < number < 2958466:
        return (epoch + timedelta(days=number)).strftime("%Y-%m-%d")
    if form == "percent":
        return f"{number * 100:g}%"
    return str(int(number)) if number == int(number) else repr(number)
