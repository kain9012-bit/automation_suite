import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { listen } from "@tauri-apps/api/event";
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import {
  Check,
  Columns3,
  Copy,
  Download,
  File as FileIcon,
  FileText,
  FolderOpen,
  Image as ImageIcon,
  Layers,
  LoaderCircle,
  Pin,
  Search,
  Table,
  Trash2,
  Type,
  type LucideIcon,
} from "lucide-react";
import { revealPath } from "../lib/bridge";
import {
  KIND_LABEL,
  SEPARATORS,
  clipHistory,
  columnsText,
  filterOf,
  firstLine,
  formatBytes,
  formatClipTime,
  kindOf,
  parseTable,
  pngName,
  sourceName,
  tableSize,
  type ClipFilter,
  type ClipItem,
  type ClipKind,
  type ClipList,
} from "../lib/cliprec";
import "./clip-history.css";

/**
 * 클립보드 기록(1.5.4): 사이드바 '클립보드 기록' 화면.
 * JB업무ON 이 켜져 있는 동안 복사한 것을 형식 그대로 50개까지 남긴다(고정은 20개까지, src-tauri/src/cliprec).
 * 새로 복사하면 Rust 가 'cliprec-changed' 를 보내 목록을 다시 읽는다.
 */

const KIND_ICON: Record<ClipKind, LucideIcon> = {
  text: Type,
  html: FileText,
  table: Table,
  image: ImageIcon,
  files: FileIcon,
  other: Layers,
};
const THUMB_SIDE = 160;
const DETAIL_SIDE = 900;
/** 표 미리보기에 그릴 최대 줄 수(복사는 전체) */
const TABLE_PREVIEW_ROWS = 200;

type Shown = { item: ClipItem; kind: ClipKind };
type Picture = { url: string; width: number; height: number };

function Checkbox({ on, onClick, label }: { on: boolean; onClick: () => void; label: string }) {
  return (
    <button
      type="button"
      className={`clip-cb${on ? " on" : ""}`}
      aria-pressed={on}
      aria-label={label}
      onClick={(e) => {
        e.stopPropagation();
        onClick();
      }}
    >
      {on && <Check size={11} />}
    </button>
  );
}

