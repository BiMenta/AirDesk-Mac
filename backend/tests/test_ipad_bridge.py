from __future__ import annotations

import asyncio
import json
import os
import plistlib
import socket
import stat
import struct
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest
from fastapi.testclient import TestClient

from backend import awdl_manager, ios_usb_manager
from backend import main as backend_main
from backend.awdl_manager import AwdlBridgeManager, build_awdl_bridge, locate_awdl_bridge
from backend.ios_usb_manager import (
    FRAME_CLOSE,
    FRAME_DATA,
    FRAME_HELLO,
    FRAME_OPEN,
    FRAME_OPEN_ERR,
    FRAME_PING,
    FRAME_PONG,
    IPAD_USB_MUX_PORT,
    MUX_HEADER_STRUCT,
    MUX_MAX_PAYLOAD,
    USBMUXD_HEADER_STRUCT,
    USBMUXD_MSG_PLIST,
    USBMUXD_PROTOCOL_PLIST,
    USBMUXD_RESULT_BADDEV,
    USBMUXD_RESULT_CONNREFUSED,
    USBMUXD_RESULT_OK,
    IosUsbManager,
    MuxProtocolError,
    MuxSessionServer,
    UsbmuxdProtocolError,
    build_connect_request,
    build_listen_request,
    encode_mux_frame,
    pack_usbmuxd_packet,
    read_mux_frame,
    read_usbmuxd_packet,
)
from backend.main import AirDesk, create_app, discover_lan_info
from backend.schemas import ConnectionMeta
from backend.collectors.lyrics_provider import LyricsProvider


