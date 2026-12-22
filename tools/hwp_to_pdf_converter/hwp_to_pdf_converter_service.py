from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Callable, Tuple

import pythoncom
import win32com.client
import win32com.client.dynamic


SUPPORTED_EXTS = {".hwp", ".hwpx"}

ProgressCallback = Callable[[str], None]
CancelCheck = Callable[[], bool]

ALLOW_HINT = "한글이 파일 접근을 물으면 [허용]을 눌러 주세요."


def is_supported_hwp_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in SUPPORTED_EXTS


def list_hwp_files_in_folder(folder: Path) -> list[Path]:
    return sorted([p.resolve() for p in folder.iterdir() if is_supported_hwp_file(p)])


def safe_basename(name: str) -> str:
    n = (name or "").strip()
    n = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", n)
    n = re.sub(r"\s+", " ", n).strip()
    n = re.sub(r"[\.\s]+$", "", n)
    return n or "output"


def _safe_temp_name(ext: str) -> str:
    ext = (ext or "").lower()
    if not ext.startswith("."):
        ext = "." + ext
    return "input" + ext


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


def get_hwp_object():
    """한글을 늦은 바인딩(dynamic)으로 부른다.

    win32com.client.Dispatch 는 임시 폴더(gen_py)의 한글 기능 목록 캐시를 믿고 쓰는데,
    그 캐시가 망가진 PC 에서는 "has no attribute 'CLSIDToPackageMap'" 로 한글을 부르지도
    못한다. 늦은 바인딩은 캐시를 쓰지 않는다(한글 파일 취합과 같은 방식).
    """
    errors = []
    for pid in ("HWPFrame.HwpObject", "HwpFrame.HwpObject", "HWPFrame.HwpObject.1"):
        try:
            return win32com.client.dynamic.Dispatch(pid)
        except Exception as e:
            errors.append(str(e))
    raise RuntimeError(
        "한글(HWP) COM 객체를 생성할 수 없습니다. 한글 설치 상태를 확인해 주세요. "
        f"(내부 오류: {errors[-1] if errors else ''})"
    )


def _hwp_alive(hwp) -> bool:
    """한글이 꺼지지 않고 응답하는지."""
    try:
        hwp.XHwpWindows.Item(0)
        return True
    except Exception:
        return False


def register_security_module(hwp) -> bool:
    """한글이 파일 접근 허락 창을 띄우지 않게 하는 보안 모듈. 설치 방식마다 이름이 달라
    여러 개를 시도한다. 하나도 등록되지 않으면 False."""
    names = [
        os.environ.get("HWP_FILE_PATH_CHECKER_MODULE", "").strip(),
        "SecurityModule",
        "FilePathCheckerModule",
        "FilePathCheckerModuleExample",
    ]
    tried = set()
    for name in names:
        if not name or name in tried:
            continue
        tried.add(name)
        try:
            if hwp.RegisterModule("FilePathCheckDLL", name):
                return True
        except Exception:
            continue
    return False


def _open_document(hwp, path: str) -> None:
    """문서를 연다. 열지 못하면 예외. Open 이 False 를 돌려주거나 문서가 비어 있으면
    한글은 처음 빈 문서를 그대로 들고 있어, 그대로 저장하면 빈 PDF 가 나온다."""
    # 예전에는 실패하면 hwp.Open(경로) 로 한 번 더 열었는데, 그 호출은 늘 '매개 변수의 개수가 잘못되었습니다'로
    # 실패해 첫 오류를 가렸다(한글 2020 에서 확인, 다형식 PDF 통합 1.5.4 와 같음).
    result = hwp.Open(path, "", "")
    if result is not None and not result:
        raise RuntimeError("한글에서 파일을 열지 못했습니다.")
    try:
        opened_path = hwp.Path
    except Exception:
        opened_path = None
    if isinstance(opened_path, str) and not opened_path.strip():
        raise RuntimeError("한글에서 파일을 열지 못했습니다(빈 문서).")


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
        hwp = get_hwp_object()
        self._pids = _hwp_pids() - before
        self.hwp = hwp
        try:
            secured = register_security_module(hwp)
            # 보안 모듈이 없으면 한글이 '접근 허용' 창을 띄운다. 창을 숨기면 그 창도 안 보여
            # 누를 수 없고 변환이 끝나지 않으므로, 그때는 한글 창을 보여 준다.
            try:
                hwp.XHwpWindows.Item(0).Visible = not secured
            except Exception:
                pass
            if not secured:
                self._note(ALLOW_HINT)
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
    progress: ProgressCallback | None = None,
    session: "HancomSession | None" = None,
) -> Tuple[bool, str]:
    """hwp·hwpx 를 PDF 로. session 을 주면 그 한글을 그대로 쓰고(여러 파일), 없으면 이 파일만 한글을 띄웠다 끈다.
    실패하면 그 한글을 끄고(끝날 때까지 기다린 뒤) 새로 띄워 한 번 더 한다(1.6.3, 다형식 PDF 통합과 같음)."""
    own = session is None
    if own:
        session = HancomSession(progress)
    try:
        ok, msg, can_retry = _convert_with_hancom_once(session, input_path, output_path, progress)
        if ok or not can_retry:
            return ok, msg
        if progress is not None:
            try:
                progress(f"{Path(input_path).name}: 한글을 다시 띄워 한 번 더 합니다.")
            except Exception:
                pass
        session.stop()
        ok, msg, _ = _convert_with_hancom_once(session, input_path, output_path, progress)
        return ok, msg
    finally:
        if own:
            session.close()


