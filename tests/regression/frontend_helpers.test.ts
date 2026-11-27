// 프런트엔드 순수 함수 회귀 검사. 실행: node tests/regression/frontend_helpers.test.ts
// (Node 22.18+ 는 TypeScript 형식 표기를 그대로 벗겨 실행한다. 더 낮으면 --experimental-strip-types)
import assert from "node:assert/strict";
import {
  describeFailure,
  failureMessage,
  summarizeFailures,
} from "../../src/lib/failureSummary.ts";
import { dragDropDecision, filterByExtension } from "../../src/hooks/useFileDrop.ts";
import {
  beginToolRun,
  getToolRun,
  openToolRun,
  updateToolRun,
} from "../../src/lib/toolRunStore.ts";
import { readFileSync, readdirSync } from "node:fs";
import { TAB_STYLES, TOOL_ICONS, toolIcon, toolTone } from "../../src/lib/toolIcons.ts";
import {
  DOWNLOAD_MESSAGE,
  FILE_DRAG_MESSAGE,
  FILE_DROP_MESSAGE,
  framePoint,
  KEY_MESSAGE,
  injectDownloadBridge,
  mimeForName,
  readDownloadMessage,
  readKeyMessage,
} from "../../src/lib/htmlToolDownload.ts";
import { toolGuideSteps } from "../../src/lib/toolGuides.ts";

let passed = 0;
const test = (name: string, body: () => void) => {
  body();
  passed += 1;
  console.log(`ok - ${name}`);
};

// ── 9. 실패 목록 ────────────────────────────────────────────────
test("새 약속 {name, error}", () => {
  assert.equal(describeFailure({ name: "a.pdf", error: "암호" }), "a.pdf: 암호");
});
test("예전 모양: 문자열, path/reason, message", () => {
  assert.equal(describeFailure("tool: 모듈 없음"), "tool: 모듈 없음");
  assert.equal(describeFailure({ path: "C:\\자료\\b.hwp", reason: "잠김" }), "b.hwp: 잠김");
  assert.equal(describeFailure({ message: "알 수 없음" }), "알 수 없음");
  assert.equal(describeFailure({ code: 3 }), '{"code":3}');
  assert.equal(describeFailure(null), "");
});
test("실패가 없으면 null", () => {
  assert.equal(summarizeFailures({ ok: true, failed: [] }), null);
  assert.equal(summarizeFailures({ ok: true, fail_count: 0 }), null);
  assert.equal(summarizeFailures({ ok: true }), null);
});
test("fail_count 만 있어도 경고 (중첩 result 포함)", () => {
  const summary = summarizeFailures({ ok: true, result: { fail_count: 2 } });
  assert.deepEqual(summary, { count: 2, lines: [], hidden: 0 });
});
test("10개까지만 보이고 나머지는 개수로", () => {
  const failed = Array.from({ length: 13 }, (_, i) => ({ name: `f${i}.zip`, error: "손상" }));
  const summary = summarizeFailures({ failed });
  assert.ok(summary);
  assert.equal(summary.count, 13);
  assert.equal(summary.lines.length, 10);
  assert.equal(summary.hidden, 3);
  const text = failureMessage(summary, "압축을 풀었습니다.", "C:\\out");
  assert.match(text, /처리하지 못한 항목: 13개/);
  assert.match(text, /· f0\.zip: 손상/);
  assert.match(text, /… 외 3개/);
  assert.match(text, /저장 위치: C:\\out/);
});

// ── 5. 끌어다 놓기 ──────────────────────────────────────────────
test("enter 는 경로가 있어도 파일을 넣지 않는다", () => {
  assert.deepEqual(dragDropDecision({ type: "enter", paths: ["C:\\a.pdf"] }), { highlight: true });
  assert.deepEqual(dragDropDecision({ type: "over" }), { highlight: true });
  assert.deepEqual(dragDropDecision({ type: "leave" }), { highlight: false });
  assert.deepEqual(dragDropDecision({ type: "drop", paths: ["C:\\a.pdf"] }), {
    highlight: false,
    paths: ["C:\\a.pdf"],
  });
});
test("확장자 거르기는 그대로", () => {
  assert.deepEqual(filterByExtension(["a.HWP", "b.txt", "폴더"], ["hwp"]), ["a.HWP"]);
});

