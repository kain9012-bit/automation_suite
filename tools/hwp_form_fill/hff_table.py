"""한글 양식 채우기 — 넣을 자료(엑셀 붙여넣기·엑셀 파일) 읽기와 양식 항목 짝짓기.

- 붙여넣기: 엑셀에서 범위를 복사하면 탭으로 나뉜 글이 된다. 칸 안 줄바꿈이 있는 칸은 "..." 로 감싸여
  오므로 csv 모듈(구분자 탭)로 읽는다. 첫 줄이 항목 이름이다.
- 엑셀 파일: 칸에 보이는 모양 그대로 읽는다(날짜·쉼표·%). 표시 형식 해석은 doc2mark 의
  number_format.py(MIT, hff_number_format.py 로 그대로 넣음)를 쓰고, 한국어 엑셀에서만 쓰는 형식
  (요일 aaa·aaaa, [$-412] 로캘, 오전/오후, G/표준, 기본 날짜 서식 14)은 여기서 먼저 바꿔 넘긴다.
- 짝짓기: 예전 '한글(HWP) 서식 일괄 생성기 v0.4'(C:\\work\\hwp_batch_generator)의 방식 그대로
  (이름이 같은 것 → 같은 뜻 묶음 → 한쪽이 다른 쪽을 품은 것 → 비슷한 글자).
"""
from __future__ import annotations

import csv
import datetime
import difflib
import io
import re
from pathlib import Path
from typing import Any

from hff_number_format import format_cell_value

MAX_ROWS = 5000

PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}\r\n]+?)\s*\}\}")

SYNONYM_GROUPS = [
    {"이름", "성명", "교직원명", "직원명", "대상자명", "학생명", "학생이름"},
    {"소속", "부서", "학교", "기관", "소속명", "소속기관", "학교명", "기관명"},
    {"직위", "직급", "직책", "직종"},
    {"날짜", "일자", "작성일", "기준일"},
    {"구분", "대상자구분", "직군", "대상구분"},
    {"제출여부", "제출", "회신여부", "확인여부"},
    {"비고", "메모", "참고", "특이사항"},
]

_WEEK_SHORT = "월화수목금토일"
_WEEK_LONG = ["월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"]
# 엑셀 기본 서식 가운데 Windows 로캘을 따르는 것. openpyxl 은 미국식 문자열을 주지만 한국어 엑셀은 이렇게 보인다.
_LOCALE_BUILTIN = {
    "mm-dd-yy": "yyyy-mm-dd",
    "m/d/yy h:mm": "yyyy-mm-dd h:mm",
}


# ------------------------------------------------------------------ 한국어 표시 형식
def _walk(fmt: str):
    """형식 문자열을 (따옴표·역슬래시·대괄호 밖인지, 조각) 으로 나눈다."""
    i, start = 0, 0
    while i < len(fmt):
        ch = fmt[i]
        if ch in '"[\\':
            if start < i:
                yield True, fmt[start:i]
            if ch == '"':
                end = fmt.find('"', i + 1)
                end = len(fmt) - 1 if end < 0 else end
            elif ch == "[":
                end = fmt.find("]", i)
                end = len(fmt) - 1 if end < 0 else end
            else:
                end = min(i + 1, len(fmt) - 1)
            yield False, fmt[i:end + 1]
            i = start = end + 1
        else:
            i += 1
    if start < len(fmt):
        yield True, fmt[start:]


def _quote(text: str) -> str:
    return '"' + text.replace('"', "") + '"'


