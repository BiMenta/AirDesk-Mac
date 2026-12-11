from __future__ import annotations

import asyncio
import json
import logging
import os
import plistlib
import socket
import struct
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

LOG = logging.getLogger(__name__)

# Apple usbmuxd v1 plist protocol constants
USBMUXD_SOCKET_PATH = '/var/run/usbmuxd'
USBMUXD_PROTOCOL_PLIST = 1
USBMUXD_MSG_PLIST = 8
USBMUXD_HEADER_STRUCT = struct.Struct('<IIII')
USBMUXD_MAX_PACKET_SIZE = 4 * 1024 * 1024

USBMUXD_RESULT_OK = 0
USBMUXD_RESULT_BADCOMMAND = 1
USBMUXD_RESULT_BADDEV = 2
USBMUXD_RESULT_CONNREFUSED = 3

# Shared AirDesk binary mux protocol constants (byte-for-byte with Swift AirDeskBridge & AirDeskTunnelKit)
IPAD_USB_MUX_PORT = 18725
MUX_PROTOCOL_VERSION = 1
MUX_HEADER_STRUCT = struct.Struct('>BII')
MUX_MAX_PAYLOAD = 1_048_576
MUX_DATA_CHUNK_SIZE = 65_536

FRAME_OPEN = 0x01
FRAME_DATA = 0x02
FRAME_CLOSE = 0x03
FRAME_PING = 0x04
FRAME_PONG = 0x05
FRAME_OPEN_ERR = 0x06
FRAME_HELLO = 0x07

_CLIENT_INFO: dict[str, Any] = {
    'BundleID': 'com.airdesk.companion',
    'ClientVersionString': 'AirDesk-1.0',
    'ProgName': 'AirDesk',
    'kLibUSBMuxVersion': 3,
}


class UsbmuxdProtocolError(ValueError):
    """Raised when a malformed usbmuxd packet is received."""


class MuxProtocolError(ValueError):
    """Raised when a malformed binary mux frame is received."""


def pack_usbmuxd_packet(payload: dict[str, Any], tag: int = 1) -> bytes:
    """Encode a usbmuxd v1 XML plist packet with 16-byte little-endian header."""
    body = plistlib.dumps(payload, fmt=plistlib.FMT_XML)
    header = USBMUXD_HEADER_STRUCT.pack(
        16 + len(body),
        USBMUXD_PROTOCOL_PLIST,
        USBMUXD_MSG_PLIST,
        int(tag) & 0xFFFFFFFF,
    )
    return header + body


async def read_usbmuxd_packet(reader: asyncio.StreamReader) -> tuple[int, dict[str, Any]] | None:
    """Read and decode a single usbmuxd v1 XML plist packet. Returns None on clean EOF."""
    try:
        header = await reader.readexactly(16)
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
        raise UsbmuxdProtocolError('Truncated usbmuxd packet header') from exc

    length, version, msg_type, tag = USBMUXD_HEADER_STRUCT.unpack(header)
    if length < 16 or length > USBMUXD_MAX_PACKET_SIZE:
        raise UsbmuxdProtocolError(f'Invalid usbmuxd packet length: {length}')
    if msg_type != USBMUXD_MSG_PLIST:
        raise UsbmuxdProtocolError(
            f'Unexpected usbmuxd message type {msg_type} (protocol version={version})'
        )

    body_len = length - 16
    try:
        body = await reader.readexactly(body_len) if body_len else b''
    except asyncio.IncompleteReadError as exc:
        raise UsbmuxdProtocolError('Truncated usbmuxd packet body') from exc

    try:
        data = plistlib.loads(body)
    except Exception as exc:
        raise UsbmuxdProtocolError('Invalid usbmuxd XML plist payload') from exc

    if not isinstance(data, dict):
        raise UsbmuxdProtocolError('Expected dictionary plist from usbmuxd')
    return tag, data


