from __future__ import annotations

import argparse
import asyncio
import atexit
import json
import logging
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - allow importing pure-Python helpers on Windows
    fcntl = None  # type: ignore[assignment]

from PIL import Image, ImageDraw

ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))
CACHE_DIR = ROOT / 'backend' / '.cache'
LOG_PATH = CACHE_DIR / 'airdesk_tray.log'
SETTINGS_PATH = CACHE_DIR / 'settings.json'
ICON_PATH = CACHE_DIR / 'airdesk_menubar_template.png'
LAUNCH_AGENT_LABEL = 'com.airdesk.companion'
LAUNCH_AGENT_PATH = Path.home() / 'Library' / 'LaunchAgents' / f'{LAUNCH_AGENT_LABEL}.plist'
LOG = logging.getLogger(__name__)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def macos_source_snapshot(root: Path = ROOT) -> dict[str, int]:
    ignored = {'tests', '.venv', '.cache', 'tools', '__pycache__'}
    snapshot: dict[str, int] = {}

    def source_paths():
        backend_dir = root / 'backend'
        if backend_dir.is_dir():
            for directory, dirs, files in os.walk(backend_dir):
                dirs[:] = [name for name in dirs if name not in ignored]
                for name in files:
                    if name.endswith('.py'):
                        yield Path(directory) / name
        yield root / 'scripts' / 'tray_airdesk.py'
        yield root / 'scripts' / 'tray_macos.py'

    for path in source_paths():
        try:
            snapshot[path.relative_to(root).as_posix()] = path.stat().st_mtime_ns
        except FileNotFoundError:
            continue
    return snapshot


