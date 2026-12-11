from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import socket  # Re-exported for test monkeypatching (backend.main.socket)
import subprocess  # Re-exported for test monkeypatching (backend.main.subprocess)
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

# Support both `python -m backend.main` and `python backend/main.py` from the checkout.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import psutil  # Re-exported for test monkeypatching (backend.main.psutil)
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from backend import pairing as _pairing
from backend.app_paths import get_data_dir, get_frontend_dist_dir
from backend.collectors.ai_monitor import AiMonitor
from backend.collectors.daily_stats import DailyStatsCollector
from backend.collectors.lyrics_provider import LyricsProvider, Result
from backend.collectors.media_collector import SETTINGS_PATH as DEFAULT_SETTINGS_PATH, MediaCollector
from backend.collectors.netease_probe import upcoming_track_metas
from backend.collectors.system_collector import SystemCollector
from backend.collectors.weather_collector import WeatherCollector
from backend.awdl_manager import AwdlBridgeManager
from backend.demo_presets import DemoPresets
from backend.ios_usb_manager import IosUsbManager
from backend.pairing import (
    _DARWIN_SKIP_IF_PREFIXES,
    _FAKE_IP_NET,
    _GENERIC_SKIP_IF_TOKENS,
    _discover_bonjour_hostname,
    _discover_lan_ipv4s,
    _discover_usb_bridge_ipv4s,
    _is_usable_lan_ipv4,
    render_pair_page as _render_pair_page,
    render_qr_svg,
)
from backend.schemas import (
    AirDeskCommand, AirDeskSnapshot, AiEventInput, ConnectionMeta, MediaState, SystemMetrics, TabletEcoOptions, WeatherState,
)
from backend.tablet_power import TabletPowerManager
from backend.usb_manager import UsbManager

PORT = int(os.getenv('AIRDESK_PORT', '18720'))
_DEFAULT_FRONTEND_DIST = get_frontend_dist_dir()
FRONTEND_DIST = _DEFAULT_FRONTEND_DIST
DIST = FRONTEND_DIST
LOG = logging.getLogger(__name__)


_DEFAULT_LAN_PIN_PATH = get_data_dir() / 'lan_pin.txt'
LAN_PIN_PATH = _DEFAULT_LAN_PIN_PATH
LAN_PIN_MAX_FAILURES = 5
LAN_PIN_LOCKOUT_SECONDS = 60.0
_lan_pin_lock = threading.Lock()
_lan_pin_failures: dict[str, tuple[int, float]] = {}


def _resolve_lan_pin_path() -> Path:
    if LAN_PIN_PATH != _DEFAULT_LAN_PIN_PATH:
        return LAN_PIN_PATH
    return get_data_dir() / 'lan_pin.txt'


def _resolve_frontend_dist() -> Path:
    if DIST != _DEFAULT_FRONTEND_DIST:
        return DIST
    if FRONTEND_DIST != _DEFAULT_FRONTEND_DIST:
        return FRONTEND_DIST
    return get_frontend_dist_dir()


def reset_lan_pin_rate_limit() -> None:
    with _lan_pin_lock:
        _lan_pin_failures.clear()


def _check_lan_pin_client(host: str | None, *provided: str | None) -> tuple[bool, bool]:
    """Return (allowed, locked_out) for a non-loopback client."""
    key = (host or 'unknown').casefold()
    now = time.monotonic()
    with _lan_pin_lock:
        count, locked_until = _lan_pin_failures.get(key, (0, 0.0))
        if locked_until > now:
            return False, True
        if locked_until:
            count, locked_until = 0, 0.0
            _lan_pin_failures.pop(key, None)

    if _pin_matches(*provided):
        with _lan_pin_lock:
            _lan_pin_failures.pop(key, None)
        return True, False

    has_attempt = any(pin is not None and pin != '' for pin in provided)
    if has_attempt:
        with _lan_pin_lock:
            count, _ = _lan_pin_failures.get(key, (0, 0.0))
            count += 1
            until = now + LAN_PIN_LOCKOUT_SECONDS if count >= LAN_PIN_MAX_FAILURES else 0.0
            _lan_pin_failures[key] = (count, until)
            if len(_lan_pin_failures) > 256:
                _lan_pin_failures.pop(next(iter(_lan_pin_failures)))
            if until > now:
                return False, True
    return False, False