def _make_stream_reader(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


async def _open_tcp_pair() -> tuple[
    tuple[asyncio.StreamReader, asyncio.StreamWriter],
    tuple[asyncio.StreamReader, asyncio.StreamWriter],
    asyncio.AbstractServer,
]:
    """Create a cross-platform (macOS + Windows) connected asyncio loopback stream pair."""
    accepted: asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = (
        asyncio.get_running_loop().create_future()
    )

    async def on_accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not accepted.done():
            accepted.set_result((reader, writer))

    server = await asyncio.start_server(on_accept, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    client_pair = await asyncio.open_connection('127.0.0.1', port)
    server_pair = await asyncio.wait_for(accepted, timeout=3.0)
    return client_pair, server_pair, server


def _pick_unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


async def _wait_until(predicate, *, timeout: float = 3.0, interval: float = 0.02) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    assert predicate(), f'Condition not met within {timeout}s'


# ---------------------------------------------------------------------------
# 1. ios_usb_manager: usbmuxd v1 plist protocol & 9-byte binary mux codec
# ---------------------------------------------------------------------------


def test_usbmuxd_v1_header_and_plist_encoding():
    listen_req = build_listen_request()
    assert listen_req['MessageType'] == 'Listen'
    assert listen_req['BundleID'] == 'com.airdesk.companion'
    assert listen_req['kLibUSBMuxVersion'] == 3

    connect_req = build_connect_request(device_id=42, port=IPAD_USB_MUX_PORT)
    assert connect_req['MessageType'] == 'Connect'
    assert connect_req['DeviceID'] == 42
    assert connect_req['PortNumber'] == socket.htons(18725)
    assert IPAD_USB_MUX_PORT == 18725

    with pytest.raises(ValueError):
        build_connect_request(device_id=1, port=0)
    with pytest.raises(ValueError):
        build_connect_request(device_id=1, port=70000)

    raw = pack_usbmuxd_packet(connect_req, tag=99)
    total_len, version, msg_type, tag = USBMUXD_HEADER_STRUCT.unpack_from(raw, 0)
    assert total_len == len(raw)
    assert version == USBMUXD_PROTOCOL_PLIST == 1
    assert msg_type == USBMUXD_MSG_PLIST == 8
    assert tag == 99

    parsed_body = plistlib.loads(raw[16:])
    assert parsed_body == connect_req

    async def roundtrip():
        reader = _make_stream_reader(raw)
        first = await read_usbmuxd_packet(reader)
        eof = await read_usbmuxd_packet(reader)
        return first, eof

    first, eof = asyncio.run(roundtrip())
    assert first == (99, connect_req)
    assert eof is None


def test_usbmuxd_packet_validation_errors():
    async def run():
        # Truncated header
        with pytest.raises(UsbmuxdProtocolError):
            await read_usbmuxd_packet(_make_stream_reader(b'\x01\x02\x03'))

        # Invalid length (< 16)
        bad_len = USBMUXD_HEADER_STRUCT.pack(8, 1, 8, 1)
        with pytest.raises(UsbmuxdProtocolError):
            await read_usbmuxd_packet(_make_stream_reader(bad_len))

        # Unexpected message type
        bad_msg = USBMUXD_HEADER_STRUCT.pack(16, 1, 2, 1)
        with pytest.raises(UsbmuxdProtocolError):
            await read_usbmuxd_packet(_make_stream_reader(bad_msg))

        # Truncated body
        trunc_body = USBMUXD_HEADER_STRUCT.pack(32, 1, 8, 1) + b'<plist>'
        with pytest.raises(UsbmuxdProtocolError):
            await read_usbmuxd_packet(_make_stream_reader(trunc_body))

        # Invalid XML plist body
        bad_xml = b'not-xml'
        bad_xml_pkt = USBMUXD_HEADER_STRUCT.pack(16 + len(bad_xml), 1, 8, 1) + bad_xml
        with pytest.raises(UsbmuxdProtocolError):
            await read_usbmuxd_packet(_make_stream_reader(bad_xml_pkt))

        # Non-dict plist
        arr_body = plistlib.dumps(['a', 'b'], fmt=plistlib.FMT_XML)
        arr_pkt = USBMUXD_HEADER_STRUCT.pack(16 + len(arr_body), 1, 8, 1) + arr_body
        with pytest.raises(UsbmuxdProtocolError):
            await read_usbmuxd_packet(_make_stream_reader(arr_pkt))

    asyncio.run(run())


def test_binary_mux_codec_all_frames_and_max_payload_guard():
    assert MUX_HEADER_STRUCT.size == 9
    assert MUX_MAX_PAYLOAD == 1_048_576

    frames_to_check = [
        (FRAME_OPEN, 1, b''),
        (FRAME_DATA, 0x01020304, b'hello-airdesk'),
        (FRAME_CLOSE, 7, b''),
        (FRAME_PING, 0, b'\x00\x00\x00\x00\x00\x00\x00\x01'),
        (FRAME_PONG, 0, b'\x00\x00\x00\x00\x00\x00\x00\x01'),
        (FRAME_OPEN_ERR, 9, b'connect_failed'),
        (FRAME_HELLO, 0, b'{"role":"mac","v":1}'),
    ]

    wire = b''.join(encode_mux_frame(ft, sid, payload) for ft, sid, payload in frames_to_check)

    # Verify Big-Endian 9-byte layout explicitly for FRAME_DATA
    sample = encode_mux_frame(FRAME_DATA, 0x01020304, b'ABCD')
    assert sample[:9] == b'\x02\x01\x02\x03\x04\x00\x00\x00\x04'
    assert sample[9:] == b'ABCD'

    # Exact 1 MiB limit succeeds; 1 MiB + 1 byte rejected on encode and decode
    max_frame = encode_mux_frame(FRAME_DATA, 5, b'x' * MUX_MAX_PAYLOAD)
    assert len(max_frame) == 9 + MUX_MAX_PAYLOAD
    with pytest.raises(ValueError, match='exceeds limit'):
        encode_mux_frame(FRAME_DATA, 5, b'x' * (MUX_MAX_PAYLOAD + 1))

    async def decode_all():
        reader = _make_stream_reader(wire)
        decoded = []
        while (item := await read_mux_frame(reader)) is not None:
            decoded.append(item)
        assert decoded == frames_to_check

        # Decode rejects > 1_048_576 immediately from header
        oversized_header = MUX_HEADER_STRUCT.pack(FRAME_DATA, 1, MUX_MAX_PAYLOAD + 1)
        with pytest.raises(MuxProtocolError, match='too large'):
            await read_mux_frame(_make_stream_reader(oversized_header))

        # Truncated header
        with pytest.raises(MuxProtocolError, match='Truncated mux frame header'):
            await read_mux_frame(_make_stream_reader(b'\x02\x00\x00'))

        # Truncated payload
        trunc_payload = MUX_HEADER_STRUCT.pack(FRAME_DATA, 1, 10) + b'1234'
        with pytest.raises(MuxProtocolError, match='Truncated mux frame payload'):
            await read_mux_frame(_make_stream_reader(trunc_payload))

    asyncio.run(decode_all())


# ---------------------------------------------------------------------------
# 2. ios_usb_manager: MuxSessionServer concurrent streams, HELLO, PING, OPEN_ERR
# ---------------------------------------------------------------------------


def test_mux_session_server_hello_ping_concurrent_streams_and_large_payload():
    async def run():
        # Upstream loopback echo server (prepends b'ECHO:' to each message and echoes until EOF)
        upstream_conns = 0

        async def upstream_echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal upstream_conns
            upstream_conns += 1
            try:
                while True:
                    chunk = await reader.read(32768)
                    if not chunk:
                        break
                    writer.write(chunk)
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        upstream_srv = await asyncio.start_server(upstream_echo, '127.0.0.1', 0)
        target_port = upstream_srv.sockets[0].getsockname()[1]

        (c_reader, c_writer), (s_reader, s_writer), pair_srv = await _open_tcp_pair()
        stream_changes: list[int] = []
        mux_server = MuxSessionServer(
            s_reader,
            s_writer,
            target_port,
            on_stream_change=lambda: stream_changes.append(mux_server.active_streams),
        )
        server_task = asyncio.create_task(mux_server.run())

        try:
            # 1. Server immediately emits HELLO on stream 0
            hello = await asyncio.wait_for(read_mux_frame(c_reader), timeout=3.0)
            assert hello is not None
            ft, sid, payload = hello
            assert ft == FRAME_HELLO and sid == 0
            assert json.loads(payload.decode('utf-8')) == {'role': 'mac', 'v': 1, 'port': target_port}

            # Peer sends HELLO and PING
            c_writer.write(encode_mux_frame(FRAME_HELLO, 0, b'{"role":"ipad","v":1}'))
            ping_nonce = b'airdesk-ping-42'
            c_writer.write(encode_mux_frame(FRAME_PING, 0, ping_nonce))
            await c_writer.drain()

            pong = await asyncio.wait_for(read_mux_frame(c_reader), timeout=3.0)
            assert pong == (FRAME_PONG, 0, ping_nonce)
            assert mux_server.peer_hello == {'role': 'ipad', 'v': 1}

            # Server-initiated PING + peer PONG updates last_pong_at
            assert await mux_server.send_ping(b'srv-ping') is True
            srv_ping = await asyncio.wait_for(read_mux_frame(c_reader), timeout=3.0)
            assert srv_ping == (FRAME_PING, 0, b'srv-ping')
            c_writer.write(encode_mux_frame(FRAME_PONG, 0, b'srv-ping'))
            await c_writer.drain()
            await _wait_until(lambda: mux_server.last_pong_at > 0.0)

            # 2. Concurrent streams: stream 1 (short text) + stream 2 (150 KiB > 64 KiB chunking)
            payload_1 = b'stream-one-request'
            payload_2 = bytes((i % 251) for i in range(150_000))

            c_writer.write(encode_mux_frame(FRAME_OPEN, 1))
            c_writer.write(encode_mux_frame(FRAME_OPEN, 2))
            c_writer.write(encode_mux_frame(FRAME_DATA, 1, payload_1))
            for offset in range(0, len(payload_2), 30_000):
                c_writer.write(encode_mux_frame(FRAME_DATA, 2, payload_2[offset:offset + 30_000]))
            await c_writer.drain()

            received: dict[int, bytearray] = {1: bytearray(), 2: bytearray()}
            stream_2_chunks = 0
            while len(received[1]) < len(payload_1) or len(received[2]) < len(payload_2):
                frame = await asyncio.wait_for(read_mux_frame(c_reader), timeout=5.0)
                assert frame is not None
                ft, sid, data = frame
                assert ft == FRAME_DATA
                received[sid].extend(data)
                if sid == 2:
                    stream_2_chunks += 1

            assert bytes(received[1]) == payload_1
            assert bytes(received[2]) == payload_2
            assert stream_2_chunks >= 2  # Chunked by MUX_DATA_CHUNK_SIZE (65536)
            assert upstream_conns == 2
            assert mux_server.active_streams == 2

            # 3. Duplicate stream ID & stream ID 0 emit OPEN_ERR without killing session
            c_writer.write(encode_mux_frame(FRAME_OPEN, 0))
            c_writer.write(encode_mux_frame(FRAME_OPEN, 1))
            await c_writer.drain()

            err_frames = [
                await asyncio.wait_for(read_mux_frame(c_reader), timeout=3.0),
                await asyncio.wait_for(read_mux_frame(c_reader), timeout=3.0),
            ]
            assert (FRAME_OPEN_ERR, 0, b'invalid_stream_id') in err_frames
            assert (FRAME_OPEN_ERR, 1, b'duplicate_stream_id') in err_frames

            # 4. Close both streams cleanly
            c_writer.write(encode_mux_frame(FRAME_CLOSE, 1))
            c_writer.write(encode_mux_frame(FRAME_CLOSE, 2))
            await c_writer.drain()
            await _wait_until(lambda: mux_server.active_streams == 0)
            assert any(count >= 2 for count in stream_changes)
        finally:
            c_writer.close()
            await c_writer.wait_closed()
            await asyncio.wait_for(server_task, timeout=3.0)
            pair_srv.close()
            await pair_srv.wait_closed()
            upstream_srv.close()
            await upstream_srv.wait_closed()

    asyncio.run(run())


def test_mux_session_server_open_err_on_refused_port_and_max_streams():
    async def run():
        dead_port = _pick_unused_loopback_port()
        (c_reader, c_writer), (s_reader, s_writer), pair_srv = await _open_tcp_pair()
        mux_server = MuxSessionServer(s_reader, s_writer, dead_port, connect_timeout=1.5, max_streams=1)
        server_task = asyncio.create_task(mux_server.run())

        try:
            hello = await asyncio.wait_for(read_mux_frame(c_reader), timeout=3.0)
            assert hello is not None and hello[0] == FRAME_HELLO

            # Unreachable port -> OPEN_ERR, session remains healthy for PING
            c_writer.write(encode_mux_frame(FRAME_OPEN, 11))
            await c_writer.drain()
            err = await asyncio.wait_for(read_mux_frame(c_reader), timeout=3.0)
            assert err is not None
            assert err[0] == FRAME_OPEN_ERR
            assert err[1] == 11
            assert len(err[2]) > 0

            # Session still alive after OPEN_ERR
            c_writer.write(encode_mux_frame(FRAME_PING, 0, b'still-ok'))
            await c_writer.drain()
            pong = await asyncio.wait_for(read_mux_frame(c_reader), timeout=3.0)
            assert pong == (FRAME_PONG, 0, b'still-ok')
            assert mux_server.active_streams == 0
        finally:
            c_writer.close()
            await c_writer.wait_closed()
            await asyncio.wait_for(server_task, timeout=3.0)
            pair_srv.close()
            await pair_srv.wait_closed()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 3. ios_usb_manager: IosUsbManager with mock Unix socket + cross-platform no-op
# ---------------------------------------------------------------------------


def test_ios_usb_manager_safe_noop_on_non_darwin_and_missing_socket(monkeypatch, tmp_path):
    async def run():
        monkeypatch.setattr(ios_usb_manager.sys, 'platform', 'win32')
        mgr_default = IosUsbManager(target_port=18720)
        await mgr_default.start()
        assert mgr_default.available is False
        assert mgr_default.connected is False
        assert mgr_default.attached_devices == 0
        await mgr_default.stop()

        missing_sock = str(tmp_path / 'does_not_exist.sock')
        mgr_missing = IosUsbManager(target_port=18720, socket_path=missing_sock)
        await mgr_missing.start()
        assert mgr_missing.available is False
        assert mgr_missing.connected is False
        await mgr_missing.stop()

    asyncio.run(run())


@pytest.mark.skipif(
    not hasattr(asyncio, 'start_unix_server'),
    reason='Unix domain socket tests require POSIX asyncio.start_unix_server',
)
def test_ios_usb_manager_mock_usbmuxd_attached_filter_backoff_tunnel_and_detached():
    async def run():
        # Upstream HTTP-like loopback responder
        async def upstream_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            data = await reader.read(4096)
            if data:
                writer.write(b'USB_OK:' + data)
                await writer.drain()
            writer.close()
            await writer.wait_closed()

        upstream_srv = await asyncio.start_server(upstream_handler, '127.0.0.1', 0)
        target_port = upstream_srv.sockets[0].getsockname()[1]

        listen_writer_holder: dict[str, asyncio.StreamWriter] = {}
        connect_attempts: list[dict[str, Any]] = []
        tunnel_ready = asyncio.Event()
        tunnel_verified = asyncio.Event()
        tunnel_release = asyncio.Event()

        async def mock_usbmuxd(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                pkt = await read_usbmuxd_packet(reader)
                if pkt is None:
                    return
                tag, msg = pkt
                mtype = msg.get('MessageType')

                if mtype == 'Listen':
                    listen_writer_holder['writer'] = writer
                    writer.write(pack_usbmuxd_packet({'MessageType': 'Result', 'Number': USBMUXD_RESULT_OK}, tag=tag))
                    # 1) Non-USB device (Network) must be ignored
                    writer.write(
                        pack_usbmuxd_packet(
                            {
                                'MessageType': 'Attached',
                                'DeviceID': 10,
                                'Properties': {
                                    'DeviceID': 10,
                                    'ConnectionType': 'Network',
                                    'SerialNumber': 'WIFI-IPAD-IGNORED',
                                },
                            },
                            tag=0,
                        )
                    )
                    # 2) Valid USB iPad device
                    writer.write(
                        pack_usbmuxd_packet(
                            {
                                'MessageType': 'Attached',
                                'DeviceID': 77,
                                'Properties': {
                                    'DeviceID': 77,
                                    'ConnectionType': 'USB',
                                    'SerialNumber': 'IPAD-PRO-USB-001',
                                },
                            },
                            tag=0,
                        )
                    )
                    await writer.drain()
                    # Hold listen stream open until client closes
                    while await reader.read(1024):
                        pass
                    return

                if mtype == 'Connect':
                    connect_attempts.append(msg)
                    assert msg['DeviceID'] == 77
                    assert msg['PortNumber'] == socket.htons(IPAD_USB_MUX_PORT)
                    # First attempt simulates iPad app not open yet (CONNREFUSED = 3)
                    if len(connect_attempts) == 1:
                        writer.write(
                            pack_usbmuxd_packet(
                                {'MessageType': 'Result', 'Number': USBMUXD_RESULT_CONNREFUSED},
                                tag=tag,
                            )
                        )
                        await writer.drain()
                        return

                    # Second attempt succeeds and upgrades raw socket into binary mux tunnel
                    writer.write(pack_usbmuxd_packet({'MessageType': 'Result', 'Number': USBMUXD_RESULT_OK}, tag=tag))
                    await writer.drain()

                    # Verify Mac sends HELLO immediately
                    hello = await asyncio.wait_for(read_mux_frame(reader), timeout=3.0)
                    assert hello is not None and hello[0] == FRAME_HELLO
                    assert json.loads(hello[2].decode('utf-8'))['role'] == 'mac'
                    tunnel_ready.set()

                    # Send OPEN + DATA and verify roundtrip to target_port
                    writer.write(encode_mux_frame(FRAME_OPEN, 1))
                    writer.write(encode_mux_frame(FRAME_DATA, 1, b'ping-over-usbmuxd'))
                    await writer.drain()

                    resp = await asyncio.wait_for(read_mux_frame(reader), timeout=3.0)
                    assert resp == (FRAME_DATA, 1, b'USB_OK:ping-over-usbmuxd')
                    tunnel_verified.set()
                    await asyncio.wait_for(tunnel_release.wait(), timeout=5.0)
            finally:
                writer.close()
                await writer.wait_closed()

        # Use short path under /tmp to stay well below macOS 104-byte sun_path limit
        with tempfile.TemporaryDirectory(prefix='ad_mux_') as tmp_dir:
            sock_path = os.path.join(tmp_dir, 'usbmuxd.sock')
            usbmux_srv = await asyncio.start_unix_server(mock_usbmuxd, path=sock_path)
            state_changes = 0

            def on_change() -> None:
                nonlocal state_changes
                state_changes += 1

            mgr = IosUsbManager(
                target_port=target_port,
                socket_path=sock_path,
                retry_interval=0.1,
                on_state_change=on_change,
            )
            try:
                await mgr.start()
                assert mgr.available is True

                await asyncio.wait_for(tunnel_verified.wait(), timeout=5.0)
                assert len(connect_attempts) == 2  # Retried after CONNREFUSED
                assert mgr.attached_devices == 1  # Network device filtered out
                assert mgr.connected is True
                assert mgr.active_serial == 'IPAD-PRO-USB-001'
                assert state_changes >= 2

                # Emit Detached event and verify clean teardown
                lw = listen_writer_holder['writer']
                lw.write(pack_usbmuxd_packet({'MessageType': 'Detached', 'DeviceID': 77}, tag=0))
                await lw.drain()
                tunnel_release.set()

                await _wait_until(lambda: not mgr.connected and mgr.attached_devices == 0)
                assert mgr.active_serial == ''
                assert mgr.active_streams == 0
            finally:
                tunnel_release.set()
                await mgr.stop()
                assert mgr.available is False
                assert mgr.connected is False
                usbmux_srv.close()
                await usbmux_srv.wait_closed()
                upstream_srv.close()
                await upstream_srv.wait_closed()

    asyncio.run(run())


@pytest.mark.skipif(
    not hasattr(asyncio, 'start_unix_server'),
    reason='Unix domain socket tests require POSIX asyncio.start_unix_server',
)
def test_ios_usb_manager_baddev_stops_retrying():
    async def run():
        dial_count = 0

        async def mock_usbmuxd(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal dial_count
            try:
                pkt = await read_usbmuxd_packet(reader)
                if pkt is None:
                    return
                tag, msg = pkt
                if msg.get('MessageType') == 'Listen':
                    writer.write(pack_usbmuxd_packet({'MessageType': 'Result', 'Number': USBMUXD_RESULT_OK}, tag=tag))
                    writer.write(
                        pack_usbmuxd_packet(
                            {
                                'MessageType': 'Attached',
                                'DeviceID': 9,
                                'Properties': {'DeviceID': 9, 'ConnectionType': 'USB', 'SerialNumber': 'GONE-1'},
                            },
                            tag=0,
                        )
                    )
                    await writer.drain()
                    while await reader.read(1024):
                        pass
                elif msg.get('MessageType') == 'Connect':
                    dial_count += 1
                    writer.write(pack_usbmuxd_packet({'MessageType': 'Result', 'Number': USBMUXD_RESULT_BADDEV}, tag=tag))
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        with tempfile.TemporaryDirectory(prefix='ad_mux_bad_') as tmp_dir:
            sock_path = os.path.join(tmp_dir, 'usbmuxd.sock')
            srv = await asyncio.start_unix_server(mock_usbmuxd, path=sock_path)
            mgr = IosUsbManager(target_port=18720, socket_path=sock_path, retry_interval=0.1)
            try:
                await mgr.start()
                await _wait_until(lambda: dial_count >= 1)
                await asyncio.sleep(0.25)
                assert dial_count == 1
                assert mgr.connected is False
            finally:
                await mgr.stop()
                srv.close()
                await srv.wait_closed()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 4. awdl_manager: binary lookup, event parsing, graceful stop, non-darwin no-op
# ---------------------------------------------------------------------------


def test_awdl_locate_binary_precedence_and_env_override(monkeypatch, tmp_path):
    monkeypatch.delenv('AIRDESK_AWDL_BRIDGE_BIN', raising=False)
    assert locate_awdl_bridge(tmp_path) is None

    def make_exec(rel: str) -> Path:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
        if sys.platform != 'win32':
            p.chmod(p.stat().st_mode | stat.S_IXUSR)
        return p

    tools_bin = make_exec('backend/tools/airdesk-awdl-bridge')
    assert locate_awdl_bridge(tmp_path) == tools_bin.resolve()

    debug_bin = make_exec('backend/native/macos/AirDeskBridge/.build/debug/airdesk-awdl-bridge')
    assert locate_awdl_bridge(tmp_path) == debug_bin.resolve()

    release_bin = make_exec('backend/native/macos/AirDeskBridge/.build/release/airdesk-awdl-bridge')
    assert locate_awdl_bridge(tmp_path) == release_bin.resolve()

    override_bin = make_exec('custom/airdesk-awdl-bridge')
    monkeypatch.setenv('AIRDESK_AWDL_BRIDGE_BIN', str(override_bin))
    assert locate_awdl_bridge(tmp_path) == override_bin.resolve()


def test_awdl_manager_event_parsing_and_callbacks():
    changes: list[tuple[bool, int, str, int]] = []
    mgr = AwdlBridgeManager(
        target_port=18720,
        service_name='FallbackMac',
        on_state_change=lambda: changes.append((mgr.ready, mgr.listen_port, mgr.service_name, mgr.connected_peers)),
    )
    mgr._requested_name = 'FallbackMac'

    # Ignore blank / non-JSON / non-dict / unknown events
    assert mgr.handle_event_line('   ') is False
    assert mgr.handle_event_line('not json') is False
    assert mgr.handle_event_line('[1, 2, 3]') is False
    assert mgr.handle_event_line('{"event":"unknown_xyz"}') is False
    assert changes == []

    # listening event
    assert mgr.handle_event_line('{"event":"listening","port":51234,"name":"BiMac","service":"_airdesk._tcp"}') is True
    assert mgr.ready is True
    assert mgr.listen_port == 51234
    assert mgr.service_name == 'BiMac'
    assert mgr.connected_peers == 0

    # peer_connected with explicit count and incremental fallback
    assert mgr.handle_event_line('{"event":"peer_connected","count":1}') is True
    assert mgr.connected_peers == 1
    assert mgr.handle_event_line('{"event":"peer_connected"}') is True
    assert mgr.connected_peers == 2

    # peer_disconnected clamping to >= 0
    assert mgr.handle_event_line('{"event":"peer_disconnected","count":1}') is True
    assert mgr.connected_peers == 1
    assert mgr.handle_event_line('{"event":"peer_disconnected","count":-5}') is True
    assert mgr.connected_peers == 0

    # stopped resets ready, listen_port, connected_peers
    assert mgr.handle_event_line('{"event":"stopped"}') is True
    assert mgr.ready is False
    assert mgr.listen_port == 0
    assert mgr.connected_peers == 0
    assert len(changes) == 6


def test_awdl_manager_non_darwin_safe_noop(monkeypatch, tmp_path):
    monkeypatch.setattr(awdl_manager.sys, 'platform', 'win32')

    async def run():
        assert await build_awdl_bridge(tmp_path) is None
        mgr = AwdlBridgeManager(target_port=18720, root=tmp_path)
        await mgr.start()
        assert mgr.ready is False
        assert mgr.binary_path is None
        await mgr.stop()

    asyncio.run(run())


def test_awdl_manager_mocked_subprocess_lifecycle_and_graceful_stop(monkeypatch, tmp_path):
    """Cross-platform test of AwdlBridgeManager subprocess spawning, event reading, and graceful stop."""
    pin_file = tmp_path / 'lan_pin.txt'
    pin_file.write_text('4829', encoding='utf-8')
    fake_bin = tmp_path / 'airdesk-awdl-bridge'
    fake_bin.write_text('stub', encoding='utf-8')

    spawned_cmds: list[list[str]] = []
    terminated = False

    class FakeProc:
        def __init__(self) -> None:
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.returncode: int | None = None
            self._done = asyncio.Event()
            self.stdout.feed_data(
                b'{"event":"listening","port":54321,"name":"MockMac","service":"_airdesk._tcp"}\n'
                b'{"event":"peer_connected","count":1}\n'
            )

        def terminate(self) -> None:
            nonlocal terminated
            terminated = True
            self.stdout.feed_data(b'{"event":"stopped"}\n')
            self.stdout.feed_eof()
            self.stderr.feed_eof()
            self.returncode = 0
            self._done.set()

        def kill(self) -> None:
            self.terminate()

        async def wait(self) -> int:
            await self._done.wait()
            return self.returncode if self.returncode is not None else 0

    async def fake_spawn(*cmd, **kwargs):
        spawned_cmds.append([str(c) for c in cmd])
        return FakeProc()

    monkeypatch.delenv('AIRDESK_LAN_PIN', raising=False)
    monkeypatch.setattr(awdl_manager.asyncio, 'create_subprocess_exec', fake_spawn)

    async def run():
        mgr = AwdlBridgeManager(
            target_port=18731,
            pin_path=pin_file,
            service_name='MockMac',
            binary_path=fake_bin,
        )
        await mgr.start(ready_timeout=2.0)
        assert mgr.ready is True
        assert mgr.listen_port == 54321
        assert mgr.service_name == 'MockMac'
        await _wait_until(lambda: mgr.connected_peers == 1)

        assert len(spawned_cmds) == 1
        assert spawned_cmds[0] == [
            str(fake_bin),
            '--target-port',
            '18731',
            '--pin-file',
            str(pin_file),
            '--name',
            'MockMac',
        ]

        await mgr.stop()
        assert terminated is True
        assert mgr.ready is False
        assert mgr.listen_port == 0
        assert mgr.connected_peers == 0

    asyncio.run(run())


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX executable script + SIGTERM subprocess test')
def test_awdl_manager_real_posix_subprocess_and_pin_env_temp_cleanup(monkeypatch, tmp_path):
    """Spawns a real child process, verifies SIGTERM graceful shutdown and temp PIN file cleanup."""
    script = tmp_path / 'fake-awdl-bridge'
    script.write_text(
        f'#!{sys.executable}\n'
        'import json, signal, sys, time\n'
        'from pathlib import Path\n'
        'args = sys.argv[1:]\n'
        'pin_file = Path(args[args.index("--pin-file") + 1])\n'
        'pin = pin_file.read_text(encoding="utf-8").strip()\n'
        'name = args[args.index("--name") + 1]\n'
        'assert pin == "7391", f"unexpected pin: {pin}"\n'
        'running = True\n'
        'def on_term(signum, frame):\n'
        '    global running\n'
        '    running = False\n'
        'signal.signal(signal.SIGTERM, on_term)\n'
        'print(json.dumps({"event": "listening", "port": 59991, "name": name}), flush=True)\n'
        'print(json.dumps({"event": "peer_connected", "count": 1}), flush=True)\n'
        'while running:\n'
        '    time.sleep(0.02)\n'
        'print(json.dumps({"event": "stopped"}), flush=True)\n',
        encoding='utf-8',
    )
    script.chmod(0o755)
    pin_dir = tmp_path / 'cache'
    monkeypatch.setenv('AIRDESK_LAN_PIN', '7391')

    async def run():
        mgr = AwdlBridgeManager(
            target_port=18731,
            pin_path=pin_dir / 'lan_pin.txt',
            service_name='PosixTestMac',
            binary_path=script,
        )
        await mgr.start(ready_timeout=3.0)
        assert mgr.ready is True
        assert mgr.listen_port == 59991
        assert mgr.service_name == 'PosixTestMac'
        await _wait_until(lambda: mgr.connected_peers == 1)

        temp_pin = mgr._temp_pin_file
        assert temp_pin is not None and temp_pin.is_file()

        await mgr.stop()
        assert mgr.ready is False
        assert mgr.connected_peers == 0
        assert not temp_pin.exists()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 5. main.py & schemas.py: bridge100, /api/lan-info, /pair, ConnectionMeta
# ---------------------------------------------------------------------------


def _fake_addr(ip: str, family=socket.AF_INET):
    return SimpleNamespace(family=family, address=ip)


def test_discover_lan_info_bridge100_separated_from_lan_urls(monkeypatch):
    monkeypatch.setattr(backend_main.sys, 'platform', 'darwin')
    monkeypatch.setattr(backend_main, 'get_or_create_lan_pin', lambda: '4829')
    monkeypatch.setattr(backend_main, '_discover_bonjour_hostname', lambda: 'BiMacBookAir')

    fake_addrs = {
        'lo0': [_fake_addr('127.0.0.1')],
        'utun4': [_fake_addr('198.18.0.1')],
        'awdl0': [_fake_addr('169.254.12.34')],
        'bridge0': [_fake_addr('10.99.0.1')],  # Thunderbolt/generic bridge0 must NOT appear
        'bridge100': [_fake_addr('192.168.2.1')],  # iPad USB Internet Sharing bridge
        'bridge101': [_fake_addr('192.168.3.1')],
        'bridge102': [_fake_addr('192.168.4.1')],  # down interface must be skipped
        'en0': [_fake_addr('192.168.1.42')],
    }
    fake_stats = {
        name: SimpleNamespace(isup=(name != 'bridge102'))
        for name in fake_addrs
    }
    monkeypatch.setattr(psutil, 'net_if_addrs', lambda: fake_addrs)
    monkeypatch.setattr(psutil, 'net_if_stats', lambda: fake_stats)

    info = discover_lan_info(host='0.0.0.0', port=18720)
    assert info['lanEnabled'] is True
    assert info['lanUrls'] == ['http://192.168.1.42:18720']
    assert info['usbBridgeUrls'] == ['http://192.168.2.1:18720', 'http://192.168.3.1:18720']
    assert 'http://192.168.2.1:18720' not in info['lanUrls']
    assert 'http://10.99.0.1:18720' not in info['lanUrls']
    assert 'http://10.99.0.1:18720' not in info['usbBridgeUrls']
    assert info['bonjourUrl'] == 'http://BiMacBookAir.local:18720'
    assert info['recommendedUrl'] == 'http://BiMacBookAir.local:18720'

    # On non-darwin platforms, bridge100 helper safely returns []
    monkeypatch.setattr(backend_main.sys, 'platform', 'win32')
    win_info = discover_lan_info(host='0.0.0.0', port=18720)
    assert win_info['usbBridgeUrls'] == []


def test_connection_meta_ipad_transport_schema_and_usb_precedence():
    # Backward-compatible defaults
    default_meta = ConnectionMeta(server_time_ms=1000)
    dumped_default = default_meta.model_dump(by_alias=True)
    assert dumped_default['ipadConnected'] is False
    assert dumped_default['ipadTransport'] == ''
    assert dumped_default['awdlReady'] is False
    assert dumped_default['awdlServiceName'] == ''

    # AirDesk.ipad_transport_status() prefers "usb" over "awdl" when both are active
    desk = AirDesk(port=18720, lyrics=LyricsProvider(None))

    # Standby
    assert desk.ipad_transport_status() == (False, '', False, '')

    # AWDL ready, 0 peers
    desk.awdl.ready = True
    desk.awdl.service_name = 'BiMac'
    assert desk.ipad_transport_status() == (False, '', True, 'BiMac')

    # AWDL connected (1 peer)
    desk.awdl.connected_peers = 1
    assert desk.ipad_transport_status() == (True, 'awdl', True, 'BiMac')
    snap_awdl = desk.snapshot().model_dump(by_alias=True)['meta']
    assert snap_awdl['ipadConnected'] is True
    assert snap_awdl['ipadTransport'] == 'awdl'
    assert snap_awdl['awdlReady'] is True
    assert snap_awdl['awdlServiceName'] == 'BiMac'

    # USB also active -> MUST prefer "usb" over "awdl"
    desk.ios_usb._active_sessions[1] = ('IPAD-SERIAL-1', object())  # type: ignore[assignment]
    assert desk.ipad_transport_status() == (True, 'usb', True, 'BiMac')
    snap_usb = desk.snapshot().model_dump(by_alias=True)['meta']
    assert snap_usb['ipadConnected'] is True
    assert snap_usb['ipadTransport'] == 'usb'
    assert snap_usb['awdlReady'] is True
    assert snap_usb['awdlServiceName'] == 'BiMac'


def test_api_lan_info_and_pair_page_native_awdl_usb_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv('AIRDESK_DISABLE_NATIVE_BRIDGE', '1')
    monkeypatch.setattr(backend_main, 'discover_lan_info', lambda host=None, port=18720: {
        'host': host or '127.0.0.1',
        'port': port,
        'lanEnabled': host == '0.0.0.0',
        'pin': '4829',
        'bonjourUrl': 'http://BiMac.local:18720',
        'lanUrls': ['http://192.168.1.42:18720'],
        'usbBridgeUrls': ['http://192.168.2.1:18720'],
        'recommendedUrl': 'http://BiMac.local:18720',
    })

    app = create_app(port=18720, dist=tmp_path, host='127.0.0.1')
    with TestClient(app) as client:
        state: AirDesk = app.state.airdesk
        # 1. Stealth mode + AWDL ready
        state.awdl.ready = True
        state.awdl.service_name = 'BiMac-AWDL'
        state.awdl.connected_peers = 0

        res = client.get('/api/lan-info')
        assert res.status_code == 200
        body = res.json()
        assert body['lanEnabled'] is False
        assert body['awdlReady'] is True
        assert body['awdlServiceName'] == 'BiMac-AWDL'
        assert body['ipadConnected'] is False
        assert body['ipadTransport'] == ''
        assert body['usbBridgeUrls'] == ['http://192.168.2.1:18720']

        pair_res = client.get('/pair')
        assert pair_res.status_code == 200
        assert 'AirDesk iPad 原生壳' in pair_res.text
        assert 'BiMac-AWDL' in pair_res.text
        assert '校园网隐身' in pair_res.text
        assert '192.168.2.1' in pair_res.text
        assert 'iPad USB 共享网桥' in pair_res.text

        # 2. AWDL peer connected
        state.awdl.connected_peers = 1
        res_awdl = client.get('/api/lan-info').json()
        assert res_awdl['ipadConnected'] is True
        assert res_awdl['ipadTransport'] == 'awdl'
        pair_awdl = client.get('/pair').text
        assert '隔空直连 AWDL' in pair_awdl

        # 3. USB connected overrides AWDL
        state.ios_usb._active_sessions[5] = ('IPAD-USB', object())  # type: ignore[assignment]
        res_usb = client.get('/api/lan-info').json()
        assert res_usb['ipadConnected'] is True
        assert res_usb['ipadTransport'] == 'usb'
        pair_usb = client.get('/pair').text
        assert 'USB 直连' in pair_usb


# ---------------------------------------------------------------------------
# 6. tray_macos.py: format_menubar_status across all transport & stealth states
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == 'win32', reason='tray_macos uses POSIX fcntl')
def test_tray_macos_format_menubar_status_all_states():
    from scripts.tray_macos import format_menubar_status

    # 1. iPad USB direct connected (highest priority)
    meta_usb = ConnectionMeta(
        server_time_ms=1,
        ipad_connected=True,
        ipad_transport='usb',
        awdl_ready=True,
        awdl_service_name='BiMac',
    )
    assert format_menubar_status(meta_usb, clients=1, lan_mode=True, lan_pin='4829') == 'iPad 已连接 (USB 直连)'
    assert format_menubar_status(meta_usb, clients=0, lan_mode=False, lan_pin='4829') == 'iPad 已连接 (USB 直连)'

    # 2. iPad AWDL connected
    meta_awdl = ConnectionMeta(
        server_time_ms=1,
        ipad_connected=True,
        ipad_transport='awdl',
        awdl_ready=True,
        awdl_service_name='BiMac',
    )
    assert format_menubar_status(meta_awdl, clients=1, lan_mode=False, lan_pin='4829') == 'iPad 已连接 (隔空直连 AWDL)'

    # 3. AWDL ready + PIN (LAN mode, 0 clients and >0 clients)
    meta_ready = ConnectionMeta(server_time_ms=1, awdl_ready=True, awdl_service_name='BiMac')
    assert (
        format_menubar_status(meta_ready, clients=0, lan_mode=True, lan_pin='4829')
        == '隔空直连 AWDL + USB 就绪 · PIN 4829'
    )
    assert (
        format_menubar_status(meta_ready, clients=2, lan_mode=True, lan_pin='4829')
        == 'iPad/局域网已连接 (2) · AWDL + USB 就绪 · PIN 4829'
    )

    # 4. Campus stealth mode (127.0.0.1 -> lan_mode=False)
    stealth_ready_idle = format_menubar_status(meta_ready, clients=0, lan_mode=False, lan_pin='4829')
    assert '校园网隐身' in stealth_ready_idle
    assert 'AWDL + USB 就绪' in stealth_ready_idle
    assert 'PIN 4829' in stealth_ready_idle

    stealth_ready_active = format_menubar_status(meta_ready, clients=1, lan_mode=False, lan_pin='4829')
    assert '校园网隐身' in stealth_ready_active
    assert '已连接 (1)' in stealth_ready_active
    assert 'PIN 4829' in stealth_ready_active

    # 5. Campus stealth without AWDL (USB standby only)
    meta_standby = ConnectionMeta(server_time_ms=1, awdl_ready=False)
    stealth_usb_only = format_menubar_status(meta_standby, clients=0, lan_mode=False, lan_pin='4829')
    assert '校园网隐身' in stealth_usb_only
    assert 'USB 待命' in stealth_usb_only
    assert 'PIN 4829' in stealth_usb_only

    # 6. Android USB + eco suffix appends cleanly
    meta_android = ConnectionMeta(
        server_time_ms=1,
        ipad_connected=True,
        ipad_transport='usb',
        usb_connected=True,
        device_model='MatePad',
        tablet_eco_applied=True,
    )
    assert (
        format_menubar_status(meta_android, clients=1, lan_mode=False, lan_pin='4829')
        == 'iPad 已连接 (USB 直连) · Android USB (MatePad) · 省电中'
    )
