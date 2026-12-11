from __future__ import annotations

import asyncio
import http.server
import importlib.util
import io
import json
import os
import plistlib
import socket
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import main as backend_main
from backend import usb_manager
from backend.collectors import macos_audio, macos_media, system_collector
from backend.collectors.macos_media import (
    MacMediaSnapshot,
    MacOSMediaBackend,
    backend_capabilities,
    list_running_scriptable_players,
    search_netease_cover,
)
from backend.collectors.media_collector import MediaCollector
from backend.collectors.system_collector import SystemCollector
from backend.main import (
    _same_ws_origin,
    create_app,
    discover_lan_info,
    render_qr_svg,
    reset_lan_pin_rate_limit,
)
from backend.schemas import AudioOutputDevice, MediaState, SystemMetrics, WeatherState
from scripts import tray_airdesk

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_build_apk_module():
    path = REPO_ROOT / 'android-shell' / 'build_apk.py'
    spec = importlib.util.spec_from_file_location('airdesk_build_apk_test', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# 1. system_collector: macOS ioreg plist parsing
# ---------------------------------------------------------------------------


def test_system_collector_macos_apple_silicon_unified_memory_and_cache(monkeypatch):
    plist_bytes = plistlib.dumps([
        {
            'IOClass': 'AGXAcceleratorG16G',
            'IORegistryEntryName': 'sgx',
            'model': 'Apple M4',
            'PerformanceStatistics': {
                'Device Utilization %': 37,
                'Renderer Utilization %': 21,
                'In use system memory': 2 * 1024**3,
                'Alloc system memory': 3 * 1024**3,
            },
        }
    ])
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return SimpleNamespace(stdout=plist_bytes)

    monkeypatch.setattr(system_collector.sys, 'platform', 'darwin')
    monkeypatch.setattr(system_collector.subprocess, 'run', fake_run)
    monkeypatch.setattr(
        system_collector.psutil,
        'virtual_memory',
        lambda: SimpleNamespace(total=16 * 1024**3, available=6 * 1024**3, percent=62.5),
    )
    monkeypatch.setattr(system_collector.psutil, 'cpu_percent', lambda interval=None: 18.5)

    async def run():
        collector = SystemCollector(gpu_ttl=10.0)
        first = await collector.collect()
        second = await collector.collect()
        return first, second

    first, second = asyncio.run(run())
    assert len(calls) == 1
    assert calls[0][:2] == ['ioreg', '-r']
    assert first == second
    assert first.gpu_available is True
    assert first.gpu_name == 'Apple M4'
    assert first.gpu_percent == 37.0
    assert first.gpu_unified_memory is True
    assert first.vram_used_gb == 2.0
    assert first.vram_total_gb == 16.0
    assert first.gpu_temp_c is None
    dumped = first.model_dump(by_alias=True)
    assert dumped['gpuUnifiedMemory'] is True
    assert dumped['gpuName'] == 'Apple M4'


def test_system_collector_macos_apple_silicon_alloc_fallback_and_bytes_model(monkeypatch):
    plist_bytes = plistlib.dumps([
        {
            'IOClass': 'AGXAcceleratorG15S',
            'model': b'Apple M3 Max\x00',
            'PerformanceStatistics': {
                'Renderer Utilization %': 54.44,
                'Alloc system memory': int(4.5 * 1024**3),
            },
        }
    ])
    monkeypatch.setattr(system_collector.subprocess, 'run', lambda *a, **kw: SimpleNamespace(stdout=plist_bytes))
    monkeypatch.setattr(
        system_collector.psutil,
        'virtual_memory',
        lambda: SimpleNamespace(total=36 * 1024**3, available=20 * 1024**3, percent=44.4),
    )
    data = SystemCollector._query_gpu_macos()
    assert data['gpu_available'] is True
    assert data['gpu_name'] == 'Apple M3 Max'
    assert data['gpu_percent'] == 54.4
    assert data['gpu_unified_memory'] is True
    assert data['vram_used_gb'] == 4.5
    assert data['vram_total_gb'] == 36.0
    assert data['gpu_temp_c'] is None


def test_system_collector_macos_discrete_vram_and_ranking(monkeypatch):
    plist_bytes = plistlib.dumps([
        {
            'IOClass': 'IntelAccelerator',
            'model': 'Intel UHD Graphics 630',
            'PerformanceStatistics': {},
        },
        {
            'IOClass': 'AMDRadeonX6000_AMDNavi14GraphicsAccelerator',
            'model': 'AMD Radeon Pro 5500M',
            'VRAM,totalMB': 8192,
            'PerformanceStatistics': {
                'GPU Activity(%)': 65,
                'vramUsedBytes': 3 * 1024**3,
                'vramFreeBytes': 5 * 1024**3,
                'Temperature(C)': 68.4,
            },
        },
    ])
    monkeypatch.setattr(system_collector.subprocess, 'run', lambda *a, **kw: SimpleNamespace(stdout=plist_bytes))
    data = SystemCollector._query_gpu_macos()
    assert data['gpu_available'] is True
    assert data['gpu_name'] == 'AMD Radeon Pro 5500M'
    assert data['gpu_percent'] == 65.0
    assert data['gpu_unified_memory'] is False
    assert data['vram_used_gb'] == 3.0
    assert data['vram_total_gb'] == 8.0
    assert data['gpu_temp_c'] == 68


def test_system_collector_macos_missing_ioreg_or_invalid_plist_fallback(monkeypatch):
    monkeypatch.setattr(system_collector.sys, 'platform', 'darwin')

    def raise_not_found(*args, **kwargs):
        raise FileNotFoundError('ioreg missing')

    monkeypatch.setattr(system_collector.subprocess, 'run', raise_not_found)
    metrics = asyncio.run(SystemCollector().collect())
    assert metrics.gpu_available is False
    assert metrics.gpu_unified_memory is False
    assert metrics.gpu_name is None

    monkeypatch.setattr(
        system_collector.subprocess,
        'run',
        lambda *a, **kw: SimpleNamespace(stdout=b'not-a-valid-plist'),
    )
    assert SystemCollector._query_gpu_macos() == {}

    monkeypatch.setattr(
        system_collector.subprocess,
        'run',
        lambda *a, **kw: SimpleNamespace(stdout=plistlib.dumps([])),
    )
    assert SystemCollector._query_gpu_macos() == {}


# ---------------------------------------------------------------------------
# 2. macos_audio: classification, volume fallback, safe mock behavior
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('transport', 'name', 'data_source', 'expected_kind', 'expected_transport'),
    [
        (macos_audio.kAudioDeviceTransportTypeBuiltIn, 'MacBook Air Speakers', macos_audio._DATA_SOURCE_INTERNAL_SPEAKER, 'speaker', 'builtin'),
        (macos_audio.kAudioDeviceTransportTypeBuiltIn, 'External Headphones', macos_audio._DATA_SOURCE_HEADPHONES, 'headphones', 'builtin'),
        (macos_audio.kAudioDeviceTransportTypeBuiltIn, 'MacBook Air 扬声器', None, 'speaker', 'builtin'),
        (macos_audio.kAudioDeviceTransportTypeBluetooth, 'AirPods Pro', None, 'headphones', 'bluetooth'),
        (macos_audio.kAudioDeviceTransportTypeBluetoothLE, 'Bi’FreeBuds3', None, 'headphones', 'bluetooth'),
        (macos_audio.kAudioDeviceTransportTypeBluetooth, 'Marshall SoundLink Speaker', None, 'speaker', 'bluetooth'),
        (macos_audio.kAudioDeviceTransportTypeHDMI, 'LG UltraFine', None, 'display', 'hdmi'),
        (macos_audio.kAudioDeviceTransportTypeDisplayPort, '27D1U', None, 'display', 'displayport'),
        (macos_audio.kAudioDeviceTransportTypeVirtual, 'BlackHole 2ch', None, 'virtual', 'virtual'),
        (macos_audio.kAudioDeviceTransportTypeAggregate, 'Multi-Output Device', None, 'virtual', 'virtual'),
        (macos_audio.kAudioDeviceTransportTypeContinuity, 'iPhone Audio', None, 'virtual', 'virtual'),
        (macos_audio.kAudioDeviceTransportTypeUSB, 'BlackHole Bridge', None, 'virtual', 'usb'),
        (macos_audio.kAudioDeviceTransportTypeUSB, 'Sony WH-1000XM5', None, 'headphones', 'usb'),
        (macos_audio.kAudioDeviceTransportTypeUSB, 'FiiO K7 DAC', None, 'speaker', 'usb'),
        (macos_audio.kAudioDeviceTransportTypeAirPlay, 'HomePod mini', None, 'speaker', 'airplay'),
        (macos_audio.kAudioDeviceTransportTypeAirPlay, 'Living Room Apple TV', None, 'display', 'airplay'),
    ],
)
def test_macos_audio_classify_output_kind(transport, name, data_source, expected_kind, expected_transport):
    kind, transport_label = macos_audio._classify_output_kind(transport, name, data_source)
    assert (kind, transport_label) == (expected_kind, expected_transport)
    # Schema validation: kind must be one of the AudioOutputDevice literals.
    device = AudioOutputDevice(id='uid-1', name=name, kind=kind, is_default=False)
    assert device.kind == expected_kind


