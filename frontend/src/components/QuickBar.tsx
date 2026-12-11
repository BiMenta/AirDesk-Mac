import { useCallback, useEffect, useRef, useState } from 'react';
import type { PointerEvent } from 'react';
import { Bell, BellOff, ChevronDown, ChevronUp, Clock3, EyeOff, FlaskConical, Leaf, Maximize2, Minimize2, Moon, Music2, Pause, Play, RotateCcw, Sparkles, Timer, Usb, Wand2 } from 'lucide-react';
import { hasDailyActivity } from './DailyFootprintCard';
import type { AirDeskCommand, DailySummary, TabletEcoOptions, ViewMode } from '../types/airdesk';
import type { SystemBadgeMode } from '../hooks/useAirDesk';
import type { AiAlertMode } from '../hooks/useAiNotifications';
import type { UsePomodoroResult } from '../hooks/usePomodoro';

type DemoPreset = 'idle' | 'music' | 'ai_working' | 'ai_waiting' | 'ai_done';
export type OrientationMode = 'auto' | 'landscape' | 'portrait';

export interface AirDeskNativeBridge {
  isNativeApp?: () => boolean;
  getOrientation?: () => string;
  setOrientation?: (mode: OrientationMode) => void;
  getTransportMode?: () => string;
  notifyAgent?: (payloadJson: string) => void;
  requestNotificationPermission?: () => void;
  getNotificationStatus?: () => string; // 'authorized' | 'denied' | 'notDetermined' | 'unsupported'
}

declare global {
  interface Window {
    AirDeskNative?: AirDeskNativeBridge;
  }
}

const ORIENTATION_OPTIONS: { mode: OrientationMode; label: string }[] = [
  { mode: 'auto', label: '自动感应' },
  { mode: 'landscape', label: '横屏' },
  { mode: 'portrait', label: '竖屏' },
];

function readInitialOrientation(): OrientationMode {
  try {
    const raw = window.AirDeskNative?.getOrientation?.() ?? localStorage.getItem('airdesk:orientation');
    if (raw === 'landscape' || raw === 'portrait' || raw === 'auto') return raw;
  } catch {
    // ignore storage/bridge errors
  }
  return 'auto';
}

interface QuickBarProps {
  viewMode: ViewMode;
  setViewMode: (mode: ViewMode) => void;
  dimLevel: number;
  setDimLevel: (level: number) => void;
  isFullscreen: boolean;
  canFullscreen?: boolean;
  toggleFullscreen: () => void;
  connected: boolean;
  usbConnected: boolean;
  ecoMode: boolean;
  ecoApplied: boolean;
  ecoOptions?: TabletEcoOptions;
  demoMode: boolean;
  pomodoro: UsePomodoroResult;
  dockOpen: boolean;
  onDockOpenChange: (open: boolean) => void;
  pureFocus: boolean;
  setPureFocus: (enabled: boolean) => void;
  autoNightDim: boolean;
  setAutoNightDim: (enabled: boolean) => void;
  systemBadgeMode: SystemBadgeMode;
  setSystemBadgeMode: (mode: SystemBadgeMode) => void;
  aiAlertMode: AiAlertMode;
  setAiAlertMode: (mode: AiAlertMode) => void;
  sendCommand: (cmd: AirDeskCommand) => void;
  daily?: DailySummary | null;
  onOpenDaily?: () => void;
}

const DEFAULT_ECO_OPTIONS: TabletEcoOptions = {
  wifi: true, bluetooth: true, refresh60hz: true, dnd: true, backgroundSync: true,
};

const ECO_ROWS: { key: keyof TabletEcoOptions; label: string; hint: string }[] = [
  { key: 'wifi', label: '暂停 Wi-Fi', hint: '纯 USB 零流量' },
  { key: 'bluetooth', label: '暂停蓝牙', hint: '连蓝牙外设可关' },
  { key: 'refresh60hz', label: '降至 60Hz', hint: '降低屏幕功耗' },
  { key: 'dnd', label: '开启勿扰', hint: '屏蔽弹窗通知' },
  { key: 'backgroundSync', label: '清理后台与同步', hint: '减少后台唤醒' },
];

const POMO_PRESETS = [
  { minutes: 25, label: '番茄专注' },
  { minutes: 45, label: '深度工作' },
  { minutes: 15, label: '短冲刺' },
  { minutes: 5, label: '短暂休息', kind: 'break' as const },
];

