"""한글 보안 모듈 등록(1.5.8) — 한글이 '파일 접근을 허용할까요' 창을 띄우지 않게 한다.

숨은 한글로 파일을 열고 저장하는 도구는 한글에 RegisterModule("FilePathCheckDLL", "FilePathCheckerModule")를 부른다.
이 이름이 사용자 레지스트리(HKCU\\Software\\HNC\\HwpAutomation\\Modules)에 보안 모듈 DLL 경로로 적혀 있어야
한글이 파일마다 묻지 않는다. 지금까지는 이 등록을 해 주는 곳이 없어, 등록되지 않은 PC에서는 창이 계속 떴다.

- DLL: 한컴이 개발자용으로 공개한 보안 모듈(보안모듈(Automation).zip). pyhwpx(MIT)·hwpapi(MIT) 패키지에 들어 있는 것과
  같은 파일을 tools/_vendor 에 넣어 함께 배포한다(출처: tools/_vendor/LICENSES/hancom-security-module.txt).
- 관리자 권한 없이 사용자 영역(HKCU)만 쓴다. 한글이 설치된 PC에서만, 한글을 쓰는 도구를 실행할 때만 한다.
- 다른 프로그램이 이미 등록해 둔 값(가리키는 파일이 있는 것)은 건드리지 않는다.
- 무엇이 잘못돼도 도구는 그대로 돈다(창이 뜰 뿐이다).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 숨은 한글(HWPFrame.HwpObject)로 파일을 여는 도구. 새 도구가 생기면 여기에 넣는다(시험이 빠진 것을 잡는다).
HWP_TOOLS = {
    "document_privacy_masker",
    "hwp_collector",
    "hwp_compress",
    "hwp_to_hwpx_converter",
    "hwp_to_pdf_converter",
    "multi_format_pdf_combiner",
    "pdf_to_hwpx_converter",
}

KEY = r"Software\HNC\HwpAutomation\Modules"
NAME = "FilePathCheckerModule"
DLL = "FilePathCheckerModule.dll"


def dll_candidates(tools_root: Path) -> list[Path]:
    """보안 모듈 DLL 자리. 도구를 새로 받은 경우(앱 데이터 폴더)에도 설치 폴더의 것을 찾는다."""
    found = [tools_root / "_vendor" / DLL]
    exe_dir = Path(sys.executable).resolve().parent
    found += [exe_dir / "_up_" / "tools" / "_vendor" / DLL, exe_dir / "tools" / "_vendor" / DLL]
    return found


def find_dll(tools_root: Path) -> Path | None:
    for path in dll_candidates(tools_root):
        if path.is_file():
            return path
    return None


def hancom_installed(winreg) -> bool:
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"HWPFrame.HwpObject\CLSID"))
        return True
    except OSError:
        return False


def ensure_registered(tools_root: Path, winreg=None) -> str:
    """등록 상태를 맞춘다. 돌려주는 값: already · registered · no-hancom · no-dll · not-windows · error."""
    if winreg is None:
        if os.name != "nt":
            return "not-windows"
        import winreg  # noqa: PLC0415
    try:
        if not hancom_installed(winreg):
            return "no-hancom"
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_READ)
            try:
                value, _kind = winreg.QueryValueEx(key, NAME)
            finally:
                winreg.CloseKey(key)
        except OSError:
            value = ""
        if value and os.path.isfile(str(value)):
            return "already"
        dll = find_dll(tools_root)
        if dll is None:
            return "no-dll"
        key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_WRITE)
        try:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, str(dll))
        finally:
            winreg.CloseKey(key)
        return "registered"
    except Exception:
        return "error"
