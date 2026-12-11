from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
import psutil

LOG = logging.getLogger(__name__)

# macOS 15.4+ restricts private MediaRemote.framework access via mediaremoted
# (entitlements=0 Operation not permitted). This backend uses only documented,
# sanctioned macOS Automation (AppleScript / JXA) for running scriptable players
# without bypassing OS entitlement checks.
MEDIAREMOTE_RESTRICTED = True

MACOS_MUSIC_BUNDLE_IDS = (
    'com.apple.Music',
    'com.spotify.client',
    'com.netease.163music',
    'com.tencent.QQMusicMac',
    'com.tidal.desktop',
    'org.videolan.vlc',
    'com.colliderli.iina',
    'com.apple.iTunes',
    'com.kugou.mac',
    'cn.kuwo.mac',
)

MACOS_BROWSER_BUNDLE_IDS = (
    'com.apple.Safari',
    'com.google.Chrome',
    'company.thebrowser.Browser',
    'org.mozilla.firefox',
    'com.microsoft.edgemac',
    'com.brave.Browser',
    'com.operasoftware.Opera',
    'com.vivaldi.Vivaldi',
    'app.zen-browser.zen',
)

_SCRIPTABLE_PLAYERS = (
    ('com.apple.Music', 'Music', '/Music.app/'),
    ('com.spotify.client', 'Spotify', '/Spotify.app/'),
    ('org.videolan.vlc', 'VLC', '/VLC.app/'),
)

_SOURCE_ALIASES = {
    'music': 'com.apple.music',
    'music.app': 'com.apple.music',
    'apple music': 'com.apple.music',
    'applemusic': 'com.apple.music',
    'com.apple.music': 'com.apple.music',
    'spotify': 'com.spotify.client',
    'spotify.app': 'com.spotify.client',
    'com.spotify.client': 'com.spotify.client',
    'vlc': 'org.videolan.vlc',
    'vlc.app': 'org.videolan.vlc',
    'org.videolan.vlc': 'org.videolan.vlc',
    'netease': 'com.netease.163music',
    'neteasemusic': 'com.netease.163music',
    'neteasemusic.app': 'com.netease.163music',
    'cloudmusic': 'com.netease.163music',
    'com.netease.163music': 'com.netease.163music',
}

_OSASCRIPT_TIMEOUT = 2.0
_TCC_DENIED_COOLDOWN = 60.0
_POLL_CACHE_TTL = 0.45
_MAX_ARTWORK_BYTES = 5 * 1024**2
_NETEASE_PLACEHOLDER_HASH = '109951165647004069'
_NORM_STRIP = re.compile(r'[\(\[\{（【].*?[\)\]\}）】]')
_NORM_NON_WORD = re.compile(r'[^\w\u4e00-\u9fff]+')

_JXA_READ_MUSIC = r"""
const app = Application("Music");
if (!app.running()) {
  JSON.stringify({ running: false });
} else {
  let state = "stopped";
  try { state = String(app.playerState() || "stopped"); } catch (e) {}
  if (state !== "playing" && state !== "paused") {
    JSON.stringify({ running: true, state });
  } else {
    const t = app.currentTrack();
    let title = "", artist = "", album = "", pos = 0, dur = 0, trackId = "";
    try { title = String(t.name() || ""); } catch (e) {}
    try { artist = String(t.artist() || ""); } catch (e) {}
    try { album = String(t.album() || ""); } catch (e) {}
    try { pos = Number(app.playerPosition()) || 0; } catch (e) {}
    try { dur = Number(t.duration()) || 0; } catch (e) {}
    try { trackId = String(t.databaseID() || ""); } catch (e) {}
    JSON.stringify({
      running: true,
      state,
      title,
      artist,
      album,
      position_s: pos,
      duration_s: dur,
      track_id: trackId,
    });
  }
}
"""

_JXA_READ_SPOTIFY = r"""
const app = Application("Spotify");
if (!app.running()) {
  JSON.stringify({ running: false });
} else {
  let state = "stopped";
  try { state = String(app.playerState() || "stopped"); } catch (e) {}
  if (state !== "playing" && state !== "paused") {
    JSON.stringify({ running: true, state });
  } else {
    const t = app.currentTrack();
    let title = "", artist = "", album = "", pos = 0, durMs = 0, artUrl = "", trackId = "";
    try { title = String(t.name() || ""); } catch (e) {}
    try { artist = String(t.artist() || ""); } catch (e) {}
    try { album = String(t.album() || ""); } catch (e) {}
    try { pos = Number(app.playerPosition()) || 0; } catch (e) {}
    try { durMs = Number(t.duration()) || 0; } catch (e) {}
    try { artUrl = String(t.artworkUrl() || ""); } catch (e) {}
    try { trackId = String(t.id() || ""); } catch (e) {}
    JSON.stringify({
      running: true,
      state,
      title,
      artist,
      album,
      position_s: pos,
      duration_ms: durMs,
      artwork_url: artUrl,
      track_id: trackId,
    });
  }
}
"""