const IDLE_MS = 8000;
const SYSTEM_BADGE_OPTIONS = {
  always: { label: '常驻', next: 'auto' },
  auto: { label: '高负载显示', next: 'hidden' },
  hidden: { label: '隐藏', next: 'always' },
} as const;

const AI_ALERT_OPTIONS: Record<AiAlertMode, { label: string; next: AiAlertMode }> = {
  notify: { label: '系统通知', next: 'both' },
  both: { label: '通知 + 灵动岛', next: 'island' },
  island: { label: '仅灵动岛', next: 'notify' },
};

const VIEW_OPTIONS: { mode: ViewMode; label: string; Icon: typeof Clock3 }[] = [
  { mode: 'auto', label: '自动', Icon: Wand2 },
  { mode: 'clock', label: '时钟', Icon: Clock3 },
  { mode: 'music', label: '音乐', Icon: Music2 },
  { mode: 'focus', label: '专注', Icon: Timer },
];

const DEMO_OPTIONS: { label: string; enabled: boolean; preset?: DemoPreset }[] = [
  { label: '实时模式', enabled: false },
  { label: '待机时钟', enabled: true, preset: 'idle' },
  { label: '音乐歌词', enabled: true, preset: 'music' },
  { label: 'AI 执行中', enabled: true, preset: 'ai_working' },
  { label: 'AI 等你确认', enabled: true, preset: 'ai_waiting' },
  { label: 'AI 已完成', enabled: true, preset: 'ai_done' },
];

