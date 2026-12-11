import { useCallback, useEffect, useRef, useState } from 'react';
import { useAirDesk } from './hooks/useAirDesk';
import { useAiNotifications } from './hooks/useAiNotifications';
import { usePomodoro } from './hooks/usePomodoro';
import FluidAmbient from './components/FluidAmbient';
import DynamicIsland from './components/DynamicIsland';
import ClockView from './components/ClockView';
import FocusView from './components/FocusView';
import DailyFootprintCard from './components/DailyFootprintCard';
import MusicLyricsView from './components/MusicLyricsView';
import SystemBadge from './components/SystemBadge';
import QuickBar from './components/QuickBar';

const IS_STATIC_DEMO = import.meta.env.VITE_STATIC_DEMO === '1';
const IPAD_SAFARI_HINT = '提示：iPad 建议点击 Safari 分享 →「添加到主屏幕」全屏常驻，并将系统自动锁定设为「永不」';
const IPAD_HINT_DISMISSED_KEY = 'airdesk:ipadSafariHintDismissed';
const LINGER_PLAYING_MS = 20000;
const LINGER_EMPTY_MS = 10000;
const FOCUS_EXCLUSION = 'button, input, a, select, textarea, [contenteditable], [data-cover-gesture], [role="dialog"]';
const isBackground = (target: EventTarget) => target instanceof Element && !target.closest(FOCUS_EXCLUSION);
const isNativeShell = (): boolean => {
  try {
    return typeof window !== 'undefined' && Boolean(window.AirDeskNative?.isNativeApp?.());
  } catch {
    return false;
  }
};

/** Auto-mode resolver: stay in music view while playing, and renew linger whenever the track changes so skips never flash ClockView. */
function useAutoMusic(isAvailable: boolean, isPlaying: boolean, trackKey: string): boolean {
  const playing = isAvailable && isPlaying;
  const [lingering, setLingering] = useState(playing);
  const wasActiveRef = useRef(playing);
  if (playing) wasActiveRef.current = true;

  useEffect(() => {
    if (playing) {
      setLingering(true);
      return;
    }
    if (!wasActiveRef.current) return;
    setLingering(true);
    const delay = isAvailable ? LINGER_PLAYING_MS : LINGER_EMPTY_MS;
    const id = window.setTimeout(() => {
      wasActiveRef.current = false;
      setLingering(false);
    }, delay);
    return () => window.clearTimeout(id);
  }, [playing, isAvailable, trackKey]);

  return playing || lingering;
}

function LanPinOverlay({ submitLanPin, error, showIpadSafariHint = false }: {
  submitLanPin: (pin: string) => Promise<boolean>;
  error: string | null;
  showIpadSafariHint?: boolean;
}) {
  const [pin, setPin] = useState('');
  const [submitting, setSubmitting] = useState(false);

  return (
    <div className="fixed inset-0 z-[70] grid place-items-center bg-black/60 p-4 backdrop-blur-sm">
      <form
        role="dialog"
        aria-modal="true"
        aria-labelledby="lan-pin-label"
        className="ad-obsidian w-full max-w-[340px] rounded-[24px] !bg-[#0b0d13]/96 p-6"
        onSubmit={async (e) => {
          e.preventDefault();
          if (submitting || pin.length !== 4) return;
          setSubmitting(true);
          if (!(await submitLanPin(pin))) setSubmitting(false);
        }}
      >
        <label id="lan-pin-label" htmlFor="lan-pin" className="text-sm text-white/85">
          请查看电脑顶部菜单栏 / 托盘中的 4 位配对码
        </label>
        <input
          autoFocus
          id="lan-pin"
          type="password"
          inputMode="numeric"
          autoComplete="off"
          aria-invalid={Boolean(error)}
          aria-describedby={error ? 'lan-pin-error' : undefined}
          maxLength={4}
          value={pin}
          onChange={(e) => setPin(e.currentTarget.value.replace(/\D/g, ''))}
          className="mt-4 w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-center font-mono text-lg tracking-[0.28em] focus:border-white/35 focus:outline-none"
        />
        {error && <p id="lan-pin-error" role="alert" className="mt-2 text-xs text-rose-200/85">{error}</p>}
        <button type="submit" disabled={submitting || pin.length !== 4} className="mt-4 w-full rounded-full bg-white/10 py-2 text-sm text-white/90 hover:bg-white/15 disabled:opacity-40">
          {submitting ? '正在验证…' : '连接'}
        </button>
        {showIpadSafariHint && (
          <p className="mt-4 border-t border-white/[0.08] pt-3 text-[11.5px] leading-relaxed text-white/45">
            {IPAD_SAFARI_HINT}
          </p>
        )}
      </form>
    </div>
  );
}