def _convert_with_hancom_once(
    session: "HancomSession",
    input_path: Path,
    output_path: Path,
    progress: ProgressCallback | None,
) -> Tuple[bool, str, bool]:
    """한 번 해 본다. (성공, 문구, 다시 해 볼 만한지) — 한글을 띄우지 못한 것은 다시 하지 않는다."""
    input_path = Path(input_path).resolve()
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if session.hwp is not None and not session.alive():
        session.stop()  # 앞 파일에서 꺼진 한글
    if session.hwp is None:
        try:
            session.start()
        except Exception as e:
            return False, f"변환 중 오류: {e}", False

    temp_dir = None
    try:
        hwp = session.hwp

        # 원본 프로그램처럼 임시폴더에 복사해서 열기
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

        try:
            _open_document(hwp, str(tmp_in))
        except Exception as e:
            return False, str(e), True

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
                # 같은 문서를 한글로 hwp 사본에 다시 저장해 열면 꺼지지 않았으므로 그렇게 한 번 더 한다(1.5.4 PDF 통합과 같음).
                if progress is not None:
                    try:
                        progress(f"{input_path.name}: 한글이 꺼져 다시 띄웠습니다. 한글로 한 번 다시 저장한 뒤 변환합니다.")
                    except Exception:
                        pass
                hwp = session.restart()
                try:
                    _open_document(hwp, str(tmp_in))
                    tmp_re = temp_dir / "resaved.hwp"
                    hwp.SaveAs(str(tmp_re), "HWP", "")
                    hwp.Clear(1)
                    _open_document(hwp, str(tmp_re))
                except Exception as e:
                    return False, str(e), False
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
                    _open_document(hwp, str(tmp_fixed))
                except Exception:
                    # 사본을 열지 못하면 원래 문서로 예전처럼 만든다.
                    try:
                        hwp.Clear(1)
                        _open_document(hwp, str(tmp_in))
                    except Exception as e:
                        return False, str(e), True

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

        if not tmp_out.exists() or tmp_out.stat().st_size == 0:
            return False, "PDF 파일이 생성되지 않았습니다.", True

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
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                pass


def build_output_pdf_path(src: Path, output_dir: Path) -> Path:
    """같은 이름의 PDF 가 이미 있으면 덮어쓰지 않고 '이름(1).pdf' 로 만든다."""
    base = safe_basename(src.stem)
    path = output_dir / f"{base}.pdf"
    index = 1
    while path.exists():
        path = output_dir / f"{base}({index}).pdf"
        index += 1
    return path


def convert_files(
    file_paths: list[Path],
    output_dir: Path,
    progress: ProgressCallback | None = None,
    cancel: CancelCheck | None = None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """파일마다 PDF 로 바꾼다. 중지 신호가 오면 하던 파일까지 마치고 멈춘다
    (그때는 성공+실패 수가 입력 수보다 적다)."""
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    ok_files: list[str] = []
    bad_files: list[tuple[str, str]] = []
    hinted = False

    def emit(text: str) -> None:
        nonlocal hinted
        if progress is None:
            return
        if text == ALLOW_HINT:
            # 한글을 다시 띄우면 같은 안내가 반복된다. 한 번만 알린다.
            if hinted:
                return
            hinted = True
        try:
            progress(text)
        except Exception:
            pass

    # 한글 하나로 모든 파일을 바꾼다(1.6.3). 파일마다 띄웠다 끄면 업무용 PC에서 앞 한글이 꺼지는 중에
    # 다음 한글이 떠 한 파일 걸러 열기가 실패했다(다형식 PDF 통합에서 확인).
    session = HancomSession(emit)
    try:
        for index, src in enumerate(file_paths, start=1):
            try:
                if cancel is not None and cancel():
                    emit("중지했습니다. 그때까지 바꾼 파일은 그대로 둡니다.")
                    break
            except Exception:
                pass

            src = Path(src).resolve()

            if not src.exists():
                bad_files.append((src.name, "파일이 존재하지 않습니다."))
                continue

            if src.suffix.lower() not in SUPPORTED_EXTS:
                bad_files.append((src.name, "지원하지 않는 확장자입니다."))
                continue

            if len(file_paths) > 1:
                emit(f"[{index}/{len(file_paths)}] {src.name}")
            out_pdf = build_output_pdf_path(src, output_dir)
            ok, msg = convert_with_hancom(src, out_pdf, progress=emit, session=session)
            if ok:
                ok_files.append(src.name)
            else:
                bad_files.append((src.name, msg))
                emit(f"{src.name}: 변환하지 못했습니다 ({msg})")

    finally:
        session.close()

    return ok_files, bad_files
