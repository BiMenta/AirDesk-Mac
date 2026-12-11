from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import math
import os
import sqlite3
import struct
from contextlib import closing
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
LIST_MODULES_ALL = 0x03

# Verified x64 RIP-relative signatures inside cloudmusic.dll (read-only probe, inspired by AF-Media-Bar)
AUDIO_PLAYER_PATTERN = (
    "48 8D 0D ? ? ? ? E8 ? ? ? ? 48 8D 0D ? ? ? ? E8 ? ? ? ? 90 "
    "48 8D 0D ? ? ? ? E8 ? ? ? ? 48 8D 05 ? ? ? ? 48 8D A5 ? ? ? ? "
    "5F 5D C3 CC CC CC CC CC 48 89 4C 24 ? 55 57 48 81 EC ? ? ? ? "
    "48 8D 6C 24 ? 48 8D 7C 24"
)
AUDIO_SCHEDULE_PATTERN = "66 0F 2E 0D ? ? ? ? 7A ? 75 ? 66 0F 2E 15"
MAX_MODULE_BYTES = 80 * 1024 * 1024
BUFFERING_TIMEOUT = 1.5


@dataclass(frozen=True)
class NetEaseReading:
    is_playing: bool
    is_paused: bool
    position_ms: int
    duration_ms: int
    song_id: str
    title: str = ""
    artist: str = ""
    album: str = ""
    cover_url: str = ""
    is_buffering: bool = False


def find_pattern(buf: bytes, pattern: str) -> list[int]:
    tokens = pattern.split()
    fixed = [(i, int(tok, 16)) for i, tok in enumerate(tokens) if tok != "?"]
    if not fixed:
        return []
    prefix_len = 0
    for idx, (offset, _) in enumerate(fixed):
        if offset == idx and prefix_len < 4:
            prefix_len += 1
        else:
            break
    needle = bytes(b for _, b in fixed[: max(1, prefix_len)])
    anchor_shift = 0 if prefix_len > 0 else fixed[0][0]
    pat_len = len(tokens)
    pos = 0
    hits: list[int] = []
    while True:
        idx = buf.find(needle, pos)
        if idx == -1:
            break
        start = idx - anchor_shift
        if start >= 0 and start + pat_len <= len(buf):
            if all(buf[start + off] == byte for off, byte in fixed):
                hits.append(start)
                if len(hits) >= 2:
                    break
        pos = idx + 1
    return hits


def _parse_netease_duration_ms(raw_duration: object, raw_dt: object = 0) -> int:
    val = raw_duration if isinstance(raw_duration, (int, float)) and raw_duration > 0 else raw_dt
    if not isinstance(val, (int, float)) or not math.isfinite(val) or val <= 0:
        return 0
    # playingList/fmPlay usually store milliseconds; older entries can store seconds.
    ms = int(val * 1000) if val < 1000 else int(val)
    return ms if 0 < ms < 86_400_000 else 0


def _cloudmusic_dir() -> Path:
    return Path(os.environ.get('LOCALAPPDATA', '')) / 'NetEase' / 'CloudMusic'


def _json_object(raw: object) -> dict:
    try:
        value = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


_liked_cache: tuple[Path, tuple[int, int], frozenset[str]] | None = None