def test_macos_audio_volume_fallback_chain_and_safe_mocks(monkeypatch):
    fake_libs = object()
    monkeypatch.setattr(macos_audio, '_get_libs', lambda: fake_libs)
    monkeypatch.setattr(macos_audio, '_get_default_output_device_id', lambda libs: 42)

    # 1. VirtualMainVolume ('vmvc') primary path
    monkeypatch.setattr(macos_audio, '_read_virtual_main_volume', lambda libs, dev_id: 0.624)
    monkeypatch.setattr(macos_audio, '_read_scalar_volume', lambda libs, dev_id: 0.1)
    monkeypatch.setattr(macos_audio, '_read_mute', lambda libs, dev_id: False)
    assert macos_audio.get_default_volume() == (62, False)

    # 2. Fallback to per-channel scalar volume ('volm') when vmvc is unavailable
    monkeypatch.setattr(macos_audio, '_read_virtual_main_volume', lambda libs, dev_id: None)
    monkeypatch.setattr(macos_audio, '_read_scalar_volume', lambda libs, dev_id: 0.45)
    monkeypatch.setattr(macos_audio, '_read_mute', lambda libs, dev_id: True)
    assert macos_audio.get_default_volume() == (45, True)

    # 3. Fixed-level HDMI/DP display (no software volume, no mute property)
    monkeypatch.setattr(macos_audio, '_read_scalar_volume', lambda libs, dev_id: None)
    monkeypatch.setattr(macos_audio, '_read_mute', lambda libs, dev_id: None)
    assert macos_audio.get_default_volume() == (100, False)

    # 4. No active default device
    monkeypatch.setattr(macos_audio, '_get_default_output_device_id', lambda libs: 0)
    assert macos_audio.get_default_volume() == (60, False)
    assert macos_audio.set_default_volume(50) is False
    assert macos_audio.set_default_mute(True) is False
    assert macos_audio.toggle_mute() is False

    # 5. Framework unavailable (non-darwin / load failure)
    monkeypatch.setattr(macos_audio, '_get_libs', lambda: None)
    assert macos_audio.list_audio_outputs() == []
    assert macos_audio.get_default_volume() == (60, False)
    assert macos_audio.set_default_volume(50) is False
    assert macos_audio.set_default_mute(True) is False
    assert macos_audio.toggle_mute() is False
    assert macos_audio.set_default_output('BuiltInSpeakerDevice') is False