export default function QuickBar({
  viewMode,
  setViewMode,
  dimLevel,
  setDimLevel,
  isFullscreen,
  canFullscreen = true,
  toggleFullscreen,
  connected,
  usbConnected,
  ecoMode,
  ecoApplied,
  ecoOptions: resolvedOptions = DEFAULT_ECO_OPTIONS,
  demoMode,
  pomodoro,
  dockOpen,
  onDockOpenChange,
  pureFocus,
  setPureFocus,
  autoNightDim,
  setAutoNightDim,
  systemBadgeMode,
  setSystemBadgeMode,
  aiAlertMode,
  setAiAlertMode,
  sendCommand,
  daily,
  onOpenDaily,
}: QuickBarProps) {
  const [demoOpen, setDemoOpen] = useState(false);
  const [dimOpen, setDimOpen] = useState(false);
  const [pomoOpen, setPomoOpen] = useState(false);
  const [ecoOpen, setEcoOpen] = useState(false);
  const [activePreset, setActivePreset] = useState<string>('实时模式');
  const [orientation, setOrientationState] = useState<OrientationMode>(readInitialOrientation);
  const timerRef = useRef<number | null>(null);

  const applyOrientation = useCallback((mode: OrientationMode) => {
    setOrientationState(mode);
    try {
      localStorage.setItem('airdesk:orientation', mode);
    } catch {
      // ignore
    }
    if (window.AirDeskNative?.setOrientation) {
      try {
        window.AirDeskNative.setOrientation(mode);
      } catch {
        // ignore bridge error
      }
      return;
    }
    // Browser fallback (best-effort; some mobile browsers require fullscreen for orientation.lock)
    try {
      const orient = screen.orientation as ScreenOrientation & { lock?: (o: string) => Promise<void>; unlock?: () => void };
      if (mode === 'auto') {
        orient.unlock?.();
      } else {
        void orient.lock?.(mode).catch(() => {});
      }
    } catch {
      // ignore unsupported browsers
    }
  }, []);
  const swipeRef = useRef<{ id: number; x: number; y: number } | null>(null);
  const popoverOpen = demoOpen || dimOpen || pomoOpen || ecoOpen;

  const collapse = useCallback(() => {
    setDemoOpen(false);
    setDimOpen(false);
    setPomoOpen(false);
    setEcoOpen(false);
    onDockOpenChange(false);
  }, [onDockOpenChange]);

  const armIdleTimer = useCallback(() => {
    window.clearTimeout(timerRef.current ?? undefined);
    timerRef.current = dockOpen && !popoverOpen ? window.setTimeout(collapse, IDLE_MS) : null;
  }, [dockOpen, popoverOpen, collapse]);

  useEffect(() => {
    armIdleTimer();
    return () => window.clearTimeout(timerRef.current ?? undefined);
  }, [armIdleTimer]);

  const openDock = () => {
    if (pureFocus) setPureFocus(false);
    onDockOpenChange(true);
  };

  const startSwipe = (e: PointerEvent<HTMLElement>) => {
    if (!e.isPrimary || e.button !== 0 || (!dockOpen && e.clientY < window.innerHeight - 56)) return;
    swipeRef.current = { id: e.pointerId, x: e.clientX, y: e.clientY };
    // Capture on the original press target so a tap still clicks its button.
    (e.target as Element).setPointerCapture(e.pointerId);
  };

  const moveSwipe = (e: PointerEvent<HTMLElement>) => {
    const start = swipeRef.current;
    if (start?.id !== e.pointerId) return;
    const dy = e.clientY - start.y;
    if (Math.abs(dy) <= Math.abs(e.clientX - start.x) || (dockOpen ? dy < 32 : dy > -36)) return;
    swipeRef.current = null;
    if (dockOpen) collapse();
    else openDock();
  };

  const endSwipe = (e: PointerEvent<HTMLElement>) => {
    if (swipeRef.current?.id === e.pointerId) swipeRef.current = null;
  };
  // Pointer events handle mouse, pen, and touch with one gesture path.
  const swipeHandlers = {
    onPointerDown: startSwipe,
    onPointerMove: moveSwipe,
    onPointerUp: endSwipe,
    onPointerCancel: endSwipe,
    onLostPointerCapture: endSwipe,
  };

  useEffect(() => {
    if (!demoMode) setActivePreset('实时模式');
  }, [demoMode]);

  const statusColor = !connected ? '#f27a8f' : usbConnected ? '#5fd4a1' : '#f5b862';
  const statusLabel = !connected ? '连接中断' : usbConnected ? 'USB 已连接' : '网络连接';
  const activeIndex = VIEW_OPTIONS.findIndex((o) => o.mode === viewMode);
  const dimPct = Math.round(dimLevel * 100);
  const badgeOption = SYSTEM_BADGE_OPTIONS[systemBadgeMode];
  const aiAlertOption = AI_ALERT_OPTIONS[aiAlertMode];

  const iconBtn = (active: boolean) =>
    `flex h-11 w-11 items-center justify-center rounded-full transition-all duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] active:scale-90 ${
      active ? 'bg-white/[0.1] text-white/90' : 'text-white/50 hover:bg-white/[0.05] hover:text-white/85'
    }`;

  return (
    <>
      {!dockOpen && (
        <div aria-hidden className="fixed inset-x-0 bottom-0 z-[11] h-14 touch-none" {...swipeHandlers} />
      )}
      {!dockOpen && !pureFocus && (
        <button
          type="button"
          aria-label={`展开快捷栏 · ${statusLabel}`}
          aria-expanded={false}
          title={statusLabel}
          onClick={openDock}
          {...swipeHandlers}
          className="ad-glass fixed bottom-4 left-1/2 z-30 flex h-7 w-14 -translate-x-1/2 touch-none items-center justify-center gap-1.5 rounded-full text-white/55 opacity-65 transition-opacity hover:opacity-100 portrait:bottom-5 portrait:left-5 portrait:translate-x-0"
        >
          <span className="h-1.5 w-1.5 rounded-full" style={{ background: statusColor }} />
          {usbConnected && <Usb aria-hidden className="h-2.5 w-2.5" />}
          <ChevronUp aria-hidden className="h-3 w-3" strokeWidth={1.6} />
        </button>
      )}
      {dockOpen && !pureFocus && (
        <button
          type="button"
          tabIndex={-1}
          aria-label="关闭快捷栏"
          className="fixed inset-0 z-20 cursor-default"
          onClick={collapse}
        />
      )}
      {!pureFocus && (
        <div
          inert={!dockOpen}
          aria-hidden={!dockOpen}
          className={`fixed bottom-5 left-1/2 z-30 -translate-x-1/2 transition-[opacity,translate] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none ${
            dockOpen ? 'translate-y-0 opacity-100' : 'pointer-events-none translate-y-4 opacity-0'
          }`}
          onPointerDown={armIdleTimer}
          onPointerMove={armIdleTimer}
          onFocus={armIdleTimer}
          onKeyDown={(e) => {
            if (e.key === 'Escape') collapse();
            else armIdleTimer();
          }}
        >
          {/* Demo popover */}
          {demoOpen && (
            <div className="ad-rise ad-obsidian absolute bottom-[calc(100%+8px)] right-0 w-[220px] rounded-[22px] !bg-[#0b0d13]/95 p-1.5">
              <div className="px-3 pb-1 pt-2 text-[10.5px] tracking-[0.2em] text-white/35">演示预设</div>
              {DEMO_OPTIONS.map((opt) => {
                const active = activePreset === opt.label;
                return (
                  <button
                    key={opt.label}
                    type="button"
                    onClick={() => {
                      setActivePreset(opt.label);
                      sendCommand(
                        opt.preset
                          ? { type: 'demo_mode', enabled: opt.enabled, preset: opt.preset }
                          : { type: 'demo_mode', enabled: opt.enabled }
                      );
                      setDemoOpen(false);
                    }}
                    className={`flex h-11 w-full items-center justify-between rounded-[14px] px-3 text-left text-[13.5px] transition-colors duration-300 ${
                      active ? 'bg-white/[0.08] text-white' : 'text-white/65 hover:bg-white/[0.05] hover:text-white/90'
                    }`}
                  >
                    <span className="flex items-center gap-2.5">
                      {opt.preset ? (
                        <Sparkles className="h-3.5 w-3.5 text-white/35" strokeWidth={1.8} />
                      ) : (
                        <span className="h-1.5 w-1.5 rounded-full bg-[#5fd4a1]" />
                      )}
                      {opt.label}
                    </span>
                    {active && <span className="h-1.5 w-1.5 rounded-full bg-white/80" />}
                  </button>
                );
              })}
            </div>
          )}

          {/* Pomodoro popover */}
          {pomoOpen && (
            <div className="ad-rise ad-obsidian absolute bottom-[calc(100%+8px)] left-1/2 w-[250px] -translate-x-1/2 rounded-[22px] !bg-[#0b0d13]/95 p-2">
              <div className="px-2.5 pb-1.5 pt-1 text-[10.5px] tracking-[0.2em] text-white/35">灵动岛番茄钟</div>
              <div className="grid grid-cols-2 gap-1.5">
                {POMO_PRESETS.map((p) => (
                  <button
                    key={p.minutes}
                    type="button"
                    onClick={() => {
                      pomodoro.start(p.minutes, p.label, p.kind);
                      setPomoOpen(false);
                    }}
                    className="flex flex-col items-start rounded-[14px] border border-white/[0.05] bg-white/[0.03] px-3 py-2.5 text-left transition-colors hover:bg-white/[0.08]"
                  >
                    <span className="font-mono text-[15px] font-medium tabular-nums text-white/90">{p.minutes}m</span>
                    <span className="text-[11px] text-white/45">{p.label}</span>
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => {
                  pomodoro.startStopwatch();
                  setPomoOpen(false);
                }}
                className="mt-1.5 flex w-full items-center justify-between rounded-[14px] border border-white/[0.05] bg-white/[0.03] px-3 py-2 text-left text-[12px] text-white/75 transition-colors hover:bg-white/[0.08] hover:text-white"
              >
                <span>正向计时 · 心流不设限</span>
                <span className="font-mono text-[11px] text-white/45">00:00 → ∞</span>
              </button>
              {pomodoro.status !== 'idle' && (
                <div className="mt-2 flex items-center gap-1.5 border-t border-white/[0.06] pt-2">
                  <button
                    type="button"
                    onClick={pomodoro.togglePause}
                    className="flex h-9 flex-1 items-center justify-center gap-1.5 rounded-full bg-white/[0.1] text-[12px] text-white hover:bg-white/[0.15]"
                  >
                    {pomodoro.status === 'running' ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                    {pomodoro.status === 'running' ? '暂停' : '继续'}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      pomodoro.reset();
                      setPomoOpen(false);
                    }}
                    className="flex h-9 items-center justify-center gap-1 rounded-full bg-white/[0.05] px-3 text-[12px] text-white/60 hover:bg-white/[0.1] hover:text-white"
                  >
                    <RotateCcw className="h-3.5 w-3.5" /> 结束
                  </button>
                </div>
              )}
              <button
                type="button"
                onClick={() => {
                  setViewMode('focus');
                  collapse();
                }}
                className="mt-2 flex w-full items-center justify-center rounded-[14px] border border-white/[0.06] bg-white/[0.04] px-3 py-2.5 text-[12px] text-white/60 transition-colors hover:bg-white/[0.09] hover:text-white"
              >
                进入沉浸专注页 →
              </button>
            </div>
          )}

          {/* Dim popover */}
          {dimOpen && (
            <div className="ad-rise ad-obsidian absolute bottom-[calc(100%+8px)] left-1/2 w-[260px] -translate-x-1/2 rounded-[22px] !bg-[#0b0d13]/95 px-4 py-3.5">
              <div className="flex items-center justify-between text-[11px] tracking-[0.14em] text-white/45">
                <span>夜间调暗</span>
                <span className="font-mono tabular-nums text-white/65">{dimPct}%</span>
              </div>
              <input
                type="range"
                min={0}
                max={75}
                step={1}
                value={dimPct}
                aria-label="夜间调暗"
                onChange={(e) => setDimLevel(Number(e.currentTarget.value) / 100)}
                className="ad-range mt-2 w-full"
                style={{ '--fill': `${(dimPct / 75) * 100}%` }}
              />
              <button
                type="button"
                role="switch"
                aria-checked={autoNightDim}
                onClick={() => setAutoNightDim(!autoNightDim)}
                className="mt-2.5 flex w-full items-center justify-between gap-2 border-t border-white/[0.08] pt-2.5 text-left text-[11px] text-white/75 hover:text-white"
              >
                <span>夜间自动护眼 (22:30–07:00)</span>
                <span aria-hidden className={`rounded-full px-2 py-0.5 ${autoNightDim ? 'bg-emerald-400/15 text-emerald-200' : 'bg-white/[0.08] text-white/50'}`}>
                  {autoNightDim ? '开' : '关'}
                </span>
              </button>
              <button
                type="button"
                aria-label={`硬件监控：${badgeOption.label}`}
                onClick={() => setSystemBadgeMode(badgeOption.next)}
                className="mt-2.5 flex w-full items-center justify-between gap-2 border-t border-white/[0.08] pt-2.5 text-left text-[11px] text-white/75 hover:text-white"
              >
                <span>硬件监控</span>
                <span aria-live="polite" className={`rounded-full px-2 py-0.5 transition-colors ${systemBadgeMode === 'hidden' ? 'bg-white/[0.08] text-white/50' : 'bg-emerald-400/15 text-emerald-200'}`}>
                  {badgeOption.label}
                </span>
              </button>
              <button
                type="button"
                aria-label={`Agent 提醒：${aiAlertOption.label}`}
                onClick={() => setAiAlertMode(aiAlertOption.next)}
                className="mt-2.5 flex w-full items-center justify-between gap-2 border-t border-white/[0.08] pt-2.5 text-left text-[11px] text-white/75 hover:text-white"
              >
                <span className="flex items-center gap-1.5">
                  {aiAlertMode === 'island' ? (
                    <BellOff aria-hidden className="h-3.5 w-3.5 text-white/45" strokeWidth={1.8} />
                  ) : (
                    <Bell aria-hidden className="h-3.5 w-3.5 text-emerald-300/85" strokeWidth={1.8} />
                  )}
                  <span>Agent 提醒</span>
                </span>
                <span
                  aria-live="polite"
                  className={`rounded-full px-2 py-0.5 transition-colors ${
                    aiAlertMode === 'island'
                      ? 'bg-white/[0.08] text-white/55'
                      : 'bg-emerald-400/15 text-emerald-200'
                  }`}
                >
                  {aiAlertOption.label}
                </span>
              </button>
              {onOpenDaily && (
                <button
                  type="button"
                  aria-label="打开今日足迹"
                  onClick={() => { collapse(); onOpenDaily(); }}
                  className="mt-2.5 flex w-full items-center justify-between gap-2 border-t border-white/[0.08] pt-2.5 text-left text-[11px] text-white/75 hover:text-white"
                >
                  <span>今日足迹</span>
                  <span className="px-2 tabular-nums text-white/50">{daily && hasDailyActivity(daily) ? `${daily.songsPlayed} 首 · ${daily.aiCompleted} AI` : '查看'}</span>
                </button>
              )}
              <div className="mt-2.5 border-t border-white/[0.08] pt-2.5">
                <div className="mb-1.5 text-[10.5px] tracking-[0.14em] text-white/45">屏幕方向</div>
                <div className="grid grid-cols-3 gap-1 rounded-full bg-white/[0.04] p-1">
                  {ORIENTATION_OPTIONS.map((opt) => (
                    <button
                      key={opt.mode}
                      type="button"
                      onClick={() => applyOrientation(opt.mode)}
                      aria-pressed={orientation === opt.mode}
                      className={`h-7 rounded-full text-[11px] font-medium transition-colors ${
                        orientation === opt.mode
                          ? 'bg-white/[0.16] text-white'
                          : 'text-white/50 hover:text-white/80'
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          )}

          {ecoOpen && (
            <div id="quickbar-eco" className="ad-rise ad-obsidian absolute bottom-[calc(100%+8px)] right-0 w-[276px] rounded-[22px] p-3.5">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-[13px] font-medium text-white/90">副屏省电模式</h2>
                <span role="status" className={`rounded-full px-2 py-1 text-[11px] ${
                  !ecoMode ? 'bg-white/[0.06] text-white/55' : ecoApplied
                    ? 'bg-emerald-400/15 text-emerald-200' : 'bg-amber-400/10 text-amber-200'
                }`}>
                  {!ecoMode ? '已关闭' : ecoApplied ? '已生效' : '待接入平板'}
                </span>
              </div>
              <div className="mt-2 grid gap-0.5" role="group" aria-label="省电项目">
                {ECO_ROWS.map(({ key, label, hint }) => (
                  <button
                    key={key}
                    type="button"
                    role="switch"
                    aria-checked={resolvedOptions[key]}
                    aria-label={label}
                    aria-describedby={`eco-hint-${key}`}
                    onClick={() => sendCommand({
                      type: 'tablet_eco_options', ecoOptions: { ...resolvedOptions, [key]: !resolvedOptions[key] },
                    })}
                    className="flex w-full items-center justify-between gap-2 rounded-xl px-2 py-1.5 text-left hover:bg-white/[0.06] focus-visible:outline focus-visible:outline-emerald-300"
                  >
                    <span className="leading-tight">
                      <span className="block text-[12px] text-white/85">{label}</span>
                      <span id={`eco-hint-${key}`} className="block text-[10px] text-white/50">{hint}</span>
                    </span>
                    <span aria-hidden="true" className={`relative h-4 w-7 shrink-0 rounded-full transition-colors ${
                      resolvedOptions[key] ? 'bg-emerald-400/40 shadow-[0_0_8px_rgba(52,211,153,0.24)]' : 'bg-white/[0.12]'
                    }`}>
                      <span className={`absolute left-0.5 top-0.5 h-3 w-3 rounded-full transition-transform ${
                        resolvedOptions[key] ? 'translate-x-3 bg-emerald-200' : 'bg-white/45'
                      }`} />
                    </span>
                  </button>
                ))}
              </div>
              <p className="mt-2 px-2 text-[11px] text-white/50">轻量渲染随省电模式自动开启</p>
              <button
                type="button"
                onClick={() => sendCommand({ type: 'tablet_eco_mode', enabled: !ecoMode })}
                className="mt-3 h-10 w-full rounded-full bg-emerald-400/15 text-[12px] font-medium text-emerald-100 transition-colors hover:bg-emerald-400/25"
              >
                {ecoMode ? '恢复平板正常模式' : '开启副屏省电'}
              </button>
            </div>
          )}

          <div className="ad-glass ad-quickbar flex max-w-[calc(100vw-20px)] touch-none items-center gap-1 rounded-full p-1.5 portrait:gap-0.5 portrait:p-1" {...swipeHandlers}>
            {/* Connection dot */}
            <div className="ad-quickbar-connection flex h-11 items-center gap-2 pl-3 pr-2 portrait:h-10 portrait:pl-2.5 portrait:pr-1.5" title={statusLabel} aria-label={statusLabel}>
              <span className="relative flex h-2 w-2">
                {!connected && <span className="ad-halo absolute inset-0 rounded-full" style={{ background: statusColor }} />}
                <span className="relative h-2 w-2 rounded-full" style={{ background: statusColor, boxShadow: `0 0 8px ${statusColor}` }} />
              </span>
              {usbConnected && connected && <Usb className="h-3.5 w-3.5 text-white/40" strokeWidth={1.8} />}
            </div>

            <span className="ad-quickbar-divider mx-1 h-5 w-px bg-white/[0.08] portrait:mx-0.5" />

            {/* Segmented view switch */}
            <div className="ad-quickbar-views relative flex rounded-full bg-white/[0.035] p-[3px]">
              <span
                aria-hidden
                className="absolute bottom-[3px] top-[3px] w-[64px] rounded-full bg-white/[0.12] shadow-[inset_0_1px_0_rgba(255,255,255,0.12)] transition-transform duration-[600ms] ease-[cubic-bezier(0.22,1,0.36,1)] portrait:w-[54px]"
                style={{ transform: `translate3d(${Math.max(0, activeIndex) * 100}%,0,0)` }}
              />
              {VIEW_OPTIONS.map(({ mode, label, Icon }) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => setViewMode(mode)}
                  aria-pressed={viewMode === mode}
                  className={`relative z-10 flex h-[38px] w-[64px] shrink-0 items-center justify-center gap-1.5 rounded-full text-[13px] transition-colors duration-300 portrait:h-[36px] portrait:w-[54px] portrait:gap-1 portrait:text-[12px] ${
                    viewMode === mode ? 'text-white' : 'text-white/45 hover:text-white/75'
                  }`}
                >
                  <Icon className="h-[14px] w-[14px] portrait:h-[13px] portrait:w-[13px]" strokeWidth={1.8} />
                  {label}
                </button>
              ))}
            </div>

            <span className="ad-quickbar-divider mx-1 h-5 w-px bg-white/[0.08] portrait:mx-0.5" />

            <button
              type="button"
              aria-label="番茄钟倒计时"
              onClick={() => {
                setPomoOpen((v) => !v);
                setDimOpen(false);
                setDemoOpen(false);
                setEcoOpen(false);
              }}
              className={iconBtn(pomoOpen || pomodoro.status !== 'idle')}
            >
              <Timer className="h-[17px] w-[17px]" strokeWidth={1.7} />
            </button>
            <button
              type="button"
              aria-label="夜间调暗"
              onClick={() => {
                setDimOpen((v) => !v);
                setDemoOpen(false);
                setPomoOpen(false);
                setEcoOpen(false);
              }}
              className={iconBtn(dimOpen || dimLevel > 0 || autoNightDim)}
            >
              <Moon className="h-[17px] w-[17px]" strokeWidth={1.7} />
            </button>
            <button
              type="button"
              aria-label="省电模式"
              title="省电模式"
              aria-expanded={ecoOpen}
              aria-controls={ecoOpen ? 'quickbar-eco' : undefined}
              onClick={() => {
                setEcoOpen((v) => !v);
                setDimOpen(false);
                setPomoOpen(false);
                setDemoOpen(false);
              }}
              className={iconBtn(ecoOpen || ecoMode)}
            >
              <Leaf className="h-[17px] w-[17px]" strokeWidth={1.7} />
            </button>
            {canFullscreen && (
              <button
                type="button"
                aria-label={isFullscreen ? '退出全屏' : '全屏'}
                onClick={toggleFullscreen}
                className={iconBtn(false)}
              >
                {isFullscreen ? (
                  <Minimize2 className="h-[16px] w-[16px]" strokeWidth={1.7} />
                ) : (
                  <Maximize2 className="h-[16px] w-[16px]" strokeWidth={1.7} />
                )}
              </button>
            )}
            <button
              type="button"
              aria-label="演示"
              onClick={() => {
                setDemoOpen((v) => !v);
                setDimOpen(false);
                setPomoOpen(false);
                setEcoOpen(false);
              }}
              className={`ad-quickbar-demo flex h-11 shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-full px-3.5 transition-all duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] active:scale-90 ${
                demoOpen || demoMode ? 'bg-white/[0.1] text-white/90' : 'text-white/50 hover:bg-white/[0.05] hover:text-white/85'
              }`}
            >
              <FlaskConical className="h-[15px] w-[15px] shrink-0" strokeWidth={1.7} />
              <span className="ad-quickbar-demo-label whitespace-nowrap text-[12.5px]">演示</span>
              {demoMode && <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#f5b862]" />}
            </button>
            <button
              type="button"
              aria-label="纯净专注模式"
              title="纯净专注"
              onClick={() => {
                collapse();
                setPureFocus(true);
              }}
              className={iconBtn(false)}
            >
              <EyeOff className="h-[17px] w-[17px]" strokeWidth={1.7} />
            </button>
            <button
              type="button"
              aria-label="收起快捷栏"
              title="收起快捷栏"
              onClick={collapse}
              className="flex h-9 w-8 shrink-0 items-center justify-center rounded-full text-white/40 hover:bg-white/[0.05] hover:text-white/85"
            >
              <ChevronDown aria-hidden className="h-4 w-4" strokeWidth={1.7} />
            </button>
          </div>
        </div>
      )}
    </>
  );
}