// ── 6. 도구 실행 상태 ───────────────────────────────────────────
test("같은 도구는 겹쳐 돌지 않고, 화면을 다시 열어도 실행 중으로 남는다", () => {
  openToolRun("t1");
  assert.equal(beginToolRun("t1", "시작"), true);
  assert.equal(beginToolRun("t1", "또 시작"), false);
  openToolRun("t1"); // 다른 화면에 갔다가 돌아옴
  assert.equal(getToolRun("t1").running, true);
  assert.deepEqual(getToolRun("t1").log, ["시작"]);
  updateToolRun("t1", () => ({
    running: false,
    popup: { level: "success", title: "끝", message: "" },
  }));
  openToolRun("t1"); // 결과 팝업을 아직 안 봤으면 남긴다
  assert.equal(getToolRun("t1").popup?.title, "끝");
  updateToolRun("t1", () => ({ popup: null }));
  openToolRun("t1"); // 다 본 뒤 새로 열면 빈 상태
  assert.deepEqual(getToolRun("t1").log, []);
});

// ── 7. 도구 카드 아이콘 ─────────────────────────────────────────
test("tools 폴더의 모든 도구에 기능 아이콘과 탭 색이 정해져 있다", () => {
  const root = new URL("../../tools/", import.meta.url);
  const missingIcon: string[] = [];
  const unknownTab: string[] = [];
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    let text: string;
    try {
      text = readFileSync(new URL(`${entry.name}/manifest.json`, root), "utf-8");
    } catch {
      continue;
    }
    const manifest = JSON.parse(text.replace(/^\uFEFF/, ""));
    if (!TOOL_ICONS[manifest.id]) missingIcon.push(manifest.id);
    if (!TAB_STYLES[manifest.top_tab]) unknownTab.push(`${manifest.id}(${manifest.top_tab})`);
  }
  assert.deepEqual(missingIcon, [], "src/lib/toolIcons.ts 의 TOOL_ICONS 에 추가하세요");
  assert.deepEqual(unknownTab, [], "src/lib/toolIcons.ts 의 TAB_STYLES 와 index.css tone-* 에 추가하세요");
});
// ── 8. 사용가이드 ───────────────────────────────────────────────
test("모든 도구에 사용가이드가 있다(HTML 도구는 jb-tour, 파이썬 도구는 toolGuides.ts)", () => {
  const root = new URL("../../tools/", import.meta.url);
  const missing: string[] = [];
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    let text: string;
    try {
      text = readFileSync(new URL(`${entry.name}/manifest.json`, root), "utf-8");
    } catch {
      continue;
    }
    const manifest = JSON.parse(text.replace(/^\uFEFF/, ""));
    if (manifest.type === "html") {
      const html = readFileSync(new URL(`${entry.name}/${manifest.entry}`, root), "utf-8");
      if (!html.includes('id="jb-tour"') || !html.includes('id="usageGuideBtn"')) missing.push(manifest.id);
    } else if (!toolGuideSteps(manifest.id).length) {
      missing.push(manifest.id);
    }
  }
  assert.deepEqual(missing, [], "HTML 도구는 scripts/html_guide(steps/<도구ID>.json + inject.py)로, 파이썬 도구는 src/lib/toolGuides.ts 에 사용가이드를 넣으세요");
});

test("아이콘을 정하지 않은 도구는 탭 아이콘, 모르는 탭은 기본 색", () => {
  assert.equal(toolIcon({ id: "새_도구", top_tab: "PDF·문서" }), TAB_STYLES["PDF·문서"].icon);
  assert.equal(toolTone({ top_tab: "새 탭" }), "default");
  assert.equal(toolTone({ top_tab: "엑셀·데이터" }), "data");
});