def load_liked_song_ids(webdb_path: Path | None = None) -> set[str]:
    """Read the largest locally cached, user-owned favorites playlist."""
    global _liked_cache
    if webdb_path is None and sys.platform != 'win32':
        return set()
    path = webdb_path or _cloudmusic_dir() / 'Library' / 'webdb.dat'
    cached = _liked_cache
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        if cached and cached[:2] == (path, stamp):
            return set(cached[2])
        best: list = []
        with closing(sqlite3.connect(f'{path.absolute().as_uri()}?mode=ro', uri=True, timeout=0.05)) as db:
            db.row_factory = sqlite3.Row
            for row in db.execute('SELECT * FROM web_playlist'):
                columns = dict(row)
                playlist = _json_object(columns.get('playlist') or columns.get('jsonStr'))
                if playlist.get('specialType') != 5 or playlist.get('subscribed') is not False:
                    continue
                playlist_id = playlist.get('id') or columns.get('pid') or columns.get('id')
                if not isinstance(playlist_id, (str, int)):
                    continue
                entry = db.execute('SELECT jsonStr FROM playlistTrackIds WHERE id = ?', (playlist_id,)).fetchone()
                tracks = _json_object(entry[0]).get('trackIds') if entry else None
                if isinstance(tracks, list) and len(tracks) > len(best):
                    best = tracks
    except OSError:
        return set()
    except sqlite3.Error:
        return set(cached[2]) if cached and cached[0] == path else set()
    liked = {str(item['id']) for item in best if isinstance(item, dict)
             and isinstance(item.get('id'), (str, int)) and item['id'] != ''}
    _liked_cache = (path, stamp, frozenset(liked))
    return liked


def _track_metadata(track: dict) -> tuple[str, str, str, int, str]:
    album = _json_object(track.get('album') or track.get('al'))
    artists = track.get('artists') or track.get('ar')
    artist = ''
    if isinstance(artists, list):
        artist = ', '.join(str(a['name']) for a in artists if isinstance(a, dict) and a.get('name'))
    cover = next((url.strip() for url in (album.get('cover'), album.get('picUrl'))
                  if isinstance(url, str) and url.strip()), '')
    duration = _parse_netease_duration_ms(track.get('duration', 0), track.get('dt', 0))
    return str(track.get('name') or ''), artist, str(album.get('name') or ''), duration, cover


def upcoming_tracks(song_id: str, limit: int = 2, webdata_dir: Path | None = None) -> list[tuple[str, str]]:
    """Return IDs and cover URLs for the next tracks, without wrapping the queue."""
    return [(track_id, cover) for track_id, _, _, _, _, cover in upcoming_track_metas(song_id, limit, webdata_dir)]


def upcoming_track_metas(
    song_id: str, limit: int = 2, webdata_dir: Path | None = None
) -> list[tuple[str, str, str, str, int, str]]:
    """Return IDs, display metadata and cover URLs in playingList order."""
    if not song_id or limit <= 0:
        return []
    if webdata_dir is None and sys.platform != 'win32':
        return []
    base = webdata_dir or _cloudmusic_dir() / 'webdata' / 'file'
    try:
        items = _json_object((base / 'playingList').read_text(encoding='utf-8-sig')).get('list')
    except (OSError, UnicodeError):
        return []
    if not isinstance(items, list):
        return []
    for index, item in enumerate(items):
        if isinstance(item, dict) and str(item.get('id', '')) == song_id:
            result = []
            for upcoming in items[index + 1:index + 1 + limit]:
                if not isinstance(upcoming, dict) or not upcoming.get('id'):
                    continue
                result.append((str(upcoming['id']), *_track_metadata(_json_object(upcoming.get('track')))))
            return result
    return []