def test_media_collector_darwin_audio_worker_mocked(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'platform', 'darwin')
    state = {'volume': 55, 'muted': False, 'active': 'BuiltInSpeakerDevice'}
    outputs = [
        {'id': 'bt-airpods', 'name': 'AirPods Pro', 'kind': 'headphones', 'transport': 'bluetooth', 'is_default': False},
        {'id': 'BuiltInSpeakerDevice', 'name': 'MacBook Air Speakers', 'kind': 'speaker', 'transport': 'builtin', 'is_default': True},
    ]

    def fake_list():
        return [{**item, 'is_default': item['id'] == state['active']} for item in outputs]

    def fake_set_vol(level: int) -> bool:
        state['volume'] = level
        if level > 0:
            state['muted'] = False
        return True

    def fake_toggle_mute() -> bool:
        state['muted'] = not state['muted']
        return True

    def fake_set_out(uid: str) -> bool:
        if any(item['id'] == uid for item in outputs):
            state['active'] = uid
            return True
        return False

    monkeypatch.setattr(macos_audio, 'list_audio_outputs', fake_list)
    monkeypatch.setattr(macos_audio, 'get_default_volume', lambda: (state['volume'], state['muted']))
    monkeypatch.setattr(macos_audio, 'set_default_volume', fake_set_vol)
    monkeypatch.setattr(macos_audio, 'toggle_mute', fake_toggle_mute)
    monkeypatch.setattr(macos_audio, 'set_default_output', fake_set_out)

    async def run():
        collector = MediaCollector(tmp_path / 'covers', tmp_path / 'settings.json')
        try:
            assert await collector.poll_audio() == (55, False)
            assert collector.active_audio_output_id == 'BuiltInSpeakerDevice'
            assert [d.id for d in collector.audio_outputs] == ['bt-airpods', 'BuiltInSpeakerDevice']

            assert await collector.set_volume(78) is True
            assert collector.audio_state == (78, False)

            assert await collector.toggle_mute() is True
            assert collector.audio_state == (78, True)

            assert await collector.set_audio_output('bt-airpods') is True
            assert collector.active_audio_output_id == 'bt-airpods'
            assert any(d.id == 'bt-airpods' and d.is_default for d in collector.audio_outputs)

            assert await collector.set_audio_output('nonexistent-uid') is False
        finally:
            await collector.close()

    asyncio.run(run())


@pytest.mark.skipif(sys.platform != 'darwin', reason='Live CoreAudio read-only smoke test requires macOS')
def test_macos_audio_live_readonly_smoke():
    vol, muted = macos_audio.get_default_volume()
    assert 0 <= vol <= 100
    assert isinstance(muted, bool)
    devices = macos_audio.list_audio_outputs()
    assert isinstance(devices, list)
    for item in devices:
        dev = AudioOutputDevice(
            id=str(item['id']),
            name=str(item['name']),
            kind=item['kind'],
            is_default=bool(item['is_default']),
        )
        assert dev.id and dev.name


# ---------------------------------------------------------------------------
# 3. macos_media: JXA/AppleScript parsing, liveness guard, TCC backoff,
#    NetEase cover fallback, MediaCollector darwin dispatch
# ---------------------------------------------------------------------------


def test_macos_media_liveness_guard_never_launches_closed_apps(monkeypatch):
    caps = backend_capabilities()
    assert caps['mediaremote_restricted'] is True
    assert caps['active_backend'] == 'applescript_jxa'
    assert 'com.apple.Music' in caps['supported_players']

    monkeypatch.setattr(macos_media.sys, 'platform', 'darwin')
    fake_procs = [
        SimpleNamespace(info={'name': 'Finder', 'exe': '/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder'}),
        SimpleNamespace(info={'name': 'Music', 'exe': '/usr/local/bin/Music'}),  # Missing /Music.app/ marker
    ]
    monkeypatch.setattr(macos_media.psutil, 'process_iter', lambda attrs: fake_procs)
    assert list_running_scriptable_players() == []

    osascript_calls: list[list[str]] = []

    def fail_if_called(cmd, **kwargs):
        osascript_calls.append(list(cmd))
        raise AssertionError('osascript must never be invoked when no player is running')

    monkeypatch.setattr(macos_media.subprocess, 'run', fail_if_called)

    backend = MacOSMediaBackend()
    snap = backend.read_now_playing()
    assert snap.is_available is False
    assert snap.available_sources == ()
    assert backend.send_command('play_pause') is False
    assert backend.read_music_artwork_bytes() is None
    assert osascript_calls == []


def test_macos_media_jxa_parsing_preferred_source_and_clamping(monkeypatch):
    monkeypatch.setattr(macos_media.sys, 'platform', 'darwin')
    monkeypatch.setattr(
        macos_media,
        'list_running_scriptable_players',
        lambda: ['com.apple.Music', 'com.spotify.client', 'org.videolan.vlc'],
    )

    def fake_run(cmd, **kwargs):
        script = cmd[-1]
        if 'Application("Music")' in script:
            payload = {
                'running': True,
                'state': 'playing',
                'title': 'Midnight City',
                'artist': 'M83',
                'album': "Hurry Up, We're Dreaming",
                'position_s': 260.0,  # Exceeds duration -> must clamp
                'duration_s': 243.5,
                'track_id': 'music-101',
            }
        elif 'Application("Spotify")' in script:
            payload = {
                'running': True,
                'state': 'paused',
                'title': 'Nightcall',
                'artist': 'Kavinsky',
                'album': 'OutRun',
                'position_s': 42.25,
                'duration_ms': 258000,
                'artwork_url': 'https://i.scdn.co/image/ab67616d0000b273test',
                'track_id': 'spotify:track:123',
            }
        else:
            payload = {
                'running': True,
                'state': 'paused',
                'title': 'demo_clip.mkv',
                'artist': '',
                'album': '',
                'position_s': 10.0,
                'duration_s': 120.0,
                'track_id': 'demo_clip.mkv',
            }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr='')

    monkeypatch.setattr(macos_media.subprocess, 'run', fake_run)
    backend = MacOSMediaBackend()

    # Auto selects playing Apple Music over paused Spotify/VLC
    snap = backend.read_now_playing('auto')
    assert snap.is_available is True
    assert snap.is_playing is True
    assert snap.source_app == 'com.apple.Music'
    assert snap.title == 'Midnight City'
    assert snap.duration_ms == 243500
    assert snap.position_ms == 243500  # Clamped to duration
    assert snap.available_sources == ('com.apple.Music', 'com.spotify.client', 'org.videolan.vlc')

    # Preferred source 'spotify' selects Spotify even while paused
    backend.invalidate_cache()
    sp = backend.read_now_playing('spotify')
    assert sp.is_available is True
    assert sp.is_playing is False
    assert sp.source_app == 'com.spotify.client'
    assert sp.title == 'Nightcall'
    assert sp.position_ms == 42250
    assert sp.duration_ms == 258000
    assert sp.artwork_url == 'https://i.scdn.co/image/ab67616d0000b273test'

    # Preferred source 'vlc' selects VLC
    backend.invalidate_cache()
    vlc = backend.read_now_playing('vlc')
    assert vlc.source_app == 'org.videolan.vlc'
    assert vlc.title == 'demo_clip.mkv'
    assert vlc.duration_ms == 120000


