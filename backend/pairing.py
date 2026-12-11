"""LAN/Bonjour/USB-bridge discovery, pure-Python QR SVG encoding, and `/pair` HTML rendering."""

from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable
from urllib.parse import urlsplit

import psutil

DEFAULT_PORT = int(os.getenv('AIRDESK_PORT', '18720'))

_LOOPBACK_HOSTS = frozenset({'127.0.0.1', '::1', 'localhost', 'testclient', '::ffff:127.0.0.1'})

_FAKE_IP_NET = ipaddress.IPv4Network('198.18.0.0/15')
_DARWIN_SKIP_IF_PREFIXES = (
    'lo', 'utun', 'tun', 'tap', 'ppp', 'awdl', 'llw', 'anpi', 'ap',
    'gif', 'stf', 'bridge', 'ipsec', 'vmnet', 'vmenet', 'feth',
)
_GENERIC_SKIP_IF_TOKENS = (
    'loopback', 'vethernet', 'wsl', 'docker', 'virtualbox', 'vmware',
    'hyper-v', 'clash', 'mihomo', 'surge', 'tailscale', 'zerotier',
    'wireguard', 'utun', 'tun', 'tap', 'ppp', 'virbr', 'br-',
)


# ---------------------------------------------------------------------------
# 1. LAN / Bonjour / macOS USB-bridge (bridge100+) discovery
# ---------------------------------------------------------------------------


def _is_loopback_host(host: str | None) -> bool:
    return host is None or host.casefold() in _LOOPBACK_HOSTS


def _is_usable_lan_ipv4(addr: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(addr)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip in _FAKE_IP_NET)


