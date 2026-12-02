import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { Check, FileSpreadsheet, FileText, FolderOpen, LoaderCircle, Play, Plus, RotateCcw, Square, Stamp } from "lucide-react";
import { cancelNativeTool, openFilePath, resultPath, revealPath, runNativeTool } from "../lib/bridge";
import { filterByExtension, useFileDrop } from "../hooks/useFileDrop";
import type { ToolManifest } from "../types";
import { ResultDialog, readResultPopup, type ResultPopup } from "./ResultDialog";
import "./excel-split-panel.css"; // 결과 고르기 단추·저장 폴더 줄·미리보기 표는 엑셀 분할과 같은 모양
import "./hwp-form-fill.css";

/**
 * 한글 양식 채우기(1.5.8): 엑셀 자료를 한글 양식의 {{항목}} 자리에 넣어, 한 파일에 여러 장(한글 메일 머지처럼) 또는
 * 자료 한 줄(사람·학교 등)마다 한글·PDF 로 만든다.
 *
 * 누르는 곳을 줄였다.
 * - 양식: 지금 한글에서 쓰는 문서를 저절로 쓴다(이 화면을 열 때와 한글에서 돌아올 때마다 다시 본다).
 *   한글에서 다른 문서로 바꾸면 따라간다. 파일을 고르거나 끌어다 놓으면 한글에서 열어 같은 방법으로 쓴다.
 *   열린 한글 찾기는 JBEdu FORM 과 같다(화면에 보이는 한글만, 마지막에 쓴 창).
 * - 자료: 끌어다 놓기, 상자 누르기, 이 화면 아무 데서나 Ctrl+V(엑셀 범위) 중 아무것으로나.
 * - 항목 넣기: 자료 표의 머리(항목 이름)를 누르면 열어 둔 한글의 커서 자리에 {{항목}}이 들어간다.
 * - 짝은 저절로 맞추고, 맞지 않는 항목만 고르게 한다.
 * - 파일 이름 틀·저장 폴더는 접어 둔다(기본: 양식 옆 새 폴더).
 */
const TOOL_ID = "hwp_form_fill";
const TEMPLATE_EXTS = ["hwp", "hwpx"];
const EXCEL_EXTS = ["xlsx", "xlsm", "xls"];
const PREVIEW_ROWS = 5;
const BLANK = "__blank__";

type Row = Record<string, string>;
type Table = { headers: string[]; rows: Row[]; source: string; sheets?: string[]; sheet?: string };
type Output = "merged" | "hwp" | "pdf";
type Current = { path: string; name: string; reason: "" | "no-hancom" | "unsaved"; fields: string[]; suggest: Record<string, string> };

const OUTPUT_LABELS: Record<Output, [string, string]> = {
  merged: ["한 파일에 여러 장", "한글 메일 머지처럼 한글 파일 하나에, 한 줄마다 새 쪽"],
  hwp: ["줄마다 한글 파일", "자료 한 줄(사람·학교 등)에 한글 파일 하나"],
  pdf: ["줄마다 PDF", "자료 한 줄에 PDF 하나"],
};

