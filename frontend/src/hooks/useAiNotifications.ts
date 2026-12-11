import { useCallback, useEffect, useRef, useState } from 'react';
import type { AiProvider, AiTaskState, AiTaskStatus } from '../types/airdesk';

export type AiAlertMode = 'notify' | 'both' | 'island';

export type AlertableAiStatus = Extract<AiTaskStatus, 'completed' | 'waiting_user' | 'error'>;

export interface AiNativeNotificationPayload {
  id: string;
  provider: AiProvider;
  label: string;
  status: AlertableAiStatus;
  summary: string;
  alertSeq: number;
  updatedAt: number;
  changedFilesCount: number;
}

export interface UseAiNotificationsOptions {
  tasks: AiTaskState[];
  hydrated: boolean;
  connected: boolean;
}

export interface UseAiNotificationsResult {
  aiAlertMode: AiAlertMode;
  setAiAlertMode: (mode: AiAlertMode) => void;
}

const AI_ALERT_MODE_KEY = 'airdesk:aiAlertMode';

const PROVIDER_LABEL: Record<AiProvider, string> = {
  antigravity: 'Antigravity',
  codex: 'Codex',
  claude: 'Claude Code',
  custom: 'Agent',
};

const STATUS_TITLE: Record<AlertableAiStatus, string> = {
  completed: '任务已完成',
  waiting_user: '等待你确认',
  error: '执行出错',
};

function isAlertableStatus(status: AiTaskStatus): status is AlertableAiStatus {
  return status === 'completed' || status === 'waiting_user' || status === 'error';
}

function isNativeApp(): boolean {
  try {
    return typeof window !== 'undefined' && Boolean(window.AirDeskNative?.isNativeApp?.());
  } catch {
    return false;
  }
}

function readInitialAiAlertMode(): AiAlertMode {
  if (typeof window === 'undefined') return 'island';
  try {
    const stored = localStorage.getItem(AI_ALERT_MODE_KEY);
    if (stored === 'notify' || stored === 'both' || stored === 'island') {
      return stored;
    }
  } catch {
    // Storage is optional.
  }
  if (isNativeApp()) return 'notify';
  try {
    if ('Notification' in window && Notification.permission === 'granted') {
      return 'both';
    }
  } catch {
    // Notification API may be unavailable or restricted.
  }
  return 'island';
}

function formatWebTitle(provider: AiProvider, status: AlertableAiStatus): string {
  const providerName = PROVIDER_LABEL[provider] ?? 'Agent';
  return `${providerName} · ${STATUS_TITLE[status]}`;
}

export function useAiNotifications({
  tasks,
  hydrated,
  connected,
}: UseAiNotificationsOptions): UseAiNotificationsResult {
  const [aiAlertMode, setAiAlertModeState] = useState<AiAlertMode>(readInitialAiAlertMode);
  const seenAlertSeqRef = useRef<Map<string, number>>(new Map());
  const hydratedRef = useRef(false);

  const setAiAlertMode = useCallback((mode: AiAlertMode) => {
    setAiAlertModeState(mode);
    try {
      localStorage.setItem(AI_ALERT_MODE_KEY, mode);
    } catch {
      // Storage is optional.
    }

    if (mode !== 'notify' && mode !== 'both') return;

    if (typeof window !== 'undefined' && window.AirDeskNative?.requestNotificationPermission) {
      try {
        window.AirDeskNative.requestNotificationPermission();
      } catch {
        // Ignore bridge errors.
      }
      return;
    }

    if (typeof window !== 'undefined' && 'Notification' in window) {
      try {
        if (Notification.permission === 'default') {
          void Promise.resolve(Notification.requestPermission()).catch(() => {});
        }
      } catch {
        // Ignore Notification permission errors in unsupported browsers.
      }
    }
  }, []);

  useEffect(() => {
    if (!hydrated || !connected) return;

    if (!hydratedRef.current) {
      hydratedRef.current = true;
      for (const task of tasks) {
        seenAlertSeqRef.current.set(task.id, task.alertSeq);
      }
      return;
    }

    for (const task of tasks) {
      if (!task.needsAttention || !isAlertableStatus(task.status)) continue;
      const prevSeq = seenAlertSeqRef.current.get(task.id) ?? 0;
      if (task.alertSeq <= prevSeq) continue;

      seenAlertSeqRef.current.set(task.id, task.alertSeq);

      if (aiAlertMode !== 'notify' && aiAlertMode !== 'both') continue;

      const changedFilesCount = Array.isArray(task.touchedFiles) ? task.touchedFiles.length : 0;

      if (typeof window !== 'undefined' && window.AirDeskNative?.notifyAgent) {
        const payload: AiNativeNotificationPayload = {
          id: task.id,
          provider: task.provider,
          label: task.label,
          status: task.status,
          summary: task.summary,
          alertSeq: task.alertSeq,
          updatedAt: task.updatedAt,
          changedFilesCount,
        };
        try {
          window.AirDeskNative.notifyAgent(JSON.stringify(payload));
        } catch {
          // Ignore native bridge delivery errors.
        }
      } else if (typeof window !== 'undefined' && 'Notification' in window) {
        try {
          if (Notification.permission === 'granted') {
            const notification = new Notification(formatWebTitle(task.provider, task.status), {
              body: task.summary || task.label,
              tag: `airdesk-${task.id}`,
            });
            notification.onclick = () => {
              try {
                window.focus();
                window.dispatchEvent(new CustomEvent('airdesk:notification-tap', { detail: { taskId: task.id } }));
              } catch {
                // Ignore focus/dispatch errors.
              }
              notification.close();
            };
          }
        } catch {
          // Ignore Web Notification construction errors (e.g. mobile browsers requiring ServiceWorker).
        }
      }
    }
  }, [tasks, hydrated, connected, aiAlertMode]);

  return { aiAlertMode, setAiAlertMode };
}
