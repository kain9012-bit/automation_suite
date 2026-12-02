"""한글 양식 채우기(1.5.8) — 엑셀 자료를 한글 양식의 {{항목}} 자리에 넣어 한 파일에 여러 장, 또는 자료 한 줄(사람·학교 등)마다 한글·PDF로 만든다.

화면(HwpFormFillPanel)과 주고받는 일
- app_data:   엑셀 파일 읽기 또는 붙여넣은 글 읽기 → 항목 이름·자료
- app_fields: 양식의 {{항목}} 목록(한글에 열려 있으면 저장 전 고침까지)
- app_insert: 열어 둔 한글의 커서 자리에 {{항목}} 넣기
- app_generate: 만들기

예전 '한글(HWP) 서식 일괄 생성기 v0.4'(C:\\work\\hwp_batch_generator)를 바탕으로 했다. 조건 태그와 누름틀은 넣지 않는다.
"""
from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

import hff_hancom as hancom
from hff_table import (
    fields_in_text,
    parse_pasted,
    read_excel,
    render_name,
    suggest_column,
    tokens_in_text,
)

TEMPLATE_EXTS = (".hwp", ".hwpx")

Progress = Optional[Callable[[str], None]]
Cancel = Optional[Callable[[], bool]]


def _emit(progress: Progress, text: str) -> None:
    if progress is not None:
        try:
            progress(text)
        except Exception:
            pass


def _template(payload: dict[str, Any]) -> Path:
    raw = str(payload.get("template") or "").strip()
    if not raw:
        raise ValueError("한글 양식 파일(hwp·hwpx)을 고르세요.")
    path = Path(raw).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"양식 파일을 찾을 수 없습니다: {path}")
    if path.suffix.lower() not in TEMPLATE_EXTS:
        raise ValueError("양식은 한글 파일(hwp·hwpx)이어야 합니다.")
    return path


# ------------------------------------------------------------------ 자료
def app_data(payload: dict[str, Any]) -> dict[str, Any]:
    text = payload.get("text")
    if isinstance(text, str):
        table = parse_pasted(text)
    else:
        raw = str(payload.get("excel") or "").strip()
        if not raw:
            raise ValueError("엑셀 파일을 고르거나 범위를 복사해 붙여넣으세요.")
        path = Path(raw).expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(f"엑셀 파일을 찾을 수 없습니다: {path}")
        table = read_excel(path, payload.get("sheet") or None)
    return {"ok": True, "message": f"{len(table['rows'])}건을 읽었습니다.", **table}


# ------------------------------------------------------------------ 양식 항목
def _open_text(template: Path) -> Optional[str]:
    """한글에 열려 있는 양식의 글(저장하지 않은 고침 포함). 열려 있지 않으면 None."""
    try:
        hwp, doc = hancom.find_open_template(template)
    except Exception:
        return None
    if doc is None:
        return None
    try:
        doc.SetActive_XHwpDocument()
    except Exception:
        pass
    return hancom.document_text(hwp)


def _disk_text(template: Path, progress: Progress = None) -> str:
    """디스크에 저장된 양식의 글. hwpx 는 한글 없이, hwp 는 보이지 않는 한글로 읽는다."""
    if template.suffix.lower() == ".hwpx":
        try:
            return hancom.hwpx_text(template)
        except Exception:
            pass
    _emit(progress, "한글로 양식을 읽는 중입니다.")
    work = Path(tempfile.mkdtemp(prefix="jbedu_hff_scan_"))
    hwp = None
    import pythoncom

    pythoncom.CoInitialize()
    try:
        copy = work / ("template" + template.suffix.lower())
        shutil.copy2(template, copy)
        hwp, _secured = hancom.new_hwp()
        hancom.open_doc(hwp, str(copy))
        text = hancom.document_text(hwp)
        # 머리말·꼬리말은 본문 글에 없을 수 있어 hwpx 로 한 번 더 읽는다.
        xcopy = work / "scan.hwpx"
        try:
            hwp.SaveAs(str(xcopy), "HWPX", "")
            text += "\n" + hancom.hwpx_text(xcopy)
        except Exception:
            pass
        return text
    finally:
        hancom.quit_hwp(hwp)
        hwp = None
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
        shutil.rmtree(work, ignore_errors=True)


