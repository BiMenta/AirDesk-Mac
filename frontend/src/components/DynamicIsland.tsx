import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, CircleAlert, Hand, Pause, Play, RotateCcw, Sparkles, Timer, X } from 'lucide-react';
import type { AirDeskCommand, AiActivityItem, AiPhase, AiProvider, AiTaskState, AiTaskStatus } from '../types/airdesk';
import type { AiAlertMode } from '../hooks/useAiNotifications';
import type { UsePomodoroResult } from '../hooks/usePomodoro';

interface DynamicIslandProps {
  activeTask: AiTaskState | null;
  tasks: AiTaskState[];
  connected: boolean;
  pomodoro: UsePomodoroResult;
  suppressStandalonePomo?: boolean;
  aiAlertMode?: AiAlertMode;
  sendCommand: (cmd: AirDeskCommand) => void;
}

const PROVIDER_LABEL: Record<AiProvider, string> = {
  antigravity: 'Antigravity',
  codex: 'Codex',
  claude: 'Claude Code',
  custom: 'Agent',
};

const PROVIDER_ACCENT: Record<AiProvider, string> = {
  antigravity: '#8fd0ff',
  codex: '#6ee7b7',
  claude: '#f6c47f',
  custom: '#c4b5fd',
};

const STATUS_LABEL: Record<AiTaskStatus, string> = {
  idle: '空闲',
  thinking: '思考中',
  working: '执行中',
  waiting_user: '待确认',
  completed: '已完成',
  error: '出错',
};

const STATUS_TONE: Record<AiTaskStatus, { solid: string; glow: string; text: string }> = {
  idle: { solid: 'rgba(255,255,255,0.5)', glow: 'rgba(255,255,255,0)', text: 'text-white/60' },
  thinking: { solid: '#a9b6ff', glow: 'rgba(150,165,255,0.45)', text: 'text-[#c3ccff]' },
  working: { solid: '#8fd0ff', glow: 'rgba(120,195,255,0.45)', text: 'text-[#b5e0ff]' },
  waiting_user: { solid: '#f5b862', glow: 'rgba(245,170,80,0.55)', text: 'text-[#f7cd8f]' },
  completed: { solid: '#5fd4a1', glow: 'rgba(72,200,150,0.5)', text: 'text-[#93e3bf]' },
  error: { solid: '#f27a8f', glow: 'rgba(240,96,120,0.5)', text: 'text-[#f6a3b1]' },
};

const PHASES = [
  { id: 'understand', label: '理解', color: '#93b5ff' },
  { id: 'code', label: '编写', color: '#7dd3fc' },
  { id: 'verify', label: '构建', color: '#6ee7b7' },
  { id: 'review', label: '验收', color: '#f5c06b' },
] as const;

const PHASE_COLOR = Object.fromEntries(PHASES.map(({ id, color }) => [id, color]));

const AURA_COLOR: Partial<Record<AiTaskStatus, string>> = {
  waiting_user: '245, 170, 80',
  completed: '72, 200, 150',
  error: '240, 96, 120',
};

/**
 * Official-inspired dark-mode-adapted provider marks crafted by 0.8x Claude Opus 5.5.
 */