def test_macos_media_tcc_1743_backoff(monkeypatch):
    monkeypatch.setattr(macos_media.sys, 'platform', 'darwin')
    monkeypatch.setattr(macos_media, 'list_running_scriptable_players', lambda: ['com.apple.Music'])
    now = 100.0
    monkeypatch.setattr(macos_media.time, 'monotonic', lambda: now)

    calls: list[list[str]] = []

    def denied_run(cmd, **kwargs):
        calls.append(list(cmd))
        return SimpleNamespace(
            returncode=1,
            stdout='',
            stderr='execution error: Not authorized to send Apple events to Music. (-1743)',
        )

    monkeypatch.setattr(macos_media.subprocess, 'run', denied_run)
    backend = MacOSMediaBackend()

    snap1 = backend.read_now_playing()
    assert snap1.is_available is False
    assert len(calls) == 1

    # Within 60s cooldown, osascript must NOT be invoked again (neither JXA nor artwork)
    backend.invalidate_cache()
    now = 130.0
    assert backend.read_now_playing().is_available is False
    assert backend.read_music_artwork_bytes() is None
    assert backend.send_command('play_pause') is False
    assert len(calls) == 1

    # After 60s cooldown expires, probing resumes
    backend.invalidate_cache()
    now = 161.0
    assert backend.read_now_playing().is_available is False
    assert len(calls) == 2


def test_macos_media_netease_cover_search_placeholder_filter_and_detail_fallback():
    placeholder = 'http://p1.music.126.net/109951165647004069.jpg'
    real_pic = 'http://p2.music.126.net/real-album-art.jpg?param=130y130'
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == '/api/search/get':
            return httpx.Response(
                200,
                json={
                    'result': {
                        'songs': [
                            {
                                'id': 111,
                                'name': 'Unrelated Song',
                                'artists': [{'name': 'Other'}],
                                'album': {'name': 'Other', 'picUrl': real_pic},
                            },
                            {
                                'id': 222,
                                'name': 'Nightglow (Acoustic)',
                                'artists': [{'name': 'Tanya Chua'}],
                                'album': {'name': 'Honkai Impact', 'picUrl': placeholder},
                            },
                        ]
                    }
                },
            )
        if request.url.path == '/api/song/detail':
            assert request.url.params['ids'] == '[222]'
            return httpx.Response(
                200,
                json={'songs': [{'id': 222, 'album': {'picUrl': real_pic}}]},
            )
        return httpx.Response(404)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search_netease_cover(client, 'Nightglow', 'Tanya Chua', 'Honkai Impact')

    song_id, cover_url = asyncio.run(run())
    assert song_id == '222'
    assert cover_url == 'https://p2.music.126.net/real-album-art.jpg?param=800y800'
    assert requested_paths == ['/api/search/get', '/api/song/detail']


def test_media_collector_darwin_dispatch_cover_fallback_and_transport(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'platform', 'darwin')
    jpeg = b'\xff\xd8\xff\xe0' + b'0' * 32 + b'\xff\xd9'
    updates: list[str | None] = []
    sent_commands: list[tuple[str, str]] = []

    def netease_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/search/get':
            return httpx.Response(
                200,
                json={
                    'result': {
                        'songs': [
                            {
                                'id': 9876,
                                'name': 'Aurora',
                                'artists': [{'name': 'Kiasmos'}],
                                'album': {'name': 'Kiasmos', 'picUrl': 'https://p1.music.126.net/aurora.jpg?param=100y100'},
                            }
                        ]
                    }
                },
            )
        if request.url.path == '/aurora.jpg':
            assert request.url.params['param'] == '800y800'
            return httpx.Response(200, content=jpeg)
        return httpx.Response(404)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(netease_handler)) as http:
            collector = MediaCollector(
                tmp_path / 'covers',
                tmp_path / 'settings.json',
                client=http,
                on_update=lambda: updates.append(collector.current_cover_url()),
            )
            snap = MacMediaSnapshot(
                is_available=True,
                is_playing=True,
                title='Aurora',
                artist='Kiasmos',
                album='Kiasmos',
                source_app='com.apple.Music',
                position_ms=12000,
                duration_ms=240000,
                position_updated_at=int(time.time() * 1000),
                available_sources=('com.apple.Music',),
                track_id='trk-1',
            )
            monkeypatch.setattr(collector._mac_media, 'read_now_playing', lambda pref='auto': snap)
            monkeypatch.setattr(collector._mac_media, 'read_music_artwork_bytes', lambda: None)
            monkeypatch.setattr(
                collector._mac_media,
                'send_command',
                lambda action, pref='auto': sent_commands.append((action, pref)) or True,
            )
            try:
                first = await collector.collect()
                assert first.is_available is True
                assert first.source_app == 'com.apple.Music'
                assert first.title == 'Aurora'
                assert first.can_like is False and first.is_liked is False
                assert collector._thumbnail_job is not None
                await collector._thumbnail_job
                if '9876' in collector._hd_cover_jobs:
                    await collector._hd_cover_jobs['9876']
                second = await collector.collect()
                assert second.cover_data_url is not None
                assert second.cover_data_url.startswith('/api/cover/ne-9876-')
                assert second.cover_data_url in updates
                cover_id = second.cover_data_url.rsplit('/', 1)[-1]
                assert collector.get_cover_bytes(cover_id) == jpeg

                assert await collector.play_pause() is True
                assert await collector.next() is True
                assert await collector.prev() is True
                assert sent_commands == [('play_pause', 'auto'), ('next', 'auto'), ('prev', 'auto')]
            finally:
                await collector.close()

    asyncio.run(run())


