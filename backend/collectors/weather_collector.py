from __future__ import annotations

import asyncio
import os
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import httpx

from backend.app_paths import get_data_dir
from backend.schemas import WeatherCondition, WeatherState

_DEFAULT_CACHE_PATH = get_data_dir() / 'weather.json'
DEFAULT_CACHE_PATH = _DEFAULT_CACHE_PATH
CACHE_PATH = DEFAULT_CACHE_PATH
TTL_SECONDS = 30 * 60
REQUEST_TIMEOUT = 4.0


def _conditions(groups: list[tuple[WeatherCondition, str, tuple[int, ...]]]) -> dict[int, tuple[WeatherCondition, str]]:
    return {code: (condition, label) for condition, label, codes in groups for code in codes}


_WMO = _conditions([
    ('clear', '晴', (0,)),
    ('partly_cloudy', '多云', (1, 2)),
    ('cloudy', '阴', (3,)),
    ('fog', '雾', (45, 48)),
    ('rain', '小雨', (*range(51, 60), 61, 66, 80)),
    ('rain', '雨', (60, 62, 63, 64, 65, 67, 81, 82)),
    ('snow', '雪', (*range(71, 78), 85, 86)),
    ('storm', '雷阵雨', (95, 96, 99)),
])
# wttr.in's JSON uses World Weather Online codes, not WMO codes.
_WTTR = _conditions([
    ('clear', '晴', (113,)),
    ('partly_cloudy', '多云', (116,)),
    ('cloudy', '阴', (119, 122)),
    ('fog', '雾', (143, 248, 260)),
    ('rain', '小雨', (176, 263, 266, 281, 293, 296, 311, 353)),
    ('rain', '雨', (284, 299, 302, 305, 308, 314, 356, 359)),
    ('snow', '雪', (179, 182, 185, 227, 230, 317, 320, 323, 326, 329, 332, 335, 338,
                  350, 362, 365, 368, 371, 374, 377)),
    ('storm', '雷阵雨', (200, 386, 389, 392, 395)),
])
_PROVIDER_ERRORS = (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError, TypeError,
                    KeyError, IndexError, OverflowError)


def _coords(lat: object, lon: object) -> tuple[float, float]:
    latitude, longitude = float(lat), float(lon)
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError('Invalid weather coordinates')
    return latitude, longitude


class WeatherCollector:
    def __init__(self, client: httpx.AsyncClient | None = None, cache_path: Path | None = None) -> None:
        self.client = client
        if cache_path is not None:
            self.cache_path = cache_path
        elif DEFAULT_CACHE_PATH != _DEFAULT_CACHE_PATH:
            self.cache_path = DEFAULT_CACHE_PATH
        elif CACHE_PATH != _DEFAULT_CACHE_PATH:
            self.cache_path = CACHE_PATH
        else:
            self.cache_path = DEFAULT_CACHE_PATH

    def _read_cache(self, now: int) -> WeatherState | None:
        try:
            state = WeatherState.model_validate_json(self.cache_path.read_bytes())
        except (OSError, ValueError):
            return None
        if state.available and state.temp_c is not None and 0 <= now - state.updated_at < TTL_SECONDS * 1000:
            return state
        return None

    def _write_cache(self, state: WeatherState) -> None:
        temp_path = None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.cache_path.parent, prefix='.weather-', suffix='.tmp',
                                             delete=False) as temp:
                temp_path = Path(temp.name)
                temp.write(state.model_dump_json().encode('utf-8'))
            os.replace(temp_path, self.cache_path)
            temp_path = None
        except OSError:
            pass  # Weather still works when the cache directory is not writable.
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    async def _json(client: httpx.AsyncClient, url: str, **params: str | float) -> dict:
        # A total deadline also bounds slow responses that never hit httpx's per-read timeout.
        async with asyncio.timeout(REQUEST_TIMEOUT):
            response = await client.get(url, params=params, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            data = response.json()
        if not isinstance(data, dict):
            raise ValueError('Expected a weather JSON object')
        return data

    async def _fetch(self, client: httpx.AsyncClient, now: int) -> WeatherState:
        coords = os.getenv('AIRDESK_WEATHER_COORDS', '').strip()
        city = os.getenv('AIRDESK_WEATHER_CITY', '').strip()
        try:
            if coords:
                lat, lon = _coords(*coords.split(','))
            elif city:
                place = (await self._json(client, 'https://geocoding-api.open-meteo.com/v1/search',
                                          name=city, count='1', language='zh', format='json'))['results'][0]
                lat, lon = _coords(place['latitude'], place['longitude'])
                city = place.get('name') or city
            else:
                place = await self._json(client, 'http://ip-api.com/json/', fields='status,city,lat,lon', lang='zh-CN')
                if place.get('status') != 'success':
                    raise ValueError('Weather IP geolocation failed')
                lat, lon = _coords(place['lat'], place['lon'])
                city = place.get('city') or ''
            current = (await self._json(client, 'https://api.open-meteo.com/v1/forecast', latitude=lat, longitude=lon,
                                        current='temperature_2m,weather_code', timezone='auto'))['current']
            condition, label = _WMO[int(current['weather_code'])]
            return WeatherState(available=True, temp_c=round(float(current['temperature_2m'])),
                                condition=condition, label=label, city=city, updated_at=now)
        except _PROVIDER_ERRORS:
            pass

        try:
            data = await self._json(client, f'https://wttr.in/{quote(city, safe="")}', format='j1', lang='zh')
            current = data['current_condition'][0]
            condition, label = _WTTR[int(current['weatherCode'])]
            if not city:
                try:
                    city = data['nearest_area'][0]['areaName'][0]['value']
                except (KeyError, IndexError, TypeError):
                    pass
            return WeatherState(available=True, temp_c=round(float(current['temp_C'])),
                                condition=condition, label=label, city=city, updated_at=now)
        except _PROVIDER_ERRORS:
            return WeatherState(available=False)

    async def collect(self) -> WeatherState:
        now = int(time.time() * 1000)
        cached = await asyncio.to_thread(self._read_cache, now)
        if cached is not None:
            return cached
        if self.client is None:
            async with httpx.AsyncClient() as client:
                state = await self._fetch(client, now)
        else:
            state = await self._fetch(self.client, now)
        if state.available:
            await asyncio.to_thread(self._write_cache, state)
        return state
