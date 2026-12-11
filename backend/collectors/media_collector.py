from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import warnings
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from backend.app_paths import get_data_dir
from backend.collectors import macos_audio
from backend.collectors.macos_media import MacMediaSnapshot, MacOSMediaBackend, search_netease_cover
from backend.collectors.netease_probe import (
    NetEaseProbe, load_liked_song_ids, trigger_netease_like_hotkey, upcoming_tracks,
)
from backend.schemas import AudioOutputDevice, MediaState


COVER_CACHE_DIR = get_data_dir() / 'covers'
SETTINGS_PATH = get_data_dir() / 'settings.json'
MAX_HD_COVER_BYTES = 2 * 1024**2
SMTC_TIMEOUT = 2.0
_COVER_ID = re.compile(r'[a-zA-Z0-9._-]+\.jpg')
LOG = logging.getLogger(__name__)
_OUTPUT_KINDS = (
    ('virtual', re.compile(r'vb-audio|voicemeeter|steam streaming|cable|mixline|virtual|blackhole|soundflower|loopback|zoomaudio|teams audio', re.I)),
    ('headphones', re.compile(r'耳机|headphone|headset|earphone|airpods|freebuds|buds|wh-|wf-', re.I)),
    ('display', re.compile(r'nvidia|amd high definition|hdmi|displayport|monitor|q24|studio display|pro display', re.I)),
)
_OUTPUT_ORDER = {'headphones': 0, 'speaker': 1, 'display': 2, 'virtual': 3}
_MUSIC_APPS = re.compile(
    r'cloudmusic|qqmusic|spotify|applemusic|kugou|kuwo|foobar2000|musicbee|aimp|tidal|'
    r'yesplaymusic|lx-music|listen1|itunes|qobuz|deezer|cider|'
    r'com\.apple\.music|com\.netease\.163music|neteasemusic|com\.tencent\.qqmusicmac|'
    r'com\.spotify\.client|com\.tidal\.desktop|com\.colliderli\.iina|org\.videolan\.vlc|com\.apple\.itunes',
    re.I,
)
_BROWSER_APPS = re.compile(
    r'msedge|chrome|firefox|brave|opera|vivaldi|arc\.exe|360se|360chrome|quark|waterfox|zen|'
    r'com\.apple\.safari|com\.google\.chrome|company\.thebrowser\.browser|org\.mozilla\.firefox|'
    r'com\.microsoft\.edgemac|com\.brave\.browser|com\.operasoftware\.opera|com\.vivaldi\.vivaldi|app\.zen-browser\.zen',
    re.I,
)
_STICKY_GRACE_SECONDS = 3.5


