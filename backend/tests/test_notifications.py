from __future__ import annotations

import json
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from backend.collectors.ai_monitor import AiMonitor
from backend.schemas import AiEventInput, AiTaskState
from scripts import tray_macos
from scripts.tray_macos import (
    AiAlertNotifier,
    notify,
    read_ai_notifications_enabled,
    write_ai_notifications_enabled,
)


def _ns_task(
    *,
    id: str = 'task-1',
    provider: str = 'antigravity',
    label: str = '重构认证模块',
    status: str = 'working',
    summary: str = '',
    needs_attention: bool = False,
    alert_seq: int = 0,
    changed_files: list[str] | None = None,
    touched_files: list[str] | None = None,
):
    data = {
        'id': id,
        'provider': provider,
        'label': label,
        'status': status,
        'summary': summary,
        'needs_attention': needs_attention,
        'alert_seq': alert_seq,
    }
    if changed_files is not None:
        data['changed_files'] = changed_files
    if touched_files is not None:
        data['touched_files'] = touched_files
    return SimpleNamespace(**data)


# ---------------------------------------------------------------------------
# 1. AiAlertNotifier: priming, transitions, formatting, dedup, disable/enable
# ---------------------------------------------------------------------------


def test_ai_alert_notifier_primes_on_first_snapshot_without_spam():
    delivered: list[tuple[str, str, str, str | None]] = []
    notifier = AiAlertNotifier(
        enabled=True,
        sender=lambda title, body, subtitle, sound: delivered.append((title, body, subtitle, sound)),
    )

    initial_tasks = [
        _ns_task(
            id='ag-1',
            provider='antigravity',
            label='旧已完成任务',
            status='completed',
            summary='已结束',
            needs_attention=True,
            alert_seq=3,
            changed_files=['a.py'],
        ),
        _ns_task(
            id='codex-1',
            provider='codex',
            label='旧等待确认任务',
            status='waiting_user',
            summary='请确认执行',
            needs_attention=True,
            alert_seq=2,
        ),
        _ns_task(
            id='claude-1',
            provider='claude',
            label='旧失败任务',
            status='error',
            summary='测试失败',
            needs_attention=True,
            alert_seq=1,
        ),
    ]

    first_result = notifier.process_tasks(initial_tasks)
    assert first_result == []
    assert delivered == []
    assert notifier._primed is True
    assert notifier._seen == {'ag-1': 3, 'codex-1': 2, 'claude-1': 1}

    # Polling the exact same snapshot again still produces 0 notifications
    assert notifier.process_tasks(initial_tasks) == []
    assert delivered == []


def test_ai_alert_notifier_transitions_completed_waiting_error_and_provider_labels():
    delivered: list[tuple[str, str, str, str | None]] = []
    notifier = AiAlertNotifier(
        enabled=True,
        sender=lambda title, body, subtitle, sound: delivered.append((title, body, subtitle, sound)),
    )

    # Prime with working tasks
    assert notifier.process_tasks([
        _ns_task(id='t-ag', provider='antigravity', label='AirDesk 通知', status='working', alert_seq=0),
        _ns_task(id='t-codex', provider='codex', label='数据库迁移', status='working', alert_seq=0),
        _ns_task(id='t-claude', provider='claude', label='CI 构建检查', status='working', alert_seq=0),
        _ns_task(id='t-custom', provider='custom', label='自定义脚本', status='working', alert_seq=0),
    ]) == []

    # Transition to completed (with changed_files), waiting_user, error, and custom fallback body
    next_tasks = [
        _ns_task(
            id='t-ag',
            provider='antigravity',
            label='AirDesk 通知',
            status='completed',
            summary='已完成 macOS 系统通知接入',
            needs_attention=True,
            alert_seq=1,
            changed_files=['scripts/tray_macos.py', 'backend/tests/test_notifications.py'],
        ),
        _ns_task(
            id='t-codex',
            provider='codex',
            label='数据库迁移',
            status='waiting_user',
            summary='是否继续执行 schema migration？',
            needs_attention=True,
            alert_seq=2,
        ),
        _ns_task(
            id='t-claude',
            provider='claude',
            label='CI 构建检查',
            status='error',
            summary='pytest 失败：exit code 1',
            needs_attention=True,
            alert_seq=3,
        ),
        _ns_task(
            id='t-custom',
            provider='custom',
            label='自定义脚本',
            status='completed',
            summary='',
            needs_attention=True,
            alert_seq=4,
        ),
    ]

    sent = notifier.process_tasks(next_tasks)
    assert len(sent) == 4
    assert delivered == [
        (
            'Antigravity · 任务已完成',
            '已完成 macOS 系统通知接入（改动 2 个文件）',
            'AirDesk 通知',
            'Glass',
        ),
        (
            'Codex · 等待你确认',
            '是否继续执行 schema migration？',
            '数据库迁移',
            'Ping',
        ),
        (
            'Claude Code · 执行出错',
            'pytest 失败：exit code 1',
            'CI 构建检查',
            'Basso',
        ),
        (
            'Agent · 任务已完成',
            '自定义脚本',
            '自定义脚本',
            'Glass',
        ),
    ]
    assert sent[0]['task_id'] == 't-ag'
    assert sent[0]['sound'] == 'Glass'
    assert sent[1]['sound'] == 'Ping'
    assert sent[2]['sound'] == 'Basso'

    # Repeating the exact same alert_seq does NOT re-fire
    assert notifier.process_tasks(next_tasks) == []
    assert len(delivered) == 4