_JXA_READ_VLC = r"""
const app = Application("VLC");
if (!app.running()) {
  JSON.stringify({ running: false });
} else {
  let playing = false, title = "", pos = 0, dur = 0;
  try { playing = Boolean(app.playing()); } catch (e) {}
  try { title = String(app.nameOfCurrentItem() || ""); } catch (e) {}
  try { pos = Number(app.currentTime()) || 0; } catch (e) {}
  try { dur = Number(app.durationOfCurrentItem()) || 0; } catch (e) {}
  JSON.stringify({
    running: true,
    state: playing ? "playing" : (title ? "paused" : "stopped"),
    title,
    artist: "",
    album: "",
    position_s: pos,
    duration_s: dur > 0 ? dur : 0,
    track_id: title,
  });
}
"""

_APPLESCRIPT_MUSIC_ARTWORK = r"""
on run argv
  set outPath to item 1 of argv
  tell application "Music"
    if not running then return "not_running"
    if player state is stopped then return "stopped"
    if (count of artworks of current track) is 0 then return "no_artwork"
    set imgData to raw data of artwork 1 of current track
  end tell
  set fh to open for access POSIX file outPath with write permission
  try
    set eof fh to 0
    write imgData to fh
    close access fh
  on error errMsg
    try
      close access fh
    end try
    error errMsg
  end try
  return "ok"
end run
"""

_READ_SCRIPTS = {
    'com.apple.Music': _JXA_READ_MUSIC,
    'com.spotify.client': _JXA_READ_SPOTIFY,
    'org.videolan.vlc': _JXA_READ_VLC,
}

_TRANSPORT_SCRIPTS = {
    'com.apple.Music': {
        'play_pause': 'const a = Application("Music"); if (a.running()) { a.playpause(); "ok"; } else { "no"; }',
        'next': 'const a = Application("Music"); if (a.running()) { a.nextTrack(); "ok"; } else { "no"; }',
        'prev': 'const a = Application("Music"); if (a.running()) { a.previousTrack(); "ok"; } else { "no"; }',
    },
    'com.spotify.client': {
        'play_pause': 'const a = Application("Spotify"); if (a.running()) { a.playpause(); "ok"; } else { "no"; }',
        'next': 'const a = Application("Spotify"); if (a.running()) { a.nextTrack(); "ok"; } else { "no"; }',
        'prev': 'const a = Application("Spotify"); if (a.running()) { a.previousTrack(); "ok"; } else { "no"; }',
    },
    'org.videolan.vlc': {
        'play_pause': 'const a = Application("VLC"); if (a.running()) { a.play(); "ok"; } else { "no"; }',
        'next': 'const a = Application("VLC"); if (a.running()) { a.next(); "ok"; } else { "no"; }',
        'prev': 'const a = Application("VLC"); if (a.running()) { a.previous(); "ok"; } else { "no"; }',
    },
}


@dataclass(frozen=True)
class MacMediaSnapshot:
    is_available: bool = False
    is_playing: bool = False
    title: str = ''
    artist: str = ''
    album: str = ''
    source_app: str = ''
    position_ms: int = 0
    duration_ms: int = 0
    position_updated_at: int = 0
    available_sources: tuple[str, ...] = ()
    artwork_url: str = ''
    track_id: str = ''


def backend_capabilities() -> dict[str, object]:
    """Describe supported macOS media backends without probing private entitlements."""
    return {
        'platform': sys.platform,
        'mediaremote_restricted': MEDIAREMOTE_RESTRICTED,
        'active_backend': 'applescript_jxa',
        'supported_players': [bundle for bundle, _, _ in _SCRIPTABLE_PLAYERS],
    }


