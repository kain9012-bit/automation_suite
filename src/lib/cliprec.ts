import { invoke } from "@tauri-apps/api/core";

/** 클립보드 기록(1.5.4) — Rust 쪽 src-tauri/src/cliprec 와 주고받는 값 */
export interface ClipItem {
  id: string;
  /** 복사한 시각(유닉스 초) */
  time: number;
  /** 글 형식의 글(앞 2만 자까지, 전체는 clipHistory.text) */
  text: string;
  textLen: number;
  hasHtml: boolean;
  hasImage: boolean;
  imageSize: [number, number] | null;
  files: string[];
  fileEntries: { path: string; exists: boolean }[];
  /** 들어 있는 형식 이름 */
  formats: string[];
  /** 원래 크기 합(바이트) */
  bytes: number;
  /** 복사한 프로그램(실행 파일 이름) */
  source: string;
  pinned: boolean;
}

export interface ClipList {
  recording: boolean;
  error: string | null;
  items: ClipItem[];
  maxItems: number;
  maxPinned: number;
  /** 저장 폴더가 차지하는 바이트 */
  diskBytes: number;
}

export interface ClipImage {
  pngBase64: string;
  width: number;
  height: number;
}

export interface ClipSaveResult {
  saved: string[];
  failed: string[];
}

export const clipHistory = {
  list: () => invoke<ClipList>("cliprec_list"),
  /** 글 전체 */
  text: (id: string) => invoke<string>("cliprec_text", { id }),
  /** 기록의 항목을 그대로(형식 전부) 지금 클립보드로 */
  copyItem: (id: string) => invoke<void>("cliprec_copy", { id }),
  /** 글을 클립보드로(합쳐 복사·고른 열 복사) */
  copyText: (text: string) => invoke<void>("cliprec_copy_text", { text }),
  /** 글·그림을 차례로 이어 한 덩어리로(그림이 든 HTML + 글만). sep 은 글만 담을 때의 구분 */
  copyMerged: (parts: ({ text: string } | { imageId: string })[], sep: string) =>
    invoke<void>("cliprec_copy_merged", { parts, sep }),
  image: (id: string, maxSide: number) => invoke<ClipImage>("cliprec_image", { id, maxSide }),
  savePng: (items: { id: string; name: string }[], dir: string) =>
    invoke<ClipSaveResult>("cliprec_save_png", { items, dir }),
  pin: (id: string, pinned: boolean) => invoke<void>("cliprec_pin", { id, pinned }),
  remove: (id: string) => invoke<void>("cliprec_delete", { id }),
};

export type ClipKind = "text" | "html" | "table" | "image" | "files" | "other";

export const KIND_LABEL: Record<ClipKind, string> = {
  text: "글",
  html: "서식 있는 글",
  table: "표",
  image: "그림",
  files: "파일",
  other: "기타",
};

/** 화면의 거르기 단추: 고정 / 글(글·서식 있는 글·기타) / 표 / 그림 / 파일 */
export type ClipFilter = "all" | "pin" | "text" | "table" | "image" | "files";

export function filterOf(kind: ClipKind): Exclude<ClipFilter, "all" | "pin"> {
  return kind === "html" || kind === "other" ? "text" : kind;
}

/**
 * 표(엑셀 범위 등)를 복사하면 칸이 탭으로 나뉜 글이 함께 남는다(시험으로 확인).
 * 비어 있지 않은 줄의 절반 이상에 탭이 있고 칸이 두 개 이상이면 표로 본다.
 */
export function kindOf(item: ClipItem): ClipKind {
  if (item.files.length) return "files";
  if (item.text.trim()) {
    const rows = parseTable(item.text);
    const nonEmpty = rows.filter((r) => r.some((c) => c !== ""));
    const tabbed = nonEmpty.filter((r) => r.length >= 2);
    if (tabbed.length > 0 && tabbed.length * 2 >= nonEmpty.length) return "table";
    return item.hasHtml ? "html" : "text";
  }
  if (item.hasImage) return "image";
  return item.hasHtml ? "html" : "other";
}

/**
 * 탭으로 나뉜 글을 칸으로 나눈다. 엑셀은 줄바꿈·탭이 든 칸을 "..." 로 감싸고 안의 " 는 "" 로 쓴다.
 * 끝의 빈 줄은 뺀다.
 */
