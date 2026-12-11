import { useCallback, useEffect, useRef, useState } from 'react';
import type { AirDeskCommand, AirDeskSnapshot, ViewMode } from '../types/airdesk';
import { StaticDemoEngine } from '../demo/staticDemoEngine';

const IS_STATIC_DEMO = import.meta.env.VITE_STATIC_DEMO === '1';

const DEFAULT_SNAPSHOT: AirDeskSnapshot = {
  media: {
    isAvailable: false,
    isPlaying: false,
    title: '',
    artist: '',
    album: '',
    sourceApp: '',
    coverDataUrl: undefined,
    positionMs: 0,
    durationMs: 0,
    positionUpdatedAt: Date.now(),
    lyrics: [],
    lyricsStatus: 'none',
    volume: 60,
    isMuted: false,
  },
  ai: {
    activeTask: null,
    tasks: [],
  },
  system: {
    cpuPercent: 0,
    ramPercent: 0,
    ramUsedGb: 0,
    ramTotalGb: 0,
    gpuAvailable: false,
  },
  meta: {
    serverTimeMs: Date.now(),
    usbConnected: false,
    port: 18720,
    demoMode: false,
  },
};

function loadStored<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : fallback;
  } catch {
    return fallback;
  }
}

function useStoredBoolean(key: string) {
  const [value, setValue] = useState(() => loadStored(key, false));
  const set = useCallback((enabled: boolean) => {
    setValue(enabled);
    try {
      localStorage.setItem(key, JSON.stringify(enabled));
    } catch {
      // Storage is optional; keep the in-memory setting.
    }
  }, [key]);
  return [value, set] as const;
}

function inNightWindow() {
  const now = new Date();
  const hour = now.getHours();
  return hour > 22 || (hour === 22 && now.getMinutes() >= 30) || hour < 7;
}

export type SystemBadgeMode = 'always' | 'auto' | 'hidden';

const LAN_PIN_KEY = 'airdesk.lanPin';
const LAN_PIN_ERROR = '配对码不正确，请核对电脑菜单栏 / 托盘中的配对码';
const SYSTEM_BADGE_MODE_KEY = 'airdesk.systemBadgeMode';

type FullscreenDocument = Document & {
  webkitFullscreenElement?: Element | null;
  webkitFullscreenEnabled?: boolean;
  webkitExitFullscreen?: () => Promise<void> | void;
};

type FullscreenElement = HTMLElement & {
  webkitRequestFullscreen?: () => Promise<void> | void;
};

function readUrlPin(): string {
  try {
    return new URLSearchParams(window.location.search).get('pin')?.trim() ?? '';
  } catch {
    return '';
  }
}

function stripUrlPin(): void {
  try {
    const params = new URLSearchParams(window.location.search);
    if (!params.has('pin')) return;
    params.delete('pin');
    const nextSearch = params.toString();
    const nextUrl = `${window.location.pathname}${nextSearch ? `?${nextSearch}` : ''}${window.location.hash}`;
    window.history.replaceState(window.history.state, '', nextUrl);
  } catch {
    // History API is optional in restricted environments.
  }
}

function detectAppleMobile(): boolean {
  if (typeof navigator === 'undefined') return false;
  const ua = navigator.userAgent || '';
  if (/iPad|iPhone|iPod/i.test(ua)) return true;
  // iPadOS 13+ Safari identifies as Macintosh with multi-touch support.
  return navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1;
}

function detectStandalonePwa(): boolean {
  if (typeof window === 'undefined') return false;
  const nav = navigator as Navigator & { standalone?: boolean };
  return nav.standalone === true || Boolean(window.matchMedia?.('(display-mode: standalone)').matches);
}

function getFullscreenElement(): Element | null {
  if (typeof document === 'undefined') return null;
  const doc = document as FullscreenDocument;
  return doc.fullscreenElement ?? doc.webkitFullscreenElement ?? null;
}

function detectCanFullscreen(isStandalonePwa: boolean): boolean {
  if (isStandalonePwa || typeof document === 'undefined') return false;
  const doc = document as FullscreenDocument;
  const el = document.documentElement as FullscreenElement;
  const standardSupported = doc.fullscreenEnabled !== false && typeof el.requestFullscreen === 'function';
  const webkitSupported = doc.webkitFullscreenEnabled !== false && typeof el.webkitRequestFullscreen === 'function';
  return standardSupported || webkitSupported;
}