def test_media_collector_darwin_embedded_artwork_and_spotify_cover(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'platform', 'darwin')
    jpeg_music = b'\xff\xd8\xff\xe0' + b'M' * 32 + b'\xff\xd9'
    jpeg_spotify = b'\xff\xd8\xff\xe0' + b'S' * 32 + b'\xff\xd9'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == 'i.scdn.co':
            return httpx.Response(200, content=jpeg_spotify)
        return httpx.Response(404)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            collector = MediaCollector(tmp_path / 'covers', tmp_path / 'settings.json', client=http)
            try:
                # Apple Music embedded artwork path
                music_snap = MacMediaSnapshot(
                    is_available=True, is_playing=True, title='Embedded', artist='Artist',
                    source_app='com.apple.Music', track_id='m1',
                )
                monkeypatch.setattr(collector._mac_media, 'read_now_playing', lambda pref='auto': music_snap)
                monkeypatch.setattr(collector._mac_media, 'read_music_artwork_bytes', lambda: jpeg_music)
                await collector.collect()
                assert collector._thumbnail_job is not None
                await collector._thumbnail_job
                after_music = await collector.collect()
                assert after_music.cover_data_url is not None
                assert after_music.cover_data_url.startswith('/api/cover/smtc-')
                assert collector.get_cover_bytes(after_music.cover_data_url.rsplit('/', 1)[-1]) == jpeg_music

                # Spotify HTTPS artwork path
                sp_snap = MacMediaSnapshot(
                    is_available=True, is_playing=True, title='Streamed', artist='Artist',
                    source_app='com.spotify.client',
                    artwork_url='https://i.scdn.co/image/cover123',
                    track_id='sp1',
                )
                monkeypatch.setattr(collector._mac_media, 'read_now_playing', lambda pref='auto': sp_snap)
                await collector.collect()
                assert collector._thumbnail_job is not None
                await collector._thumbnail_job
                after_sp = await collector.collect()
                assert after_sp.cover_data_url is not None
                assert after_sp.cover_data_url.startswith('/api/cover/smtc-')
                assert collector.get_cover_bytes(after_sp.cover_data_url.rsplit('/', 1)[-1]) == jpeg_spotify

                # SSRF guard: loopback image URLs are rejected
                assert await collector._download_image_bytes('http://127.0.0.1:18720/secret.jpg') is None
            finally:
                await collector.close()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 4. usb_manager: Darwin locate_adb & _install
# ---------------------------------------------------------------------------


def test_usb_manager_darwin_locate_adb_and_install(monkeypatch, tmp_path):
    monkeypatch.setattr(usb_manager.sys, 'platform', 'darwin')
    monkeypatch.setattr(
        usb_manager,
        'PLATFORM_TOOLS_URL',
        'https://dl.google.com/android/repository/platform-tools-latest-darwin.zip',
    )
    monkeypatch.setattr(usb_manager, 'ARCHIVE_NAME', 'platform-tools-latest-darwin.zip')

    # Case 1: bundled adb inside explicit tools_dir wins
    custom_tools = tmp_path / 'custom_tools'
    bundled = custom_tools / 'platform-tools' / 'adb'
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b'#!/bin/sh\n')
    assert usb_manager.locate_adb(custom_tools) == bundled.resolve()

    # Case 2: shutil.which('adb') fallback when not in custom tools_dir
    empty_tools = tmp_path / 'empty_tools'
    which_adb = tmp_path / 'bin' / 'adb'
    which_adb.parent.mkdir()
    which_adb.write_bytes(b'#!/bin/sh\n')
    monkeypatch.setattr(usb_manager.shutil, 'which', lambda name: str(which_adb) if name == 'adb' else None)
    assert usb_manager.locate_adb(empty_tools) == which_adb.resolve()

    # Case 3: ~/Library/Android/sdk/platform-tools/adb fallback
    fake_home = tmp_path / 'home'
    sdk_adb = fake_home / 'Library' / 'Android' / 'sdk' / 'platform-tools' / 'adb'
    sdk_adb.parent.mkdir(parents=True)
    sdk_adb.write_bytes(b'#!/bin/sh\n')
    os.chmod(sdk_adb, 0o755)
    monkeypatch.setattr(usb_manager.shutil, 'which', lambda name: None)
    monkeypatch.setattr(usb_manager.Path, 'home', classmethod(lambda cls: fake_home))
    orig_is_file = Path.is_file

    def hide_system_adb(self: Path) -> bool:
        if str(self) in {'/opt/homebrew/bin/adb', '/usr/local/bin/adb'}:
            return False
        return orig_is_file(self)

    monkeypatch.setattr(Path, 'is_file', hide_system_adb)
    assert usb_manager.locate_adb(empty_tools) == sdk_adb.resolve()

    # Case 4: _install downloads platform-tools-latest-darwin.zip, extracts only adb, sets 0o755
    sdk_adb.unlink()
    install_dir = tmp_path / 'install_tools'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('platform-tools/adb', b'#!/bin/sh\necho fake-darwin-adb\n')
        zf.writestr('platform-tools/fastboot', b'should-not-extract')
        zf.writestr('../escape.txt', b'blocked')
    archive_bytes = buf.getvalue()
    requested_urls: list[str] = []

    @contextmanager
    def fake_stream(method: str, url: str, timeout: float = 30):
        assert method == 'GET'
        requested_urls.append(url)
        yield SimpleNamespace(
            raise_for_status=lambda: None,
            iter_bytes=lambda: iter([archive_bytes[:64], archive_bytes[64:]]),
        )

    monkeypatch.setattr(usb_manager.httpx, 'stream', fake_stream)
    installed = usb_manager._install(install_dir)
    assert installed == (install_dir / 'platform-tools' / 'adb').resolve()
    assert requested_urls == ['https://dl.google.com/android/repository/platform-tools-latest-darwin.zip']
    assert installed.read_bytes() == b'#!/bin/sh\necho fake-darwin-adb\n'
    if os.name != 'nt':
        assert (installed.stat().st_mode & 0o777) == 0o755
    assert not (install_dir / 'platform-tools' / 'fastboot').exists()


# ---------------------------------------------------------------------------
# 5. main.py: discover_lan_info, /api/lan-info, /pair, meta.hostPlatform,
#    _same_ws_origin
# ---------------------------------------------------------------------------