def get_or_create_lan_pin(pin_path: Path | None = None) -> str:
    override = os.getenv('AIRDESK_LAN_PIN', '').strip()
    if 4 <= len(override) <= 16:
        return override
    path = _resolve_lan_pin_path() if pin_path is None else pin_path
    with _lan_pin_lock:
        try:
            saved = path.read_text(encoding='utf-8').strip()
            if len(saved) == 4 and saved.isascii() and saved.isdecimal() and saved[0] != '0':
                return saved
        except (FileNotFoundError, UnicodeError):
            pass
        pin = str(1000 + secrets.randbelow(9000))
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', delete=False, dir=path.parent) as file:
                tmp = Path(file.name)
                file.write(pin)
            tmp.replace(path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return pin


def is_loopback_host(host: str | None) -> bool:
    return host is None or host.casefold() in {'127.0.0.1', '::1', 'localhost', 'testclient', '::ffff:127.0.0.1'}


def _pin_matches(*provided: str | None) -> bool:
    candidates = [pin.encode('utf-8') for pin in provided if pin is not None and 4 <= len(pin) <= 16]
    if not candidates:
        return False
    expected = get_or_create_lan_pin().encode('utf-8')
    return any(hmac.compare_digest(pin, expected) for pin in candidates)


def _loopback_request(request: Request | WebSocket) -> bool:
    return is_loopback_host(request.client.host if request.client else None)


def _http_pin_matches(request: Request) -> bool:
    return _pin_matches(request.headers.get('x-airdesk-pin'), request.query_params.get('pin'))


async def _require_lan_pin(request: Request) -> None:
    if _loopback_request(request):
        return
    allowed, locked = _check_lan_pin_client(
        request.client.host if request.client else None,
        request.headers.get('x-airdesk-pin'),
        request.query_params.get('pin'),
    )
    if locked:
        raise HTTPException(429, 'lan_pin_rate_limited')
    if not allowed:
        raise HTTPException(401, 'lan_pin_required')


def _same_ws_origin(origin_header: str, host_header: str) -> bool:
    try:
        origin, host = urlsplit(origin_header), urlsplit(f'//{host_header.strip()}')
        default_port = {'http': 80, 'https': 443}.get(origin.scheme)
        if (default_port is None or not origin.hostname or not host.hostname
                or origin.username is not None or host.username is not None
                or origin.path or origin.query or origin.fragment or host.path or host.query or host.fragment):
            return False
        origin_port = origin.port if origin.port is not None else default_port
        host_port = host.port if host.port is not None else default_port
        origin_host = origin.hostname.rstrip('.').casefold()
        target_host = host.hostname.rstrip('.').casefold()
        return bool(origin_host) and origin_host == target_host and origin_port == host_port
    except ValueError:
        return False


async def _require_loopback(request: Request) -> None:
    if not _loopback_request(request):
        raise HTTPException(403, 'loopback_only')


def discover_lan_info(host: str | None = None, port: int = PORT) -> dict[str, object]:
    return _pairing.discover_lan_info(
        host=host,
        port=port,
        pin_provider=get_or_create_lan_pin,
        bonjour_resolver=_discover_bonjour_hostname,
        is_loopback=is_loopback_host,
    )


_build_id_cache: dict[Path, tuple[int, int, str]] = {}


def _read_build_id(dist: Path) -> str:
    index = dist / 'index.html'
    try:
        stat = index.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = _build_id_cache.get(index)
        if cached is not None and cached[:2] == stamp:
            return cached[2]
        build_id = hashlib.sha1(index.read_bytes()).hexdigest()[:12]
    except FileNotFoundError:
        _build_id_cache.pop(index, None)
        return ''
    _build_id_cache[index] = (*stamp, build_id)
    return build_id


class AirDesk:
    def __init__(self, port: int, lyrics: LyricsProvider, client: httpx.AsyncClient | None = None,
                 dist: Path | None = None) -> None:
        resolved_dist = _resolve_frontend_dist() if dist is None else dist
        self.port, self.lyrics = port, lyrics
        self.dist = resolved_dist
        self.build_id = _read_build_id(resolved_dist)
        self.media = MediaCollector(client=client, on_update=self._on_media_asset_ready)
        settings_path = self.media._settings_path
        self.daily_stats = DailyStatsCollector(
            None if settings_path == DEFAULT_SETTINGS_PATH else settings_path.with_name('daily_stats.json')
        )
        self.system = SystemCollector()
        self.weather_collector = WeatherCollector(client)
        self.weather = WeatherState()
        self.ai = AiMonitor()
        self.usb = UsbManager(port)
        self.ios_usb = IosUsbManager(port, on_state_change=self.publish)
        self.awdl = AwdlBridgeManager(
            port,
            pin_path=_resolve_lan_pin_path(),
            name_resolver=_discover_bonjour_hostname,
            on_state_change=self.publish,
        )
        self._last_usb_wall = time.time()
        self._last_usb_mono = time.monotonic()
        self.tablet_power = TabletPowerManager(adb_runner=self.usb._adb)
        self.skip_shutdown_restore: bool = False
        self.tablet_eco_mode = os.getenv('AIRDESK_TABLET_ECO', '1').strip().lower() not in {'0', 'false', 'off', 'no'}
        self.tablet_eco_options: TabletEcoOptions = self._load_eco_options()
        self.tablet_eco_applied = False
        self.tablet_eco_summary: list[str] = []
        self._eco_applied_serial: str | None = None
        self._eco_lock = asyncio.Lock()
        self.demo = DemoPresets()
        self.live_media = MediaState(preferred_source=self.media.preferred_source)
        self.metrics = SystemMetrics()
        self.usb_connected, self.device_model = False, None
        self.subscribers: set[asyncio.Event] = set()
        self._media_lock = asyncio.Lock()
        self._track: tuple | None = None
        self._lyric_job: asyncio.Task | None = None
        self._lyric_result: Result = ('none', [])
        self._lyric_queue_job: asyncio.Task[None] | None = None
        self._lyric_queues: OrderedDict[str, float] = OrderedDict()
        self._lyric_prefetch_jobs: dict[str, asyncio.Task[Result]] = {}
        self._prefetched_lyrics: OrderedDict[str, tuple[float, Result]] = OrderedDict()

    def _load_eco_options(self) -> TabletEcoOptions:
        try:
            return TabletEcoOptions.model_validate(self.media._read_settings().get('tablet_eco_options', {}))
        except ValidationError:
            LOG.warning('Invalid saved tablet eco options; using defaults')
            return TabletEcoOptions()

    def _save_eco_options(self, options: TabletEcoOptions) -> None:
        settings = self.media._read_settings()
        settings['tablet_eco_options'] = options.model_dump()
        self.media._atomic_write(self.media._settings_path, json.dumps(settings, ensure_ascii=False).encode('utf-8'))

    def ipad_transport_status(self) -> tuple[bool, str, bool, str]:
        usb_active = bool(self.ios_usb.connected)
        awdl_peers = int(self.awdl.connected_peers)
        awdl_ready = bool(self.awdl.ready)
        awdl_service_name = str(self.awdl.service_name or '')
        if usb_active:
            return True, 'usb', awdl_ready, awdl_service_name
        if awdl_peers > 0:
            return True, 'awdl', awdl_ready, awdl_service_name
        return False, '', awdl_ready, awdl_service_name

    def snapshot(self) -> AirDeskSnapshot:
        now = int(time.time() * 1000)
        demo = self.demo.enabled
        media = self.demo.media(now) if demo else self.live_media
        if not demo and media.is_playing and media.position_updated_at > 0:
            position = media.position_ms + max(0, now - media.position_updated_at)
            if media.duration_ms > 0:
                position = min(position, media.duration_ms)
            media = media.model_copy(update={'position_ms': position, 'position_updated_at': now})
        ipad_connected, ipad_transport, awdl_ready, awdl_service_name = self.ipad_transport_status()
        return AirDeskSnapshot(media=media,
                               ai=self.demo.ai() if demo else self.ai.snapshot(),
                               system=self.demo.system() if demo else self.metrics,
                               weather=self.demo.weather() if demo else self.weather,
                               daily=self.demo.daily_summary() if demo else self.daily_stats.summary(),
                               meta=ConnectionMeta(server_time_ms=now, port=self.port, demo_mode=demo,
                                                   usb_connected=self.usb_connected, device_model=self.device_model,
                                                   tablet_eco_mode=self.tablet_eco_mode,
                                                   tablet_eco_applied=self.tablet_eco_applied,
                                                   tablet_eco_summary=self.tablet_eco_summary,
                                                   tablet_eco_options=self.tablet_eco_options,
                                                   build_id=self.build_id,
                                                   host_platform=sys.platform,
                                                   ipad_connected=ipad_connected,
                                                   ipad_transport=ipad_transport,
                                                   awdl_ready=awdl_ready,
                                                   awdl_service_name=awdl_service_name))

    def publish(self) -> None:
        for subscriber in self.subscribers:
            subscriber.set()

    def _on_media_asset_ready(self) -> None:
        cover = self.media.current_cover_url()
        if cover != self.live_media.cover_data_url:
            self.live_media = self.live_media.model_copy(update={'cover_data_url': cover})
            self.publish()

    async def poll_audio(self) -> None:
        volume, muted = await self.media.poll_audio()
        self._publish_audio(volume, muted)

    def _publish_audio(self, volume: int, muted: bool) -> None:
        fields = dict(volume=volume, is_muted=muted, audio_outputs=self.media.audio_outputs,
                      active_audio_output_id=self.media.active_audio_output_id)
        if any(getattr(self.live_media, key) != value for key, value in fields.items()):
            self.live_media = self.live_media.model_copy(update=fields)
            self.publish()

    async def poll_media(self) -> None:
        async with self._media_lock:
            await self._refresh_media()

    def _cached_prefetched_lyrics(self, song_id: str) -> Result | None:
        entry = self._prefetched_lyrics.pop(song_id, None)
        if entry and entry[0] > time.monotonic():
            self._prefetched_lyrics[song_id] = entry
            return entry[1]
        return None

    def _schedule_lyric_prefetch(self, song_id: str) -> None:
        now = time.monotonic()
        if self._lyric_queues.get(song_id, 0) > now:
            return
        self._lyric_queues[song_id] = now + 15
        self._lyric_queues.move_to_end(song_id)
        if len(self._lyric_queues) > 128:
            self._lyric_queues.popitem(last=False)
        if self._lyric_queue_job is not None:
            self._lyric_queue_job.cancel()
        self._lyric_queue_job = asyncio.create_task(self._prefetch_upcoming_lyrics(song_id))

    async def _prefetch_upcoming_lyrics(self, song_id: str) -> None:
        for next_id, title, artist, album, duration_ms, _ in await asyncio.to_thread(upcoming_track_metas, song_id, 2):
            if next_id == song_id or next_id in self._lyric_prefetch_jobs or self._cached_prefetched_lyrics(next_id):
                continue
            self._lyric_prefetch_jobs[next_id] = asyncio.create_task(
                self._prefetch_lyrics(title, artist, album, duration_ms, next_id)
            )

    async def _prefetch_lyrics(self, title: str, artist: str, album: str, duration_ms: int, song_id: str) -> Result:
        try:
            result = await self.lyrics.fetch(title, artist, album, duration_ms, song_id)
            # SMTC metadata can differ from playingList. Reuse prefetches by song ID.
            ttl = 900 if result[0] == 'not_found' else 30 * 86400
            self._prefetched_lyrics[song_id] = (time.monotonic() + ttl, result)
            if len(self._prefetched_lyrics) > 128:
                self._prefetched_lyrics.popitem(last=False)
            return result
        except Exception:
            LOG.exception('Lyrics prefetch failed for song %s', song_id)
            return 'not_found', []
        finally:
            self._lyric_prefetch_jobs.pop(song_id, None)

    async def _load_track_lyrics(self, state: MediaState, song_id: str | None) -> Result:
        if song_id:
            if (cached := self._cached_prefetched_lyrics(song_id)) is not None:
                return cached
            if (job := self._lyric_prefetch_jobs.get(song_id)) is not None:
                return await asyncio.shield(job)
        return await self.lyrics.fetch(state.title, state.artist, state.album, state.duration_ms, song_id)

    async def _refresh_media(self) -> None:
        prev = self.live_media
        state = await self.media.collect()
        song_id = getattr(self.media, 'last_netease_song_id', None)
        track = (state.title, state.artist, song_id) if state.is_available and (state.title or song_id) else None
        if track and song_id:
            self._schedule_lyric_prefetch(song_id)
        changed = False
        old_lyric_job = None
        if track != self._track:
            self._track = track
            changed = True
            if self._lyric_job is not None:
                self._lyric_job.cancel()
                old_lyric_job = self._lyric_job
            cached = self._cached_prefetched_lyrics(song_id) if song_id else None
            self._lyric_job = asyncio.create_task(self._load_track_lyrics(state, song_id)) if track and cached is None else None
            self._lyric_result = cached if track and cached is not None else ('loading' if track else 'none', [])
        if self._lyric_job is not None and self._lyric_job.done():
            try:
                self._lyric_result = self._lyric_job.result()
            except Exception:
                LOG.exception('Lyrics lookup failed')
                self._lyric_result = ('not_found', [])
            self._lyric_job = None
            changed = True
        self.live_media = state.model_copy(update={
            'lyrics_status': self._lyric_result[0], 'lyrics': self._lyric_result[1],
            'audio_outputs': self.media.audio_outputs, 'active_audio_output_id': self.media.active_audio_output_id,
        })
        daily_changed = not self.demo.enabled and self.daily_stats.record_media(self.live_media)
        # Push immediately on playback changes, lyric or cover arrival, or a manual seek.
        if (
            changed
            or daily_changed
            or prev.is_playing != self.live_media.is_playing
            or prev.is_available != self.live_media.is_available
            or prev.source_app != state.source_app
            or prev.preferred_source != state.preferred_source
            or prev.available_sources != state.available_sources
            or prev.is_liked != state.is_liked
            or prev.can_like != state.can_like
            or prev.cover_data_url != self.live_media.cover_data_url
            or abs(self.live_media.position_ms - prev.position_ms) > 1500
        ):
            self.publish()
        if old_lyric_job is not None:
            await asyncio.gather(old_lyric_job, return_exceptions=True)

    async def poll_weather(self) -> None:
        weather = await self.weather_collector.collect()
        if weather != self.weather:
            self.weather = weather
            self.publish()

    async def poll_system(self) -> None:
        self.metrics = await self.system.collect()

    async def poll_ai(self) -> None:
        before = self.ai.snapshot()
        await self.ai.scan()
        snapshot = self.ai.snapshot()
        if self.daily_stats.record_ai(snapshot) or snapshot != before:
            self.publish()

    def _clear_tablet_eco(self) -> None:
        self._eco_applied_serial = None
        self.tablet_eco_applied = False
        self.tablet_eco_summary = []

    async def _sync_tablet_eco(self, executable: Path, serial: str, *, force: bool = False) -> None:
        # Callers hold _eco_lock so a toggle cannot race a USB poll.
        if not force and self.tablet_eco_mode and self._eco_applied_serial == serial:
            return
        self._clear_tablet_eco()
        try:
            if self.tablet_eco_mode:
                self.tablet_eco_applied, self.tablet_eco_summary = await self.tablet_power.apply_eco(
                    executable, serial, self.tablet_eco_options,
                )
                if self.tablet_eco_applied:
                    self._eco_applied_serial = serial
            else:
                await self.tablet_power.restore(executable, serial)
        except (OSError, ValueError):
            LOG.exception('Could not sync tablet eco settings for %s', serial)

    async def poll_usb(self) -> None:
        wall, mono = time.time(), time.monotonic()
        wall_drift = abs((wall - self._last_usb_wall) - (mono - self._last_usb_mono))
        self._last_usb_wall, self._last_usb_mono = wall, mono

        build_id = _read_build_id(self.dist)
        if build_id != self.build_id:
            self.build_id = build_id
            self.publish()

        def metadata():
            return (self.usb_connected, self.device_model, self.tablet_eco_applied, self.tablet_eco_summary)

        async with self._eco_lock:
            before = metadata()
            if wall_drift > 15.0:
                connected, model = await self.usb.check(force_verify=True)
            else:
                connected, model = await self.usb.check()
            self.usb_connected, self.device_model = connected, model
            serial, executable = self.usb.last_serial, self.usb.last_executable
            try:
                if not connected:
                    self._clear_tablet_eco()
                elif serial and executable:
                    if self.tablet_eco_mode and self._eco_applied_serial != serial:
                        await self._sync_tablet_eco(executable, serial)
                    elif not self.tablet_eco_mode and self.tablet_power.has_backup(serial):
                        await self._sync_tablet_eco(executable, serial)
            finally:
                if metadata() != before:
                    self.publish()

    async def command(self, command: AirDeskCommand) -> tuple[bool, str]:
        action = command.type
        status = None
        if action == 'tablet_eco_mode':
            if command.enabled is None:
                return False, 'enabled_required'
            async with self._eco_lock:
                self.tablet_eco_mode = bool(command.enabled)
                if self.usb.last_executable and self.usb.last_serial:
                    await self._sync_tablet_eco(self.usb.last_executable, self.usb.last_serial)
                self.publish()
            return True, 'enabled' if command.enabled else 'restored'
        if action == 'tablet_eco_options':
            if command.eco_options is None:
                return False, 'eco_options_required'
            async with self._eco_lock:
                # Media source changes share the same settings file.
                async with self._media_lock:
                    try:
                        self._save_eco_options(command.eco_options)
                    except OSError:
                        LOG.exception('Could not save tablet eco options')
                        return False, 'failed'
                    self.tablet_eco_options = command.eco_options
                if self.tablet_eco_mode and self.usb.last_executable and self.usb.last_serial:
                    await self._sync_tablet_eco(self.usb.last_executable, self.usb.last_serial, force=True)
                self.publish()
            return True, 'updated'
        if action == 'pomodoro_completed':
            if command.minutes is None:
                return False, 'minutes_required'
            self.daily_stats.record_focus(command.minutes)
            self.publish()
            return True, 'recorded'
        if action == 'demo_mode':
            self.demo.configure(command.enabled, command.preset)
            if self.demo.enabled:
                self.daily_stats.break_media()
            applied = True
        elif (action == 'media_volume' and command.volume is None
              or action == 'ai_acknowledge' and not command.task_id
              or action == 'media_set_source' and not MediaCollector.valid_source(command.source)
              or action == 'media_set_audio_output' and not command.device_id):
            applied = False
        elif self.demo.enabled and (action != 'ai_acknowledge' or command.task_id.startswith('demo:')):
            applied = self.demo.control(action, command.volume, command.task_id, source=command.source,
                                        device_id=command.device_id)
        elif action == 'ai_acknowledge':
            applied = self.ai.acknowledge(command.task_id)
        elif action == 'media_like_toggle':
            applied, status = await self.media.toggle_like()
            if applied:
                await self.poll_media()
        elif action in {'media_volume', 'media_mute_toggle'}:
            applied = (await self.media.set_volume(command.volume) if action == 'media_volume'
                       else await self.media.toggle_mute())
            if applied:
                self._publish_audio(*self.media.audio_state)
        elif action == 'media_set_audio_output':
            applied = await self.media.set_audio_output(command.device_id)
            self._publish_audio(*self.media.audio_state)
        elif action == 'media_set_source':
            async with self._media_lock:
                applied = await self.media.set_preferred_source(command.source)
                if applied:
                    await self._refresh_media()
        else:
            methods = {'media_play_pause': self.media.play_pause, 'media_next': self.media.next,
                       'media_prev': self.media.prev}
            applied = await methods[action]()
            if applied:
                await self.poll_media()
        self.publish()
        return applied, status or ('applied' if applied else 'failed')

    async def close(self) -> None:
        self.daily_stats.flush()

        async def restore_tablet() -> None:
            async with self._eco_lock:
                executable = self.usb.last_executable
                serial = self._eco_applied_serial or self.usb.last_serial
                if executable and serial:
                    await self.tablet_power.restore(executable, serial)

        if not self.skip_shutdown_restore:
            try:
                await asyncio.wait_for(restore_tablet(), timeout=6.0)
            except Exception:
                LOG.exception('Could not restore tablet settings on shutdown; backup retained for recovery')

        await asyncio.gather(
            self.awdl.stop(),
            self.ios_usb.stop(),
            return_exceptions=True,
        )
        jobs = [self._lyric_job, self._lyric_queue_job, *self._lyric_prefetch_jobs.values()]
        pending = [job for job in jobs if job is not None]
        for job in pending:
            job.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await self.media.close()


async def periodic(action, interval: float) -> None:
    while True:
        start = time.monotonic()
        try:
            await action()
        except Exception:
            LOG.exception('AirDesk poll failed: %s', action.__name__)
        await asyncio.sleep(max(0.05, interval - (time.monotonic() - start)))


class SpaFiles(StaticFiles):
    async def get_response(self, path, scope):
        # StaticFiles normalizes URL paths to OS-native separators.
        namespace = path.replace('\\', '/').lstrip('/').split('/', 1)[0]
        # Normalization can strip an API prefix when a path contains `..`.
        raw_namespace = scope['path'].lstrip('/').split('/', 1)[0]
        if namespace in {'api', 'ws'} or raw_namespace in {'api', 'ws'}:
            raise StarletteHTTPException(404)
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as error:
            if (error.status_code != 404 or scope['method'] not in {'GET', 'HEAD'}
                    or Path(path).suffix or namespace == 'assets'):
                raise
            return await super().get_response('index.html', scope)


def _native_bridge_disabled() -> bool:
    return os.getenv('AIRDESK_DISABLE_NATIVE_BRIDGE', '').strip().lower() in {'1', 'true', 'yes', 'on'}


def create_app(port: int = PORT, dist: Path | None = None, host: str | None = None) -> FastAPI:
    resolved_dist = _resolve_frontend_dist() if dist is None else dist

    def _effective_host() -> str:
        return host if host is not None else os.environ.get('AIRDESK_HOST', '127.0.0.1')

    async def _build_lan_info(app_instance: FastAPI) -> dict[str, object]:
        info = dict(await asyncio.to_thread(discover_lan_info, _effective_host(), port))
        info.setdefault('usbBridgeUrls', [])
        state: AirDesk | None = getattr(app_instance.state, 'airdesk', None)
        if state is not None:
            ipad_connected, ipad_transport, awdl_ready, awdl_service_name = state.ipad_transport_status()
        else:
            ipad_connected, ipad_transport, awdl_ready, awdl_service_name = False, '', False, ''
        info.update({
            'awdlReady': awdl_ready,
            'awdlServiceName': awdl_service_name,
            'ipadConnected': ipad_connected,
            'ipadTransport': ipad_transport,
        })
        return info

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(timeout=httpx.Timeout(5), headers={'User-Agent': 'AirDesk/1.0'}) as client:
            state = app.state.airdesk = AirDesk(port, LyricsProvider(client), client, dist=resolved_dist)
            if sys.platform == 'darwin' and not _native_bridge_disabled():
                get_or_create_lan_pin()
                try:
                    await state.ios_usb.start()
                except Exception:
                    LOG.exception('Failed to start IosUsbManager')
                try:
                    await state.awdl.start()
                except Exception:
                    LOG.exception('Failed to start AwdlBridgeManager')
            workers = [asyncio.create_task(periodic(poll, interval)) for poll, interval in (
                (state.poll_media, 0.25), (state.poll_audio, 1.5), (state.poll_system, 1.5),
                (state.poll_ai, 1.0), (state.poll_usb, 3.0), (state.poll_weather, 1800.0))]
            try:
                yield
            finally:
                for worker in workers:
                    worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                await state.close()

    app = FastAPI(title='AirDesk', lifespan=lifespan)

    @app.get('/api/health')
    async def health():
        return {'ok': True}

    @app.get('/api/lan-status')
    async def lan_status(request: Request):
        loopback = _loopback_request(request)
        return {'lanAuthRequired': not loopback, 'authorized': loopback or _http_pin_matches(request)}

    @app.get('/api/lan-info', dependencies=[Depends(_require_loopback)])
    async def lan_info(request: Request):
        return await _build_lan_info(request.app)

    @app.get('/pair', response_class=HTMLResponse, dependencies=[Depends(_require_loopback)])
    async def pair_page(request: Request):
        info = await _build_lan_info(request.app)
        return HTMLResponse(_render_pair_page(info), headers={'Cache-Control': 'no-store'})

    @app.get('/api/snapshot', dependencies=[Depends(_require_lan_pin)])
    async def snapshot(request: Request):
        return request.app.state.airdesk.snapshot().model_dump(by_alias=True)

    @app.get('/api/cover/{cover_id}', dependencies=[Depends(_require_lan_pin)])
    async def cover(cover_id: str, request: Request):
        data = request.app.state.airdesk.media.get_cover_bytes(cover_id)
        if data is None:
            raise HTTPException(404, 'Cover not found')
        return Response(data, media_type='image/jpeg', headers={
            'Cache-Control': 'public, max-age=31536000, immutable' if _loopback_request(request) else 'private, no-store',
        })

    @app.post('/api/control', dependencies=[Depends(_require_lan_pin)])
    async def control(command: AirDeskCommand, request: Request):
        if command.type == 'pomodoro_completed' and command.minutes is None:
            raise HTTPException(422, 'minutes is required for pomodoro_completed')
        if command.type == 'tablet_eco_mode' and command.enabled is None:
            raise HTTPException(422, 'enabled is required for tablet_eco_mode')
        if command.type == 'tablet_eco_options' and command.eco_options is None:
            raise HTTPException(422, 'ecoOptions is required for tablet_eco_options')
        if command.type == 'media_volume' and command.volume is None:
            raise HTTPException(422, 'volume is required for media_volume')
        if command.type == 'ai_acknowledge' and not command.task_id:
            raise HTTPException(422, 'taskId is required for ai_acknowledge')
        if command.type == 'media_set_source' and not MediaCollector.valid_source(command.source):
            raise HTTPException(422, 'A non-empty source is required for media_set_source')
        if command.type == 'media_set_audio_output' and not command.device_id:
            raise HTTPException(422, 'deviceId is required for media_set_audio_output')
        applied, status = await request.app.state.airdesk.command(command)
        return {'ok': applied, 'status': status}

    @app.post('/api/ai-event', dependencies=[Depends(_require_lan_pin)])
    async def ai_event(event: AiEventInput, request: Request):
        state: AirDesk = request.app.state.airdesk
        task = state.ai.ingest_event(event)
        state.publish()
        return {'ok': True, 'task': task.model_dump(by_alias=True)}

    @app.websocket('/ws')
    async def websocket(socket: WebSocket):
        origin = socket.headers.get('origin')
        if origin is not None and not _same_ws_origin(origin, socket.headers.get('host', '')):
            await socket.close(code=4403)
            return
        if not _loopback_request(socket):
            allowed, locked = _check_lan_pin_client(
                socket.client.host if socket.client else None,
                socket.query_params.get('pin'),
            )
            if locked:
                await socket.close(code=4429, reason='lan_pin_rate_limited')
                return
            if not allowed:
                await socket.close(code=4401, reason='lan_pin_required')
                return
        await socket.accept()
        state: AirDesk = socket.app.state.airdesk
        updated = asyncio.Event()
        state.subscribers.add(updated)

        async def send():
            while True:
                updated.clear()
                await asyncio.wait_for(socket.send_json(state.snapshot().model_dump(by_alias=True)), timeout=2.0)
                try:
                    await asyncio.wait_for(updated.wait(), timeout=1)
                except TimeoutError:
                    pass

        async def receive():
            while True:
                message = await socket.receive()
                if message['type'] == 'websocket.disconnect':
                    return
                try:
                    payload = message.get('text') if message.get('text') is not None else message.get('bytes', b'')
                    command = AirDeskCommand.model_validate_json(payload)
                except ValidationError:
                    continue
                await state.command(command)

        workers = [asyncio.create_task(send()), asyncio.create_task(receive())]
        try:
            done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
            for worker in done:
                if not worker.cancelled():
                    worker.result()
        except TimeoutError:
            try:
                await asyncio.wait_for(socket.close(code=1011), timeout=2.0)
            except (TimeoutError, WebSocketDisconnect, OSError, RuntimeError):
                pass
        except (WebSocketDisconnect, OSError, RuntimeError, asyncio.CancelledError):
            pass
        finally:
            state.subscribers.discard(updated)
            for worker in workers:
                worker.cancel()
            try:
                await asyncio.gather(*workers, return_exceptions=True)
            except asyncio.CancelledError:
                pass

    if (resolved_dist / 'index.html').is_file():
        app.mount('/', SpaFiles(directory=resolved_dist, html=True), name='spa')
    return app


app = create_app()

if __name__ == '__main__':
    import uvicorn

    uvicorn.run(app, host=os.environ.get('AIRDESK_HOST', '127.0.0.1'), port=PORT)