function readSystemBadgeMode(): SystemBadgeMode {
  try {
    const mode = localStorage.getItem(SYSTEM_BADGE_MODE_KEY);
    if (mode === 'always' || mode === 'auto' || mode === 'hidden') return mode;
    if (localStorage.getItem('airdesk.showSystemBadge') === 'false' ||
        localStorage.getItem('airdesk:showSystemBadge') === 'false') return 'hidden';
  } catch {
    // Storage is optional.
  }
  return 'always';
}

function withPin(url: string, pin: string) {
  if (!pin) return url;
  const [path, hash] = url.split('#', 2);
  return `${path}${path.includes('?') ? '&' : '?'}pin=${encodeURIComponent(pin)}${hash === undefined ? '' : `#${hash}`}`;
}

export interface UseAirDeskResult {
  snapshot: AirDeskSnapshot;
  hydrated: boolean;
  connected: boolean;
  livePositionMs: number;
  viewMode: ViewMode;
  setViewMode: (mode: ViewMode) => void;
  dimLevel: number;
  setDimLevel: (level: number) => void;
  pureFocus: boolean;
  setPureFocus: (enabled: boolean) => void;
  autoNightDim: boolean;
  setAutoNightDim: (enabled: boolean) => void;
  effectiveDimLevel: number;
  systemBadgeMode: SystemBadgeMode;
  setSystemBadgeMode: (mode: SystemBadgeMode) => void;
  lanAuthRequired: boolean;
  lanAuthError: string | null;
  submitLanPin: (pin: string) => Promise<boolean>;
  postControl: (cmd: AirDeskCommand, signal?: AbortSignal) => Promise<Response>;
  showTranslation: boolean;
  setShowTranslation: (show: boolean) => void;
  lyricOffsetMs: number;
  setLyricOffsetMs: (ms: number) => void;
  lyricRhythm: boolean;
  setLyricRhythm: (enabled: boolean) => void;
  isFullscreen: boolean;
  canFullscreen: boolean;
  toggleFullscreen: () => void;
  isAppleMobile: boolean;
  isStandalonePwa: boolean;
  wakeLockActive: boolean;
  sendCommand: (cmd: AirDeskCommand) => void;
}

export const DEFAULT_LYRIC_OFFSET_MS = 350;