def discover_bonjour_hostname() -> str | None:
    candidate = ''
    if sys.platform == 'darwin':
        try:
            res = subprocess.run(
                ['scutil', '--get', 'LocalHostName'],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                candidate = res.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            candidate = ''
    if not candidate:
        try:
            candidate = socket.gethostname().strip()
        except OSError:
            candidate = ''
    candidate = candidate.rstrip('.')
    if candidate.casefold().endswith('.local'):
        candidate = candidate[:-6]
    if '.' in candidate:
        candidate = candidate.split('.', 1)[0]
    candidate = re.sub(r'[^A-Za-z0-9-]+', '-', candidate).strip('-')
    if not candidate or candidate.casefold() == 'localhost':
        return None
    try:
        ipaddress.ip_address(candidate)
        return None
    except ValueError:
        return candidate


_discover_bonjour_hostname = discover_bonjour_hostname


def _discover_lan_ipv4s() -> list[str]:
    ranked: list[tuple[int, int, str, str]] = []
    try:
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except OSError:
        addrs, stats = {}, {}

    for if_name, entries in addrs.items():
        if_stat = stats.get(if_name)
        if if_stat is not None and not if_stat.isup:
            continue
        low = if_name.casefold()
        if sys.platform == 'darwin':
            if any(low.startswith(prefix) for prefix in _DARWIN_SKIP_IF_PREFIXES):
                continue
            if low == 'en0':
                iface_rank = 0
            elif low == 'en1':
                iface_rank = 1
            elif low.startswith('en'):
                iface_rank = 2
            else:
                iface_rank = 3
        else:
            if any(token in low for token in _GENERIC_SKIP_IF_TOKENS):
                continue
            if any(token in low for token in ('wi-fi', 'wifi', 'wlan', 'ethernet', 'eth', 'enp', 'wlp')) or low in {'en0', 'en1'}:
                iface_rank = 0
            else:
                iface_rank = 1

        for entry in entries:
            if entry.family != socket.AF_INET:
                continue
            if not _is_usable_lan_ipv4(entry.address):
                continue
            ip = ipaddress.IPv4Address(entry.address)
            ranked.append((iface_rank, 0 if ip.is_private else 1, low, entry.address))

    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    ips: list[str] = []
    for _, _, _, addr in ranked:
        if addr not in ips:
            ips.append(addr)

    if not ips:
        for probe in (('192.168.1.1', 80), ('10.255.255.255', 1), ('8.8.8.8', 80)):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.connect(probe)
                    addr = sock.getsockname()[0]
                if _is_usable_lan_ipv4(addr) and addr not in ips:
                    ips.append(addr)
                    break
            except OSError:
                continue
    return ips


def _discover_usb_bridge_ipv4s() -> list[str]:
    """Detect active macOS bridge100+ (iPad USB Internet Sharing) private IPv4 addresses."""
    if sys.platform != 'darwin':
        return []
    ranked: list[tuple[int, str, str]] = []
    try:
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
    except OSError:
        return []

    for if_name, entries in addrs.items():
        if_stat = stats.get(if_name)
        if if_stat is not None and not if_stat.isup:
            continue
        low = if_name.casefold()
        if low == 'bridge100':
            rank = 0
        elif low.startswith('bridge10') and len(low) == 9 and low[6:].isdigit():
            rank = 1
        else:
            continue

        for entry in entries:
            if entry.family != socket.AF_INET:
                continue
            if not _is_usable_lan_ipv4(entry.address):
                continue
            ip = ipaddress.IPv4Address(entry.address)
            if not ip.is_private:
                continue
            ranked.append((rank, low, entry.address))

    ranked.sort(key=lambda item: (item[0], item[1]))
    ips: list[str] = []
    for _, _, addr in ranked:
        if addr not in ips:
            ips.append(addr)
    return ips


def discover_lan_info(
    host: str | None = None,
    port: int = DEFAULT_PORT,
    *,
    pin_provider: Callable[[], str] | None = None,
    bonjour_resolver: Callable[[], str | None] | None = None,
    is_loopback: Callable[[str | None], bool] | None = None,
) -> dict[str, object]:
    effective_host = (host if host is not None else os.environ.get('AIRDESK_HOST', '127.0.0.1')).strip() or '127.0.0.1'
    loopback_fn = _is_loopback_host if is_loopback is None else is_loopback
    lan_enabled = not loopback_fn(effective_host)
    pin = os.getenv('AIRDESK_LAN_PIN', '').strip() if pin_provider is None else pin_provider()
    bonjour_fn = discover_bonjour_hostname if bonjour_resolver is None else bonjour_resolver
    bonjour_host = bonjour_fn()
    bonjour_url = f'http://{bonjour_host}.local:{port}' if bonjour_host else None

    lan_ips = _discover_lan_ipv4s()
    specific_bind_ip = effective_host if _is_usable_lan_ipv4(effective_host) else None
    if specific_bind_ip:
        lan_ips = [specific_bind_ip, *(ip for ip in lan_ips if ip != specific_bind_ip)]
    lan_urls = [f'http://{ip}:{port}' for ip in lan_ips]
    usb_bridge_urls = [f'http://{ip}:{port}' for ip in _discover_usb_bridge_ipv4s()]

    if specific_bind_ip:
        recommended_url = f'http://{specific_bind_ip}:{port}'
    elif sys.platform == 'darwin' and bonjour_url:
        recommended_url = bonjour_url
    elif lan_urls:
        recommended_url = lan_urls[0]
    elif bonjour_url:
        recommended_url = bonjour_url
    elif usb_bridge_urls:
        recommended_url = usb_bridge_urls[0]
    else:
        recommended_url = f'http://127.0.0.1:{port}'

    return {
        'host': effective_host,
        'port': port,
        'lanEnabled': lan_enabled,
        'pin': pin,
        'bonjourUrl': bonjour_url,
        'lanUrls': lan_urls,
        'usbBridgeUrls': usb_bridge_urls,
        'recommendedUrl': recommended_url,
    }


# ---------------------------------------------------------------------------
# 2. Pure-Python ISO/IEC 18004 Byte-mode QR Code encoder & SVG generator
# ---------------------------------------------------------------------------

# Compact ISO/IEC 18004 Byte-mode QR Code encoder (Versions 1..10, ECC Level M, zero external deps).
# Table entries: version -> (ec_cw_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw, alignment_centers)
_QR_M_SPECS: dict[int, tuple[int, int, int, int, int, tuple[int, ...]]] = {
    1: (10, 1, 16, 0, 0, ()),
    2: (16, 1, 28, 0, 0, (6, 18)),
    3: (26, 1, 44, 0, 0, (6, 22)),
    4: (18, 2, 32, 0, 0, (6, 26)),
    5: (24, 2, 43, 0, 0, (6, 30)),
    6: (16, 4, 27, 0, 0, (6, 34)),
    7: (18, 4, 31, 0, 0, (6, 22, 38)),
    8: (22, 2, 38, 2, 39, (6, 24, 42)),
    9: (22, 3, 36, 2, 37, (6, 26, 46)),
    10: (26, 4, 43, 1, 44, (6, 28, 50)),
}


def _qr_gf_mul(x: int, y: int) -> int:
    acc = 0
    for bit in range(7, -1, -1):
        acc = (acc << 1) ^ ((acc >> 7) * 0x11D)
        if (y >> bit) & 1:
            acc ^= x
    return acc


def _qr_rs_remainder(data: list[int], degree: int) -> list[int]:
    gen = [1]
    root = 1
    for _ in range(degree):
        next_gen = [0] * (len(gen) + 1)
        for i, coeff in enumerate(gen):
            next_gen[i] ^= coeff
            next_gen[i + 1] ^= _qr_gf_mul(coeff, root)
        gen = next_gen
        root = _qr_gf_mul(root, 2)
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for i, coeff in enumerate(gen[1:]):
            rem[i] ^= _qr_gf_mul(coeff, factor)
    return rem


def _qr_format_bits(mask: int) -> int:
    # ECC Level M = 0b00
    data = mask & 0x7
    rem = data << 10
    for i in range(14, 9, -1):
        if rem & (1 << i):
            rem ^= 0x537 << (i - 10)
    return ((data << 10) | rem) ^ 0x5412


def _qr_version_bits(version: int) -> int:
    rem = version << 12
    for i in range(17, 11, -1):
        if rem & (1 << i):
            rem ^= 0x1F25 << (i - 12)
    return (version << 12) | rem


def _qr_penalty(grid: list[list[int]]) -> int:
    n = len(grid)
    score = 0
    for line in (*grid, *([grid[r][c] for r in range(n)] for c in range(n))):
        run_color = line[0]
        run_len = 1
        for val in line[1:]:
            if val == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += run_len - 2
                run_color = val
                run_len = 1
        if run_len >= 5:
            score += run_len - 2
        for i in range(n - 10):
            seg = line[i:i + 11]
            if seg == [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0] or seg == [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]:
                score += 40
    for r in range(n - 1):
        row0, row1 = grid[r], grid[r + 1]
        for c in range(n - 1):
            v = row0[c]
            if v == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3
    dark = sum(sum(row) for row in grid)
    k = abs(dark * 20 - n * n * 10) // (n * n)
    return score + k * 10


def _qr_encode_matrix(text: str) -> list[list[int]]:
    payload = text.encode('utf-8')
    version = None
    for v, (_, g1b, g1d, g2b, g2d, _) in _QR_M_SPECS.items():
        cap_bytes = g1b * g1d + g2b * g2d
        count_bits = 8 if v <= 9 else 16
        if 4 + count_bits + len(payload) * 8 <= cap_bytes * 8:
            version = v
            break
    if version is None:
        raise ValueError('QR payload too long')

    ec_cw, g1b, g1d, g2b, g2d, centers = _QR_M_SPECS[version]
    total_data_cw = g1b * g1d + g2b * g2d
    count_bits = 8 if version <= 9 else 16

    bits: list[int] = [0, 1, 0, 0]  # Byte mode indicator
    for shift in range(count_bits - 1, -1, -1):
        bits.append((len(payload) >> shift) & 1)
    for b in payload:
        for shift in range(7, -1, -1):
            bits.append((b >> shift) & 1)
    max_bits = total_data_cw * 8
    bits.extend([0] * min(4, max_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    data_cw = [
        sum(bits[i + k] << (7 - k) for k in range(8))
        for i in range(0, len(bits), 8)
    ]
    pad_cycle = (0xEC, 0x11)
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_cycle[len(data_cw) % 2])

    blocks: list[list[int]] = []
    ecs: list[list[int]] = []
    offset = 0
    for count, size in ((g1b, g1d), (g2b, g2d)):
        for _ in range(count):
            blk = data_cw[offset:offset + size]
            offset += size
            blocks.append(blk)
            ecs.append(_qr_rs_remainder(blk, ec_cw))

    stream: list[int] = []
    max_data_len = max(len(b) for b in blocks)
    for i in range(max_data_len):
        for blk in blocks:
            if i < len(blk):
                stream.append(blk[i])
    for i in range(ec_cw):
        for ec in ecs:
            stream.append(ec[i])

    n = 4 * version + 17
    base = [[0] * n for _ in range(n)]
    func = [[False] * n for _ in range(n)]

    def set_func(r: int, c: int, val: int) -> None:
        base[r][c] = val
        func[r][c] = True

    # Finder patterns + separators
    for top, left in ((0, 0), (0, n - 7), (n - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr, cc = top + dr, left + dc
                if 0 <= rr < n and 0 <= cc < n:
                    inside = 0 <= dr < 7 and 0 <= dc < 7
                    dark = inside and (
                        dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                    set_func(rr, cc, 1 if dark else 0)

    # Alignment patterns
    for r in centers:
        for c in centers:
            if func[r][c]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    set_func(r + dr, c + dc, 1 if dark else 0)

    # Timing patterns
    for i in range(8, n - 8):
        if not func[6][i]:
            set_func(6, i, 1 if i % 2 == 0 else 0)
        if not func[i][6]:
            set_func(i, 6, 1 if i % 2 == 0 else 0)

    # Reserve format info + dark module
    for i in range(9):
        if not func[8][i]:
            set_func(8, i, 0)
        if not func[i][8]:
            set_func(i, 8, 0)
    for i in range(n - 8, n):
        set_func(8, i, 0)
        set_func(i, 8, 0)
    set_func(n - 8, 8, 1)

    # Version info for Version >= 7
    if version >= 7:
        vbits = _qr_version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            a, b = i // 3, n - 11 + (i % 3)
            set_func(b, a, bit)
            set_func(a, b, bit)

    # Place data bits
    bit_stream = [(cw >> shift) & 1 for cw in stream for shift in range(7, -1, -1)]
    bit_idx = 0
    col = n - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if upward else range(n)
        for r in rows:
            for c in (col, col - 1):
                if not func[r][c]:
                    base[r][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
        col -= 2
        upward = not upward

    mask_fns = (
        lambda r, c: (r + c) % 2 == 0,
        lambda r, c: r % 2 == 0,
        lambda r, c: c % 3 == 0,
        lambda r, c: (r + c) % 3 == 0,
        lambda r, c: (r // 2 + c // 3) % 2 == 0,
        lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
        lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
        lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
    )

    def place_format(grid: list[list[int]], mask: int) -> None:
        fbits = _qr_format_bits(mask)
        tl_coords = (
            (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
            (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
        )
        br_coords = (
            (n - 1, 8), (n - 2, 8), (n - 3, 8), (n - 4, 8), (n - 5, 8), (n - 6, 8), (n - 7, 8),
            (8, n - 8), (8, n - 7), (8, n - 6), (8, n - 5), (8, n - 4), (8, n - 3), (8, n - 2), (8, n - 1),
        )
        for idx in range(15):
            bit = (fbits >> (14 - idx)) & 1
            r1, c1 = tl_coords[idx]
            r2, c2 = br_coords[idx]
            grid[r1][c1] = bit
            grid[r2][c2] = bit

    best_grid: list[list[int]] | None = None
    best_score = 10**9
    for mask_idx, mask_fn in enumerate(mask_fns):
        cand = [
            [base[r][c] ^ (1 if (not func[r][c] and mask_fn(r, c)) else 0) for c in range(n)]
            for r in range(n)
        ]
        place_format(cand, mask_idx)
        score = _qr_penalty(cand)
        if score < best_score:
            best_score = score
            best_grid = cand
    assert best_grid is not None
    return best_grid


def render_qr_svg(text: str, border: int = 4) -> str:
    matrix = _qr_encode_matrix(text)
    n = len(matrix)
    size = n + border * 2
    parts: list[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                parts.append(f'M{start + border} {r + border}h{c - start}v1h-{c - start}z')
            else:
                c += 1
    path_data = ''.join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="100%" height="100%" shape-rendering="crispEdges" role="img" aria-label="AirDesk 配对二维码">'
        f'<rect width="{size}" height="{size}" fill="#ffffff"/>'
        f'<path d="{path_data}" fill="#0b0d13"/>'
        f'</svg>'
    )


# ---------------------------------------------------------------------------
# 3. Self-contained `/pair` dark-glass HTML renderer
# ---------------------------------------------------------------------------


def render_pair_page(info: dict[str, object]) -> str:
    port = int(info['port'])  # type: ignore[arg-type]
    lan_enabled = bool(info['lanEnabled'])
    pin = str(info['pin'])
    bonjour_url = info.get('bonjourUrl')
    lan_urls = list(info.get('lanUrls') or [])  # type: ignore[arg-type]
    usb_bridge_urls = list(info.get('usbBridgeUrls') or [])  # type: ignore[arg-type]
    recommended = str(info['recommendedUrl'])
    awdl_ready = bool(info.get('awdlReady', False))
    awdl_service_name = str(info.get('awdlServiceName') or '')
    ipad_connected = bool(info.get('ipadConnected', False))
    ipad_transport = str(info.get('ipadTransport') or '')

    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    if isinstance(bonjour_url, str) and bonjour_url:
        seen.add(bonjour_url)
        entries.append({
            'id': 'bonjour',
            'label': 'Bonjour (.local) · 推荐 iPad',
            'baseUrl': bonjour_url,
            'pairUrl': f'{bonjour_url.rstrip("/")}/?pin={pin}',
        })
    for idx, url in enumerate(usb_bridge_urls):
        if url in seen:
            continue
        seen.add(url)
        ip_label = urlsplit(url).hostname or url
        entries.append({
            'id': f'usb-bridge-{idx}',
            'label': f'iPad USB 共享网桥 · {ip_label}',
            'baseUrl': url,
            'pairUrl': f'{url.rstrip("/")}/?pin={pin}',
        })
    for idx, url in enumerate(lan_urls):
        if url in seen:
            continue
        seen.add(url)
        ip_label = urlsplit(url).hostname or url
        entries.append({
            'id': f'ip-{idx}',
            'label': f'局域网 IP · {ip_label}',
            'baseUrl': url,
            'pairUrl': f'{url.rstrip("/")}/?pin={pin}',
        })
    if not entries:
        entries.append({
            'id': 'local',
            'label': '本机地址',
            'baseUrl': recommended,
            'pairUrl': f'{recommended.rstrip("/")}/?pin={pin}',
        })

    default_entry = next((item for item in entries if item['baseUrl'] == recommended), entries[0])
    for item in entries:
        item['svg'] = render_qr_svg(item['pairUrl'])

    if ipad_connected and ipad_transport == 'usb':
        native_badge_state = 'connected'
        native_badge_title = 'AirDesk iPad 原生壳已连接 · USB 直连 (<1ms)'
        native_badge_desc = '已通过 macOS usbmuxd 建立原生 USB 直连通道，完全绕过校园网/企业 Wi-Fi 隔离。'
    elif ipad_connected and ipad_transport == 'awdl':
        native_badge_state = 'connected'
        native_badge_title = 'AirDesk iPad 原生壳已连接 · 隔空直连 AWDL'
        svc_hint = f'（服务名：{html.escape(awdl_service_name)}）' if awdl_service_name else ''
        native_badge_desc = f'已通过 Apple AWDL 隔空点对点 + TLS-PSK 加密直连{svc_hint}，绕过校园网 AP 隔离。'
    elif awdl_ready:
        native_badge_state = 'ready'
        svc_hint = f' · 服务 {html.escape(awdl_service_name)}' if awdl_service_name else ''
        native_badge_title = f'AirDesk iPad 原生壳 · 隔空直连 AWDL / USB 直连已就绪{svc_hint}'
        native_badge_desc = '使用 iPad 原生壳插 USB-C 线即直连，或扫码自动提取配对码建立 AWDL TLS-PSK 隔空直连（绕过校园网隔离）。'
    else:
        native_badge_state = 'standby'
        native_badge_title = 'AirDesk iPad 原生壳（隔空直连 AWDL / USB 直连，绕过校园网隔离）'
        native_badge_desc = '同一二维码同时兼容 AirDesk iPad 原生壳相机扫码与 Safari PWA；插 USB-C 线可自动建立原生 USB 通道。'

    native_card_html = (
        f'<div class="native-card native-{native_badge_state}">'
        '<span class="native-dot"></span>'
        '<div>'
        f'<strong>{native_badge_title}</strong>'
        f'<p>{native_badge_desc}</p>'
        '</div>'
        '</div>'
    )

    banner_html = ''
    if not lan_enabled:
        banner_html = (
            '<div class="banner" role="alert">'
            '<span class="banner-dot"></span>'
            '<div><strong>当前仅本机监听 (127.0.0.1)</strong>'
            '<p>当前为校园网隐身模式（不向 Wi-Fi 暴露端口）。AirDesk iPad 原生壳仍可通过 USB 直连或隔空直连 AWDL 扫码直连；'
            '如需使用 Safari PWA 网页版，请在菜单栏开启「允许局域网 / Safari 网页访问 (0.0.0.0)」或使用 <code>--lan</code> 启动。</p>'
            '</div></div>'
        )

    header_status_active = lan_enabled or ipad_connected or awdl_ready
    if ipad_connected and ipad_transport == 'usb':
        header_status_text = f'iPad USB 直连中 · 端口 {port}'
    elif ipad_connected and ipad_transport == 'awdl':
        header_status_text = f'iPad 隔空直连 AWDL · 端口 {port}'
    elif lan_enabled and awdl_ready:
        header_status_text = f'AWDL + 局域网已开启 · 端口 {port}'
    elif lan_enabled:
        header_status_text = f'局域网已开启 · 端口 {port}'
    elif awdl_ready:
        header_status_text = f'校园网隐身 · AWDL / USB 就绪 · 端口 {port}'
    else:
        header_status_text = f'校园网隐身 · 仅本机端口 {port}'

    tabs_html = ''.join(
        f'<button type="button" class="pill{" active" if item["id"] == default_entry["id"] else ""}" '
        f'data-id="{html.escape(item["id"])}">{html.escape(item["label"])}</button>'
        for item in entries
    )
    all_urls_html = ''.join(
        '<div class="url-row">'
        f'<div class="url-meta"><span class="url-tag">{html.escape(item["label"])}</span>'
        f'<code class="url-text">{html.escape(item["baseUrl"])}</code></div>'
        f'<button type="button" class="mini-btn" data-copy="{html.escape(item["baseUrl"])}">复制地址</button>'
        '</div>'
        for item in entries
    )
    entries_json = json.dumps(entries, ensure_ascii=False).replace('</', '<\\/')

    return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>AirDesk · iPad 配对二维码</title>
<style>
  :root {{
    color-scheme: dark;
    --bg: #070a10;
    --card: rgba(16, 22, 34, 0.78);
    --border: rgba(154, 184, 232, 0.16);
    --text: #eef4ff;
    --muted: #93a7c6;
    --accent: #7ab3ff;
    --accent-soft: rgba(122, 179, 255, 0.14);
    --ok: #5fd4a1;
    --warn-bg: rgba(245, 184, 98, 0.12);
    --warn-border: rgba(245, 184, 98, 0.42);
    --warn-text: #ffd694;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "PingFang SC", "Segoe UI", sans-serif;
    color: var(--text);
    background:
      radial-gradient(65% 55% at 15% 10%, rgba(74, 134, 228, 0.22), transparent 65%),
      radial-gradient(55% 50% at 88% 85%, rgba(95, 212, 161, 0.14), transparent 65%),
      var(--bg);
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 28px 20px;
  }}
  .wrap {{
    width: 100%;
    max-width: 880px;
  }}
  header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    margin-bottom: 18px;
  }}
  .brand {{
    display: flex;
    align-items: center;
    gap: 12px;
  }}
  .logo {{
    width: 38px;
    height: 38px;
    border-radius: 11px;
    background: linear-gradient(145deg, #162134, #0b101a);
    border: 1px solid var(--border);
    display: grid;
    place-items: center;
    font-weight: 700;
    color: #cfe2ff;
    letter-spacing: -0.04em;
    font-size: 18px;
  }}
  .brand h1 {{
    margin: 0;
    font-size: 20px;
    font-weight: 600;
    letter-spacing: -0.02em;
  }}
  .brand p {{
    margin: 2px 0 0;
    font-size: 13px;
    color: var(--muted);
  }}
  .status-pill {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 6px 12px;
    border-radius: 999px;
    font-size: 12.5px;
    background: rgba(255, 255, 255, 0.05);
    border: 1px solid var(--border);
    color: var(--muted);
  }}
  .status-dot {{
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: {('#5fd4a1' if header_status_active else '#f5b862')};
    box-shadow: 0 0 10px {('rgba(95,212,161,0.75)' if header_status_active else 'rgba(245,184,98,0.75)')};
  }}
  .native-card {{
    display: flex;
    gap: 12px;
    align-items: flex-start;
    padding: 13px 16px;
    border-radius: 14px;
    background: rgba(95, 212, 161, 0.09);
    border: 1px solid rgba(95, 212, 161, 0.32);
    color: #d7f7e8;
    margin-bottom: 14px;
    font-size: 13px;
    line-height: 1.5;
  }}
  .native-card.native-standby {{
    background: rgba(122, 179, 255, 0.09);
    border-color: rgba(122, 179, 255, 0.3);
    color: #d6e6ff;
  }}
  .native-card strong {{ display: block; margin-bottom: 2px; color: #ffffff; }}
  .native-card p {{ margin: 0; opacity: 0.9; }}
  .native-dot {{
    width: 10px;
    height: 10px;
    margin-top: 5px;
    border-radius: 50%;
    flex: none;
    background: #5fd4a1;
    box-shadow: 0 0 10px rgba(95, 212, 161, 0.75);
  }}
  .native-card.native-standby .native-dot {{
    background: #7ab3ff;
    box-shadow: 0 0 10px rgba(122, 179, 255, 0.7);
  }}
  .banner {{
    display: flex;
    gap: 12px;
    align-items: flex-start;
    padding: 14px 16px;
    border-radius: 14px;
    background: var(--warn-bg);
    border: 1px solid var(--warn-border);
    color: var(--warn-text);
    margin-bottom: 18px;
    font-size: 13.5px;
    line-height: 1.5;
  }}
  .banner strong {{ display: block; margin-bottom: 2px; color: #ffe5ba; }}
  .banner p {{ margin: 0; }}
  .banner code {{
    background: rgba(0, 0, 0, 0.28);
    padding: 1px 6px;
    border-radius: 5px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  }}
  .banner-dot {{
    width: 10px;
    height: 10px;
    margin-top: 5px;
    border-radius: 50%;
    background: #f5b862;
    flex: none;
  }}
  .grid {{
    display: grid;
    grid-template-columns: 320px 1fr;
    gap: 18px;
  }}
  @media (max-width: 760px) {{
    .grid {{ grid-template-columns: 1fr; }}
  }}
  .card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 20px;
    padding: 22px;
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    box-shadow: 0 22px 54px rgba(0, 0, 0, 0.42);
  }}
  .qr-col {{
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
  }}
  .qr-frame {{
    width: 248px;
    height: 248px;
    padding: 10px;
    border-radius: 18px;
    background: #ffffff;
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
  }}
  .pills {{
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    gap: 8px;
    margin-top: 16px;
    width: 100%;
  }}
  .pill {{
    border: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.04);
    color: var(--muted);
    padding: 6px 11px;
    border-radius: 999px;
    font-size: 12px;
    cursor: pointer;
    transition: all 0.15s ease;
  }}
  .pill:hover {{ border-color: rgba(122, 179, 255, 0.5); color: var(--text); }}
  .pill.active {{
    background: var(--accent-soft);
    border-color: rgba(122, 179, 255, 0.65);
    color: #dbeaff;
    font-weight: 500;
  }}
  .qr-hint {{
    margin: 12px 0 0;
    font-size: 12px;
    color: var(--muted);
    line-height: 1.5;
  }}
  .section-label {{
    font-size: 11.5px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--muted);
    margin: 0 0 8px;
  }}
  .pin-box {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 14px 18px;
    border-radius: 14px;
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid var(--border);
    margin-bottom: 18px;
  }}
  .pin-digits {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 36px;
    font-weight: 700;
    letter-spacing: 0.22em;
    color: #ffffff;
  }}
  .primary-url {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 12px 14px;
    border-radius: 12px;
    background: rgba(122, 179, 255, 0.08);
    border: 1px solid rgba(122, 179, 255, 0.28);
    margin-bottom: 14px;
  }}
  .primary-url code {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 14px;
    color: #dcebff;
    word-break: break-all;
  }}
  .url-list {{
    display: flex;
    flex-direction: column;
    gap: 8px;
    margin-bottom: 18px;
  }}
  .url-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 9px 12px;
    border-radius: 10px;
    background: rgba(255, 255, 255, 0.03);
    border: 1px solid rgba(255, 255, 255, 0.07);
  }}
  .url-meta {{
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }}
  .url-tag {{ font-size: 11.5px; color: var(--muted); }}
  .url-text {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12.5px;
    color: var(--text);
    word-break: break-all;
  }}
  .mini-btn {{
    flex: none;
    border: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.06);
    color: var(--text);
    padding: 6px 11px;
    border-radius: 9px;
    font-size: 12px;
    cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease;
  }}
  .mini-btn:hover {{ background: rgba(122, 179, 255, 0.18); border-color: rgba(122, 179, 255, 0.5); }}
  .mini-btn.copied {{ border-color: rgba(95, 212, 161, 0.7); color: var(--ok); }}
  .steps {{
    margin: 0;
    padding: 0;
    list-style: none;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .steps li {{
    display: flex;
    align-items: flex-start;
    gap: 10px;
    font-size: 13px;
    line-height: 1.5;
    color: #c8d7ee;
  }}
  .step-num {{
    width: 22px;
    height: 22px;
    border-radius: 50%;
    flex: none;
    display: grid;
    place-items: center;
    font-size: 12px;
    font-weight: 600;
    background: var(--accent-soft);
    color: var(--accent);
    border: 1px solid rgba(122, 179, 255, 0.35);
    margin-top: 1px;
  }}
  footer {{
    margin-top: 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 12.5px;
    color: var(--muted);
  }}
  footer a {{
    color: var(--accent);
    text-decoration: none;
  }}
  footer a:hover {{ text-decoration: underline; }}
</style>
</head>
<body>
  <main class="wrap">
    <header>
      <div class="brand">
        <div class="logo">A</div>
        <div>
          <h1>AirDesk · iPad 扫码配对</h1>
          <p>支持 iPad 原生壳（隔空直连 AWDL / USB 直连）与 Safari 网页版</p>
        </div>
      </div>
      <div class="status-pill">
        <span class="status-dot"></span>
        <span>{html.escape(header_status_text)}</span>
      </div>
    </header>
    {native_card_html}
    {banner_html}
    <section class="grid">
      <div class="card qr-col">
        <div class="qr-frame" id="qr-box">{default_entry["svg"]}</div>
        <div class="pills" id="url-pills">{tabs_html}</div>
        <p class="qr-hint">同一二维码同时兼容 AirDesk iPad 原生壳扫码（AWDL 隔空直连，绕过校园网隔离）与 iPad 相机 / Safari 打开。<br/>校园网若屏蔽 .local，可优先使用原生壳或切换 USB 共享网桥 / 局域网 IP。</p>
      </div>
      <div class="card">
        <p class="section-label">4 位局域网配对码</p>
        <div class="pin-box">
          <span class="pin-digits" id="pin-value">{html.escape(pin)}</span>
          <button type="button" class="mini-btn" data-copy="{html.escape(pin)}">复制配对码</button>
        </div>

        <p class="section-label">当前二维码链接</p>
        <div class="primary-url">
          <code id="active-url">{html.escape(default_entry["baseUrl"])}</code>
          <button type="button" class="mini-btn" id="copy-active-pair" data-copy="{html.escape(default_entry["pairUrl"])}">复制免输码链接</button>
        </div>

        <p class="section-label">可用局域网地址</p>
        <div class="url-list">{all_urls_html}</div>

        <p class="section-label">iPad 连接方式</p>
        <ol class="steps">
          <li><span class="step-num">1</span><span><strong>AirDesk iPad 原生壳（校园网首选）</strong>：插 USB-C 线即自动直连，或 App 内扫左侧二维码完成 AWDL TLS-PSK 隔空直连，绕过校园网隔离且支持常亮</span></li>
          <li><span class="step-num">2</span><span><strong>Safari 网页版（免装 App）</strong>：同一 Wi-Fi 或 Mac「互联网共享」USB 网桥下，iPad 相机扫码打开 → 分享 → 添加到主屏幕</span></li>
          <li><span class="step-num">3</span><span>如使用 Safari 网页版，可在「设置 → 显示与亮度 → 自动锁定」改为永不，即可桌面常亮伴侣屏</span></li>
        </ol>
      </div>
    </section>
    <footer>
      <a href="http://127.0.0.1:{port}/" target="_blank" rel="noopener">打开本机预览 (127.0.0.1:{port})</a>
      <button type="button" class="mini-btn" onclick="location.reload()">刷新网络地址</button>
    </footer>
  </main>
  <script>
    const ENTRIES = {entries_json};
    const byId = Object.fromEntries(ENTRIES.map(e => [e.id, e]));
    const qrBox = document.getElementById('qr-box');
    const activeUrl = document.getElementById('active-url');
    const copyActivePair = document.getElementById('copy-active-pair');
    document.querySelectorAll('.pill').forEach(btn => {{
      btn.addEventListener('click', () => {{
        const entry = byId[btn.dataset.id];
        if (!entry) return;
        document.querySelectorAll('.pill').forEach(b => b.classList.toggle('active', b === btn));
        qrBox.innerHTML = entry.svg;
        activeUrl.textContent = entry.baseUrl;
        copyActivePair.dataset.copy = entry.pairUrl;
      }});
    }});
    async function copyText(text, btn) {{
      try {{
        if (navigator.clipboard && navigator.clipboard.writeText) {{
          await navigator.clipboard.writeText(text);
        }} else {{
          const ta = document.createElement('textarea');
          ta.value = text;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          document.body.removeChild(ta);
        }}
        const prev = btn.textContent;
        btn.textContent = '已复制';
        btn.classList.add('copied');
        setTimeout(() => {{ btn.textContent = prev; btn.classList.remove('copied'); }}, 1400);
      }} catch (_) {{}}
    }}
    document.querySelectorAll('[data-copy]').forEach(btn => {{
      btn.addEventListener('click', () => copyText(btn.dataset.copy || '', btn));
    }});
  </script>
</body>
</html>'''


_render_pair_page = render_pair_page
