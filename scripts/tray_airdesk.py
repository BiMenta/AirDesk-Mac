from __future__ import annotations

import argparse
import asyncio
import atexit
import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path

if sys.platform == 'win32':
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]

from PIL import Image, ImageDraw

ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))
LOG_PATH = ROOT / 'backend' / '.cache' / 'airdesk_tray.log'
RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_VALUE = 'AirDesk'
LOG = logging.getLogger(__name__)
WAITING = '等待 USB 平板接入'

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def backend_source_snapshot(root: Path = ROOT) -> dict[str, int]:
    ignored = {'tests', '.venv', '.cache', 'tools', '__pycache__'}
    snapshot: dict[str, int] = {}

    def source_paths():
        for directory, dirs, files in os.walk(root / 'backend'):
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
            # A source file may disappear while an editor is replacing it.
            continue
    return snapshot


def configure_stdio(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if log_path.stat().st_size > 1024**2:
            log_path.write_bytes(b'')
    except FileNotFoundError:
        pass

    if sys.stdout is None or sys.stderr is None:
        stream = log_path.open('a', encoding='utf-8', buffering=1, errors='backslashreplace')
        sys.stdout = sys.stderr = stream
        handler = logging.StreamHandler(stream)
    else:
        handler = logging.FileHandler(log_path, encoding='utf-8', errors='backslashreplace')
    logging.basicConfig(handlers=[handler], level=logging.INFO, force=True,
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')


def render_tray_icon(usb_connected: bool, eco_applied: bool) -> Image.Image:
    # Draw at 3x for a smooth outline when Explorer scales the icon down.
    image = Image.new('RGBA', (192, 192))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((6, 6, 185, 185), radius=40, fill='#0b0d13', outline='#252d3e', width=3)
    draw.line([(42, 130), (69, 71), (77, 56), (86, 48), (96, 45), (106, 48),
               (115, 56), (123, 71), (150, 130)], fill='#c9d9ef', width=12, joint='curve')
    draw.rounded_rectangle((73, 105, 119, 114), radius=4, fill='#93acd0')
    draw.ellipse((131, 131, 174, 174), fill='#142a25' if usb_connected and eco_applied else '#0b0d13')
    draw.ellipse((139, 139, 166, 166), fill='#5fd4a1' if usb_connected else '#f5b862')
    return image.resize((64, 64), Image.Resampling.LANCZOS)


def get_autostart_enabled(reg_key: str = RUN_KEY) -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_key) as key:
            value, _ = winreg.QueryValueEx(key, RUN_VALUE)
    except FileNotFoundError:
        return False
    return bool(value)


def set_autostart_enabled(enabled: bool, command: str | None = None, reg_key: str = RUN_KEY) -> None:
    import winreg

    if enabled:
        if command is None:
            if getattr(sys, 'frozen', False):
                command = f'"{Path(sys.executable).resolve()}"'
            else:
                pythonw = Path(sys.executable).with_name('pythonw.exe')
                command = f'"{pythonw}" "{Path(__file__).resolve()}"'
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, reg_key) as key:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_key, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_VALUE)
        except FileNotFoundError:
            pass


@contextmanager
def _single_instance(port: int = 18720):
    kernel = ctypes.windll.kernel32
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.GetLastError.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    mutex_name = r'Local\AirDeskTraySingleton' if port == 18720 else rf'Local\AirDeskTraySingleton_{port}'
    handle = kernel.CreateMutexW(None, False, mutex_name)
    error = kernel.GetLastError()
    if not handle:
        raise ctypes.WinError(error)
    try:
        yield error != 183  # ERROR_ALREADY_EXISTS
    finally:
        kernel.CloseHandle(handle)


def _open_on_tablet_browser(port: int, serial: str | None = None) -> None:
    from backend.usb_manager import locate_adb, open_tablet_browser

    adb = locate_adb()
    if adb is None:
        LOG.warning('Cannot open browser on tablet: adb not found')
        return
    if not open_tablet_browser(adb, port, serial=serial):
        LOG.warning('Could not open AirDesk browser on tablet')


def _open_on_tablet_app(port: int, icon=None, serial: str | None = None) -> None:
    from backend.usb_manager import locate_adb, open_tablet_app

    adb = locate_adb()
    if adb is None:
        LOG.warning('Cannot open AirDesk App on tablet: adb not found')
        return
    ok, status = open_tablet_app(adb, port, auto_install=True, serial=serial)
    if not ok:
        LOG.warning('Could not open AirDesk App on tablet: %s', status)
        if icon is not None:
            try:
                icon.notify(f'未能启动平板 App（{status}），可改用浏览器网页模式打开。', 'AirDesk')
            except Exception:
                pass


