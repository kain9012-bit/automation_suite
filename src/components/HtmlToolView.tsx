import { useEffect, useMemo, useRef, useState } from "react";
import { CheckCircle2, ExternalLink, FolderOpen, LoaderCircle, RotateCw, X } from "lucide-react";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import {
  captureScreen,
  copyToolImage,
  openFilePath,
  openToolInBrowser,
  pathKinds,
  pinCaptureImage,
  readDroppedFile,
  readToolHtml,
  revealPath,
  saveToolDownload,
} from "../lib/bridge";
import {
  CAPTURE_RESULT,
  CAPTURE_TOOL_ID,
  COPY_IMAGE_RESULT,
  FILE_DRAG_MESSAGE,
  FILE_DROP_MESSAGE,
  PIN_RESULT,
  framePoint,
  injectDownloadBridge,
  mimeForName,
  readKeyMessage,
  readCaptureMessage,
  readCopyImageMessage,
  readDownloadMessage,
  readPinMessage,
} from "../lib/htmlToolDownload";
import type { ToolManifest } from "../types";

export function HtmlToolView({ tool }: { tool: ToolManifest }) {
  const [html, setHtml] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [reloadKey, setReloadKey] = useState(0);
  // 새 창 열기 실패는 도구 화면을 가리지 않고 도구 이름 옆에만 알린다.
  const [notice, setNotice] = useState("");
  // 도구가 내려받은 파일: 앱이 '다운로드' 폴더에 저장한 경로
  const [saved, setSaved] = useState("");
  const frameRef = useRef<HTMLIFrameElement>(null);
  // 저장했다는 알림(도구 화면 오른쪽 아래). 브라우저의 '다운로드 완료' 표시를 대신한다. 10초 뒤 저절로 닫힌다.
  const [toast, setToast] = useState<{ path: string } | { error: string } | null>(null);
  const toastTimer = useRef<number | undefined>(undefined);
  const showToast = (value: { path: string } | { error: string }) => {
    window.clearTimeout(toastTimer.current);
    setToast(value);
    toastTimer.current = window.setTimeout(() => setToast(null), 10000);
  };
  useEffect(() => () => window.clearTimeout(toastTimer.current), []);

  const allowCapture = tool.id === CAPTURE_TOOL_ID;

  // 도구 안의 내려받기 링크를 가로챈 내용이 오면 '다운로드' 폴더에 저장한다(src/lib/htmlToolDownload.ts).
  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (!frameRef.current || event.source !== frameRef.current.contentWindow) return;
      // 도구 화면 안에서 누른 단축키(Ctrl+K 도구 검색, 빠른 실행 단축키)를 앱 창에 다시 일으킨다(1.5.5).
      const key = readKeyMessage(event.data);
      if (key) {
        window.dispatchEvent(new KeyboardEvent("keydown", { ...key, bubbles: true, cancelable: true }));
        return;
      }
      // 도구가 그림 복사를 맡기면 클립보드에 넣고 결과를 도구에 돌려준다(지역별 수치·학교 위치 지도 시각화).
      const copy = readCopyImageMessage(event.data);
      if (copy) {
        const reply = (ok: boolean, error = "") =>
          (event.source as Window | null)?.postMessage({ type: COPY_IMAGE_RESULT, id: copy.id, ok, error }, "*");
        void copyToolImage(copy.bytes)
          .then(() => reply(true))
          .catch((reason) => reply(false, reason instanceof Error ? reason.message : String(reason)));
        return;
      }
      // 화면 캡처 도구만: 화면 찍기·화면에 고정(1.5.3)
      const capture = allowCapture ? readCaptureMessage(event.data) : null;
      if (capture) {
        const source = event.source as Window | null;
        void captureScreen(capture.mode, capture.delay)
          .then((bytes) => source?.postMessage({ type: CAPTURE_RESULT, id: capture.id, ok: true, bytes }, "*", [bytes]))
          .catch((reason) =>
            source?.postMessage({ type: CAPTURE_RESULT, id: capture.id, ok: false, error: reason instanceof Error ? reason.message : String(reason) }, "*"),
          );
        return;
      }
      const pin = allowCapture ? readPinMessage(event.data) : null;
      if (pin) {
        const source = event.source as Window | null;
        void pinCaptureImage(pin.bytes)
          .then(() => source?.postMessage({ type: PIN_RESULT, id: pin.id, ok: true }, "*"))
          .catch((reason) =>
            source?.postMessage({ type: PIN_RESULT, id: pin.id, ok: false, error: reason instanceof Error ? reason.message : String(reason) }, "*"),
          );
        return;
      }
      const download = readDownloadMessage(event.data);
      if (!download) return;
      setNotice("");
      void saveToolDownload(download.name, download.bytes)
        .then((path) => {
          setSaved(path);
          showToast({ path });
        })
        .catch((reason) => {
          const error = reason instanceof Error ? reason.message : String(reason);
          setSaved("");
          setNotice(`파일을 저장하지 못했습니다: ${error}`);
          showToast({ error });
        });
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [allowCapture]);

  // 끌어다 놓기(1.5.5): 앱 창이 받은 파일 끌기·놓기를 도구에 넘긴다. 도구 안 스크립트가 놓은 자리의 요소에
  // 끌기·놓기 이벤트를 일으켜 도구의 원래 끌어다 놓기 코드가 돈다(src/lib/htmlToolDownload.ts).
  useEffect(() => {
    let unlisten: (() => void) | undefined;
    let cancelled = false;
    const post = (message: unknown, transfer: Transferable[] = []) =>
      frameRef.current?.contentWindow?.postMessage(message, "*", transfer);
    const leave = () => post({ type: FILE_DRAG_MESSAGE, phase: "leave" });
    const pointOf = (position: { x: number; y: number }) => {
      const frame = frameRef.current;
      return frame ? framePoint(position, frame.getBoundingClientRect(), window.devicePixelRatio) : null;
    };
    const drop = async (paths: string[], at: { x: number; y: number }) => {
      try {
        const kinds = await pathKinds(paths);
        const files = paths.filter((_, index) => kinds[index] === "file");
        if (!files.length) {
          leave();
          setNotice("폴더는 넣을 수 없습니다. 파일을 끌어다 놓으세요.");
          return;
        }
        const items = await Promise.all(
          files.map(async (path) => {
            const name = path.split(/[\\/]/).pop() ?? path;
            return { name, type: mimeForName(name), bytes: await readDroppedFile(path) };
          }),
        );
        if (cancelled) return;
        setNotice("");
        post({ type: FILE_DROP_MESSAGE, x: at.x, y: at.y, files: items }, items.map((item) => item.bytes));
      } catch (reason) {
        leave();
        setNotice(`끌어다 놓은 파일을 넣지 못했습니다: ${reason instanceof Error ? reason.message : String(reason)}`);
      }
    };
    try {
      void getCurrentWebview()
        .onDragDropEvent((event) => {
          if (cancelled) return;
          const payload = event.payload;
          if (payload.type === "leave") {
            leave();
            return;
          }
          const at = pointOf(payload.position);
          if (!at) {
            leave();
            return;
          }
          if (payload.type === "drop") void drop(payload.paths, at);
          else post({ type: FILE_DRAG_MESSAGE, phase: "over", x: at.x, y: at.y });
        })
        .then((stop) => {
          if (cancelled) stop();
          else unlisten = stop;
        })
        .catch(() => undefined);
    } catch {
      // 설치된 앱이 아닌 곳(개발용 브라우저)에서는 끌어다 놓기를 넘기지 않는다.
    }
    return () => {
      cancelled = true;
      unlisten?.();
    };
  }, []);

  useEffect(() => {
    setSaved("");
    setToast(null);
  }, [tool.id]);

  const fileName = (path: string) => path.split(/[\\/]/).pop() ?? path;
  const report = (reason: unknown) => setNotice(reason instanceof Error ? reason.message : String(reason));

  useEffect(() => {
    let live = true;
    setLoading(true);
    setError("");
    readToolHtml(tool.id)
      .then((content) => {
        if (live) setHtml(content);
      })
      .catch((reason) => {
        if (live) {
          setError(reason instanceof Error ? reason.message : String(reason));
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [tool.id, reloadKey]);

  const frameHtml = useMemo(() => injectDownloadBridge(html, allowCapture), [html, allowCapture]);

  const sandbox = useMemo(
    () =>
      [
        "allow-downloads",
        "allow-forms",
        "allow-modals",
        "allow-popups",
        "allow-same-origin",
        "allow-scripts",
      ].join(" "),
    [],
  );

  return (
    <div className="tool-workspace">
      <div className="workspace-toolbar">
        <div>
          <strong>{tool.name}</strong>
          <span>
            {notice ||
              (saved ? `다운로드 폴더에 저장했습니다: ${fileName(saved)}` : "HTML 도구 · 통합 프레임")}
          </span>
        </div>
        <div className="toolbar-actions">
          {saved && (
            <button
              className="secondary-button"
              onClick={() => void revealPath(saved).catch(report)}
            >
              <FolderOpen size={15} />
              다운로드 폴더
            </button>
          )}
          <button
            className="secondary-button"
            onClick={() => setReloadKey((value) => value + 1)}
          >
            <RotateCw size={15} />
            새로고침
          </button>
          <button
            className="secondary-button"
            onClick={() => {
              setNotice("");
              void openToolInBrowser(tool.id).catch((reason) =>
                setNotice(reason instanceof Error ? reason.message : String(reason)),
              );
            }}
          >
            <ExternalLink size={15} />
            새 창
          </button>
        </div>
      </div>
      <div className="html-frame-shell">
        {loading && (
          <div className="frame-message">
            <LoaderCircle className="spin" size={25} />
            <span>도구를 불러오는 중입니다.</span>
          </div>
        )}
        {error && (
          <div className="frame-message is-error">
            <strong>도구를 열지 못했습니다.</strong>
            <span>{error}</span>
          </div>
        )}
        {!loading && !error && (
          <iframe
            key={reloadKey}
            title={tool.name}
            ref={frameRef}
            srcDoc={frameHtml}
            sandbox={sandbox}
            className="html-tool-frame"
          />
        )}
        {toast && (
          <div className={`download-toast${"error" in toast ? " is-error" : ""}`} role="status" aria-live="polite">
            {"error" in toast ? (
              <div className="download-toast-body">
                <strong>파일을 저장하지 못했습니다</strong>
                <span>{toast.error}</span>
              </div>
            ) : (
              <>
                <CheckCircle2 className="download-toast-icon" size={20} />
                <div className="download-toast-body">
                  <strong>다운로드했습니다</strong>
                  <span title={toast.path}>다운로드 폴더 · {fileName(toast.path)}</span>
                </div>
                <div className="download-toast-actions">
                  <button className="secondary-button" onClick={() => void openFilePath(toast.path).catch(report)}>
                    열기
                  </button>
                  <button className="secondary-button" onClick={() => void revealPath(toast.path).catch(report)}>
                    <FolderOpen size={14} />
                    폴더
                  </button>
                </div>
              </>
            )}
            <button className="download-toast-close" onClick={() => setToast(null)} title="닫기" aria-label="닫기">
              <X size={14} />
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
