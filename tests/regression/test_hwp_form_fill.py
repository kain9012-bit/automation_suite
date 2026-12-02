"""한글 양식 채우기(tools/hwp_form_fill) 회귀 확인 — 한글 없이 돈다.

- 자료 읽기: 붙여넣기(탭·따옴표 안 줄바꿈), 엑셀 파일(보이는 모양: 날짜·쉼표·%·요일·오전/오후)
- 짝짓기·파일 이름 틀
- 만들기 흐름: 한글 일(hff_hancom)을 가짜로 바꿔 차례·파일 이름·한 파일 잇기·한글 꺼짐 재시도·중지를 본다.

실행: python tests/regression/test_hwp_form_fill.py   (실패가 하나라도 있으면 종료 코드 1)
"""
from __future__ import annotations

import datetime
import sys
import tempfile
import traceback
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "hwp_form_fill"))
sys.modules.setdefault("pythoncom", types.SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None))

import hff_hancom as hancom  # noqa: E402
import hff_table as table  # noqa: E402
import hwp_form_fill_service as service  # noqa: E402

TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


def eq(a, b, msg=""):
    assert a == b, f"{msg} {a!r} != {b!r}"


# ------------------------------------------------------------------ 자료
@test
def pasted_table():
    t = table.parse_pasted('성명\t소속\t비고\r\n홍길동\t가람초\t"첫줄\n둘째줄"\r\n김철수\t나래중\t\r\n\t\t\r\n')
    eq(t["headers"], ["성명", "소속", "비고"])
    eq(len(t["rows"]), 2, "빈 줄은 뺀다")
    eq(t["rows"][0]["비고"], "첫줄\n둘째줄", "칸 안 줄바꿈")


@test
def pasted_duplicate_and_blank_headers():
    t = table.parse_pasted("성명\t\t성명\t{{x}}\n가\t나\t다\t라\n")
    eq(t["headers"], ["성명", "열2", "성명 (2)", "x"])


@test
def pasted_errors():
    for text in ("", "한칸"):
        try:
            table.parse_pasted(text)
        except ValueError:
            continue
        raise AssertionError(f"오류가 나야 함: {text!r}")


@test
def excel_display_formats():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["성명", "날짜", "요일", "금액", "비율", "시각", "숫자"])
    ws.append(["홍길동", datetime.datetime(2026, 12, 2), datetime.datetime(2026, 12, 2), 1500000, 0.25,
               datetime.datetime(2026, 12, 2, 15, 5), 3.0])
    ws["B2"].number_format = "mm-dd-yy"  # 기본 날짜 서식(14): 한국어 엑셀은 2026-12-02 로 보인다
    ws["C2"].number_format = 'yyyy. m. d.(aaa)'
    ws["D2"].number_format = '#,##0"원"'
    ws["E2"].number_format = "0%"
    ws["F2"].number_format = "[$-412]AM/PM h:mm"
    wb.create_sheet("둘째")
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "명단.xlsx"
        wb.save(path)
        t = table.read_excel(path)
    row = t["rows"][0]
    eq(row["날짜"], "2026-12-02")
    eq(row["요일"], "2026. 12. 2.(수)")
    eq(row["금액"], "1,500,000원")
    eq(row["비율"], "25%")
    eq(row["시각"], "오후 3:05")
    eq(row["숫자"], "3")
    eq(t["sheets"], ["Sheet", "둘째"])


@test
def excel_rejects_xls():
    try:
        table.read_excel(Path("a.xls"))
    except ValueError as e:
        assert ".xlsx" in str(e)
    else:
        raise AssertionError("xls 는 안내해야 함")


@test
def general_with_text():
    eq(table.display_text(1500, 'G/표준"원"'), "1500원")
    eq(table.display_text(datetime.datetime(2026, 12, 2), '[$-412]yyyy"년" m"월" d"일" dddd'), "2026년 12월 2일 수요일")


# ------------------------------------------------------------------ 짝짓기·이름
@test
def suggest():
    eq(table.suggest_column("이름", ["학교명", "성명"]), "성명")
    eq(table.suggest_column("학교", ["성명", "학교명"]), "학교명")
    eq(table.suggest_column("직 위", ["직위"]), "직위")
    eq(table.suggest_column("전혀다름", ["성명"]), "")


@test
def names_and_tokens():
    eq(table.render_name("{성명}_상장", {"성명": "홍/길동"}, {}, 3), "홍_길동_상장")
    eq(table.render_name("{번호}_{{이름}}", {"성명": "홍"}, {"이름": "성명"}, 7), "7_홍")
    eq(table.render_name("{없음}", {}, {}, 2), "문서_2")
    eq(table.tokens_in_text("{{성명}} {{ 성명 }} {{소속}}"), {"성명": ["{{성명}}", "{{ 성명 }}"], "소속": ["{{소속}}"]})
    eq(hancom.to_replace_text("a\r\nb\nc"), "a^nb^nc")