def _install_tablet_app(icon=None, serial: str | None = None) -> None:
    from backend.usb_manager import install_tablet_app, locate_adb

    adb = locate_adb()
    if adb is None:
        LOG.warning('Cannot install AirDesk App: adb not found')
        return
    ok, status = install_tablet_app(adb, serial=serial)
    if icon is not None:
        try:
            msg = '已成功安装/更新平板端 AirDesk App。' if ok else f'安装失败：{status}'
            icon.notify(msg, 'AirDesk 平板 App')
        except Exception:
            pass
    if not ok:
        LOG.warning('AirDesk App install failed: %s', status)


def _run_tray(host: str, port: int, open_browser: bool, skip_adb: bool,
              *, restarted: bool = False) -> tuple[int, bool]:
    import httpx
    import pystray
    import uvicorn

    from backend.main import create_app, get_or_create_lan_pin, is_loopback_host
    from scripts.launch_airdesk import ensure_adb_installed, restore_connected_sync

    _lan_mode = not is_loopback_host(host)
    lan_pin = get_or_create_lan_pin() if _lan_mode else None
    url = f'http://127.0.0.1:{port}'
    os.environ['AIRDESK_HOST'] = host
    os.environ['AIRDESK_PORT'] = str(port)
    app = create_app(port=port, host=host)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_config=None,
                                           timeout_graceful_shutdown=1))
    stopping = threading.Event()
    restart_requested = threading.Event()
    shutdown_lock = threading.Lock()
    actions_lock = threading.Lock()
    shutdown_deadline: float | None = None
    backend_loop: asyncio.AbstractEventLoop | None = None
    server_failed = False
    meta = None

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
                LOG.exception('AirDesk tray action failed: %s', action.__name__)

        threading.Thread(target=run, name=f'AirDesk {action.__name__}', daemon=True).start()

    def status_line() -> str:
        current = meta
        if current is None or not current.usb_connected:
            return WAITING
        return f'USB 已连接 ({current.device_model})' if current.device_model else 'USB 已连接'

    def eco_enabled() -> bool:
        current = meta
        return current is not None and current.tablet_eco_mode

    def update_eco(restore: bool) -> None:
        from backend.schemas import AirDeskCommand

        with actions_lock:
            if stopping.is_set():
                return
            state = getattr(app.state, 'airdesk', None)
            enabled = not (state.tablet_eco_mode if state is not None else eco_enabled()) and not restore
            try:
                with httpx.Client(timeout=30, trust_env=False) as client:
                    response = client.post(f'{url}/api/control', json={'type': 'tablet_eco_mode', 'enabled': enabled})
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

    def autostart_enabled() -> bool:
        try:
            return get_autostart_enabled()
        except OSError:
            LOG.exception('Could not read Windows autostart setting')
            return False

    def toggle_autostart(icon, item) -> None:
        try:
            set_autostart_enabled(not get_autostart_enabled())
        except OSError:
            LOG.exception('Could not change Windows autostart setting')

    def request_restart(icon, item=None) -> None:
        with shutdown_lock:
            if stopping.is_set():
                return
            restart_requested.set()
            stopping.set()
            state = getattr(app.state, 'airdesk', None)
            if state is not None:
                state.skip_shutdown_restore = True
                # Carry runtime Eco toggles into the replacement process.
                os.environ['AIRDESK_TABLET_ECO'] = '1' if state.tablet_eco_mode else '0'

        def shutdown() -> None:
            stop_server()
            icon.stop()

        start_worker(shutdown)

    def quit_tray(icon, item) -> None:
        with shutdown_lock:
            if stopping.is_set():
                return
            stopping.set()

        def shutdown() -> None:
            stop_server()
            if server_thread.is_alive():
                LOG.warning('AirDesk shutdown timed out; use restore_tablet.bat if restoration is incomplete')
            icon.stop()

        start_worker(shutdown)

    def poll_status(icon) -> None:
        nonlocal meta
        last_status = None
        icon_state = (False, False)
        while not stopping.is_set():
            if not server_thread.is_alive():
                icon.stop()
                return
            try:
                state = getattr(app.state, 'airdesk', None)
                meta = state.snapshot().meta if state is not None else None
                connected = bool(meta and meta.usb_connected)
                applied = bool(connected and meta.tablet_eco_applied)
                status = (status_line(), applied, eco_enabled())
                if status != last_status:
                    icon.title = ('AirDesk · ' + (status[0] if connected else '等待平板接入')
                                  + (' · 省电中' if applied else ''))[:127]
                    if (connected, applied) != icon_state:
                        icon.icon = render_tray_icon(connected, applied)
                        icon_state = (connected, applied)
                    icon.update_menu()
                    last_status = status
            except Exception:
                LOG.exception('Could not refresh AirDesk tray status')
            stopping.wait(2.5)

    def watch_sources(icon) -> None:
        baseline = backend_source_snapshot(ROOT)
        while not stopping.wait(2.5):
            if backend_source_snapshot(ROOT) != baseline:
                if not stopping.wait(1.0):
                    LOG.info('Backend source changed; hot-restarting AirDesk server...')
                    request_restart(icon)
                return

    def setup(icon) -> None:
        icon.visible = True
        if not restarted:
            try:
                icon.notify('AirDesk 已在右下角托盘运行，右键图标可切换省电、恢复平板或退出。', 'AirDesk 已启动')
            except Exception:
                pass
        start_worker(poll_status, icon)
        if not getattr(sys, 'frozen', False) and os.getenv('AIRDESK_AUTO_RELOAD', '1') != '0':
            start_worker(watch_sources, icon)
        if not skip_adb:
            start_worker(asyncio.run, ensure_adb_installed())
        if open_browser:
            def open_when_ready() -> None:
                while server_thread.is_alive() and not stopping.is_set():
                    if server.started:
                        webbrowser.open(url)
                        return
                    stopping.wait(0.1)

            start_worker(open_when_ready)

    def current_serial() -> str | None:
        state = getattr(app.state, 'airdesk', None)
        return getattr(state.usb, 'last_serial', None) if state is not None else None

    item, menu = pystray.MenuItem, pystray.Menu
    icon = pystray.Icon('AirDesk', render_tray_icon(False, False), 'AirDesk · 等待平板接入', menu(
        item(lambda _: f'状态：{status_line()}', None, enabled=False),
        *([item(f'局域网配对码: {lan_pin}', None, enabled=False)] if _lan_mode else []),
        item('在平板打开（AirDesk App）', lambda icon, _: start_worker(_open_on_tablet_app, port, icon, current_serial())),
        item('在平板打开（浏览器网页）', lambda *_: start_worker(_open_on_tablet_browser, port, current_serial())),
        item('在电脑浏览器打开', lambda *_: start_worker(webbrowser.open, url)),
        menu.SEPARATOR,
        item('安装 / 更新平板 AirDesk App', lambda icon, _: start_worker(_install_tablet_app, icon, current_serial())),
        item('平板极致省电模式', lambda *_: start_worker(update_eco, False), checked=lambda _: eco_enabled()),
        item('立即恢复平板设置', lambda *_: start_worker(update_eco, True)),
        item('开机自动启动', toggle_autostart, checked=lambda _: autostart_enabled()),
        menu.SEPARATOR,
        item('查看运行日志', lambda *_: start_worker(os.startfile, str(LOG_PATH))),
        item('重启后端服务', request_restart),
        item('退出 AirDesk（自动恢复平板）', quit_tray),
    ))
    atexit.register(stop_server)
    try:
        server_thread.start()
        icon.run(setup=setup)
    finally:
        stop_server()
    return int(server_failed), restart_requested.is_set()