def build_listen_request() -> dict[str, Any]:
    return {'MessageType': 'Listen', **_CLIENT_INFO}


def build_connect_request(device_id: int, port: int = IPAD_USB_MUX_PORT) -> dict[str, Any]:
    """Build Apple usbmuxd Connect plist with network-byte-order PortNumber."""
    if not 1 <= int(port) <= 65535:
        raise ValueError(f'Invalid TCP port: {port}')
    return {
        'MessageType': 'Connect',
        **_CLIENT_INFO,
        'DeviceID': int(device_id),
        'PortNumber': socket.htons(int(port)),
    }


def encode_mux_frame(frame_type: int, stream_id: int, payload: bytes = b'') -> bytes:
    """Encode a 9-byte Big-Endian binary mux frame + payload."""
    if not 0 <= frame_type <= 0xFF:
        raise ValueError(f'Invalid mux frame type: {frame_type}')
    if not 0 <= stream_id <= 0xFFFFFFFF:
        raise ValueError(f'Invalid mux stream id: {stream_id}')
    if len(payload) > MUX_MAX_PAYLOAD:
        raise ValueError(f'Mux payload exceeds limit ({len(payload)} > {MUX_MAX_PAYLOAD})')
    return MUX_HEADER_STRUCT.pack(frame_type, stream_id, len(payload)) + payload


async def read_mux_frame(reader: asyncio.StreamReader) -> tuple[int, int, bytes] | None:
    """Read a single binary mux frame. Returns None on clean EOF."""
    try:
        header = await reader.readexactly(MUX_HEADER_STRUCT.size)
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
        raise MuxProtocolError('Truncated mux frame header') from exc

    frame_type, stream_id, payload_len = MUX_HEADER_STRUCT.unpack(header)
    if payload_len > MUX_MAX_PAYLOAD:
        raise MuxProtocolError(f'Mux payload too large: {payload_len} > {MUX_MAX_PAYLOAD}')
    if payload_len == 0:
        return frame_type, stream_id, b''
    try:
        payload = await reader.readexactly(payload_len)
    except asyncio.IncompleteReadError as exc:
        raise MuxProtocolError('Truncated mux frame payload') from exc
    return frame_type, stream_id, payload


async def _safe_close_writer(writer: asyncio.StreamWriter | None, timeout: float = 1.0) -> None:
    if writer is None:
        return
    try:
        if not writer.is_closing():
            writer.close()
        await asyncio.wait_for(writer.wait_closed(), timeout=timeout)
    except (OSError, TimeoutError, asyncio.CancelledError, RuntimeError):
        pass