def list_running_scriptable_players() -> list[str]:
    """Return bundle IDs of currently running scriptable macOS players (never launches apps)."""
    if sys.platform != 'darwin':
        return []
    found: set[str] = set()
    try:
        for proc in psutil.process_iter(['name', 'exe']):
            info = proc.info
            name = info.get('name') or ''
            exe = info.get('exe') or ''
            for bundle_id, proc_name, bundle_marker in _SCRIPTABLE_PLAYERS:
                if bundle_id in found:
                    continue
                if name == proc_name and (not exe or bundle_marker in exe):
                    found.add(bundle_id)
    except Exception:
        LOG.debug('Failed to scan running macOS media processes', exc_info=True)
    return [bundle_id for bundle_id, _, _ in _SCRIPTABLE_PLAYERS if bundle_id in found]


def _normalize_match_text(text: str) -> str:
    cleaned = _NORM_STRIP.sub(' ', text or '').casefold()
    return _NORM_NON_WORD.sub('', cleaned)


def _normalize_netease_cover_url(url: str) -> str | None:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None:
        return None
    if _NETEASE_PLACEHOLDER_HASH in parts.path:
        return None
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != 'param']
    return urlunsplit(('https', parts.netloc, parts.path, urlencode([*query, ('param', '800y800')]), ''))


async def search_netease_cover(
    client: httpx.AsyncClient,
    title: str,
    artist: str,
    album: str = '',
) -> tuple[str | None, str | None]:
    """Resolve (netease_song_id, 800x800 cover URL) via public NetEase search + detail APIs."""
    query = f'{title} {artist}'.strip()
    if not query:
        return None, None
    norm_title = _normalize_match_text(title)
    norm_artist = _normalize_match_text(artist)
    norm_album = _normalize_match_text(album)
    headers = {'Referer': 'https://music.163.com/', 'User-Agent': 'AirDesk/1.0'}

    try:
        async with asyncio.timeout(4.0):
            resp = await client.post(
                'https://music.163.com/api/search/get',
                data={'s': query, 'type': 1, 'limit': 10, 'offset': 0},
                headers=headers,
            )
            resp.raise_for_status()
            songs = (resp.json().get('result') or {}).get('songs') or []
    except Exception:
        return None, None

    if not isinstance(songs, list) or not songs:
        return None, None

    best_id: str | None = None
    best_pic: str | None = None
    best_score = -1

    for song in songs:
        if not isinstance(song, dict):
            continue
        raw_id = song.get('id')
        song_id = str(raw_id) if isinstance(raw_id, (int, str)) and str(raw_id).isdecimal() else ''
        if not song_id:
            continue
        s_title = _normalize_match_text(str(song.get('name') or ''))
        if not s_title:
            continue
        score = 0
        if norm_title and s_title == norm_title:
            score += 6
        elif norm_title and (norm_title in s_title or s_title in norm_title):
            score += 3
        else:
            continue

        artists = song.get('artists') or []
        artist_names = [_normalize_match_text(str(a.get('name') or '')) for a in artists if isinstance(a, dict)]
        if norm_artist:
            if any(a and (a == norm_artist or a in norm_artist or norm_artist in a) for a in artist_names):
                score += 4
            elif artist_names:
                score -= 2

        s_album = song.get('album') if isinstance(song.get('album'), dict) else {}
        s_album_name = _normalize_match_text(str(s_album.get('name') or ''))
        if norm_album and s_album_name and (norm_album == s_album_name or norm_album in s_album_name):
            score += 2

        if score > best_score:
            best_score = score
            best_id = song_id
            raw_pic = s_album.get('picUrl') or s_album.get('blurPicUrl') or ''
            best_pic = _normalize_netease_cover_url(raw_pic) if isinstance(raw_pic, str) else None

    if not best_id or best_score < 3:
        return None, None

    if not best_pic:
        try:
            async with asyncio.timeout(4.0):
                detail = await client.get(
                    'https://music.163.com/api/song/detail',
                    params={'ids': f'[{best_id}]'},
                    headers=headers,
                )
                detail.raise_for_status()
                detail_songs = detail.json().get('songs') or []
                if detail_songs and isinstance(detail_songs[0], dict):
                    alb = detail_songs[0].get('album') or {}
                    raw_pic = alb.get('picUrl') if isinstance(alb, dict) else ''
                    if isinstance(raw_pic, str):
                        best_pic = _normalize_netease_cover_url(raw_pic)
        except Exception:
            pass

    return best_id, best_pic


