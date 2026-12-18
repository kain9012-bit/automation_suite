import {
  ChevronRight,
  Command,
  Moon,
  PanelLeft,
  PanelsTopLeft,
  RefreshCw,
  Sun,
} from "lucide-react";
import { ZOOM_STEPS } from "../lib/zoom";

interface HeaderProps {
  title: string;
  subtitle?: string;
  dark: boolean;
  zoom: number;
  onZoom: (zoom: number) => void;
  onToggleSidebar: () => void;
  onToggleDark: () => void;
  onOpenCommand: () => void;
  onToggleMacro: () => void;
  onRefresh: () => void;
}

export function Header({
  title,
  subtitle,
  dark,
  zoom,
  onZoom,
  onToggleSidebar,
  onToggleDark,
  onRefresh,
  onOpenCommand,
  onToggleMacro,
}: HeaderProps) {
  const step = ZOOM_STEPS.indexOf(zoom);
  return (
    <header className="app-header">
      <div className="header-leading">
        <button
          className="icon-button"
          onClick={onToggleSidebar}
          aria-label="사이드바 접기"
        >
          <PanelLeft size={18} />
        </button>
        <div className="breadcrumb">
          <span>업무도구</span>
          <ChevronRight size={14} />
          <strong>{title}</strong>
          {subtitle && <small>{subtitle}</small>}
        </div>
      </div>
      <div className="header-actions" data-tour="header-actions">
        <button className="header-command" type="button" onClick={onOpenCommand} data-tour="search">
          <Command size={15} />
          <span>명령 검색</span>
          <kbd>Ctrl K</kbd>
        </button>
        <button
          className="icon-button"
          onClick={onRefresh}
          aria-label="도구 새로고침"
        >
          <RefreshCw size={17} />
        </button>
        <button
          className="header-command macro-command"
          type="button"
          onClick={onToggleMacro}
          data-tour="macro-toggle"
        >
          <PanelsTopLeft size={15} /><span>빠른 실행</span>
        </button>
        <div className="zoom-control" role="group" aria-label="글자 크기">
          <span className="zoom-label">글자 크기</span>
          <button
            type="button"
            aria-label="글자 작게"
            title="글자 작게"
            disabled={step <= 0}
            onClick={() => onZoom(ZOOM_STEPS[step - 1])}
          >
            −
          </button>
          <span className="zoom-value" aria-live="polite">{Math.round(zoom * 100)}%</span>
          <button
            type="button"
            aria-label="글자 크게"
            title="글자 크게"
            disabled={step >= ZOOM_STEPS.length - 1}
            onClick={() => onZoom(ZOOM_STEPS[step + 1])}
          >
            +
          </button>
          <button
            type="button"
            className="zoom-reset"
            title="기본 크기(100%)로"
            disabled={zoom === 1}
            onClick={() => onZoom(1)}
          >
            기본
          </button>
        </div>
        <button
          className="icon-button"
          onClick={onToggleDark}
          aria-label="화면 테마 변경"
        >
          {dark ? <Sun size={17} /> : <Moon size={17} />}
        </button>
      </div>
    </header>
  );
}