def test_discover_lan_info_macos_filters_fake_ip_and_ranks_en0(monkeypatch):
    monkeypatch.setattr(backend_main.sys, 'platform', 'darwin')
    monkeypatch.setenv('AIRDESK_LAN_PIN', '4829')

    monkeypatch.setattr(
        backend_main.subprocess,
        'run',
        lambda cmd, **kw: SimpleNamespace(returncode=0, stdout='BiMacBookAir\n'),
    )
    fake_addrs = {
        'lo0': [SimpleNamespace(family=socket.AF_INET, address='127.0.0.1')],
        'utun11': [
            SimpleNamespace(family=socket.AF_INET, address='198.18.0.1'),
            SimpleNamespace(family=socket.AF_INET, address='10.99.0.1'),
        ],
        'en2': [SimpleNamespace(family=socket.AF_INET, address='169.254.12.34')],
        'en3': [SimpleNamespace(family=socket.AF_INET, address='192.168.1.99')],  # down
        'en1': [SimpleNamespace(family=socket.AF_INET, address='10.0.0.18')],
        'en0': [
            SimpleNamespace(family=socket.AF_INET, address='192.168.1.42'),
            SimpleNamespace(family=socket.AF_INET, address='198.18.0.2'),  # fake-ip
        ],
    }
    fake_stats = {
        'lo0': SimpleNamespace(isup=True),
        'utun11': SimpleNamespace(isup=True),
        'en2': SimpleNamespace(isup=True),
        'en3': SimpleNamespace(isup=False),
        'en1': SimpleNamespace(isup=True),
        'en0': SimpleNamespace(isup=True),
    }
    monkeypatch.setattr(backend_main.psutil, 'net_if_addrs', lambda: fake_addrs)
    monkeypatch.setattr(backend_main.psutil, 'net_if_stats', lambda: fake_stats)

    info = discover_lan_info('0.0.0.0', 18720)
    assert info['host'] == '0.0.0.0'
    assert info['port'] == 18720
    assert info['lanEnabled'] is True
    assert info['pin'] == '4829'
    assert info['bonjourUrl'] == 'http://BiMacBookAir.local:18720'
    assert info['lanUrls'] == ['http://192.168.1.42:18720', 'http://10.0.0.18:18720']
    assert info['recommendedUrl'] == 'http://BiMacBookAir.local:18720'

    local_info = discover_lan_info('127.0.0.1', 18720)
    assert local_info['lanEnabled'] is False

    # Fallback to socket.gethostname() when scutil fails
    monkeypatch.setattr(
        backend_main.subprocess,
        'run',
        lambda *a, **kw: (_ for _ in ()).throw(OSError('no scutil')),
    )
    monkeypatch.setattr(backend_main.socket, 'gethostname', lambda: 'StudioMac.local')
    fallback_info = discover_lan_info('0.0.0.0', 18720)
    assert fallback_info['bonjourUrl'] == 'http://StudioMac.local:18720'


def test_lan_info_pair_endpoints_and_meta_host_platform(monkeypatch, tmp_path):
    reset_lan_pin_rate_limit()
    monkeypatch.setenv('AIRDESK_LAN_PIN', '7351')
    monkeypatch.setattr('backend.collectors.daily_stats.DAILY_STATS_PATH', tmp_path / 'daily.json')
    monkeypatch.setattr('backend.collectors.media_collector.SETTINGS_PATH', tmp_path / 'settings.json')
    monkeypatch.setattr(MediaCollector, 'collect', lambda self: asyncio.sleep(0, result=MediaState(preferred_source=self.preferred_source)))
    monkeypatch.setattr(MediaCollector, 'poll_audio', lambda self: asyncio.sleep(0, result=self.audio_state))
    monkeypatch.setattr(SystemCollector, 'collect', lambda self: asyncio.sleep(0, result=SystemMetrics(gpu_available=True, gpu_name='Apple M4', gpu_unified_memory=True)))
    monkeypatch.setattr(backend_main.WeatherCollector, 'collect', lambda self: asyncio.sleep(0, result=WeatherState()))
    monkeypatch.setattr(
        backend_main,
        'discover_lan_info',
        lambda host, port: {
            'host': host,
            'port': port,
            'lanEnabled': not backend_main.is_loopback_host(host),
            'pin': '7351',
            'bonjourUrl': f'http://TestMac.local:{port}',
            'lanUrls': [f'http://192.168.1.42:{port}'],
            'recommendedUrl': f'http://TestMac.local:{port}',
        },
    )

    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'index.html').write_text('<!doctype html><html><body>AirDesk</body></html>', encoding='utf-8')

    app = create_app(port=18720, dist=dist, host='0.0.0.0')
    with TestClient(app, client=('127.0.0.1', 50000)) as local:
        res_info = local.get('/api/lan-info')
        assert res_info.status_code == 200
        body = res_info.json()
        assert body['lanEnabled'] is True
        assert body['pin'] == '7351'
        assert body['bonjourUrl'] == 'http://TestMac.local:18720'

        res_pair = local.get('/pair')
        assert res_pair.status_code == 200
        assert res_pair.headers['cache-control'] == 'no-store'
        assert '7351' in res_pair.text
        assert 'http://TestMac.local:18720' in res_pair.text
        assert '当前仅本机监听' not in res_pair.text
        svg_start = res_pair.text.index('<svg ')
        svg_end = res_pair.text.index('</svg>', svg_start) + len('</svg>')
        svg_root = ET.fromstring(res_pair.text[svg_start:svg_end])
        assert svg_root.tag.endswith('svg')
        paths = [el for el in svg_root if el.tag.endswith('path')]
        assert len(paths) == 1 and paths[0].attrib.get('d', '').startswith('M')

        snap = local.get('/api/snapshot').json()
        assert snap['meta']['hostPlatform'] == sys.platform
        assert snap['system']['gpuUnifiedMemory'] is True

    # Non-loopback client must receive 403 on /api/lan-info and /pair
    with TestClient(app, client=('192.168.1.99', 50001)) as remote:
        assert remote.get('/api/lan-info').status_code == 403
        assert remote.get('/pair').status_code == 403
        assert remote.get('/api/snapshot').status_code == 401
        ok = remote.get('/api/snapshot', headers={'X-AirDesk-Pin': '7351'})
        assert ok.status_code == 200
        assert ok.json()['meta']['hostPlatform'] == sys.platform

    # Loopback-only app renders warning banner on /pair
    local_only_app = create_app(port=18720, dist=dist, host='127.0.0.1')
    with TestClient(local_only_app, client=('127.0.0.1', 50002)) as local_only:
        pair_local = local_only.get('/pair')
        assert pair_local.status_code == 200
        assert '当前仅本机监听 (127.0.0.1)' in pair_local.text

    # Direct QR encoder check
    svg = render_qr_svg('http://BiMacBookAir.local:18720/?pin=7351')
    root = ET.fromstring(svg)
    assert root.attrib['shape-rendering'] == 'crispEdges'
    with pytest.raises(ValueError, match='too long'):
        render_qr_svg('x' * 500)