function ProviderEmblem({ provider, size = 18 }: { provider: AiProvider; size?: number }) {
  const uid = useId().replace(/:/g, '');
  const common = {
    width: size,
    height: size,
    viewBox: '0 0 24 24',
    shapeRendering: 'geometricPrecision' as const,
    'aria-hidden': true as const,
  };

  if (provider === 'antigravity') {
    // Antigravity: tapered rising arch "A", cool silver-blue gradient
    return (
      <svg {...common}>
        <defs>
          <linearGradient id={`ag${uid}`} x1="12" y1="3" x2="12" y2="21" gradientUnits="userSpaceOnUse">
            <stop offset="0" stopColor="#dbeafe" />
            <stop offset="0.55" stopColor="#93c5fd" />
            <stop offset="1" stopColor="#60a5fa" />
          </linearGradient>
        </defs>
        <path
          fill={`url(#ag${uid})`}
          d="M3.2 20.6C5.3 12.9 7.9 3.4 12 3.4s6.7 9.5 8.8 17.2h-3.6C15.8 15.4 14.2 10.2 12 10.2S8.2 15.4 6.8 20.6Z"
        />
        <circle cx="12" cy="6.1" r="0.9" fill="#eff6ff" opacity="0.85" />
      </svg>
    );
  }
  if (provider === 'codex') {
    // OpenAI / Codex: 6 interlaced capsules around a hexagonal center
    return (
      <svg {...common}>
        <g fill="none" stroke="#e2e8f0" strokeWidth="1.5" strokeLinejoin="round">
          {[0, 60, 120, 180, 240, 300].map((a) => (
            <rect
              key={a}
              x="9.2"
              y="2.9"
              width="7.2"
              height="12"
              rx="3.6"
              transform={`rotate(${a} 12 12)`}
            />
          ))}
        </g>
      </svg>
    );
  }
  if (provider === 'claude') {
    // Claude / Anthropic: 12-ray organic starburst, warm terracotta-amber
    const lens = [9.6, 8.1, 9.2, 7.7, 9.8, 8.3, 9.0, 7.9, 9.5, 8.0, 9.3, 7.6];
    return (
      <svg {...common}>
        <g fill="#e8956b">
          {lens.map((L, i) => (
            <path
              key={i}
              transform={`rotate(${i * 30 + 4} 12 12)`}
              d={`M11.1 12 L12 ${12 - L} L12.9 12 Q12 12.9 11.1 12Z`}
            />
          ))}
        </g>
        <circle cx="12" cy="12" r="1.75" fill="#f0a37e" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <rect x="3.5" y="3.5" width="17" height="17" rx="5" fill="none" stroke="#94a3b8" strokeWidth="1.5" />
      <path d="M12 7.5l1.2 3.3 3.3 1.2-3.3 1.2L12 16.5l-1.2-3.3L7.5 12l3.3-1.2Z" fill="#cbd5e1" />
    </svg>
  );
}

/** Calm overflow text: static when short; glides slowly once in a while only if wider than available space. */
function CalmSummaryText({ text }: { text: string }) {
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const innerRef = useRef<HTMLSpanElement | null>(null);
  const [shift, setShift] = useState(0);

  useLayoutEffect(() => {
    const measure = () => {
      const wrap = wrapRef.current;
      const inner = innerRef.current;
      if (!wrap || !inner) return;
      const diff = inner.scrollWidth - wrap.clientWidth;
      setShift(diff > 8 ? -(diff + 8) : 0);
    };
    measure();
    const ro = new ResizeObserver(measure);
    if (wrapRef.current) ro.observe(wrapRef.current);
    return () => ro.disconnect();
  }, [text]);

  return (
    <span
      ref={wrapRef}
      className="min-w-0 flex-1 overflow-hidden text-left"
      style={
        shift < 0
          ? {
              maskImage: 'linear-gradient(90deg, transparent 0%, #000 5%, #000 92%, transparent 100%)',
              WebkitMaskImage: 'linear-gradient(90deg, transparent 0%, #000 5%, #000 92%, transparent 100%)',
            }
          : undefined
      }
    >
      <span
        ref={innerRef}
        className={`inline-block whitespace-nowrap text-[13px] text-white/88 ${shift < 0 ? 'ad-calm-marquee' : ''}`}
        style={shift < 0 ? ({ '--marquee-shift': `${shift}px` } as React.CSSProperties) : undefined}
      >
        {text}
      </span>
    </span>
  );
}

export function normalizeProgress(task: AiTaskState): number | null {
  if (task.progress != null && Number.isFinite(task.progress)) {
    const p = task.progress <= 1 ? task.progress * 100 : task.progress;
    return Math.max(0, Math.min(100, p));
  }
  if (task.stepCurrent != null && task.stepTotal != null && task.stepTotal > 0) {
    return Math.max(0, Math.min(100, (task.stepCurrent / task.stepTotal) * 100));
  }
  return null;
}

function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = String(m).padStart(2, '0');
  const ss = String(s).padStart(2, '0');
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [active]);
  return now;
}