export function ClipHistoryView() {
  const [list, setList] = useState<ClipList | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState<{ text: string; folder?: string } | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<ClipFilter>("all");
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [currentId, setCurrentId] = useState<string | null>(null);
  const [sep, setSep] = useState(SEPARATORS[0].id);
  const [columns, setColumns] = useState<Set<number>>(new Set());
  const [thumbs, setThumbs] = useState<Record<string, Picture>>({});
  const [detailPicture, setDetailPicture] = useState<Picture | null>(null);
  const [fullText, setFullText] = useState<{ id: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const loadingRef = useRef(false);
  const again = useRef(false);

  const read = useCallback(async () => {
    if (loadingRef.current) {
      again.current = true;
      return;
    }
    loadingRef.current = true;
    setLoading(true);
    try {
      const result = await clipHistory.list();
      setList(result);
      const ids = new Set(result.items.map((i) => i.id));
      setChecked((prev) => new Set([...prev].filter((id) => ids.has(id))));
      setCurrentId((prev) => (prev && ids.has(prev) ? prev : (result.items[0]?.id ?? null)));
      setThumbs((prev) => Object.fromEntries(Object.entries(prev).filter(([id]) => ids.has(id))));
    } catch (e) {
      setError(String(e));
    } finally {
      loadingRef.current = false;
      setLoading(false);
      if (again.current) {
        again.current = false;
        void read();
      }
    }
  }, []);

  // 화면을 열 때 읽고, 새로 복사할 때마다(Rust 알림) 다시 읽는다.
  useEffect(() => {
    void read();
    let stop: (() => void) | undefined;
    let alive = true;
    void listen("cliprec-changed", () => void read()).then((un) => {
      if (alive) stop = un;
      else un();
    });
    return () => {
      alive = false;
      stop?.();
    };
  }, [read]);

  const all: Shown[] = useMemo(() => (list?.items ?? []).map((item) => ({ item, kind: kindOf(item) })), [list]);
  const counts = useMemo(() => {
    const c = { all: all.length, pin: 0, text: 0, table: 0, image: 0, files: 0 };
    for (const s of all) {
      c[filterOf(s.kind)] += 1;
      if (s.item.pinned) c.pin += 1;
    }
    return c;
  }, [all]);
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return all.filter(
      (s) =>
        (filter === "all" || (filter === "pin" ? s.item.pinned : filterOf(s.kind) === filter)) &&
        (!q || s.item.text.toLowerCase().includes(q) || s.item.files.some((f) => f.toLowerCase().includes(q))),
    );
  }, [all, filter, query]);
  const current = all.find((s) => s.item.id === currentId) ?? null;

  // 그림 미리보기(작게)는 한 번 받은 것을 다시 쓴다.
  useEffect(() => {
    const need = all.filter((s) => s.kind === "image" && !thumbs[s.item.id]);
    if (!need.length) return;
    let alive = true;
    void (async () => {
      for (const s of need) {
        try {
          const img = await clipHistory.image(s.item.id, THUMB_SIDE);
          if (!alive) return;
          setThumbs((t) => ({
            ...t,
            [s.item.id]: { url: `data:image/png;base64,${img.pngBase64}`, width: img.width, height: img.height },
          }));
        } catch {
          // 미리보기를 못 받아도 목록은 그대로 둔다.
        }
      }
    })();
    return () => {
      alive = false;
    };
  }, [all, thumbs]);

  // 고른 항목이 바뀌면 표의 열 선택을 비우고, 그림이면 크게 받고, 글이 잘려 있으면 전체를 받는다.
  useEffect(() => {
    setColumns(new Set());
    setDetailPicture(null);
    setFullText(null);
    if (!current) return;
    let alive = true;
    if (current.kind === "image") {
      clipHistory
        .image(current.item.id, DETAIL_SIDE)
        .then((img) => {
          if (alive) setDetailPicture({ url: `data:image/png;base64,${img.pngBase64}`, width: img.width, height: img.height });
        })
        .catch(() => undefined);
    } else if (current.item.textLen > current.item.text.length) {
      clipHistory
        .text(current.item.id)
        .then((text) => {
          if (alive && typeof text === "string") setFullText({ id: current.item.id, text });
        })
        .catch(() => undefined);
    }
    return () => {
      alive = false;
    };
  }, [currentId, current?.kind]);

  const run = async (work: () => Promise<string | { text: string; folder?: string }>, reread = false) => {
    setBusy(true);
    setError("");
    try {
      const done = await work();
      setNotice(typeof done === "string" ? { text: done } : done);
      if (reread) await read();
    } catch (e) {
      setNotice(null);
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const textOf = (s: Shown) => (fullText && fullText.id === s.item.id ? fullText.text : s.item.text);

  const copyItem = (s: Shown) =>
    run(async () => {
      await clipHistory.copyItem(s.item.id);
      return `${KIND_LABEL[s.kind]}${s.kind === "table" || s.kind === "files" ? "를" : "을"} 복사했습니다. 붙여넣기(Ctrl+V)로 쓰세요.`;
    });

  const copyText = (text: string, done: string) =>
    run(async () => {
      await clipHistory.copyText(text);
      return `${done} 붙여넣기(Ctrl+V)로 쓰세요.`;
    });

  // 합쳐 복사: 그림이 없으면 글만, 그림이 있으면 글·그림을 차례로 이은 HTML 한 덩어리(+글만)로 넣는다.
  const copyMerged = () => {
    const texts = checkedShown.filter((s) => s.kind !== "image" && s.item.text);
    const images = checkedShown.filter((s) => s.kind === "image");
    if (!images.length) {
      return copyText(texts.map((s) => s.item.text).join(sepValue), `글 ${texts.length}개를 합쳐 복사했습니다.`);
    }
    return run(async () => {
      await clipHistory.copyMerged(
        checkedShown
          .filter((s) => s.kind === "image" || s.item.text)
          .map((s) => (s.kind === "image" ? { imageId: s.item.id } : { text: s.item.text })),
        sepValue,
      );
      const what = [texts.length ? `글 ${texts.length}개` : "", `그림 ${images.length}장`].filter(Boolean).join("와 ");
      return `${what}을 합쳐 복사했습니다. 한글에 붙일 때 나오는 창에서 '원본 형식 유지'를 골라야 그림이 들어갑니다.`;
    });
  };

  const savePng = (items: Shown[]) =>
    run(async () => {
      const dir = await openDialog({ directory: true, title: "그림을 저장할 폴더" });
      if (!dir || Array.isArray(dir)) return "저장을 취소했습니다.";
      const result = await clipHistory.savePng(
        items.map((s) => ({ id: s.item.id, name: pngName(s.item.time) })),
        dir,
      );
      const failed = result.failed.length ? ` · 저장하지 못한 그림 ${result.failed.length}장: ${result.failed.join(", ")}` : "";
      return { text: `그림 ${result.saved.length}장을 PNG로 저장했습니다${failed}`, folder: result.saved[0] };
    });

  const togglePin = (s: Shown) =>
    run(async () => {
      await clipHistory.pin(s.item.id, !s.item.pinned);
      return s.item.pinned ? "고정을 풀었습니다." : "고정했습니다. 50개를 넘어도 지워지지 않습니다.";
    }, true);

  const removeItem = (s: Shown) =>
    run(async () => {
      await clipHistory.remove(s.item.id);
      return "기록에서 지웠습니다.";
    }, true);

  const checkedShown = all.filter((s) => checked.has(s.item.id));
  const checkedTexts = checkedShown.filter((s) => s.kind !== "image" && s.item.text);
  const checkedImages = checkedShown.filter((s) => s.kind === "image");
  const sepValue = SEPARATORS.find((x) => x.id === sep)?.value ?? "\n";
  const toggleChecked = (id: string) =>
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const table = current?.kind === "table" ? parseTable(textOf(current)) : null;
  const size = table ? tableSize(table) : null;
  const pickedColumns = [...columns].sort((a, b) => a - b);
  const maxItems = list?.maxItems ?? 50;
  const maxPinned = list?.maxPinned ?? 20;

  return (
    <div className="clip-view" data-tour="cliphist">
      <div className="page-intro clip-intro">
        <div>
          <span className="eyebrow">클립보드 기록</span>
          <h1>복사한 기록을 다시 씁니다.</h1>
          <p>JB업무ON이 켜져 있는 동안 복사한 글·그림·파일을 {maxItems}개까지 이 PC에 남깁니다.</p>
        </div>
      </div>

      {list && (list.recording ? (
        <div className="clip-status">
          <span className="ok">
            <Check size={12} />
            기록 중
          </span>
          <span>
            {all.length}/{maxItems}개 · 고정 {counts.pin}/{maxPinned}개 · 저장 용량 {formatBytes(list.diskBytes)} · 고정하지 않은 것은{" "}
            {maxItems}개를 넘으면 오래된 것부터 지워짐
          </span>
          {loading && <LoaderCircle className="spin" size={12} />}
        </div>
      ) : (
        <div className="clip-off">
          <strong>클립보드 기록을 켜지 못했습니다.</strong>
          <span>{list.error ?? "JB업무ON을 다시 시작해 보세요."}</span>
        </div>
      ))}
      {error && <p className="clip-error">{error}</p>}
      {notice && (
        <p className="clip-notice">
          {notice.text}
          {notice.folder && (
            <button className="link-button" onClick={() => void revealPath(notice.folder!).catch(() => undefined)}>
              <FolderOpen size={13} />
              폴더 열기
            </button>
          )}
        </p>
      )}

      {list && (
        <>
          <div className="clip-bar">
            <label className="clip-search">
              <Search size={15} />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="기록에서 찾기" />
            </label>
            <div className="clip-chips">
              {(
                [
                  ["all", "전체"],
                  ["pin", "고정"],
                  ["text", "글"],
                  ["table", "표"],
                  ["image", "그림"],
                  ["files", "파일"],
                ] as [ClipFilter, string][]
              ).map(([id, label]) => (
                <button key={id} className={filter === id ? "on" : ""} onClick={() => setFilter(id)}>
                  {label} {counts[id]}
                </button>
              ))}
            </div>
          </div>

          {checkedShown.length > 0 && (
            <div className="clip-sel">
              <b>{checkedShown.length}개 선택</b>
              <span>
                {[checkedTexts.length ? `글·표 ${checkedTexts.length}` : "", checkedImages.length ? `그림 ${checkedImages.length}` : ""]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
              <span className="sp" />
              <span>합칠 때 구분</span>
              <select value={sep} onChange={(e) => setSep(e.target.value)}>
                {SEPARATORS.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.label}
                  </option>
                ))}
              </select>
              <button
                className="secondary-button"
                disabled={busy || checkedTexts.length + checkedImages.length === 0}
                title="고른 글·그림을 목록 순서대로 이어 한 번에 붙이도록 복사"
                onClick={() => void copyMerged()}
              >
                <Copy size={14} />
                합쳐 복사
              </button>
              <button
                className="secondary-button"
                disabled={busy || checkedImages.length === 0}
                onClick={() => void savePng(checkedImages)}
              >
                <Download size={14} />
                PNG로 저장{checkedImages.length ? ` (${checkedImages.length}장)` : ""}
              </button>
              <button className="secondary-button" onClick={() => setChecked(new Set())}>
                선택 해제
              </button>
            </div>
          )}

          {all.length === 0 ? (
            <p className="clip-empty">아직 기록이 없습니다. 복사(Ctrl+C)하면 여기에 쌓입니다.</p>
          ) : (
            <div className="clip-main">
              <div className="clip-list">
                {shown.length === 0 && <p className="clip-empty in-list">찾는 기록이 없습니다.</p>}
                {shown.map((s) => {
                  const Icon = KIND_ICON[s.kind];
                  const thumb = thumbs[s.item.id];
                  const t = s.kind === "table" ? tableSize(parseTable(s.item.text)) : null;
                  const missing = s.kind === "files" && s.item.fileEntries.every((f) => !f.exists);
                  const sub =
                    s.kind === "image"
                      ? s.item.imageSize
                        ? `${s.item.imageSize[0]} × ${s.item.imageSize[1]}`
                        : ""
                      : s.kind === "files"
                        ? missing
                          ? "파일 없음"
                          : `파일 ${s.item.files.length}개`
                        : s.kind === "other"
                          ? formatBytes(s.item.bytes)
                          : t
                            ? `${t.rows}줄 × ${t.cols}칸`
                            : `글자 ${s.item.textLen.toLocaleString("ko-KR")}`;
                  return (
                    <div
                      key={s.item.id}
                      className={`clip-item${s.item.id === currentId ? " cur" : ""}${missing ? " missing" : ""}`}
                      onClick={() => setCurrentId(s.item.id)}
                    >
                      <Checkbox on={checked.has(s.item.id)} onClick={() => toggleChecked(s.item.id)} label="항목 고르기" />
                      <span className={`kind k-${s.kind}`}>
                        <Icon size={15} />
                      </span>
                      <div className="txt">
                        {s.kind === "image" ? (
                          <div className="img-row">
                            {thumb ? <img className="thumb" src={thumb.url} alt="" /> : <span className="thumb empty" />}
                            <small>
                              {KIND_LABEL[s.kind]}
                              {sub && ` · ${sub}`}
                            </small>
                          </div>
                        ) : (
                          <>
                            <div className="line">{firstLine(s.item, s.kind) || "(빈 글)"}</div>
                            <small>
                              {KIND_LABEL[s.kind]} · {sub}
                            </small>
                          </>
                        )}
                      </div>
                      <span className="tm">{formatClipTime(s.item.time)}</span>
                      <button
                        type="button"
                        className={`pin-btn${s.item.pinned ? " on" : ""}`}
                        title={s.item.pinned ? "고정 풀기" : `고정(${maxPinned}개까지)`}
                        disabled={busy}
                        onClick={(e) => {
                          e.stopPropagation();
                          void togglePin(s);
                        }}
                      >
                        <Pin size={14} />
                      </button>
                    </div>
                  );
                })}
              </div>

              {current && (
                <section className="clip-detail">
                  <h2>
                    <span className="setting-icon">
                      {(() => {
                        const Icon = KIND_ICON[current.kind];
                        return <Icon size={15} />;
                      })()}
                    </span>
                    {KIND_LABEL[current.kind]}
                    {current.item.pinned && (
                      <span className="pin-tag">
                        <Pin size={11} />
                        고정
                      </span>
                    )}
                  </h2>
                  <div className="meta">
                    {formatClipTime(current.item.time)} 복사
                    {current.item.source && ` · ${sourceName(current.item.source)}에서`}
                    {size && ` · ${size.rows}줄 × ${size.cols}칸 · 열 머리의 칸을 체크하면 그 열만 복사합니다`}
                    {current.kind === "image" && current.item.imageSize && ` · ${current.item.imageSize[0]} × ${current.item.imageSize[1]}`}
                    {(current.kind === "text" || current.kind === "html") &&
                      ` · 글자 ${current.item.textLen.toLocaleString("ko-KR")}`}
                    {current.kind === "files" && ` · 파일 ${current.item.files.length}개`}
                  </div>

                  <div className="acts">
                    <button className="primary-button" disabled={busy} onClick={() => void copyItem(current)}>
                      <Copy size={14} />
                      {current.kind === "table" ? "표 전체 복사" : "복사"}
                    </button>
                    {table && (
                      <button
                        className="secondary-button"
                        disabled={busy || pickedColumns.length === 0}
                        onClick={() =>
                          void copyText(columnsText(table, pickedColumns), `고른 열 ${pickedColumns.length}개를 복사했습니다.`)
                        }
                      >
                        <Columns3 size={14} />
                        고른 열만 복사
                        {pickedColumns.length > 0 &&
                          ` (${pickedColumns.map((ci) => table[0]?.[ci] || `${ci + 1}열`).join(", ")})`}
                      </button>
                    )}
                    {current.kind === "image" && (
                      <button className="secondary-button" disabled={busy} onClick={() => void savePng([current])}>
                        <Download size={14} />
                        PNG로 저장
                      </button>
                    )}
                    {current.kind === "files" && current.item.fileEntries.some((f) => f.exists) && (
                      <button
                        className="secondary-button"
                        onClick={() =>
                          void revealPath(current.item.fileEntries.find((f) => f.exists)!.path).catch((e) => setError(String(e)))
                        }
                      >
                        <FolderOpen size={14} />
                        폴더 열기
                      </button>
                    )}
                    <span className="sp" />
                    <button className="secondary-button" disabled={busy} onClick={() => void togglePin(current)}>
                      <Pin size={14} />
                      {current.item.pinned ? "고정 풀기" : "고정"}
                    </button>
                    <button className="secondary-button danger" disabled={busy} onClick={() => void removeItem(current)}>
                      <Trash2 size={14} />
                      지우기
                    </button>
                  </div>

                  <div className="clip-detail-body">
                    {table && size && (
                      <div className="clip-table-wrap">
                        <table className="clip-table">
                          <thead>
                            <tr>
                              {Array.from({ length: size.cols }, (_, ci) => (
                                <th key={ci} className={columns.has(ci) ? "col-on" : ""}>
                                  <label>
                                    <Checkbox
                                      on={columns.has(ci)}
                                      label={`${ci + 1}번째 열 고르기`}
                                      onClick={() =>
                                        setColumns((prev) => {
                                          const next = new Set(prev);
                                          if (next.has(ci)) next.delete(ci);
                                          else next.add(ci);
                                          return next;
                                        })
                                      }
                                    />
                                    {table[0]?.[ci] || `${ci + 1}열`}
                                  </label>
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {table.slice(1, TABLE_PREVIEW_ROWS + 1).map((row, ri) => (
                              <tr key={ri}>
                                {Array.from({ length: size.cols }, (_, ci) => (
                                  <td key={ci} className={columns.has(ci) ? "col-on" : ""}>
                                    {row[ci] ?? ""}
                                  </td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                        {table.length - 1 > TABLE_PREVIEW_ROWS && (
                          <p className="clip-more">앞의 {TABLE_PREVIEW_ROWS}줄만 보여 줍니다. 복사는 모든 줄을 합니다.</p>
                        )}
                      </div>
                    )}

                    {(current.kind === "text" || current.kind === "html") && (
                      <pre className="clip-text">{textOf(current) || "(글 없음)"}</pre>
                    )}

                    {current.kind === "image" && (
                      <div className="clip-picture">
                        {detailPicture ? <img src={detailPicture.url} alt="" /> : <LoaderCircle className="spin" size={18} />}
                      </div>
                    )}

                    {current.kind === "files" && (
                      <ul className="clip-files">
                        {current.item.fileEntries.map((f) => (
                          <li key={f.path} className={f.exists ? "" : "missing"}>
                            <FileIcon size={14} />
                            <span>
                              <b>
                                {f.path.split("\\").pop() || f.path}
                                {!f.exists && <em> · 파일 없음</em>}
                              </b>
                              <small>{f.path}</small>
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}

                    <div className="clip-formats">
                      <b>복사할 때 들어온 형식 {current.item.formats.length}가지</b>
                      <span>{current.item.formats.join(" · ")}</span>
                      <small>
                        [복사]하면 이 형식을 모두 원래 그대로 다시 넣습니다 · 이 항목 {formatBytes(current.item.bytes)}
                        {current.kind === "files" && " · 잘라내기한 파일도 '복사'로 넣습니다"}
                      </small>
                    </div>
                  </div>
                </section>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
