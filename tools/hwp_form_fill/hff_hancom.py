"""한글 양식 채우기 — 한글(COM)로 하는 일.

- 열어 둔 한글 찾기: 실행 중인 개체 목록(ROT)에서 '!HwpObject.' 이름을 찾는다. 새 한글을 띄우지 않는다.
  JBEdu FORM(runtime.py)·pyhwpx(MIT)·hwpapi(MIT)가 쓰는 방식과 같다.
- 만들기: 보이지 않는 한글을 따로 띄워(한글 파일 취합·한글→PDF 변환과 같은 늦은 바인딩) 양식 사본을 열고
  모두 바꾸기(AllReplace)로 {{항목}}을 채운 뒤 저장한다. 대화창을 끄는 값(SetMessageBoxMode)은 pyhwpx 를 따랐다.
- 한 파일에 여러 장(기본): 한글 메일 머지처럼 처음부터 한 문서에 만든다. 문서 끝에 양식을 InsertFile(구역 유지,
  '한글 파일 취합'과 같은 방식)로 끼워 넣어 새 쪽을 만들고 그 부분만 채운다. 줄마다 파일을 만들지 않는다.
"""
from __future__ import annotations

import ntpath
import os
import re
import zipfile
from pathlib import Path
from typing import Any

ALLOW_HINT = "한글이 파일 접근을 물으면 [허용]을 눌러 주세요."
# 확인 창은 [확인], 예/아니오 창은 [예]를 저절로 누른다(pyhwpx find_replace_all 과 같은 값). 끝나면 0xFFFFF 로 푼다.
MSGBOX_AUTO = 0x2FFF1
MSGBOX_RESET = 0xFFFFF


class HancomError(RuntimeError):
    pass


# ------------------------------------------------------------------ 한글 띄우기
def new_hwp():
    """보이지 않는 새 한글. 늦은 바인딩이라 gen_py 캐시가 망가진 PC에서도 된다(한글 파일 취합과 같음)."""
    import win32com.client.dynamic

    errors = []
    for pid in ("HWPFrame.HwpObject", "HwpFrame.HwpObject", "HWPFrame.HwpObject.1", "HwpFrame.HwpObject.1"):
        try:
            hwp = win32com.client.dynamic.Dispatch(pid)
            break
        except Exception as exc:
            errors.append(str(exc))
    else:
        raise HancomError("한글 프로그램을 부르지 못했습니다. 한글이 설치되어 있는지 확인해 주세요.\n"
                          f"(내부 오류: {errors[-1] if errors else ''})")
    secured = register_security(hwp)
    try:
        hwp.XHwpWindows.Item(0).Visible = not secured  # 보안 모듈이 없으면 '접근 허용' 창을 누를 수 있게 보여 준다
    except Exception:
        pass
    try:
        hwp.SetMessageBoxMode(MSGBOX_AUTO)
    except Exception:
        pass
    return hwp, secured


def register_security(hwp) -> bool:
    for name in (os.environ.get("HWP_FILE_PATH_CHECKER_MODULE", "").strip(), "SecurityModule",
                 "FilePathCheckerModule", "FilePathCheckerModuleExample"):
        if not name:
            continue
        try:
            if hwp.RegisterModule("FilePathCheckDLL", name):
                return True
        except Exception:
            continue
    return False


def alive(hwp) -> bool:
    try:
        hwp.XHwpWindows.Item(0)
        return True
    except Exception:
        return False


def quit_hwp(hwp) -> None:
    if hwp is None:
        return
    for call in (lambda: hwp.SetMessageBoxMode(MSGBOX_RESET), lambda: hwp.Clear(1), lambda: hwp.Quit()):
        try:
            call()
        except Exception:
            pass


def open_doc(hwp, path: str) -> None:
    errors = []
    for fmt, option in (("", ""), ("", "forceopen:true"), ("HWP", "forceopen:true")):
        try:
            result = hwp.Open(path, fmt, option)
        except Exception as exc:
            errors.append(str(exc))
            continue
        if result is not None and not result:
            errors.append("한글이 이 파일을 열지 못했습니다.")
            continue
        return
    raise HancomError(errors[-1] if errors else "한글이 이 파일을 열지 못했습니다.")