def korean_format(fmt: str, value: Any) -> str:
    """한국어 엑셀 형식을 doc2mark 가 아는 형식으로 바꾼다(요일은 값으로 미리 써 넣음)."""
    fmt = (fmt or "General").strip()
    if fmt in _LOCALE_BUILTIN:
        return _LOCALE_BUILTIN[fmt]
    fmt = fmt.replace("G/표준", "General")
    if not isinstance(value, (datetime.date, datetime.datetime)):
        if fmt.lower() != "general" and isinstance(value, (int, float)) and "general" in fmt.lower():
            # 'G/표준"원"'처럼 일반 표시에 글자를 붙인 형식. doc2mark 는 이를 모르므로 일반 표시 값을 글자로 넣는다.
            plain = format_cell_value(abs(value) if value < 0 else value, "General")
            parts = [re.sub(r"(?i)general", _quote(plain), p) if o else p for o, p in _walk(fmt)]
            return "".join(parts)
        return fmt
    korean = _is_korean(fmt)
    weekday = value.weekday()
    out = []
    for outside, piece in _walk(fmt):
        if outside:
            piece = re.sub(r"(?i)aaaa", _quote(_WEEK_LONG[weekday]), piece)
            piece = re.sub(r"(?i)aaa", _quote(_WEEK_SHORT[weekday]), piece)
            if korean:
                piece = re.sub(r"(?i)dddd", _quote(_WEEK_LONG[weekday]), piece)
                piece = re.sub(r"(?i)ddd", _quote(_WEEK_SHORT[weekday]), piece)
        out.append(piece)
    return "".join(out)


def _is_korean(fmt: str) -> bool:
    return bool(re.search(r"\[\$-(?:0?412|ko(?:-KR)?)\]", fmt or "", re.IGNORECASE))


def display_text(value: Any, number_format: str = "General") -> str:
    """엑셀 칸에 보이는 글자."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        text = format_cell_value(value, korean_format(number_format, value))
    except Exception:
        return str(value)
    # 한국어 로캘의 AM/PM 은 오전/오후로 보인다. doc2mark 가 12시간 값으로 써 준 표시만 바꾼다.
    if _is_korean(number_format) and re.search(r"(?i)am/pm", number_format or ""):
        text = re.sub(r"\b(AM|am)\b", "오전", text, count=1)
        text = re.sub(r"\b(PM|pm)\b", "오후", text, count=1)
    return text


# ------------------------------------------------------------------ 표 만들기
def _clean_header(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("\xa0", " ")).strip()


def _table(header: list[str], body: list[list[str]], source: str) -> dict[str, Any]:
    names: list[str] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(header, start=1):
        name = _clean_header(raw) or f"열{index}"
        # 같은 이름이 또 있으면 (2), (3)을 붙인다. {{ }} 안에 쓸 수 없는 글자도 뺀다.
        name = name.replace("{", "").replace("}", "")
        count = seen.get(name, 0) + 1
        seen[name] = count
        names.append(name if count == 1 else f"{name} ({count})")
    rows: list[dict[str, str]] = []
    for cells in body:
        values = [str(cell if cell is not None else "") for cell in cells]
        if not any(v.strip() for v in values):
            continue
        rows.append({name: (values[i] if i < len(values) else "") for i, name in enumerate(names)})
        if len(rows) > MAX_ROWS:
            raise ValueError(f"한 번에 {MAX_ROWS}줄까지 만들 수 있습니다. 자료를 나눠 주세요.")
    if not rows:
        raise ValueError("항목 이름 아래에 자료가 한 줄도 없습니다. 첫 줄은 항목 이름, 둘째 줄부터 자료입니다.")
    return {"headers": names, "rows": rows, "source": source}


def parse_pasted(text: str) -> dict[str, Any]:
    """엑셀에서 복사해 붙여넣은 글(탭 구분)을 표로."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ValueError("붙여넣은 내용이 없습니다. 엑셀에서 항목 이름 줄부터 범위를 복사해 붙여넣으세요.")
    if "\t" not in text and "\n" not in text.strip():
        raise ValueError("한 칸만 붙여넣었습니다. 엑셀에서 항목 이름 줄과 자료 줄을 함께 복사하세요.")
    reader = csv.reader(io.StringIO(text), delimiter="\t", quotechar='"')
    lines = [row for row in reader]
    while lines and not any(cell.strip() for cell in lines[0]):
        lines.pop(0)
    if not lines:
        raise ValueError("붙여넣은 내용이 없습니다.")
    width = max(len(row) for row in lines)
    header = lines[0] + [""] * (width - len(lines[0]))
    return _table(header, lines[1:], "붙여넣기")