@test
def hwpx_text_joins_split_runs():
    import zipfile

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "t.hwpx"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("mimetype", "application/hwp+zip")
            z.writestr("Contents/section0.xml",
                       '<hs:sec><hp:p><hp:run><hp:t>성명: {{성</hp:t></hp:run><hp:run><hp:t>명}}</hp:t></hp:run></hp:p>'
                       '<hp:p><hp:t>&lt;{{소속}}&gt;</hp:t></hp:p></hs:sec>')
        text = hancom.hwpx_text(path)
    eq(table.fields_in_text(text), ["성명", "소속"])


# ------------------------------------------------------------------ 만들기(가짜 한글)
class Fake:
    def __init__(self, die_on=None):
        self.calls = []
        self.started = 0
        self.die_on = set(die_on or [])
        self.text = ""
        self.saved_open = False

    def install(self):
        fake = self

        class H:
            def __init__(self):
                self.alive = True
                self.doc = ""

        def new_hwp():
            fake.started += 1
            return H(), True

        def open_doc(hwp, path):
            if not hwp.alive:
                raise RuntimeError("RPC 서버를 사용할 수 없습니다")
            hwp.doc = fake.text
            fake.calls.append(("open", Path(path).name))

        def replace_all(hwp, find, rep):
            hwp.doc = hwp.doc.replace(find, rep)

        def save_as(hwp, path):
            name = Path(path).stem
            if name in fake.die_on:
                fake.die_on.discard(name)
                hwp.alive = False
                raise RuntimeError("한글이 꺼짐")
            Path(path).write_text(hwp.doc, encoding="utf-8")
            fake.calls.append(("save", Path(path).name, hwp.doc))

        def insert_file(hwp, path):
            hwp.doc += "|" + fake.text  # 문서 끝에 양식을 끼워 넣는다(새 쪽)
            fake.calls.append(("insert", Path(path).name))

        patches = {
            "new_hwp": new_hwp, "open_doc": open_doc, "replace_all": replace_all, "save_as": save_as,
            "insert_file": insert_file, "document_text": lambda hwp: hwp.doc, "alive": lambda hwp: hwp.alive,
            "quit_hwp": lambda hwp: None, "save_open_template": lambda t: fake.saved_open,
            "hwpx_text": lambda p: "", "reset_print_method": lambda p: False,
        }
        self.old = {k: getattr(hancom, k) for k in patches}
        for k, v in patches.items():
            setattr(hancom, k, v)
        return self

    def remove(self):
        for k, v in self.old.items():
            setattr(hancom, k, v)


ROWS = [{"성명": "홍길동", "직위": "교사"}, {"성명": "김철수", "직위": "교감"}, {"성명": "이영희", "직위": "\n줄"}]


def _run(fake, outputs, template_ext=".hwpx", cancel=None, rows=ROWS, mapping=None):
    with tempfile.TemporaryDirectory() as d:
        tpl = Path(d) / f"상장{template_ext}"
        tpl.write_bytes(b"PK")
        out = Path(d) / "out"
        fake.install()
        try:
            res = service.app_generate({
                "template": str(tpl), "rows": rows, "mapping": mapping if mapping is not None else {"성명": "성명", "직위": "직위"},
                "outputs": outputs, "name_pattern": "{성명}_상장", "output": str(out),
            }, progress=lambda t: None, cancel=cancel)
            files = sorted(p.name for p in out.iterdir())
            contents = {p.name: p.read_text(encoding="utf-8") for p in out.iterdir() if p.suffix != ".pdf"}
        finally:
            fake.remove()
    return res, files, contents


@test
def generate_each_and_merged():
    fake = Fake()
    fake.text = "{{성명}} / {{ 직위 }} / {{성명}}"
    res, files, contents = _run(fake, ["hwp", "pdf", "merged"])
    eq(files, sorted(["홍길동_상장.hwpx", "홍길동_상장.pdf", "김철수_상장.hwpx", "김철수_상장.pdf",
                      "이영희_상장.hwpx", "이영희_상장.pdf", "상장_전체.hwpx"]))
    eq(contents["홍길동_상장.hwpx"], "홍길동 / 교사 / 홍길동", "띄어쓴 {{ 직위 }} 도 바꿈")
    eq(contents["이영희_상장.hwpx"], "이영희 / ^n줄 / 이영희", "줄바꿈은 ^n")
    eq(contents["상장_전체.hwpx"], "홍길동 / 교사 / 홍길동|김철수 / 교감 / 김철수|이영희 / ^n줄 / 이영희",
       "한 문서에 사람마다 양식을 끼워 넣고 그 부분만 채움")
    inserts = [c[1] for c in fake.calls if c[0] == "insert"]
    eq(inserts, ["template.hwpx", "template.hwpx"], "사람마다 파일을 만들지 않고 양식을 끼워 넣음")
    assert not any(c[0] == "save" and c[1].startswith("part_") for c in fake.calls), "중간 파일 없음"
    eq(fake.started, 1, "한글은 한 번만 띄움")
    eq(res["failed"], [])
    eq(res["popup"]["level"], "success")