@pytest.mark.parametrize(
    ('origin', 'host', 'expected'),
    [
        ('http://BiMacBookAir.local:18720', 'BiMacBookAir.local:18720', True),
        ('http://bimacbookair.local.:18720', 'BiMacBookAir.local:18720', True),
        ('http://192.168.1.42:18720', '192.168.1.42:18720', True),
        ('http://[::1]:18720', '[::1]:18720', True),
        ('http://airdesk.local', 'airdesk.local:80', True),
        ('https://airdesk.local', 'airdesk.local:443', True),
        ('http://192.168.1.42:18720', '192.168.1.43:18720', False),
        ('http://BiMacBookAir.local:18720', 'BiMacBookAir.local:18721', False),
        ('http://evil.local:18720', 'BiMacBookAir.local:18720', False),
        ('ws://BiMacBookAir.local:18720', 'BiMacBookAir.local:18720', False),
        ('http://user@BiMacBookAir.local:18720', 'BiMacBookAir.local:18720', False),
        ('http://BiMacBookAir.local:18720/path', 'BiMacBookAir.local:18720', False),
    ],
)
def test_same_ws_origin_bonjour_and_lan_ip(origin, host, expected):
    assert _same_ws_origin(origin, host) is expected


# ---------------------------------------------------------------------------
# 6. tray_macos: LaunchAgent plist, flock lock, lan_enabled persistence,
#    template icon, source hot-reload snapshot
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == 'win32', reason='tray_macos uses POSIX fcntl')
def test_tray_macos_launch_agent_plist(tmp_path):
    from scripts import tray_macos

    plist_path = tmp_path / 'LaunchAgents' / 'com.airdesk.companion.plist'
    py = tmp_path / 'venv' / 'bin' / 'python'
    script = tmp_path / 'scripts' / 'tray_macos.py'
    log_path = tmp_path / 'cache' / 'airdesk_tray.log'
    py.parent.mkdir(parents=True)
    script.parent.mkdir(parents=True)
    py.write_text('', encoding='utf-8')
    script.write_text('', encoding='utf-8')

    assert tray_macos.get_autostart_enabled(plist_path) is False
    tray_macos.set_autostart_enabled(
        True,
        plist_path=plist_path,
        python_executable=py,
        script_path=script,
        working_dir=tmp_path,
        log_path=log_path,
    )
    assert tray_macos.get_autostart_enabled(plist_path) is True

    data = plistlib.loads(plist_path.read_bytes())
    assert data['Label'] == 'com.airdesk.companion'
    assert data['RunAtLoad'] is True
    assert data['KeepAlive'] is False
    assert data['ProgramArguments'] == [str(py.resolve()), str(script.resolve())]
    assert data['WorkingDirectory'] == str(tmp_path.resolve())
    assert '/opt/homebrew/bin' in data['EnvironmentVariables']['PATH']
    assert '/usr/local/bin' in data['EnvironmentVariables']['PATH']
    assert data['StandardOutPath'] == str(log_path)
    assert data['StandardErrorPath'] == str(log_path)

    tray_macos.set_autostart_enabled(False, plist_path=plist_path)
    assert not plist_path.exists()
    assert tray_macos.get_autostart_enabled(plist_path) is False
    # Disabling again when already absent is harmless
    tray_macos.set_autostart_enabled(False, plist_path=plist_path)


@pytest.mark.skipif(sys.platform == 'win32', reason='tray_macos uses POSIX fcntl')
def test_tray_macos_flock_single_instance_lock(tmp_path):
    from scripts import tray_macos

    with tray_macos._single_instance(port=18799, lock_dir=tmp_path) as acquired_first:
        assert acquired_first is True
        lock_file = tmp_path / 'airdesk_18799.lock'
        assert lock_file.read_text(encoding='utf-8').strip() == str(os.getpid())

        # Second open description in same process must fail non-blocking flock
        with tray_macos._single_instance(port=18799, lock_dir=tmp_path) as acquired_second:
            assert acquired_second is False

        # Independent child process must also see lock as held
        probe_code = (
            'import sys; from pathlib import Path; '
            f'sys.path.insert(0, {str(REPO_ROOT)!r}); '
            'from scripts.tray_macos import _single_instance; '
            f'cm = _single_instance(18799, Path({str(tmp_path)!r})); '
            'acquired = cm.__enter__(); cm.__exit__(None, None, None); '
            'print("ACQUIRED" if acquired else "BUSY")'
        )
        child = subprocess.run([sys.executable, '-c', probe_code], capture_output=True, text=True, check=True)
        assert child.stdout.strip() == 'BUSY'

    # Once released, a new acquisition succeeds cleanly
    with tray_macos._single_instance(port=18799, lock_dir=tmp_path) as acquired_after:
        assert acquired_after is True


