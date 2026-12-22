from __future__ import annotations

import io
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

# MuPDF(복구에 사용)는 깨진 PDF 를 만나면 "MuPDF error: ..." 를 stdout 으로 찍는다.
# 앱은 stdout 을 결과(JSON)로 읽으므로 불러올 때 한 번 stdout 밖으로 돌리고 표시를 끈다.
os.environ.setdefault("PYMUPDF_SUGGEST_LAYOUT_ANALYZER", "0")
import pymupdf  # noqa: E402
from pypdf import PdfReader, PdfWriter  # noqa: E402
# ImageOps·ImageSequence 는 설치본(PyInstaller)에 빠질 수 있어 Image 만 쓴다.
from PIL import Image  # noqa: E402

if hasattr(pymupdf, "no_recommend_layout"):
    pymupdf.no_recommend_layout()
try:
    pymupdf.set_messages(stream=sys.stderr)
except Exception:
    pass
try:
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
except Exception:
    pass

# pypdf 경고("EOF marker not found" 등)가 오류 창에 영어로 섞이지 않게 줄인다.
logging.getLogger("pypdf").setLevel(logging.ERROR)

try:
    import pythoncom  # type: ignore
    import win32com.client  # type: ignore
    import win32com.client.dynamic  # type: ignore
    PYWIN32_AVAILABLE = True
except Exception:
    pythoncom = None
    win32com = None
    PYWIN32_AVAILABLE = False

SUPPORTED_IMG = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
# Word 가 여는 문서. 화면(toolSchemas.ts)이 .doc 도 고르게 한다.
SUPPORTED_DOCX = {".doc", ".docx"}
SUPPORTED_HWP = {".hwp", ".hwpx"}
SUPPORTED_PDF = {".pdf"}
SUPPORTED_PPT = {".ppt", ".pptx"}
SUPPORTED_ALL = SUPPORTED_PDF | SUPPORTED_IMG | SUPPORTED_DOCX | SUPPORTED_HWP | SUPPORTED_PPT

ProgressFn = Optional[Callable[[str], None]]

HWP_ALLOW_NOTICE = "한글에서 파일 접근 허용 창이 뜨면 [허용]을 눌러 주세요."


def describe_pdf_error(error: BaseException) -> str:
    """PDF 라이브러리의 영어 오류를 짧은 한국어 사유로 바꾼다. 이미 한국어면 그대로 둔다."""
    text = str(error).strip()
    probe = f"{type(error).__name__} {text} {error!r}".lower()
    if any(key in probe for key in ("decrypt", "encrypt", "password")):
        return "암호가 걸린 PDF라 열 수 없습니다. 암호를 해제한 뒤 다시 시도하세요."
    if any(key in probe for key in (
        "failed to open", "eof", "startxref", "xref", "stream has ended",
        "invalid pdf header", "/root", "trailer", "pdfreaderror", "pdfstreamerror",
        "filedataerror", "emptyfileerror", "not a pdf",
    )):
        return "PDF 파일이 손상되었거나 PDF 형식이 아닙니다."
    if re.search(r"[가-힣]", text):
        return text
    return f"처리하지 못했습니다. ({text or type(error).__name__})"


def wait_for_file_stable(path: Path, timeout_sec: float = 10.0, interval_sec: float = 0.25) -> None:
    start = time.time()
    last_size = -1
    same_count = 0
    while time.time() - start < timeout_sec:
        if not path.exists():
            time.sleep(interval_sec)
            continue
        try:
            sz = path.stat().st_size
        except Exception:
            time.sleep(interval_sec)
            continue

        if sz == last_size and sz > 0:
            same_count += 1
            if same_count >= 2:
                return
        else:
            same_count = 0
            last_size = sz

        time.sleep(interval_sec)