def test_ai_alert_notifier_re_fires_only_when_alert_seq_increments():
    delivered: list[tuple[str, str, str, str | None]] = []
    notifier = AiAlertNotifier(
        enabled=True,
        sender=lambda title, body, subtitle, sound: delivered.append((title, body, subtitle, sound)),
    )

    # Prime empty
    assert notifier.process_tasks([]) == []

    task_v1 = AiTaskState(
        id='codex:session-1',
        provider='codex',
        label='修复 WebSocket 重连',
        status='waiting_user',
        summary='需要确认端口配置',
        touched_files=['backend/main.py'],
        updated_at=1_730_000_000_000,
        needs_attention=True,
        alert_seq=1,
    )
    assert len(notifier.process_tasks([task_v1])) == 1
    assert delivered[-1] == (
        'Codex · 等待你确认',
        '需要确认端口配置（改动 1 个文件）',
        '修复 WebSocket 重连',
        'Ping',
    )

    # Same alert_seq -> ignored
    assert notifier.process_tasks([task_v1]) == []
    assert len(delivered) == 1

    # Incremented alert_seq on the same task.id -> fires again!
    task_v2 = task_v1.model_copy(update={
        'status': 'completed',
        'summary': '已修复并验证通过',
        'touched_files': ['backend/main.py', 'backend/tests/test_backend.py', 'frontend/src/App.tsx'],
        'alert_seq': 2,
        'needs_attention': True,
    })
    sent_v2 = notifier.process_tasks([task_v2])
    assert len(sent_v2) == 1
    assert delivered[-1] == (
        'Codex · 任务已完成',
        '已修复并验证通过（改动 3 个文件）',
        '修复 WebSocket 重连',
        'Glass',
    )


def test_ai_alert_notifier_ignores_non_attention_and_non_terminal_statuses():
    delivered: list[tuple[str, str, str, str | None]] = []
    notifier = AiAlertNotifier(
        enabled=True,
        sender=lambda title, body, subtitle, sound: delivered.append((title, body, subtitle, sound)),
    )
    notifier.process_tasks([])

    tasks = [
        _ns_task(
            id='t-no-attn',
            provider='antigravity',
            label='已确认任务',
            status='completed',
            summary='done',
            needs_attention=False,
            alert_seq=1,
        ),
        _ns_task(
            id='t-working',
            provider='codex',
            label='正在编辑代码',
            status='working',
            summary='editing',
            needs_attention=True,
            alert_seq=2,
        ),
        _ns_task(
            id='t-thinking',
            provider='claude',
            label='思考中',
            status='thinking',
            summary='thinking',
            needs_attention=True,
            alert_seq=3,
        ),
        _ns_task(
            id='t-idle',
            provider='custom',
            label='空闲',
            status='idle',
            summary='idle',
            needs_attention=True,
            alert_seq=4,
        ),
        _ns_task(
            id='t-seq-zero',
            provider='antigravity',
            label='无序号任务',
            status='completed',
            summary='done',
            needs_attention=True,
            alert_seq=0,
        ),
    ]

    assert notifier.process_tasks(tasks) == []
    assert delivered == []


