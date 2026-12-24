#!/usr/bin/env python3
"""Convert a DGPA 政府行政機關辦公日曆表 CSV into holidays.txt for punch.py.

Usage:
    python3 scripts/holidays/dgpa_csv_to_holidays.py 116.csv > holidays-2027.txt

The CSV has a date column (西元日期) and a 是否放假 column where 2 means
"holiday" and 0 means "work day". Only rows with 2 are written.
Both UTF-8 (with or without BOM) and Big5/CP950 files are accepted.
"""

from __future__ import annotations

import csv
import io
import re
import sys


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp950"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("file is neither UTF-8 nor Big5/CP950")


def _parse_date(cell: str) -> str | None:
    digits = re.findall(r"\d+", cell)
    if len(digits) == 1 and len(digits[0]) == 8:
        y, m, d = digits[0][:4], digits[0][4:6], digits[0][6:]
    elif len(digits) == 3:
        y, m, d = digits
    else:
        return None
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


def convert(text: str) -> list[str]:
    rows = list(csv.reader(io.StringIO(text)))
    header_idx = next(
        (i for i, row in enumerate(rows) if any("是否放假" in cell for cell in row)), None
    )
    if header_idx is None:
        raise ValueError("no '是否放假' column found")
    header = [cell.strip() for cell in rows[header_idx]]
    flag_col = next(i for i, cell in enumerate(header) if "是否放假" in cell)
    date_col = next((i for i, cell in enumerate(header) if "日期" in cell), 0)
    name_cols = [i for i, cell in enumerate(header) if "名稱" in cell or "備註" in cell]

    out = []
    for row in rows[header_idx + 1:]:
        if len(row) <= max(flag_col, date_col):
            continue
        if row[flag_col].strip() != "2":
            continue
        day = _parse_date(row[date_col])
        if day is None:
            continue
        name = next(
            (row[i].strip() for i in name_cols if i < len(row) and row[i].strip()), ""
        )
        out.append(f"{day}  # {name}" if name else day)
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[1], "rb") as f:
        lines = convert(_decode(f.read()))
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