def lookup_local_metadata(
    song_id: str, webdata_dir: Path | None = None
) -> tuple[str, str, str, int, str]:
    """Read title, artist, album, duration and artwork from playingList / fmPlay."""
    metadata = ("", "", "", 0, "")
    if not song_id or (webdata_dir is None and sys.platform != "win32"):
        return metadata
    base = webdata_dir or (
        Path(os.environ.get("LOCALAPPDATA", "")) / "NetEase" / "CloudMusic" / "webdata" / "file"
    )
    found = False
    for filename, key in (("playingList", "list"), ("fmPlay", "queue")):
        try:
            data = json.loads((base / filename).read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        items = data.get(key) if isinstance(data, dict) else None
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or str(item.get("id", "")) != song_id:
                continue
            track = item.get("track") if filename == "playingList" else item
            if not isinstance(track, dict):
                continue
            track_meta = _track_metadata(track)
            cover_url = track_meta[-1]
            if not found:
                metadata = track_meta
                found = True
            if cover_url:
                return (*metadata[:4], cover_url)
    return metadata


def trigger_netease_like_hotkey() -> str:
    if sys.platform != 'win32':
        return 'unsupported'

    modifiers = {0x11: 0x0002, 0x12: 0x0001, 0x10: 0x0004, 0x5B: 0x0008}
    keys = {'CTRL': 0x11, 'CONTROL': 0x11, 'ALT': 0x12, 'SHIFT': 0x10, 'WIN': 0x5B}
    keys.update({char: ord(char) for char in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'})
    keys.update({f'F{i}': 0x6F + i for i in range(1, 25)})
    keys.update({'SPACE': 0x20, 'ENTER': 0x0D, 'TAB': 0x09})
    try:
        chord = [keys[part.strip().upper()] for part in os.environ.get(
            'AIRDESK_LIKE_HOTKEY', 'Ctrl+Alt+L').split('+')]
    except KeyError:
        return 'invalid_hotkey'
    if (len(chord) != len(set(chord)) or chord[-1] in modifiers
            or any(vk not in modifiers for vk in chord[:-1])):
        return 'invalid_hotkey'
    mods = sum(modifiers[vk] for vk in chord[:-1])
    MOD_NOREPEAT = 0x4000

    class KeyInput(ctypes.Structure):
        _fields_ = [('vk', wintypes.WORD), ('scan', wintypes.WORD), ('flags', wintypes.DWORD),
                    ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]

    class MouseInput(ctypes.Structure):
        _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('data', wintypes.DWORD),
                    ('flags', wintypes.DWORD), ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]

    class InputData(ctypes.Union):
        # MOUSEINPUT determines the size of the native INPUT union.
        _fields_ = [('keyboard', KeyInput), ('mouse', MouseInput)]

    class Input(ctypes.Structure):
        _fields_ = [('type', wintypes.DWORD), ('data', InputData)]

    try:
        user32 = ctypes.windll.user32
        if user32.RegisterHotKey(None, 0xA1D, mods | MOD_NOREPEAT, chord[-1]):
            user32.UnregisterHotKey(None, 0xA1D)
            return 'hotkey_not_registered'

        scans = [user32.MapVirtualKeyW(vk, 0) for vk in chord]
        if not all(scans):
            return 'failed'
        send_input = user32.SendInput
        send_input.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
        send_input.restype = wintypes.UINT

        def send(keys, up=False):
            events = [Input(1, InputData(keyboard=KeyInput(
                vk, scan, (0x0002 if up else 0) | (0x0001 if vk == 0x5B else 0), 0, 0,
            ))) for vk, scan in keys]
            return send_input(len(events), (Input * len(events))(*events), ctypes.sizeof(Input))

        down = list(zip(chord, scans))
        pressed = send(down)
        if not pressed:
            err = getattr(ctypes.windll.kernel32, 'GetLastError', lambda: 0)()
            return 'access_denied' if err == 5 else 'failed'
        time.sleep(0.03)
        release = down[:pressed][::-1]
        released = send(release, up=True)
        if released != len(release):
            send(release[released:], up=True)  # Best-effort cleanup; still report the short write.
        return 'sent' if pressed == len(down) and released == len(release) else 'failed'
    except (AttributeError, OSError):
        return 'failed'


class _MODULEINFO(ctypes.Structure):
    _fields_ = [
        ("lpBaseOfDll", ctypes.c_void_p),
        ("SizeOfImage", wintypes.DWORD),
        ("EntryPoint", ctypes.c_void_p),
    ]


if sys.platform == "win32":
    _k32 = ctypes.windll.kernel32
    _psapi = ctypes.windll.psapi
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    _k32.ReadProcessMemory.restype = wintypes.BOOL
    _psapi.EnumProcessModulesEx.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HMODULE),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.DWORD,
    ]
    _psapi.EnumProcessModulesEx.restype = wintypes.BOOL
    _psapi.GetModuleBaseNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.HMODULE,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    _psapi.GetModuleBaseNameW.restype = wintypes.DWORD
    _psapi.GetModuleInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.HMODULE,
        ctypes.POINTER(_MODULEINFO),
        wintypes.DWORD,
    ]
    _psapi.GetModuleInformation.restype = wintypes.BOOL


