"""PDF→한글 변환(tools/pdf_to_hwpx_converter, bridge/extra_tools.run_pdf_to_hwpx) 회귀 확인 — 한글 없이 가짜 COM 으로 돈다.

실행: python tests/regression/test_pdf_to_hwpx.py   (실패가 하나라도 있으면 종료 코드 1)
"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
import traceback
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEY = "IDS_HNC_PDFSDK_MSG_WARNING_NOTIFY"


class FakeComError(Exception):
    pass


def rpc_gone():
    return FakeComError(-2147023174, "RPC 서버를 사용할 수 없습니다.", None, None)


class S:
    """가짜 한글의 동작. 파일 이름(stem 아님, 원본 이름)으로 정한다."""

    def reset(self, appdata: Path | None = None):
        self.hwps = []
        self.appdata = appdata
        self.notice_at_dispatch = []   # 한글을 띄울 때 dialog.xml 에 항목이 있었는지
        self.texts = {}                # 이름 → 연 횟수마다 돌려줄 글 목록(마지막 것을 계속)
        self.open_false = set()        # Open 이 늘 False
        self.die_on_save = {}          # 이름 → 저장할 때 꺼질 횟수
        self.coinit = self.couninit = 0
        self.cancel_after = None       # 이 수만큼 저장하면 중지


ST = S()


class FakeWindow:
    Visible = False


class FakeWindows:
    def Item(self, _i):
        return FakeWindow()


class FakeHwp:
    Version = "11, 0, 0, 5109"

    def __init__(self):
        self.XHwpWindows = FakeWindows()
        self.current = None
        self.opens = []
        self.dead = False
        self.quit_called = False
        self.saved = 0

    def _alive(self):
        if self.dead:
            raise rpc_gone()

    def RegisterModule(self, _kind, name):
        return name == "FilePathCheckerModule"

    def Open(self, path, fmt, option):
        self._alive()
        name = ST.current_name
        self.opens.append((name, fmt, option))
        if name in ST.open_false:
            return False
        count = sum(1 for n, _f, _o in self.opens if n == name)
        texts = ST.texts.get(name, ["글"])
        self.current = texts[min(count, len(texts)) - 1]
        return True

    def GetTextFile(self, kind, _opt):
        self._alive()
        return self.current or ""

    def SaveAs(self, path, fmt, _opt):
        self._alive()
        name = ST.current_name
        if ST.die_on_save.get(name, 0) > 0:
            ST.die_on_save[name] -= 1
            self.dead = True
            raise rpc_gone()
        Path(path).write_bytes(b"PK\x03\x04 " + fmt.encode())
        self.saved += 1
        return True

    def Clear(self, _n):
        self._alive()
        self.current = None

    def Quit(self):
        self.quit_called = True


def _dispatch(prog_id):
    if prog_id != "HWPFrame.HwpObject":
        raise Exception("잘못된 클래스 문자열")
    common = ST.appdata / "HNC" / "User" / "Common" if ST.appdata else None
    has = False
    if common and common.is_dir():
        has = any(KEY in (d / "dialog.xml").read_text(encoding="utf-8-sig") for d in common.iterdir() if (d / "dialog.xml").is_file())
    ST.notice_at_dispatch.append(has)
    hwp = FakeHwp()
    ST.hwps.append(hwp)
    return hwp


def install_stubs():
    pythoncom = types.ModuleType("pythoncom")
    pythoncom.CoInitialize = lambda: setattr(ST, "coinit", ST.coinit + 1)
    pythoncom.CoUninitialize = lambda: setattr(ST, "couninit", ST.couninit + 1)
    win32com = types.ModuleType("win32com")
    client = types.ModuleType("win32com.client")
    dynamic = types.ModuleType("win32com.client.dynamic")
    dynamic.Dispatch = _dispatch
    client.dynamic = dynamic
    win32com.client = client
    sys.modules.update({"pythoncom": pythoncom, "win32com": win32com,
                        "win32com.client": client, "win32com.client.dynamic": dynamic})


install_stubs()
sys.path.insert(0, str(ROOT / "tools" / "pdf_to_hwpx_converter"))
sys.path.insert(0, str(ROOT / "bridge"))
svc = importlib.import_module("pdf_to_hwpx_converter_service")
extra = importlib.import_module("extra_tools")

# 가짜 한글이 지금 어느 PDF 를 여는지 알게, 복사해 여는 함수를 감싼다(서비스는 임시 'input.pdf' 를 연다).
_real_convert_one = svc.convert_one


def _convert_one(hwp, src, dst):
    ST.current_name = Path(src).name
    return _real_convert_one(hwp, src, dst)


svc.convert_one = _convert_one

TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


def eq(a, b, msg=""):
    assert a == b, f"{msg} {a!r} != {b!r}"


def pdfs(d: Path, names):
    out = []
    for n in names:
        p = d / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4 " + n.encode())
        out.append(p)
    return out


def run(files, appdata, **kw):
    logs = []
    result = svc.convert_pdfs_to_hwpx(files, log=logs.append, appdata=appdata, **kw)
    return result, logs


# ------------------------------------------------------------------ dialog.xml
@test
def notice_merges_and_keeps_others():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dialog.xml"
        p.write_text('<?xml version="1.0" encoding="utf-8"?>\n<root><Hwp><DontAgain><OTHER /></DontAgain></Hwp><Hwpx a="1"/></root>', encoding="utf-8-sig")
        eq(svc.ensure_pdf_notice_off(p), "written")
        eq(svc.ensure_pdf_notice_off(p), "already")
        raw = p.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf"), "한글처럼 BOM"
        text = raw.decode("utf-8-sig")
        assert "<OTHER" in text and KEY in text and 'a="1"' in text, text


@test
def notice_leaves_broken_file_alone():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dialog.xml"
        p.write_text("<root><Hwp>", encoding="utf-8")
        eq(svc.ensure_pdf_notice_off(p), "unreadable")
        eq(p.read_text(encoding="utf-8"), "<root><Hwp>")


@test
def notice_all_versions_and_running_version():
    with tempfile.TemporaryDirectory() as d:
        common = Path(d) / "HNC" / "User" / "Common"
        (common / "102").mkdir(parents=True)
        (common / "Fonts").mkdir()
        eq(svc.turn_off_pdf_notice(d), {"102": "written"})
        eq(svc.turn_off_pdf_notice(d, "11, 0, 0, 5109"), {"102": "already", "110": "written"})
        assert not (common / "Fonts" / "dialog.xml").exists()
        eq(svc.version_folder_name("12, 0, 0, 1"), "120")
        eq(svc.version_folder_name(""), "")


# ------------------------------------------------------------------ 변환
@test
def converts_beside_source_and_numbers_existing():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        ST.reset(d / "appdata")
        (d / "appdata" / "HNC" / "User" / "Common" / "110").mkdir(parents=True)
        files = pdfs(d, ["가.pdf", "나.pdf"])
        (d / "나.hwpx").write_bytes(b"old")
        result, logs = run(files, d / "appdata")
        eq((result.success_count, result.fail_count, result.renamed_count), (2, 0, 1))
        assert (d / "가.hwpx").read_bytes().startswith(b"PK"), "가.hwpx"
        eq((d / "나.hwpx").read_bytes(), b"old", "기존 파일 그대로")
        assert (d / "나(1).hwpx").exists()
        assert all(p.exists() for p in files), "원본 PDF 그대로"
        eq(ST.notice_at_dispatch, [True], "한글을 띄우기 전에 확인 창을 꺼 둠")
        eq(len(ST.hwps), 1, "한글은 한 번만 띄움")
        assert ST.hwps[0].quit_called
        eq((ST.coinit, ST.couninit), (1, 1))
        eq([o[1:] for o in ST.hwps[0].opens], [("", ""), ("", "")])


@test
def saves_into_chosen_folder():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        ST.reset(d / "appdata")
        files = pdfs(d, ["a/가.pdf"])
        result, _ = run(files, d / "appdata", folder=d / "out")
        eq(result.success_count, 1)
        assert (d / "out" / "가.hwpx").exists()


@test
def first_open_without_text_retries_forceopen():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        ST.reset(d / "appdata")
        files = pdfs(d, ["서식.pdf"])
        ST.texts["서식.pdf"] = ["", "성명 홍길동"]
        result, _ = run(files, d / "appdata")
        eq((result.success_count, result.no_text_count), (1, 0))
        eq([o[2] for o in ST.hwps[0].opens], ["", "forceopen:true"])


@test
def no_text_after_retry_is_saved_with_warning():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        ST.reset(d / "appdata")
        files = pdfs(d, ["그림.pdf"])
        ST.texts["그림.pdf"] = [""]
        result, logs = run(files, d / "appdata")
        eq((result.success_count, result.no_text_count), (1, 1))
        assert result.results[0].no_text
        assert any("글자를 읽지 못한" in line for line in logs), logs


@test
def open_false_fails_that_file_only():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        ST.reset(d / "appdata")
        files = pdfs(d, ["안됨.pdf", "됨.pdf"])
        ST.open_false.add("안됨.pdf")
        result, _ = run(files, d / "appdata")
        eq((result.success_count, result.fail_count), (1, 1))
        assert result.results[0].error.startswith(svc.OPEN_FAIL), result.results[0].error
        assert not (d / "안됨.hwpx").exists()


@test
def hwp_dies_on_save_restarts_and_retries():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        ST.reset(d / "appdata")
        files = pdfs(d, ["가.pdf", "나.pdf", "다.pdf"])
        ST.die_on_save["나.pdf"] = 1
        ST.die_on_save["다.pdf"] = 2
        result, logs = run(files, d / "appdata")
        eq((result.success_count, result.fail_count), (2, 1))
        assert "두 번 꺼졌" in result.results[2].error
        eq(len(ST.hwps), 3, "나: 1번 다시, 다: 1번 다시")
        assert all(h.quit_called or h.dead for h in ST.hwps)
        eq((ST.coinit, ST.couninit), (1, 1))


@test
def cancel_stops_before_next_file():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        ST.reset(d / "appdata")
        files = pdfs(d, ["가.pdf", "나.pdf"])
        result, _ = run(files, d / "appdata", cancel=lambda: any(h.saved for h in ST.hwps))
        eq((result.success_count, result.stopped), (1, True))
        assert not (d / "나.hwpx").exists()


# ------------------------------------------------------------------ 앱 연결(extra_tools)
@test
def handler_expands_folder_and_reports():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        os.environ["APPDATA"] = str(d / "appdata")  # 시험이 이 PC의 한글 설정을 건드리지 않게
        ST.reset(d / "appdata")
        pdfs(d, ["가.pdf", "하위/나.pdf", "하위/메모.txt"])
        ST.texts["나.pdf"] = [""]
        out = extra.run_pdf_to_hwpx({"inputs": [str(d)], "recursive": True})
        assert out["ok"]
        assert (d / "가.hwpx").exists() and (d / "하위" / "나.hwpx").exists()
        eq(out["popup"]["level"], "warning")
        assert "나.pdf" in out["popup"]["message"]
        # 한글 설정 폴더가 없던 PC: 띄운 뒤 그 버전 폴더에 적어 다음부터 창이 안 뜨게 한다.
        eq(ST.notice_at_dispatch, [False])
        assert KEY in (d / "appdata" / "HNC" / "User" / "Common" / "110" / "dialog.xml").read_text(encoding="utf-8-sig")
        ST.reset(d / "appdata")
        out = extra.run_pdf_to_hwpx({"inputs": [str(d)], "recursive": False})
        assert "1개" in out["message"], out["message"]
        eq(out["popup"]["level"], "success")


@test
def handler_all_failed_raises():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        os.environ["APPDATA"] = str(d / "appdata")
        ST.reset(d / "appdata")
        files = pdfs(d, ["안됨.pdf"])
        ST.open_false.add("안됨.pdf")
        try:
            extra.run_pdf_to_hwpx({"inputs": [str(files[0])]})
        except RuntimeError as exc:
            assert "안됨.pdf" in str(exc) and svc.OPEN_FAIL in str(exc), str(exc)
        else:
            raise AssertionError("오류가 나야 함")
        try:
            extra.run_pdf_to_hwpx({"inputs": [str(d / "없는폴더")]})
        except FileNotFoundError:
            pass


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