def read_excel(path: Path, sheet: str | None = None) -> dict[str, Any]:
    """엑셀 파일(xlsx·xlsm)의 한 시트를 칸에 보이는 모양 그대로 표로."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".xls":
        raise ValueError("예전 엑셀 형식(.xls)은 읽지 못합니다. 엑셀에서 열어 .xlsx 로 저장하거나, 범위를 복사해 붙여넣으세요.")
    if suffix not in (".xlsx", ".xlsm"):
        raise ValueError("엑셀 파일(.xlsx)을 고르세요.")
    from openpyxl import load_workbook

    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except PermissionError as exc:
        raise ValueError("엑셀 파일을 열지 못했습니다. 엑셀에서 열려 있다면 닫은 뒤 다시 해 보세요.") from exc
    except Exception as exc:
        raise ValueError(f"엑셀 파일을 읽지 못했습니다: {exc}") from exc
    try:
        names = list(wb.sheetnames)
        name = sheet if sheet in names else names[0]
        ws = wb[name]
        grid: list[list[str]] = []
        for row in ws.iter_rows():
            grid.append([display_text(cell.value, getattr(cell, "number_format", "General")) for cell in row])
            if len(grid) > MAX_ROWS + 50:
                break
    finally:
        wb.close()
    while grid and not any(cell.strip() for cell in grid[0]):
        grid.pop(0)
    if not grid:
        raise ValueError(f"'{name}' 시트가 비어 있습니다.")
    width = max(len(row) for row in grid)
    # 뒤쪽의 빈 열은 버린다(서식만 있는 열).
    used = 0
    for row in grid:
        for i, cell in enumerate(row):
            if cell.strip():
                used = max(used, i + 1)
    width = min(width, used) or width
    grid = [(row + [""] * width)[:width] for row in grid]
    table = _table(grid[0], grid[1:], path.name)
    table.update({"sheets": names, "sheet": name})
    return table


# ------------------------------------------------------------------ 양식 항목과 짝짓기
def normalize_name(value: str) -> str:
    return re.sub(r"[\s_\-\(\)\[\]{}·.]+", "", str(value or "").strip().lower())


def suggest_column(field: str, headers: list[str]) -> str:
    """양식 항목 이름에 맞는 엑셀 항목. 없으면 빈 글자."""
    if not headers:
        return ""
    want = normalize_name(field)
    for header in headers:
        if normalize_name(header) == want:
            return header
    for group in SYNONYM_GROUPS:
        normalized = {normalize_name(x) for x in group}
        if want in normalized:
            for header in headers:
                if normalize_name(header) in normalized:
                    return header
    for header in headers:
        got = normalize_name(header)
        if got and want and (want in got or got in want):
            return header
    close = difflib.get_close_matches(field, headers, n=1, cutoff=0.6)
    return close[0] if close else ""


def fields_in_text(text: str) -> list[str]:
    """글에 나오는 {{항목}} 이름(나온 차례, 겹치지 않게)."""
    found: list[str] = []
    for match in PLACEHOLDER_RE.finditer(text or ""):
        name = match.group(1).strip()
        if name and name not in found:
            found.append(name)
    return found


def tokens_in_text(text: str) -> dict[str, list[str]]:
    """항목 이름 → 글에 실제로 쓰인 모양들({{성명}}, {{ 성명 }} 등)."""
    tokens: dict[str, list[str]] = {}
    for match in PLACEHOLDER_RE.finditer(text or ""):
        name = match.group(1).strip()
        bucket = tokens.setdefault(name, [])
        if match.group(0) not in bucket:
            bucket.append(match.group(0))
    return tokens


_BAD_NAME = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def safe_filename(name: str) -> str:
    name = _BAD_NAME.sub("_", name or "")
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:150] or "문서"


def render_name(pattern: str, row: dict[str, str], mapping: dict[str, str], index: int) -> str:
    """파일 이름 틀: {항목} 자리에 값을 넣는다. 양식 항목 이름도, 엑셀 항목 이름도 쓸 수 있다."""
    def repl(match: re.Match) -> str:
        key = match.group(1).strip()
        if key == "번호":
            return str(index)
        column = mapping.get(key, key)
        return str(row.get(column, "")).strip()

    text = re.sub(r"\{\{?\s*([^{}]+?)\s*\}?\}", repl, pattern or "")
    return safe_filename(text) if text.strip(" _") else f"문서_{index}"