@pytest.mark.skipif(sys.platform == 'win32', reason='tray_macos uses POSIX fcntl')
def test_tray_macos_lan_enabled_persistence_and_host_resolution(tmp_path, monkeypatch):
    from scripts import tray_macos

    settings_path = tmp_path / 'settings.json'
    monkeypatch.delenv('AIRDESK_HOST', raising=False)

    # Default on macOS is LAN enabled -> 0.0.0.0
    assert tray_macos.load_lan_enabled(settings_path, default=True) is True
    assert tray_macos.resolve_host(settings_path=settings_path) == '0.0.0.0'

    # Preserves sibling settings keys
    settings_path.write_text(json.dumps({'preferred_source': 'com.apple.Music'}), encoding='utf-8')
    tray_macos.save_lan_enabled(False, settings_path)
    saved = json.loads(settings_path.read_text(encoding='utf-8'))
    assert saved == {'preferred_source': 'com.apple.Music', 'lan_enabled': False}
    assert tray_macos.load_lan_enabled(settings_path) is False
    assert tray_macos.resolve_host(settings_path=settings_path) == '127.0.0.1'

    # Precedence: --local-only > --lan > --host > AIRDESK_HOST > settings.json
    monkeypatch.setenv('AIRDESK_HOST', '192.168.1.50')
    assert tray_macos.resolve_host(settings_path=settings_path) == '192.168.1.50'
    assert tray_macos.resolve_host(cli_host='10.0.0.9', settings_path=settings_path) == '10.0.0.9'
    assert tray_macos.resolve_host(lan_flag=True, cli_host='10.0.0.9', settings_path=settings_path) == '0.0.0.0'
    assert tray_macos.resolve_host(local_only=True, lan_flag=True, settings_path=settings_path) == '127.0.0.1'

    # Template icon rendering check
    icon_path = tray_macos.ensure_menubar_icon(tmp_path / 'icon.png')
    assert icon_path.is_file()
    img = tray_macos.render_macos_template_icon(36)
    assert img.size == (36, 36) and img.mode == 'RGBA'


@pytest.mark.skipif(sys.platform == 'win32', reason='tray_macos uses POSIX fcntl')
def test_tray_source_hot_reload_snapshot_includes_tray_macos(tmp_path):
    from scripts import tray_macos

    def touch(rel: str) -> Path:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('# stub\n', encoding='utf-8')
        return p

    be = touch('backend/main.py')
    touch('backend/tests/test_ignored.py')
    touch('backend/.venv/lib/ignored.py')
    touch('backend/.cache/ignored.py')
    tray_win = touch('scripts/tray_airdesk.py')
    tray_mac = touch('scripts/tray_macos.py')
    touch('scripts/unrelated.py')

    expected = {
        'backend/main.py': be.stat().st_mtime_ns,
        'scripts/tray_airdesk.py': tray_win.stat().st_mtime_ns,
        'scripts/tray_macos.py': tray_mac.stat().st_mtime_ns,
    }
    assert tray_macos.macos_source_snapshot(tmp_path) == expected
    assert tray_airdesk.backend_source_snapshot(tmp_path) == expected

    # Detecting mtime change on tray_macos.py
    os.utime(tray_mac, ns=(tray_mac.stat().st_atime_ns, tray_mac.stat().st_mtime_ns + 5_000_000_000))
    updated = tray_macos.macos_source_snapshot(tmp_path)
    assert updated['scripts/tray_macos.py'] == tray_mac.stat().st_mtime_ns
    assert updated != expected


# ---------------------------------------------------------------------------
# 7. claude_hook.py: bypasses HTTP_PROXY / ALL_PROXY on loopback
# ---------------------------------------------------------------------------


def test_claude_hook_bypasses_system_proxy_on_loopback():
    received: list[tuple[str, dict]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            body = json.loads(self.rfile.read(length).decode('utf-8'))
            received.append((self.path, body))
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, format, *args):
            return

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        env = os.environ.copy()
        env.update({
            'AIRDESK_PORT': str(port),
            'HTTP_PROXY': 'http://127.0.0.1:1',
            'HTTPS_PROXY': 'http://127.0.0.1:1',
            'ALL_PROXY': 'socks5://127.0.0.1:1',
            'http_proxy': 'http://127.0.0.1:1',
            'all_proxy': 'socks5://127.0.0.1:1',
            'NO_PROXY': '',
            'no_proxy': '',
        })
        payload = json.dumps({
            'hook_event_name': 'PreToolUse',
            'tool_name': 'Read',
            'session_id': 'mac-proxy-test',
        })
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / 'scripts' / 'claude_hook.py')],
            input=payload,
            text=True,
            capture_output=True,
            env=env,
            timeout=5,
            check=False,
        )
        assert proc.returncode == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert len(received) == 1
    path, event = received[0]
    assert path == '/api/ai-event'
    assert event['id'] == 'claude-hook:mac-proxy-test'
    assert event['provider'] == 'claude'
    assert event['status'] == 'working'
    assert event['summary'] == '调用 Read'


# ---------------------------------------------------------------------------
# 8. android-shell/build_apk.py: _find_keytool & _resolve_sdk_dir on macOS
# ---------------------------------------------------------------------------


def test_build_apk_find_keytool_and_sdk_dir_on_macos(monkeypatch, tmp_path):
    mod = _load_build_apk_module()
    monkeypatch.setattr(mod.sys, 'platform', 'darwin')

    # 1. Direct PATH lookup via shutil.which
    monkeypatch.setattr(mod.shutil, 'which', lambda name: '/opt/homebrew/opt/openjdk/bin/keytool' if name == 'keytool' else None)
    assert mod._find_keytool() == '/opt/homebrew/opt/openjdk/bin/keytool'

    # 2. Fallback via `java -XshowSettings:properties -version` -> bin/keytool (NOT keytool.exe)
    jdk_home = tmp_path / 'jdk-21.jdk' / 'Contents' / 'Home'
    keytool = jdk_home / 'bin' / 'keytool'
    keytool.parent.mkdir(parents=True)
    keytool.write_text('#!/bin/sh\n', encoding='utf-8')

    monkeypatch.setattr(mod.shutil, 'which', lambda name: None)
    monkeypatch.setattr(
        mod.subprocess,
        'run',
        lambda cmd, **kw: SimpleNamespace(
            returncode=0,
            stdout='',
            stderr=f'Property settings:\n    java.home = {jdk_home}\n    os.name = Mac OS X\n',
        ),
    )
    assert mod._find_keytool() == str(keytool)

    # 3. _resolve_sdk_dir discovers ~/Library/Android/sdk when ANDROID_HOME unset
    fake_home = tmp_path / 'home'
    mac_sdk = fake_home / 'Library' / 'Android' / 'sdk'
    mac_sdk.mkdir(parents=True)
    monkeypatch.delenv('ANDROID_HOME', raising=False)
    monkeypatch.delenv('ANDROID_SDK_ROOT', raising=False)
    monkeypatch.setattr(mod.Path, 'home', classmethod(lambda cls: fake_home))
    assert mod._resolve_sdk_dir() == mac_sdk
