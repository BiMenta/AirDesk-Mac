import type { CSSProperties, PointerEvent } from 'react';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  AudioLines,
  Check,
  Headphones,
  Heart,
  Languages,
  Lock,
  Minus,
  Monitor,
  Pause,
  Play,
  Plus,
  SkipBack,
  SkipForward,
  SlidersHorizontal,
  Speaker,
  Volume1,
  Volume2,
  VolumeX,
} from 'lucide-react';
import type { AirDeskCommand, AudioOutputDevice, LyricLine, MediaState, WeatherState } from '../types/airdesk';
import { DEFAULT_LYRIC_OFFSET_MS } from '../hooks/useAirDesk';
import CoverStage, { type CoverStageProps } from './CoverStage';

declare module 'react' {
  interface CSSProperties {
    '--fill'?: string;
    '--marquee-shift'?: string;
  }
}

interface MusicLyricsViewProps {
  pureFocus?: boolean;
  visible?: boolean;
  offline?: boolean;
  postControl: (cmd: AirDeskCommand, signal?: AbortSignal) => Promise<Response>;
  media: MediaState;
  weather?: WeatherState | null;
  livePositionMs: number;
  showTranslation: boolean;
  setShowTranslation: (show: boolean) => void;
  lyricOffsetMs: number;
  setLyricOffsetMs: (ms: number) => void;
  lyricRhythm: boolean;
  setLyricRhythm: (enabled: boolean) => void;
  hostPlatform?: string;
  sendCommand: (cmd: AirDeskCommand) => void;
}

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function friendlySourceName(raw: string): string {
  const trimmed = raw.trim();
  const lower = trimmed.toLowerCase();
  if (!trimmed || lower === 'auto') return '自动跟随';
  const stripped = lower.replace(/\.(exe|app)$/i, '');
  if (lower.includes('cloudmusic') || lower.includes('com.netease.163music') || lower.includes('neteasemusic')) {
    return '网易云音乐';
  }
  if (lower.includes('qqmusic') || lower.includes('com.tencent.qqmusicmac')) return 'QQ 音乐';
  if (lower.includes('kugou')) return '酷狗音乐';
  if (lower.includes('spotify') || lower.includes('com.spotify.client')) return 'Spotify';
  if (lower.includes('applemusic') || lower.includes('com.apple.music') || stripped === 'music') {
    return 'Apple Music';
  }
  if (lower.includes('com.apple.safari') || lower.includes('safari')) return 'Safari';
  if (
    lower.includes('msedge') ||
    lower.includes('com.microsoft.edgemac') ||
    stripped === 'microsoft edge' ||
    stripped === 'edge'
  ) {
    return 'Edge';
  }
  if (lower.includes('chrome') || lower.includes('com.google.chrome')) return 'Chrome';
  if (lower.includes('company.thebrowser.browser') || stripped === 'arc') return 'Arc';
  if (lower.includes('firefox') || lower.includes('org.mozilla.firefox')) return 'Firefox';
  if (lower.includes('com.colliderli.iina') || stripped === 'iina') return 'IINA';
  if (lower.includes('org.videolan.vlc') || stripped === 'vlc') return 'VLC';
  return trimmed.replace(/\.(exe|app)$/i, '').slice(0, 16);
}

function fmt(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function formatOffsetLabel(ms: number): string {
  const sec = ms / 1000;
  if (Math.abs(ms) < 50) return '0.0s';
  const sign = sec > 0 ? '+' : '';
  return `${sign}${sec.toFixed(sec % 0.5 === 0 ? 1 : 2)}s`;
}

function findActiveIndex(lines: LyricLine[], pos: number): number {
  let lo = 0;
  let hi = lines.length - 1;
  let ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (lines[mid].timeMs <= pos) {
      ans = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return ans;
}

/** Ultra-compact 2-line top-left clock (~72px wide) — never collides with Dynamic Island. */
function CornerClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(id);
  }, []);
  const hh = String(now.getHours()).padStart(2, '0');
  const mm = String(now.getMinutes()).padStart(2, '0');
  const dateStr = `${now.getMonth() + 1}/${now.getDate()} ${WEEKDAYS[now.getDay()]}`;

  return (
    <div className="pointer-events-none absolute left-5 top-4 z-20 flex flex-col">
      <div className="flex items-baseline font-light tabular-nums tracking-[-0.02em] text-white/88 text-[25px] leading-none">
        <span>{hh}</span>
        <span className="ad-colon mx-[1.5px] -translate-y-[1.5px] text-white/45">:</span>
        <span>{mm}</span>
      </div>
      <span className="mt-1 text-[11px] font-normal tracking-[0.06em] text-white/38">{dateStr}</span>
    </div>
  );
}

function WhisperWave({ playing }: { playing: boolean }) {
  const delays = ['0s', '0.28s', '0.14s', '0.42s'];
  const heights = ['60%', '100%', '78%', '46%'];
  return (
    <span className="inline-flex h-3 items-end gap-[2.5px] opacity-65" aria-hidden>
      {delays.map((delay, i) => (
        <span
          key={i}
          className={`w-[2px] rounded-full bg-white/75 transition-all duration-500 ${playing ? 'ad-eq' : ''}`}
          style={{
            height: playing ? heights[i] : '2px',
            animationDelay: delay,
            animationDuration: `${1.15 + i * 0.14}s`,
          }}
        />
      ))}
    </span>
  );
}

const COVER_TAP_MS = 260;
type CoverFeedback = 'heart' | 'play' | 'pause' | '上一首' | '下一首';