function formatActivityAge(timestamp: number, now: number): string {
  const seconds = Math.max(0, Math.floor((now - timestamp) / 1000));
  if (seconds < 5) return '刚刚';
  if (seconds < 60) return `${seconds}秒前`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}分钟前`;
  return `${Math.floor(seconds / 3600)}小时前`;
}

function isQuiet(task: AiTaskState, now: number): boolean {
  return (task.status === 'working' || task.status === 'thinking') && now - task.updatedAt > 20_000;
}

function PhaseRail({ phase }: { phase: AiPhase }) {
  return (
    <ol aria-label="任务阶段" className="mb-2.5 flex items-center gap-1.5 text-[11px]">
      {PHASES.map(({ id, label, color }, index) => (
        <li key={id} aria-current={id === phase ? 'step' : undefined} className="flex items-center gap-1.5">
          {index > 0 && <span aria-hidden className="text-white/20">→</span>}
          <span
            className={`rounded-full px-2 py-0.5 ${id === phase ? 'font-medium' : 'text-white/45'}`}
            style={id === phase ? { color, backgroundColor: `${color}1a` } : undefined}
          >
            {label}
          </span>
        </li>
      ))}
    </ol>
  );
}

function ActivityTrail({ trail, now }: { trail: AiActivityItem[]; now: number }) {
  return (
    <div className="mt-2.5 border-t border-white/[0.06] pt-2">
      <p className="mb-1 text-[11px] text-white/45">最近足迹</p>
      <ul className="space-y-1">
        {trail.slice(-5).reverse().map(({ phase, verb, target, timestamp }, index) => (
          <li
            key={`${timestamp}-${index}`}
            className="flex items-center gap-2 text-[11.5px] text-white/80"
            style={{ opacity: 1 - index * 0.085 }}
          >
            <span aria-hidden className="size-1 shrink-0 rounded-full" style={{ backgroundColor: PHASE_COLOR[phase] }} />
            <span className="min-w-0 flex-1 truncate">{verb} · <span className="font-mono">{target}</span></span>
            <span className="shrink-0 tabular-nums text-white/55">{formatActivityAge(timestamp, now)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function StatusGlyph({ status, size = 'md' }: { status: AiTaskStatus; size?: 'sm' | 'md' }) {
  const tone = STATUS_TONE[status];
  const box = size === 'sm' ? 'size-4 shrink-0' : 'size-[18px] shrink-0';
  if (status === 'thinking') {
    return (
      <span className={`relative flex ${box} items-center justify-center gap-[2px]`}>
        {[0, 1, 2].map((i) => (
          <span
            key={i}
            className="ad-think block h-[3px] w-[3px] rounded-full"
            style={{ background: tone.solid, animationDelay: `${i * 0.18}s` }}
          />
        ))}
      </span>
    );
  }
  if (status === 'working') {
    return (
      <span className={`relative flex ${box} items-center justify-center`}>
        <span
          className="ad-spin block h-[78%] w-[78%] rounded-full border-[1.5px]"
          style={{ borderColor: 'rgba(255,255,255,0.12)', borderTopColor: tone.solid }}
        />
      </span>
    );
  }
  if (status === 'waiting_user') {
    return (
      <span className={`relative flex ${box} items-center justify-center`}>
        <span className="ad-halo absolute h-2 w-2 rounded-full" style={{ background: tone.glow }} />
        <Hand className="relative h-[13px] w-[13px]" strokeWidth={1.8} style={{ color: tone.solid }} />
      </span>
    );
  }
  if (status === 'completed') {
    return (
      <span
        className={`relative flex ${box} items-center justify-center rounded-full`}
        style={{ background: 'rgba(72,200,150,0.18)' }}
      >
        <Check className="h-[10px] w-[10px]" strokeWidth={2.6} style={{ color: tone.solid }} />
      </span>
    );
  }
  if (status === 'error') {
    return (
      <span className={`relative flex ${box} items-center justify-center`}>
        <CircleAlert className="h-[14px] w-[14px]" strokeWidth={1.9} style={{ color: tone.solid }} />
      </span>
    );
  }
  return <span className="block h-1.5 w-1.5 rounded-full bg-white/40" />;
}

function ProgressHairline({ value, stepTotal, status, quiet = false }: { value: number | null; stepTotal?: number | null; status: AiTaskStatus; quiet?: boolean }) {
  const tone = STATUS_TONE[status];
  const running = status === 'thinking' || status === 'working';
  const track = 'relative h-[3.5px] w-full overflow-hidden rounded-full bg-white/[0.11]';

  if (value == null) {
    return (
      <div className={track}>
        {running && (
          <div
            className="ad-indeterminate absolute inset-y-0 left-0 w-[42%] rounded-full"
            style={{
              background: `linear-gradient(90deg, transparent, ${tone.solid}, rgba(255,255,255,0.92), ${tone.solid}, transparent)`,
              boxShadow: `0 0 12px ${tone.glow}`,
              opacity: quiet ? 0.78 : 1,
              animationDuration: quiet ? '2.8s' : undefined,
            }}
          />
        )}
      </div>
    );
  }

  const pct = Math.max(0, Math.min(100, value));
  const stepSpan = running && pct < 100
    ? (stepTotal && stepTotal > 0 ? Math.min(100 - pct, 100 / stepTotal) : Math.min(100 - pct, 16))
    : 0;
  const showFlow = running && pct > 0 && pct < 100;

  return (
    <div className="relative h-[3.5px] w-full">
      <div className={track}>
        {running && stepSpan > 0 && (
          <span
            aria-hidden
            className={`absolute inset-y-0 rounded-r-full ${quiet ? 'ad-step-pulse-quiet' : 'ad-step-pulse'}`}
            style={{
              left: `${pct}%`,
              width: `${stepSpan}%`,
              background: `linear-gradient(90deg, ${tone.solid}, ${tone.glow} 65%, transparent)`,
              opacity: quiet ? 0.24 : 0.36,
            }}
          />
        )}
        <div
          className="absolute inset-y-0 left-0 overflow-hidden rounded-full transition-[width] duration-[900ms] ease-[cubic-bezier(0.22,1,0.36,1)]"
          style={{ width: `${pct}%`, background: tone.solid, opacity: quiet ? 0.82 : 1, boxShadow: `0 0 12px ${tone.glow}` }}
        >
          {showFlow && (
            <span
              aria-hidden
              className="ad-progress-flow pointer-events-none absolute inset-y-0 left-0 w-[54%] rounded-full"
              style={{
                background: quiet
                  ? 'linear-gradient(90deg, transparent 0%, rgba(255,255,255,0.28) 28%, rgba(255,255,255,0.72) 55%, rgba(255,255,255,0.24) 80%, transparent 100%)'
                  : 'linear-gradient(90deg, transparent 0%, rgba(255,255,255,0.42) 28%, rgba(255,255,255,0.96) 55%, rgba(255,255,255,0.38) 80%, transparent 100%)',
                animationDuration: quiet ? '2.9s' : undefined,
              }}
            />
          )}
        </div>
      </div>
      {showFlow && (
        <span
          aria-hidden
          className="pointer-events-none absolute top-1/2 h-[5px] w-[10px] -translate-y-1/2 -translate-x-[70%] rounded-full transition-[left] duration-[900ms] ease-[cubic-bezier(0.22,1,0.36,1)]"
          style={{
            left: `${pct}%`,
            background: quiet ? 'rgba(255,255,255,0.8)' : 'rgba(255,255,255,0.98)',
            boxShadow: `0 0 10px ${tone.solid}, 0 0 4px rgba(255,255,255,0.85)`,
          }}
        />
      )}
    </div>
  );
}

function taskElapsedText(task: AiTaskState | null, now: number): string | null {
  if (!task || task.startedAt == null) return null;
  const end = task.status === 'completed' || task.status === 'error' ? task.updatedAt : now;
  return formatElapsed(Math.max(0, end - task.startedAt));
}

function stepText(task: AiTaskState): string | null {
  if (task.stepCurrent != null && task.stepTotal != null && task.stepTotal > 0) {
    return `${task.stepCurrent}/${task.stepTotal}`;
  }
  return null;
}

export default function DynamicIsland({ activeTask, tasks, connected, pomodoro, suppressStandalonePomo = false, aiAlertMode = 'island', sendCommand }: DynamicIslandProps) {
  const [expanded, setExpanded] = useState(false);
  const [cycleIndex, setCycleIndex] = useState(0);
  const [dismissed, setDismissed] = useState<Record<string, number>>({});

  const [archivedIds, setArchivedIds] = useState<Record<string, number>>({});
  const isArchived = useCallback(
    (task: AiTaskState) => task.status === 'completed' && task.updatedAt <= (archivedIds[task.id] ?? -Infinity),
    [archivedIds],
  );
  const visibleTasks = useMemo(() => tasks.filter((task) => task.status !== 'idle' && !isArchived(task)), [tasks, isArchived]);
  const runningTasks = useMemo(
    () => visibleTasks.filter((t) => t.status === 'working' || t.status === 'thinking'),
    [visibleTasks]
  );

  // Calmly rotate spotlight every 7s ONLY when 2+ AI tasks are actively working and none urgently needs attention
  const urgentTask = useMemo(
    () => visibleTasks.find((t) => t.status === 'waiting_user' || t.status === 'error') ?? null,
    [visibleTasks]
  );
  const shouldRotate = !expanded && !urgentTask && runningTasks.length > 1;

  useEffect(() => {
    if (!shouldRotate) {
      setCycleIndex(0);
      return;
    }
    const id = window.setInterval(() => {
      setCycleIndex((idx) => (idx + 1) % runningTasks.length);
    }, 7000);
    return () => window.clearInterval(id);
  }, [shouldRotate, runningTasks.length]);

  const spotlightTask = activeTask && isArchived(activeTask) ? visibleTasks[0] ?? null : activeTask;
  const displayedTask = shouldRotate
    ? runningTasks[cycleIndex % runningTasks.length] ?? spotlightTask
    : spotlightTask;

  const aiActive = displayedTask != null && displayedTask.status !== 'idle';
  const pomoActive = pomodoro.status !== 'idle';
  const showStandalonePomo = !aiActive && pomoActive && !suppressStandalonePomo;
  const isActive = aiActive || showStandalonePomo;
  const hasLiveTimer = visibleTasks.some(
    (t) => t.status === 'working' || t.status === 'thinking' || t.status === 'waiting_user'
  );
  const now = useNow(hasLiveTimer || expanded || displayedTask?.status === 'working' || displayedTask?.status === 'thinking');
  const quiet = displayedTask != null && isQuiet(displayedTask, now);
  const emblemRef = useRef<HTMLSpanElement>(null);
  const previousEvent = useRef<{ taskId?: string; seq?: number }>({});
  const displayedId = displayedTask?.id;
  const eventSeq = displayedTask?.eventSeq;

  useEffect(() => {
    const prior = previousEvent.current;
    previousEvent.current = { taskId: displayedId, seq: eventSeq };
    if (prior.taskId !== displayedId || prior.seq == null || eventSeq == null || eventSeq <= prior.seq) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const glint = emblemRef.current?.animate?.([
      { transform: 'scale(1)', opacity: 1 },
      { transform: 'scale(1.10)', opacity: 0.82, offset: 0.35 },
      { transform: 'scale(1)', opacity: 1 },
    ], { duration: 140, easing: 'ease-out' });
    return () => glint?.cancel();
  }, [displayedId, eventSeq]);

  const secondaryTasks = useMemo(
    () => visibleTasks.filter((t) => t.id !== displayedTask?.id),
    [visibleTasks, displayedTask?.id]
  );

  const hasExpandableTaskRef = useRef(false);
  hasExpandableTaskRef.current = tasks.some((task) => task.status !== 'idle') || pomodoro.status !== 'idle';
  const pendingTapRef = useRef<{ taskId: string; expiresAt: number } | null>(null);

  useEffect(() => {
    const onNotificationTap = (event: Event) => {
      const taskId = (event as CustomEvent<{ taskId?: string }>).detail?.taskId;
      if (taskId) {
        setArchivedIds((prev) => {
          if (!(taskId in prev)) return prev;
          const next = { ...prev };
          delete next[taskId];
          return next;
        });
      }
      if (hasExpandableTaskRef.current) {
        pendingTapRef.current = null;
        setExpanded(true);
      } else if (taskId) {
        pendingTapRef.current = { taskId, expiresAt: Date.now() + 8000 };
      }
    };
    window.addEventListener('airdesk:notification-tap', onNotificationTap);
    return () => window.removeEventListener('airdesk:notification-tap', onNotificationTap);
  }, []);

  useEffect(() => {
    const pending = pendingTapRef.current;
    if (!pending) return;
    if (Date.now() > pending.expiresAt) {
      pendingTapRef.current = null;
      return;
    }
    if (tasks.some((task) => task.id === pending.taskId && task.status !== 'idle')) {
      pendingTapRef.current = null;
      setArchivedIds((prev) => {
        if (!(pending.taskId in prev)) return prev;
        const next = { ...prev };
        delete next[pending.taskId];
        return next;
      });
      setExpanded(true);
    }
  }, [tasks]);

  useEffect(() => {
    if (!isActive && visibleTasks.length === 0) setExpanded(false);
  }, [isActive, visibleTasks.length]);

  const acknowledge = (task: AiTaskState) => {
    setDismissed((d) => ({ ...d, [task.id]: task.alertSeq }));
    sendCommand({ type: 'ai_acknowledge', taskId: task.id });
  };

  const acknowledgeOrArchive = (task: AiTaskState) => {
    acknowledge(task);
    if (task.status !== 'completed') return;
    setArchivedIds((ids) => ({ ...ids, [task.id]: task.updatedAt }));
    if (visibleTasks.length === 1) setExpanded(false);
  };

  const aiAuraTask = visibleTasks.find(
    (t) => t.needsAttention && dismissed[t.id] !== t.alertSeq && AURA_COLOR[t.status] != null
  );
  const aiAuraActive = aiAlertMode !== 'notify' && aiAuraTask != null;
  const pomoAuraActive = pomodoro.status === 'finished' && pomodoro.needsAttention;
  const auraActive = aiAuraActive || pomoAuraActive;
  const auraRgb = aiAuraActive && aiAuraTask
    ? (AURA_COLOR[aiAuraTask.status] ?? '255,255,255')
    : pomoAuraActive
      ? '168, 139, 250'
      : '255,255,255';

  const progress = displayedTask ? normalizeProgress(displayedTask) : null;
  const tone = aiActive && displayedTask
    ? STATUS_TONE[displayedTask.status]
    : pomodoro.status === 'finished'
      ? { solid: '#c4b5fd', glow: 'rgba(168,139,250,0.55)', text: 'text-[#ddd6fe]' }
      : { solid: '#a78bfa', glow: 'rgba(167,139,250,0.45)', text: 'text-[#c4b5fd]' };
  const steps = displayedTask ? stepText(displayedTask) : null;
  const elapsed = taskElapsedText(displayedTask, now);
  const trail = displayedTask?.recentTrail?.slice(-5) ?? [];
  const activeStep = displayedTask?.status === 'working'
    ? displayedTask.steps?.find((step) => step.status === 'in_progress')
    : undefined;
  const isStopwatch = pomodoro.mode === 'stopwatch';
  const pomoText = formatElapsed(isStopwatch ? pomodoro.elapsedMs : pomodoro.remainingMs);
  const pomoProgress = isStopwatch
    ? ((pomodoro.elapsedMs % (25 * 60_000)) / (25 * 60_000)) * 100
    : pomodoro.totalMs > 0
      ? Math.max(0, Math.min(100, ((pomodoro.totalMs - pomodoro.remainingMs) / pomodoro.totalMs) * 100))
      : 100;

  const showPopover = expanded && (pomoActive || aiActive || visibleTasks.length > 0);

  return (
    <>
      {/* ── Screen-edge attention breathing aura ── */}
      <div
        aria-hidden
        className="pointer-events-none fixed inset-0 z-40 transition-opacity duration-[1400ms] ease-[cubic-bezier(0.22,1,0.36,1)]"
        style={{ opacity: auraActive ? 1 : 0 }}
      >
        <div
          className="ad-aura absolute inset-0"
          style={{
            boxShadow: `inset 0 0 0 1px rgba(${auraRgb},0.22), inset 0 0 60px 6px rgba(${auraRgb},0.22), inset 0 0 160px 24px rgba(${auraRgb},0.1)`,
            borderRadius: 'inherit',
          }}
        />
      </div>

      {/* Tap-away backdrop for the popover */}
      {showPopover && (
        <button
          aria-label="关闭任务列表"
          className="fixed inset-0 z-40 cursor-default bg-black/20 backdrop-blur-[2px]"
          onClick={() => setExpanded(false)}
        />
      )}

      {/* Center top slot — width mathematically bounded so it NEVER touches left clock (~92px) or right button (~64px) */}
      <div className="pointer-events-none fixed inset-x-0 top-0 z-50 flex flex-col items-center pt-4">
        {/* ── Capsule ── */}
        <button
          type="button"
          onClick={() => isActive && setExpanded((v) => !v)}
          aria-expanded={expanded}
          className={`ad-island-capsule ad-obsidian relative overflow-hidden rounded-full transition-[width,height,opacity,transform] duration-[700ms] ease-[cubic-bezier(0.22,1,0.36,1)] ${
            isActive ? 'pointer-events-auto' : 'pointer-events-none'
          }`}
          style={{
            width: aiActive
              ? 'min(440px, calc(100vw - var(--ad-island-gutter, 208px)))'
              : pomoActive
                ? 'min(300px, calc(100vw - var(--ad-island-gutter, 208px)))'
                : !connected
                  ? 34
                  : 0,
            height: isActive ? 52 : !connected ? 14 : 0,
            opacity: isActive || !connected ? 1 : 0,
            transform: isActive ? 'scale(1)' : 'scale(0.9)',
            boxShadow: isActive
              ? `inset 0 1px 0 rgba(255,255,255,0.1), 0 18px 50px -18px rgba(0,0,0,0.85), 0 0 34px -12px ${tone.glow}`
              : undefined,
          }}
        >
          {/* Reconnecting dot (minimal state) */}
          <span
            className="absolute inset-0 flex items-center justify-center transition-opacity duration-500"
            style={{ opacity: !isActive && !connected ? 1 : 0 }}
          >
            <span className="ad-breathe-dot block h-[5px] w-[5px] rounded-full bg-[#f5b862]" />
          </span>

          {/* Active AI content — bespoke geometric emblem + multi-AI stacked badge + calm summary */}
          {aiActive && displayedTask && (
            <span key={displayedTask.id} className="ad-rise absolute inset-0 flex flex-col justify-center px-4">
              <span className="flex items-center gap-2.5">
                {quiet ? (
                  <span aria-hidden className="flex size-[18px] shrink-0 items-center justify-center">
                    <span className="size-1.5 rounded-full bg-[#a9b6ff]/65 ad-breathe-dot motion-reduce:animate-none" />
                  </span>
                ) : <StatusGlyph status={displayedTask.status} />}

                {/* Official-adapted emblem (+ stacked mini-emblem if 2+ AI tasks are active) */}
                <span
                  className="relative flex shrink-0 items-center"
                  title={PROVIDER_LABEL[displayedTask.provider]}
                >
                  <span
                    ref={emblemRef}
                    className="flex h-7 w-7 items-center justify-center rounded-[9px] bg-white/[0.05] ring-1 ring-white/[0.08]"
                    style={{
                      filter:
                        !quiet && (displayedTask.status === 'working' || displayedTask.status === 'thinking')
                          ? `drop-shadow(0 0 6px ${PROVIDER_ACCENT[displayedTask.provider]}44)`
                          : undefined,
                    }}
                  >
                    <ProviderEmblem provider={displayedTask.provider} size={17} />
                  </span>
                  {secondaryTasks.length > 0 && (
                    <span className="-ml-1.5 flex h-6 items-center gap-0.5 rounded-full bg-[#141722] pl-1 pr-1.5 text-[10px] font-medium tabular-nums text-white/75 ring-1 ring-white/[0.12]">
                      <ProviderEmblem provider={secondaryTasks[0].provider} size={13} />
                      {secondaryTasks.length > 1 && <span>+{secondaryTasks.length - 1}</span>}
                    </span>
                  )}
                </span>

                <span className={`shrink-0 text-[12px] font-medium ${quiet ? 'text-white/55' : tone.text}`}>
                  {quiet ? STATUS_LABEL.thinking : STATUS_LABEL[displayedTask.status]}
                </span>

                {!quiet && displayedTask.status === 'working' && !displayedTask.steps?.length &&
                  displayedTask.actionVerb && displayedTask.actionTarget ? (
                    <span className="min-w-0 flex-1 overflow-hidden text-left">
                      <span
                        key={`${displayedTask.actionVerb}-${displayedTask.actionTarget}`}
                        className="ad-rise block truncate motion-reduce:animate-none"
                      >
                        <span className="text-[13px] font-normal text-white/65">{displayedTask.actionVerb} · </span>
                        <span className="font-mono text-[12.5px] text-white/92">{displayedTask.actionTarget}</span>
                      </span>
                    </span>
                  ) : <CalmSummaryText text={activeStep?.title || displayedTask.summary || displayedTask.label} />}

                <span className="flex shrink-0 items-center gap-2 font-mono text-[11px] tabular-nums text-white/45">
                  {steps && <span className="text-white/60">{steps}</span>}
                  {trail.length > 0 && (
                    <span aria-hidden className="flex shrink-0 items-center gap-[3px]">
                      {trail.map(({ phase, timestamp }, index) => {
                        const color = PHASE_COLOR[phase];
                        const distance = trail.length - 1 - index;
                        return (
                          <span
                            key={`${timestamp}-${index}`}
                            className="size-1 rounded-full"
                            style={{
                              backgroundColor: color,
                              opacity: 1 - distance * 0.13,
                              boxShadow: distance === 0 ? `0 0 5px ${color}` : undefined,
                            }}
                          />
                        );
                      })}
                    </span>
                  )}
                  {pomoActive && (
                    <span className="flex items-center gap-1 rounded-full bg-[#a78bfa]/15 px-1.5 py-[2px] text-[#d8ccff]">
                      <Timer className="h-3 w-3" strokeWidth={2} />
                      {pomoText}
                    </span>
                  )}
                  {!pomoActive && elapsed && <span className="text-white/50">{elapsed}</span>}
                  <ChevronDown
                    className={`h-3.5 w-3.5 text-white/40 transition-transform duration-500 ${expanded ? 'rotate-180' : ''}`}
                    strokeWidth={2}
                  />
                </span>
              </span>
              <span className="mt-1.5 block px-[2px]">
                <ProgressHairline value={progress} stepTotal={displayedTask.stepTotal} status={displayedTask.status} quiet={quiet} />
              </span>
            </span>
          )}

          {/* Standalone Pomodoro capsule when AI is idle */}
          {showStandalonePomo && (
            <span className="ad-rise absolute inset-0 flex flex-col justify-center px-4">
              <span className="flex items-center gap-2.5">
                <span className="flex h-5 w-5 items-center justify-center">
                  <Timer className="h-4 w-4 text-[#c4b5fd]" strokeWidth={1.9} />
                </span>
                <span className="rounded-full bg-[#a78bfa]/15 px-2 py-[2px] text-[11px] font-medium text-[#ddd6fe]">
                  {pomodoro.status === 'finished' ? '计时结束' : pomodoro.status === 'paused' ? '已暂停' : pomodoro.label}
                </span>
                <span className="min-w-0 flex-1 truncate text-left text-[13px] text-white/75">
                  {pomodoro.status === 'finished'
                    ? `${pomodoro.label}已完成`
                    : isStopwatch
                      ? '正向计时'
                      : '专注沉淀'}
                </span>
                <span className="flex shrink-0 items-center gap-1.5 font-mono text-[13.5px] font-medium tabular-nums text-white/90">
                  {pomoText}
                  <ChevronDown
                    className={`h-3.5 w-3.5 text-white/40 transition-transform duration-500 ${expanded ? 'rotate-180' : ''}`}
                    strokeWidth={2}
                  />
                </span>
              </span>
              <span className="mt-1.5 block px-[2px]">
                <div className="relative h-[3.5px] w-full overflow-hidden rounded-full bg-white/[0.11]">
                  <div
                    className="absolute inset-y-0 left-0 rounded-full bg-[#a78bfa] transition-[width] duration-300"
                    style={{ width: `${pomoProgress}%`, boxShadow: '0 0 10px rgba(167,139,250,0.65)' }}
                  />
                </div>
              </span>
            </span>
          )}
        </button>

        {/* ── Expanded Multi-Task Popover ── */}
        {showPopover && (
          <div
            className="ad-drop ad-obsidian pointer-events-auto mt-3 w-[min(520px,84vw)] overflow-hidden rounded-[26px] !bg-[#0b0d13]/96 p-2"
            role="dialog"
            aria-label="灵动岛面板"
          >
            {pomoActive && (
              <div className="mb-1.5 rounded-[20px] border border-[#a78bfa]/20 bg-[#a78bfa]/[0.07] px-4 py-3.5">
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <Timer className="h-4 w-4 text-[#c4b5fd]" strokeWidth={1.9} />
                    <span className="text-[13px] font-medium text-[#ddd6fe]">
                      {pomodoro.label} · {pomodoro.status === 'finished' ? '已完成' : pomodoro.status === 'paused' ? '已暂停' : isStopwatch ? '正向计时' : '倒计时'}
                    </span>
                  </div>
                  <span className="font-mono text-[18px] font-medium tabular-nums text-white">{pomoText}</span>
                </div>
                <div className="mt-3 flex items-center gap-2">
                  {pomodoro.status === 'finished' ? (
                    <button
                      type="button"
                      onClick={() => {
                        pomodoro.dismiss();
                        if (!aiActive) setExpanded(false);
                      }}
                      className="flex h-9 items-center gap-1.5 rounded-full bg-white/[0.92] px-4 text-[12px] font-medium text-[#0b0c10]"
                    >
                      <Check className="h-3.5 w-3.5" strokeWidth={2.2} />
                      知道了
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={pomodoro.togglePause}
                      className="flex h-9 items-center gap-1.5 rounded-full bg-white/[0.12] px-3.5 text-[12px] font-medium text-white hover:bg-white/[0.18]"
                    >
                      {pomodoro.status === 'running' ? (
                        <>
                          <Pause className="h-3.5 w-3.5" /> 暂停
                        </>
                      ) : (
                        <>
                          <Play className="h-3.5 w-3.5" /> 继续
                        </>
                      )}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => {
                      if (isStopwatch) pomodoro.finishSession();
                      else pomodoro.reset();
                      if (!aiActive) setExpanded(false);
                    }}
                    className="flex h-9 items-center gap-1.5 rounded-full bg-white/[0.06] px-3.5 text-[12px] text-white/65 hover:bg-white/[0.1] hover:text-white"
                  >
                    <RotateCcw className="h-3.5 w-3.5" /> {isStopwatch ? '收存结束' : '结束'}
                  </button>
                </div>
              </div>
            )}

            {(aiActive || visibleTasks.length > 0) && (
              <>
                <div className="flex items-center justify-between px-3 pb-1.5 pt-2">
                  <span className="flex items-center gap-2 text-[12px] font-medium tracking-[0.08em] text-white/50">
                    <Sparkles className="h-3.5 w-3.5" strokeWidth={1.8} />
                    AI 任务 · {visibleTasks.length}
                  </span>
                  <button
                    type="button"
                    onClick={() => setExpanded(false)}
                    className="flex h-8 w-8 items-center justify-center rounded-full text-white/45 transition-colors hover:bg-white/[0.06] hover:text-white/80"
                    aria-label="收起"
                  >
                    <X className="h-4 w-4" strokeWidth={1.8} />
                  </button>
                </div>
                <div className="ad-no-scrollbar max-h-[60vh] space-y-1.5 overflow-y-auto">
                  {visibleTasks.map((task) => {
                    const quietTask = isQuiet(task, now);
                    const t = STATUS_TONE[task.status];
                    const p = normalizeProgress(task);
                    const st = stepText(task);
                    const el = taskElapsedText(task, now);
                    const acked = dismissed[task.id] === task.alertSeq;
                    return (
                      <div
                        key={task.id}
                        data-task-id={task.id}
                        className="rounded-[20px] border border-white/[0.05] bg-white/[0.025] px-4 py-3.5"
                      >
                        {task.phase && <PhaseRail phase={task.phase} />}
                        <div className="flex items-center gap-2">
                          <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-white/[0.06]">
                            <ProviderEmblem provider={task.provider} size={15} />
                          </span>
                          <span className="text-[12px] font-medium text-white/75">
                            {PROVIDER_LABEL[task.provider]}
                          </span>
                          <span className={`ml-auto flex items-center gap-1.5 text-[11.5px] font-medium ${quietTask ? 'text-white/55' : t.text}`}>
                            {!quietTask && <StatusGlyph status={task.status} size="sm" />}
                            {quietTask ? STATUS_LABEL.thinking : STATUS_LABEL[task.status]}
                          </span>
                        </div>
                        <p className="mt-1.5 text-[14px] leading-snug text-white/90">{task.summary}</p>
                        {task.status === 'completed' && task.touchedFiles?.length > 0 && (
                          <div className="mt-2.5">
                            <div className="mb-1.5 flex items-center justify-between gap-2 text-[11px] text-white/45">
                              <span>本次改动</span>
                              {el && <span className="font-mono tabular-nums">耗时 {el}</span>}
                            </div>
                            <ul className="flex flex-wrap gap-1.5">
                              {task.touchedFiles.slice(0, 6).map((file, index) => (
                                <li key={`${file}-${index}`} title={file} className="max-w-full truncate rounded-full border border-white/[0.08] bg-white/[0.04] px-2 py-0.5 font-mono text-[11px] text-white/75">
                                  {file}
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}
                        {task.steps && task.steps.length > 0 && (
                          <ul className="mt-2.5 space-y-1.5 rounded-[14px] border border-white/[0.04] bg-black/25 px-3 py-2.5">
                            {task.steps.map((step, idx) => {
                              const done = step.status === 'done';
                              const running = step.status === 'in_progress';
                              const failed = step.status === 'failed';
                              return (
                                <li key={`${step.title}-${idx}`} className="flex items-center gap-2.5 text-[12.5px]">
                                  {done ? (
                                    <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-white/[0.08] text-[#93e3bf]">
                                      <Check className="h-2.5 w-2.5" strokeWidth={2.8} />
                                    </span>
                                  ) : running ? (
                                    <span className="relative flex h-4 w-4 shrink-0 items-center justify-center">
                                      <span className="ad-breathe-dot h-2 w-2 rounded-full bg-[#8fd0ff] shadow-[0_0_8px_rgba(120,195,255,0.7)]" />
                                    </span>
                                  ) : failed ? (
                                    <span className="h-2 w-2 shrink-0 rounded-full bg-[#f27a8f]" />
                                  ) : (
                                    <span className="ml-0.5 h-3 w-3 shrink-0 rounded-full border border-white/25" />
                                  )}
                                  <span
                                    className={`truncate ${
                                      done
                                        ? 'text-white/40 line-through decoration-white/20'
                                        : running
                                          ? 'font-medium text-white/95'
                                          : failed
                                            ? 'text-[#f6a3b1]'
                                            : 'text-white/50'
                                    }`}
                                  >
                                    {step.title}
                                  </span>
                                </li>
                              );
                            })}
                          </ul>
                        )}
                        {!!task.recentTrail?.length && <ActivityTrail trail={task.recentTrail} now={now} />}
                        <div className="mt-3 flex items-center gap-3">
                          <div className="flex-1">
                            <ProgressHairline value={p} stepTotal={task.stepTotal} status={task.status} quiet={quietTask} />
                          </div>
                          <span className="font-mono text-[11px] tabular-nums text-white/40">
                            {[st, task.status === 'completed' && task.touchedFiles?.length ? null : el].filter(Boolean).join(' · ')}
                          </span>
                          <button
                            type="button"
                            onClick={() => acknowledgeOrArchive(task)}
                            disabled={task.status !== 'completed' && acked && !task.needsAttention}
                            className={`flex h-9 items-center gap-1.5 rounded-full px-3.5 text-[12px] font-medium transition-all duration-500 ease-[cubic-bezier(0.22,1,0.36,1)] active:scale-95 ${
                              task.needsAttention && !acked
                                ? 'bg-white/[0.92] text-[#0b0c10] shadow-[0_6px_20px_-8px_rgba(255,255,255,0.5)]'
                                : 'bg-white/[0.06] text-white/55 hover:bg-white/[0.1]'
                            }`}
                          >
                            <Check className="h-3.5 w-3.5" strokeWidth={2.2} />
                            {task.status === 'completed' ? '归档' : task.needsAttention && !acked ? '确认' : '已读'}
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </>
  );
}