def test_ai_alert_notifier_disabled_suppresses_while_advancing_seen():
    delivered: list[tuple[str, str, str, str | None]] = []
    notifier = AiAlertNotifier(
        enabled=False,
        sender=lambda title, body, subtitle, sound: delivered.append((title, body, subtitle, sound)),
    )

    # Prime empty
    assert notifier.process_tasks([]) == []

    # Alert arrives while disabled -> suppressed, but _seen advances to 1
    stale_task = _ns_task(
        id='t-muted',
        provider='claude',
        label='后台构建',
        status='completed',
        summary='构建完成',
        needs_attention=True,
        alert_seq=1,
    )
    assert notifier.process_tasks([stale_task]) == []
    assert delivered == []
    assert notifier._seen['t-muted'] == 1

    # Re-enabling must NOT replay the old alert_seq=1
    notifier.enabled = True
    assert notifier.process_tasks([stale_task]) == []
    assert delivered == []

    # A brand new alert_seq=2 after re-enabling DOES fire
    fresh_task = _ns_task(
        id='t-muted',
        provider='claude',
        label='后台构建',
        status='error',
        summary='部署脚本报错',
        needs_attention=True,
        alert_seq=2,
    )
    sent = notifier.process_tasks([fresh_task])
    assert len(sent) == 1
    assert delivered == [('Claude Code · 执行出错', '部署脚本报错', '后台构建', 'Basso')]


def test_ai_alert_notifier_integrates_with_ai_monitor_lifecycle():
    delivered: list[tuple[str, str, str, str | None]] = []
    notifier = AiAlertNotifier(
        enabled=True,
        sender=lambda title, body, subtitle, sound: delivered.append((title, body, subtitle, sound)),
    )
    monitor = AiMonitor()

    # Prime on initial empty monitor snapshot
    assert notifier.process_tasks(monitor.snapshot().tasks) == []

    # Working event -> no alert
    monitor.ingest_event(AiEventInput(
        id='claude-hook:s1',
        provider='claude',
        label='AirDesk',
        status='working',
        summary='运行 pytest',
    ))
    assert notifier.process_tasks(monitor.snapshot().tasks) == []

    # Completed event -> fires once with Glass
    monitor.ingest_event(AiEventInput(
        id='claude-hook:s1',
        provider='claude',
        label='AirDesk',
        status='completed',
        summary='全部测试通过',
    ))
    assert len(notifier.process_tasks(monitor.snapshot().tasks)) == 1
    assert delivered[-1] == ('Claude Code · 任务已完成', '全部测试通过', 'AirDesk', 'Glass')

    # Repeated poll & acknowledge -> no duplicate alert
    assert notifier.process_tasks(monitor.snapshot().tasks) == []
    assert monitor.acknowledge('claude-hook:s1') is True
    assert notifier.process_tasks(monitor.snapshot().tasks) == []

    # Subsequent waiting_user transition -> new alert_seq -> fires with Ping
    monitor.ingest_event(AiEventInput(
        id='claude-hook:s1',
        provider='claude',
        label='AirDesk',
        status='waiting_user',
        summary='等待批准 git push',
    ))
    assert len(notifier.process_tasks(monitor.snapshot().tasks)) == 1
    assert delivered[-1] == ('Claude Code · 等待你确认', '等待批准 git push', 'AirDesk', 'Ping')


# ---------------------------------------------------------------------------
# 2. Settings persistence: read_ai_notifications_enabled / write_ai_notifications_enabled
# ---------------------------------------------------------------------------


def test_ai_notifications_settings_persistence_and_sibling_preservation(tmp_path):
    settings_path = tmp_path / 'nested' / 'settings.json'

    # Default is True when file does not exist yet
    assert read_ai_notifications_enabled(settings_path) is True

    # Sibling keys such as lan_enabled & preferred_source are preserved across atomic writes
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps({'lan_enabled': False, 'preferred_source': 'com.apple.Music'}, ensure_ascii=False),
        encoding='utf-8',
    )

    write_ai_notifications_enabled(False, settings_path)
    saved = json.loads(settings_path.read_text(encoding='utf-8'))
    assert saved == {
        'lan_enabled': False,
        'preferred_source': 'com.apple.Music',
        'ai_notifications_enabled': False,
    }
    assert read_ai_notifications_enabled(settings_path) is False

    write_ai_notifications_enabled(True, settings_path)
    saved_after = json.loads(settings_path.read_text(encoding='utf-8'))
    assert saved_after == {
        'lan_enabled': False,
        'preferred_source': 'com.apple.Music',
        'ai_notifications_enabled': True,
    }
    assert read_ai_notifications_enabled(settings_path) is True

    # Corrupted / non-boolean values gracefully fall back to default True
    settings_path.write_text('{not valid json', encoding='utf-8')
    assert read_ai_notifications_enabled(settings_path) is True

    settings_path.write_text(json.dumps({'ai_notifications_enabled': 'yes'}), encoding='utf-8')
    assert read_ai_notifications_enabled(settings_path) is True

    settings_path.write_text(json.dumps({'ai_notifications_enabled': 0}), encoding='utf-8')
    assert read_ai_notifications_enabled(settings_path) is True