function GestureCover({ trackKey, src, playing, visible, onTintChange, sendCommand, onLike }: CoverStageProps & {
  sendCommand: (command: AirDeskCommand) => void;
  onLike: () => Promise<void>;
  visible: boolean;
}) {
  const press = useRef<{ id: number; x: number; y: number; moved: boolean } | null>(null);
  const pendingTap = useRef<{ time: number; timer: number } | null>(null);
  const feedbackTimer = useRef<number | undefined>(undefined);
  const [dragging, setDragging] = useState(false);
  const [offset, setOffset] = useState(0);
  const [feedback, setFeedback] = useState<{ kind: CoverFeedback; revision: number } | null>(null);

  useEffect(() => () => {
    window.clearTimeout(pendingTap.current?.timer);
    window.clearTimeout(feedbackTimer.current);
  }, []);

  useEffect(() => {
    // A deferred tap belongs to the track/view where it started.
    window.clearTimeout(pendingTap.current?.timer);
    pendingTap.current = null;
  }, [trackKey, visible]);

  const showFeedback = (kind: CoverFeedback) => {
    window.clearTimeout(feedbackTimer.current);
    setFeedback((prev) => ({ kind, revision: (prev?.revision ?? 0) + 1 }));
    feedbackTimer.current = window.setTimeout(() => setFeedback(null), 850);
  };

  const clearTap = () => {
    window.clearTimeout(pendingTap.current?.timer);
    pendingTap.current = null;
  };

  const togglePlayback = () => {
    sendCommand({ type: 'media_play_pause' });
    showFeedback(playing ? 'pause' : 'play');
  };

  const resetDrag = (e: PointerEvent<HTMLDivElement>) => {
    if (press.current?.id !== e.pointerId) return;
    press.current = null;
    setDragging(false);
    setOffset(0);
  };

  const handleRelease = (e: PointerEvent<HTMLDivElement>) => {
    const start = press.current;
    if (start?.id !== e.pointerId) return;
    resetDrag(e);
    const dx = e.clientX - start.x;
    const dy = e.clientY - start.y;
    if (Math.abs(dx) >= 44 && Math.abs(dx) > Math.abs(dy) * 1.3) {
      clearTap();
      sendCommand({ type: dx < 0 ? 'media_next' : 'media_prev' });
      showFeedback(dx < 0 ? '下一首' : '上一首');
    } else if (!start.moved && Math.hypot(dx, dy) < 12) {
      const now = performance.now();
      if (pendingTap.current && now - pendingTap.current.time <= COVER_TAP_MS) {
        clearTap();
        void onLike();
        showFeedback('heart');
      } else {
        pendingTap.current = {
          time: now,
          timer: window.setTimeout(() => {
            pendingTap.current = null;
            togglePlayback();
          }, COVER_TAP_MS),
        };
      }
    }
  };

  const Icon = feedback?.kind === 'heart' ? Heart : feedback?.kind === 'play' ? Play : feedback?.kind === 'pause' ? Pause : null;

  return (
    <div
      data-cover-gesture="true"
      className="relative select-none"
      style={{ touchAction: 'none' }}
      onPointerDown={(e) => {
        if (!e.isPrimary || e.button !== 0) return;
        if (e.clientX < 24 || e.clientX > window.innerWidth - 24) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        press.current = { id: e.pointerId, x: e.clientX, y: e.clientY, moved: false };
        setDragging(true);
      }}
      onPointerMove={(e) => {
        const start = press.current;
        if (start?.id !== e.pointerId) return;
        const dx = e.clientX - start.x;
        const dy = e.clientY - start.y;
        if (Math.hypot(dx, dy) >= 12) start.moved = true;
        setOffset(Math.abs(dx) > Math.abs(dy) ? Math.max(-26, Math.min(26, dx)) : 0);
      }}
      onPointerUp={handleRelease}
      onPointerCancel={resetDrag}
      onLostPointerCapture={resetDrag}
    >
      <div
        style={{ transform: `translateX(${offset}px)` }}
        className={dragging ? undefined : 'transition-transform duration-300 ease-[cubic-bezier(0.2,1.4,0.4,1)] motion-reduce:transition-none'}
      >
        <CoverStage trackKey={trackKey} src={src} playing={playing} visible={visible} onTintChange={onTintChange} />
        {feedback && (
          <div key={feedback.revision} aria-hidden className="pointer-events-none absolute inset-0 grid place-items-center">
            <div className="ad-cover-feedback ad-glass grid place-items-center rounded-full px-3.5 py-2 text-sm text-white/80">
              {Icon ? <Icon className={`h-8 w-8 ${feedback.kind === 'heart' ? 'text-rose-200/80' : ''}`} fill="currentColor" strokeWidth={1.4} /> : feedback.kind}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/* ── Volume ─────────────────────────────────────────────── */

const outputIcons = {
  headphones: Headphones,
  display: Monitor,
  speaker: Speaker,
  virtual: Speaker,
} satisfies Record<AudioOutputDevice['kind'], typeof Speaker>;

function VolumeControl({ media, sendCommand }: { media: MediaState; sendCommand: (cmd: AirDeskCommand) => void }) {
  const [open, setOpen] = useState(false);
  const [outputsOpen, setOutputsOpen] = useState(false);
  const [local, setLocal] = useState<number | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const localRef = useRef<number | null>(null);
  const draggingRef = useRef(false);
  const lastSendAtRef = useRef(0);
  const sendTimer = useRef<number | null>(null);
  const releaseTimer = useRef<number | null>(null);
  const closeTimer = useRef<number | null>(null);

  const displayValue = local ?? (media.isMuted ? 0 : media.volume);
  const showMuted = local == null ? media.isMuted : local === 0;
  const outputs = media.audioOutputs ?? [];
  const canSwitchOutput = outputs.length >= 2;
  const activeOutput = outputs.find((dev) => dev.id === media.activeAudioOutputId) ?? outputs.find((dev) => dev.isDefault);
  const OutputIcon = outputIcons[activeOutput?.kind ?? 'speaker'];

  const pauseClose = () => {
    if (closeTimer.current !== null) window.clearTimeout(closeTimer.current);
    closeTimer.current = null;
  };

  const dismiss = () => {
    pauseClose();
    draggingRef.current = false;
    setOpen(false);
    setOutputsOpen(false);
  };

  const armClose = (delay = 4000) => {
    pauseClose();
    if (!draggingRef.current) {
      closeTimer.current = window.setTimeout(dismiss, delay);
    }
  };

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: WindowEventMap['pointerdown']) => {
      if (!rootRef.current?.contains(e.target as Node)) dismiss();
    };
    window.addEventListener('pointerdown', onPointerDown);
    return () => window.removeEventListener('pointerdown', onPointerDown);
  }, [open]);

  useEffect(() => {
    if (!draggingRef.current && localRef.current != null && media.volume === localRef.current) {
      if (releaseTimer.current !== null) window.clearTimeout(releaseTimer.current);
      releaseTimer.current = null;
      localRef.current = null;
      setLocal(null);
    }
  }, [media.volume, media.isMuted]);

  useEffect(
    () => () => {
      if (sendTimer.current !== null) window.clearTimeout(sendTimer.current);
      if (releaseTimer.current !== null) window.clearTimeout(releaseTimer.current);
      if (closeTimer.current !== null) window.clearTimeout(closeTimer.current);
    },
    []
  );

  const beginDrag = () => {
    draggingRef.current = true;
    pauseClose();
    if (releaseTimer.current !== null) window.clearTimeout(releaseTimer.current);
    releaseTimer.current = null;
  };

  const onChange = (v: number) => {
    const clamped = Math.max(0, Math.min(100, Math.round(v)));
    localRef.current = clamped;
    setLocal(clamped);
    if (releaseTimer.current !== null) window.clearTimeout(releaseTimer.current);
    releaseTimer.current = null;
    if (!draggingRef.current) armClose(outputsOpen ? 8000 : 4000);

    // True leading + trailing throttle (40ms): volume changes continuously while dragging, never debounced until release.
    const now = performance.now();
    const wait = 40 - (now - lastSendAtRef.current);
    if (wait <= 0) {
      if (sendTimer.current !== null) {
        window.clearTimeout(sendTimer.current);
        sendTimer.current = null;
      }
      lastSendAtRef.current = now;
      sendCommand({ type: 'media_volume', volume: clamped });
    } else if (sendTimer.current === null) {
      sendTimer.current = window.setTimeout(() => {
        sendTimer.current = null;
        if (localRef.current != null) {
          lastSendAtRef.current = performance.now();
          sendCommand({ type: 'media_volume', volume: localRef.current });
        }
      }, wait);
    }
  };

  const commit = () => {
    draggingRef.current = false;
    if (sendTimer.current !== null) {
      window.clearTimeout(sendTimer.current);
      sendTimer.current = null;
    }
    const latest = localRef.current;
    if (latest != null) {
      sendCommand({ type: 'media_volume', volume: latest });
      if (releaseTimer.current !== null) window.clearTimeout(releaseTimer.current);
      releaseTimer.current = window.setTimeout(() => {
        if (!draggingRef.current) {
          localRef.current = null;
          setLocal(null);
        }
        releaseTimer.current = null;
      }, 900);
    }
    armClose(outputsOpen ? 8000 : 4000);
  };

  const Icon = showMuted || displayValue === 0 ? VolumeX : displayValue < 50 ? Volume1 : Volume2;

  return (
    <div ref={rootRef} className="relative flex shrink-0 items-center">
      <button
        type="button"
        aria-label="音量设置"
        aria-expanded={open}
        onClick={() => {
          if (open) {
            dismiss();
          } else {
            setOpen(true);
            armClose();
          }
        }}
        className={`flex h-12 w-12 items-center justify-center rounded-full transition-colors duration-300 portrait:h-9 portrait:w-9 ${
          open ? 'bg-white/[0.08] text-white/90' : 'text-white/55 hover:text-white/85'
        }`}
      >
        <Icon className="h-[19px] w-[19px]" strokeWidth={1.7} />
      </button>
      {open && (
        <div
          className={`ad-rise ad-obsidian absolute bottom-[calc(100%+10px)] right-0 z-30 flex items-center gap-2 rounded-full !bg-[#0b0d13]/95 px-2.5 py-1.5 ${
            canSwitchOutput ? 'w-[264px] portrait:w-[238px]' : 'w-[216px] portrait:w-[196px]'
          }`}
        >
          <button
            type="button"
            aria-label={media.isMuted ? '取消静音' : '静音'}
            onClick={() => {
              localRef.current = null;
              setLocal(null);
              sendCommand({ type: 'media_mute_toggle' });
              armClose(outputsOpen ? 8000 : 4000);
            }}
            className="grid h-8 w-8 shrink-0 place-items-center rounded-full text-white/65 transition-colors hover:bg-white/10 hover:text-white/90"
          >
            <Icon className="h-4 w-4" strokeWidth={1.7} />
          </button>
          <input
            type="range"
            min={0}
            max={100}
            step={1}
            value={displayValue}
            aria-label="音量"
            onPointerDown={beginDrag}
            onTouchStart={beginDrag}
            onChange={(e) => onChange(Number(e.currentTarget.value))}
            onPointerUp={commit}
            onPointerCancel={commit}
            onTouchEnd={commit}
            className="ad-range h-8 min-w-0 flex-1"
            style={{ '--fill': `${displayValue}%` }}
          />
          <span className="w-7 shrink-0 text-right font-mono text-[11px] tabular-nums text-white/55">
            {showMuted ? '—' : Math.round(displayValue)}
          </span>
          {canSwitchOutput && (
            <button
              type="button"
              aria-label="切换音频输出设备"
              title="切换耳机 / 音箱输出"
              aria-expanded={outputsOpen}
              onClick={() => {
                setOutputsOpen(!outputsOpen);
                armClose(8000);
              }}
              className={`grid h-8 w-8 shrink-0 place-items-center rounded-full transition-colors hover:bg-white/10 hover:text-white/90 ${outputsOpen ? 'bg-white/10 text-white/90' : 'text-white/65'}`}
            >
              <OutputIcon className="h-4 w-4" strokeWidth={1.7} />
            </button>
          )}
          {canSwitchOutput && outputsOpen && (
            <div className="ad-audio-outputs ad-rise ad-obsidian absolute bottom-[calc(100%+8px)] right-0 z-40 w-[236px] max-h-[210px] overflow-y-auto ad-no-scrollbar rounded-[18px] !bg-[#0b0d13]/96 p-1.5">
              <div className="text-[10px] tracking-[0.18em] text-white/35 px-2.5 py-1">输出设备</div>
              {outputs.map((dev) => {
                const DeviceIcon = outputIcons[dev.kind];
                return (
                  <button
                    key={dev.id}
                    type="button"
                    aria-pressed={dev.isDefault}
                    title={dev.name}
                    onClick={() => {
                      sendCommand({ type: 'media_set_audio_output', deviceId: dev.id });
                      setOutputsOpen(false);
                      armClose(4000);
                    }}
                    className={`flex h-9 w-full items-center gap-2 rounded-[12px] px-2.5 text-left text-[12px] transition-colors hover:bg-white/[0.06] hover:text-white ${dev.kind === 'virtual' ? 'text-white/45' : 'text-white/75'}`}
                  >
                    <DeviceIcon className="h-3.5 w-3.5 shrink-0" strokeWidth={1.7} />
                    <span className="min-w-0 flex-1 truncate">{dev.name}</span>
                    {dev.isDefault && <Check className="h-3.5 w-3.5 shrink-0 text-[#93e3bf]" strokeWidth={2.2} />}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/* ── Lyrics (silky pure-GPU luminescence + elastic scroll, zero blur/clip-path jank) ── */

const LYRIC_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
const INTERLUDE_MS = 4500;
const PRELIGHT_MS = 300;   // "吸气预亮": next line inhales just before it enters
const INK_DRY_MS = 600;    // just-finished line settles like drying ink
const WARM_INK = '#fffcf7';
const COOL_INK = '#ced9ea';

/** Map the gap to the next line (ms) into a smooth 0..1 breathing factor. */
function breathT(gapMs: number): number {
  const t = Math.min(1, Math.max(0, (gapMs - 1600) / (7000 - 1600)));
  return t * t * (3 - 2 * t);
}

/** Interlude depth (gap > 4.5s): 0 at 4.5s → 1 at ≥ 12s, eased. */
function restT(gapMs: number): number {
  const t = Math.min(1, Math.max(0, (gapMs - INTERLUDE_MS) / (12000 - INTERLUDE_MS)));
  return t * t * (3 - 2 * t);
}

function SyncedLyrics({
  lines,
  positionMs,
  lyricOffsetMs,
  showTranslation,
  lyricRhythm,
  coverTint,
  onActiveLineChange,
}: {
  lines: LyricLine[];
  positionMs: number;
  lyricOffsetMs: number;
  showTranslation: boolean;
  lyricRhythm: boolean;
  coverTint: string | null;
  onActiveLineChange: (idx: number) => void;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const lineRefs = useRef<(HTMLDivElement | null)[]>([]);
  const [offset, setOffset] = useState(0);
  const effectivePos = positionMs + lyricOffsetMs;
  const active = findActiveIndex(lines, effectivePos);

  useEffect(() => {
    onActiveLineChange(active);
  }, [active, onActiveLineChange]);

  const measure = () => {
    const container = containerRef.current;
    const idx = Math.max(0, active);
    const el = lineRefs.current[idx];
    if (!container || !el) return;
    const anchor = container.clientHeight * 0.38;
    // Center on the ink, not the time-driven breathing padding below it.
    const padBottom = parseFloat(getComputedStyle(el).paddingBottom) || 0;
    setOffset(anchor - (el.offsetTop + (el.offsetHeight - padBottom) / 2));
  };

  useLayoutEffect(measure, [active, lines, showTranslation]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const ro = new ResizeObserver(() => measure());
    ro.observe(container);
    return () => ro.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, lines, showTranslation]);

  // Each line carries the same scroll offset, but follows with a distance-staggered
  // delay so the page drifts like reeds in water. offsetTop is layout-based
  // (transforms don't affect it), so measurement stays exact.
  const wave = (dist: number, opacityMs: number) => {
    const delay = Math.min(dist, 6) * 32;
    return `transform 680ms ${LYRIC_EASE} ${delay}ms, opacity ${opacityMs}ms ${LYRIC_EASE} ${delay}ms`;
  };
  const glowTint = coverTint ?? '255,244,224';

  return (
    <div ref={containerRef} className="ad-mask-y relative -ml-3 h-full w-[calc(100%+0.75rem)] overflow-hidden pl-6 portrait:pl-4">
      <div className="absolute inset-x-0 top-0 pl-6 portrait:pl-4">
        {lines.map((line, i) => {
          const dist = active < 0 ? i + 1 : Math.abs(i - active);
          const isActive = i === active;
          const justDone = active >= 0 && i === active - 1;
          const untilStart = line.timeMs - effectivePos;
          // "吸气预亮": the upcoming line inhales (+0.18) in the last 300ms before it enters.
          const prelit = i === active + 1 && untilStart > 0 && untilStart <= PRELIGHT_MS;
          const baseOpacity = isActive ? 1 : dist === 1 ? 0.36 : Math.max(0.12, 0.28 - (dist - 1) * 0.055);
          const opacity = prelit ? Math.min(1, baseOpacity + 0.18) : baseOpacity;
          const releaseMs = justDone ? INK_DRY_MS : prelit ? PRELIGHT_MS : 560;
          const text = line.text || '♪';
          const next = lines[i + 1];
          const gap = next ? Math.max(0, next.timeMs - line.timeMs) : 0;
          const breath = next ? breathT(gap) : 0.5;
          // Interludes are expressed purely as generous, silent vertical space.
          const interlude = Boolean(next) && gap > INTERLUDE_MS;

          return (
            <div
              key={`${line.timeMs}-${i}`}
              ref={(el) => {
                lineRefs.current[i] = el;
              }}
              className={`ad-lyric-line max-w-[560px] pr-4 portrait:pr-2 ${interlude ? 'is-interlude' : ''}`}
              style={{
                ['--breath' as string]: breath.toFixed(3),
                ['--rest' as string]: interlude ? restT(gap).toFixed(3) : '0',
                opacity,
                transform: `translate3d(0, ${offset}px, 0)`,
                transition: wave(dist, releaseMs),
              } as CSSProperties}
            >
              <div
                className={`ad-lyric-text text-[clamp(24px,2.75vw,40px)] portrait:text-[clamp(19px,3.35vw,27px)] ${
                  isActive && lyricRhythm ? 'ad-lyric-active' : ''
                }`}
                style={{
                  color: isActive ? WARM_INK : COOL_INK,
                  transform: isActive ? 'translate3d(var(--ad-lyric-nudge), 0, 0) scale(1.045)' : 'translate3d(0, 0, 0) scale(1)',
                  textShadow:
                    isActive && lyricRhythm
                      ? `0 0 24px rgba(${glowTint}, 0.28), 0 0 10px rgba(255,252,247,0.18)`
                      : `0 0 24px rgba(${glowTint}, 0), 0 0 10px rgba(255,252,247,0)`,
                  transitionDuration: `${justDone ? INK_DRY_MS : 560}ms`,
                }}
              >
                {text}
              </div>
              {showTranslation && line.translation && (
                <div
                  className="ad-lyric-serif mt-1 text-[clamp(14.5px,1.4vw,20px)] portrait:text-[13px]"
                  style={{
                    color: isActive ? WARM_INK : COOL_INK,
                    opacity: isActive ? 0.56 : 0.28,
                    transform: isActive ? 'translate3d(var(--ad-lyric-nudge), 0, 0)' : 'translate3d(0, 0, 0)',
                    transition: `transform ${releaseMs}ms ${LYRIC_EASE}, opacity ${releaseMs}ms ${LYRIC_EASE}, color ${releaseMs}ms ${LYRIC_EASE}`,
                  }}
                >
                  {line.translation}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function LyricsPanel({
  media,
  positionMs,
  lyricOffsetMs,
  showTranslation,
  lyricRhythm,
  coverTint,
  onActiveLineChange,
}: {
  media: MediaState;
  positionMs: number;
  lyricOffsetMs: number;
  showTranslation: boolean;
  lyricRhythm: boolean;
  coverTint: string | null;
  onActiveLineChange: (idx: number) => void;
}) {
  const { lyricsStatus, lyrics } = media;
  // Delay showing the calm loading indicator by 500ms so fast/cached track skips stay completely seamless.
  const [showCalmLoading, setShowCalmLoading] = useState(false);

  useEffect(() => {
    if (lyricsStatus !== 'loading') {
      setShowCalmLoading(false);
      return;
    }
    const id = window.setTimeout(() => setShowCalmLoading(true), 500);
    return () => window.clearTimeout(id);
  }, [lyricsStatus, media.title]);

  if (lyricsStatus === 'loading') {
    return (
      <div
        className="flex h-full flex-col items-start justify-center pr-10 transition-opacity duration-500"
        style={{ opacity: showCalmLoading ? 1 : 0 }}
      >
        <div className="text-[clamp(26px,2.7vw,40px)] font-semibold leading-tight tracking-[-0.01em] text-white/75">
          {media.title}
        </div>
        {media.artist && <div className="mt-2 text-[18px] text-white/40">{media.artist}</div>}
        <div className="mt-6 flex items-center gap-2 text-[13px] tracking-[0.18em] text-white/35">
          <span className="ad-breathe-dot h-1.5 w-1.5 rounded-full bg-white/50" />
          <span>静候歌词同步</span>
        </div>
      </div>
    );
  }

  if (lyricsStatus === 'synced' && lyrics.length > 0) {
    return (
      <SyncedLyrics
        lines={lyrics}
        positionMs={positionMs}
        lyricOffsetMs={lyricOffsetMs}
        showTranslation={showTranslation}
        lyricRhythm={lyricRhythm}
        coverTint={coverTint}
        onActiveLineChange={onActiveLineChange}
      />
    );
  }

  if (lyricsStatus === 'plain' && lyrics.length > 0) {
    return (
      <div className="ad-mask-y ad-no-scrollbar h-full overflow-y-auto py-[22%] pr-8">
        {lyrics.map((l, i) => (
          <div key={i} className="py-2">
            <div className="text-[clamp(20px,1.9vw,27px)] font-medium leading-snug text-white/72">{l.text}</div>
            {showTranslation && l.translation && <div className="mt-1 text-[16px] text-white/40">{l.translation}</div>}
          </div>
        ))}
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col items-start justify-center pr-10">
      <div className="text-[clamp(28px,2.9vw,44px)] font-semibold leading-tight tracking-[-0.01em] text-white/85">
        {media.title || '未在播放'}
      </div>
      {media.artist && <div className="mt-2 text-[19px] text-white/45">{media.artist}</div>}
      <div className="mt-7 text-[13px] tracking-[0.2em] text-white/30">
        {lyricsStatus === 'not_found' ? '未找到歌词 · 静享旋律' : '纯音乐 · 暂无歌词'}
      </div>
    </div>
  );
}

/* ── View ───────────────────────────────────────────────── */

export default function MusicLyricsView({
  media,
  weather,
  pureFocus = false,
  visible = true,
  offline = false,
  postControl,
  livePositionMs,
  showTranslation,
  setShowTranslation,
  lyricOffsetMs,
  setLyricOffsetMs,
  lyricRhythm,
  setLyricRhythm,
  hostPlatform,
  sendCommand,
}: MusicLyricsViewProps) {
  const isMacHost = hostPlatform === 'darwin';
  const [sourceMenuOpen, setSourceMenuOpen] = useState(false);
  const [lyricToolsOpen, setLyricToolsOpen] = useState(false);
  const [heartPop, setHeartPop] = useState(0);
  const [likeBusy, setLikeBusy] = useState(false);
  const [likeHint, setLikeHint] = useState<string | null>(null);
  const [coverTint, setCoverTint] = useState<string | null>(null);
  const lastLineRef = useRef(-1);
  const likeHintTimerRef = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (likeHintTimerRef.current !== null) window.clearTimeout(likeHintTimerRef.current);
    },
    []
  );

  useEffect(() => {
    if (!pureFocus) return;
    setSourceMenuOpen(false);
    setLyricToolsOpen(false);
  }, [pureFocus]);

  const trackKey = `${media.title}|${media.artist}|${media.durationMs}`;

  const showLikeToast = useCallback((msg: string) => {
    setLikeHint(msg);
    if (likeHintTimerRef.current !== null) window.clearTimeout(likeHintTimerRef.current);
    likeHintTimerRef.current = window.setTimeout(() => setLikeHint(null), 2600);
  }, []);

  const handleLikeToggle = useCallback(async () => {
    if (likeBusy) return;
    setLikeBusy(true);
    setHeartPop((n) => n + 1);
    try {
      const ctl = new AbortController();
      const tm = window.setTimeout(() => ctl.abort(), 2500);
      const res = await postControl({ type: 'media_like_toggle' }, ctl.signal);
      window.clearTimeout(tm);
      const data = (await res.json()) as { ok?: boolean; status?: string };
      if (data.status === 'hotkey_not_registered') {
        showLikeToast('请在网易云 设置 → 快捷键 启用「全局快捷键」');
      } else if (data.status === 'access_denied') {
        showLikeToast(
          isMacHost
            ? '请在 Mac 顶部菜单栏确认 AirDesk 正常运行，并在系统设置检查自动化/辅助功能权限'
            : '请双击 start_airdesk.bat 在正常桌面权限下运行',
        );
      } else if (data.ok || data.status === 'sent') {
        showLikeToast(media.isLiked ? '已取消红心' : '已发送到网易云红心');
      } else {
        showLikeToast('红心触发失败，请确认网易云正在播放');
      }
    } catch {
      showLikeToast('红心操作超时，请重试');
    } finally {
      window.setTimeout(() => setLikeBusy(false), 500);
    }
  }, [isMacHost, likeBusy, media.isLiked, postControl, showLikeToast]);

  const duration = Math.max(0, media.durationMs);
  const pos = Math.min(livePositionMs, duration || livePositionMs);
  const pct = duration > 0 ? (pos / duration) * 100 : 0;
  const remaining = Math.max(0, duration - pos);

  const preferredSource = media.preferredSource || 'auto';
  const isLocked = preferredSource !== 'auto';
  const sourceLabel = friendlySourceName(media.sourceApp || preferredSource);
  const sourceOptions = useMemo(() => {
    const set = new Set<string>(isMacHost ? [] : ['cloudmusic.exe']);
    for (const s of media.availableSources ?? []) {
      if (s) set.add(s);
    }
    if (media.sourceApp) set.add(media.sourceApp);
    if (preferredSource !== 'auto') set.add(preferredSource);
    return ['auto', ...Array.from(set)];
  }, [isMacHost, media.availableSources, media.sourceApp, preferredSource]);

  const hasTranslation = useMemo(() => media.lyrics.some((l) => Boolean(l.translation)), [media.lyrics]);
  const showLyricTools = media.lyrics.length > 0 && (media.lyricsStatus === 'synced' || hasTranslation);

  const handleActiveLineChange = useCallback(
    (idx: number) => {
      if (idx >= 0 && idx !== lastLineRef.current) {
        lastLineRef.current = idx;
      }
    },
    []
  );

  const ctrlBtn =
    'flex items-center justify-center rounded-full text-white/80 transition-all duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] hover:text-white active:scale-90';

  return (
    <div className="ad-music-shell relative flex h-full w-full items-center justify-center px-[5.5vw] pb-[80px] pt-[78px] portrait:px-[5vw] portrait:pb-[74px] portrait:pt-[76px]">
      <CornerClock />

      {/* Compact single 38px top-right trigger button — mathematically guaranteed NEVER to touch Dynamic Island */}
      {!pureFocus && showLyricTools && (
        <div className="absolute right-5 top-5 z-30">
          <button
            type="button"
            onClick={() => {
              setLyricToolsOpen((v) => !v);
              setSourceMenuOpen(false);
            }}
            aria-label="歌词与律动设置"
            aria-expanded={lyricToolsOpen}
            className={`ad-glass flex h-9 w-9 items-center justify-center rounded-full transition-all duration-300 active:scale-90 ${
              lyricToolsOpen ? 'opacity-100 text-white' : 'opacity-50 text-white/80 hover:opacity-95'
            }`}
          >
            <SlidersHorizontal className="h-[15px] w-[15px]" strokeWidth={1.8} />
          </button>

          {lyricToolsOpen && (
            <div className="ad-drop ad-obsidian absolute right-0 top-11 w-[228px] rounded-[20px] !bg-[#0b0d13]/96 p-2.5">
              <div className="px-1.5 pb-2 text-[10px] tracking-[0.18em] text-white/35">歌词与律动</div>

              {media.lyricsStatus === 'synced' && (
                <div className="flex items-center justify-between rounded-[14px] bg-white/[0.03] px-2.5 py-2">
                  <span className="text-[12px] text-white/65">时间微调</span>
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => setLyricOffsetMs(lyricOffsetMs - 500)}
                      aria-label="歌词延后 0.5 秒"
                      className="flex h-7 w-7 items-center justify-center rounded-full bg-white/[0.06] text-white/75 hover:bg-white/[0.12] hover:text-white active:scale-90"
                    >
                      <Minus className="h-3 w-3" strokeWidth={2} />
                    </button>
                    <button
                      type="button"
                      onClick={() => setLyricOffsetMs(DEFAULT_LYRIC_OFFSET_MS)}
                      title="点击重置 (+0.35s)"
                      className="min-w-[44px] rounded-full px-1 py-0.5 text-center font-mono text-[11px] tabular-nums text-white/85 hover:bg-white/[0.08]"
                    >
                      {formatOffsetLabel(lyricOffsetMs)}
                    </button>
                    <button
                      type="button"
                      onClick={() => setLyricOffsetMs(lyricOffsetMs + 500)}
                      aria-label="歌词提前 0.5 秒"
                      className="flex h-7 w-7 items-center justify-center rounded-full bg-white/[0.06] text-white/75 hover:bg-white/[0.12] hover:text-white active:scale-90"
                    >
                      <Plus className="h-3 w-3" strokeWidth={2} />
                    </button>
                  </div>
                </div>
              )}

              <div className="mt-1.5 space-y-1">
                {hasTranslation && (
                  <button
                    type="button"
                    onClick={() => setShowTranslation(!showTranslation)}
                    className="flex h-9 w-full items-center justify-between rounded-[12px] px-2.5 text-[12.5px] text-white/75 transition-colors hover:bg-white/[0.06]"
                  >
                    <span className="flex items-center gap-2">
                      <Languages className="h-3.5 w-3.5 text-white/55" strokeWidth={1.8} />
                      <span>双语译文</span>
                    </span>
                    <span className={`text-[11px] font-medium ${showTranslation ? 'text-[#93e3bf]' : 'text-white/35'}`}>
                      {showTranslation ? '开' : '关'}
                    </span>
                  </button>
                )}
                {media.lyricsStatus === 'synced' && (
                  <button
                    type="button"
                    onClick={() => setLyricRhythm(!lyricRhythm)}
                    className="flex h-9 w-full items-center justify-between rounded-[12px] px-2.5 text-[12.5px] text-white/75 transition-colors hover:bg-white/[0.06]"
                  >
                    <span className="flex items-center gap-2">
                      <AudioLines className="h-3.5 w-3.5 text-white/55" strokeWidth={1.8} />
                      <span>月光微律动</span>
                    </span>
                    <span className={`text-[11px] font-medium ${lyricRhythm ? 'text-[#93e3bf]' : 'text-white/35'}`}>
                      {lyricRhythm ? '开' : '关'}
                    </span>
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      )}

      {!pureFocus && (sourceMenuOpen || lyricToolsOpen) && (
        <button
          type="button"
          aria-label="关闭弹出菜单"
          className="fixed inset-0 z-20 cursor-default"
          onClick={() => {
            setSourceMenuOpen(false);
            setLyricToolsOpen(false);
          }}
        />
      )}

      <div className="ad-music-grid flex h-full w-full max-w-[1280px] items-center justify-center gap-[7.5vw] portrait:gap-[6.5vw]">
        {/* Left — 39% (Landscape) / 42% (Portrait): golden gallery breathing gutter before lyrics */}
        <div className="ad-music-left flex h-full w-[39%] shrink-0 flex-col items-center justify-center portrait:w-[42%]">
          <div className="ad-music-cover-row relative w-full max-w-[360px]">
            <div className="ad-music-cover-wrap mx-auto w-full max-w-[min(360px,41vh)] portrait:max-w-full">
              <GestureCover trackKey={trackKey} src={media.coverDataUrl} playing={media.isPlaying}
                visible={visible} onTintChange={setCoverTint} sendCommand={sendCommand} onLike={handleLikeToggle} />
            </div>

            {likeHint && (
              <div className="ad-rise ad-obsidian pointer-events-none absolute -top-9 left-1/2 z-30 -translate-x-1/2 whitespace-nowrap rounded-full !bg-[#0b0d13]/95 px-3.5 py-1.5 text-[11.5px] text-white/85">
                {likeHint}
              </div>
            )}

            <div className="ad-music-meta mt-4 flex items-end justify-between gap-3 portrait:flex-col portrait:items-start portrait:gap-1.5">
              <div className="min-w-0 portrait:w-full">
                <div className="truncate text-[clamp(19px,2.2vw,23px)] font-semibold leading-tight tracking-[-0.01em] text-white/95 portrait:text-[18px]">
                  {media.title || '未知曲目'}
                </div>
                <div className="mt-0.5 flex items-center gap-2.5">
                  <span className="truncate text-[clamp(14px,1.5vw,16px)] text-white/50 portrait:text-[13.5px]">{media.artist || '未知艺人'}</span>
                  {!pureFocus && lyricRhythm && media.isAvailable && <WhisperWave playing={media.isPlaying && !offline} />}
                  {offline && <span role="status" className="shrink-0 whitespace-nowrap text-[10px] text-white/45">等待电脑重连</span>}
                </div>
              </div>

              {/* Interactive Default Media Source Selector */}
              {!pureFocus && (
                <div className="relative z-30 mb-0.5 shrink-0">
                  <button
                    type="button"
                    onClick={() => {
                      setSourceMenuOpen((v) => !v);
                      setLyricToolsOpen(false);
                    }}
                    title="点击选择或锁定默认媒体源"
                    className={`flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[10.5px] tracking-[0.04em] transition-colors duration-300 ${
                      isLocked
                        ? 'border-white/[0.16] bg-white/[0.1] text-white/80'
                        : 'border-white/[0.08] bg-white/[0.04] text-white/45 hover:bg-white/[0.08] hover:text-white/75'
                    }`}
                  >
                    {isLocked && <Lock className="h-2.5 w-2.5 text-white/70" strokeWidth={2.2} />}
                    <span>{sourceLabel}</span>
                    {!isLocked && (media.availableSources?.length ?? 0) >= 2 && (
                      <span className="font-mono text-[9.5px] text-white/35">· {media.availableSources?.length}</span>
                    )}
                  </button>
                  {sourceMenuOpen && (
                    <div className="ad-rise ad-obsidian absolute bottom-9 right-0 w-[196px] rounded-[18px] !bg-[#0b0d13]/96 p-1.5">
                      <div className="px-2.5 pb-1 pt-1 text-[10px] tracking-[0.14em] text-white/35">媒体源（点选可锁定）</div>
                      {sourceOptions.map((src) => {
                        const active = preferredSource.toLowerCase() === src.toLowerCase();
                        return (
                          <button
                            key={src}
                            type="button"
                            onClick={() => {
                              sendCommand({ type: 'media_set_source', source: src });
                              setSourceMenuOpen(false);
                            }}
                            className={`flex h-9 w-full items-center justify-between rounded-[12px] px-2.5 text-left text-[12.5px] transition-colors ${
                              active ? 'bg-white/[0.1] text-white' : 'text-white/65 hover:bg-white/[0.05] hover:text-white'
                            }`}
                          >
                            <span className="truncate">{friendlySourceName(src)}</span>
                            {active && <Check className="h-3.5 w-3.5 shrink-0 text-[#93e3bf]" strokeWidth={2.2} />}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Scrubber */}
            <div className="ad-music-scrubber mt-3.5">
              <div className="group relative h-[4px] w-full overflow-hidden rounded-full bg-white/[0.12]">
                <div
                  className="absolute inset-y-0 left-0 rounded-full bg-white/80 transition-[width] duration-150 ease-linear"
                  style={{ width: `${pct}%` }}
                />
              </div>
              <div className="mt-1.5 flex justify-between font-mono text-[11px] tabular-nums text-white/40">
                <span>{fmt(pos)}</span>
                <span>-{fmt(remaining)}</span>
              </div>
            </div>

            {/* Controls — perfectly balanced [❤️] [⏮] [⏯] [⏭] [🔊], compact on portrait split */}
            {!pureFocus && (
              <div inert={offline} className={`ad-music-controls mt-2.5 flex items-center justify-between portrait:mt-3 ${offline ? 'pointer-events-none opacity-40' : ''}`}>
                <div className="flex w-12 justify-start portrait:w-9">
                  {media.canLike ? (
                    <button
                      type="button"
                      aria-label={media.isLiked ? '取消红心收藏' : '收藏到我喜欢的音乐'}
                      title={
                        media.isLiked
                          ? '已收藏到我喜欢的音乐'
                          : isMacHost
                            ? '收藏到我喜欢的音乐'
                            : '收藏到我喜欢的音乐 (Ctrl+Alt+L)'
                      }
                      onPointerDown={(e) => {
                        e.preventDefault();
                        void handleLikeToggle();
                      }}
                      style={{ touchAction: 'manipulation' }}
                      className={`flex h-12 w-12 items-center justify-center rounded-full transition-all duration-200 active:scale-90 portrait:h-9 portrait:w-9 ${
                        likeBusy ? 'opacity-65' : ''
                      } ${
                        media.isLiked
                          ? 'text-[#fb7185] hover:bg-[#fb7185]/10'
                          : 'text-white/50 hover:bg-white/[0.06] hover:text-white/85'
                      }`}
                    >
                      <Heart
                        key={heartPop}
                        className={`h-[20px] w-[20px] portrait:h-[18px] portrait:w-[18px] ${heartPop > 0 ? 'ad-heart-pop' : ''}`}
                        fill={media.isLiked ? 'currentColor' : 'none'}
                        strokeWidth={1.8}
                        style={
                          media.isLiked
                            ? { filter: 'drop-shadow(0 0 10px rgba(251, 113, 133, 0.55))' }
                            : undefined
                        }
                      />
                    </button>
                  ) : (
                    <div className="w-12 portrait:w-9" />
                  )}
                </div>

                <div className="flex items-center gap-4 portrait:gap-1.5">
                  <button
                    type="button"
                    aria-label="上一首"
                    onClick={() => sendCommand({ type: 'media_prev' })}
                    className={`${ctrlBtn} h-12 w-12 portrait:h-9 portrait:w-9`}
                  >
                    <SkipBack className="h-[24px] w-[24px] portrait:h-[20px] portrait:w-[20px]" fill="currentColor" strokeWidth={1.2} />
                  </button>
                  <button
                    type="button"
                    aria-label={media.isPlaying ? '暂停' : '播放'}
                    onClick={() => sendCommand({ type: 'media_play_pause' })}
                    className={`${ctrlBtn} h-[64px] w-[64px] bg-white/[0.09] text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.12)] hover:bg-white/[0.13] portrait:h-[48px] portrait:w-[48px]`}
                  >
                    {media.isPlaying ? (
                      <Pause className="h-[26px] w-[26px] portrait:h-[20px] portrait:w-[20px]" fill="currentColor" strokeWidth={0} />
                    ) : (
                      <Play className="ml-1 h-[26px] w-[26px] portrait:h-[20px] portrait:w-[20px]" fill="currentColor" strokeWidth={0} />
                    )}
                  </button>
                  <button
                    type="button"
                    aria-label="下一首"
                    onClick={() => sendCommand({ type: 'media_next' })}
                    className={`${ctrlBtn} h-12 w-12 portrait:h-9 portrait:w-9`}
                  >
                    <SkipForward className="h-[24px] w-[24px] portrait:h-[20px] portrait:w-[20px]" fill="currentColor" strokeWidth={1.2} />
                  </button>
                </div>

                <div className="relative flex w-12 justify-end portrait:w-9">
                  <VolumeControl media={media} sendCommand={sendCommand} />
                </div>
              </div>
            )}

            {/* Quiet portrait-only ambient metadata to balance vertical space cleanly */}
            {weather?.available && weather.tempC != null && (
              <div className="ad-music-weather mt-6 hidden items-center justify-center gap-2 text-[11.5px] tracking-[0.08em] text-white/30 portrait:flex">
                <span>{weather.city ? `${weather.city} · ` : ''}{weather.tempC}° {weather.label}</span>
              </div>
            )}
          </div>
        </div>

        {/* Right — 58% (Landscape) / 56% (Portrait) */}
        <div className="ad-music-right relative h-full min-w-0 flex-1">
          <LyricsPanel
            media={media}
            positionMs={pos}
            lyricOffsetMs={lyricOffsetMs}
            showTranslation={showTranslation}
            lyricRhythm={lyricRhythm}
            coverTint={coverTint}
            onActiveLineChange={handleActiveLineChange}
          />
        </div>
      </div>
    </div>
  );
}