class MediaCollector:
    def __init__(
        self, cover_cache_dir: Path | None = None, settings_path: Path | None = None,
        *, client: httpx.AsyncClient | None = None, on_update: Callable[[], None] | None = None,
    ) -> None:
        self._settings_path = settings_path if settings_path is not None else SETTINGS_PATH
        self.preferred_source = self._load_preferred_source()
        self._smtc_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='smtc')
        self._audio_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='audio')
        self._smtc_ready: asyncio.Future | None = None
        self._session_job: asyncio.Task | None = None
        # WinRT objects stay on the SMTC thread.
        self._manager = None
        self._thumbnail = (None, None)
        self._audio_lock = asyncio.Lock()
        self._transport_lock = asyncio.Lock()
        self._like_lock = asyncio.Lock()
        self._cover_bytes: OrderedDict[str, bytes] = OrderedDict()
        self._cover_ids: dict[tuple, str] = {}
        self._active_cover: tuple[str, tuple | None] = ('', None)
        self._cover_cache_dir = COVER_CACHE_DIR if cover_cache_dir is None else cover_cache_dir
        self._hd_cover_jobs: dict[str, asyncio.Task[None]] = {}
        self._hd_cover_retry: dict[str, float] = {}
        self._thumbnail_job: asyncio.Task[None] | None = None
        self._thumbnail_for: tuple[tuple, float] | None = None
        self._prefetch_job: asyncio.Task[None] | None = None
        self._prefetched_for: tuple[str, float] | None = None
        self._client = client
        self._owns_client = client is None
        self._on_update = on_update
        self._closed = False
        self._like_overrides: dict[str, tuple[bool, float]] = {}
        self._audio = (60, False)
        self.audio_outputs: list[AudioOutputDevice] = []
        self.active_audio_output_id: str | None = None
        self._outputs_enumerated_at = 0.0
        # COM objects and initialization belong to the single audio worker.
        self._audio_com = None
        self._volume_endpoint = None
        self._volume_endpoint_id: str | None = None
        self._netease = NetEaseProbe()
        self._mac_media = MacOSMediaBackend()
        self._mac_netease_ids: OrderedDict[tuple, str] = OrderedDict()
        self._mac_cover_retry: dict[tuple, float] = {}
        self.last_netease_song_id: str | None = None
        self._last_netease_playing: MediaState | None = None
        self._awaiting_netease_id: str | None = None
        self._sticky_source: str | None = None
        self._sticky_playing_at: float = 0.0

    @staticmethod
    def valid_source(source: str | None) -> bool:
        return isinstance(source, str) and 0 < len(source.strip()) <= 256 and source.strip().isprintable()

    def _read_settings(self) -> dict:
        try:
            settings = json.loads(self._settings_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return settings if isinstance(settings, dict) else {}

    def _load_preferred_source(self) -> str:
        source = self._read_settings().get('preferred_source')
        return source.strip() if self.valid_source(source) and source.strip().lower() != 'auto' else 'auto'

    def _save_preferred_source(self, source: str) -> bool:
        settings = self._read_settings()
        settings['preferred_source'] = source
        try:
            self._atomic_write(self._settings_path, json.dumps(settings, ensure_ascii=False).encode('utf-8'))
        except OSError:
            return False
        return True

    async def set_preferred_source(self, source: str) -> bool:
        if not self.valid_source(source):
            return False
        source = source.strip()
        source = 'auto' if source.lower() == 'auto' else source
        if not await asyncio.to_thread(self._save_preferred_source, source):
            return False
        self.preferred_source = source
        self.last_netease_song_id = None
        self._last_netease_playing = None
        self._awaiting_netease_id = None
        self._active_cover = ('', None)
        self._sticky_source = None
        self._sticky_playing_at = 0.0
        self._mac_media.reset_sticky()
        return True

    async def close(self) -> None:
        self._closed = True
        jobs = [job for job in (self._session_job, self._thumbnail_job, self._prefetch_job,
                                *self._hd_cover_jobs.values()) if job is not None]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        if self._smtc_ready is not None:
            results = await asyncio.gather(self._smtc_ready, return_exceptions=True)
            if isinstance(results[0], asyncio.AbstractEventLoop):
                results[0].call_soon_threadsafe(results[0].stop)
        if sys.platform == 'win32':
            async with self._audio_lock:
                await asyncio.get_running_loop().run_in_executor(self._audio_executor, self._close_audio_sync)
        await asyncio.gather(*(asyncio.to_thread(executor.shutdown, cancel_futures=True)
                               for executor in (self._smtc_executor, self._audio_executor)))
        self._netease.close()
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    def _run_smtc_loop(self, ready: Future) -> None:
        from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

        init_apartment(ApartmentType.MULTI_THREADED)
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            ready.set_result(loop)
            try:
                loop.run_forever()
            finally:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                self._manager = None
                self._thumbnail = (None, None)
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
                loop.close()
                asyncio.set_event_loop(None)
        finally:
            uninit_apartment()

    async def _on_smtc(self, operation, *args):
        if self._smtc_ready is None:
            ready = Future()
            main_loop = asyncio.get_running_loop()
            runner = main_loop.run_in_executor(self._smtc_executor, self._run_smtc_loop, ready)

            def started_or_failed(done):
                error = done.exception()
                if not ready.done():
                    ready.set_exception(error or RuntimeError('SMTC worker stopped'))
                elif error:
                    LOG.error('SMTC worker failed: %s', error)

            runner.add_done_callback(started_or_failed)
            self._smtc_ready = asyncio.wrap_future(ready)
        loop = await asyncio.shield(self._smtc_ready)
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(operation(*args), loop))

    async def _sessions(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

        if self._manager is None:
            self._manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
        current = self._manager.get_current_session()
        try:
            sessions = list(self._manager.get_sessions())
        except Exception:
            sessions = []
        return ([current] if current is not None else []) + sessions

    @staticmethod
    def _source_tier(app_id: str) -> int:
        if _MUSIC_APPS.search(app_id):
            return 0  # Dedicated music players always beat browser tabs
        if _BROWSER_APPS.search(app_id):
            return 2  # Browser tabs (Bilibili / Twitter / auto-play videos) never hijack music
        return 1

    @staticmethod
    def _is_session_playing(session, playing_status) -> bool:
        try:
            return session.get_playback_info().playback_status == playing_status
        except Exception:
            return False

    @classmethod
    def _select_session(
        cls,
        sessions,
        playing_status,
        preferred_source: str,
        *,
        sticky_source: str | None = None,
        sticky_grace: bool = False,
    ):
        source = preferred_source.lower()
        sticky = (sticky_source or '').lower()
        # Deduplicate while preserving order (Windows current_session first).
        deduped = []
        seen: set[str] = set()
        for s in sessions:
            app = (s.source_app_user_model_id or '').lower()
            if app and app in seen:
                continue
            if app:
                seen.add(app)
            deduped.append((s, app))

        if source != 'auto':
            exact = [item for item in deduped if item[1] == source]
            matching = exact or [item for item in deduped if source in item[1]]
            for session, _ in matching:
                if cls._is_session_playing(session, playing_status):
                    return session
            return matching[0][0] if matching else None

        if not deduped:
            return None

        ranked = [
            (session, app, cls._is_session_playing(session, playing_status), cls._source_tier(app))
            for session, app in deduped
        ]
        playing = [item for item in ranked if item[2]]
        sticky_item = next((item for item in ranked if sticky and item[1] == sticky), None)

        if playing:
            best_tier = min(item[3] for item in playing)
            # Shield a higher-priority sticky source (e.g. music app buffering during track skip)
            # from being hijacked by a lower-priority source (e.g. browser video) for a brief grace window.
            if sticky_grace and sticky_item is not None and sticky_item[3] < best_tier:
                return sticky_item[0]
            best_playing = [item for item in playing if item[3] == best_tier]
            if sticky:
                for item in best_playing:
                    if item[1] == sticky:
                        return item[0]
            return best_playing[0][0]

        if sticky_item is not None:
            return sticky_item[0]
        ranked.sort(key=lambda item: item[3])
        return ranked[0][0]

    async def collect(self) -> MediaState:
        media = MediaState(preferred_source=self.preferred_source)
        if not self._closed:
            if sys.platform == 'win32':
                try:
                    media = await self._read_session()
                except Exception:
                    self.last_netease_song_id = None
                    self._last_netease_playing = None
                    self._active_cover = ('', None)
            elif sys.platform == 'darwin':
                try:
                    media = await self._read_macos_session()
                except Exception:
                    self.last_netease_song_id = None
                    self._active_cover = ('', None)
        volume, muted = self._audio
        return media.model_copy(update={'volume': volume, 'is_muted': muted, 'audio_outputs': self.audio_outputs,
                                        'active_audio_output_id': self.active_audio_output_id})

    async def _read_macos_session(self) -> MediaState:
        preferred = self.preferred_source
        if self._session_job is None:
            async def _read_in_executor() -> MacMediaSnapshot:
                return await asyncio.get_running_loop().run_in_executor(
                    self._smtc_executor, self._mac_media.read_now_playing, preferred,
                )

            self._session_job = asyncio.create_task(_read_in_executor())
        job = self._session_job
        try:
            snap: MacMediaSnapshot = await asyncio.wait_for(asyncio.shield(job), timeout=SMTC_TIMEOUT)
        finally:
            if job.done():
                self._session_job = None
        if preferred != self.preferred_source:
            return await self._read_macos_session()

        media = MediaState(
            is_available=snap.is_available,
            is_playing=snap.is_playing,
            title=snap.title,
            artist=snap.artist,
            album=snap.album,
            source_app=snap.source_app,
            position_ms=snap.position_ms,
            duration_ms=snap.duration_ms,
            position_updated_at=snap.position_updated_at,
            preferred_source=self.preferred_source,
            available_sources=list(snap.available_sources),
            can_like=False,
            is_liked=False,
        )
        if not snap.is_available:
            self.last_netease_song_id = None
            self._active_cover = ('', None)
            return media

        thumbnail_key = (*self._thumbnail_identity(media), snap.track_id)
        song_id = self._mac_netease_ids.get(thumbnail_key, '')
        self.last_netease_song_id = song_id if (song_id and snap.source_app == 'com.netease.163music') else None
        self._active_cover = (song_id, thumbnail_key)
        cover = self.current_cover_url()
        if cover is None:
            self._schedule_macos_cover(thumbnail_key, snap)
        return media.model_copy(update={'cover_data_url': cover})

    def _schedule_macos_cover(self, key: tuple, snap: MacMediaSnapshot) -> None:
        now = time.monotonic()
        if self._closed or (self._thumbnail_job is not None and not self._thumbnail_job.done()):
            return
        if self._mac_cover_retry.get(key, 0.0) > now:
            return
        if self._thumbnail_for and self._thumbnail_for[0] == key and self._thumbnail_for[1] > now:
            return
        self._thumbnail_for = (key, now + 5.0)
        self._thumbnail_job = asyncio.create_task(self._fetch_macos_cover(key, snap))

    async def _download_image_bytes(self, url: str) -> bytes | None:
        parts = urlsplit(url.strip())
        host = (parts.hostname or '').casefold()
        if parts.scheme not in {'http', 'https'} or not host or parts.username is not None or host in {'localhost', '127.0.0.1', '::1'}:
            return None
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=4)
        data = bytearray()
        async with asyncio.timeout(4.0):
            async with self._client.stream('GET', url.strip()) as image:
                image.raise_for_status()
                async for chunk in image.aiter_bytes(chunk_size=64 * 1024):
                    if len(data) + len(chunk) > MAX_HD_COVER_BYTES:
                        raise ValueError('Cover image exceeds size limit')
                    data.extend(chunk)
        raw = bytes(data)
        if raw and not raw.startswith(b'\xff\xd8\xff'):
            raw = await asyncio.to_thread(self._to_jpeg, raw)
        return raw if raw and raw.startswith(b'\xff\xd8\xff') else None

    async def _fetch_macos_cover(self, key: tuple, snap: MacMediaSnapshot) -> None:
        jpeg: bytes | None = None
        try:
            # 1. Apple Music embedded artwork (only when not NetEase)
            if snap.source_app == 'com.apple.Music':
                raw = await asyncio.to_thread(self._mac_media.read_music_artwork_bytes)
                if raw:
                    jpeg = raw if raw.startswith(b'\xff\xd8\xff') else await asyncio.to_thread(self._to_jpeg, raw)
            # 2. Player-supplied artwork URL (e.g. Spotify)
            elif snap.artwork_url and snap.source_app != 'com.netease.163music':
                jpeg = await self._download_image_bytes(snap.artwork_url)

            if jpeg and jpeg.startswith(b'\xff\xd8\xff'):
                self._mac_cover_retry.pop(key, None)
                self._remember_cover(('smtc', *key), jpeg)
                self._notify_cover_update()
                return

            # 3. NetEase Cloud Music 800x800 HD cover enrichment fallback
            if snap.title:
                if self._client is None:
                    self._client = httpx.AsyncClient(timeout=4)
                song_id, cover_url = await search_netease_cover(
                    self._client, snap.title, snap.artist, snap.album,
                )
                if song_id:
                    self._mac_netease_ids[key] = song_id
                    self._mac_netease_ids.move_to_end(key)
                    if len(self._mac_netease_ids) > 128:
                        self._mac_netease_ids.popitem(last=False)
                    if self._active_cover[1] == key:
                        if snap.source_app == 'com.netease.163music':
                            self.last_netease_song_id = song_id
                        self._active_cover = (song_id, key)
                    if cover_url:
                        url = await self._netease_cover(song_id, cover_url)
                        if url:
                            self._notify_cover_update()
                        return
        except Exception:
            LOG.debug('macOS cover fetch failed for %s', snap.title, exc_info=True)

        self._mac_cover_retry[key] = time.monotonic() + 30.0
        if len(self._mac_cover_retry) > 128:
            self._mac_cover_retry.pop(next(iter(self._mac_cover_retry)))

    async def _read_sources(self, preferred_source: str):
        return await asyncio.gather(self._read_smtc(preferred_source), asyncio.to_thread(self._netease.read),
                                    return_exceptions=True)

    async def _read_smtc(self, preferred_source: str) -> MediaState:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionPlaybackStatus as Playback

        try:
            sessions = await self._sessions()
            grace = (time.monotonic() - self._sticky_playing_at) <= _STICKY_GRACE_SECONDS
            session = self._select_session(
                sessions, Playback.PLAYING, preferred_source,
                sticky_source=self._sticky_source, sticky_grace=grace,
            )
        except Exception:
            self._manager = None
            sessions, session = [], None
        sources: dict[str, str] = {}
        for candidate in sessions:
            app = candidate.source_app_user_model_id or ''
            if app:
                sources.setdefault(app.lower(), app)
        fields = dict(preferred_source=preferred_source, available_sources=list(sources.values()))
        if session is None:
            self._thumbnail = (None, None)
            return MediaState(**fields)

        props = await session.try_get_media_properties_async()
        timeline = session.get_timeline_properties()
        now = time.time()
        playing = session.get_playback_info().playback_status == Playback.PLAYING
        app = session.source_app_user_model_id or ''
        if app:
            self._sticky_source = app.lower()
            if playing:
                self._sticky_playing_at = time.monotonic()
        title, artist, album = props.title or '', props.artist or '', props.album_title or ''
        start = timeline.start_time.total_seconds()
        duration = max(0, int((timeline.end_time.total_seconds() - start) * 1000))
        position = timeline.position.total_seconds() - start
        try:
            updated = timeline.last_updated_time.timestamp()
        except (OSError, ValueError, OverflowError):
            updated = 0.0
        # A default WinRT timestamp (e.g. year 1601) is not a valid playback anchor.
        if playing and 0 < updated <= now:
            position += now - updated
        position_ms = max(0, int(position * 1000))
        if duration:
            position_ms = min(position_ms, duration)
        media = MediaState(is_available=True, is_playing=playing, title=title, artist=artist,
                           album=album, source_app=app, position_ms=position_ms, duration_ms=duration,
                           position_updated_at=int(now * 1000), **fields)
        self._thumbnail = (self._thumbnail_identity(media), props.thumbnail)
        return media

    @staticmethod
    def _thumbnail_identity(media: MediaState) -> tuple:
        return (media.source_app, media.title, media.artist, media.album)

    async def _read_session(self) -> MediaState:
        # Don't queue additional reads behind a getter that timed out but is still running.
        if self._session_job is None:
            self._session_job = asyncio.create_task(self._on_smtc(self._read_sources, self.preferred_source))
        job = self._session_job
        try:
            smtc, ne = await asyncio.wait_for(asyncio.shield(job), timeout=SMTC_TIMEOUT)
        finally:
            if job.done():
                self._session_job = None
        if isinstance(smtc, Exception):
            smtc = MediaState(preferred_source=self.preferred_source)
        if isinstance(ne, Exception):
            ne = None
        if smtc.preferred_source != self.preferred_source:
            # A read that timed out previously may have used the old preference.
            return await self._read_session()

        sources = smtc.available_sources
        if ne and not any('cloudmusic' in app.lower() for app in sources):
            sources = [*sources, 'cloudmusic.exe']
        netease_selected = ('cloudmusic' in smtc.source_app.lower() if smtc.is_available
                            else smtc.preferred_source.lower() in ('auto', 'cloudmusic.exe'))
        previous = self._last_netease_playing
        last_id = self.last_netease_song_id
        if ne and ne.is_buffering and previous is not None:
            if smtc.title and smtc.title != previous.title:
                self._awaiting_netease_id = last_id
            elif netease_selected or (smtc.preferred_source == 'auto' and not smtc.is_playing):
                return previous.model_copy(update={'available_sources': sources,
                                                   'cover_data_url': self.current_cover_url()})

        song_id = ''
        media = smtc.model_copy(update={'available_sources': sources})
        if (netease_selected and ne and not ne.is_buffering and (ne.is_playing or ne.is_paused)
                and (not self._awaiting_netease_id or ne.song_id and ne.song_id != self._awaiting_netease_id)):
            song_id = ne.song_id
            self._awaiting_netease_id = None
            media = media.model_copy(update={
                'is_available': True, 'is_playing': ne.is_playing,
                'title': smtc.title or ne.title, 'artist': smtc.artist or ne.artist,
                'album': smtc.album or ne.album, 'source_app': smtc.source_app or 'cloudmusic.exe',
                'position_ms': ne.position_ms, 'duration_ms': ne.duration_ms or smtc.duration_ms,
                'position_updated_at': int(time.time() * 1000),
            })

        liked = await self._is_liked(song_id) if song_id else False
        thumbnail_key = None
        if smtc.is_available and not (self._awaiting_netease_id or (netease_selected and ne and ne.is_buffering)):
            thumbnail_key = (*self._thumbnail_identity(smtc), song_id)
        if song_id:
            await self._active_netease_cover(song_id, ne.cover_url)
        self.last_netease_song_id = song_id or None
        self._active_cover = (song_id, thumbnail_key)
        cover = self.current_cover_url()
        if cover is None and thumbnail_key is not None and (not song_id or song_id in self._hd_cover_retry):
            self._schedule_thumbnail(thumbnail_key)
        media = media.model_copy(update={'cover_data_url': cover, 'can_like': bool(song_id), 'is_liked': liked})
        self._last_netease_playing = media if song_id and media.is_playing else None
        return media

    @staticmethod
    def _normalize_cover_url(url: str) -> str:
        parts = urlsplit(url.strip())
        if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None:
            raise ValueError('Invalid NetEase cover URL')
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != 'param']
        return urlunsplit(('https', parts.netloc, parts.path, urlencode([*query, ('param', '800y800')]), ''))

    @staticmethod
    def _read_cached_cover(path: Path) -> bytes | None:
        try:
            with path.open('rb') as file:
                data = file.read(MAX_HD_COVER_BYTES + 1)
        except OSError:
            return None
        return data if len(data) <= MAX_HD_COVER_BYTES and data.startswith(b'\xff\xd8\xff') else None

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temp = Path(file.name)
            try:
                file.write(data)
                file.close()  # Windows requires the temporary file to be closed before replacement.
                os.replace(temp, path)
            finally:
                file.close()
                temp.unlink(missing_ok=True)

    def _remember_cover(self, key: tuple, data: bytes) -> str:
        digest = hashlib.sha1(data).hexdigest()
        cover_id = f'ne-{key[1]}-{digest[:8]}.jpg' if key[0] == 'netease-hd' else f'smtc-{digest[:12]}.jpg'
        self._cover_ids[key] = cover_id
        self._cover_bytes[cover_id] = data
        self._cover_bytes.move_to_end(cover_id)
        if len(self._cover_bytes) > 24:
            evicted, _ = self._cover_bytes.popitem(last=False)
            self._cover_ids = {key: value for key, value in self._cover_ids.items() if value != evicted}
        # Many tracks can share the same image; bound the identity index too.
        if len(self._cover_ids) > 128:
            self._cover_ids.pop(next(iter(self._cover_ids)))
        return f'/api/cover/{cover_id}'

    def get_cover_bytes(self, cover_id: str) -> bytes | None:
        if not _COVER_ID.fullmatch(cover_id) or '..' in cover_id:
            return None
        data = self._cover_bytes.get(cover_id)
        if data is not None:
            self._cover_bytes.move_to_end(cover_id)
        return data

    def _cover_url(self, key: tuple) -> str | None:
        cover_id = self._cover_ids.get(key)
        if cover_id is not None and self.get_cover_bytes(cover_id) is not None:
            return f'/api/cover/{cover_id}'
        return None

    def current_cover_url(self) -> str | None:
        song_id, thumbnail_key = self._active_cover
        if song_id and (url := self._cover_url(('netease-hd', song_id))):
            return url
        if thumbnail_key is not None and (not song_id or song_id in self._hd_cover_retry):
            return self._cover_url(('smtc', *thumbnail_key))
        return None

    def _notify_cover_update(self) -> None:
        if self._on_update is not None and not self._closed:
            try:
                self._on_update()
            except Exception:
                LOG.exception('Media cover update callback failed')

    async def _is_liked(self, song_id: str) -> bool:
        now = time.monotonic()
        self._like_overrides = {key: value for key, value in self._like_overrides.items() if value[1] > now}
        if song_id in self._like_overrides:
            return self._like_overrides[song_id][0]
        return song_id in await asyncio.to_thread(load_liked_song_ids)

    async def toggle_like(self) -> tuple[bool, str]:
        async with self._like_lock:
            song_id = self.last_netease_song_id
            if not song_id:
                return False, 'no_active_track'
            liked = await self._is_liked(song_id)
            if song_id != self.last_netease_song_id:
                return False, 'track_changed'
            status = await asyncio.to_thread(trigger_netease_like_hotkey)
            if status == 'sent':
                self._like_overrides[song_id] = (not liked, time.monotonic() + 8)
            return status == 'sent', status

    async def _active_netease_cover(self, song_id: str, cover_url: str) -> None:
        now = time.monotonic()
        previous = self._prefetched_for
        if previous is None or previous[0] != song_id or now >= previous[1]:
            if self._prefetch_job is not None:
                self._prefetch_job.cancel()
            self._prefetched_for = (song_id, now + 15)
            self._prefetch_job = asyncio.create_task(self._prefetch_covers(song_id))
        await self._netease_cover(song_id, cover_url)

    async def _prefetch_covers(self, song_id: str) -> None:
        tracks = await asyncio.to_thread(upcoming_tracks, song_id, limit=2)
        await asyncio.gather(*(self._netease_cover(track_id, url) for track_id, url in tracks if track_id != song_id))

    async def _netease_cover(self, song_id: str, cover_url: str) -> str | None:
        if not (1 <= len(song_id) <= 32 and song_id.isascii() and song_id.isdecimal()):
            return None
        key = ('netease-hd', song_id)
        if url := self._cover_url(key):
            return url
        if (song_id in self._hd_cover_jobs or self._closed
                or self._hd_cover_retry.get(song_id, 0) > time.monotonic()):
            return None
        path = self._cover_cache_dir / f'{song_id}.jpg'
        data = await asyncio.to_thread(self._read_cached_cover, path)
        if url := self._cover_url(key):
            return url
        if data is not None:
            return self._remember_cover(key, data)
        if song_id not in self._hd_cover_jobs and not self._closed:
            job = asyncio.create_task(self._fetch_netease_cover(song_id, cover_url, path))
            self._hd_cover_jobs[song_id] = job
            job.add_done_callback(lambda done: self._hd_cover_jobs.pop(song_id, None))
        return None

    async def _fetch_netease_cover(self, song_id: str, cover_url: str, path: Path) -> None:
        try:
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=4)
            async with asyncio.timeout(4):
                if not cover_url:
                    detail = await self._client.get('https://music.163.com/api/song/detail', params={'ids': f'[{song_id}]'})
                    detail.raise_for_status()
                    cover_url = detail.json()['songs'][0]['album']['picUrl']
                if not isinstance(cover_url, str):
                    raise ValueError('Missing NetEase cover URL')
                url = self._normalize_cover_url(cover_url)
                data = bytearray()
                async with self._client.stream('GET', url) as image:
                    image.raise_for_status()
                    async for chunk in image.aiter_bytes(chunk_size=64 * 1024):
                        if len(data) + len(chunk) > MAX_HD_COVER_BYTES:
                            raise ValueError('NetEase cover exceeds cache size limit')
                        data.extend(chunk)
                raw = bytes(data)
                if not raw.startswith(b'\xff\xd8\xff'):
                    raw = await asyncio.to_thread(self._to_jpeg, raw)
                if not raw.startswith(b'\xff\xd8\xff'):
                    raise ValueError('NetEase cover is not a JPEG')
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, KeyError, IndexError, TypeError, TimeoutError, subprocess.SubprocessError):
            self._hd_cover_retry.pop(song_id, None)
            self._hd_cover_retry[song_id] = time.monotonic() + 60
            if len(self._hd_cover_retry) > 128:
                self._hd_cover_retry.pop(next(iter(self._hd_cover_retry)))
            active_id, thumbnail_key = self._active_cover
            if song_id == active_id and thumbnail_key is not None:
                self._schedule_thumbnail(thumbnail_key)
            return

        jpeg = raw
        self._hd_cover_retry.pop(song_id, None)
        self._remember_cover(('netease-hd', song_id), jpeg)
        self._notify_cover_update()
        try:
            await asyncio.to_thread(self._atomic_write, path, jpeg)
        except OSError:
            pass  # Keep the in-memory cover if the disk cache is unavailable.

    def _schedule_thumbnail(self, key: tuple) -> None:
        now = time.monotonic()
        if self._closed or (self._thumbnail_job is not None and not self._thumbnail_job.done()):
            return
        if self._thumbnail_for and self._thumbnail_for[0] == key and self._thumbnail_for[1] > now:
            return
        self._thumbnail_for = (key, now + 5)
        self._thumbnail_job = asyncio.create_task(self._fetch_thumbnail(key))

    async def _fetch_thumbnail(self, key: tuple) -> None:
        try:
            data = await asyncio.wait_for(self._on_smtc(self._read_thumbnail, key[:-1]), timeout=3)
            if data and not data.startswith(b'\xff\xd8\xff'):
                data = await asyncio.to_thread(self._to_jpeg, data)
            if not data or not data.startswith(b'\xff\xd8\xff'):
                return
        except Exception:
            return
        self._remember_cover(('smtc', *key), data)
        self._notify_cover_update()

    async def _read_thumbnail(self, identity: tuple) -> bytes | None:
        from winrt.windows.storage.streams import DataReader

        key, thumbnail = self._thumbnail
        if key != identity or thumbnail is None:
            return None
        stream = await thumbnail.open_read_async()
        try:
            if not 0 < stream.size <= 5 * 1024**2:
                return None
            reader = DataReader(stream)
            try:
                return bytes(reader.read_buffer(await reader.load_async(stream.size)))
            finally:
                reader.detach_stream()
                reader.close()
        finally:
            stream.close()

    @staticmethod
    def _to_jpeg(data: bytes) -> bytes:
        import io
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                bg = Image.new('RGB', img.size, (14, 16, 22))
                rgba = img.convert('RGBA')
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb = bg
            else:
                rgb = img.convert('RGB')
            out = io.BytesIO()
            rgb.save(out, format='JPEG', quality=92, optimize=True)
            return out.getvalue()

    async def _run_transport(self, method: str, preferred_source: str) -> bool:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionPlaybackStatus as Playback

        try:
            grace = (time.monotonic() - self._sticky_playing_at) <= _STICKY_GRACE_SECONDS
            session = self._select_session(
                await self._sessions(), Playback.PLAYING, preferred_source,
                sticky_source=self._sticky_source, sticky_grace=grace,
            )
            return bool(await getattr(session, method)()) if session is not None else False
        except Exception:
            self._manager = None
            return False

    async def _transport(self, method: str) -> bool:
        if self._closed:
            return False
        if sys.platform == 'darwin':
            action_map = {
                'try_toggle_play_pause_async': 'play_pause',
                'try_skip_next_async': 'next',
                'try_skip_previous_async': 'prev',
            }
            action = action_map.get(method)
            if not action:
                return False
            async with self._transport_lock:
                try:
                    return await asyncio.wait_for(
                        asyncio.get_running_loop().run_in_executor(
                            self._smtc_executor, self._mac_media.send_command, action, self.preferred_source,
                        ),
                        timeout=SMTC_TIMEOUT,
                    )
                except Exception:
                    return False
        if sys.platform != 'win32':
            return False
        async with self._transport_lock:
            try:
                return await asyncio.wait_for(self._on_smtc(self._run_transport, method, self.preferred_source),
                                              timeout=SMTC_TIMEOUT)
            except Exception:
                return False

    async def play_pause(self) -> bool:
        return await self._transport('try_toggle_play_pause_async')

    async def next(self) -> bool:
        return await self._transport('try_skip_next_async')

    async def prev(self) -> bool:
        return await self._transport('try_skip_previous_async')

    def _initialize_audio_sync(self):
        if self._audio_com is None:
            # The first import initializes COM on its importing thread. If it
            # was already loaded, this worker must initialize its own apartment.
            already_loaded = 'comtypes' in sys.modules
            import comtypes

            if already_loaded:
                comtypes.CoInitialize()
            self._audio_com = comtypes
        return self._audio_com

    def _close_audio_sync(self) -> None:
        self._volume_endpoint = None
        self._volume_endpoint_id = None
        if self._audio_com is not None:
            self._audio_com.CoUninitialize()
            self._audio_com = None

    def _refresh_endpoint_sync(self):
        comtypes = self._initialize_audio_sync()
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        speakers = AudioUtilities.GetDeviceEnumerator().GetDefaultAudioEndpoint(0, 0)  # render, console (matches taskbar)
        device_id = speakers.GetId()
        if self._volume_endpoint is None or self._volume_endpoint_id != device_id:
            self._volume_endpoint = None
            interface = speakers.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
            self._volume_endpoint = interface.QueryInterface(IAudioEndpointVolume)
            self._volume_endpoint_id = device_id
        return self._volume_endpoint

    def _endpoint(self, operation: str, value: int = 0) -> tuple[int, bool]:
        try:
            endpoint = self._refresh_endpoint_sync()
            if operation == 'volume':
                endpoint.SetMasterVolumeLevelScalar(value / 100, None)
                if value > 0 and endpoint.GetMute():
                    endpoint.SetMute(False, None)
            elif operation == 'mute':
                endpoint.SetMute(not endpoint.GetMute(), None)
            return round(endpoint.GetMasterVolumeLevelScalar() * 100), bool(endpoint.GetMute())
        except Exception:
            self._volume_endpoint = None
            self._volume_endpoint_id = None
            raise

    def _enumerate_audio_outputs_sync(self) -> tuple[list[AudioOutputDevice], str | None]:
        self._initialize_audio_sync()
        from pycaw.pycaw import AudioUtilities

        collection = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(0, 1)  # active render devices
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', message=r'COMError attempting to get property (83|84|85) from device',
                                    category=UserWarning, module=r'pycaw\.utils')
            speakers = None
            try:
                speakers = AudioUtilities.GetSpeakers()
                active = (getattr(speakers, 'id', None) or speakers.GetId()) if speakers else None
            except Exception:
                active = None
            outputs = {}
            for i in range(collection.GetCount() if collection else 0):
                try:
                    raw = collection.Item(i)
                    device_id = raw.GetId()
                except Exception:
                    continue  # The endpoint may have disappeared since enumeration.
                try:
                    name = AudioUtilities.CreateDevice(raw).FriendlyName
                except Exception:
                    name = None
                outputs[device_id] = self._audio_output(device_id, name, active)
            if active and active not in outputs:
                try:
                    name = speakers.FriendlyName
                except Exception:
                    name = None
                outputs[active] = self._audio_output(active, name, active)
        return sorted(outputs.values(), key=lambda device: (_OUTPUT_ORDER[device.kind], device.name.casefold(), device.id)), active

    @staticmethod
    def _audio_output(device_id: str, name: str | None, active: str | None) -> AudioOutputDevice:
        name = name if isinstance(name, str) and name.strip() else device_id
        kind = next((kind for kind, pattern in _OUTPUT_KINDS if pattern.search(name)), 'speaker')
        return AudioOutputDevice(id=device_id, name=name, kind=kind, is_default=device_id == active)

    def _set_audio_output_sync(self, device_id: str) -> bool:
        comtypes = self._initialize_audio_sync()
        from comtypes import GUID
        from pycaw.api.policyconfig import IPolicyConfig
        from pycaw.pycaw import AudioUtilities

        # Don't accept a capture endpoint or a device that has been disconnected.
        collection = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(0, 1)
        if not collection or not any(collection.Item(i).GetId() == device_id for i in range(collection.GetCount())):
            return False
        policy = comtypes.CoCreateInstance(GUID('{870af99c-171d-4f9e-af0d-e63df40c2bc9}'), interface=IPolicyConfig)
        applied = True
        for role in (0, 1, 2):
            try:
                if policy.SetDefaultEndpoint(device_id, role) not in (None, 0):
                    applied = False
            except Exception:
                applied = False
        # Even a partial policy change may have moved the multimedia endpoint.
        self._volume_endpoint = None
        self._volume_endpoint_id = None
        try:
            self._refresh_endpoint_sync()
        except Exception:
            LOG.debug('Could not refresh the default audio endpoint after switching', exc_info=True)
        return applied

    def _audio_worker_macos(self, operation: str, value: int | str):
        applied = False
        audio = outputs = None
        try:
            if operation == 'switch':
                applied = macos_audio.set_default_output(str(value))
                audio = macos_audio.get_default_volume()
            elif operation == 'volume':
                applied = macos_audio.set_default_volume(int(value))
                audio = macos_audio.get_default_volume()
            elif operation == 'mute':
                applied = macos_audio.toggle_mute()
                audio = macos_audio.get_default_volume()
            else:
                audio = macos_audio.get_default_volume()
                applied = True
        except Exception:
            LOG.debug('Could not perform macOS audio operation %s', operation, exc_info=True)
        need_outputs = (
            operation == 'switch'
            or (operation == 'read' and (not self.audio_outputs or (time.monotonic() - self._outputs_enumerated_at) >= 10.0))
        )
        if need_outputs:
            try:
                raw_outputs = macos_audio.list_audio_outputs()
                devices = [
                    AudioOutputDevice(
                        id=str(item['id']),
                        name=str(item['name']),
                        kind=item['kind'],
                        is_default=bool(item.get('is_default')),
                    )
                    for item in raw_outputs
                ]
                active = next((device.id for device in devices if device.is_default), None)
                outputs = (devices, active)
                self._outputs_enumerated_at = time.monotonic()
            except Exception:
                LOG.debug('Could not enumerate macOS audio outputs', exc_info=True)
        return applied, audio, outputs

    def _audio_worker(self, operation: str, value: int | str):
        if sys.platform == 'darwin':
            return self._audio_worker_macos(operation, value)
        applied = False
        audio = outputs = None
        try:
            if operation == 'switch':
                applied = self._set_audio_output_sync(value)
                audio = self._endpoint('read')
            else:
                audio = self._endpoint(operation, value)
                applied = True
        except Exception:
            LOG.debug('Could not perform audio operation %s', operation, exc_info=True)
        need_outputs = (
            operation == 'switch'
            or (operation == 'read' and (not self.audio_outputs or (time.monotonic() - self._outputs_enumerated_at) >= 10.0))
        )
        if need_outputs:
            try:
                outputs = self._enumerate_audio_outputs_sync()
                self._outputs_enumerated_at = time.monotonic()
            except Exception:
                LOG.debug('Could not enumerate audio outputs', exc_info=True)
        return applied, audio, outputs

    async def _audio_op(self, operation: str, value: int | str = 0) -> bool:
        if sys.platform not in ('win32', 'darwin') or self._closed:
            return False
        async with self._audio_lock:
            if self._closed:
                return False
            applied, audio, outputs = await asyncio.get_running_loop().run_in_executor(
                self._audio_executor, self._audio_worker, operation, value,
            )
            if audio is not None:
                self._audio = audio
            if outputs is not None:
                self.audio_outputs, self.active_audio_output_id = outputs
            return applied

    @property
    def audio_state(self) -> tuple[int, bool]:
        return self._audio

    async def poll_audio(self) -> tuple[int, bool]:
        await self._audio_op('read')
        return self.audio_state

    async def set_audio_output(self, device_id: str) -> bool:
        return bool(device_id) and await self._audio_op('switch', device_id)

    async def set_volume(self, value: int) -> bool:
        return await self._audio_op('volume', min(100, max(0, value)))

    async def toggle_mute(self) -> bool:
        return await self._audio_op('mute')
