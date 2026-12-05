"""Safe ZIP extraction and CSV/XLSX parsing. Everything is kept in memory."""
import csv
import datetime as dt
import io
import zipfile
from dataclasses import dataclass

from openpyxl import load_workbook

MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024
MAX_FILES = 50
SUPPORTED_EXT = (".csv", ".xlsx")


class FileError(ValueError):
    pass


@dataclass
class ParsedFile:
    name: str
    columns: list
    rows: list  # list of list[str], same length as columns

    def samples(self, n=3, scan=200):
        out = []
        for i in range(len(self.columns)):
            seen = []
            for row in self.rows[:scan]:
                v = row[i]
                if v and v not in seen:
                    seen.append(v)
                    if len(seen) == n:
                        break
            out.append(seen)
        return out


def _clean_columns(header):
    cols, used = [], set()
    for i, h in enumerate(header):
        name = (h or "").strip() or f"column_{i + 1}"
        base, k = name, 2
        while name in used:
            name, k = f"{base}_{k}", k + 1
        used.add(name)
        cols.append(name)
    return cols


def _finish(name, header, body):
    columns = _clean_columns(header)
    n = len(columns)
    rows = []
    for r in body:
        r = [(c or "").strip() for c in r][:n]
        r += [""] * (n - len(r))
        if any(r):
            rows.append(r)
    return ParsedFile(name=name, columns=columns, rows=rows)


def parse_csv(name, raw: bytes) -> ParsedFile:
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        delimiter = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise FileError(f"{name} is empty.")
    return _finish(name, header, reader)


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, dt.datetime):
        return v.isoformat(sep=" ") if (v.hour or v.minute or v.second) else v.date().isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def parse_xlsx(name, raw: bytes) -> ParsedFile:
    try:
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception:
        raise FileError(f"{name} is not a valid .xlsx file.")
    try:
        it = wb.worksheets[0].iter_rows(values_only=True)
        try:
            header = [_cell(c) for c in next(it)]
        except StopIteration:
            raise FileError(f"{name} is empty.")
        body = ([_cell(c) for c in row] for row in it)
        return _finish(name, header, body)
    finally:
        wb.close()


def read_zip(data: bytes) -> list:
    if len(data) > MAX_ZIP_BYTES:
        raise FileError("The ZIP is larger than 50 MB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise FileError("That file is not a valid ZIP archive.")
    out, total = [], 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        path = info.filename.replace("\\", "/")
        parts = path.split("/")
        if path.startswith("/") or ".." in parts:
            raise FileError(f"Unsafe path in ZIP: {info.filename}")
        base = parts[-1]
        if parts[0] == "__MACOSX" or base.startswith(".") or base.startswith("~$"):
            continue
        if not base.lower().endswith(SUPPORTED_EXT):
            continue
        if len(out) >= MAX_FILES:
            raise FileError(f"The ZIP has more than {MAX_FILES} data files.")
        with zf.open(info) as fh:
            raw = fh.read(MAX_UNZIPPED_BYTES - total + 1)
        total += len(raw)
        if total > MAX_UNZIPPED_BYTES:
            raise FileError("The ZIP expands to more than 200 MB.")
        parser = parse_csv if base.lower().endswith(".csv") else parse_xlsx
        out.append(parser(path, raw))
    if not out:
        raise FileError("No .csv or .xlsx files found in the ZIP.")
    return out