def is_pdf_file(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(5)
        return head == b"%PDF-"
    except Exception:
        return False


def human_size(num_bytes: int) -> str:
    n = float(num_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(n)} {unit}"
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


def _safe_temp_name(ext: str) -> str:
    ext = (ext or "").lower()
    if not ext.startswith("."):
        ext = "." + ext
    return "input" + ext


def unique_temp_pdf(tmp_dir: Path, src: Path) -> Path:
    """변환 결과를 둘 임시 PDF 경로. 이름(확장자 뺀 부분)이 같은 입력이 여럿이어도
    (a/scan.jpg 와 b/scan.jpg, 보고서.hwp 와 보고서.docx) 서로 덮어쓰지 않게 번호를 붙인다."""
    tmp_dir = Path(tmp_dir)
    candidate = tmp_dir / f"{src.stem}.pdf"
    number = 1
    while candidate.exists():
        candidate = tmp_dir / f"{src.stem}({number}).pdf"
        number += 1
    # 자리를 먼저 잡아 두어 같은 이름을 두 번 고르지 않게 한다.
    candidate.touch()
    return candidate


def _rmtree_retry(path: Path, retries: int = 25, delay: float = 0.15) -> None:
    for _ in range(retries):
        try:
            shutil.rmtree(path, ignore_errors=False)
            return
        except Exception:
            time.sleep(delay)
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


# ── 인쇄 방식(모아 찍기 등) 되돌리기 ─────────────────────────────────────────
# 한글의 'PDF로 저장'은 문서에 저장된 인쇄 방식을 그대로 따른다. 문서를 '2쪽 모아 찍기'로
# 저장해 두었으면 PDF 도 두 쪽이 한 장에 모여 나온다(한컴 포럼: 최신 패치에서도 같음).
# hwpx 는 settings.xml 의 PrintMethod 에 인쇄 방식이 적혀 있어(0 = 기본 인쇄·자동 인쇄),
# 임시 사본에서 이 값만 0 으로 바꾼 뒤 연다. hwp 는 한 번 hwpx 로 저장해 같은 방법을 쓴다.
# 원본 파일은 건드리지 않는다.
_PRINT_METHOD = re.compile(
    rb'(<(?:[\w.-]+:)?config-item\b[^>]*\bname="PrintMethod"[^>]*>)\s*(-?\d+)\s*(</(?:[\w.-]+:)?config-item>)'
)


def hwpx_print_method(path: Path) -> int | None:
    """hwpx 의 인쇄 방식 값. 적혀 있지 않거나 읽지 못하면 None(기본 인쇄로 본다)."""
    try:
        with zipfile.ZipFile(path) as zf:
            data = zf.read("settings.xml")
    except Exception:
        return None
    m = _PRINT_METHOD.search(data)
    return int(m.group(2)) if m else None


def reset_hwpx_print_method(path: Path, dest: Path | None = None) -> bool:
    """hwpx 의 인쇄 방식이 기본 인쇄(0)가 아니면 0 으로 바꿔 쓴다. 바꿨으면 True.
    dest 가 없으면 path 를 고쳐 쓰고, 있으면 path 는 그대로 두고 dest 에 쓴다.
    다른 항목·순서·압축 방식은 그대로 둔다(mimetype 이 맨 앞에 무압축으로 남아야 한다)."""
    method = hwpx_print_method(path)
    if not method:
        return False
    path = Path(path)
    target = Path(dest) if dest is not None else path
    temp = target.with_name(target.name + ".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(temp, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "settings.xml":
                data = _PRINT_METHOD.sub(lambda m: m.group(1) + b"0" + m.group(3), data, count=1)
            dst.writestr(info, data)
    os.replace(temp, target)
    return True


def _save_as_hwpx(hwp, path: Path) -> bool:
    """열려 있는 문서를 hwpx 로 저장한다(인쇄 방식 확인용 임시 사본). 실패하면 False."""
    for fmt in ("HWPX", "HWPXDocument"):
        try:
            if hwp.SaveAs(str(path), fmt, "") is False:
                continue
            if path.exists() and path.stat().st_size > 0:
                with open(path, "rb") as f:
                    if f.read(2) == b"PK":
                        return True
        except Exception:
            continue
    return False


def _register_hwp_security_module(hwp) -> Tuple[bool, str]:
    """한글의 파일 접근 보안 모듈을 등록한다. hwp_to_hwpx_converter 와 같은 순서로 시도한다."""
    module_names = [
        os.environ.get("HWP_FILE_PATH_CHECKER_MODULE", "").strip(),
        "SecurityModule",
        "FilePathCheckerModule",
        "FilePathCheckerModuleExample",
    ]
    tried: set = set()
    for module_name in module_names:
        if not module_name or module_name in tried:
            continue
        tried.add(module_name)
        try:
            if bool(hwp.RegisterModule("FilePathCheckDLL", module_name)):
                return True, module_name
        except Exception:
            continue
    return False, ""


def _hwp_alive(hwp) -> bool:
    """한글이 꺼지지 않고 응답하는지."""
    try:
        hwp.XHwpWindows.Item(0)
        return True
    except Exception:
        return False


def _set_hwp_visible(hwp, visible: bool) -> None:
    try:
        hwp.XHwpWindows.Item(0).Visible = visible
    except Exception:
        pass


# ── 한글 하나로 여러 파일 (1.6.3) ─────────────────────────────────────────────
# 예전에는 파일마다 한글을 새로 띄우고 끝나면 껐다. 업무용 PC에서 한 파일 걸러 한 번씩
# '보안 모듈 등록 실패 + HWPFrame.HwpObject.Open 오류'가 났다(10개 중 2·4·6·8·10번째, 실패한 5개만
# 다시 넣어도 2·4번째만 실패). 앞 파일의 한글이 아직 꺼지는 중에 다음 한글을 띄운 것으로 보고,
# 한 번 실행하는 동안 한글을 하나만 띄워 쓰고, 끌 때는 그 한글(Hwp.exe)이 실제로 끝날 때까지 기다린다.
_HWP_EXE = "hwp.exe"
_EXIT_WAIT_SEC = 15.0


def _hwp_pids() -> set:
    """지금 떠 있는 Hwp.exe 의 프로세스 번호. 윈도가 아니거나 읽지 못하면 빈 집합."""
    if os.name != "nt":
        return set()
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == wintypes.HANDLE(-1).value:
            return set()
        found = set()
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() == _HWP_EXE:
                    found.add(int(entry.th32ProcessID))
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
        return found
    except Exception:
        return set()


def _wait_pids_exit(pids: set, timeout_sec: float = _EXIT_WAIT_SEC) -> None:
    """이 도구가 띄운 한글이 실제로 끝날 때까지 기다린다(최대 timeout_sec)."""
    if os.name != "nt" or not pids:
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        deadline = time.time() + timeout_sec
        for pid in pids:
            handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
            if not handle:
                continue  # 이미 끝남
            try:
                left = max(0, int((deadline - time.time()) * 1000))
                kernel32.WaitForSingleObject(handle, left)
            finally:
                kernel32.CloseHandle(handle)
    except Exception:
        pass


class HancomSession:
    """한 번 실행하는 동안 쓸 한글 하나. start 는 필요할 때 부르고, close 는 꼭 부른다."""

    def __init__(self, progress=None):
        self.hwp = None
        self.progress = progress
        self._pids: set = set()
        self._com = False

    def _note(self, text: str) -> None:
        if self.progress is not None:
            try:
                self.progress(text)
            except Exception:
                pass

    def start(self, label: str = ""):
        if not self._com:
            pythoncom.CoInitialize()
            self._com = True
        before = _hwp_pids()
        hwp = win32com.client.dynamic.Dispatch("HWPFrame.HwpObject")
        self._pids = _hwp_pids() - before
        self.hwp = hwp
        try:
            secured = _register_hwp_security_module(hwp)[0]
            # 보안 모듈이 없으면 한글이 '접근 허용' 창을 띄운다. 창을 숨기면 그 창도 안 보여
            # 누를 수 없고 변환이 끝나지 않으므로, 그때는 한글 창을 보여 준다.
            try:
                hwp.XHwpWindows.Item(0).Visible = not secured
            except Exception:
                pass
            if not secured:
                self._note(f"{label}: {HWP_ALLOW_NOTICE}" if label else HWP_ALLOW_NOTICE)
        except BaseException:
            self.stop()
            raise
        return hwp

    def alive(self) -> bool:
        if self.hwp is None:
            return False
        try:
            self.hwp.XHwpWindows.Item(0)
            return True
        except Exception:
            return False

    def clear(self) -> None:
        if self.hwp is not None:
            try:
                self.hwp.Clear(1)
            except Exception:
                pass

    def stop(self) -> None:
        """한글을 끄고 그 한글이 실제로 끝날 때까지 기다린다. 꺼진 한글이면 기다리기만 한다."""
        hwp, self.hwp = self.hwp, None
        if hwp is not None:
            try:
                hwp.Clear(1)
            except Exception:
                pass
            try:
                hwp.Quit()
            except Exception:
                pass
        hwp = None
        _wait_pids_exit(self._pids)
        self._pids = set()

    def restart(self, label: str = ""):
        self.stop()
        return self.start(label)

    def close(self) -> None:
        try:
            self.stop()
        finally:
            # CoUninitialize 보다 먼저 한글 연결을 놓아야 한다.
            if self._com:
                self._com = False
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False


def convert_with_hancom(
    input_path: Path,
    output_path: Path,
    progress: ProgressFn = None,
    session: Optional["HancomSession"] = None,
) -> Tuple[bool, str]:
    """hwp·hwpx 를 PDF 로. session 을 주면 그 한글을 그대로 쓰고(여러 파일), 없으면 이 파일만 한글을 띄웠다 끈다.
    실패하면 그 한글을 끄고(끝날 때까지 기다린 뒤) 새로 띄워 한 번 더 한다(1.6.3)."""
    if not PYWIN32_AVAILABLE:
        return False, "pywin32(win32com/pythoncom) 미설치 또는 로드 실패"

    own = session is None
    if own:
        session = HancomSession(progress)
    try:
        ok, msg, can_retry = _convert_with_hancom_once(session, input_path, output_path, progress)
        if ok or not can_retry:
            return ok, msg
        if progress is not None:
            progress(f"{Path(input_path).name}: 한글을 다시 띄워 한 번 더 합니다.")
        session.stop()
        ok, msg, _ = _convert_with_hancom_once(session, input_path, output_path, progress)
        return ok, msg
    finally:
        if own:
            session.close()


def _convert_with_hancom_once(
    session: "HancomSession", input_path: Path, output_path: Path, progress: ProgressFn
) -> Tuple[bool, str, bool]:
    """한 번 해 본다. (성공, 문구, 다시 해 볼 만한지) — 한글을 띄우지 못한 것은 다시 하지 않는다."""
    input_path = Path(input_path).resolve()
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if session.hwp is not None and not session.alive():
        session.stop()  # 앞 파일에서 꺼진 한글
    if session.hwp is None:
        try:
            session.start(input_path.name)
        except Exception as e:
            return False, f"한글(HWP)을 실행할 수 없습니다. 한글 설치 여부를 확인하세요. ({e})", False

    temp_dir = None
    try:
        hwp = session.hwp
        temp_dir = Path(tempfile.mkdtemp(prefix="hwp2pdf_"))
        ext = input_path.suffix.lower()
        tmp_in = temp_dir / _safe_temp_name(ext)
        tmp_out = temp_dir / "output.pdf"

        shutil.copy2(str(input_path), str(tmp_in))

        # 인쇄 방식이 모아 찍기 등으로 저장돼 있어도 PDF 는 기본 인쇄(한 쪽에 한 쪽)로 만든다.
        if ext == ".hwpx":
            try:
                reset_hwpx_print_method(tmp_in)
            except Exception:
                pass  # 고치지 못하면 예전처럼 그대로 연다

        def _open(path: Path) -> None:
            # 예전에는 실패하면 hwp.Open(경로) 로 한 번 더 열었는데, 그 호출은 늘
            # '매개 변수의 개수가 잘못되었습니다' 로 실패해 첫 오류를 가렸다(한글 2020 에서 확인).
            # 열기가 False 를 돌려주면(접근 허용 창에서 '허용 안 함' 등) 빈 문서가 PDF 로 만들어지므로 실패로 본다.
            if hwp.Open(str(path), "", "") is False:
                raise RuntimeError(f"한글이 파일을 열지 못했습니다. 접근 허용 창이 떴다면 [허용]을 눌러 주세요. ({path.name})")

        _open(tmp_in)

        if ext == ".hwp":
            # hwp 는 인쇄 방식을 바로 고칠 수 없어 hwpx 사본으로 저장해 보고, 바꿔야 하면 고친 사본을 연다.
            # 한글은 방금 저장한 사본을 열어 둔 채라 그 파일은 덮어쓸 수 없다(액세스 거부, 실제 한글에서 확인).
            # 그래서 0 으로 바꾼 내용은 새 파일(print_fixed.hwpx)로 쓴다.
            tmp_x = temp_dir / "print_check.hwpx"
            tmp_fixed = temp_dir / "print_fixed.hwpx"
            try:
                needs_reset = _save_as_hwpx(hwp, tmp_x) and reset_hwpx_print_method(tmp_x, tmp_fixed)
            except Exception:
                needs_reset = False
            if not _hwp_alive(hwp):
                # 어떤 hwp 는 hwpx 로 저장하는 순간 한글이 꺼진다(사용자매뉴얼 7개, 한글 2020·2024).
                # 같은 문서를 한글로 hwp 사본에 다시 저장해 열면 꺼지지 않았으므로 그렇게 한 번 더 한다.
                if progress is not None:
                    progress(f"{input_path.name}: 한글이 꺼져 다시 띄웠습니다. 한글로 한 번 다시 저장한 뒤 변환합니다.")
                hwp = session.restart(input_path.name)
                _open(tmp_in)
                tmp_re = temp_dir / "resaved.hwp"
                hwp.SaveAs(str(tmp_re), "HWP", "")
                hwp.Clear(1)
                _open(tmp_re)
                try:
                    tmp_x.unlink(missing_ok=True)  # 꺼질 때 반쯤 쓰인 사본이 남았을 수 있다
                except Exception:
                    pass
                try:
                    needs_reset = _save_as_hwpx(hwp, tmp_x) and reset_hwpx_print_method(tmp_x, tmp_fixed)
                except Exception:
                    needs_reset = False
                if not _hwp_alive(hwp):
                    return False, "이 파일을 변환하는 중 한글이 두 번 꺼졌습니다.", False
                tmp_in = tmp_re
            if needs_reset:
                try:
                    hwp.Clear(1)
                    _open(tmp_fixed)
                except Exception:
                    # 사본을 열지 못하면 원래 문서로 예전처럼 만든다.
                    hwp.Clear(1)
                    _open(tmp_in)

        try:
            ps = hwp.HParameterSet.HFileOpenSave
            hwp.HAction.GetDefault("FileSaveAs", ps.HSet)
            ps.filename = str(tmp_out)
            ps.Format = "PDF"
            hwp.HAction.Execute("FileSaveAs", ps.HSet)
        except Exception as e:
            try:
                hwp.SaveAs(str(tmp_out), "PDF")
            except Exception:
                return False, f"PDF 저장 실패: {e}", True

        wait_for_file_stable(tmp_out)

        if (not tmp_out.exists()) or tmp_out.stat().st_size == 0:
            return False, "PDF 생성 실패(파일이 생성되지 않음)", True
        if not is_pdf_file(tmp_out):
            return False, "PDF 생성 실패(%PDF- 헤더 불일치)", True

        try:
            if output_path.exists():
                output_path.unlink(missing_ok=True)
            shutil.move(str(tmp_out), str(output_path))
        except Exception:
            shutil.copy2(str(tmp_out), str(output_path))

        return True, "OK", False

    except Exception as e:
        return False, f"변환 중 오류: {e}", True

    finally:
        # 임시 파일을 지우고 다음 파일을 열려면 한글이 쥐고 있는 문서를 먼저 닫아야 한다.
        session.clear()
        if temp_dir is not None and temp_dir.exists():
            _rmtree_retry(temp_dir)


def convert_with_word(input_path: Path, output_path: Path) -> Tuple[bool, str]:
    """.doc/.docx 를 Word 로 PDF 로 저장한다. 사용자가 열어 둔 Word 를 건드리지 않게 새 Word 를 띄운다."""
    if not PYWIN32_AVAILABLE:
        return False, "pywin32(win32com/pythoncom) 미설치 또는 로드 실패"

    input_path = Path(input_path).resolve()
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    pythoncom.CoInitialize()
    word = None
    temp_dir = None
    try:
        temp_dir = Path(tempfile.mkdtemp(prefix="docx2pdf_"))
        # 확장자를 그대로 둬야 Word 가 .doc(예전 형식)도 제대로 연다.
        tmp_in = temp_dir / _safe_temp_name(input_path.suffix)
        tmp_out = temp_dir / "output.pdf"
        shutil.copy2(str(input_path), str(tmp_in))

        # Dispatch 는 이미 떠 있는 사용자의 Word 에 붙는다. 그러면 Visible=False·Quit() 가
        # 사용자가 작업하던 문서까지 숨기거나 닫는다. DispatchEx 로 따로 띄운다.
        try:
            word = win32com.client.DispatchEx("Word.Application")
        except Exception as e:
            return False, f"Word를 실행할 수 없습니다. Microsoft Word 설치 여부를 확인하세요. ({e})"
        word.Visible = False
        try:
            word.DisplayAlerts = 0
        except Exception:
            pass

        doc = word.Documents.Open(str(tmp_in))
        try:
            doc.ExportAsFixedFormat(OutputFileName=str(tmp_out), ExportFormat=17)
        finally:
            doc.Close(False)

        wait_for_file_stable(tmp_out)

        if (not tmp_out.exists()) or tmp_out.stat().st_size == 0:
            return False, "PDF 생성 실패(파일이 생성되지 않음)"
        if not is_pdf_file(tmp_out):
            return False, "PDF 생성 실패(%PDF- 헤더 불일치)"

        try:
            if output_path.exists():
                output_path.unlink(missing_ok=True)
            shutil.move(str(tmp_out), str(output_path))
        except Exception:
            shutil.copy2(str(tmp_out), str(output_path))

        return True, "OK"

    except Exception as e:
        return False, f"Word 변환 실패: {e}"

    finally:
        try:
            if word is not None:
                try:
                    word.Quit()
                except Exception:
                    pass
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
            if temp_dir is not None and temp_dir.exists():
                _rmtree_retry(temp_dir)


def convert_with_powerpoint(input_path: Path, output_path: Path) -> Tuple[bool, str]:
    if not PYWIN32_AVAILABLE:
        return False, "pywin32(win32com/pythoncom) 미설치 또는 로드 실패"

    input_path = Path(input_path).resolve()
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    pythoncom.CoInitialize()
    ppt = None
    ppt_in_use = False
    temp_dir = None
    try:
        temp_dir = Path(tempfile.mkdtemp(prefix="ppt2pdf_"))
        ext = input_path.suffix.lower()
        tmp_in = temp_dir / _safe_temp_name(ext)
        tmp_out = temp_dir / "output.pdf"
        shutil.copy2(str(input_path), str(tmp_in))

        # DispatchEx 로 새로 띄운다. 다만 PowerPoint 는 한 번에 하나만 떠서 사용자가
        # 이미 열어 둔 PowerPoint 에 붙을 수 있으므로, 그때는 끝나고 Quit() 하지 않는다.
        try:
            ppt = win32com.client.DispatchEx("PowerPoint.Application")
        except Exception as e:
            return False, f"PowerPoint를 실행할 수 없습니다. PowerPoint 설치 여부를 확인하세요. ({e})"
        try:
            if int(ppt.Presentations.Count) > 0:
                ppt_in_use = True
        except Exception:
            pass
        try:
            ppt.Visible = 1
        except Exception:
            pass

        pres = None
        try:
            try:
                pres = ppt.Presentations.Open(str(tmp_in), WithWindow=False)
            except Exception:
                pres = ppt.Presentations.Open(str(tmp_in))
            pres.SaveAs(str(tmp_out), 32)
        finally:
            try:
                if pres is not None:
                    pres.Close()
            except Exception:
                pass

        wait_for_file_stable(tmp_out)

        if (not tmp_out.exists()) or tmp_out.stat().st_size == 0:
            return False, "PDF 생성 실패(파일이 생성되지 않음)"
        if not is_pdf_file(tmp_out):
            return False, "PDF 생성 실패(%PDF- 헤더 불일치)"

        try:
            if output_path.exists():
                output_path.unlink(missing_ok=True)
            shutil.move(str(tmp_out), str(output_path))
        except Exception:
            shutil.copy2(str(tmp_out), str(output_path))

        return True, "OK"

    except Exception as e:
        return False, f"PowerPoint 변환 실패: {e}"

    finally:
        try:
            if ppt is not None and not ppt_in_use:
                try:
                    ppt.Quit()
                except Exception:
                    pass
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
            if temp_dir is not None and temp_dir.exists():
                _rmtree_retry(temp_dir)


def _image_frame_to_pdf_ready(frame: Image.Image) -> Image.Image:
    """PDF 로 저장할 수 있는 RGB/L 이미지로 바꾼다. 16비트·투명·팔레트·CMYK 등 어떤 모드든 받는다."""
    mode = frame.mode
    if mode in ("RGB", "L", "CMYK", "1"):
        return frame
    if mode.startswith("I") or mode == "F":
        # 16비트 흑백 등: 그대로 L 로 바꾸면 255 를 넘는 값이 모두 흰색이 된다. 범위를 줄여 옮긴다.
        gray = frame.convert("F")
        low, high = gray.getextrema()
        top = 65535.0 if high > 255 and high <= 65535 else float(high or 1)
        if top <= 255:
            top = 255.0
        return gray.point(lambda value: value * 255.0 / top).convert("L")
    if mode in ("RGBA", "LA", "PA") or (mode == "P" and "transparency" in frame.info):
        rgba = frame.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    return frame.convert("RGB")


# EXIF 방향 값 → 똑바로 세우는 변환 (PIL.ImageOps.exif_transpose 와 같은 표)
_EXIF_ORIENTATION = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def _upright(frame: Image.Image, orientation) -> Image.Image:
    method = _EXIF_ORIENTATION.get(orientation)
    return frame.transpose(method) if method is not None else frame


# 이미지 한 쪽의 크기. Pillow 는 해상도를 주지 않으면 72dpi(1픽셀 = 1pt)로 쪽을 만든다.
# 1.4.9까지는 늘 그렇게 만들어, 300dpi 로 스캔한 A4(2480×3508)가 87×124cm 쪽이 됐다.
A4_SHORT_PT, A4_LONG_PT = 595.28, 841.89
A3_SHORT_PT, A3_LONG_PT = 841.89, 1190.55
_PAGE_SLACK = 1.01  # 3508 / 300 × 72 = 841.92 처럼 반올림으로 조금 넘는 것을 받는다.


def _fits_a3(width_pt: float, height_pt: float) -> bool:
    short, long = sorted((width_pt, height_pt))
    return short <= A3_SHORT_PT * _PAGE_SLACK and long <= A3_LONG_PT * _PAGE_SLACK


def _image_dpi(info: dict) -> Optional[Tuple[float, float]]:
    """이미지에 적힌 dpi(가로, 세로). 없거나 0·1 처럼 비정상(50 미만)이면 None."""
    try:
        x, y = float(info["dpi"][0]), float(info["dpi"][1])
    except Exception:
        return None
    return (x, y) if x >= 50 and y >= 50 else None


def image_page_dpi(width_px: int, height_px: int, dpi: Optional[Tuple[float, float]]) -> Tuple[float, float]:
    """이미지 한 쪽을 PDF 에 넣을 해상도(가로, 세로 dpi). 쪽 크기만 정하고 픽셀은 줄이지 않는다.

    1) 지금처럼 72dpi 로 넣어도 A3 안이면 그대로 둔다(작은 캡처처럼 이미 정상인 것은 바꾸지 않음).
    2) A3보다 크면, 이미지에 적힌 dpi 로 잰 크기가 A3 안일 때 그 크기(300dpi A4 스캔 → A4, A3 스캔 → A3).
    3) 그래도 크면(dpi 가 없거나 72·96 처럼 종이 크기를 알려 주지 못함) 폭을 A4 폭에 맞춘다.
       가로가 더 길면 A4 가로 폭. A4 폭보다 좁은 이미지는 키우지 않는다.
    """
    if _fits_a3(width_px, height_px):
        return 72.0, 72.0
    if dpi and _fits_a3(width_px * 72.0 / dpi[0], height_px * 72.0 / dpi[1]):
        return dpi
    target = A4_LONG_PT if width_px > height_px else A4_SHORT_PT
    resolution = max(72.0, width_px * 72.0 / target)
    return resolution, resolution


def image_to_pdf(src: Path, out: Path) -> None:
    """이미지를 PDF 로. 사진의 회전 정보(EXIF)를 반영하고, 여러 쪽 TIFF 는 모든 쪽을 넣는다.
    쪽 크기는 쪽마다 image_page_dpi 로 정한다."""
    with Image.open(src) as im:
        pages = []
        # 여러 쪽은 TIFF 만 쪽으로 본다(움직이는 WEBP 의 장면을 쪽으로 늘어놓지 않게).
        count = int(getattr(im, "n_frames", 1) or 1) if src.suffix.lower() in (".tif", ".tiff") else 1
        for index in range(max(1, count)):
            im.seek(index)
            try:
                orientation = im.getexif().get(0x0112)
            except Exception:
                orientation = None
            dpi = _image_dpi(im.info)
            if dpi and orientation in (5, 6, 7, 8):
                dpi = (dpi[1], dpi[0])  # 90도 돌려 세우면 가로·세로 dpi 도 바뀐다.
            frame = _image_frame_to_pdf_ready(_upright(im.copy(), orientation))
            pages.append((frame, image_page_dpi(frame.width, frame.height, dpi)))
    if len(pages) == 1:
        frame, dpi = pages[0]
        frame.save(out, "PDF", dpi=dpi)
        return
    # Pillow 는 여러 쪽을 한 번에 저장하면 모든 쪽에 같은 해상도를 쓴다. 쪽마다 따로 저장해 잇는다.
    writer = PdfWriter()
    for frame, dpi in pages:
        buffer = io.BytesIO()
        frame.save(buffer, "PDF", dpi=dpi)
        buffer.seek(0)
        for page in PdfReader(buffer).pages:
            writer.add_page(page)
    with open(out, "wb") as handle:
        writer.write(handle)


def ensure_pdf(
    src: Path, tmp_dir: Path, progress: ProgressFn = None, hancom: Optional[HancomSession] = None
) -> Tuple[Optional[Path], Optional[str]]:
    """hancom: 여러 파일을 바꿀 때 함께 쓸 한글(1.6.3). 없으면 한글 파일마다 한글을 띄웠다 끈다."""
    ext = src.suffix.lower()

    if ext in SUPPORTED_PDF:
        return (src, None) if is_pdf_file(src) else (None, "PDF 파일이 아니거나 손상되었습니다.")

    if ext in SUPPORTED_IMG:
        out = unique_temp_pdf(tmp_dir, src)
        try:
            image_to_pdf(src, out)
            wait_for_file_stable(out)
            return (out, None) if is_pdf_file(out) else (None, "이미지를 PDF로 바꾸지 못했습니다.")
        except Exception as e:
            return None, f"이미지를 PDF로 바꾸지 못했습니다. ({e})"

    if ext in SUPPORTED_DOCX:
        out = unique_temp_pdf(tmp_dir, src)
        ok, msg = convert_with_word(src, out)
        return (out, None) if ok else (None, msg)

    if ext in SUPPORTED_HWP:
        out = unique_temp_pdf(tmp_dir, src)
        ok, msg = convert_with_hancom(src, out, progress, hancom)
        return (out, None) if ok else (None, msg)

    if ext in SUPPORTED_PPT:
        out = unique_temp_pdf(tmp_dir, src)
        ok, msg = convert_with_powerpoint(src, out)
        return (out, None) if ok else (None, msg)

    return None, "지원하지 않는 파일 형식입니다."


def repair_pdf_if_needed(src_pdf: Path, tmp_dir: Path) -> Path:
    """손상된 PDF 를 PyMuPDF 로 열어(자동 복구) 새로 저장한다. 실패하면 원본 경로를 돌려준다.
    설치본에 함께 들어가는 PyMuPDF 만 쓴다(pikepdf 는 설치본에 없다)."""
    repaired = Path(tmp_dir) / f"{src_pdf.stem}__repaired.pdf"
    number = 1
    while repaired.exists():
        repaired = Path(tmp_dir) / f"{src_pdf.stem}__repaired({number}).pdf"
        number += 1
    try:
        doc = pymupdf.open(str(src_pdf), filetype="pdf")
    except Exception:
        return src_pdf
    try:
        if doc.needs_pass or doc.page_count == 0:
            return src_pdf
        doc.save(str(repaired), garbage=3, clean=True, deflate=True)
    except Exception:
        return src_pdf
    finally:
        doc.close()
    if repaired.exists() and repaired.stat().st_size > 0 and is_pdf_file(repaired):
        return repaired
    return src_pdf


class _EncryptedPdf(RuntimeError):
    pass


def merge_pdf_ordered(
    pdf_paths: List[Path],
    output_path: Path,
    names: Optional[Sequence[str]] = None,
) -> Tuple[List[str], List[Tuple[str, str]]]:
    """PDF 를 순서대로 합친다. names 를 주면 결과·실패 목록에 그 이름(원본 파일 이름)을 쓴다."""
    if not pdf_paths:
        raise ValueError("병합할 파일이 없습니다.")

    writer = PdfWriter()
    ok_files: List[str] = []
    bad_files: List[Tuple[str, str]] = []
    labels = list(names) if names is not None else [Path(fp).name for fp in pdf_paths]

    # 복구본은 사용자 폴더가 아니라 임시 폴더에 둔다.
    tmp_dir = Path(tempfile.mkdtemp(prefix="jbedu_pdf_repair_"))

    try:
        for fp, label in zip(pdf_paths, labels):
            fp = Path(fp)
            if not is_pdf_file(fp):
                bad_files.append((label, "PDF 파일이 아니거나 손상되었습니다."))
                continue

            try:
                reader = PdfReader(str(fp), strict=False)

                if getattr(reader, "is_encrypted", False):
                    try:
                        if reader.decrypt("") == 0:
                            raise _EncryptedPdf()
                    except Exception:
                        raise _EncryptedPdf()

                pages = list(reader.pages)
                for page in pages:
                    writer.add_page(page)
                ok_files.append(label)

            except _EncryptedPdf:
                bad_files.append((label, "암호가 걸린 PDF라 합칠 수 없습니다. 암호를 해제한 뒤 다시 시도하세요."))
                continue
            except Exception as e1:
                try:
                    repaired = repair_pdf_if_needed(fp, tmp_dir)
                    if repaired != fp:
                        reader2 = PdfReader(str(repaired), strict=False)
                        for page in list(reader2.pages):
                            writer.add_page(page)
                        ok_files.append(label + " (복구 후 병합)")
                        continue
                except Exception:
                    pass
                bad_files.append((label, describe_pdf_error(e1)))

        if len(writer.pages) == 0:
            msg = "병합할 페이지가 없습니다.\n"
            if bad_files:
                msg += "\n[실패 파일]\n" + "\n".join([f"- {n}: {err}" for n, err in bad_files[:10]])
            raise RuntimeError(msg)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "wb") as f:
            writer.write(f)

        return ok_files, bad_files

    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)