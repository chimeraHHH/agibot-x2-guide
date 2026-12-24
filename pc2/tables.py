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


def _records(rows: list[list[str]]) -> list[dict]:
    """首个非空行作表头；# 开头的行和空行跳过。每条记录带原始行号，报错时能指到行。"""
    head, out = None, []
    for n, row in enumerate(rows, 1):
        row = [_cell(c) for c in row]
        if not any(row) or row[0].startswith("#"):
            continue
        if head is None:
            head = [re.sub(r"[\s*（(].*$", "", c) for c in row]
            continue
        rec = {h: (row[i] if i < len(row) else "") for i, h in enumerate(head) if h}
        rec["_row"] = n
        out.append(rec)
    return out


def read_csv(path: Path) -> list[dict]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{path.name} 编码无法识别，请另存为 UTF-8 CSV")
    return _records(list(csv.reader(io.StringIO(text))))


def _col(ref: str) -> int:
    n = 0
    for c in re.match(r"[A-Z]+", ref)[0]:
        n = n * 26 + ord(c) - 64
    return n - 1


def read_xlsx(path: Path) -> dict[str, list[dict]]:
    out = {}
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
            out[sheet.get("name")] = _records([r or [""] for r in rows])
    return out


def split(value: str) -> list[str]:
    return [p for p in re.split(r"[、,，;；|/\s]+", value or "") if p]
