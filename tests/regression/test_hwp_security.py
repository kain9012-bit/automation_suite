"""한글 보안 모듈 등록(bridge/hwp_security.py) 회귀 확인 — 윈도·한글 없이 가짜 레지스트리로 돈다.

실행: python tests/regression/test_hwp_security.py   (실패가 하나라도 있으면 종료 코드 1)
"""
from __future__ import annotations

import re
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bridge"))

import hwp_security  # noqa: E402

TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


def eq(a, b, msg=""):
    assert a == b, f"{msg} {a!r} != {b!r}"


class FakeWinreg:
    """필요한 만큼만 흉내 낸 winreg. keys: {(루트, 경로): {이름: 값}}"""

    HKEY_CLASSES_ROOT = "HKCR"
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_WRITE = 2
    REG_SZ = 1

    def __init__(self, hancom=True, value=None):
        self.keys = {}
        if hancom:
            self.keys[("HKCR", r"HWPFrame.HwpObject\CLSID")] = {}
        if value is not None:
            self.keys[("HKCU", hwp_security.KEY)] = {hwp_security.NAME: value}
        self.writes = 0

    def OpenKey(self, root, path, *_):
        if (root, path) not in self.keys:
            raise FileNotFoundError(path)
        return (root, path)

    def CreateKeyEx(self, root, path, *_):
        self.keys.setdefault((root, path), {})
        return (root, path)

    def CloseKey(self, _key):
        pass

    def QueryValueEx(self, key, name):
        values = self.keys[key]
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], 1

    def SetValueEx(self, key, name, _reserved, _kind, value):
        self.keys[key][name] = value
        self.writes += 1


def tools_with_dll(d: str) -> Path:
    root = Path(d) / "tools"
    (root / "_vendor").mkdir(parents=True)
    (root / "_vendor" / hwp_security.DLL).write_bytes(b"MZ")
    return root


@test
def registers_when_missing():
    with tempfile.TemporaryDirectory() as d:
        root = tools_with_dll(d)
        reg = FakeWinreg()
        eq(hwp_security.ensure_registered(root, reg), "registered")
        eq(reg.keys[("HKCU", hwp_security.KEY)][hwp_security.NAME], str(root / "_vendor" / hwp_security.DLL))
        eq(hwp_security.ensure_registered(root, reg), "already", "두 번째는 쓰지 않음")
        eq(reg.writes, 1)


@test
def keeps_other_programs_value():
    with tempfile.TemporaryDirectory() as d:
        root = tools_with_dll(d)
        other = Path(d) / "other.dll"
        other.write_bytes(b"MZ")
        reg = FakeWinreg(value=str(other))
        eq(hwp_security.ensure_registered(root, reg), "already")
        eq(reg.writes, 0)


@test
def replaces_value_whose_file_is_gone():
    with tempfile.TemporaryDirectory() as d:
        root = tools_with_dll(d)
        reg = FakeWinreg(value=str(Path(d) / "지워짐.dll"))
        eq(hwp_security.ensure_registered(root, reg), "registered")


@test
def skips_without_hancom_or_dll():
    with tempfile.TemporaryDirectory() as d:
        root = tools_with_dll(d)
        reg = FakeWinreg(hancom=False)
        eq(hwp_security.ensure_registered(root, reg), "no-hancom")
        eq(reg.writes, 0)
        eq(hwp_security.ensure_registered(Path(d) / "없음", FakeWinreg()), "no-dll")


@test
def error_never_raises():
    class Broken(FakeWinreg):
        def CreateKeyEx(self, *_):
            raise PermissionError("막힘")

    with tempfile.TemporaryDirectory() as d:
        eq(hwp_security.ensure_registered(tools_with_dll(d), Broken()), "error")


@test
def every_hancom_tool_is_listed():
    """숨은 한글을 띄우는 도구가 HWP_TOOLS 에 빠지면 그 도구만 창이 계속 뜬다."""
    found = set()
    for path in (ROOT / "tools").glob("*/*.py"):
        if re.search(r"HWPFrame\.HwpObject", path.read_text(encoding="utf-8", errors="ignore")):
            found.add(path.parent.name)
    eq(sorted(found - hwp_security.HWP_TOOLS), [], "bridge/hwp_security.py HWP_TOOLS 에 넣으세요")


@test
def dll_is_shipped():
    dll = ROOT / "tools" / "_vendor" / hwp_security.DLL
    assert dll.is_file(), dll
    assert dll.read_bytes()[:2] == b"MZ"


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
