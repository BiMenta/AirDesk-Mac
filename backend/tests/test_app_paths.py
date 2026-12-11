from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import app_paths
from backend import main as backend_main


def _clean_path_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        'AIRDESK_DATA_DIR',
        'AIRDESK_TOOLS_DIR',
        'AIRDESK_LOG_FILE',
        'AIRDESK_FRONTEND_DIST',
    ):
        monkeypatch.delenv(key, raising=False)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def test_app_paths_defaults_when_env_unset_or_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    _clean_path_env(monkeypatch)
    assert app_paths.ROOT == Path(__file__).resolve().parents[2]
    assert app_paths.get_data_dir() == app_paths.ROOT / 'backend' / '.cache'
    assert app_paths.get_tools_dir() == app_paths.ROOT / 'backend' / 'tools'
    assert app_paths.get_log_path() == app_paths.ROOT / 'backend' / '.cache' / 'airdesk_tray.log'
    assert app_paths.get_frontend_dist_dir() == app_paths.ROOT / 'frontend' / 'dist'

    for key in (
        'AIRDESK_DATA_DIR',
        'AIRDESK_TOOLS_DIR',
        'AIRDESK_LOG_FILE',
        'AIRDESK_FRONTEND_DIST',
    ):
        monkeypatch.setenv(key, '   ')
    assert app_paths.get_data_dir() == app_paths.ROOT / 'backend' / '.cache'
    assert app_paths.get_tools_dir() == app_paths.ROOT / 'backend' / 'tools'
    assert app_paths.get_log_path() == app_paths.ROOT / 'backend' / '.cache' / 'airdesk_tray.log'
    assert app_paths.get_frontend_dist_dir() == app_paths.ROOT / 'frontend' / 'dist'


def test_app_paths_env_overrides_and_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clean_path_env(monkeypatch)
    data_dir = tmp_path / 'app_data'
    monkeypatch.setenv('AIRDESK_DATA_DIR', str(data_dir))

    assert app_paths.get_data_dir() == data_dir
    assert app_paths.get_tools_dir() == data_dir / 'tools'
    assert app_paths.get_log_path() == data_dir / 'airdesk_tray.log'
    assert app_paths.get_frontend_dist_dir() == app_paths.ROOT / 'frontend' / 'dist'

    tools_dir = tmp_path / 'custom_tools'
    log_file = tmp_path / 'logs' / 'airdesk.log'
    dist_dir = tmp_path / 'bundled_dist'
    monkeypatch.setenv('AIRDESK_TOOLS_DIR', str(tools_dir))
    monkeypatch.setenv('AIRDESK_LOG_FILE', str(log_file))
    monkeypatch.setenv('AIRDESK_FRONTEND_DIST', str(dist_dir))

    assert app_paths.get_data_dir() == data_dir
    assert app_paths.get_tools_dir() == tools_dir
    assert app_paths.get_log_path() == log_file
    assert app_paths.get_frontend_dist_dir() == dist_dir

    # Home tilde expansion is supported for all path env vars.
    monkeypatch.setenv('AIRDESK_DATA_DIR', '~/airdesk-test-data')
    monkeypatch.setenv('AIRDESK_TOOLS_DIR', '~/airdesk-test-tools')
    monkeypatch.setenv('AIRDESK_LOG_FILE', '~/airdesk-test.log')
    monkeypatch.setenv('AIRDESK_FRONTEND_DIST', '~/airdesk-test-dist')
    home = Path.home()
    assert app_paths.get_data_dir() == home / 'airdesk-test-data'
    assert app_paths.get_tools_dir() == home / 'airdesk-test-tools'
    assert app_paths.get_log_path() == home / 'airdesk-test.log'
    assert app_paths.get_frontend_dist_dir() == home / 'airdesk-test-dist'