// ── HTML 도구 내려받기 가로채기 ─────────────────────────────────
test("가로채기 스크립트는 <head> 바로 뒤, doctype 앞에는 넣지 않음", () => {
  const out = injectDownloadBridge("<!DOCTYPE html>\n<html lang=ko><head><meta charset=utf-8></head><body></body></html>");
  assert.ok(out.startsWith("<!DOCTYPE html>\n<html lang=ko><head><script>"));
  assert.equal(out.match(/__jbeduDownloadBridge = true/g)?.length, 1);
  assert.ok(injectDownloadBridge("<!doctype html><p>x").startsWith("<!doctype html><script>"));
  assert.ok(injectDownloadBridge("<p>x").startsWith("<script>"));
});
test("가로채기 스크립트에 </script> 가 섞이지 않음", () => {
  const out = injectDownloadBridge("<head></head>");
  assert.equal(out.indexOf("</script>"), out.lastIndexOf("</script>"));
});
test("내려받기 메시지만 받아들임", () => {
  const bytes = new ArrayBuffer(3);
  assert.deepEqual(readDownloadMessage({ type: DOWNLOAD_MESSAGE, name: "a.xlsx", bytes }), { name: "a.xlsx", bytes });
  assert.equal(readDownloadMessage({ type: "other", bytes }), null);
  assert.equal(readDownloadMessage({ type: DOWNLOAD_MESSAGE, bytes: "x" }), null);
  assert.equal(readDownloadMessage(null), null);
});
test("끌어다 놓기(1.5.5): 모든 HTML 도구에 끌기·놓기를 받는 스크립트가 들어감", () => {
  const out = injectDownloadBridge("<head></head>");
  assert.ok(out.includes(`"${FILE_DRAG_MESSAGE}"`) && out.includes(`"${FILE_DROP_MESSAGE}"`));
  assert.ok(out.includes('fire("drop"'));
});
test("끌어다 놓은 파일 종류: 확장자로(대소문자 무관), 모르면 octet-stream", () => {
  assert.equal(mimeForName("직인.PNG"), "image/png");
  assert.equal(mimeForName("a.jpeg"), "image/jpeg");
  assert.equal(mimeForName("보고서.hwpx"), "application/hwp+zip");
  assert.equal(mimeForName("x.xlsx"), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
  assert.equal(mimeForName("README"), "application/octet-stream");
  assert.equal(mimeForName("a.exe"), "application/octet-stream");
});
test("끌어다 놓은 위치: 물리 화소 → iframe 안 CSS 화소, 밖이면 null", () => {
  const frame = { left: 240, top: 60, width: 1000, height: 700 };
  assert.deepEqual(framePoint({ x: 600, y: 240 }, frame, 1.5), { x: 160, y: 100 });
  assert.equal(framePoint({ x: 300, y: 240 }, frame, 1.5), null);
  assert.equal(framePoint({ x: 2000, y: 2000 }, frame, 1), null);
  assert.deepEqual(framePoint({ x: 240, y: 60 }, frame, 0), { x: 0, y: 0 });
});
test("단축키(1.5.5): 도구 화면의 Ctrl·Alt·Win 조합만 앱으로 받아들임", () => {
  assert.ok(injectDownloadBridge("<head></head>").includes(`"${KEY_MESSAGE}"`));
  assert.deepEqual(readKeyMessage({ type: KEY_MESSAGE, key: "k", code: "KeyK", ctrlKey: true }), {
    key: "k", code: "KeyK", ctrlKey: true, altKey: false, shiftKey: false, metaKey: false,
  });
  assert.equal(readKeyMessage({ type: KEY_MESSAGE, key: "k" }), null);
  assert.equal(readKeyMessage({ type: "other", key: "k", ctrlKey: true }), null);
  assert.equal(readKeyMessage({ type: KEY_MESSAGE, key: "", ctrlKey: true }), null);
  assert.equal(readKeyMessage(null), null);
});

console.log(`\n${passed}개 통과`);