const fileName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;
const stem = (path: string) => fileName(path).replace(/\.[^.]+$/, "");
const errorText = (reason: unknown) => (reason instanceof Error ? reason.message : String(reason));
const samePath = (a: string, b: string) => a.replace(/\//g, "\\").toLowerCase() === b.replace(/\//g, "\\").toLowerCase();
const looksLikeTable = (text: string) => /\t/.test(text) || /\S\r?\n\S/.test(text.trim());

export function HwpFormFillPanel({ tool, onReset }: { tool: ToolManifest; onReset?: () => void }) {
  const [template, setTemplate] = useState("");
  const [fields, setFields] = useState<string[]>([]);
  const [table, setTable] = useState<Table | null>(null);
  const [excel, setExcel] = useState("");
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [outputs, setOutputs] = useState<Output[]>(["merged"]);
  const [pattern, setPattern] = useState("");
  const [output, setOutput] = useState("");
  const [hancom, setHancom] = useState<Current["reason"] | "checking">("checking");
  const [busy, setBusy] = useState<"" | "data" | "insert">("");
  const [running, setRunning] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [log, setLog] = useState<string[]>([]);
  const [done, setDone] = useState("");
  const [popup, setPopup] = useState<ResultPopup | null>(null);
  const logRef = useRef<HTMLPreElement>(null);
  const headersRef = useRef<string[]>([]);
  headersRef.current = table?.headers ?? [];
  const templateRef = useRef("");
  templateRef.current = template;
  const fieldsRef = useRef<string[]>([]);
  fieldsRef.current = fields;
  const workingRef = useRef(false);
  const checkSeq = useRef(0);

  const say = (text: string) => setLog((items) => [...items, text]);

  useEffect(() => {
    let stop: UnlistenFn | undefined;
    void listen<{ toolId: string; text: string }>("tool-progress", (event) => {
      if (event.payload.toolId.split("__")[0] !== TOOL_ID) return;
      setLog((items) => [...items, event.payload.text]);
    })
      .then((unlisten) => {
        stop = unlisten;
      })
      .catch(() => undefined);
    return () => stop?.();
  }, []);

  useEffect(() => {
    const box = logRef.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [log]);

  /** 양식 항목이 바뀌면 아직 짝이 없는 항목만 제안으로 채운다(직접 고른 짝은 그대로). */
  const applyFields = useCallback((next: string[], suggest?: Record<string, string>) => {
    setFields(next);
    setMapping((current) => {
      const merged: Record<string, string> = {};
      const headers = headersRef.current;
      for (const field of next) {
        if (current[field]) merged[field] = current[field];
        else if (suggest?.[field]) merged[field] = suggest[field];
        else if (headers.includes(field)) merged[field] = field;
        else merged[field] = "";
      }
      return merged;
    });
  }, []);

  /** 지금 한글에서 쓰는 문서를 양식으로 삼는다. 한글이 꺼져 있으면 앞서 쓰던 양식을 그대로 둔다. */
  const checkHancom = useCallback(
    async (quiet = false) => {
      const seq = ++checkSeq.current;
      try {
        const result = (await runNativeTool(`${TOOL_ID}__current`, { headers: headersRef.current })) as unknown as Current;
        if (seq !== checkSeq.current) return undefined;
        setHancom(result.reason);
        if (result.reason === "unsaved") {
          if (templateRef.current) say("한글에서 지금 문서가 저장되지 않았습니다. 저장하면 양식으로 씁니다.");
          setTemplate("");
          templateRef.current = "";
          setFields([]);
          return result;
        }
        if (!result.path) return result;
        const switched = !templateRef.current || !samePath(result.path, templateRef.current);
        const changed = result.fields.join("\n") !== fieldsRef.current.join("\n");
        if (switched) {
          setTemplate(result.path);
          templateRef.current = result.path;
        }
        applyFields(result.fields, result.suggest);
        if (switched || changed || !quiet) {
          say(
            `${switched ? `양식: ${result.name} · ` : ""}` +
              (result.fields.length
                ? `항목 ${result.fields.length}개 ${result.fields.map((f) => `{{${f}}}`).join(" ")}`
                : "아직 {{항목}}이 없습니다. 한글에서 넣을 자리를 누르고 아래 표의 항목 이름을 누르세요."),
          );
        }
        return result;
      } catch (reason) {
        if (!quiet) say(`한글 문서를 읽지 못했습니다: ${errorText(reason)}`);
        if (seq === checkSeq.current) setHancom("");
      }
      return undefined;
    },
    [applyFields],
  );

  // 이 화면을 열 때, 그리고 한글에서 돌아올 때마다 지금 한글 문서를 다시 본다(다시 읽기 단추 없음).
  useEffect(() => {
    void checkHancom(true);
    const onFocus = () => {
      if (!workingRef.current) void checkHancom(true);
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [checkHancom]);

  /** 파일로 고른 양식은 한글에서 열고, 열리면 지금 한글 문서로 잡는다. */
  const takeTemplate = async (path: string) => {
    say(`한글에서 ${fileName(path)}을(를) 엽니다.`);
    try {
      await openFilePath(path);
    } catch (reason) {
      say(`한글에서 열지 못했습니다: ${errorText(reason)}`);
      return;
    }
    for (let i = 0; i < 20; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      const result = await checkHancom(true);
      if (result?.path && samePath(result.path, path)) return;
    }
    say("한글에서 문서가 열리면 이 화면을 다시 누르세요.");
  };

  const loadData = async (payload: Record<string, unknown>, label: string) => {
    setBusy("data");
    try {
      const result = (await runNativeTool(`${TOOL_ID}__data`, payload)) as unknown as Table & { message: string };
      setTable(result);
      headersRef.current = result.headers;
      say(`${label}: ${result.message}`);
      const names = fieldsRef.current;
      if (names.length) {
        const s = (await runNativeTool(`${TOOL_ID}__fields`, { fields: names, headers: result.headers })) as unknown as {
          suggest: Record<string, string>;
        };
        setMapping((current) => {
          const next: Record<string, string> = {};
          for (const field of names) {
            const keep = current[field] && (current[field] === BLANK || result.headers.includes(current[field]));
            next[field] = keep ? current[field] : s.suggest[field] || "";
          }
          return next;
        });
      }
    } catch (reason) {
      say(`${label}: 읽지 못했습니다. ${errorText(reason)}`);
    } finally {
      setBusy("");
    }
  };

  const takeExcel = (path: string, sheet?: string) => {
    setExcel(path);
    void loadData({ excel: path, sheet: sheet ?? "" }, fileName(path));
  };

  const pick = async (kind: "template" | "excel") => {
    const selected = await openDialog({
      multiple: false,
      directory: false,
      title: kind === "template" ? "한글 양식 선택" : "엑셀 자료 선택",
      filters: [kind === "template" ? { name: "한글 파일", extensions: TEMPLATE_EXTS } : { name: "엑셀 파일", extensions: EXCEL_EXTS }],
    });
    if (typeof selected !== "string") return;
    if (kind === "template") void takeTemplate(selected);
    else takeExcel(selected);
  };

  const dropping = useFileDrop((paths) => {
    const hwp = filterByExtension(paths, TEMPLATE_EXTS);
    const xls = filterByExtension(paths, EXCEL_EXTS);
    if (hwp.length) void takeTemplate(hwp[0]);
    if (xls.length) takeExcel(xls[0]);
    if (!hwp.length && !xls.length) say("한글 양식(hwp·hwpx)이나 엑셀 자료(xlsx)만 넣을 수 있습니다.");
  });

  // 엑셀에서 복사한 범위는 이 화면 아무 데서나 Ctrl+V 로 넣는다(입력 칸에 붙일 때는 그 칸에 들어간다).
  useEffect(() => {
    const onPaste = (event: ClipboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) return;
      const text = event.clipboardData?.getData("text") ?? "";
      if (!looksLikeTable(text)) return;
      event.preventDefault();
      setExcel("");
      void loadData({ text }, "붙여넣기");
    };
    document.addEventListener("paste", onPaste);
    return () => document.removeEventListener("paste", onPaste);
  });

  const insertField = async (field: string) => {
    if (!template) {
      say("먼저 한글에서 양식을 열어 두세요.");
      return;
    }
    setBusy("insert");
    try {
      const result = (await runNativeTool(`${TOOL_ID}__insert`, { template, field })) as unknown as {
        fields: string[];
        message: string;
      };
      applyFields(result.fields.length ? result.fields : Array.from(new Set([...fields, field])), { [field]: field });
      say(result.message);
    } catch (reason) {
      say(errorText(reason));
    } finally {
      setBusy("");
    }
  };

  const headers = table?.headers ?? [];
  const rows = table?.rows ?? [];
  const defaultPattern = template ? `${headers[0] ? `{${headers[0]}}` : "{번호}"}_${stem(template)}` : "";
  const effectivePattern = pattern || defaultPattern;
  const unmatched = fields.filter((field) => !mapping[field]);
  const used = useMemo(() => new Set(Object.values(mapping)), [mapping]);
  const ready = !!template && rows.length > 0 && fields.length > 0 && outputs.length > 0 && unmatched.length === 0;
  const perFile = outputs.includes("hwp") || outputs.includes("pdf");

  const toggleOutput = (item: Output) =>
    setOutputs((current) => (current.includes(item) ? current.filter((x) => x !== item) : [...current, item]));

  workingRef.current = running || !!busy;

  const run = async () => {
    if (!ready || running) return;
    setRunning(true);
    setStopping(false);
    setDone("");
    say(`만드는 중입니다. ${rows.length}건`);
    try {
      const result = await runNativeTool(TOOL_ID, {
        template,
        rows,
        mapping: Object.fromEntries(fields.map((f) => [f, mapping[f] === BLANK ? "" : mapping[f]])),
        outputs,
        name_pattern: effectivePattern,
        output,
      });
      const saved = resultPath(result);
      setDone(saved);
      say(String(result.message ?? "만들었습니다."));
      setPopup(readResultPopup(result.popup) ?? { level: "success", title: "양식을 채웠습니다", message: String(result.message ?? "") });
    } catch (reason) {
      const message = errorText(reason);
      say(`실패: ${message}`);
      setPopup({ level: "error", title: "만들지 못했습니다", message });
    } finally {
      setRunning(false);
      setStopping(false);
    }
  };

  const stop = async () => {
    setStopping(true);
    say("중지를 요청했습니다. 하던 것까지 마치고 멈춥니다.");
    try {
      await cancelNativeTool(TOOL_ID);
    } catch (reason) {
      say(errorText(reason));
    }
  };

  return (
    <div className="native-tool content-column hff">
      <div className="native-hero">
        <div className="tool-icon type-internal_python">
          <Stamp size={23} />
        </div>
        <div>
          <span className="eyebrow">{tool.top_tab}</span>
          <h2>{tool.name}</h2>
          <p>{tool.description}</p>
        </div>
      </div>

      <section className={`task-card hff-card ${dropping ? "is-dropping" : ""}`} data-tour="hff-inputs">
        <div className="task-heading">
          <div>
            <span className="step-badge">1</span>
            <strong>양식과 자료 넣기</strong>
          </div>
          {(hancom === "checking" || busy === "data") && <LoaderCircle className="spin" size={16} />}
        </div>
        <div className="hff-boxes">
          <button className={`hff-box ${template ? "is-filled" : ""}`} onClick={() => void pick("template")} title={template || undefined}>
            <FileText size={22} />
            <strong>
              {template
                ? fileName(template)
                : hancom === "unsaved"
                  ? "한글에서 먼저 저장하세요"
                  : hancom === "checking"
                    ? "한글 문서를 찾는 중"
                    : "한글에서 양식을 열어 두세요"}
            </strong>
            <span>
              {template
                ? `지금 한글 문서 · ${fields.length ? `{{항목}} ${fields.length}개` : "아직 {{항목}}이 없습니다"}`
                : hancom === "unsaved"
                  ? "저장한 문서를 양식으로 씁니다"
                  : "열린 문서를 저절로 씁니다 · 파일을 골라도 됩니다"}
            </span>
          </button>
          <button className={`hff-box ${table ? "is-filled" : ""}`} onClick={() => void pick("excel")}>
            <FileSpreadsheet size={22} />
            <strong>{table ? (excel ? fileName(excel) : "붙여넣은 자료") : "엑셀 자료"}</strong>
            <span>{table ? `${rows.length}건 · 항목 ${headers.length}개` : "눌러서 고르기 · 끌어다 놓기 · 엑셀에서 복사해 Ctrl+V"}</span>
          </button>
        </div>
        {!!excel && table?.sheets && table.sheets.length > 1 && (
          <label className="hff-sheet">
            시트
            <select value={table.sheet} onChange={(event) => takeExcel(excel, event.target.value)}>
              {table.sheets.map((sheet) => (
                <option key={sheet} value={sheet}>
                  {sheet}
                </option>
              ))}
            </select>
          </label>
        )}
      </section>

      <section className="task-card hff-card" data-tour="hff-insert">
        <div className="task-heading">
          <div>
            <span className="step-badge">2</span>
            <strong>양식에 항목 넣기</strong>
          </div>
        </div>
        <p className="hff-hint">
          한글에서 넣을 자리를 누른 뒤, 아래 표의 <b>항목 이름</b>을 누르면 그 자리에 {"{{항목}}"}이 들어갑니다.
          ✓ 표시는 양식에 이미 들어간 항목입니다.
        </p>
        {table ? (
          <div className="preview-wrap">
            <table className="preview-table hff-table">
              <thead>
                <tr>
                  <th>#</th>
                  {headers.map((h) => (
                    <th key={h}>
                      <button
                        className={`hff-col ${used.has(h) ? "is-used" : ""}`}
                        onClick={() => void insertField(h)}
                        disabled={!template || busy === "insert"}
                        title={`한글 커서 자리에 {{${h}}} 넣기`}
                      >
                        {used.has(h) ? <Check size={12} /> : <Plus size={12} />}
                        {h}
                      </button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, PREVIEW_ROWS).map((row, i) => (
                  <tr key={i}>
                    <th>{i + 1}</th>
                    {headers.map((h) => (
                      <td key={h}>{row[h]}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="hff-hint">자료를 넣으면 여기에 표가 나옵니다. 첫 줄이 항목 이름입니다.</p>
        )}
        {rows.length > PREVIEW_ROWS && <p className="hff-hint">외 {rows.length - PREVIEW_ROWS}건</p>}
        {!!unmatched.length && !!table && (
          <div className="hff-map" data-tour="hff-mapping">
            <strong className="hff-warn">자료에 같은 이름이 없는 양식 항목 {unmatched.length}개 — 넣을 자료를 고르세요</strong>
            {unmatched.map((field) => (
              <label key={field} className="hff-map-row is-missing">
                <code>{`{{${field}}}`}</code>
                <span>←</span>
                <select value="" onChange={(event) => setMapping((m) => ({ ...m, [field]: event.target.value }))}>
                  <option value="">고르세요</option>
                  {headers.map((h) => (
                    <option key={h} value={h}>
                      {h}
                    </option>
                  ))}
                  <option value={BLANK}>(빈칸으로 두기)</option>
                </select>
              </label>
            ))}
          </div>
        )}
      </section>

      <section className="task-card hff-card" data-tour="hff-output">
        <div className="task-heading">
          <div>
            <span className="step-badge">3</span>
            <strong>만들기</strong>
          </div>
        </div>
        <div className="split-modes">
          {(Object.keys(OUTPUT_LABELS) as Output[]).map((item) => (
            <button key={item} className={`split-mode ${outputs.includes(item) ? "is-active" : ""}`} onClick={() => toggleOutput(item)}>
              <strong>
                <input type="checkbox" readOnly checked={outputs.includes(item)} tabIndex={-1} /> {OUTPUT_LABELS[item][0]}
              </strong>
              <small>{OUTPUT_LABELS[item][1]}</small>
            </button>
          ))}
        </div>
        <details className="hff-more">
          <summary>
            저장 위치{perFile ? "·파일 이름" : ""}: {output ? fileName(output) : "양식 옆 새 폴더"}
            {perFile && effectivePattern && rows[0] ? ` · 예) ${previewName(effectivePattern, rows[0], mapping)}` : ""}
          </summary>
          {perFile && (
            <label className="split-output">
              <span>파일 이름 틀 · {"{항목}"} 자리에 그 줄의 값, {"{번호}"}는 차례 번호</span>
              <div className="split-row">
                <input value={effectivePattern} placeholder="{학교명}_안내문" onChange={(event) => setPattern(event.target.value)} />
              </div>
            </label>
          )}
          <label className="split-output">
            <span>저장 폴더</span>
            <div className="split-row">
              <input value={output} readOnly placeholder="비우면 양식 옆에 '(양식 이름)_채우기_날짜시각' 폴더를 만듭니다" />
              <button
                className="secondary-button"
                onClick={async () => {
                  const selected = await openDialog({ directory: true, multiple: false, title: "저장 폴더 선택" });
                  if (typeof selected === "string") setOutput(selected);
                }}
              >
                <FolderOpen size={15} />
                찾아보기
              </button>
            </div>
          </label>
        </details>
        <div className="run-row hff-run" data-tour="hff-run">
          {onReset && (
            <button className="secondary-button" onClick={onReset} disabled={running} title="넣은 파일과 설정을 모두 지우고 처음 상태로 돌아갑니다.">
              <RotateCcw size={15} />
              초기화
            </button>
          )}
          {running && (
            <button className="secondary-button" onClick={() => void stop()} disabled={stopping}>
              <Square size={15} />
              {stopping ? "멈추는 중" : "중지"}
            </button>
          )}
          <button className="primary-button" onClick={() => void run()} disabled={!ready || running || !!busy}>
            {running ? <LoaderCircle className="spin" size={17} /> : <Play size={17} />}
            {running ? "만드는 중" : rows.length ? `${rows.length}건 만들기` : "만들기"}
          </button>
        </div>
      </section>

      <section className="log-panel" data-tour="hff-log">
        <div className="log-head">
          <strong>작업 기록</strong>
          {!!done && (
            <button className="secondary-button" onClick={() => void revealPath(done).catch(() => undefined)}>
              <FolderOpen size={15} />
              결과 폴더 열기
            </button>
          )}
        </div>
        <pre ref={logRef}>{log.length ? log.join("\n") : "아직 실행한 작업이 없습니다."}</pre>
      </section>
      {popup && (
        <ResultDialog
          popup={popup}
          onClose={() => setPopup(null)}
          onReveal={done ? () => void revealPath(done).catch(() => undefined) : undefined}
        />
      )}
    </div>
  );
}

/** 파일 이름 틀 미리보기(파이썬 render_name 과 같은 규칙). */
function previewName(pattern: string, row: Row, mapping: Record<string, string>): string {
  const text = pattern.replace(/\{\{?\s*([^{}]+?)\s*\}?\}/g, (_m, key: string) => {
    if (key === "번호") return "1";
    const column = mapping[key] && mapping[key] !== BLANK ? mapping[key] : key;
    return String(row[column] ?? "").trim();
  });
  return text.replace(/[\\/:*?"<>|\r\n\t]+/g, "_").replace(/\s+/g, " ").trim() || "문서_1";
}
