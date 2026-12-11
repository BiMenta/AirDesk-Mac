from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import time
import unicodedata
from collections import OrderedDict
from pathlib import Path
from weakref import WeakValueDictionary

import httpx

from backend.app_paths import get_data_dir
from backend.schemas import LyricLine, LyricsStatus

CACHE_DIR = get_data_dir() / 'lyrics'
LRCLIB = 'https://lrclib.net/api'
NETEASE = 'https://music.163.com/api'
STAMP = re.compile(r'\[(\d+):([0-5]\d)(?:[.:](\d{1,3}))?\]')
OFFSET = re.compile(r'^\[offset:\s*([+-]?\d+)\s*\]$', re.I | re.M)
METADATA = re.compile(r'^\[[a-z][\w-]*:.*\]$', re.I)
Result = tuple[LyricsStatus, list[LyricLine]]


def parse_lrc(lrc: str, translation: str = '') -> list[LyricLine]:
    def extract(raw: str) -> tuple[dict[int, list[str]], list[str]]:
        timed: dict[int, list[str]] = {}
        plain = []
        raw = raw.lstrip('\ufeff').replace('\r', '')
        offset = OFFSET.search(raw)
        shift = int(offset[1]) if offset else 0
        for row in raw.splitlines():
            row = row.strip()
            stamps = []
            while match := STAMP.match(row):
                minutes, seconds, fraction = match.groups()
                stamps.append(max(0, (int(minutes) * 60 + int(seconds)) * 1000
                                  + int((fraction or '').ljust(3, '0')) + shift))
                row = row[match.end():].lstrip()
            if not row or METADATA.fullmatch(row):
                continue
            if not stamps:
                plain.append(row)
            for ms in stamps:
                texts = timed.setdefault(ms, [])
                if row not in texts:
                    texts.append(row)
        return timed, plain

    timed, plain = extract(lrc)
    translated, _ = extract(translation)
    if not timed:
        return [LyricLine(time_ms=0, text=line) for line in plain]
    return [LyricLine(time_ms=ms, text=texts[0], translation=' / '.join(dict.fromkeys(
        text for text in (*texts[1:], *translated.get(ms, [])) if text != texts[0])) or None)
            for ms, texts in sorted(timed.items())]