class MacOSMediaBackend:
    """Sanctioned macOS media backend using AppleScript/JXA for running players."""

    def __init__(self) -> None:
        self._tcc_backoff_until: dict[str, float] = {}
        self._sticky_source: str | None = None
        self._sticky_playing_at: float = 0.0
        self._cache_key: str = ''
        self._cache_at: float = 0.0
        self._cached_snapshot: MacMediaSnapshot | None = None

    def invalidate_cache(self) -> None:
        self._cache_at = 0.0
        self._cached_snapshot = None

    def reset_sticky(self) -> None:
        self._sticky_source = None
        self._sticky_playing_at = 0.0
        self.invalidate_cache()

    @staticmethod
    def _canonical_source(source: str) -> str:
        low = source.strip().lower()
        return _SOURCE_ALIASES.get(low, low)

    def _run_jxa(self, bundle_id: str, script: str) -> tuple[bool, str]:
        now = time.monotonic()
        if self._tcc_backoff_until.get(bundle_id, 0.0) > now:
            return False, ''
        try:
            proc = subprocess.run(
                ['/usr/bin/osascript', '-l', 'JavaScript', '-e', script],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=_OSASCRIPT_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError):
            return False, ''

        if proc.returncode != 0:
            err = (proc.stderr or '').strip()
            if '-1743' in err or 'not authorized' in err.lower() or 'not permitted' in err.lower():
                LOG.warning(
                    'macOS Automation permission denied for %s; backing off %.0fs',
                    bundle_id, _TCC_DENIED_COOLDOWN,
                )
                self._tcc_backoff_until[bundle_id] = now + _TCC_DENIED_COOLDOWN
            return False, ''
        return True, (proc.stdout or '').strip()

    def _query_player(self, bundle_id: str) -> MacMediaSnapshot | None:
        script = _READ_SCRIPTS.get(bundle_id)
        if not script:
            return None
        ok, out = self._run_jxa(bundle_id, script)
        if not ok or not out:
            return None
        try:
            data = json.loads(out)
        except ValueError:
            return None
        if not isinstance(data, dict) or not data.get('running'):
            return None

        state = str(data.get('state') or 'stopped').lower()
        if state not in ('playing', 'paused'):
            return None

        title = str(data.get('title') or '').strip()
        artist = str(data.get('artist') or '').strip()
        album = str(data.get('album') or '').strip()
        if not title and not artist:
            return None

        raw_pos_s = data.get('position_s')
        pos_ms = max(0, int(round(float(raw_pos_s) * 1000))) if isinstance(raw_pos_s, (int, float)) and raw_pos_s >= 0 else 0

        duration_ms = 0
        if 'duration_ms' in data and isinstance(data['duration_ms'], (int, float)) and data['duration_ms'] > 0:
            raw_dur = float(data['duration_ms'])
            duration_ms = int(round(raw_dur * 1000)) if raw_dur < 1000 else int(round(raw_dur))
        elif 'duration_s' in data and isinstance(data['duration_s'], (int, float)) and data['duration_s'] > 0:
            duration_ms = int(round(float(data['duration_s']) * 1000))

        if duration_ms > 0:
            pos_ms = min(pos_ms, duration_ms)

        now_ms = int(time.time() * 1000)
        return MacMediaSnapshot(
            is_available=True,
            is_playing=(state == 'playing'),
            title=title,
            artist=artist,
            album=album,
            source_app=bundle_id,
            position_ms=pos_ms,
            duration_ms=duration_ms,
            position_updated_at=now_ms,
            artwork_url=str(data.get('artwork_url') or '').strip(),
            track_id=str(data.get('track_id') or '').strip(),
        )

    def read_now_playing(self, preferred_source: str = 'auto') -> MacMediaSnapshot:
        """Read current Now Playing state from running macOS scriptable players."""
        if sys.platform != 'darwin':
            return MacMediaSnapshot()

        now_mono = time.monotonic()
        if (
            self._cached_snapshot is not None
            and self._cache_key == preferred_source
            and (now_mono - self._cache_at) < _POLL_CACHE_TTL
        ):
            snap = self._cached_snapshot
            if snap.is_available and snap.is_playing and snap.position_updated_at > 0:
                now_ms = int(time.time() * 1000)
                pos = snap.position_ms + max(0, now_ms - snap.position_updated_at)
                if snap.duration_ms > 0:
                    pos = min(pos, snap.duration_ms)
                return MacMediaSnapshot(
                    is_available=snap.is_available,
                    is_playing=snap.is_playing,
                    title=snap.title,
                    artist=snap.artist,
                    album=snap.album,
                    source_app=snap.source_app,
                    position_ms=pos,
                    duration_ms=snap.duration_ms,
                    position_updated_at=now_ms,
                    available_sources=snap.available_sources,
                    artwork_url=snap.artwork_url,
                    track_id=snap.track_id,
                )
            return snap

        running = list_running_scriptable_players()
        if not running:
            empty = MacMediaSnapshot()
            self._cache_key = preferred_source
            self._cache_at = now_mono
            self._cached_snapshot = empty
            return empty

        readings: list[MacMediaSnapshot] = []
        for bundle_id in running:
            reading = self._query_player(bundle_id)
            if reading is not None:
                readings.append(reading)

        available_sources = tuple(running)
        chosen: MacMediaSnapshot | None = None
        pref = preferred_source.strip()

        if pref and pref.lower() != 'auto':
            target = self._canonical_source(pref)
            matching = [r for r in readings if r.source_app.lower() == target or target in r.source_app.lower()]
            if matching:
                chosen = next((r for r in matching if r.is_playing), matching[0])
        else:
            playing = [r for r in readings if r.is_playing]
            sticky = (self._sticky_source or '').lower()
            if playing:
                chosen = next((r for r in playing if sticky and r.source_app.lower() == sticky), playing[0])
            elif readings:
                chosen = next((r for r in readings if sticky and r.source_app.lower() == sticky), readings[0])

        if chosen is not None:
            self._sticky_source = chosen.source_app.lower()
            if chosen.is_playing:
                self._sticky_playing_at = now_mono
            result = MacMediaSnapshot(
                is_available=True,
                is_playing=chosen.is_playing,
                title=chosen.title,
                artist=chosen.artist,
                album=chosen.album,
                source_app=chosen.source_app,
                position_ms=chosen.position_ms,
                duration_ms=chosen.duration_ms,
                position_updated_at=chosen.position_updated_at,
                available_sources=available_sources,
                artwork_url=chosen.artwork_url,
                track_id=chosen.track_id,
            )
        else:
            result = MacMediaSnapshot(available_sources=available_sources)

        self._cache_key = preferred_source
        self._cache_at = now_mono
        self._cached_snapshot = result
        return result

    def send_command(
        self,
        action: Literal['play_pause', 'next', 'prev'],
        preferred_source: str = 'auto',
    ) -> bool:
        """Send transport command to the active or preferred running macOS player."""
        if sys.platform != 'darwin':
            return False
        running = list_running_scriptable_players()
        if not running:
            return False

        target: str | None = None
        pref = preferred_source.strip()
        if pref and pref.lower() != 'auto':
            canon = self._canonical_source(pref)
            target = next((b for b in running if b.lower() == canon or canon in b.lower()), None)
        if target is None and self._sticky_source:
            target = next((b for b in running if b.lower() == self._sticky_source), None)
        if target is None:
            # Prefer a currently playing player if multiple are open.
            for bundle_id in running:
                snap = self._query_player(bundle_id)
                if snap and snap.is_playing:
                    target = bundle_id
                    break
        if target is None:
            target = running[0]

        script = _TRANSPORT_SCRIPTS.get(target, {}).get(action)
        if not script:
            return False
        ok, out = self._run_jxa(target, script)
        if ok and out == 'ok':
            self.invalidate_cache()
            return True
        return False

    def read_music_artwork_bytes(self) -> bytes | None:
        """Read embedded artwork bytes from Apple Music's current track (only when running)."""
        if sys.platform != 'darwin':
            return None
        bundle_id = 'com.apple.Music'
        if bundle_id not in list_running_scriptable_players():
            return None
        now = time.monotonic()
        if self._tcc_backoff_until.get(bundle_id, 0.0) > now:
            return None

        fd, tmp_name = tempfile.mkstemp(prefix='airdesk-art-', suffix='.img')
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            proc = subprocess.run(
                ['/usr/bin/osascript', '-e', _APPLESCRIPT_MUSIC_ARTWORK, str(tmp_path)],
                capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=3.0,
            )
            if proc.returncode != 0:
                err = (proc.stderr or '').strip()
                if '-1743' in err or 'not authorized' in err.lower():
                    self._tcc_backoff_until[bundle_id] = now + _TCC_DENIED_COOLDOWN
                return None
            if (proc.stdout or '').strip() != 'ok':
                return None
            if not tmp_path.is_file():
                return None
            size = tmp_path.stat().st_size
            if not (0 < size <= _MAX_ARTWORK_BYTES):
                return None
            return tmp_path.read_bytes()
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            tmp_path.unlink(missing_ok=True)