export function useAirDesk(): UseAirDeskResult {
  const staticEngineRef = useRef<StaticDemoEngine | null>(IS_STATIC_DEMO ? new StaticDemoEngine() : null);
  const [snapshot, setSnapshot] = useState<AirDeskSnapshot>(() =>
    staticEngineRef.current ? staticEngineRef.current.snapshot() : DEFAULT_SNAPSHOT,
  );
  const [hydrated, setHydrated] = useState(IS_STATIC_DEMO);
  const [connected, setConnected] = useState(IS_STATIC_DEMO);

  useEffect(() => {
    if (IS_STATIC_DEMO) return;
    const id = window.setTimeout(() => setHydrated(true), 800);
    return () => window.clearTimeout(id);
  }, []);
  const [livePositionMs, setLivePositionMs] = useState(() =>
    staticEngineRef.current ? snapshot.media.positionMs : 0,
  );
  const initialUrlPinRef = useRef<string | null>(null);
  if (initialUrlPinRef.current === null) {
    initialUrlPinRef.current = IS_STATIC_DEMO ? '' : readUrlPin();
  }
  const [urlPinPending, setUrlPinPending] = useState(() => Boolean(initialUrlPinRef.current));
  const [lanPin, setLanPin] = useState(() => {
    try { return localStorage.getItem(LAN_PIN_KEY) ?? ''; } catch { return ''; }
  });
  const [lanAuthRequired, setLanAuthRequired] = useState(false);
  const [lanAuthError, setLanAuthError] = useState<string | null>(null);
  const [isAppleMobile] = useState(detectAppleMobile);
  const [isStandalonePwa, setIsStandalonePwa] = useState(detectStandalonePwa);
  const canFullscreen = detectCanFullscreen(isStandalonePwa);

  const [viewMode, setViewModeState] = useState<ViewMode>(() =>
    loadStored<ViewMode>('airdesk:viewMode', 'auto')
  );
  const [dimLevel, setDimLevelState] = useState<number>(() =>
    loadStored<number>('airdesk:dimLevel', 0)
  );
  const [pureFocus, setPureFocus] = useStoredBoolean('airdesk:pureFocus');
  const [autoNightDim, setAutoNightDim] = useStoredBoolean('airdesk:autoNightDim');
  const [isNightWindow, setIsNightWindow] = useState(inNightWindow);
  const effectiveDimLevel = Math.max(dimLevel, autoNightDim && isNightWindow ? 0.32 : 0);
  useEffect(() => {
    const id = window.setInterval(() => setIsNightWindow(inNightWindow()), 60_000);
    return () => window.clearInterval(id);
  }, []);

  const [systemBadgeMode, setSystemBadgeMode] = useState(readSystemBadgeMode);
  useEffect(() => {
    try {
      localStorage.setItem(SYSTEM_BADGE_MODE_KEY, systemBadgeMode);
    } catch {
      // Storage is optional.
    }
  }, [systemBadgeMode]);
  const [showTranslation, setShowTranslationState] = useState<boolean>(() =>
    loadStored<boolean>('airdesk:showTranslation', true)
  );
  const [lyricOffsetMs, setLyricOffsetMsState] = useState<number>(() =>
    loadStored<number>('airdesk:lyricOffsetMs', DEFAULT_LYRIC_OFFSET_MS)
  );
  const [lyricRhythm, setLyricRhythmState] = useState<boolean>(() =>
    loadStored<boolean>('airdesk:lyricRhythm', true)
  );
  const [isFullscreen, setIsFullscreen] = useState<boolean>(
    () => Boolean(getFullscreenElement())
  );
  const [wakeLockActive, setWakeLockActive] = useState(false);

  const wsRef = useRef<WebSocket | null>(null);
  const initialBuildIdRef = useRef('');
  const reloadingRef = useRef(false);
  const mediaRef = useRef(snapshot.media);
  const serverPositionRef = useRef(0);
  const livePosRef = useRef(0);
  const trackKeyRef = useRef('');

  const setViewMode = useCallback((mode: ViewMode) => {
    setViewModeState(mode);
    try {
      localStorage.setItem('airdesk:viewMode', JSON.stringify(mode));
    } catch {
      // ignore storage errors
    }
  }, []);

  const setDimLevel = useCallback((level: number) => {
    const clamped = Math.max(0, Math.min(0.75, level));
    setDimLevelState(clamped);
    try {
      localStorage.setItem('airdesk:dimLevel', JSON.stringify(clamped));
    } catch {
      // ignore
    }
  }, []);

  const submitLanPin = useCallback(async (pin: string) => {
    const trimmed = pin.trim();
    setLanAuthError(null);
    try {
      const response = await fetch(`/api/lan-status?pin=${encodeURIComponent(trimmed)}`, { cache: 'no-store' });
      if (response.ok && (await response.json()).authorized === true) {
        try { localStorage.setItem(LAN_PIN_KEY, trimmed); } catch { /* Storage is optional. */ }
        setLanPin(trimmed);
        setLanAuthRequired(false);
        return true;
      }
    } catch {
      // Keep the overlay open so the PIN can be retried.
    }
    setLanAuthError(LAN_PIN_ERROR);
    return false;
  }, []);

  // One-scan QR PIN auto-pairing: validate ?pin=... once and immediately strip it from the URL.
  useEffect(() => {
    if (IS_STATIC_DEMO) {
      setUrlPinPending(false);
      return;
    }
    stripUrlPin();
    const urlPin = initialUrlPinRef.current;
    if (!urlPin) {
      setUrlPinPending(false);
      return;
    }
    let cancelled = false;
    void submitLanPin(urlPin).then((ok) => {
      if (cancelled) return;
      if (!ok) {
        setLanAuthRequired(true);
      }
      setUrlPinPending(false);
    });
    return () => {
      cancelled = true;
    };
  }, [submitLanPin]);

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return;
    const mql = window.matchMedia('(display-mode: standalone)');
    const onChange = () => setIsStandalonePwa(detectStandalonePwa());
    onChange();
    if (typeof mql.addEventListener === 'function') {
      mql.addEventListener('change', onChange);
      return () => mql.removeEventListener('change', onChange);
    }
    mql.addListener?.(onChange);
    return () => mql.removeListener?.(onChange);
  }, []);

  const setShowTranslation = useCallback((show: boolean) => {
    setShowTranslationState(show);
    try {
      localStorage.setItem('airdesk:showTranslation', JSON.stringify(show));
    } catch {
      // ignore
    }
  }, []);

  const setLyricOffsetMs = useCallback((ms: number) => {
    const clamped = Math.max(-5000, Math.min(5000, Math.round(ms)));
    setLyricOffsetMsState(clamped);
    try {
      localStorage.setItem('airdesk:lyricOffsetMs', JSON.stringify(clamped));
    } catch {
      // ignore
    }
  }, []);

  const setLyricRhythm = useCallback((enabled: boolean) => {
    setLyricRhythmState(enabled);
    try {
      localStorage.setItem('airdesk:lyricRhythm', JSON.stringify(enabled));
    } catch {
      // ignore
    }
  }, []);

  // HTTP bootstrap also detects PIN rejection when a browser reports a refused WS upgrade as 1006.
  useEffect(() => {
    if (lanAuthRequired || urlPinPending) return;
    let stopped = false;
    let attempt = 0;
    let reconnectTimer: number | undefined;
    let snapshotRequest: AbortController | undefined;
    let lastMessageAt = 0;
    let watchdog: number | undefined;

    const stop = () => {
      stopped = true;
      window.clearTimeout(reconnectTimer);
      window.clearInterval(watchdog);
      snapshotRequest?.abort();
      const ws = wsRef.current;
      wsRef.current = null;
      ws?.close();
    };

    const requirePin = () => {
      stop();
      setConnected(false);
      setLanAuthRequired(true);
    };

    const applySnapshot = (data: AirDeskSnapshot, interpolate = true) => {
      if (!data?.media || !data.ai || !data.system || !data.meta) return false;
      const buildId = data.meta.buildId;
      if (typeof buildId === 'string' && buildId) {
        if (!initialBuildIdRef.current) {
          initialBuildIdRef.current = buildId;
        } else if (initialBuildIdRef.current !== buildId && !reloadingRef.current) {
          reloadingRef.current = true;
          window.location.reload();
          return false;
        }
      }

      const receivedAt = Date.now();
      const prevMedia = mediaRef.current;
      const nextKey = `${data.media.title}|${data.media.artist}|${data.media.durationMs}`;
      const samePlayingTrack = nextKey === trackKeyRef.current && prevMedia.isPlaying && data.media.isPlaying;
      const estimatedPos = Math.min(
        prevMedia.durationMs > 0 ? prevMedia.durationMs : Number.MAX_SAFE_INTEGER,
        prevMedia.positionMs + Math.max(0, receivedAt - prevMedia.positionUpdatedAt),
      );
      // Preserve interpolation on minor poll jitter; render real seeks and track changes immediately.
      const keepAnchor = interpolate && samePlayingTrack && Math.abs(data.media.positionMs - estimatedPos) < 450;
      const anchorPos = keepAnchor ? estimatedPos : data.media.positionMs;
      trackKeyRef.current = nextKey;
      serverPositionRef.current = data.media.positionMs;

      const { coverDataUrl } = data.media;
      const media = {
        ...data.media,
        coverDataUrl: coverDataUrl?.startsWith('/api/cover/') ? withPin(coverDataUrl, lanPin) : coverDataUrl,
        positionMs: anchorPos,
        positionUpdatedAt: receivedAt,
      };
      mediaRef.current = media;
      setSnapshot({ ...data, media });
      setHydrated(true);
      if (!keepAnchor && anchorPos !== livePosRef.current) {
        livePosRef.current = anchorPos;
        setLivePositionMs(anchorPos);
      }
      return true;
    };

    const connect = () => {
      if (stopped) return;
      snapshotRequest?.abort();
      const request = new AbortController();
      snapshotRequest = request;
      let receivedFrame = false;
      void fetch('/api/snapshot', {
        cache: 'no-store',
        headers: lanPin ? { 'X-AirDesk-Pin': lanPin } : undefined,
        signal: request.signal,
      }).then(async (response) => {
        if (stopped || request.signal.aborted) return;
        if (response.status === 401) {
          requirePin();
        } else if (response.ok && !receivedFrame) {
          const data = await response.json() as AirDeskSnapshot;
          if (!stopped && !request.signal.aborted && !receivedFrame) applySnapshot(data, false);
        }
      }).catch(() => { /* The WebSocket retry also retries the snapshot. */ });

      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(withPin(`${protocol}//${window.location.host}/ws`, lanPin));
      wsRef.current = ws;
      lastMessageAt = Date.now();

      ws.onopen = () => {
        if (stopped || wsRef.current !== ws) return;
        lastMessageAt = Date.now();
        watchdog = window.setInterval(() => {
          if (wsRef.current === ws && ws.readyState === WebSocket.OPEN && Date.now() - lastMessageAt > 8000) {
            reconnectNow();
          }
        }, 3000);
      };

      ws.onmessage = (event) => {
        if (stopped || wsRef.current !== ws) return;
        lastMessageAt = Date.now();
        try {
          if (applySnapshot(JSON.parse(event.data) as AirDeskSnapshot)) {
            receivedFrame = true;
            attempt = 0;
            setConnected(true);
          }
        } catch {
          // Ignore malformed frames.
        }
      };

      ws.onclose = (event) => {
        if (stopped || wsRef.current !== ws) return;
        window.clearInterval(watchdog);
        wsRef.current = null;
        setConnected(false);
        if (event.code === 4401) {
          requirePin();
          return;
        }
        const delay = Math.min(4000, 600 + attempt * 500);
        attempt += 1;
        reconnectTimer = window.setTimeout(connect, delay);
      };
    };

    const reconnectNow = () => {
      if (stopped) return;
      window.clearTimeout(reconnectTimer);
      window.clearInterval(watchdog);
      const ws = wsRef.current;
      wsRef.current = null;
      setConnected(false);
      // Don't wait for a close handshake on a half-open socket.
      ws?.close();
      connect();
    };

    const recoverConnection = () => {
      const ws = wsRef.current;
      if (!ws || ws.readyState >= WebSocket.CLOSING || Date.now() - lastMessageAt > 5000) {
        reconnectNow();
      }
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') recoverConnection();
    };

    if (IS_STATIC_DEMO) {
      const engine = staticEngineRef.current;
      if (engine) {
        const snap = engine.snapshot();
        mediaRef.current = snap.media;
        serverPositionRef.current = snap.media.positionMs;
        livePosRef.current = snap.media.positionMs;
        setSnapshot(snap);
        setLivePositionMs(snap.media.positionMs);
        setHydrated(true);
        setConnected(true);
      }
      return;
    }

    window.addEventListener('online', recoverConnection);
    document.addEventListener('visibilitychange', onVisibilityChange);
    connect();
    return () => {
      window.removeEventListener('online', recoverConnection);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      stop();
    };
  }, [lanPin, lanAuthRequired, urlPinPending]);

  const ecoMode = Boolean(snapshot.meta.tabletEcoMode);
  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle('ad-eco', ecoMode);
    return () => root.classList.remove('ad-eco');
  }, [ecoMode]);

  // Paused positions arrive via snapshots; no animation loop is needed.
  useEffect(() => {
    if (!connected) {
      livePosRef.current = serverPositionRef.current;
      setLivePositionMs(serverPositionRef.current);
      return;
    }
    if (!snapshot.media.isPlaying) return;
    let rafId = 0;
    let lastUpdate = performance.now();
    const interval = ecoMode ? 120 : 50;
    const tick = (now: number) => {
      if (now - lastUpdate >= interval) {
        const m = mediaRef.current;
        const elapsed = Math.max(0, Date.now() - m.positionUpdatedAt);
        const maxMs = m.durationMs > 0 ? m.durationMs : Number.MAX_SAFE_INTEGER;
        const next = m.durationMs > 0 || m.positionMs > 0
          ? Math.max(0, Math.min(maxMs, m.positionMs + elapsed))
          : m.positionMs;
        lastUpdate = now;
        if (next !== livePosRef.current) {
          livePosRef.current = next;
          setLivePositionMs(next);
        }
      }
      rafId = window.requestAnimationFrame(tick);
    };
    rafId = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(rafId);
  }, [connected, ecoMode, snapshot.media.isPlaying]);

  // Screen Wake Lock to prevent tablet from sleeping while docked
  useEffect(() => {
    let sentinel: WakeLockSentinel | null = null;
    let disposed = false;

    const acquire = async () => {
      if (disposed || !('wakeLock' in navigator)) return;
      try {
        sentinel = await navigator.wakeLock.request('screen');
        setWakeLockActive(true);
        sentinel.addEventListener('release', () => {
          setWakeLockActive(false);
        });
      } catch {
        setWakeLockActive(false);
      }
    };

    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        void acquire();
      }
    };

    void acquire();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      disposed = true;
      document.removeEventListener('visibilitychange', onVisibility);
      void sentinel?.release();
    };
  }, []);

  // Fullscreen listener
  useEffect(() => {
    const onFs = () => setIsFullscreen(Boolean(getFullscreenElement()));
    document.addEventListener('fullscreenchange', onFs);
    document.addEventListener('webkitfullscreenchange', onFs);
    return () => {
      document.removeEventListener('fullscreenchange', onFs);
      document.removeEventListener('webkitfullscreenchange', onFs);
    };
  }, []);

  const toggleFullscreen = useCallback(() => {
    if (!canFullscreen) return;
    const doc = document as FullscreenDocument;
    const el = document.documentElement as FullscreenElement;
    try {
      if (!getFullscreenElement()) {
        if (typeof el.requestFullscreen === 'function') {
          void Promise.resolve(el.requestFullscreen()).catch(() => {});
        } else if (typeof el.webkitRequestFullscreen === 'function') {
          void Promise.resolve(el.webkitRequestFullscreen()).catch(() => {});
        }
      } else if (typeof doc.exitFullscreen === 'function') {
        void Promise.resolve(doc.exitFullscreen()).catch(() => {});
      } else if (typeof doc.webkitExitFullscreen === 'function') {
        void Promise.resolve(doc.webkitExitFullscreen()).catch(() => {});
      }
    } catch {
      // Gracefully ignore unsupported fullscreen calls (e.g. iPadOS Safari restrictions).
    }
  }, [canFullscreen]);

  const applyStaticCommand = useCallback((cmd: AirDeskCommand): boolean => {
    const engine = staticEngineRef.current;
    if (!engine) return false;
    const ok = engine.apply(cmd);
    const next = engine.snapshot();
    mediaRef.current = next.media;
    serverPositionRef.current = next.media.positionMs;
    livePosRef.current = next.media.positionMs;
    setSnapshot(next);
    setLivePositionMs(next.media.positionMs);
    return ok;
  }, []);

  const postControl = useCallback((cmd: AirDeskCommand, signal?: AbortSignal) => {
    if (IS_STATIC_DEMO) {
      const ok = applyStaticCommand(cmd);
      return Promise.resolve(new Response(JSON.stringify({ ok, status: ok ? 'applied' : 'failed' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }));
    }
    return fetch('/api/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(lanPin ? { 'X-AirDesk-Pin': lanPin } : {}) },
      body: JSON.stringify(cmd),
      signal,
    });
  }, [applyStaticCommand, lanPin]);

  const sendCommand = useCallback((cmd: AirDeskCommand) => {
    if (IS_STATIC_DEMO) {
      applyStaticCommand(cmd);
      return;
    }
    if (lanAuthRequired || urlPinPending) return;
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(cmd));
      return;
    }
    void postControl(cmd).catch(() => {});
  }, [applyStaticCommand, lanAuthRequired, postControl, urlPinPending]);

  return {
    snapshot,
    hydrated,
    connected,
    livePositionMs,
    viewMode,
    setViewMode,
    dimLevel,
    setDimLevel,
    pureFocus,
    setPureFocus,
    autoNightDim,
    setAutoNightDim,
    effectiveDimLevel,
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
    wakeLockActive,
    sendCommand,
  };
}