def _normalize(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def _result(synced: object, plain: object = '', translation: object = '') -> Result:
    if isinstance(synced, str):
        lines = parse_lrc(synced, translation if isinstance(translation, str) else '')
        if lines and STAMP.search(synced):
            return 'synced', lines
    if isinstance(plain, str) and (lines := parse_lrc(plain)):
        return 'plain', lines
    return 'not_found', []


class LyricsProvider:
    def __init__(self, client: httpx.AsyncClient, cache_dir: Path | None = None) -> None:
        self.client = client
        self.cache_dir = CACHE_DIR if cache_dir is None else cache_dir
        self._cache: OrderedDict[str, tuple[float, Result]] = OrderedDict()
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def fetch(
        self,
        title: str,
        artist: str = '',
        album: str = '',
        duration_ms: int = 0,
        netease_song_id: str | None = None,
    ) -> Result:
        if not title.strip() and not netease_song_id:
            return 'none', []
        signature = [s.strip().casefold() for s in (title, artist, album)] + [
            round(duration_ms / 1000),
            netease_song_id or '',
        ]
        key = hashlib.sha256(json.dumps(signature).encode()).hexdigest()
        lock = self._locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                if key in self._cache:
                    expires, cached = self._cache[key]
                    if expires > time.time():
                        self._cache.move_to_end(key)
                        return cached
                path = self.cache_dir / (key + '.json')
                stored = await asyncio.to_thread(self._read_cache, path)
                if stored is None:
                    result = await self._fetch(title, artist, album, duration_ms, netease_song_id)
                    expires = time.time() + (900 if result[0] == 'not_found' else 30 * 86400)
                    await asyncio.to_thread(self._write_cache, path, expires, result)
                else:
                    expires, result = stored
                self._cache[key] = (expires, result)
                self._cache.move_to_end(key)
                if len(self._cache) > 128:
                    self._cache.popitem(last=False)
                return result
        finally:
            # Existing waiters keep the lock alive; a completed fill is already in memory.
            if self._locks.get(key) is lock and not lock.locked():
                self._locks.pop(key, None)

    @staticmethod
    def _read_cache(path: Path):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if data['expires'] > time.time() and data['status'] in ('synced', 'plain', 'not_found'):
                return data['expires'], (data['status'], [LyricLine.model_validate(row) for row in data['lines']])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    @staticmethod
    def _write_cache(path: Path, expires: float, result: Result) -> None:
        temp = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as file:
                temp = Path(file.name)
                json.dump(dict(expires=expires, status=result[0], lines=[line.model_dump() for line in result[1]]),
                          file, ensure_ascii=False)
            os.replace(temp, path)
        except OSError:
            pass
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    async def _json(self, url: str, params: dict, *, post: bool = False):
        try:
            response = await (self.client.post(url, data=params) if post else self.client.get(url, params=params))
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            return None

    async def _netease_by_id(self, song_id: str) -> Result:
        data = await self._json(NETEASE + '/song/lyric', {'id': song_id, 'lv': -1, 'tv': -1})
        if isinstance(data, dict):
            def lyric(field: str):
                row = data.get(field)
                return row.get('lyric', '') if isinstance(row, dict) else ''

            raw = lyric('lrc')
            return _result(raw, raw, lyric('tlyric'))
        return 'not_found', []

    async def _fetch(
        self,
        title: str,
        artist: str,
        album: str,
        duration_ms: int,
        netease_song_id: str | None = None,
    ) -> Result:
        best: Result = ('not_found', [])
        if netease_song_id:
            exact_ne = await self._netease_by_id(netease_song_id)
            if exact_ne[0] == 'synced':
                return exact_ne
            if exact_ne[0] == 'plain':
                best = exact_ne
        if not title.strip():
            return best
        params = {'track_name': title, 'artist_name': artist}
        exact = dict(params, album_name=album)
        if duration_ms:
            exact['duration'] = round(duration_ms / 1000)
        data = await self._json(LRCLIB + '/get', exact)
        if isinstance(data, dict):
            res = _result(data.get('syncedLyrics'), data.get('plainLyrics'))
            if res[0] == 'synced' or data.get('instrumental'):
                return res
            if best[0] == 'not_found' and res[0] == 'plain':
                best = res
        candidates = await self._json(LRCLIB + '/search', params)
        if isinstance(candidates, list):
            def rank(row: dict) -> tuple[bool, float]:
                try:
                    delta = abs(float(row.get('duration') or 0) - duration_ms / 1000) if duration_ms else 0
                except (TypeError, ValueError):
                    delta = float('inf')
                return bool(album and _normalize(str(row.get('albumName'))) != _normalize(album)), delta

            matches = [row for row in candidates if isinstance(row, dict)
                       and _normalize(str(row.get('trackName', ''))) == _normalize(title)
                       and (not artist or _normalize(str(row.get('artistName', ''))) == _normalize(artist))]
            for row in sorted(matches, key=rank):
                if rank(row)[1] > 20:
                    continue
                result = _result(row.get('syncedLyrics'), row.get('plainLyrics'))
                if result[0] == 'synced':
                    return result
                if best[0] == 'not_found' and result[0] == 'plain':
                    best = result
        # Fallback to NetEase search for CJK/Japanese/Korean tracks or when LRCLIB missed
        if best[0] != 'synced' and (
            re.search(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]', title + artist + album)
            or best[0] == 'not_found'
        ):
            result = await self._netease(title, artist)
            if result[0] == 'synced' or best[0] == 'not_found':
                return result
        return best

    async def _netease(self, title: str, artist: str) -> Result:
        search = await self._json(NETEASE + '/search/get', {'s': f'{title} {artist}'.strip(), 'type': 1,
                                 'limit': 10, 'offset': 0}, post=True)
        result = search.get('result') if isinstance(search, dict) else None
        songs = result.get('songs') if isinstance(result, dict) else None
        if isinstance(songs, list):
            for song in songs:
                if not isinstance(song, dict) or _normalize(str(song.get('name', ''))) != _normalize(title):
                    continue
                artists = song.get('artists') or song.get('ar') or []
                names = [_normalize(str(row.get('name', ''))) for row in artists if isinstance(row, dict)]
                if artist and _normalize(artist) not in (*names, ''.join(names)):
                    continue
                if not isinstance(song.get('id'), int):
                    continue
                data = await self._json(NETEASE + '/song/lyric', {'id': song['id'], 'lv': -1, 'tv': -1})
                if isinstance(data, dict):
                    def lyric(field: str):
                        row = data.get(field)
                        return row.get('lyric', '') if isinstance(row, dict) else ''

                    raw = lyric('lrc')
                    return _result(raw, raw, lyric('tlyric'))
        return 'not_found', []
