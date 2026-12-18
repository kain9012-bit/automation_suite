import { getCurrentWebview } from "@tauri-apps/api/webview";

// 화면 글자 크기(1.6.2). 학교운영위원회 서식 자동작성기(src/zoom.ts)와 같은 방식:
// 설치 프로그램은 웹뷰 배율(화면 전체가 같은 비율로 커짐, 앱 안 HTML 도구 포함),
// 브라우저 시험은 CSS zoom.
export const ZOOM_STEPS = [0.9, 1, 1.1, 1.2, 1.3, 1.4, 1.5];
const KEY = "jbedu-suite:zoom";

export function savedZoom(): number {
  try {
    const z = Number(localStorage.getItem(KEY));
    return ZOOM_STEPS.includes(z) ? z : 1;
  } catch {
    return 1;
  }
}

export async function applyZoom(z: number): Promise<void> {
  try {
    localStorage.setItem(KEY, String(z));
  } catch {
    /* 저장 못 해도 이번 실행에는 적용 */
  }
  if ("__TAURI_INTERNALS__" in window) {
    try {
      await getCurrentWebview().setZoom(z);
      return;
    } catch {
      /* 아래 CSS 방식으로 */
    }
  }
  document.documentElement.style.setProperty("zoom", String(z));
}