class NetEaseProbe:
    """Read-only playback progress and song_id probe for desktop cloudmusic.exe."""

    def __init__(self) -> None:
        self._pid: int | None = None
        self._handle: int | None = None
        self._player_ptr: int = 0
        self._schedule_ptr: int = 0
        self._last_scan_at = float("-inf")
        self._buffering_since: float | None = None
        self._meta_cache: tuple[str, tuple[str, str, str, int, str]] | None = None

    def close(self) -> None:
        if sys.platform == "win32" and self._handle:
            try:
                _k32.CloseHandle(self._handle)
            except Exception:
                pass
        self._buffering_since = None
        self._pid = None
        self._handle = None
        self._player_ptr = 0
        self._schedule_ptr = 0

    @staticmethod
    def _read_bytes(handle: int, addr: int, size: int) -> bytes | None:
        if sys.platform != "win32" or not handle or not addr or size <= 0:
            return None
        buf = (ctypes.c_char * size)()
        read = ctypes.c_size_t(0)
        ok = _k32.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(read))
        if not ok or read.value != size:
            return None
        return bytes(buf[:size])

    def _read_from_handle(
        self, handle: int, player_ptr: int, schedule_ptr: int, allow_buffering: bool = False,
    ) -> NetEaseReading | None:
        sched_raw = self._read_bytes(handle, schedule_ptr, 8)
        stat_raw = self._read_bytes(handle, player_ptr + 0x60, 4)
        dur_raw = self._read_bytes(handle, player_ptr + 0xA8, 8)
        info_ptr_raw = self._read_bytes(handle, player_ptr + 0x50, 8)
        if not (sched_raw and stat_raw and dur_raw and info_ptr_raw):
            return None

        schedule_s = struct.unpack("<d", sched_raw)[0]
        status = struct.unpack("<i", stat_raw)[0]
        duration_s = struct.unpack("<d", dur_raw)[0]
        info_ptr = struct.unpack("<Q", info_ptr_raw)[0]

        buffering = status in (0, 3, 4)
        if status not in (1, 2) and not (allow_buffering and buffering):
            return None
        if not math.isfinite(schedule_s) or schedule_s < 0 or schedule_s >= 86_400:
            if not buffering:
                return None
            schedule_s = 0.0

        song_id = ""
        if info_ptr:
            sso = self._read_bytes(handle, info_ptr + 0x10, 32)
            if sso is None:
                return None
            slen = struct.unpack_from("<Q", sso, 16)[0]
            scap = struct.unpack_from("<Q", sso, 24)[0]
            if 0 < slen < 256:
                if scap >= 16:
                    data_ptr = struct.unpack_from("<Q", sso, 0)[0]
                    raw_str = self._read_bytes(handle, data_ptr, slen)
                    if raw_str is None:
                        return None
                else:
                    raw_str = sso[:slen]
                candidate = raw_str.decode("utf-8", errors="ignore").split("_", 1)[0].strip()
                if candidate.isascii() and candidate.isdecimal() and 1 <= len(candidate) <= 32:
                    song_id = candidate

        if not allow_buffering and not song_id:
            return None

        duration_ms = (
            int(duration_s * 1000)
            if math.isfinite(duration_s) and 0 < duration_s < 86_400
            else 0
        )
        title = artist = album = cover_url = ""
        if song_id:
            if self._meta_cache and self._meta_cache[0] == song_id:
                title, artist, album, meta_dur, cover_url = self._meta_cache[1]
            else:
                meta = lookup_local_metadata(song_id)
                self._meta_cache = (song_id, meta)
                title, artist, album, meta_dur, cover_url = meta
            if duration_ms == 0 and meta_dur > 0:
                duration_ms = meta_dur

        position_ms = max(0, int(schedule_s * 1000))
        if duration_ms > 0:
            position_ms = min(position_ms, duration_ms)

        return NetEaseReading(
            is_playing=(status == 1),
            is_paused=(status == 2),
            is_buffering=buffering,
            position_ms=position_ms,
            duration_ms=duration_ms,
            song_id=song_id,
            title=title,
            artist=artist,
            album=album,
            cover_url=cover_url,
        )

    def _attach(self) -> NetEaseReading | None:
        if sys.platform != "win32":
            return None
        self.close()
        self._last_scan_at = time.monotonic()

        for proc in psutil.process_iter(["pid", "name"]):
            if (proc.info.get("name") or "").lower() != "cloudmusic.exe":
                continue
            pid = proc.info["pid"]
            handle = _k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
            if not handle:
                continue
            keep = False
            try:
                mods = (wintypes.HMODULE * 1024)()
                needed = wintypes.DWORD(0)
                if not _psapi.EnumProcessModulesEx(
                    handle, mods, ctypes.sizeof(mods), ctypes.byref(needed), LIST_MODULES_ALL
                ):
                    continue
                count = min(1024, needed.value // ctypes.sizeof(wintypes.HMODULE))
                for idx in range(count):
                    name_buf = ctypes.create_unicode_buffer(260)
                    _psapi.GetModuleBaseNameW(handle, mods[idx], name_buf, 260)
                    if name_buf.value.lower() != "cloudmusic.dll":
                        continue
                    mi = _MODULEINFO()
                    if not _psapi.GetModuleInformation(handle, mods[idx], ctypes.byref(mi), ctypes.sizeof(mi)):
                        break
                    if not (0 < mi.SizeOfImage <= MAX_MODULE_BYTES):
                        break
                    raw = self._read_bytes(handle, mi.lpBaseOfDll, mi.SizeOfImage)
                    if not raw:
                        break
                    hp = find_pattern(raw, AUDIO_PLAYER_PATTERN)
                    hs = find_pattern(raw, AUDIO_SCHEDULE_PATTERN)
                    if len(hp) != 1 or len(hs) != 1:
                        break
                    rel_p = struct.unpack_from("<i", raw, hp[0] + 3)[0]
                    rel_s = struct.unpack_from("<i", raw, hs[0] + 4)[0]
                    player_ptr = mi.lpBaseOfDll + hp[0] + 7 + rel_p
                    schedule_ptr = mi.lpBaseOfDll + hs[0] + 8 + rel_s
                    reading = self._read_from_handle(handle, player_ptr, schedule_ptr, allow_buffering=False)
                    if reading and reading.song_id and (reading.is_playing or reading.is_paused):
                        self._pid = pid
                        self._handle = handle
                        self._player_ptr = player_ptr
                        self._schedule_ptr = schedule_ptr
                        keep = True
                        return reading
                    break
            finally:
                if not keep:
                    _k32.CloseHandle(handle)
        return None

    def read(self) -> NetEaseReading | None:
        if sys.platform != "win32":
            return None
        if self._handle and self._pid:
            if psutil.pid_exists(self._pid):
                reading = self._read_from_handle(
                    self._handle, self._player_ptr, self._schedule_ptr, allow_buffering=True,
                )
                if reading is not None:
                    if not reading.is_buffering:
                        self._buffering_since = None
                        return reading
                    now = time.monotonic()
                    if self._buffering_since is None:
                        self._buffering_since = now
                    if now - self._buffering_since <= BUFFERING_TIMEOUT:
                        return reading
                    self.close()
                    self._last_scan_at = float('-inf')
                    return None
            self.close()
        if time.monotonic() - self._last_scan_at < 3.0:
            return None
        return self._attach()