export default function App() {
  const {
    snapshot,
    hydrated,
    connected,
    livePositionMs,
    viewMode,
    setViewMode,
    dimLevel,
    setDimLevel,
    effectiveDimLevel,
    autoNightDim,
    setAutoNightDim,
    pureFocus,
    setPureFocus,
    systemBadgeMode,
    setSystemBadgeMode,
    lanAuthRequired,
    lanAuthError,
    submitLanPin,
    postControl,
    showTranslation,
    setShowTranslation,
    lyricOffsetMs,
    setLyricOffsetMs,
    lyricRhythm,
    setLyricRhythm,
    isFullscreen,
    canFullscreen,
    toggleFullscreen,
    isAppleMobile,
    isStandalonePwa,
    sendCommand,
  } = useAirDesk();
  const reportFocus = useCallback((minutes: number) => sendCommand({ type: 'pomodoro_completed', minutes }), [sendCommand]);
  const pomodoro = usePomodoro(reportFocus);
  // `?focusPreview=sea|eclipse` deep-links straight to the Focus page (visual review / tablet bookmark).
  useEffect(() => {
    if (new URLSearchParams(window.location.search).has('focusPreview')) setViewMode('focus');
  }, [setViewMode]);
  const { aiAlertMode, setAiAlertMode } = useAiNotifications({
    tasks: snapshot.ai.tasks,
    hydrated,
    connected,
  });
  const [dailyOpen, setDailyOpen] = useState(false);
  const showDaily = dailyOpen && Boolean(snapshot.daily) && !pureFocus && !lanAuthRequired;
  const openDaily = () => setDailyOpen(true);
  const closeDaily = useCallback(() => setDailyOpen(false), []);
  useEffect(() => {
    if (pureFocus || lanAuthRequired) setDailyOpen(false);
  }, [pureFocus, lanAuthRequired]);
  const [dockOpen, setDockOpen] = useState(false);
  useEffect(() => {
    const onNotificationTap = () => {
      setDockOpen(false);
      setDailyOpen(false);
    };
    window.addEventListener('airdesk:notification-tap', onNotificationTap);
    return () => window.removeEventListener('airdesk:notification-tap', onNotificationTap);
  }, []);
  const [offlineDebounced, setOfflineDebounced] = useState(false);
  const offlineLong = !connected && !lanAuthRequired && offlineDebounced;
  useEffect(() => {
    if (connected || lanAuthRequired) {
      setOfflineDebounced(false);
      return;
    }
    const timer = window.setTimeout(() => setOfflineDebounced(true), 5000);
    return () => window.clearTimeout(timer);
  }, [connected, lanAuthRequired]);
  const [focusToast, setFocusToast] = useState(false);
  const [showDemoHint, setShowDemoHint] = useState(IS_STATIC_DEMO);
  const [ipadHintDismissed, setIpadHintDismissed] = useState(() => {
    try {
      return localStorage.getItem(IPAD_HINT_DISMISSED_KEY) === '1';
    } catch {
      return false;
    }
  });
  const dismissIpadHint = useCallback(() => {
    setIpadHintDismissed(true);
    try {
      localStorage.setItem(IPAD_HINT_DISMISSED_KEY, '1');
    } catch {
      // Storage is optional.
    }
  }, []);
  const showIpadSafariHint = isAppleMobile && !isStandalonePwa && !isNativeShell();
  const touchStart = useRef<{ id: number; x: number; y: number } | null>(null);
  const lastTap = useRef<{ x: number; y: number; time: number } | null>(null);

  const enterFocus = (enabled: boolean) => {
    setPureFocus(enabled);
    setFocusToast(enabled);
  };

  useEffect(() => {
    if (pureFocus) return;
    touchStart.current = null;
    lastTap.current = null;
  }, [pureFocus]);

  useEffect(() => {
    if (!pureFocus || !focusToast) return;
    const id = window.setTimeout(() => setFocusToast(false), 2500);
    return () => window.clearTimeout(id);
  }, [pureFocus, focusToast]);

  const { media, ai, system, meta } = snapshot;
  const ecoMode = Boolean(meta.tabletEcoMode);
  const mediaTrackKey = `${media.title}|${media.artist}|${media.durationMs}`;
  const autoMusic = useAutoMusic(media.isAvailable, media.isPlaying, mediaTrackKey);

  const showFocus = viewMode === 'focus';
  const showMusic = !showFocus && (viewMode === 'music' || (viewMode === 'auto' && autoMusic && !offlineLong));
  const showClock = !showFocus && !showMusic;
  const vramTotal = system.vramTotalGb ?? 0;
  const vramHighLoad = !system.gpuUnifiedMemory && vramTotal > 0 && (system.vramUsedGb ?? 0) / vramTotal >= 0.85;
  const highLoad = (system.gpuTempC ?? 0) >= 72 || system.cpuPercent >= 80 || vramHighLoad;
  const showSystemBadge = !pureFocus && (systemBadgeMode === 'always' || (systemBadgeMode === 'auto' && highLoad));
  const active = ai.activeTask;
  const attention = active && active.needsAttention && active.status !== 'idle' ? active.status : null;

  const layer = (visible: boolean) =>
    ({
      opacity: visible ? 1 : 0,
      transform: visible ? 'scale(1) translate3d(0,0,0)' : 'scale(0.965) translate3d(0,0,0)',
      filter: visible ? 'blur(0px)' : 'blur(10px)',
      pointerEvents: visible ? 'auto' : 'none',
      transition:
        'opacity 1100ms cubic-bezier(0.22,1,0.36,1), transform 1300ms cubic-bezier(0.22,1,0.36,1), filter 1100ms cubic-bezier(0.22,1,0.36,1)',
    }) as const;

  return (
    <main
      className="relative h-dvh w-screen overflow-hidden bg-[#07080b] text-white"
      onDoubleClick={(e) => {
        if (pureFocus && isBackground(e.target)) enterFocus(false);
      }}
      onPointerDown={(e) => {
        if (!pureFocus || e.pointerType !== 'touch' || !e.isPrimary) return;
        if (!isBackground(e.target)) {
          touchStart.current = null;
          lastTap.current = null;
          return;
        }
        touchStart.current = { id: e.pointerId, x: e.clientX, y: e.clientY };
      }}
      onPointerMove={(e) => {
        const start = touchStart.current;
        if (start?.id === e.pointerId && Math.hypot(e.clientX - start.x, e.clientY - start.y) >= 12) {
          touchStart.current = null;
          lastTap.current = null;
        }
      }}
      onPointerCancel={() => {
        touchStart.current = null;
        lastTap.current = null;
      }}
      onPointerUp={(e) => {
        const start = touchStart.current;
        if (!pureFocus || start?.id !== e.pointerId) return;
        touchStart.current = null;
        if (!isBackground(e.target) || Math.hypot(e.clientX - start.x, e.clientY - start.y) >= 12) {
          lastTap.current = null;
          return;
        }
        const last = lastTap.current;
        if (last && e.timeStamp - last.time <= 300 && Math.hypot(e.clientX - last.x, e.clientY - last.y) < 32) {
          enterFocus(false);
        } else {
          lastTap.current = { x: e.clientX, y: e.clientY, time: e.timeStamp };
        }
      }}
    >
      <div className="contents" inert={lanAuthRequired || showDaily}>
        <FluidAmbient coverDataUrl={media.coverDataUrl} useCover={showMusic && media.isAvailable} attention={pureFocus ? null : attention} ecoMode={ecoMode} />

        {/* Views — crossfade + scale (hold blank dark canvas until first snapshot arrives to prevent reload clock flash) */}
        <section className="absolute inset-0 z-10" style={layer(hydrated && showClock)} inert={!hydrated || !showClock || dockOpen} aria-hidden={!hydrated || !showClock}>
          <ClockView
            media={media}
            weather={snapshot.weather}
            showNowPlaying={!pureFocus && viewMode === 'clock' && media.isAvailable && media.isPlaying}
            onOpenMusic={() => setViewMode('music')}
            daily={snapshot.daily}
            onOpenDaily={pureFocus ? undefined : openDaily}
          />
        </section>
        <section className="absolute inset-0 z-10" style={layer(hydrated && showMusic)} inert={!hydrated || !showMusic || dockOpen} aria-hidden={!hydrated || !showMusic}>
          <MusicLyricsView
            media={media}
            weather={snapshot.weather}
            livePositionMs={livePositionMs}
            visible={hydrated && showMusic}
            offline={offlineLong}
            postControl={postControl}
            pureFocus={pureFocus}
            showTranslation={showTranslation}
            setShowTranslation={setShowTranslation}
            lyricOffsetMs={lyricOffsetMs}
            setLyricOffsetMs={setLyricOffsetMs}
            lyricRhythm={lyricRhythm}
            setLyricRhythm={setLyricRhythm}
            hostPlatform={meta.hostPlatform}
            sendCommand={sendCommand}
          />
        </section>

        <section className="absolute inset-0 z-10" style={layer(hydrated && showFocus)} inert={!hydrated || !showFocus || dockOpen} aria-hidden={!hydrated || !showFocus}>
          <FocusView
            pomodoro={pomodoro}
            media={media}
            visible={hydrated && showFocus}
            ecoMode={ecoMode}
            pureFocus={pureFocus}
            onOpenMusic={() => setViewMode('music')}
          />
        </section>

        {!pureFocus && (
          <div inert={dockOpen}>
            <DynamicIsland
              activeTask={active}
              tasks={ai.tasks}
              connected={connected}
              pomodoro={pomodoro}
              suppressStandalonePomo={showFocus && pomodoro.status !== 'finished'}
              aiAlertMode={aiAlertMode}
              sendCommand={sendCommand}
            />
          </div>
        )}

        <QuickBar
          viewMode={viewMode}
          setViewMode={setViewMode}
          dimLevel={dimLevel}
          setDimLevel={setDimLevel}
          isFullscreen={isFullscreen}
          canFullscreen={canFullscreen}
          toggleFullscreen={toggleFullscreen}
          connected={connected}
          usbConnected={meta.usbConnected}
          ecoMode={ecoMode}
          ecoApplied={Boolean(meta.tabletEcoApplied)}
          ecoOptions={meta.tabletEcoOptions}
          demoMode={Boolean(meta.demoMode)}
          pomodoro={pomodoro}
          dockOpen={dockOpen}
          onDockOpenChange={setDockOpen}
          pureFocus={pureFocus}
          setPureFocus={enterFocus}
          autoNightDim={autoNightDim}
          setAutoNightDim={setAutoNightDim}
          systemBadgeMode={systemBadgeMode}
          setSystemBadgeMode={setSystemBadgeMode}
          aiAlertMode={aiAlertMode}
          setAiAlertMode={setAiAlertMode}
          daily={snapshot.daily}
          onOpenDaily={openDaily}
          sendCommand={sendCommand}
        />

        {IS_STATIC_DEMO && showDemoHint && !pureFocus && !dockOpen && (
          <div className="pointer-events-none fixed bottom-16 left-5 z-30 flex items-center gap-2 rounded-full border border-white/12 bg-[#0b0d13]/85 px-3.5 py-1.5 text-[11px] text-white/75 shadow-lg backdrop-blur-md">
            <span className="h-1.5 w-1.5 rounded-full bg-[#5fd4a1]" />
            <span>原版成品前端在线体验 · 点切歌/滑封面看 400 粒子 · 底栏「演示」切 AI 状态</span>
            <button
              type="button"
              aria-label="关闭提示"
              onClick={() => setShowDemoHint(false)}
              className="pointer-events-auto ml-1 text-white/45 transition hover:text-white"
            >
              ×
            </button>
          </div>
        )}

        {!IS_STATIC_DEMO && showIpadSafariHint && !ipadHintDismissed && !pureFocus && !dockOpen && !lanAuthRequired && (
          <div className="pointer-events-none fixed bottom-16 left-5 z-30 flex max-w-[calc(100vw-2.5rem)] items-center gap-2 rounded-full border border-white/12 bg-[#0b0d13]/85 px-3.5 py-1.5 text-[11px] text-white/75 shadow-lg backdrop-blur-md">
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#7dd3fc]" />
            <span>{IPAD_SAFARI_HINT}</span>
            <button
              type="button"
              aria-label="关闭提示"
              onClick={dismissIpadHint}
              className="pointer-events-auto ml-1 shrink-0 text-white/45 transition hover:text-white"
            >
              ×
            </button>
          </div>
        )}

        {showSystemBadge && <SystemBadge system={system} hiddenByDock={dockOpen} />}

        {pureFocus && focusToast && (
          <div className="pointer-events-none fixed inset-x-0 bottom-[4.5rem] z-30 flex justify-center px-4">
            <div role="status" className="ad-glass ad-focus-toast rounded-full px-4 py-2 text-center text-xs text-white/75">
              已进入纯净专注 · 双击空白处或底边上滑退出
            </div>
          </div>
        )}

      </div>
      {showDaily && snapshot.daily && <DailyFootprintCard daily={snapshot.daily} onClose={closeDaily} />}
      {lanAuthRequired && (
        <LanPinOverlay submitLanPin={submitLanPin} error={lanAuthError} showIpadSafariHint={showIpadSafariHint} />
      )}

      {/* Night-dim veil */}
      <div
        aria-hidden
        className="pointer-events-none fixed inset-0 z-[60] bg-black transition-opacity duration-[800ms] ease-[cubic-bezier(0.22,1,0.36,1)]"
        style={{ opacity: effectiveDimLevel }}
      />
    </main>
  );
}