export function parseTable(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let i = 0;
  let quoted = false;
  let atCellStart = true;
  while (i < text.length) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') {
        cell += '"';
        i += 2;
        continue;
      }
      if (ch === '"') {
        quoted = false;
        i += 1;
        continue;
      }
      cell += ch;
      i += 1;
      continue;
    }
    if (ch === '"' && atCellStart) {
      quoted = true;
      atCellStart = false;
      i += 1;
      continue;
    }
    if (ch === "\t") {
      row.push(cell);
      cell = "";
      atCellStart = true;
      i += 1;
      continue;
    }
    if (ch === "\r" || ch === "\n") {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
      atCellStart = true;
      i += ch === "\r" && text[i + 1] === "\n" ? 2 : 1;
      continue;
    }
    cell += ch;
    atCellStart = false;
    i += 1;
  }
  if (cell !== "" || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }
  while (rows.length && rows[rows.length - 1].every((c) => c === "")) rows.pop();
  return rows;
}

/** 고른 열만 탭으로 이어 붙인 글(엑셀에 붙이면 그대로 칸이 나뉜다). 탭·줄바꿈이 든 칸은 엑셀처럼 따옴표로 감싼다. */
export function columnsText(rows: string[][], columns: number[]): string {
  const quote = (c: string) => (/[\t\n\r"]/.test(c) ? `"${c.replace(/"/g, '""')}"` : c);
  return rows.map((r) => columns.map((ci) => quote(r[ci] ?? "")).join("\t")).join("\n");
}

export function tableSize(rows: string[][]): { rows: number; cols: number } {
  return { rows: rows.length, cols: rows.reduce((m, r) => Math.max(m, r.length), 0) };
}

/** 첫 줄(빈 줄 건너뜀). 표는 첫 줄의 칸을 " · " 로 잇는다. */
export function firstLine(item: ClipItem, kind: ClipKind): string {
  if (kind === "files") {
    const name = (p: string) => p.split("\\").pop() || p;
    return item.files.length > 1 ? `${name(item.files[0])} 외 ${item.files.length - 1}개` : name(item.files[0] ?? "");
  }
  if (kind === "other") return item.formats.join(" · ");
  if (kind === "table") return (parseTable(item.text)[0] ?? []).filter(Boolean).join(" · ");
  const line = item.text.split(/\r?\n/).find((l) => l.trim()) ?? "";
  return line.replace(/\s+/g, " ").trim();
}

export function formatClipTime(unix: number, now = new Date()): string {
  const d = new Date(unix * 1000);
  const h = d.getHours();
  const time = `${h < 12 ? "오전" : "오후"} ${h % 12 === 0 ? 12 : h % 12}:${String(d.getMinutes()).padStart(2, "0")}`;
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  return sameDay ? time : `${d.getMonth() + 1}. ${d.getDate()}. ${time}`;
}

/** PNG 파일 이름: 클립보드그림_YYYYMMDD_HHMMSS (같은 이름이 있으면 Rust 가 번호를 붙인다) */
export function pngName(unix: number): string {
  const d = new Date(unix * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `클립보드그림_${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
}

export const SEPARATORS: { id: string; label: string; value: string }[] = [
  { id: "line", label: "줄바꿈", value: "\n" },
  { id: "comma", label: "쉼표", value: ", " },
  { id: "tab", label: "탭", value: "\t" },
];

/** 복사한 프로그램 이름(실행 파일 이름 → 알아보기 쉬운 이름) */
const SOURCE_NAMES: Record<string, string> = {
  "excel.exe": "Excel",
  "hwp.exe": "한글",
  "winword.exe": "Word",
  "powerpnt.exe": "PowerPoint",
  "chrome.exe": "Chrome",
  "msedge.exe": "Edge",
  "whale.exe": "웨일",
  "firefox.exe": "Firefox",
  "explorer.exe": "파일 탐색기",
  "notepad.exe": "메모장",
  "snippingtool.exe": "캡처 도구",
  "screenclippinghost.exe": "캡처 도구",
  "jbedu-automation-suite.exe": "JB업무ON",
};

export function sourceName(exe: string): string {
  if (!exe) return "";
  return SOURCE_NAMES[exe.toLowerCase()] ?? exe.replace(/\.exe$/i, "");
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n}B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)}KB`;
  return `${(n / 1024 / 1024).toFixed(1)}MB`;
}