@dataclass
class _MuxStream:
    stream_id: int
    tx_queue: asyncio.Queue[bytes | None] = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    closed_event: asyncio.Event = field(default_factory=asyncio.Event)
    closed_by_peer: bool = False
    task: asyncio.Task[None] | None = None

    async def enqueue(self, payload: bytes) -> None:
        if self.closed_event.is_set() or self.closed_by_peer:
            return
        try:
            self.tx_queue.put_nowait(payload)
            return
        except asyncio.QueueFull:
            pass
        put_task = asyncio.create_task(self.tx_queue.put(payload))
        closed_task = asyncio.create_task(self.closed_event.wait())
        _, pending = await asyncio.wait(
            {put_task, closed_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    def close_from_peer(self) -> None:
        self.closed_by_peer = True
        try:
            self.tx_queue.put_nowait(None)
        except asyncio.QueueFull:
            self.closed_event.set()


class MuxSessionServer:
    """Async multiplexed tunnel server forwarding incoming iPad streams strictly to 127.0.0.1:<target_port>.

    Operates on any asyncio (StreamReader, StreamWriter) pair so it works identically over a live
    macOS usbmuxd tunnel and over plain TCP / socketpair connections in unit tests.
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        target_port: int,
        *,
        connect_timeout: float = 5.0,
        max_streams: int = 256,
        on_stream_change: Callable[[], None] | None = None,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self.target_port = int(target_port)
        self._connect_timeout = connect_timeout
        self._max_streams = max_streams
        self._on_stream_change = on_stream_change
        self._write_lock = asyncio.Lock()
        self._streams: dict[int, _MuxStream] = {}
        self._closed = False
        self.peer_hello: dict[str, Any] | None = None
        self.last_pong_at: float = 0.0

    @property
    def active_streams(self) -> int:
        return len(self._streams)

    def _notify_stream_change(self) -> None:
        if self._on_stream_change is not None:
            try:
                self._on_stream_change()
            except Exception:
                LOG.debug('MuxSessionServer stream callback error', exc_info=True)

    async def _send_frame(self, frame_type: int, stream_id: int, payload: bytes = b'') -> bool:
        if self._closed or self._writer.is_closing():
            return False
        frame = encode_mux_frame(frame_type, stream_id, payload)
        try:
            async with self._write_lock:
                if self._closed or self._writer.is_closing():
                    return False
                self._writer.write(frame)
                await self._writer.drain()
            return True
        except (OSError, ConnectionError, RuntimeError):
            return False

    async def send_ping(self, payload: bytes = b'') -> bool:
        return await self._send_frame(FRAME_PING, 0, payload)

    async def run(self) -> None:
        hello_payload = json.dumps(
            {'role': 'mac', 'v': MUX_PROTOCOL_VERSION, 'port': self.target_port},
            separators=(',', ':'),
        ).encode('utf-8')
        try:
            sent = await self._send_frame(FRAME_HELLO, 0, hello_payload)
            if not sent:
                return

            while not self._closed:
                frame = await read_mux_frame(self._reader)
                if frame is None:
                    break
                frame_type, stream_id, payload = frame

                if frame_type == FRAME_OPEN:
                    await self._handle_open(stream_id)
                elif frame_type == FRAME_DATA:
                    stream = self._streams.get(stream_id)
                    if stream is not None and payload:
                        await stream.enqueue(payload)
                elif frame_type == FRAME_CLOSE:
                    stream = self._streams.get(stream_id)
                    if stream is not None:
                        stream.close_from_peer()
                elif frame_type == FRAME_PING:
                    if not await self._send_frame(FRAME_PONG, stream_id, payload):
                        break
                elif frame_type == FRAME_PONG:
                    self.last_pong_at = time.monotonic()
                elif frame_type == FRAME_HELLO:
                    try:
                        parsed = json.loads(payload.decode('utf-8'))
                        if isinstance(parsed, dict):
                            self.peer_hello = parsed
                    except (UnicodeDecodeError, ValueError):
                        LOG.debug('Ignoring non-JSON HELLO payload from peer')
                elif frame_type == FRAME_OPEN_ERR:
                    LOG.debug('Ignoring peer OPEN_ERR for stream %d', stream_id)
                else:
                    LOG.warning('Ignoring unknown mux frame type 0x%02x (stream=%d)', frame_type, stream_id)
        except (MuxProtocolError, OSError, ConnectionError) as exc:
            LOG.debug('MuxSessionServer ended: %s', exc)
        finally:
            await self.close()

    async def _handle_open(self, stream_id: int) -> None:
        if stream_id == 0:
            await self._send_frame(FRAME_OPEN_ERR, stream_id, b'invalid_stream_id')
            return
        if stream_id in self._streams:
            await self._send_frame(FRAME_OPEN_ERR, stream_id, b'duplicate_stream_id')
            return
        if len(self._streams) >= self._max_streams:
            await self._send_frame(FRAME_OPEN_ERR, stream_id, b'too_many_streams')
            return

        stream = _MuxStream(stream_id=stream_id)
        self._streams[stream_id] = stream
        stream.task = asyncio.create_task(self._serve_stream(stream))
        self._notify_stream_change()

    async def _serve_stream(self, stream: _MuxStream) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        should_send_close = False
        try:
            try:
                # Strictly hardcode loopback 127.0.0.1 to eliminate any SSRF surface.
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection('127.0.0.1', self.target_port),
                    timeout=self._connect_timeout,
                )
            except (OSError, TimeoutError) as exc:
                if not stream.closed_by_peer and not self._closed:
                    reason = str(exc).encode('utf-8', errors='replace')[:1024] or b'connect_failed'
                    await self._send_frame(FRAME_OPEN_ERR, stream.stream_id, reason)
                return

            if stream.closed_by_peer and stream.tx_queue.empty():
                return

            async def pump_to_upstream() -> None:
                assert upstream_writer is not None
                while not stream.closed_event.is_set():
                    chunk = await stream.tx_queue.get()
                    if chunk is None:
                        return
                    upstream_writer.write(chunk)
                    await upstream_writer.drain()

            async def pump_from_upstream() -> None:
                while not self._closed and not stream.closed_event.is_set():
                    data = await upstream_reader.read(MUX_DATA_CHUNK_SIZE)
                    if not data:
                        return
                    if not await self._send_frame(FRAME_DATA, stream.stream_id, data):
                        return

            to_up = asyncio.create_task(pump_to_upstream())
            from_up = asyncio.create_task(pump_from_upstream())
            try:
                done, pending = await asyncio.wait(
                    {to_up, from_up},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    if not task.cancelled():
                        exc = task.exception()
                        if exc is not None and not isinstance(exc, (OSError, ConnectionError)):
                            LOG.debug('Mux stream %d error: %s', stream.stream_id, exc)
            finally:
                for task in (to_up, from_up):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(to_up, from_up, return_exceptions=True)

            should_send_close = not stream.closed_by_peer and not self._closed
        except asyncio.CancelledError:
            raise
        finally:
            stream.closed_event.set()
            await _safe_close_writer(upstream_writer)
            if self._streams.get(stream.stream_id) is stream:
                self._streams.pop(stream.stream_id, None)
                self._notify_stream_change()
            if should_send_close:
                await self._send_frame(FRAME_CLOSE, stream.stream_id)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        streams = list(self._streams.values())
        self._streams.clear()
        tasks: list[asyncio.Task[None]] = []
        for stream in streams:
            stream.closed_event.set()
            if stream.task is not None and not stream.task.done():
                stream.task.cancel()
                tasks.append(stream.task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await _safe_close_writer(self._writer)
        if streams:
            self._notify_stream_change()


class IosUsbManager:
    """Pure-Python macOS usbmuxd client + binary MuxSessionServer manager for iPad USB direct mode."""

    def __init__(
        self,
        target_port: int,
        *,
        ipad_port: int = IPAD_USB_MUX_PORT,
        socket_path: str = USBMUXD_SOCKET_PATH,
        retry_interval: float = 2.0,
        on_state_change: Callable[[], None] | None = None,
    ) -> None:
        self.target_port = int(target_port)
        self.ipad_port = int(ipad_port)
        self._socket_path = socket_path
        self._retry_interval = max(0.1, float(retry_interval))
        self._on_state_change = on_state_change

        self._tag_counter = 0
        self._stopping = False
        self._available = False
        self._listen_task: asyncio.Task[None] | None = None
        self._listen_writer: asyncio.StreamWriter | None = None
        self._devices: dict[int, str] = {}
        self._device_tasks: dict[int, asyncio.Task[None]] = {}
        self._active_sessions: dict[int, tuple[str, MuxSessionServer]] = {}

    @property
    def available(self) -> bool:
        return self._available

    @property
    def connected(self) -> bool:
        return bool(self._active_sessions)

    @property
    def attached_devices(self) -> int:
        return len(self._devices)

    @property
    def active_serial(self) -> str:
        for serial, _ in self._active_sessions.values():
            return serial
        return ''

    @property
    def active_streams(self) -> int:
        return sum(session.active_streams for _, session in self._active_sessions.values())

    def _next_tag(self) -> int:
        self._tag_counter = (self._tag_counter % 0x7FFFFFFF) + 1
        return self._tag_counter

    def _notify(self) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change()
            except Exception:
                LOG.debug('IosUsbManager state callback failed', exc_info=True)

    async def start(self) -> None:
        if self._listen_task is not None and not self._listen_task.done():
            return
        # Safe no-op on non-macOS (unless a test passes a custom Unix socket path) or if usbmuxd is absent.
        if self._socket_path == USBMUXD_SOCKET_PATH and sys.platform != 'darwin':
            return
        if not os.path.exists(self._socket_path):
            LOG.debug('usbmuxd socket not found at %s; iPad USB direct mode disabled', self._socket_path)
            return

        self._stopping = False
        self._available = True
        self._listen_task = asyncio.create_task(self._listen_loop(), name='airdesk-usbmuxd-listen')

    async def stop(self) -> None:
        self._stopping = True
        self._available = False

        if self._listen_task is not None:
            self._listen_task.cancel()
        await _safe_close_writer(self._listen_writer)
        self._listen_writer = None

        device_tasks = list(self._device_tasks.values())
        self._device_tasks.clear()
        for task in device_tasks:
            task.cancel()

        sessions = [session for _, session in self._active_sessions.values()]
        self._active_sessions.clear()
        self._devices.clear()

        await asyncio.gather(
            *(task for task in [self._listen_task, *device_tasks] if task is not None),
            *(session.close() for session in sessions),
            return_exceptions=True,
        )
        self._listen_task = None
        self._notify()

    async def _listen_loop(self) -> None:
        backoff = 1.0
        try:
            while not self._stopping:
                if not os.path.exists(self._socket_path):
                    self._available = False
                    return
                writer: asyncio.StreamWriter | None = None
                try:
                    reader, writer = await asyncio.open_unix_connection(self._socket_path)
                    self._listen_writer = writer
                    tag = self._next_tag()
                    writer.write(pack_usbmuxd_packet(build_listen_request(), tag=tag))
                    await writer.drain()

                    first = await read_usbmuxd_packet(reader)
                    if first is None:
                        raise ConnectionError('usbmuxd closed listen socket before Result')
                    _, reply = first
                    if reply.get('MessageType') == 'Result' and int(reply.get('Number', -1)) != USBMUXD_RESULT_OK:
                        raise UsbmuxdProtocolError(f'usbmuxd Listen rejected: {reply}')

                    backoff = 1.0
                    self._available = True
                    while not self._stopping:
                        pkt = await read_usbmuxd_packet(reader)
                        if pkt is None:
                            break
                        _, message = pkt
                        self._handle_usbmuxd_event(message)
                except asyncio.CancelledError:
                    raise
                except (OSError, ConnectionError, UsbmuxdProtocolError) as exc:
                    if not self._stopping:
                        LOG.debug('usbmuxd listen connection interrupted: %s', exc)
                finally:
                    self._listen_writer = None
                    await _safe_close_writer(writer)
                    await self._clear_all_devices()

                if not self._stopping:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 1.5, 5.0)
        except asyncio.CancelledError:
            pass

    def _handle_usbmuxd_event(self, message: dict[str, Any]) -> None:
        msg_type = message.get('MessageType')
        if msg_type == 'Attached':
            props = message.get('Properties')
            if not isinstance(props, dict):
                return
            if props.get('ConnectionType') != 'USB':
                return
            raw_id = message.get('DeviceID', props.get('DeviceID'))
            if raw_id is None:
                return
            device_id = int(raw_id)
            serial = str(props.get('SerialNumber') or '')
            self._devices[device_id] = serial
            existing = self._device_tasks.get(device_id)
            if existing is None or existing.done():
                self._device_tasks[device_id] = asyncio.create_task(
                    self._device_loop(device_id, serial),
                    name=f'airdesk-ios-usb-{device_id}',
                )
            LOG.info('Detected USB iOS/iPadOS device id=%d serial=%s', device_id, serial or '<unknown>')
            self._notify()
        elif msg_type == 'Detached':
            raw_id = message.get('DeviceID')
            if raw_id is None:
                return
            device_id = int(raw_id)
            removed = self._devices.pop(device_id, None)
            task = self._device_tasks.pop(device_id, None)
            if task is not None and not task.done():
                task.cancel()
            active = self._active_sessions.pop(device_id, None)
            if active is not None:
                asyncio.create_task(active[1].close())
            if removed is not None or active is not None:
                LOG.info('Detached USB iOS/iPadOS device id=%d', device_id)
                self._notify()

    async def _clear_all_devices(self) -> None:
        had_state = bool(self._devices or self._active_sessions)
        tasks = list(self._device_tasks.values())
        self._device_tasks.clear()
        for task in tasks:
            task.cancel()
        sessions = [session for _, session in self._active_sessions.values()]
        self._active_sessions.clear()
        self._devices.clear()
        if tasks or sessions:
            await asyncio.gather(*tasks, *(s.close() for s in sessions), return_exceptions=True)
        if had_state:
            self._notify()

    async def _dial_device(
        self, device_id: int
    ) -> tuple[int, asyncio.StreamReader | None, asyncio.StreamWriter | None]:
        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(self._socket_path),
                timeout=3.0,
            )
            tag = self._next_tag()
            writer.write(pack_usbmuxd_packet(build_connect_request(device_id, self.ipad_port), tag=tag))
            await writer.drain()
            pkt = await asyncio.wait_for(read_usbmuxd_packet(reader), timeout=3.0)
            if pkt is None:
                await _safe_close_writer(writer)
                return -1, None, None
            _, reply = pkt
            result_code = int(reply.get('Number', -1)) if reply.get('MessageType') == 'Result' else -1
            if result_code != USBMUXD_RESULT_OK:
                await _safe_close_writer(writer)
                return result_code, None, None
            return USBMUXD_RESULT_OK, reader, writer
        except (OSError, TimeoutError, UsbmuxdProtocolError):
            await _safe_close_writer(writer)
            return -1, None, None

    async def _device_loop(self, device_id: int, serial: str) -> None:
        try:
            while not self._stopping and device_id in self._devices:
                code, reader, writer = await self._dial_device(device_id)
                if code == USBMUXD_RESULT_OK and reader is not None and writer is not None:
                    session = MuxSessionServer(
                        reader,
                        writer,
                        self.target_port,
                    )
                    self._active_sessions[device_id] = (serial, session)
                    LOG.info(
                        'Connected iPad USB mux tunnel device=%d serial=%s -> 127.0.0.1:%d',
                        device_id,
                        serial or '<unknown>',
                        self.target_port,
                    )
                    self._notify()
                    try:
                        await session.run()
                    finally:
                        current = self._active_sessions.get(device_id)
                        if current is not None and current[1] is session:
                            self._active_sessions.pop(device_id, None)
                        await session.close()
                        LOG.info('iPad USB mux tunnel closed device=%d', device_id)
                        self._notify()
                    if not self._stopping and device_id in self._devices:
                        await asyncio.sleep(min(1.0, self._retry_interval))
                elif code == USBMUXD_RESULT_BADDEV:
                    break
                else:
                    # Typically USBMUXD_RESULT_CONNREFUSED (3) while AirDesk iPad app is not open yet.
                    await asyncio.sleep(self._retry_interval)
        except asyncio.CancelledError:
            active = self._active_sessions.pop(device_id, None)
            if active is not None:
                await active[1].close()
                self._notify()
            raise