def scan_fields(template: Path, progress: Progress = None) -> dict[str, Any]:
    open_text = None
    try:
        import pythoncom

        pythoncom.CoInitialize()
        open_text = _open_text(template)
    except Exception:
        open_text = None
    if open_text is not None and template.suffix.lower() == ".hwp":
        text, source = open_text, "open"
    else:
        disk = _disk_text(template, progress)
        text = disk + ("\n" + open_text if open_text else "")
        source = "open" if open_text is not None else "file"
    return {"fields": fields_in_text(text), "open": open_text is not None, "source": source}


def app_fields(payload: dict[str, Any], progress: Progress = None) -> dict[str, Any]:
    headers = [str(h) for h in payload.get("headers") or []]
    if isinstance(payload.get("fields"), list):
        # 자료만 바뀌었을 때: 양식은 다시 읽지 않고 짝 제안만 돌려준다.
        names = [str(f) for f in payload["fields"]]
        return {"ok": True, "message": "", "fields": names, "suggest": {n: suggest_column(n, headers) for n in names}}
    template = _template(payload)
    found = scan_fields(template, progress)
    headers = [str(h) for h in payload.get("headers") or []]
    found["suggest"] = {name: suggest_column(name, headers) for name in found["fields"]}
    found["ok"] = True
    found["message"] = f"양식에서 항목 {len(found['fields'])}개를 찾았습니다."
    return found


def app_current(payload: dict[str, Any]) -> dict[str, Any]:
    """지금 한글에서 쓰는 문서(사용자가 마지막으로 쓴, 화면에 보이는 한글의 문서)와 그 {{항목}}.
    양식 파일을 따로 고르지 않아도 되게 한다. 문서를 바꾸지 않으므로(활성 문서를 그대로 읽음) 자주 불러도 된다."""
    import pythoncom

    pythoncom.CoInitialize()
    headers = [str(h) for h in payload.get("headers") or []]
    hwp = hancom.last_used_hwp()
    if hwp is None:
        return {"ok": True, "message": "", "path": "", "name": "", "reason": "no-hancom", "fields": [], "suggest": {}}
    try:
        info = hancom.doc_info(hwp.XHwpDocuments.Active_XHwpDocument)
    except Exception:
        info = {"path": "", "name": "", "modified": False}
    if not info["path"]:
        return {"ok": True, "message": "", **info, "reason": "unsaved", "fields": [], "suggest": {}}
    names = fields_in_text(hancom.document_text(hwp))
    return {"ok": True, "message": "", **info, "reason": "", "fields": names,
            "suggest": {n: suggest_column(n, headers) for n in names}}


def app_insert(payload: dict[str, Any]) -> dict[str, Any]:
    template = _template(payload)
    field = str(payload.get("field") or "").strip()
    if not field or "{" in field or "}" in field:
        raise ValueError("넣을 항목 이름이 올바르지 않습니다.")
    import pythoncom

    pythoncom.CoInitialize()
    hancom.insert_at_cursor(template, "{{" + field + "}}")
    text = _open_text(template) or ""
    return {"ok": True, "message": f"{{{{{field}}}}}을(를) 넣었습니다.", "fields": fields_in_text(text), "open": True}


# ------------------------------------------------------------------ 만들기
def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for n in range(2, 10000):
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"같은 이름의 파일이 너무 많습니다: {path.name}")


def _clean(value: Any) -> str:
    return "" if value is None else str(value)