def main() -> int:
    if sys.platform == 'darwin':
        from scripts.tray_macos import main as macos_main
        return macos_main()

    parser = argparse.ArgumentParser(description='Run AirDesk in the Windows system tray')
    parser.add_argument('--port', type=int, default=os.getenv('AIRDESK_PORT', '18720'))
    parser.add_argument('--host', default=os.getenv('AIRDESK_HOST', '127.0.0.1'))
    parser.add_argument('--no-eco', action='store_true', help='Start with tablet eco mode disabled')
    parser.add_argument('--open-browser', action='store_true', help='Open AirDesk in the PC browser')
    parser.add_argument('--skip-adb', action='store_true', help='Skip the automatic ADB installation check')
    parser.add_argument('--restore-tablet', action='store_true', help='Restore connected tablet eco settings and exit')
    parser.add_argument('--restarted', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('--port must be between 1 and 65535')
    if os.name != 'nt':
        parser.error('the AirDesk tray requires Windows')

    if args.restore_tablet:
        from backend.tablet_power import restore_connected_sync

        restored = restore_connected_sync()
        msg = f'已恢复平板设置: {", ".join(restored)}' if restored else '未检测到待恢复的平板备份（或平板未连接 USB 调试）。'
        try:
            ctypes.windll.user32.MessageBoxW(0, msg, 'AirDesk 平板恢复', 0x40)
        except Exception:
            print(msg)
        return 0

    with _single_instance(args.port) as acquired:
        if not acquired:
            if args.open_browser:
                webbrowser.open(f'http://127.0.0.1:{args.port}')
            return 0
        configure_stdio(LOG_PATH)
        if args.no_eco and not args.restarted:
            os.environ['AIRDESK_TABLET_ECO'] = '0'
        try:
            exit_code, restart_requested = _run_tray(
                args.host, args.port, args.open_browser, args.skip_adb, restarted=args.restarted,
            )
        except Exception:
            LOG.exception('Could not start the AirDesk tray')
            return 1

    if restart_requested:
        frozen = getattr(sys, 'frozen', False)
        command = [sys.executable]
        if not frozen:
            command.append(str(Path(__file__).resolve()))
        command.extend([
            '--port', str(args.port), '--host', args.host,
            *(['--no-eco'] if args.no_eco else []),
            *(['--skip-adb'] if args.skip_adb else []), '--restarted',
        ])
        try:
            subprocess.Popen(
                command, close_fds=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0),
                **({'env': {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}} if frozen else {}),
            )
        except OSError:
            LOG.exception('Could not relaunch the AirDesk tray')
            return 1
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