# ------------------------------------------------------------------ 열어 둔 한글
# JBEdu FORM(C:\work\jb_quickpanel, core/runtime.py)과 같은 방식:
# - 실행 중인 개체 목록(ROT)의 '!HwpObject.x.y'에서 한글을 찾는다. 새 한글을 띄우지 않는다.
# - 화면에 보이는 한글 창이 있는 것만 쓴다. 숨은 한글(이 도구가 만들 때 띄우는 것 등)에는 손대지 않는다.
# - 여러 한글 중에서는 사용자가 마지막으로 쓴 한글 창을 고른다. JBEdu FORM 은 늘 떠 있으며 앞 창을 기억하지만,
#   이 도구는 단추를 누를 때만 잠깐 돌므로 그때 앞 창은 JB업무ON 이다. 그래서 창 겹침 순서(Z 순서)에서
#   가장 위에 있는 한글 창을 '마지막으로 쓴 한글'로 본다.
def running_hwps() -> list[dict[str, Any]]:
    """실행 중인 한글들: [{"hwp", "handles"(창 핸들들), "visible"}]. 없으면 빈 목록."""
    import pythoncom
    import win32com.client.dynamic

    found = []
    try:
        rot = pythoncom.GetRunningObjectTable()
        ctx = pythoncom.CreateBindCtx(0)
        for moniker in rot.EnumRunning():
            try:
                name = str(moniker.GetDisplayName(ctx, None)).strip()
            except Exception:
                continue
            if not re.match(r"^!HwpObject\.\d+\.\d+$", name, re.IGNORECASE):
                continue
            try:
                obj = rot.GetObject(moniker)
                hwp = win32com.client.dynamic.Dispatch(obj.QueryInterface(pythoncom.IID_IDispatch))
            except Exception:
                continue
            handles, visible = _window_state(hwp)
            found.append({"hwp": hwp, "handles": handles, "visible": visible})
    except Exception:
        return []
    return found


def _window_state(hwp) -> tuple[list[int], bool]:
    """한글 개체가 가진 창 핸들들과, 그중 화면에 보이는 창이 있는지."""
    handles: list[int] = []
    visible = False
    try:
        windows = hwp.XHwpWindows
        count = int(windows.Count)
    except Exception:
        return handles, False
    try:
        import win32gui
    except Exception:
        win32gui = None
    for i in range(max(0, count)):
        try:
            window = windows.Item(i)
        except Exception:
            continue
        hwnd = 0
        try:
            hwnd = int(window.WindowHandle or 0)
        except Exception:
            pass
        shown = False
        try:
            shown = bool(window.Visible)
        except Exception:
            pass
        if hwnd and win32gui is not None:
            try:
                if not win32gui.IsWindow(hwnd):
                    continue
                shown = bool(win32gui.IsWindowVisible(hwnd))
            except Exception:
                pass
        if hwnd:
            handles.append(hwnd)
        visible = visible or shown
    return handles, visible