@test
def generate_hwp_template_keeps_ext_and_unique_names():
    fake = Fake()
    fake.text = "{{성명}}"
    rows = [{"성명": "홍길동"}, {"성명": "홍길동"}]
    res, files, _ = _run(fake, ["hwp"], ".hwp", rows=rows, mapping={"성명": "성명"})
    eq(files, ["홍길동_상장 (2).hwp", "홍길동_상장.hwp"])


@test
def generate_blank_mapping_clears_field():
    fake = Fake()
    fake.text = "[{{성명}}][{{비고}}]"
    _, _, contents = _run(fake, ["hwp"], mapping={"성명": "성명", "비고": ""})
    eq(contents["홍길동_상장.hwpx"], "[홍길동][]")


@test
def generate_retries_once_when_hancom_dies():
    fake = Fake(die_on={"김철수_상장"})
    fake.text = "{{성명}}"
    res, files, _ = _run(fake, ["hwp"])
    eq(fake.started, 2, "꺼지면 다시 띄움")
    assert "김철수_상장.hwpx" in files, files
    eq(res["failed"], [])


@test
def generate_cancel_keeps_done():
    fake = Fake()
    fake.text = "{{성명}}"
    seen = {"n": 0}

    def cancel():
        seen["n"] += 1
        return seen["n"] > 1  # 첫 사람만 만들고 멈춤

    res, files, _ = _run(fake, ["hwp"], cancel=cancel)
    eq(files, ["홍길동_상장.hwpx"])
    eq(res["stopped"], True)


@test
def generate_requires_fields_and_outputs():
    fake = Fake()
    fake.text = "필드 없음"
    for outputs, mapping in ((["hwp"], {}), ([], {"성명": "성명"})):
        try:
            _run(fake, outputs, mapping=mapping)
        except ValueError:
            continue
        raise AssertionError(f"오류가 나야 함 {outputs} {mapping}")


@test
def generate_merged_only_skips_each_files():
    fake = Fake()
    fake.text = "{{성명}}"
    res, files, contents = _run(fake, ["merged"])
    eq(files, ["상장_전체.hwpx"])
    eq(contents["상장_전체.hwpx"], "홍길동|김철수|이영희")
    eq(len([c for c in fake.calls if c[0] == "open"]), 2, "양식 읽기 1번 + 한 파일 1번만 연다")


@test
def fields_suggest_only():
    res = service.app_fields({"fields": ["이름", "학교"], "headers": ["성명", "학교명"]})
    eq(res["suggest"], {"이름": "성명", "학교": "학교명"})


@test
def current_document_states():
    """지금 한글 문서: 한글 없음 / 저장 안 한 새 문서 / 저장한 문서(항목과 짝 제안)."""
    class Doc:
        def __init__(self, full):
            self.FullName = full
            self.Modified = False

    class Hwp:
        def __init__(self, full):
            self.XHwpDocuments = types.SimpleNamespace(Active_XHwpDocument=Doc(full))

    saved = (hancom.last_used_hwp, hancom.document_text)
    try:
        hancom.last_used_hwp = lambda: None
        eq(service.app_current({})["reason"], "no-hancom")
        hancom.last_used_hwp = lambda: Hwp("")
        res = service.app_current({})
        eq((res["reason"], res["path"], res["fields"]), ("unsaved", "", []))
        hancom.last_used_hwp = lambda: Hwp(r"C:\양식\상장.hwpx")
        hancom.document_text = lambda hwp: "{{이름}} 님 {{ 학교 }} {{이름}}"
        res = service.app_current({"headers": ["성명", "학교명"]})
        eq((res["reason"], res["name"], res["fields"]), ("", "상장.hwpx", ["이름", "학교"]))
        eq(res["suggest"], {"이름": "성명", "학교": "학교명"})
    finally:
        hancom.last_used_hwp, hancom.document_text = saved


def main() -> int:
    failed = 0
    for fn in TESTS:
        try:
            fn()
            print(f"ok   {fn.__name__}")
        except Exception:
            failed += 1
            print(f"FAIL {fn.__name__}\n{traceback.format_exc()}")
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
