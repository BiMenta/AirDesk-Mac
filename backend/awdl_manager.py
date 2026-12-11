from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

LOG = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[1]
SWIFT_PACKAGE_DIR = REPO_ROOT / 'backend' / 'native' / 'macos' / 'AirDeskBridge'
DEFAULT_PIN_PATH = REPO_ROOT / 'backend' / '.cache' / 'lan_pin.txt'


def locate_awdl_bridge(root: Path | None = None) -> Path | None:
    """Locate a compiled `airdesk-awdl-bridge` binary on macOS."""
    env_override = os.getenv('AIRDESK_AWDL_BRIDGE_BIN', '').strip()
    if env_override:
        candidate = Path(env_override).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()

    base = REPO_ROOT if root is None else Path(root)
    candidates = (
        base / 'backend' / 'native' / 'macos' / 'AirDeskBridge' / '.build' / 'release' / 'airdesk-awdl-bridge',
        base / 'backend' / 'native' / 'macos' / 'AirDeskBridge' / '.build' / 'debug' / 'airdesk-awdl-bridge',
        base / 'backend' / 'tools' / 'airdesk-awdl-bridge',
    )
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    return None


async def build_awdl_bridge(
    root: Path | None = None,
    *,
    release: bool = True,
    timeout: float = 180.0,
) -> Path | None:
    """Optionally compile `airdesk-awdl-bridge` via SwiftPM if source & `swift` are installed."""
    if sys.platform != 'darwin':
        return None
    base = REPO_ROOT if root is None else Path(root)
    pkg_dir = base / 'backend' / 'native' / 'macos' / 'AirDeskBridge'
    if not (pkg_dir / 'Package.swift').is_file():
        return None
    swift_bin = shutil.which('swift')
    if not swift_bin:
        return None

    cmd = [swift_bin, 'build', '-c', 'release' if release else 'debug']
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(pkg_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            LOG.warning('Timed out building airdesk-awdl-bridge after %.0fs', timeout)
            return None
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            raise
        if proc.returncode != 0:
            err_tail = (stderr or b'').decode('utf-8', errors='replace').strip()[-400:]
            LOG.warning('swift build failed for airdesk-awdl-bridge (exit=%s): %s', proc.returncode, err_tail)
            return None
    except OSError as exc:
        LOG.warning('Could not invoke swift to build airdesk-awdl-bridge: %s', exc)
        return None

    return locate_awdl_bridge(base)


def _default_bonjour_name() -> str:
    if sys.platform == 'darwin':
        try:
            res = subprocess.run(
                ['scutil', '--get', 'LocalHostName'],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        host = socket.gethostname().strip().rstrip('.')
        if host.casefold().endswith('.local'):
            host = host[:-6]
        if host:
            return host
    except OSError:
        pass
    return 'AirDesk-Mac'


class AwdlBridgeManager:
    """Lifecycle manager for the native macOS `airdesk-awdl-bridge` subprocess."""

    def __init__(
        self,
        target_port: int,
        *,
        pin_path: Path | None = None,
        service_name: str | None = None,
        name_resolver: Callable[[], str | None] | None = None,
        binary_path: Path | None = None,
        root: Path | None = None,
        auto_build: bool | None = None,
        on_state_change: Callable[[], None] | None = None,
    ) -> None:
        self.target_port = int(target_port)
        self._pin_path = DEFAULT_PIN_PATH if pin_path is None else Path(pin_path)
        self._explicit_service_name = service_name
        self._name_resolver = name_resolver
        self._explicit_binary = Path(binary_path) if binary_path is not None else None
        self._root = REPO_ROOT if root is None else Path(root)
        if auto_build is None:
            auto_build = os.getenv('AIRDESK_AWDL_AUTO_BUILD', '').strip().lower() in {'1', 'true', 'yes', 'on'}
        self._auto_build = auto_build
        self._on_state_change = on_state_change

        self._resolved_binary: Path | None = None
        self._requested_name: str = ''
        self._temp_pin_file: Path | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._ready_event: asyncio.Event = asyncio.Event()
        self._stopping = False

        self.ready: bool = False
        self.listen_port: int = 0
        self.service_name: str = ''
        self.connected_peers: int = 0

    @property
    def binary_path(self) -> Path | None:
        return self._resolved_binary

    def _notify(self) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change()
            except Exception:
                LOG.debug('AwdlBridgeManager state callback failed', exc_info=True)

    def _resolve_service_name(self) -> str:
        if self._explicit_service_name:
            return self._explicit_service_name
        if self._name_resolver is not None:
            try:
                resolved = self._name_resolver()
                if resolved:
                    return resolved
            except Exception:
                LOG.debug('AWDL service name resolver failed', exc_info=True)
        return _default_bonjour_name()

    def _resolve_pin_file_arg(self) -> Path:
        self._cleanup_temp_pin()
        override = os.getenv('AIRDESK_LAN_PIN', '').strip()
        if 4 <= len(override) <= 16:
            self._pin_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix='awdl_pin_', suffix='.txt', dir=str(self._pin_path.parent))
            tmp_path = Path(tmp_name)
            try:
                os.chmod(tmp_path, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                    handle.write(override)
            except OSError:
                tmp_path.unlink(missing_ok=True)
                raise
            self._temp_pin_file = tmp_path
            return tmp_path
        return self._pin_path

    def _cleanup_temp_pin(self) -> None:
        if self._temp_pin_file is not None:
            try:
                self._temp_pin_file.unlink(missing_ok=True)
            except OSError:
                pass
            self._temp_pin_file = None

    def _reset_state(self) -> None:
        changed = self.ready or self.listen_port != 0 or self.connected_peers != 0
        self.ready = False
        self.listen_port = 0
        self.connected_peers = 0
        if changed:
            self._notify()

    def handle_event_line(self, raw_line: str) -> bool:
        """Parse one stdout JSON event line emitted by `airdesk-awdl-bridge`."""
        text = raw_line.strip()
        if not text:
            return False
        try:
            payload = json.loads(text)
        except ValueError:
            LOG.debug('airdesk-awdl-bridge stdout: %s', text)
            return False
        if not isinstance(payload, dict):
            return False

        event = payload.get('event')
        if event == 'listening':
            self.ready = True
            try:
                self.listen_port = int(payload.get('port') or 0)
            except (TypeError, ValueError):
                self.listen_port = 0
            name = payload.get('name')
            self.service_name = str(name) if isinstance(name, str) and name else self._requested_name
            LOG.info(
                'AWDL bridge ready: service=%s name=%s port=%d -> 127.0.0.1:%d',
                payload.get('service', '_airdesk._tcp'),
                self.service_name,
                self.listen_port,
                self.target_port,
            )
            self._ready_event.set()
            self._notify()
            return True
        if event == 'peer_connected':
            try:
                count = int(payload['count']) if 'count' in payload else self.connected_peers + 1
            except (TypeError, ValueError):
                count = self.connected_peers + 1
            self.connected_peers = max(0, count)
            LOG.info('AWDL peer connected (count=%d)', self.connected_peers)
            self._notify()
            return True
        if event == 'peer_disconnected':
            try:
                count = int(payload['count']) if 'count' in payload else self.connected_peers - 1
            except (TypeError, ValueError):
                count = self.connected_peers - 1
            self.connected_peers = max(0, count)
            LOG.info('AWDL peer disconnected (count=%d)', self.connected_peers)
            self._notify()
            return True
        if event == 'stopped':
            self._reset_state()
            return True
        LOG.debug('Unhandled airdesk-awdl-bridge event: %s', payload)
        return False

    async def start(self, *, ready_timeout: float = 1.5) -> None:
        if self._runner_task is not None and not self._runner_task.done():
            return
        # Safe no-op on non-macOS unless an explicit test binary was supplied.
        if self._explicit_binary is None and sys.platform != 'darwin':
            return

        self._stopping = False
        self._ready_event = asyncio.Event()
        binary = self._explicit_binary if self._explicit_binary is not None else locate_awdl_bridge(self._root)
        if binary is None and not self._auto_build:
            LOG.info(
                'airdesk-awdl-bridge binary not found; AWDL direct bridge degraded gracefully '
                '(build backend/native/macos/AirDeskBridge with `swift build -c release`)'
            )
            return

        self._resolved_binary = binary
        self._runner_task = asyncio.create_task(self._run_loop(), name='airdesk-awdl-bridge')
        if binary is not None and ready_timeout > 0:
            try:
                await asyncio.wait_for(self._ready_event.wait(), timeout=ready_timeout)
            except TimeoutError:
                pass

    async def _run_loop(self) -> None:
        backoff = 2.0
        try:
            if self._resolved_binary is None and self._auto_build:
                self._resolved_binary = await build_awdl_bridge(self._root, release=True)
                if self._resolved_binary is None:
                    return

            while not self._stopping:
                binary = self._resolved_binary
                if binary is None or not binary.is_file():
                    return

                self._requested_name = self._resolve_service_name()
                try:
                    pin_file = self._resolve_pin_file_arg()
                except OSError as exc:
                    LOG.warning('Could not prepare PIN file for airdesk-awdl-bridge: %s', exc)
                    return

                cmd = [
                    str(binary),
                    '--target-port',
                    str(self.target_port),
                    '--pin-file',
                    str(pin_file),
                    '--name',
                    self._requested_name,
                ]
                stderr_task: asyncio.Task[None] | None = None
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    self._proc = proc
                except OSError as exc:
                    LOG.warning('Failed to spawn airdesk-awdl-bridge (%s): %s', binary, exc)
                    self._ready_event.set()
                    self._reset_state()
                    return

                async def drain_stderr(stream: asyncio.StreamReader | None) -> None:
                    if stream is None:
                        return
                    try:
                        while True:
                            line = await stream.readline()
                            if not line:
                                break
                            msg = line.decode('utf-8', errors='replace').strip()
                            if msg:
                                LOG.debug('airdesk-awdl-bridge stderr: %s', msg)
                    except asyncio.CancelledError:
                        raise
                    except OSError:
                        pass

                try:
                    stderr_task = asyncio.create_task(drain_stderr(proc.stderr))
                    assert proc.stdout is not None
                    while not self._stopping:
                        raw = await proc.stdout.readline()
                        if not raw:
                            break
                        if self.handle_event_line(raw.decode('utf-8', errors='replace')):
                            backoff = 2.0
                    rc = await proc.wait()
                    self._ready_event.set()
                    if not self._stopping:
                        LOG.warning('airdesk-awdl-bridge exited unexpectedly (code=%s)', rc)
                except asyncio.CancelledError:
                    await self._terminate_proc(proc)
                    raise
                finally:
                    if stderr_task is not None:
                        stderr_task.cancel()
                        await asyncio.gather(stderr_task, return_exceptions=True)
                    if self._proc is proc:
                        self._proc = None
                    self._reset_state()
                    self._cleanup_temp_pin()

                if not self._stopping:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2.0, 15.0)
        except asyncio.CancelledError:
            pass

    async def _terminate_proc(self, proc: asyncio.subprocess.Process | None) -> None:
        if proc is None or proc.returncode is not None:
            return
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        except OSError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                return
            except OSError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (TimeoutError, OSError):
                pass

    async def stop(self) -> None:
        self._stopping = True
        proc = self._proc
        if proc is not None:
            await self._terminate_proc(proc)
        if self._runner_task is not None:
            if not self._runner_task.done():
                self._runner_task.cancel()
            await asyncio.gather(self._runner_task, return_exceptions=True)
            self._runner_task = None
        self._proc = None
        self._cleanup_temp_pin()
        self._reset_state()