def _hwp_windows_in_z_order() -> list[int]:
    """화면에 보이는 한글(Hwp.exe) 창들, 위에 있는 것부터."""
    try:
        import win32api
        import win32con
        import win32gui
        import win32process
    except Exception:
        return []
    order: list[int] = []
    exe_cache: dict[int, str] = {}

    def exe_of(pid: int) -> str:
        if pid not in exe_cache:
            path = ""
            try:
                # JBEdu FORM(ui_get_process_path)과 같은 권한으로 연다.
                handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
                try:
                    path = win32process.GetModuleFileNameEx(handle, 0)
                finally:
                    win32api.CloseHandle(handle)
            except Exception:
                path = ""
            exe_cache[pid] = path.lower()
        return exe_cache[pid]

    def visit(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.GetParent(hwnd):
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            exe = exe_of(pid).replace("/", "\\")
            title = win32gui.GetWindowText(hwnd) or ""
            # 실행 파일 이름을 못 읽으면(권한) 창 제목으로 본다(JBEdu FORM 의 ui_score_hwp_window 와 같은 단서).
            if exe.endswith("\\hwp.exe") or (not exe and ("- 한글" in title or ".hwp" in title.lower())):
                order.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(visit, None)  # 위에 있는 창부터 차례로 돈다
    except Exception:
        return []
    return order


def _visible(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in items if item["visible"]]


def last_used_hwp():
    """사용자가 마지막으로 쓴 (화면에 보이는) 한글. 없으면 None."""
    items = _visible(running_hwps())
    if not items:
        return None
    for hwnd in _hwp_windows_in_z_order():
        for item in items:
            if hwnd in item["handles"]:
                return item["hwp"]
    return items[0]["hwp"]


def doc_info(doc) -> dict[str, Any]:
    full = ""
    modified = False
    try:
        full = str(doc.FullName or "")
    except Exception:
        pass
    try:
        modified = bool(doc.Modified)
    except Exception:
        pass
    return {"path": full, "name": ntpath.basename(full) if full else "", "modified": modified}


def _same_path(a: str, b: str) -> bool:
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except Exception:
        return False


def find_open_template(template: Path):
    """화면에 보이는 한글에서 양식 문서를 찾는다. (한글, 문서) 또는 (None, None)."""
    for item in _visible(running_hwps()):
        hwp = item["hwp"]
        try:
            docs = hwp.XHwpDocuments
            count = int(docs.Count)
        except Exception:
            continue
        for i in range(count):
            try:
                doc = docs.Item(i)
                full = str(doc.FullName or "")
            except Exception:
                continue
            if full and _same_path(full, str(template)):
                return hwp, doc
    return None, None


def insert_at_cursor(template: Path, text: str) -> None:
    """열어 둔 양식 문서의 커서 자리에 글자를 넣는다."""
    hwp, doc = find_open_template(template)
    if hwp is None:
        raise HancomError("한글에서 이 양식이 열려 있지 않습니다. 한글에서 양식을 열고 넣을 자리를 누른 뒤 다시 해 보세요.")
    try:
        doc.SetActive_XHwpDocument()
    except Exception:
        pass
    try:
        pset = hwp.HParameterSet.HInsertText
        hwp.HAction.GetDefault("InsertText", pset.HSet)
        pset.Text = text
        if hwp.HAction.Execute("InsertText", pset.HSet) is False:
            raise HancomError("InsertText 실패")
    except Exception:
        try:
            hwp.InsertText(text)  # 예전 한글
        except Exception as exc:
            raise HancomError(f"한글 커서 자리에 넣지 못했습니다: {exc}") from exc


def save_open_template(template: Path) -> bool:
    """양식이 한글에 열려 있고 저장하지 않은 고침이 있으면 저장한다. 저장했으면 True."""
    hwp, doc = find_open_template(template)
    if doc is None:
        return False
    try:
        modified = bool(doc.Modified)
    except Exception:
        modified = False
    if not modified:
        return False
    try:
        doc.Save(True)
    except Exception:
        try:
            doc.Save()
        except Exception as exc:
            raise HancomError(f"한글에서 고친 양식을 저장하지 못했습니다. 한글에서 저장(Ctrl+S)한 뒤 다시 해 보세요.\n({exc})") from exc
    return True


# ------------------------------------------------------------------ 채우기·저장
def document_text(hwp) -> str:
    """열린 문서의 글(본문). 실제로 쓰인 {{ }} 모양을 찾는 데 쓴다."""
    for args in (("TEXT", ""), ("UNICODE", "")):
        try:
            text = hwp.GetTextFile(*args)
            if text:
                return str(text)
        except Exception:
            continue
    return ""


def to_replace_text(value: str) -> str:
    """바꿀 글. 칸 안 줄바꿈은 한글 찾아 바꾸기의 문단 나눔 기호(^n)로."""
    value = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "^n".join(value.split("\n"))


def replace_all(hwp, find: str, replace: str) -> None:
    """문서 전체(표·글상자·머리말 포함)에서 모두 바꾸기. 한글은 성공해도 False 를 돌려줄 때가 있어 예외만 실패로 본다."""
    try:
        hwp.HAction.Run("MoveDocBegin")
    except Exception:
        pass
    pset = hwp.HParameterSet.HFindReplace
    hwp.HAction.GetDefault("AllReplace", pset.HSet)
    for name, value in (
        ("FindString", find), ("ReplaceString", replace), ("IgnoreMessage", 1), ("MatchCase", 1),
        ("AllWordForms", 0), ("SeveralWords", 0), ("UseWildCards", 0), ("WholeWordOnly", 0),
        ("AutoSpell", 0), ("FindRegExp", 0), ("FindJaso", 0), ("HanjaFromHangul", 0),
        ("ReplaceMode", 1), ("FindType", 1),
    ):
        try:
            setattr(pset, name, value)
        except Exception:
            pass
    try:
        pset.Direction = hwp.FindDir("AllDoc")
    except Exception:
        try:
            pset.Direction = 2
        except Exception:
            pass
    hwp.HAction.Execute("AllReplace", pset.HSet)


def save_format(path: Path) -> str:
    return {".hwpx": "HWPX", ".pdf": "PDF"}.get(path.suffix.lower(), "HWP")


def _saved_ok(path: Path, fmt: str) -> bool:
    try:
        if not path.exists() or path.stat().st_size == 0:
            return False
        if fmt == "HWPX":
            with open(path, "rb") as f:
                return f.read(2) == b"PK"
        if fmt == "PDF":
            with open(path, "rb") as f:
                return f.read(4) == b"%PDF"
        return True
    except OSError:
        return False


def save_as(hwp, path: Path) -> None:
    """한글·PDF 로 저장. PDF 는 FileSaveAs_S → FileSaveAsPdf → SaveAs 차례로(pyhwpx·한글→PDF 변환과 같음)."""
    fmt = save_format(path)
    errors: list[str] = []
    if fmt == "PDF":
        attempts = []
        for action, attributes in (("FileSaveAs_S", 0), ("FileSaveAsPdf", 16384), ("FileSaveAs", None)):
            def run(action=action, attributes=attributes):
                pset = hwp.HParameterSet.HFileOpenSave
                hwp.HAction.GetDefault(action, pset.HSet)
                pset.filename = str(path)
                pset.Format = "PDF"
                if attributes is not None:
                    try:
                        pset.Attributes = attributes
                    except Exception:
                        pass
                hwp.HAction.Execute(action, pset.HSet)
            attempts.append((action, run))
        attempts.append(("SaveAs", lambda: hwp.SaveAs(str(path), "PDF", "")))
    else:
        attempts = [
            ("SaveAs", lambda: hwp.SaveAs(str(path), fmt, "")),
            ("SaveAs2", lambda: hwp.SaveAs(str(path), fmt)),
        ]
    for name, run in attempts:
        try:
            run()
        except Exception as exc:
            errors.append(f"{name}: {exc}")
        if _saved_ok(path, fmt):
            return
        errors.append(f"{name}: 파일이 만들어지지 않음")
    raise HancomError(f"{path.name} 을(를) 저장하지 못했습니다.\n" + "\n".join(errors[-3:]))


def insert_file(hwp, path: Path) -> None:
    """문서 끝에 다른 한글 파일을 '쪽 모양 유지(구역 유지)'로 끼워 넣는다(한글 파일 취합과 같음)."""
    for action in ("MoveDocEnd", "MoveEndDoc"):
        try:
            hwp.HAction.Run(action)
            break
        except Exception:
            continue
    pset = hwp.HParameterSet.HInsertFile
    hwp.HAction.GetDefault("InsertFile", pset.HSet)
    placed = False
    for name in ("filename", "FileName", "Filename"):
        try:
            setattr(pset, name, str(path))
            placed = True
            break
        except Exception:
            continue
    if not placed:
        raise HancomError("파일 끼워 넣기 설정에 경로를 넣지 못했습니다.")
    for name, value in (("KeepSection", 1), ("KeepCharshape", 1), ("KeepParashape", 1), ("KeepStyle", 1)):
        try:
            setattr(pset, name, value)
        except Exception:
            pass
    result = hwp.HAction.Execute("InsertFile", pset.HSet)
    if result is not None and not result:
        raise HancomError("한글이 파일을 끼워 넣지 못했습니다.")


# ------------------------------------------------------------------ hwpx 를 한글 없이 읽기
def hwpx_text(path: Path) -> str:
    """hwpx(ZIP) 안 본문·머리말의 글. 글자 모양이 바뀌어 {{ }} 가 여러 조각으로 저장돼도 이어 읽는다."""
    parts: list[str] = []
    with zipfile.ZipFile(path) as zf:
        names = sorted(n for n in zf.namelist() if re.match(r"(?i)^Contents/section\d+\.xml$", n))
        for name in names:
            xml = zf.read(name).decode("utf-8", "replace")
            # 문단이 끝나면 줄을 바꾸고, 그 밖의 표시(<hp:t>, 글자 모양 경계 등)는 없앤다.
            xml = re.sub(r"</(?:hp:)?p>", "\n", xml)
            xml = re.sub(r"<[^>]+>", "", xml)
            parts.append(xml)
    import html

    return html.unescape("\n".join(parts))


# ------------------------------------------------------------------ PDF 인쇄 방식
# 한글의 'PDF로 저장'은 문서에 저장된 인쇄 방식(모아 찍기 등)을 따른다. 한글→PDF 변환(hwp_to_pdf_converter)과
# 같이 hwpx 사본의 settings.xml PrintMethod 를 0(기본 인쇄)으로 바꿔 쓴다. 원본은 건드리지 않는다.
_PRINT_METHOD = re.compile(
    rb'(<(?:[\w.-]+:)?config-item\b[^>]*\bname="PrintMethod"[^>]*>)\s*(-?\d+)\s*(</(?:[\w.-]+:)?config-item>)'
)


def reset_print_method(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            data = zf.read("settings.xml")
    except Exception:
        return False
    m = _PRINT_METHOD.search(data)
    if not m or int(m.group(2)) == 0:
        return False
    temp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(temp, "w") as dst:
        for info in src.infolist():
            chunk = src.read(info.filename)
            if info.filename == "settings.xml":
                chunk = _PRINT_METHOD.sub(lambda x: x.group(1) + b"0" + x.group(3), chunk, count=1)
            dst.writestr(info, chunk)
    os.replace(temp, path)
    return True
