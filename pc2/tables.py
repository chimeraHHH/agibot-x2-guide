"""读店方的 Excel / CSV。只用标准库，机器人上不需要装任何表格软件。"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_MAX = 20 * 1024 * 1024


def _cell(value) -> str:
    value = "" if value is None else str(value).strip()
    return value[:-2] if re.fullmatch(r"-?\d+\.0", value) else value


def _title(cell) -> str:
    return re.sub(r"[\s*（(].*$", "", _cell(cell))


def _records(rows: list[list[str]], known=()) -> list[dict]:
    """首个非空行作表头；# 开头的行和空行跳过。每条记录带原始行号，报错时能指到行。

    收银系统导出的表头上面常有标题和导出时间，所以先在前面十几行里找认得出两个以上列名的那一行。
    """
    head, out = None, []
    start = next((n for n, row in enumerate(rows[:15], 1) if len({_title(c) for c in row} & set(known)) >= 2), 1)
    for n, row in enumerate(rows, 1):
        row = [_cell(c) for c in row]
        if n < start or not any(row) or row[0].startswith("#"):
            continue
        if head is None:
            head = [_title(c) for c in row]
            continue
        rec = {h: (row[i] if i < len(row) else "") for i, h in enumerate(head) if h}
        rec["_row"] = n
        out.append(rec)
    return out


def csv_rows(path: Path) -> list[list[str]]:
    raw = path.read_bytes()
    for enc in ("utf-16",) * (raw[:2] in (b"\xff\xfe", b"\xfe\xff")) + ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{path.name} 编码无法识别，请另存为 UTF-8 CSV")
    top = "".join(text.splitlines()[:20])
    return list(csv.reader(io.StringIO(text), delimiter="\t" if top.count("\t") > top.count(",") else ","))


def read_csv(path: Path, known=()) -> list[dict]:
    return _records(csv_rows(path), known)


def _col(ref: str) -> int:
    n = 0
    for c in re.match(r"[A-Z]+", ref)[0]:
        n = n * 26 + ord(c) - 64
    return n - 1


def xlsx_rows(path: Path) -> dict[str, list[list[str]]]:
    out = {}
    if not zipfile.is_zipfile(path):
        raise ValueError("不是 .xlsx 文件。旧版 .xls 请用表格软件另存为 .xlsx 或 .csv")
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > _MAX:
            raise ValueError("Excel 文件过大")
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        for sheet in ET.fromstring(z.read("xl/workbook.xml")).find("m:sheets", _NS):
            target = rels[sheet.get(_REL)].lstrip("/")
            target = target if target.startswith("xl/") else "xl/" + target
            rows: list[list[str]] = []
            for row in ET.fromstring(z.read(target)).iter(f"{{{_NS['m']}}}row"):
                cells: list[str] = []
                for c in row.findall("m:c", _NS):
                    i = _col(c.get("r")) if c.get("r") else len(cells)
                    v = c.find("m:v", _NS)
                    if c.get("t") == "s" and v is not None:
                        text = shared[int(v.text)]
                    elif c.get("t") == "inlineStr":
                        text = "".join(t.text or "" for t in c.iter(f"{{{_NS['m']}}}t"))
                    else:
                        text = v.text if v is not None else ""
                    cells += [""] * (i - len(cells)) + [text]
                want = int(row.get("r") or len(rows) + 1)
                rows += [[]] * (want - 1 - len(rows)) + [cells]
            out[sheet.get("name")] = [r or [""] for r in rows]
    return out


def read_xlsx(path: Path, known=()) -> dict[str, list[dict]]:
    return {name: _records(rows, known) for name, rows in xlsx_rows(path).items()}


def write_csv(path: Path, rows: list[list[str]]) -> None:
    """整行照抄，行号不变，报错时还能对上原来的表。"""
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)


def split(value: str) -> list[str]:
    return [p for p in re.split(r"[、,，;；|/\s]+", value or "") if p]