# ---------------------------------------------------------------------------
# 3. notify(): safe osascript `on run argv` command building (injection-proof)
# ---------------------------------------------------------------------------


def test_notify_builds_safe_osascript_argv_with_special_characters(monkeypatch):
    captured: list[tuple[list[str], dict]] = []

    def fake_popen(cmd, **kwargs):
        captured.append((list(cmd), kwargs))
        return SimpleNamespace(pid=12345)

    monkeypatch.setattr(tray_macos.subprocess, 'Popen', fake_popen)

    tricky_title = '-e "Antigravity" \'quote\' \\ end run'
    tricky_message = 'Line 1: "hello"\nLine 2: $(rm -rf /) `whoami` & display dialog "pwned"'
    tricky_subtitle = 'Sub "quoted"\nwith \\ slash'

    notify(tricky_title, tricky_message, subtitle=tricky_subtitle, sound='Glass')

    assert len(captured) == 1
    cmd, kwargs = captured[0]
    assert cmd[:2] == ['osascript', '-e']
    script = cmd[2]
    assert 'on run argv' in script
    assert 'display notification' in script
    # User-controlled strings must NEVER be interpolated into the AppleScript body
    assert 'pwned' not in script
    assert 'whoami' not in script
    assert 'Antigravity' not in script
    assert 'Glass' not in script

    # Exact positional arguments after `--` guard
    assert cmd[3] == '--'
    assert cmd[4:] == [tricky_title, tricky_message, tricky_subtitle, 'Glass']
    assert kwargs['stdin'] == subprocess.DEVNULL
    assert kwargs['stdout'] == subprocess.DEVNULL
    assert kwargs['stderr'] == subprocess.DEVNULL


def test_notify_optional_subtitle_and_sound_and_default_notifier_sender(monkeypatch):
    captured: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        captured.append(list(cmd))
        return SimpleNamespace(pid=1)

    monkeypatch.setattr(tray_macos.subprocess, 'Popen', fake_popen)

    # Without subtitle/sound -> passes empty strings in argv[3], argv[4]
    notify('AirDesk', '已就绪')
    assert captured[-1][3:] == ['--', 'AirDesk', '已就绪', '', '']

    # AiAlertNotifier default sender routes through notify() with exact sound
    notifier = AiAlertNotifier(enabled=True)
    notifier.process_tasks([])
    notifier.process_tasks([
        _ns_task(
            id='t-sound',
            provider='codex',
            label='修复测试',
            status='error',
            summary='AssertionError: boom',
            needs_attention=True,
            alert_seq=1,
        ),
    ])
    assert captured[-1][3:] == [
        '--',
        'Codex · 执行出错',
        'AssertionError: boom',
        '修复测试',
        'Basso',
    ]


def test_notify_swallows_subprocess_oserror_cleanly(monkeypatch):
    def raise_missing(*args, **kwargs):
        raise FileNotFoundError('osascript not found')

    monkeypatch.setattr(tray_macos.subprocess, 'Popen', raise_missing)
    # Must never raise even on platforms without osascript (e.g., Windows)
    notify('AirDesk', 'test', subtitle='sub', sound='Ping')


@pytest.mark.skipif(
    sys.platform != 'darwin' or shutil.which('osacompile') is None,
    reason='osacompile syntax verification requires macOS',
)
def test_notify_applescript_compiles_cleanly_on_macos(tmp_path):
    compiled = tmp_path / 'notify.scpt'
    res = subprocess.run(
        ['osacompile', '-o', str(compiled), '-e', tray_macos._APPLESCRIPT_NOTIFY],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert compiled.is_file()
