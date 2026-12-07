"""PDF→한글 변환(1.6.1) — 설치된 한글의 'PDF 열기'로 PDF를 열어 HWPX로 저장한다.

한글 2020(11.0.0.5109)에서 확인한 것(2026-12, 시험 PDF 8개):
- hwp.Open(pdf, "", "") 로 열리고 SaveAs(..., "HWPX") 로 저장된다. Open(pdf, "PDF", "") 은 False.
- PDF를 열 때마다 "PDF를 편집 가능한 문서로 변환…" 확인 창이 뜬다. SetMessageBoxMode 로는 안 꺼진다.
  창의 '다시 표시 안 함'은 %APPDATA%\\HNC\\User\\Common\\<버전>\\dialog.xml 의
  <root><Hwp><DontAgain><IDS_HNC_PDFSDK_MSG_WARNING_NOTIFY/> 로 저장되고,
  한글을 띄우기 전에 이 항목을 적어 두면 숨은 한글에서도 창이 뜨지 않았다.
- 가끔 처음 열면 '열림'인데 글자가 0자였다. 'forceopen:true' 로 다시 여니 정상이었다.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

LogCallback = Callable[[str], None]
CancelCheck = Callable[[], bool]

ALLOW_HINT = "한글이 파일 접근을 물으면 [허용]을 눌러 주세요."
NOTICE_HINT = "한글이 'PDF를 편집 가능한 문서로 변환' 창을 띄우면 [확인]을 눌러 주세요."
PDF_NOTICE_KEY = "IDS_HNC_PDFSDK_MSG_WARNING_NOTIFY"
OPEN_FAIL = "이 PC의 한글에서 PDF를 열지 못했습니다."

# 한글(Hwp.exe)이 꺼졌거나 연결이 끊겼을 때 COM 이 내는 오류 번호(hwp_to_hwpx_converter 와 같다).
HWP_GONE_HRESULTS = (
    -2147023174,  # 0x800706BA RPC 서버를 사용할 수 없습니다.
    -2147023170,  # 0x800706BE 원격 프로시저 호출에 실패했습니다.
    -2147023169,  # 0x800706BF 원격 프로시저 호출에 실패했으며 실행되지 않았습니다.
    -2147417848,  # 0x80010108 개체가 해당 클라이언트에서 연결이 끊어졌습니다.
)


@dataclass
class PdfToHwpxResult:
    source_path: Path
    output_path: Path
    success: bool
    renamed: bool = False
    no_text: bool = False  # 글자를 읽지 못한 채 저장함(한글로 열어 확인할 것)
    error: str = ""


@dataclass
class PdfToHwpxBatchResult:
    success_count: int = 0
    fail_count: int = 0
    renamed_count: int = 0
    no_text_count: int = 0
    stopped: bool = False
    results: list[PdfToHwpxResult] = field(default_factory=list)


# ------------------------------------------------------------------ 파일 고르기
def is_pdf_file(path: str | Path) -> bool:
    p = Path(path)
    return p.is_file() and p.suffix.lower() == ".pdf" and not p.name.startswith(("~$", ".~"))


def output_path_for(src: Path, folder: Path | None) -> tuple[Path, bool]:
    """저장할 자리. 같은 이름이 있으면 덮어쓰지 않고 '이름(1).hwpx'. (자리, 번호를 붙였는지)"""
    base = (folder or src.parent) / f"{src.stem}.hwpx"
    if not base.exists():
        return base, False
    number = 1
    while (base.parent / f"{base.stem}({number}).hwpx").exists():
        number += 1
    return base.parent / f"{base.stem}({number}).hwpx", True


# ------------------------------------------------------------------ 확인 창 끄기(dialog.xml)
def hancom_common_dir(appdata: str | Path | None = None) -> Path | None:
    root = appdata or os.environ.get("APPDATA")
    return Path(root) / "HNC" / "User" / "Common" if root else None


def version_folder_name(version: str) -> str:
    """hwp.Version '11, 0, 0, 5109' → '110' (이 PC에서 확인한 폴더 이름: 102, 110)."""
    parts = re.findall(r"\d+", str(version or ""))
    return f"{parts[0]}{parts[1]}" if len(parts) >= 2 else ""


def ensure_pdf_notice_off(path: Path) -> str:
    """dialog.xml 에 PDF 확인 창 '다시 표시 안 함' 항목이 있게 한다. 다른 항목은 그대로 둔다.
    돌려주는 값: already · written · unreadable(읽지 못해 건드리지 않음) · error"""
    try:
        root = None
        if path.is_file():
            try:
                root = ET.fromstring(path.read_bytes())
            except ET.ParseError:
                return "unreadable"
            if root.tag != "root":
                return "unreadable"
        if root is None:
            root = ET.Element("root")
        hwp = root.find("Hwp")
        if hwp is None:
            hwp = ET.SubElement(root, "Hwp")
        again = hwp.find("DontAgain")
        if again is None:
            again = ET.SubElement(hwp, "DontAgain")
        if again.find(PDF_NOTICE_KEY) is not None:
            return "already"
        ET.SubElement(again, PDF_NOTICE_KEY)
        ET.indent(root, "  ")
        path.parent.mkdir(parents=True, exist_ok=True)
        body = ET.tostring(root, encoding="unicode")
        # 한글이 쓰는 모양(UTF-8 BOM)과 같게 저장한다.
        path.write_text('<?xml version="1.0" encoding="utf-8"?>\n' + body + "\n", encoding="utf-8-sig")
        return "written"
    except Exception:
        return "error"


def turn_off_pdf_notice(appdata: str | Path | None = None, version: str = "") -> dict[str, str]:
    """이미 있는 한글 버전 폴더마다, 그리고 version 의 폴더에 항목을 적는다. {폴더 이름: 결과}"""
    common = hancom_common_dir(appdata)
    if common is None:
        return {}
    names = set()
    if common.is_dir():
        names = {p.name for p in common.iterdir() if p.is_dir() and p.name.isdigit()}
    wanted = version_folder_name(version)
    if wanted:
        names.add(wanted)
    return {name: ensure_pdf_notice_off(common / name / "dialog.xml") for name in sorted(names)}


# ------------------------------------------------------------------ 한글
def ensure_pywin32_available() -> None:
    try:
        import pythoncom  # noqa: F401
        import win32com.client  # noqa: F401
    except Exception as exc:
        raise RuntimeError("pywin32가 설치되어 있지 않습니다.") from exc


def is_hwp_gone_error(exc: BaseException | None) -> bool:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        args = getattr(exc, "args", ())
        if args and isinstance(args[0], int) and args[0] in HWP_GONE_HRESULTS:
            return True
        text = str(exc).upper()
        for code in HWP_GONE_HRESULTS:
            if str(code) in text or f"0X{code & 0xFFFFFFFF:08X}" in text:
                return True
        exc = exc.__cause__ or exc.__context__
    return False


def register_security_module(hwp) -> bool:
    for name in (os.environ.get("HWP_FILE_PATH_CHECKER_MODULE", "").strip(), "FilePathCheckerModule", "SecurityModule", "FilePathCheckerModuleExample"):
        if not name:
            continue
        try:
            if bool(hwp.RegisterModule("FilePathCheckDLL", name)):
                return True
        except Exception:
            pass
    return False


def quit_hwp(hwp) -> None:
    if hwp is None:
        return
    try:
        hwp.Clear(1)
    except Exception:
        pass
    try:
        hwp.Quit()
    except Exception:
        pass


def create_hwp_object(visible: bool = False):
    """늦은 바인딩(dynamic)만 쓴다(gen_py 캐시를 만들지 않게). (hwp, 보안 모듈 등록 여부)"""
    import win32com.client.dynamic

    hwp = None
    errors: list[str] = []
    for prog_id in ("HWPFrame.HwpObject", "HwpFrame.HwpObject", "HWPFrame.HwpObject.1"):
        try:
            hwp = win32com.client.dynamic.Dispatch(prog_id)
            break
        except Exception as exc:
            errors.append(str(exc))
    if hwp is None:
        raise RuntimeError("한글 프로그램을 실행할 수 없습니다. 한글이 설치되어 있는지 확인해 주세요.\n\n" + "\n".join(errors[-2:]))
    try:
        secured = register_security_module(hwp)
        try:
            # 보안 모듈이 없으면 '접근 허용' 창을 눌러야 하므로 한글 창을 보여 준다.
            hwp.XHwpWindows.Item(0).Visible = bool(visible) or not secured
        except Exception:
            pass
    except BaseException:
        quit_hwp(hwp)
        raise
    return hwp, secured


def hwp_version(hwp) -> str:
    try:
        return str(hwp.Version or "")
    except Exception:
        return ""


def text_length(hwp) -> int:
    try:
        return len((hwp.GetTextFile("TEXT", "") or "").strip())
    except Exception:
        return 0


def open_pdf(hwp, path: str) -> bool:
    """PDF 를 연다. 글자가 읽혔으면 True, 열렸지만 글자가 0자면 False. 못 열면 RuntimeError."""
    errors: list[str] = []

    def try_open(option: str) -> bool:
        try:
            result = hwp.Open(path, "", option)
        except Exception as exc:
            if is_hwp_gone_error(exc):
                raise
            errors.append(str(exc))
            return False
        if result is False:
            return False
        return True

    if try_open(""):
        if text_length(hwp) > 0:
            return True
        # 처음 열 때 '열림'인데 글자가 0자인 적이 있었다. forceopen 으로 다시 여니 정상이었다.
        try:
            hwp.Clear(1)
        except Exception as exc:
            if is_hwp_gone_error(exc):
                raise
        if try_open("forceopen:true") or try_open(""):
            return text_length(hwp) > 0
    elif try_open("forceopen:true"):
        return text_length(hwp) > 0
    raise RuntimeError(OPEN_FAIL + (" (" + errors[-1] + ")" if errors else ""))


def save_hwpx(hwp, path: str) -> None:
    errors: list[str] = []
    for file_format in ("HWPX", "HWPXDocument"):
        try:
            hwp.SaveAs(path, file_format, "")
            if os.path.exists(path) and os.path.getsize(path) > 0:
                return
        except Exception as exc:
            if is_hwp_gone_error(exc):
                raise
            errors.append(f"SaveAs({file_format}): {exc}")
    raise RuntimeError("HWPX로 저장하지 못했습니다. " + " | ".join(errors[-2:]))


def convert_one(hwp, src: Path, dst: Path) -> bool:
    """임시 폴더에 복사해 열고 저장한 뒤 dst 로 옮긴다(원본은 건드리지 않음). 글자를 읽었으면 True."""
    temp_dir = Path(tempfile.mkdtemp(prefix="pdf2hwpx_"))
    try:
        tmp_in = temp_dir / "input.pdf"
        tmp_out = temp_dir / "output.hwpx"
        shutil.copy2(str(src), str(tmp_in))
        has_text = open_pdf(hwp, str(tmp_in))
        try:
            save_hwpx(hwp, str(tmp_out))
        finally:
            try:
                hwp.Clear(1)
            except Exception as exc:
                if is_hwp_gone_error(exc):
                    raise
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_out), str(dst))
        return has_text
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# ------------------------------------------------------------------ 일괄 변환
def convert_pdfs_to_hwpx(
    files: list[Path],
    folder: Path | None = None,
    visible: bool = False,
    log: LogCallback | None = None,
    cancel: CancelCheck | None = None,
    appdata: str | Path | None = None,
) -> PdfToHwpxBatchResult:
    def emit(message: str = "") -> None:
        if log is not None and message:
            log(message)

    def cancelled() -> bool:
        try:
            return bool(cancel and cancel())
        except Exception:
            return False

    ordered = [Path(p).resolve() for p in files if is_pdf_file(p)]
    if not ordered:
        raise ValueError("변환할 PDF 파일이 없습니다.")
    ensure_pywin32_available()
    import pythoncom

    batch = PdfToHwpxBatchResult()
    emit(f"PDF {len(ordered)}개를 한글(HWPX)로 바꿉니다.")

    # 한글을 띄우기 전에 확인 창을 꺼 둔다(띄운 뒤에 적으면 그 한글에는 안 먹을 수 있다).
    notice = turn_off_pdf_notice(appdata)
    if any(v in ("unreadable", "error") for v in notice.values()):
        emit("한글 설정 파일(dialog.xml)을 고치지 못했습니다. " + NOTICE_HINT)

    pythoncom.CoInitialize()
    hwp = None
    try:
        hwp, secured = create_hwp_object(visible)
        if not secured:
            emit(ALLOW_HINT)
        version = hwp_version(hwp)
        later = turn_off_pdf_notice(appdata, version)
        if any(name not in notice and value == "written" for name, value in later.items()):
            # 이 한글의 설정 폴더가 없었다(한글을 처음 쓰는 PC). 이번에는 창이 뜰 수 있다.
            emit(NOTICE_HINT)

        for index, src in enumerate(ordered, start=1):
            if cancelled():
                batch.stopped = True
                emit("중지했습니다. 그때까지 바꾼 파일은 그대로 둡니다.")
                break
            dst, renamed = output_path_for(src, folder)
            emit(f"[{index}/{len(ordered)}] {src.name} → {dst.name}")
            try:
                if hwp is None:
                    hwp, secured = create_hwp_object(visible)
                    emit("  앞 파일에서 한글이 꺼져 다시 띄웠습니다.")
                try:
                    has_text = convert_one(hwp, src, dst)
                except Exception as exc:
                    if not is_hwp_gone_error(exc):
                        raise
                    quit_hwp(hwp)
                    hwp = None
                    hwp, secured = create_hwp_object(visible)
                    emit("  한글이 응답하지 않아 다시 띄워 한 번 더 합니다.")
                    try:
                        has_text = convert_one(hwp, src, dst)
                    except Exception as retry_exc:
                        if is_hwp_gone_error(retry_exc):
                            quit_hwp(hwp)
                            hwp = None
                            raise RuntimeError("이 파일을 바꾸는 중 한글이 두 번 꺼졌습니다.") from retry_exc
                        raise
                batch.success_count += 1
                batch.renamed_count += int(renamed)
                item = PdfToHwpxResult(src, dst, True, renamed=renamed, no_text=not has_text)
                if not has_text:
                    batch.no_text_count += 1
                    emit("  글자를 읽지 못한 채 저장했습니다. 한글로 열어 확인해 주세요.")
                batch.results.append(item)
            except Exception as exc:
                message = (str(exc).strip().splitlines() or ["변환 실패"])[0][:200]
                batch.fail_count += 1
                emit(f"  ! {message}")
                batch.results.append(PdfToHwpxResult(src, dst, False, error=message))
    finally:
        try:
            quit_hwp(hwp)
        finally:
            hwp = None
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
    return batch