def test_get_or_create_lan_pin_respects_dynamic_data_dir_and_monkeypatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clean_path_env(monkeypatch)
    monkeypatch.delenv('AIRDESK_LAN_PIN', raising=False)

    data_dir = tmp_path / 'dynamic_data'
    monkeypatch.setenv('AIRDESK_DATA_DIR', str(data_dir))
    pin = backend_main.get_or_create_lan_pin()
    expected_file = data_dir / 'lan_pin.txt'
    assert expected_file.is_file()
    assert expected_file.read_text(encoding='utf-8').strip() == pin
    assert backend_main.get_or_create_lan_pin() == pin

    # Explicit monkeypatch of main.LAN_PIN_PATH still takes precedence in tests.
    patched_path = tmp_path / 'patched' / 'lan_pin.txt'
    patched_path.parent.mkdir(parents=True, exist_ok=True)
    patched_path.write_text('6789', encoding='utf-8')
    monkeypatch.setattr(backend_main, 'LAN_PIN_PATH', patched_path)
    assert backend_main.get_or_create_lan_pin() == '6789'

    # Explicit pin_path argument still has highest precedence.
    explicit_path = tmp_path / 'explicit' / 'lan_pin.txt'
    explicit_path.parent.mkdir(parents=True, exist_ok=True)
    explicit_path.write_text('4321', encoding='utf-8')
    assert backend_main.get_or_create_lan_pin(explicit_path) == '4321'