def app_generate(payload: dict[str, Any], progress: Progress = None, cancel: Cancel = None) -> dict[str, Any]:
    template = _template(payload)
    rows = [row for row in (payload.get("rows") or []) if isinstance(row, dict)]
    if not rows:
        raise ValueError("넣을 자료가 없습니다. 엑셀 파일을 고르거나 범위를 붙여넣으세요.")
    mapping = {str(k): _clean(v) for k, v in (payload.get("mapping") or {}).items()}
    outputs = {str(x) for x in payload.get("outputs") or []} & {"hwp", "pdf", "merged"}
    if not outputs:
        raise ValueError("만들 결과(한 파일에 여러 장·줄마다 한글·줄마다 PDF)를 하나 이상 고르세요.")
    pattern = str(payload.get("name_pattern") or "").strip() or "{번호}"
    ext = template.suffix.lower()

    out_raw = str(payload.get("output") or "").strip()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(out_raw).expanduser().resolve() if out_raw else template.parent / f"{template.stem}_채우기_{stamp}"

    import pythoncom

    pythoncom.CoInitialize()
    notes: list[str] = []
    try:
        if hancom.save_open_template(template):
            notes.append("한글에서 고친 양식을 저장한 뒤 만들었습니다.")
            _emit(progress, notes[-1])
    except hancom.HancomError:
        raise
    except Exception:
        pass

    work = Path(tempfile.mkdtemp(prefix="jbedu_hff_"))
    hwp = None
    made: list[str] = []
    failed: list[dict[str, str]] = []
    stopped = False
    try:
        base = work / ("template" + ext)
        shutil.copy2(template, base)
        hwp, secured = hancom.new_hwp()
        if not secured:
            _emit(progress, hancom.ALLOW_HINT)

        # PDF 는 문서에 저장된 인쇄 방식(모아 찍기 등)을 따르므로 기본 인쇄로 바꾼 hwpx 사본을 양식으로 쓴다.
        if "pdf" in outputs:
            fixed = work / "template_print.hwpx"
            try:
                if ext == ".hwpx":
                    shutil.copy2(base, fixed)
                else:
                    hancom.open_doc(hwp, str(base))
                    hwp.SaveAs(str(fixed), "HWPX", "")
                if fixed.exists() and hancom.reset_print_method(fixed):
                    base = fixed
            except Exception:
                pass
            if not hancom.alive(hwp):
                hwp, _ = hancom.new_hwp()

        # 양식에 실제로 쓰인 {{ }} 모양(띄어쓰기가 섞인 것 포함)을 모은다.
        hancom.open_doc(hwp, str(base))
        text = hancom.document_text(hwp)
        if ext == ".hwpx" or base.suffix.lower() == ".hwpx":
            try:
                text += "\n" + hancom.hwpx_text(base)
            except Exception:
                pass
        tokens = tokens_in_text(text)
        fields = list(dict.fromkeys(list(tokens) + list(mapping)))
        fields = [f for f in fields if f]
        if not fields:
            raise ValueError("양식에 {{항목}}이 없습니다. 한글에서 넣을 자리에 항목을 넣고 저장한 뒤 다시 해 보세요.")
        out_dir.mkdir(parents=True, exist_ok=True)
        for name in fields:
            tokens.setdefault(name, [])
            if "{{" + name + "}}" not in tokens[name]:
                tokens[name].append("{{" + name + "}}")

        def fill(row: dict) -> None:
            # 모두 바꾸기는 문서 전체에 걸린다. 앞서 채운 부분에는 {{ }}가 남아 있지 않으므로 새로 넣은 양식만 바뀐다.
            for field in fields:
                column = mapping.get(field, "")
                value = _clean(row.get(column, "")) if column else ""
                replacement = hancom.to_replace_text(value)
                for token in tokens[field]:
                    hancom.replace_all(hwp, token, replacement)

        total = len(rows)
        # 한 파일에 여러 장: 한글 메일 머지처럼 처음부터 한 문서에 만든다. 첫 줄을 채운 뒤, 줄마다 문서 끝에
        # 양식을 '쪽 모양 유지(구역 유지)'로 끼워 넣고(새 쪽에서 시작) 그 부분만 채운다. 줄마다 파일을 만들지 않는다.
        if "merged" in outputs:
            merged_path = _unique(out_dir / f"{template.stem}_전체{ext}")
            for attempt in (1, 2):
                try:
                    doc = work / ("merged" + base.suffix.lower())
                    shutil.copy2(base, doc)
                    hancom.open_doc(hwp, str(doc))
                    count = 0
                    for index, row in enumerate(rows, start=1):
                        if cancel is not None and cancel():
                            stopped = True
                            break
                        _emit(progress, f"[한 파일 {index}/{total}] {render_name(pattern, row, mapping, index)}")
                        if index > 1:
                            hancom.insert_file(hwp, base)
                        fill(row)
                        count += 1
                    if count:
                        hancom.save_as(hwp, merged_path)
                        made.append(str(merged_path))
                    break
                except Exception as exc:
                    if attempt == 1 and not hancom.alive(hwp):
                        _emit(progress, "한 파일을 만드는 중 한글이 꺼져 다시 띄우고 처음부터 다시 만듭니다.")
                        hwp, _ = hancom.new_hwp()
                        continue
                    reason = str(exc).strip().splitlines()[-1] if str(exc).strip() else type(exc).__name__
                    failed.append({"name": merged_path.name, "error": reason})
                    _emit(progress, f"한 파일을 만들지 못했습니다 ({reason})")
                    break

        if outputs & {"hwp", "pdf"} and not stopped:
            for index, row in enumerate(rows, start=1):
                if cancel is not None and cancel():
                    stopped = True
                    break
                name = render_name(pattern, row, mapping, index)
                _emit(progress, f"[{index}/{total}] {name}")
                for attempt in (1, 2):
                    try:
                        hancom.open_doc(hwp, str(base))
                        fill(row)
                        if "hwp" in outputs:
                            target = _unique(out_dir / f"{name}{ext}")
                            hancom.save_as(hwp, target)
                            made.append(str(target))
                        if "pdf" in outputs:
                            target = _unique(out_dir / f"{name}.pdf")
                            hancom.save_as(hwp, target)
                            made.append(str(target))
                        break
                    except Exception as exc:
                        if attempt == 1 and not hancom.alive(hwp):
                            # 한글이 꺼졌으면 다시 띄워 이 줄만 한 번 더 한다.
                            _emit(progress, f"{name}: 한글이 꺼져 다시 띄웠습니다.")
                            hwp, _ = hancom.new_hwp()
                            continue
                        reason = str(exc).strip().splitlines()[-1] if str(exc).strip() else type(exc).__name__
                        failed.append({"name": name, "error": reason})
                        _emit(progress, f"{name}: 만들지 못했습니다 ({reason})")
                        break
    finally:
        hancom.quit_hwp(hwp)
        hwp = None
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
        shutil.rmtree(work, ignore_errors=True)

    kinds = []
    if "hwp" in outputs:
        kinds.append("줄마다 한글")
    if "pdf" in outputs:
        kinds.append("줄마다 PDF")
    if "merged" in outputs:
        kinds.append("한 파일에 여러 장")
    message = f"{len(rows)}건을 만들었습니다 ({', '.join(kinds)})." if not failed else f"{len(rows)}건 중 일부를 만들지 못했습니다 ({', '.join(kinds)})."
    if stopped:
        message = "중지했습니다. 그때까지 만든 것만 남겼습니다."
    names = "\n".join(f"· {Path(p).name}" for p in made[:10]) + (f"\n· 외 {len(made) - 10}개" if len(made) > 10 else "")
    lines = "".join(f"\n· {item['name']}: {item['error']}" for item in failed[:10])
    level = "success" if not failed and not stopped else "warning"
    return {
        "ok": True,
        "message": message,
        "output": str(out_dir),
        "outputs": [{"path": p} for p in made],
        "failed": failed,
        "stopped": stopped,
        "notes": notes,
        "popup": {
            "level": level,
            "title": "양식을 채웠습니다" if level == "success" else "일부만 만들었습니다",
            "message": message + ("\n" + "\n".join(notes) if notes else "") + f"\n저장 폴더: {out_dir}\n\n{names}"
            + (f"\n\n만들지 못한 것{lines}" if lines else ""),
        },
    }