def configure_stdio(log_path: Path = LOG_PATH) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if log_path.stat().st_size > 1024**2:
            log_path.write_bytes(b'')
    except FileNotFoundError:
        pass

    handler = logging.FileHandler(log_path, encoding='utf-8', errors='backslashreplace')
    logging.basicConfig(
        handlers=[handler],
        level=logging.INFO,
        force=True,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    )


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='wb', delete=False, dir=path.parent) as file:
            tmp = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _read_settings(settings_path: Path = SETTINGS_PATH) -> dict:
    try:
        data = json.loads(Path(settings_path).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def load_lan_enabled(settings_path: Path = SETTINGS_PATH, default: bool = True) -> bool:
    settings = _read_settings(settings_path)
    value = settings.get('lan_enabled')
    if isinstance(value, bool):
        return value
    return default


def save_lan_enabled(enabled: bool, settings_path: Path = SETTINGS_PATH) -> None:
    settings = _read_settings(settings_path)
    settings['lan_enabled'] = bool(enabled)
    _atomic_write_bytes(settings_path, json.dumps(settings, ensure_ascii=False).encode('utf-8'))


def read_ai_notifications_enabled(
    settings_path: Path = SETTINGS_PATH,
    default: bool = True,
) -> bool:
    settings = _read_settings(settings_path)
    value = settings.get('ai_notifications_enabled')
    if isinstance(value, bool):
        return value
    return default


def write_ai_notifications_enabled(
    enabled: bool,
    settings_path: Path = SETTINGS_PATH,
) -> None:
    settings = _read_settings(settings_path)
    settings['ai_notifications_enabled'] = bool(enabled)
    _atomic_write_bytes(settings_path, json.dumps(settings, ensure_ascii=False).encode('utf-8'))


def resolve_host(
    *,
    cli_host: str | None = None,
    local_only: bool = False,
    lan_flag: bool = False,
    settings_path: Path = SETTINGS_PATH,
) -> str:
    if local_only:
        return '127.0.0.1'
    if lan_flag:
        return '0.0.0.0'
    if cli_host:
        return cli_host
    env_host = os.getenv('AIRDESK_HOST', '').strip()
    if env_host:
        return env_host
    return '0.0.0.0' if load_lan_enabled(settings_path, default=True) else '127.0.0.1'


def render_macos_template_icon(size: int = 36) -> Image.Image:
    """Render a crisp 18pt Retina (36x36) monochrome template icon for the macOS menu bar."""
    canvas = size * 4  # 144x144 supersampling
    image = Image.new('RGBA', (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    black = (0, 0, 0, 255)

    # Outer sleek rounded frame
    pad = int(canvas * 0.08)
    draw.rounded_rectangle(
        (pad, pad, canvas - pad, canvas - pad),
        radius=int(canvas * 0.24),
        outline=black,
        width=max(4, int(canvas * 0.075)),
    )
    # Tapered AirDesk "A" arch
    pts = [
        (int(canvas * 0.27), int(canvas * 0.74)),
        (int(canvas * 0.42), int(canvas * 0.34)),
        (int(canvas * 0.50), int(canvas * 0.25)),
        (int(canvas * 0.58), int(canvas * 0.34)),
        (int(canvas * 0.73), int(canvas * 0.74)),
    ]
    draw.line(pts, fill=black, width=max(5, int(canvas * 0.095)), joint='curve')
    bar_y = int(canvas * 0.57)
    bar_h = max(4, int(canvas * 0.07))
    draw.rounded_rectangle(
        (int(canvas * 0.37), bar_y, int(canvas * 0.63), bar_y + bar_h),
        radius=bar_h // 2,
        fill=black,
    )
    return image.resize((size, size), Image.Resampling.LANCZOS)


def ensure_menubar_icon(icon_path: Path = ICON_PATH) -> Path:
    icon_path.parent.mkdir(parents=True, exist_ok=True)
    img = render_macos_template_icon(36)
    img.save(icon_path, format='PNG')
    return icon_path


def get_autostart_enabled(plist_path: Path = LAUNCH_AGENT_PATH) -> bool:
    if not plist_path.is_file():
        return False
    try:
        data = plistlib.loads(plist_path.read_bytes())
        return isinstance(data, dict) and data.get('Label') == LAUNCH_AGENT_LABEL
    except (OSError, ValueError, plistlib.InvalidFileException):
        return False


def set_autostart_enabled(
    enabled: bool,
    *,
    plist_path: Path = LAUNCH_AGENT_PATH,
    python_executable: Path | None = None,
    script_path: Path | None = None,
    working_dir: Path = ROOT,
    log_path: Path = LOG_PATH,
) -> None:
    # Manage LaunchAgent plist directly without invoking `launchctl bootout` on self.
    if not enabled:
        plist_path.unlink(missing_ok=True)
        return

    py = str((python_executable or Path(sys.executable)).resolve())
    script = str((script_path or Path(__file__).resolve()).resolve())
    plist_data = {
        'Label': LAUNCH_AGENT_LABEL,
        'ProgramArguments': [py, script],
        'WorkingDirectory': str(working_dir.resolve()),
        'RunAtLoad': True,
        'KeepAlive': False,
        'EnvironmentVariables': {
            'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin',
        },
        'StandardOutPath': str(log_path),
        'StandardErrorPath': str(log_path),
    }
    _atomic_write_bytes(plist_path, plistlib.dumps(plist_data))


@contextmanager
def _single_instance(port: int = 18720, lock_dir: Path | None = None):
    if fcntl is None:
        raise RuntimeError('_single_instance requires POSIX fcntl')
    target_dir = CACHE_DIR if lock_dir is None else lock_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    lock_path = target_dir / f'airdesk_{port}.lock'
    handle = lock_path.open('a+', encoding='utf-8')
    acquired = False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError:
            acquired = False
        if acquired:
            handle.seek(0)
            handle.truncate()
            handle.write(f'{os.getpid()}\n')
            handle.flush()
        yield acquired
    finally:
        if acquired:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _copy_to_clipboard(text: str) -> bool:
    try:
        res = subprocess.run(['pbcopy'], input=text.encode('utf-8'), timeout=3, check=False)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


_APPLESCRIPT_NOTIFY = (
    'on run argv\n'
    'set t to item 1 of argv\n'
    'set m to item 2 of argv\n'
    'set sub to item 3 of argv\n'
    'set snd to item 4 of argv\n'
    'if sub is not "" and snd is not "" then\n'
    '    display notification m with title t subtitle sub sound name snd\n'
    'else if sub is not "" then\n'
    '    display notification m with title t subtitle sub\n'
    'else if snd is not "" then\n'
    '    display notification m with title t sound name snd\n'
    'else\n'
    '    display notification m with title t\n'
    'end if\n'
    'end run'
)

_AI_PROVIDER_LABELS: dict[str, str] = {
    'antigravity': 'Antigravity',
    'codex': 'Codex',
    'claude': 'Claude Code',
    'custom': 'Agent',
}

_AI_ALERT_META: dict[str, tuple[str, str]] = {
    'completed': ('任务已完成', 'Glass'),
    'waiting_user': ('等待你确认', 'Ping'),
    'error': ('执行出错', 'Basso'),
}


_REAL_POPEN = subprocess.Popen


def _reap_process(proc: subprocess.Popen) -> None:
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def notify(
    title: str,
    message: str,
    *,
    subtitle: str = '',
    sound: str | None = None,
) -> None:
    clean_title = str(title or '').replace('\x00', '')
    clean_message = str(message or '').replace('\x00', '')
    clean_subtitle = str(subtitle or '').replace('\x00', '')
    clean_sound = str(sound).strip().replace('\x00', '') if sound else ''
    cmd = [
        'osascript',
        '-e',
        _APPLESCRIPT_NOTIFY,
        '--',
        clean_title,
        clean_message,
        clean_subtitle,
        clean_sound,
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if isinstance(proc, _REAL_POPEN):
            threading.Thread(
                target=_reap_process,
                args=(proc,),
                name='AirDesk notify reaper',
                daemon=True,
            ).start()
    except (OSError, subprocess.SubprocessError):
        pass


def _notify_macos(
    title: str,
    message: str,
    *,
    subtitle: str = '',
    sound: str | None = None,
) -> None:
    notify(title, message, subtitle=subtitle, sound=sound)


def _task_field(task, name: str, default=None):
    if isinstance(task, dict):
        return task.get(name, default)
    return getattr(task, name, default)


def _task_changed_files_count(task) -> int:
    for key in ('changed_files', 'touched_files', 'changedFiles', 'touchedFiles'):
        files = _task_field(task, key)
        if files:
            try:
                return len(files)
            except TypeError:
                pass
    for key in ('changed_files_count', 'changedFilesCount'):
        count = _task_field(task, key)
        if isinstance(count, int) and count > 0:
            return count
    return 0


def _default_ai_notify_sender(
    title: str,
    body: str,
    subtitle: str,
    sound: str | None,
) -> None:
    notify(title, body, subtitle=subtitle, sound=sound)


class AiAlertNotifier:
    """Tracks Agent task alert_seq transitions and fires macOS system notifications once per alert."""

    def __init__(
        self,
        enabled: bool = True,
        sender: Callable[[str, str, str, str | None], None] | None = None,
    ) -> None:
        self.enabled: bool = bool(enabled)
        self._sender: Callable[[str, str, str, str | None], None] = (
            sender if sender is not None else _default_ai_notify_sender
        )
        self._primed: bool = False
        self._seen: dict[str, int] = {}

    def process_tasks(self, tasks) -> list[dict]:
        items = list(tasks or ())
        if not self._primed:
            for task in items:
                task_id = _task_field(task, 'id')
                if not task_id:
                    continue
                key = str(task_id)
                raw_seq = _task_field(task, 'alert_seq')
                if raw_seq is None:
                    raw_seq = _task_field(task, 'alertSeq', 0)
                seq = int(raw_seq or 0)
                self._seen[key] = max(self._seen.get(key, 0), seq)
            self._primed = True
            return []

        sent: list[dict] = []
        for task in items:
            task_id = _task_field(task, 'id')
            if not task_id:
                continue
            key = str(task_id)
            raw_attention = _task_field(task, 'needs_attention')
            if raw_attention is None:
                raw_attention = _task_field(task, 'needsAttention', False)
            needs_attention = bool(raw_attention)
            status = str(_task_field(task, 'status', '') or '')
            meta = _AI_ALERT_META.get(status)
            raw_seq = _task_field(task, 'alert_seq')
            if raw_seq is None:
                raw_seq = _task_field(task, 'alertSeq', 0)
            alert_seq = int(raw_seq or 0)

            if not needs_attention or meta is None or alert_seq <= self._seen.get(key, 0):
                continue

            self._seen[key] = alert_seq
            if not self.enabled:
                continue

            provider = str(_task_field(task, 'provider', 'custom') or 'custom')
            provider_label = _AI_PROVIDER_LABELS.get(provider.lower(), 'Agent')
            status_text, sound = meta
            title = f'{provider_label} · {status_text}'
            label = str(_task_field(task, 'label', '') or '').strip()
            summary = str(_task_field(task, 'summary', '') or '').strip()
            subtitle = label
            body = summary or label
            changed_count = _task_changed_files_count(task)
            if changed_count > 0:
                body = f'{body}（改动 {changed_count} 个文件）'

            self._sender(title, body, subtitle, sound)
            sent.append({
                'task_id': key,
                'provider': provider,
                'status': status,
                'alert_seq': alert_seq,
                'title': title,
                'subtitle': subtitle,
                'body': body,
                'sound': sound,
            })
        return sent


def _ensure_adb_on_demand() -> Path | None:
    from backend.usb_manager import ensure_adb_installed, locate_adb

    adb = locate_adb()
    if adb is not None:
        return adb
    _notify_macos('AirDesk', '未检测到 adb，正在下载 Android Platform-Tools...')
    adb = asyncio.run(ensure_adb_installed())
    if adb is None:
        _notify_macos('AirDesk', '未能自动下载 adb，请安装 android-platform-tools 后重试。')
    return adb


def _open_on_tablet_browser(port: int, serial: str | None = None) -> None:
    from backend.usb_manager import open_tablet_browser

    adb = _ensure_adb_on_demand()
    if adb is None:
        return
    if not open_tablet_browser(adb, port, serial=serial):
        LOG.warning('Could not open AirDesk browser on tablet')
        _notify_macos('AirDesk', '未检测到已连接的 Android/鸿蒙 USB 平板。')


def _open_on_tablet_app(port: int, serial: str | None = None) -> None:
    from backend.usb_manager import open_tablet_app

    adb = _ensure_adb_on_demand()
    if adb is None:
        return
    ok, status = open_tablet_app(adb, port, auto_install=True, serial=serial)
    if not ok:
        LOG.warning('Could not open AirDesk App on tablet: %s', status)
        _notify_macos('AirDesk', f'未能启动平板 App（{status}），可改用浏览器网页模式。')


def _install_tablet_app(serial: str | None = None) -> None:
    from backend.usb_manager import install_tablet_app

    adb = _ensure_adb_on_demand()
    if adb is None:
        return
    ok, status = install_tablet_app(adb, serial=serial)
    msg = '已成功安装/更新平板端 AirDesk App。' if ok else f'安装失败：{status}'
    _notify_macos('AirDesk 平板 App', msg)
    if not ok:
        LOG.warning('AirDesk App install failed: %s', status)


_WAKE_OBSERVER_CLS = None


def _get_wake_observer_class():
    global _WAKE_OBSERVER_CLS
    if _WAKE_OBSERVER_CLS is None:
        import Foundation

        class _AirDeskWakeObserver(Foundation.NSObject):
            callback = None

            def handleWake_(self, _notification):
                cb = self.callback
                if cb is not None:
                    cb()

        _WAKE_OBSERVER_CLS = _AirDeskWakeObserver
    return _WAKE_OBSERVER_CLS


def format_menubar_status(meta, *, clients: int, lan_mode: bool, lan_pin: str) -> str:
    """Format the live macOS menu bar status line reflecting iPad native transport + LAN state."""
    ipad_connected = bool(getattr(meta, 'ipad_connected', False))
    ipad_transport = str(getattr(meta, 'ipad_transport', '') or '')
    awdl_ready = bool(getattr(meta, 'awdl_ready', False))
    usb_connected = bool(getattr(meta, 'usb_connected', False))
    device_model = getattr(meta, 'device_model', None)
    eco_applied = bool(usb_connected and getattr(meta, 'tablet_eco_applied', False))

    if ipad_connected and ipad_transport == 'usb':
        text = 'iPad 已连接 (USB 直连)'
    elif ipad_connected and ipad_transport == 'awdl':
        text = 'iPad 已连接 (隔空直连 AWDL)'
    elif awdl_ready:
        if lan_mode:
            if clients > 0:
                text = f'iPad/局域网已连接 ({clients}) · AWDL + USB 就绪 · PIN {lan_pin}'
            else:
                text = f'隔空直连 AWDL + USB 就绪 · PIN {lan_pin}'
        else:
            if clients > 0:
                text = f'校园网隐身 · 已连接 ({clients}) · AWDL + USB 就绪 · PIN {lan_pin}'
            else:
                text = f'校园网隐身 · 隔空直连 AWDL + USB 就绪 · PIN {lan_pin}'
    elif lan_mode:
        if clients > 0:
            text = f'iPad/局域网已连接 ({clients}) · PIN {lan_pin}'
        else:
            text = f'iPad/局域网已就绪 (USB 待命) · PIN {lan_pin}'
    else:
        if clients > 0:
            text = f'校园网隐身 · 本机/USB 已连接 ({clients}) · PIN {lan_pin}'
        else:
            text = f'校园网隐身 · iPad USB 待命 · PIN {lan_pin}'

    if usb_connected:
        model = f' ({device_model})' if device_model else ''
        text += f' · Android USB{model}' + (' · 省电中' if eco_applied else '')
    return text


def _run_macos_tray(
    host: str,
    port: int,
    open_browser: bool,
    *,
    restarted: bool = False,
) -> tuple[int, bool, str]:
    import AppKit
    import httpx
    import rumps
    import uvicorn
    from PyObjCTools import AppHelper

    from backend.main import create_app, discover_lan_info, get_or_create_lan_pin, is_loopback_host
    from backend.tablet_power import restore_connected_sync

    lan_mode = not is_loopback_host(host)
    lan_pin = get_or_create_lan_pin()
    local_url = f'http://127.0.0.1:{port}'
    pair_url = f'{local_url}/pair'

    os.environ['AIRDESK_PORT'] = str(port)
    os.environ['AIRDESK_HOST'] = host
    app_asgi = create_app(port=port, host=host)
    server = uvicorn.Server(
        uvicorn.Config(app_asgi, host=host, port=port, log_config=None, timeout_graceful_shutdown=1)
    )

    stopping = threading.Event()
    restart_requested = threading.Event()
    shutdown_lock = threading.Lock()
    actions_lock = threading.Lock()
    shutdown_deadline: float | None = None
    backend_loop: asyncio.AbstractEventLoop | None = None
    server_failed = False
    next_host = host

    def run_server() -> None:
        nonlocal backend_loop, server_failed

        async def serve() -> None:
            nonlocal backend_loop
            backend_loop = asyncio.get_running_loop()
            await server.serve()

        try:
            asyncio.run(serve())
        except (Exception, SystemExit):
            server_failed = True
            LOG.exception('AirDesk server stopped unexpectedly')

    server_thread = threading.Thread(target=run_server, name='AirDesk server', daemon=True)

    def stop_server() -> None:
        nonlocal shutdown_deadline
        stopping.set()
        server.should_exit = True
        if shutdown_deadline is None:
            shutdown_deadline = time.monotonic() + 7
        if server_thread.ident is not None:
            server_thread.join(max(0, shutdown_deadline - time.monotonic()))

    def start_worker(action, *args) -> None:
        def run() -> None:
            try:
                action(*args)
            except Exception:
                LOG.exception('AirDesk macOS tray action failed: %s', getattr(action, '__name__', repr(action)))

        threading.Thread(target=run, name=f'AirDesk {getattr(action, "__name__", "worker")}', daemon=True).start()

    def current_serial() -> str | None:
        state = getattr(app_asgi.state, 'airdesk', None)
        return getattr(state.usb, 'last_serial', None) if state is not None else None

    def update_eco(restore: bool) -> None:
        from backend.schemas import AirDeskCommand

        with actions_lock:
            if stopping.is_set():
                return
            state = getattr(app_asgi.state, 'airdesk', None)
            enabled = not (state.tablet_eco_mode if state is not None else False) and not restore
            try:
                with httpx.Client(timeout=30, trust_env=False) as client:
                    response = client.post(
                        f'{local_url}/api/control',
                        json={'type': 'tablet_eco_mode', 'enabled': enabled},
                    )
                    response.raise_for_status()
                    if not response.json().get('ok'):
                        raise RuntimeError('Backend rejected tablet eco command')
            except (httpx.HTTPError, ValueError, RuntimeError):
                LOG.exception('Could not dispatch tablet eco command')
                if not restore:
                    return

            if not restore or stopping.is_set():
                return
            if state is not None and backend_loop is not None and backend_loop.is_running():
                async def recover() -> None:
                    if state.tablet_eco_mode:
                        await state.command(AirDeskCommand(type='tablet_eco_mode', enabled=False))
                    async with state._eco_lock:
                        serial = state.usb.last_serial
                        if not serial or state.tablet_power.has_backup(serial):
                            await asyncio.to_thread(restore_connected_sync)

                asyncio.run_coroutine_threadsafe(recover(), backend_loop).result(timeout=30)
            else:
                restore_connected_sync()

    def quit_main_loop() -> None:
        try:
            AppHelper.callAfter(rumps.quit_application)
        except Exception:
            try:
                rumps.quit_application()
            except Exception:
                pass

    def trigger_restart(target_host: str | None = None) -> None:
        nonlocal next_host
        with shutdown_lock:
            if stopping.is_set():
                return
            if target_host is not None:
                next_host = target_host
            restart_requested.set()
            stopping.set()
            state = getattr(app_asgi.state, 'airdesk', None)
            if state is not None:
                state.skip_shutdown_restore = True
                os.environ['AIRDESK_TABLET_ECO'] = '1' if state.tablet_eco_mode else '0'

        def shutdown() -> None:
            stop_server()
            quit_main_loop()

        start_worker(shutdown)

    def trigger_quit() -> None:
        with shutdown_lock:
            if stopping.is_set():
                return
            stopping.set()

        def shutdown() -> None:
            stop_server()
            if server_thread.is_alive():
                LOG.warning('AirDesk shutdown timed out; use restore_tablet.command if restoration is incomplete')
            quit_main_loop()

        start_worker(shutdown)

    def on_copy_ipad_url(_sender) -> None:
        def copy_job() -> None:
            info = discover_lan_info(host, port)
            rec = str(info['recommendedUrl'])
            pin = str(info['pin'])
            if _copy_to_clipboard(rec):
                _notify_macos('AirDesk 已复制地址', f'{rec}  (配对码 {pin})')
            else:
                _notify_macos('AirDesk', f'复制失败，请手动打开：{rec}')

        start_worker(copy_job)

    def on_toggle_lan(sender) -> None:
        new_enabled = not lan_mode
        try:
            save_lan_enabled(new_enabled)
        except OSError:
            LOG.exception('Could not persist lan_enabled setting')
        sender.state = 1 if new_enabled else 0
        new_host = '0.0.0.0' if new_enabled else '127.0.0.1'
        _notify_macos(
            'AirDesk 网络模式切换',
            (
                '正在重启并开放局域网 0.0.0.0（支持 Safari PWA / 家庭局域网）...'
                if new_enabled
                else '正在切换为校园网隐身模式（仅本机 127.0.0.1 + AWDL / USB 直连，不向 Wi-Fi 暴露端口）...'
            ),
        )
        trigger_restart(target_host=new_host)

    ai_notifier = AiAlertNotifier(enabled=read_ai_notifications_enabled())

    def on_toggle_ai_notifications(sender) -> None:
        new_enabled = not ai_notifier.enabled
        ai_notifier.enabled = new_enabled
        try:
            write_ai_notifications_enabled(new_enabled)
        except OSError:
            LOG.exception('Could not persist ai_notifications_enabled setting')
        sender.state = 1 if new_enabled else 0

    def on_toggle_autostart(sender) -> None:
        new_state = not get_autostart_enabled()
        try:
            set_autostart_enabled(new_state)
            sender.state = 1 if new_state else 0
        except OSError:
            LOG.exception('Could not update macOS LaunchAgent autostart')

    def on_open_log(_sender) -> None:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if not LOG_PATH.exists():
            LOG_PATH.touch()
        subprocess.Popen(['open', str(LOG_PATH)])

    # Build menu items (prioritized for iPad + Mac, with Android/HarmonyOS USB in submenu)
    initial_status = (
        f'隔空直连 AWDL + USB 准备中 · PIN {lan_pin}'
        if lan_mode
        else f'校园网隐身 · AWDL / USB 准备中 · PIN {lan_pin}'
    )
    status_item = rumps.MenuItem(initial_status)
    pair_item = rumps.MenuItem('显示 iPad 配对二维码...', callback=lambda _: start_worker(webbrowser.open, pair_url))
    copy_item = rumps.MenuItem('复制 iPad 访问地址', callback=on_copy_ipad_url)
    lan_item = rumps.MenuItem('允许局域网 / Safari 网页访问 (0.0.0.0，关闭=校园网隐身)', callback=on_toggle_lan)
    lan_item.state = 1 if lan_mode else 0
    preview_item = rumps.MenuItem('本机浏览器预览', callback=lambda _: start_worker(webbrowser.open, local_url))

    eco_item = rumps.MenuItem('平板极致省电模式', callback=lambda _: start_worker(update_eco, False))
    eco_item.state = 1 if os.getenv('AIRDESK_TABLET_ECO', '1').strip().lower() not in {'0', 'false', 'off', 'no'} else 0
    usb_submenu = rumps.MenuItem('Android / 鸿蒙 USB 平板')
    usb_submenu.update([
        rumps.MenuItem('在平板打开（AirDesk App）', callback=lambda _: start_worker(_open_on_tablet_app, port, current_serial())),
        rumps.MenuItem('在平板打开（浏览器网页）', callback=lambda _: start_worker(_open_on_tablet_browser, port, current_serial())),
        rumps.MenuItem('安装 / 更新平板 AirDesk App', callback=lambda _: start_worker(_install_tablet_app, current_serial())),
        None,
        eco_item,
        rumps.MenuItem('立即恢复平板设置', callback=lambda _: start_worker(update_eco, True)),
    ])

    ai_notify_item = rumps.MenuItem('Agent 任务系统通知', callback=on_toggle_ai_notifications)
    ai_notify_item.state = 1 if ai_notifier.enabled else 0
    autostart_item = rumps.MenuItem('开机自动启动', callback=on_toggle_autostart)
    autostart_item.state = 1 if get_autostart_enabled() else 0
    log_item = rumps.MenuItem('查看运行日志', callback=on_open_log)
    restart_item = rumps.MenuItem('重启 AirDesk 服务', callback=lambda _: trigger_restart())
    quit_item = rumps.MenuItem('退出 AirDesk', callback=lambda _: trigger_quit())

    icon_file = ensure_menubar_icon()
    menu_app = rumps.App(
        'AirDesk',
        title=None,
        icon=str(icon_file),
        template=True,
        quit_button=None,
        menu=[
            status_item,
            pair_item,
            copy_item,
            lan_item,
            preview_item,
            None,
            usb_submenu,
            None,
            ai_notify_item,
            autostart_item,
            log_item,
            restart_item,
            quit_item,
        ],
    )
    menu_app._ai_notifier = ai_notifier
    if getattr(menu_app, '_icon_nsimage', None) is not None:
        menu_app._icon_nsimage.setSize_((18, 18))

    auto_reload = not getattr(sys, 'frozen', False) and os.getenv('AIRDESK_AUTO_RELOAD', '1') != '0'
    source_baseline = macos_source_snapshot(ROOT) if auto_reload else None
    source_changed_at: float | None = None

    def tick_status(_timer) -> None:
        nonlocal source_changed_at
        if stopping.is_set():
            return
        if not server_thread.is_alive():
            LOG.warning('AirDesk server thread exited; stopping menu bar app')
            rumps.quit_application()
            return
        try:
            state = getattr(app_asgi.state, 'airdesk', None)
            if state is not None:
                snap = state.snapshot()
                meta = snap.meta
                clients = len(state.subscribers)
                eco_item.state = 1 if meta.tablet_eco_mode else 0
                text = format_menubar_status(meta, clients=clients, lan_mode=lan_mode, lan_pin=lan_pin)
                if status_item.title != text:
                    status_item.title = text
                if server.started:
                    ai_notifier.process_tasks(snap.ai.tasks)
            ai_notify_item.state = 1 if ai_notifier.enabled else 0
            autostart_item.state = 1 if get_autostart_enabled() else 0
        except Exception:
            LOG.exception('Could not refresh macOS menu bar status')

        if auto_reload and source_baseline is not None:
            current_snap = macos_source_snapshot(ROOT)
            if current_snap != source_baseline:
                now = time.monotonic()
                if source_changed_at is None:
                    source_changed_at = now
                elif now - source_changed_at >= 1.0:
                    LOG.info('Backend source changed; hot-restarting macOS AirDesk...')
                    trigger_restart()
            else:
                source_changed_at = None

    status_timer = rumps.Timer(tick_status, 2.5)
    wake_observer = None

    def _on_wake() -> None:
        LOG.info('macOS woke from sleep; verifying USB/ADB state')
        state = getattr(app_asgi.state, 'airdesk', None)
        if state is not None and backend_loop is not None and backend_loop.is_running():
            asyncio.run_coroutine_threadsafe(state.usb.check(force_verify=True), backend_loop)

    def _on_signal(signum, _frame) -> None:
        LOG.info('Received signal %s; shutting down AirDesk gracefully...', signum)
        trigger_quit()

    @rumps.events.before_start
    def _before_start() -> None:
        nonlocal wake_observer
        try:
            ns_app = AppKit.NSApplication.sharedApplication()
            ns_app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
        except Exception:
            LOG.exception('Could not set NSApplicationActivationPolicyAccessory')

        try:
            signal.signal(signal.SIGTERM, _on_signal)
            signal.signal(signal.SIGINT, _on_signal)
        except (ValueError, OSError):
            pass

        try:
            wake_cls = _get_wake_observer_class()
            wake_observer = wake_cls.alloc().init()
            wake_observer.callback = _on_wake
            workspace_center = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
            workspace_center.addObserver_selector_name_object_(
                wake_observer,
                'handleWake:',
                AppKit.NSWorkspaceDidWakeNotification,
                None,
            )
        except Exception:
            LOG.exception('Could not register NSWorkspaceDidWakeNotification observer')

        status_timer.start()

        if not restarted:
            msg = (
                f'已就绪，点击顶部菜单栏图标可扫码配对 iPad（AWDL / USB / 局域网，配对码 {lan_pin}）。'
                if lan_mode
                else f'校园网隐身模式运行中（不向 Wi-Fi 暴露端口），iPad 原生壳支持 AWDL / USB 直连（配对码 {lan_pin}）。'
            )
            start_worker(_notify_macos, 'AirDesk 已启动', msg)

        if open_browser:
            def open_when_ready() -> None:
                while server_thread.is_alive() and not stopping.is_set():
                    if server.started:
                        webbrowser.open(pair_url if lan_mode else local_url)
                        return
                    stopping.wait(0.1)

            start_worker(open_when_ready)

    atexit.register(stop_server)
    try:
        server_thread.start()
        menu_app.run()
    finally:
        rumps.events.before_start.unregister(_before_start)
        status_timer.stop()
        if wake_observer is not None:
            try:
                wake_observer.callback = None
                AppKit.NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(wake_observer)
            except Exception:
                pass
        stop_server()
    return int(server_failed), restart_requested.is_set(), next_host


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run AirDesk in the macOS menu bar')
    parser.add_argument('--port', type=int, default=int(os.getenv('AIRDESK_PORT', '18720')))
    parser.add_argument('--host', default=None, help='Explicit bind host override (e.g. 0.0.0.0 or 127.0.0.1)')
    parser.add_argument('--lan', action='store_true', help='Force LAN binding (0.0.0.0)')
    parser.add_argument('--local-only', action='store_true', help='Force loopback-only binding (127.0.0.1)')
    parser.add_argument('--no-eco', action='store_true', help='Start with USB tablet eco mode disabled')
    parser.add_argument('--open-browser', action='store_true', help='Open AirDesk pairing/preview page on startup')
    parser.add_argument('--skip-adb', action='store_true', help='Accepted for CLI parity with Windows tray')
    parser.add_argument('--restore-tablet', action='store_true', help='Restore connected tablet eco settings and exit')
    parser.add_argument('--restarted', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if not 1 <= args.port <= 65535:
        parser.error('--port must be between 1 and 65535')
    if sys.platform != 'darwin':
        parser.error('scripts/tray_macos.py requires macOS')

    if args.restore_tablet:
        from backend.tablet_power import restore_connected_sync

        restored = restore_connected_sync()
        msg = f'已恢复平板设置: {", ".join(restored)}' if restored else '未检测到待恢复的平板备份（或平板未连接 USB 调试）。'
        _notify_macos('AirDesk 平板恢复', msg)
        print(msg)
        return 0

    host = resolve_host(cli_host=args.host, local_only=args.local_only, lan_flag=args.lan)

    with _single_instance(args.port) as acquired:
        if not acquired:
            if args.open_browser:
                from backend.main import is_loopback_host
                target = f'http://127.0.0.1:{args.port}/pair' if not is_loopback_host(host) else f'http://127.0.0.1:{args.port}'
                webbrowser.open(target)
            return 0
        configure_stdio(LOG_PATH)
        if args.no_eco and not args.restarted:
            os.environ['AIRDESK_TABLET_ECO'] = '0'
        try:
            exit_code, restart_requested, next_host = _run_macos_tray(
                host, args.port, args.open_browser, restarted=args.restarted,
            )
        except Exception:
            LOG.exception('Could not start the macOS AirDesk menu bar')
            return 1

    # Flock has now been cleanly released before spawning the replacement process.
    if restart_requested:
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            '--port', str(args.port),
            '--host', next_host,
            *(['--no-eco'] if args.no_eco else []),
            *(['--skip-adb'] if args.skip_adb else []),
            '--restarted',
        ]
        try:
            subprocess.Popen(command, close_fds=True, start_new_session=True)
        except OSError:
            LOG.exception('Could not relaunch the macOS AirDesk menu bar')
            return 1
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