def test_create_app_uses_dynamic_frontend_dist_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clean_path_env(monkeypatch)
    monkeypatch.setenv('AIRDESK_DISABLE_NATIVE_BRIDGE', '1')
    monkeypatch.setenv('AIRDESK_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setattr('backend.collectors.daily_stats.DAILY_STATS_PATH', tmp_path / 'data' / 'daily_stats.json')
    monkeypatch.setattr('backend.collectors.media_collector.SETTINGS_PATH', tmp_path / 'data' / 'settings.json')

    custom_dist = tmp_path / 'custom_dist'
    custom_dist.mkdir()
    (custom_dist / 'index.html').write_text('<html>Custom Bundled AirDesk</html>', encoding='utf-8')
    monkeypatch.setenv('AIRDESK_FRONTEND_DIST', str(custom_dist))

    app = backend_main.create_app(port=18791)
    with TestClient(app) as client:
        resp = client.get('/')
        assert resp.status_code == 200
        assert 'Custom Bundled AirDesk' in resp.text


def test_subprocess_all_module_paths_resolve_inside_airdesk_data_dir(tmp_path: Path) -> None:
    data_dir = tmp_path / 'isolated_data'
    env = os.environ.copy()
    env['AIRDESK_DATA_DIR'] = str(data_dir)
    for key in ('AIRDESK_TOOLS_DIR', 'AIRDESK_LOG_FILE', 'AIRDESK_FRONTEND_DIST'):
        env.pop(key, None)

    probe = """
import json
from backend import app_paths, main, tablet_power, usb_manager
from backend.collectors import daily_stats, lyrics_provider, media_collector, weather_collector

payload = {
    "data_dir": str(app_paths.get_data_dir()),
    "tools_dir_fn": str(app_paths.get_tools_dir()),
    "log_path_fn": str(app_paths.get_log_path()),
    "frontend_dist_fn": str(app_paths.get_frontend_dist_dir()),
    "LAN_PIN_PATH": str(main.LAN_PIN_PATH),
    "FRONTEND_DIST": str(main.FRONTEND_DIST),
    "DIST": str(main.DIST),
    "SETTINGS_PATH": str(media_collector.SETTINGS_PATH),
    "COVER_CACHE_DIR": str(media_collector.COVER_CACHE_DIR),
    "DAILY_STATS_PATH": str(daily_stats.DAILY_STATS_PATH),
    "STATS_PATH": str(daily_stats.STATS_PATH),
    "DEFAULT_CACHE_PATH": str(weather_collector.DEFAULT_CACHE_PATH),
    "CACHE_PATH": str(weather_collector.CACHE_PATH),
    "LYRICS_CACHE_DIR": str(lyrics_provider.CACHE_DIR),
    "BACKUP_PATH": str(tablet_power.BACKUP_PATH),
    "TOOLS_DIR": str(usb_manager.TOOLS_DIR),
    "DEVICE_CONFIG_PATH": str(usb_manager.DEVICE_CONFIG_PATH),
    "CACHE_FILE": str(usb_manager.CACHE_FILE),
}
print(json.dumps(payload))
"""
    res = subprocess.run(
        [sys.executable, '-c', probe],
        cwd=str(app_paths.ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    resolved = {k: Path(v) for k, v in json.loads(res.stdout).items()}

    assert resolved['data_dir'] == data_dir
    assert resolved['LAN_PIN_PATH'] == data_dir / 'lan_pin.txt'
    assert resolved['SETTINGS_PATH'] == data_dir / 'settings.json'
    assert resolved['COVER_CACHE_DIR'] == data_dir / 'covers'
    assert resolved['DAILY_STATS_PATH'] == data_dir / 'daily_stats.json'
    assert resolved['STATS_PATH'] == data_dir / 'daily_stats.json'
    assert resolved['DEFAULT_CACHE_PATH'] == data_dir / 'weather.json'
    assert resolved['CACHE_PATH'] == data_dir / 'weather.json'
    assert resolved['LYRICS_CACHE_DIR'] == data_dir / 'lyrics'
    assert resolved['BACKUP_PATH'] == data_dir / 'tablet_eco_backup.json'
    assert resolved['TOOLS_DIR'] == data_dir / 'tools'
    assert resolved['DEVICE_CONFIG_PATH'] == data_dir / 'usb_device.json'
    assert resolved['CACHE_FILE'] == data_dir / 'usb_device.json'
    assert resolved['log_path_fn'] == data_dir / 'airdesk_tray.log'
    assert resolved['FRONTEND_DIST'] == app_paths.ROOT / 'frontend' / 'dist'
    assert resolved['DIST'] == app_paths.ROOT / 'frontend' / 'dist'

    for key in (
        'LAN_PIN_PATH',
        'SETTINGS_PATH',
        'COVER_CACHE_DIR',
        'DAILY_STATS_PATH',
        'STATS_PATH',
        'DEFAULT_CACHE_PATH',
        'CACHE_PATH',
        'LYRICS_CACHE_DIR',
        'BACKUP_PATH',
        'TOOLS_DIR',
        'DEVICE_CONFIG_PATH',
        'CACHE_FILE',
        'log_path_fn',
    ):
        assert resolved[key].is_relative_to(data_dir), f'{key}={resolved[key]} not inside {data_dir}'


def test_subprocess_explicit_tools_log_and_frontend_dist_overrides(tmp_path: Path) -> None:
    data_dir = tmp_path / 'data'
    tools_dir = tmp_path / 'ext_tools'
    log_file = tmp_path / 'logs' / 'custom.log'
    dist_dir = tmp_path / 'bundle_dist'

    env = os.environ.copy()
    env['AIRDESK_DATA_DIR'] = str(data_dir)
    env['AIRDESK_TOOLS_DIR'] = str(tools_dir)
    env['AIRDESK_LOG_FILE'] = str(log_file)
    env['AIRDESK_FRONTEND_DIST'] = str(dist_dir)

    probe = """
import json
from backend import app_paths, main, usb_manager

print(json.dumps({
    "TOOLS_DIR": str(usb_manager.TOOLS_DIR),
    "LOG_PATH": str(app_paths.get_log_path()),
    "FRONTEND_DIST": str(main.FRONTEND_DIST),
    "DIST": str(main.DIST),
}))
"""
    res = subprocess.run(
        [sys.executable, '-c', probe],
        cwd=str(app_paths.ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    resolved = {k: Path(v) for k, v in json.loads(res.stdout).items()}
    assert resolved['TOOLS_DIR'] == tools_dir
    assert resolved['LOG_PATH'] == log_file
    assert resolved['FRONTEND_DIST'] == dist_dir
    assert resolved['DIST'] == dist_dir


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX SIGTERM lifecycle test')
def test_launch_airdesk_quiet_mode_and_clean_sigterm_exit(tmp_path: Path) -> None:
    port = _find_free_port()
    data_dir = tmp_path / 'runtime_data'
    dist_dir = tmp_path / 'runtime_dist'
    dist_dir.mkdir(parents=True)
    (dist_dir / 'index.html').write_text('<!doctype html><html><body>QuietSPA</body></html>', encoding='utf-8')

    env = os.environ.copy()
    env['AIRDESK_DATA_DIR'] = str(data_dir)
    env['AIRDESK_FRONTEND_DIST'] = str(dist_dir)
    env['AIRDESK_DISABLE_NATIVE_BRIDGE'] = '1'
    env['AIRDESK_TABLET_ECO'] = '0'
    env['PYTHONUNBUFFERED'] = '1'

    proc = subprocess.Popen(
        [
            sys.executable,
            '-u',
            str(app_paths.ROOT / 'scripts' / 'launch_airdesk.py'),
            '--port',
            str(port),
            '--host',
            '127.0.0.1',
            '--skip-adb',
            '--quiet',
        ],
        cwd=str(app_paths.ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        base_url = f'http://127.0.0.1:{port}'
        deadline = time.monotonic() + 12.0
        ready = False
        with httpx.Client(trust_env=False, timeout=1.5) as client:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                try:
                    resp = client.get(f'{base_url}/api/health')
                    if resp.status_code == 200 and resp.json() == {'ok': True}:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
            assert ready, f'launch_airdesk.py failed to start; rc={proc.poll()}'

            root_resp = client.get(f'{base_url}/')
            assert root_resp.status_code == 200
            assert 'QuietSPA' in root_resp.text

            ctrl = client.post(f'{base_url}/api/control', json={'type': 'pomodoro_completed', 'minutes': 15})
            assert ctrl.status_code == 200 and ctrl.json() == {'ok': True, 'status': 'recorded'}

        proc.terminate()
        stdout, stderr = proc.communicate(timeout=10.0)
        assert proc.returncode == 0, f'Expected exit 0 on SIGTERM, got {proc.returncode}; stderr={stderr!r}'
        assert '====' not in stdout
        assert '桌面静谧伴侣屏' not in stdout
        assert (data_dir / 'daily_stats.json').is_file()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX SIGTERM lifecycle test')
def test_launch_airdesk_sigterm_triggers_fastapi_lifespan_shutdown(tmp_path: Path) -> None:
    port = _find_free_port()
    data_dir = tmp_path / 'lifespan_data'
    marker = tmp_path / 'lifespan_closed.txt'

    env = os.environ.copy()
    env['AIRDESK_DATA_DIR'] = str(data_dir)
    env['AIRDESK_DISABLE_NATIVE_BRIDGE'] = '1'
    env['AIRDESK_TABLET_ECO'] = '0'
    env['PYTHONUNBUFFERED'] = '1'

    runner = f"""
import sys
from pathlib import Path
from backend.main import AirDesk
from scripts import launch_airdesk

_orig_close = AirDesk.close
async def _tracked_close(self):
    await _orig_close(self)
    Path({str(marker)!r}).write_text('closed', encoding='utf-8')

AirDesk.close = _tracked_close
sys.argv = ['launch_airdesk.py', '--port', {str(port)!r}, '--host', '127.0.0.1', '--skip-adb', '--quiet']
launch_airdesk.main()
"""
    proc = subprocess.Popen(
        [sys.executable, '-u', '-c', runner],
        cwd=str(app_paths.ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        base_url = f'http://127.0.0.1:{port}'
        deadline = time.monotonic() + 12.0
        ready = False
        with httpx.Client(trust_env=False, timeout=1.5) as client:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                try:
                    resp = client.get(f'{base_url}/api/health')
                    if resp.status_code == 200 and resp.json() == {'ok': True}:
                        ready = True
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
        assert ready, f'launch_airdesk runner failed to start; rc={proc.poll()}'
        assert not marker.exists()

        proc.terminate()
        stdout, stderr = proc.communicate(timeout=10.0)
        assert proc.returncode == 0, f'Expected exit 0 on SIGTERM, got {proc.returncode}; stderr={stderr!r}'
        assert marker.is_file() and marker.read_text(encoding='utf-8') == 'closed'
        assert '====' not in stdout
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
