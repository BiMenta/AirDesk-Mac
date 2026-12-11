#!/usr/bin/env python3
"""Build, sign, package (.dmg), and install the native macOS AirDesk.app bundle."""

from __future__ import annotations

import argparse
import math
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "dist" / "AirDesk.app"
DEFAULT_DMG_FILENAME = "AirDesk-macOS.dmg"

APP_NAME = "AirDesk"
EXECUTABLE_NAME = "AirDesk"
BRIDGE_BINARY_NAME = "airdesk-awdl-bridge"
BUNDLE_IDENTIFIER = "com.airdesk.companion"
BRIDGE_IDENTIFIER = "com.airdesk.awdl-bridge"
DEFAULT_VERSION = "1.0.0"

MAC_APP_PKG_DIR = ROOT / "backend" / "native" / "macos" / "AirDeskMacApp"
BRIDGE_PKG_DIR = ROOT / "backend" / "native" / "macos" / "AirDeskBridge"
BACKEND_DIR = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"
FRONTEND_DIST_DIR = FRONTEND_DIR / "dist"
SCRIPTS_DIR = ROOT / "scripts"
ANDROID_APK_PATH = ROOT / "android-shell" / "dist" / "AirDesk.apk"
LEGACY_CACHE_DIR = BACKEND_DIR / ".cache"

INSTALL_APP_PATH = Path("/Applications/AirDesk.app")
APP_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "AirDesk"
LOGS_DIR = Path.home() / "Library" / "Logs" / "AirDesk"

BUNDLED_SCRIPTS = (
    "launch_airdesk.py",
    "tray_airdesk.py",
    "tray_macos.py",
    "claude_hook.py",
)

BACKEND_EXCLUDED_DIRS = frozenset(
    {
        ".venv",
        ".cache",
        "tools",
        "tests",
        "__pycache__",
        "native",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)

ICONSET_SPECS: tuple[tuple[str, int], ...] = (
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
)

RUNTIME_IMPORT_CHECK = (
    "import sys, uvicorn, fastapi, httpx, socksio, psutil, PIL; "
    "print(f'RUNTIME_VENV_OK python={sys.version_info.major}.{sys.version_info.minor}')"
)


def _log(msg: str) -> None:
    print(f"[build_macos_app] {msg}", flush=True)


def _augmented_env() -> dict[str, str]:
    env = os.environ.copy()
    preferred_bins = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    merged: list[str] = []
    for entry in [*preferred_bins, *existing]:
        if entry not in merged:
            merged.append(entry)
    env["PATH"] = os.pathsep.join(merged)
    return env


def _locate_tool(name: str, extra_candidates: tuple[str, ...] = ()) -> str | None:
    env = _augmented_env()
    found = shutil.which(name, path=env["PATH"])
    if found:
        return found
    for candidate in extra_candidates:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    _log("$ " + " ".join(cmd))
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd is not None else None,
        env=env if env is not None else _augmented_env(),
        check=check,
        text=True,
        capture_output=capture_output,
    )


def _format_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{num_bytes} B"


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            fp = Path(root) / name
            if not fp.is_symlink():
                try:
                    total += fp.stat().st_size
                except OSError:
                    pass
    return total


def _atomic_write_bytes(path: Path, data: bytes, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", delete=False, dir=path.parent) as fp:
            tmp_path = Path(fp.name)
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 1. Swift & Frontend Build Resolution
# ---------------------------------------------------------------------------


def resolve_swift_binary(pkg_dir: Path, binary_name: str) -> Path | None:
    """Locate a compiled Swift release binary across SwiftPM and SwiftBuild layouts."""
    candidates = (
        pkg_dir / ".build" / "release" / binary_name,
        pkg_dir / ".build" / "out" / "Products" / "Release" / binary_name,
        pkg_dir / ".build" / "arm64-apple-macosx" / "release" / binary_name,
        pkg_dir / ".build" / "x86_64-apple-macosx" / "release" / binary_name,
        pkg_dir / ".build" / "apple" / "Products" / "Release" / binary_name,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def ensure_swift_binary(pkg_dir: Path, binary_name: str, *, skip_build: bool) -> Path:
    if not (pkg_dir / "Package.swift").is_file():
        raise FileNotFoundError(
            f"Swift package not found at {pkg_dir} (missing Package.swift for {binary_name})."
        )

    existing = resolve_swift_binary(pkg_dir, binary_name)
    if skip_build:
        if existing is not None:
            _log(f"Using prebuilt Swift binary: {existing}")
            return existing
        raise FileNotFoundError(
            f"--skip-swift-build was set, but release binary '{binary_name}' was not found under {pkg_dir / '.build'}. "
            f"Run without --skip-swift-build or execute `swift build -c release` in {pkg_dir}."
        )

    swift_bin = _locate_tool("swift", ("/usr/bin/swift",))
    if not swift_bin:
        raise FileNotFoundError("Swift toolchain (`swift`) not found. Install Xcode Command Line Tools.")

    _log(f"Building Swift release target `{binary_name}` in {pkg_dir} ...")
    _run([swift_bin, "build", "-c", "release"], cwd=pkg_dir)

    built = resolve_swift_binary(pkg_dir, binary_name)
    if built is None:
        raise FileNotFoundError(
            f"`swift build -c release` succeeded in {pkg_dir}, but `{binary_name}` was not found in expected .build paths."
        )
    _log(f"Built Swift binary: {built} ({_format_size(built.stat().st_size)})")
    return built


def ensure_frontend_dist(*, skip_build: bool) -> Path:
    index_html = FRONTEND_DIST_DIR / "index.html"
    if skip_build:
        if index_html.is_file():
            _log(f"Using prebuilt frontend assets: {FRONTEND_DIST_DIR}")
            return FRONTEND_DIST_DIR
        raise FileNotFoundError(
            f"--skip-frontend-build was set, but {index_html} does not exist. "
            f"Run without --skip-frontend-build or execute `pnpm build` in {FRONTEND_DIR}."
        )

    pnpm_bin = _locate_tool(
        "pnpm",
        (
            str(Path.home() / ".local" / "bin" / "pnpm"),
            "/opt/homebrew/bin/pnpm",
            "/usr/local/bin/pnpm",
        ),
    )
    if not pnpm_bin:
        raise FileNotFoundError("`pnpm` not found in PATH (~/.local/bin, /opt/homebrew/bin). Cannot build frontend.")

    _log(f"Building frontend PWA assets in {FRONTEND_DIR} ...")
    _run([pnpm_bin, "build"], cwd=FRONTEND_DIR)

    if not index_html.is_file():
        raise FileNotFoundError(f"Frontend build completed, but {index_html} is missing.")
    _log(f"Frontend build ready: {FRONTEND_DIST_DIR}")
    return FRONTEND_DIST_DIR


# ---------------------------------------------------------------------------
# 2. Multi-Resolution AppIcon.icns Generator (Pillow + /usr/bin/iconutil)
# ---------------------------------------------------------------------------


def _lerp_color(
    c1: tuple[int, ...], c2: tuple[int, ...], t: float
) -> tuple[int, ...]:
    t = max(0.0, min(1.0, t))
    return tuple(int(round(a + (b - a) * t)) for a, b in zip(c1, c2))


def _sample_stops(
    t: float, stops: tuple[tuple[float, tuple[int, ...]], ...]
) -> tuple[int, ...]:
    if t <= stops[0][0]:
        return stops[0][1]
    for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
        if t <= p1:
            span = max(1e-6, p1 - p0)
            return _lerp_color(c0, c1, (t - p0) / span)
    return stops[-1][1]


def _make_diagonal_gradient(
    size: int,
    stops: tuple[tuple[float, tuple[int, int, int]], ...],
) -> Image.Image:
    from PIL import Image

    grid = min(size, 192)
    denom = max(1, 2 * (grid - 1))
    lut = [_sample_stops(i / denom, stops) for i in range(denom + 1)]
    raw = bytearray(grid * grid * 3)
    idx = 0
    for y in range(grid):
        for x in range(grid):
            r, g, b = lut[x + y]
            raw[idx] = r
            raw[idx + 1] = g
            raw[idx + 2] = b
            idx += 3
    img = Image.frombytes("RGB", (grid, grid), bytes(raw))
    if grid != size:
        img = img.resize((size, size), Image.Resampling.BICUBIC)
    return img.convert("RGBA")


def _make_radial_glow(
    size: int,
    center: tuple[float, float],
    radius: float,
    stops: tuple[tuple[float, tuple[int, int, int, int]], ...],
) -> Image.Image:
    from PIL import Image

    grid = min(size, 192)
    scale = grid / float(size)
    cx = center[0] * scale
    cy = center[1] * scale
    rad = max(1e-6, radius * scale)
    raw = bytearray(grid * grid * 4)
    idx = 0
    for y in range(grid):
        dy = y - cy
        dy2 = dy * dy
        for x in range(grid):
            dx = x - cx
            t = math.sqrt(dx * dx + dy2) / rad
            if t >= 1.0:
                idx += 4
                continue
            r, g, b, a = _sample_stops(t, stops)
            raw[idx] = r
            raw[idx + 1] = g
            raw[idx + 2] = b
            raw[idx + 3] = a
            idx += 4
    img = Image.frombytes("RGBA", (grid, grid), bytes(raw))
    if grid != size:
        img = img.resize((size, size), Image.Resampling.BICUBIC)
    return img


def render_airdesk_icon(canvas_size: int = 2048, *, compact: bool = False) -> Image.Image:
    """Render supersampled AirDesk macOS squircle icon with obsidian backdrop,
    luminous aurora ring (#7dd3fc -> #a78bfa -> #38bdf8), and central pearl glow."""
    try:
        from PIL import Image, ImageChops, ImageDraw, ImageFilter
    except ImportError as exc:
        raise RuntimeError(
            "Pillow (`PIL`) is required to generate AppIcon.icns. "
            "Run this script with `/Volumes/ZHITAI/AirDesk-Mac/backend/.venv/bin/python` or install `pillow`."
        ) from exc

    s = canvas_size
    # Standard macOS Big Sur / Sequoia icon grid (~824/1024 body); slightly tighter for tiny sizes.
    margin = int(round(s * (0.062 if compact else 0.098)))
    body_size = s - 2 * margin
    corner_radius = int(round(body_size * 0.2237))
    body_box = (margin, margin, margin + body_size - 1, margin + body_size - 1)
    cx = s / 2.0
    cy = s / 2.0

    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    # 1. Soft macOS icon drop shadow beneath the squircle
    if not compact:
        shadow_mask = Image.new("L", (s, s), 0)
        shadow_draw = ImageDraw.Draw(shadow_mask)
        shadow_offset_y = int(round(s * 0.022))
        shadow_inset = int(round(s * 0.008))
        shadow_box = (
            body_box[0] + shadow_inset,
            body_box[1] + shadow_offset_y,
            body_box[2] - shadow_inset,
            body_box[3] + shadow_offset_y,
        )
        shadow_draw.rounded_rectangle(shadow_box, radius=corner_radius, fill=108)
        shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(radius=s * 0.028))
        shadow_layer = Image.new("RGBA", (s, s), (0, 0, 0, 255))
        shadow_layer.putalpha(shadow_mask)
        canvas = Image.alpha_composite(canvas, shadow_layer)

    # 2. Squircle clip mask
    squircle_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(squircle_mask).rounded_rectangle(body_box, radius=corner_radius, fill=255)

    # 3. Obsidian dark diagonal gradient (#141824 -> #0c101a -> #07080b) + cool ambient sheen
    obsidian = _make_diagonal_gradient(
        s,
        (
            (0.0, (24, 30, 46)),
            (0.42, (16, 20, 32)),
            (1.0, (7, 8, 11)),
        ),
    )
    ambient_top = _make_radial_glow(
        s,
        center=(cx - body_size * 0.14, cy - body_size * 0.22),
        radius=body_size * 0.72,
        stops=(
            (0.0, (125, 211, 252, 28)),
            (0.48, (167, 139, 250, 14)),
            (1.0, (7, 8, 11, 0)),
        ),
    )
    obsidian = Image.alpha_composite(obsidian, ambient_top)

    # 4. Luminous Aurora Ring (#7dd3fc -> #a78bfa -> #38bdf8)
    # Map stops to the ring's diagonal span (~0.24..0.76 of canvas) so all three aurora hues shine vividly.
    aurora_grad = _make_diagonal_gradient(
        s,
        (
            (0.24, (125, 211, 252)),  # #7dd3fc
            (0.50, (167, 139, 250)),  # #a78bfa
            (0.76, (56, 189, 248)),   # #38bdf8
        ),
    )

    ring_radius = body_size * (0.295 if compact else 0.285)
    ring_stroke = body_size * (0.072 if compact else 0.056)
    outer_r = ring_radius + ring_stroke / 2.0
    inner_r = max(1.0, ring_radius - ring_stroke / 2.0)

    ring_mask = Image.new("L", (s, s), 0)
    ring_draw = ImageDraw.Draw(ring_mask)
    ring_draw.ellipse(
        (cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r),
        fill=255,
    )
    ring_draw.ellipse(
        (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
        fill=0,
    )

    # Wide atmospheric aurora bloom + tighter luminous ring glow
    wide_glow_mask = ring_mask.filter(ImageFilter.GaussianBlur(radius=body_size * 0.095))
    wide_glow_mask = wide_glow_mask.point(lambda p: int(p * 0.44))
    wide_glow = aurora_grad.copy()
    wide_glow.putalpha(wide_glow_mask)
    obsidian = Image.alpha_composite(obsidian, wide_glow)

    tight_glow_mask = ring_mask.filter(ImageFilter.GaussianBlur(radius=body_size * 0.032))
    tight_glow_mask = tight_glow_mask.point(lambda p: int(p * 0.62))
    tight_glow = aurora_grad.copy()
    tight_glow.putalpha(tight_glow_mask)
    obsidian = Image.alpha_composite(obsidian, tight_glow)

    # Crisp primary aurora ring
    crisp_ring_alpha = ring_mask.point(lambda p: int(p * 0.96))
    crisp_ring = aurora_grad.copy()
    crisp_ring.putalpha(crisp_ring_alpha)
    obsidian = Image.alpha_composite(obsidian, crisp_ring)

    # Subtle optical inner highlight core along ring centerline
    core_stroke = max(1.0, ring_stroke * 0.26)
    core_outer = ring_radius + core_stroke / 2.0
    core_inner = max(1.0, ring_radius - core_stroke / 2.0)
    core_mask = Image.new("L", (s, s), 0)
    core_draw = ImageDraw.Draw(core_mask)
    core_draw.ellipse((cx - core_outer, cy - core_outer, cx + core_outer, cy + core_outer), fill=88)
    core_draw.ellipse((cx - core_inner, cy - core_inner, cx + core_inner, cy + core_inner), fill=0)
    core_mask = core_mask.filter(ImageFilter.GaussianBlur(radius=max(1.0, ring_stroke * 0.14)))
    core_layer = Image.new("RGBA", (s, s), (240, 249, 255, 255))
    core_layer.putalpha(core_mask)
    obsidian = Image.alpha_composite(obsidian, core_layer)

    # 5. Central Pearl Glow
    pearl_r = body_size * (0.102 if compact else 0.088)
    pearl_halo = _make_radial_glow(
        s,
        center=(cx, cy),
        radius=body_size * 0.21,
        stops=(
            (0.0, (226, 232, 240, 145)),
            (0.38, (167, 139, 250, 72)),
            (0.72, (125, 211, 252, 24)),
            (1.0, (56, 189, 248, 0)),
        ),
    )
    obsidian = Image.alpha_composite(obsidian, pearl_halo)

    pearl_fill = _make_radial_glow(
        s,
        center=(cx - pearl_r * 0.24, cy - pearl_r * 0.24),
        radius=pearl_r * 1.38,
        stops=(
            (0.0, (255, 255, 255, 255)),
            (0.52, (232, 238, 248, 248)),
            (1.0, (191, 208, 230, 238)),
        ),
    )
    pearl_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(pearl_mask).ellipse(
        (cx - pearl_r, cy - pearl_r, cx + pearl_r, cy + pearl_r),
        fill=246,
    )
    pearl_alpha = ImageChops.multiply(pearl_fill.getchannel("A"), pearl_mask)
    pearl_fill.putalpha(pearl_alpha)
    obsidian = Image.alpha_composite(obsidian, pearl_fill)

    # 6. Subtle glass inner rim stroke so dark icon pops cleanly on dark mode backgrounds
    rim_stroke = max(2, int(round(body_size * 0.0055)))
    rim_outer = Image.new("L", (s, s), 0)
    ImageDraw.Draw(rim_outer).rounded_rectangle(body_box, radius=corner_radius, fill=255)
    inner_box = (
        body_box[0] + rim_stroke,
        body_box[1] + rim_stroke,
        body_box[2] - rim_stroke,
        body_box[3] - rim_stroke,
    )
    rim_inner = Image.new("L", (s, s), 0)
    ImageDraw.Draw(rim_inner).rounded_rectangle(
        inner_box,
        radius=max(1, corner_radius - rim_stroke),
        fill=255,
    )
    rim_mask = ImageChops.subtract(rim_outer, rim_inner)
    rim_grad = _make_diagonal_gradient(
        s,
        (
            (0.0, (226, 238, 252)),
            (0.5, (148, 163, 184)),
            (1.0, (125, 211, 252)),
        ),
    )
    rim_grad.putalpha(rim_mask.point(lambda p: int(p * 0.22)))
    obsidian = Image.alpha_composite(obsidian, rim_grad)

    # Clip composed obsidian body cleanly into squircle and composite onto shadow canvas
    body_alpha = ImageChops.multiply(obsidian.getchannel("A"), squircle_mask)
    obsidian.putalpha(body_alpha)
    canvas = Image.alpha_composite(canvas, obsidian)
    return canvas


def generate_app_icon(output_icns: Path) -> Path:
    """Generate multi-resolution AppIcon.icns via Pillow + /usr/bin/iconutil."""
    from PIL import Image

    iconutil_bin = "/usr/bin/iconutil"
    if not Path(iconutil_bin).is_file():
        raise FileNotFoundError(f"Required macOS tool not found: {iconutil_bin}")

    _log("Rendering supersampled AirDesk icons (16..1024px) ...")
    master_hi = render_airdesk_icon(2048, compact=False)
    master_compact = render_airdesk_icon(512, compact=True)

    output_icns.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="airdesk-icon-") as tmp_dir:
        iconset_dir = Path(tmp_dir) / "AppIcon.iconset"
        iconset_dir.mkdir(parents=True, exist_ok=True)

        cache: dict[int, Image.Image] = {}
        for filename, px in ICONSET_SPECS:
            if px not in cache:
                src = master_compact if px <= 32 else master_hi
                cache[px] = src.resize((px, px), Image.Resampling.LANCZOS)
            cache[px].save(iconset_dir / filename, format="PNG", optimize=True)

        _run([iconutil_bin, "-c", "icns", str(iconset_dir), "-o", str(output_icns)])

    if not output_icns.is_file() or output_icns.stat().st_size == 0:
        raise RuntimeError(f"iconutil failed to create non-empty ICNS at {output_icns}")
    _log(f"Generated AppIcon.icns: {output_icns} ({_format_size(output_icns.stat().st_size)})")
    return output_icns


# ---------------------------------------------------------------------------
# 3. Info.plist Generation
# ---------------------------------------------------------------------------


def build_info_plist(version: str) -> dict[str, object]:
    return {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": APP_NAME,
        "CFBundleExecutable": EXECUTABLE_NAME,
        "CFBundleIconFile": "AppIcon",
        "CFBundleIdentifier": BUNDLE_IDENTIFIER,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "LSMinimumSystemVersion": "13.0",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSLocalNetworkUsageDescription": (
            "AirDesk 需要本地网络权限以通过隔空直连（AWDL）或局域网连接你的 iPad / 平板伴侣屏。"
        ),
        "NSBonjourServices": ["_airdesk._tcp"],
        "NSAppleEventsUsageDescription": (
            "AirDesk 需要自动化权限以读取 Apple Music / Spotify 正在播放的曲目与控制播放。"
        ),
    }


def write_info_plist(dest: Path, version: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    plist_bytes = plistlib.dumps(build_info_plist(version), fmt=plistlib.FMT_XML, sort_keys=True)
    _atomic_write_bytes(dest, plist_bytes, mode=0o644)
    return dest


# ---------------------------------------------------------------------------
# 4. Bundle Payload Copy, Code Signing & Verification
# ---------------------------------------------------------------------------


def copy_clean_backend(src_backend: Path, dst_backend: Path) -> int:
    """Copy clean backend Python runtime files (*.py, collectors/*.py, requirements.txt)."""
    copied = 0
    for dirpath, dirnames, filenames in os.walk(src_backend):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in BACKEND_EXCLUDED_DIRS
            and not d.startswith(".")
            and not d.endswith(".egg-info")
        )
        rel_dir = Path(dirpath).relative_to(src_backend)
        for filename in sorted(filenames):
            if not (filename.endswith(".py") or filename == "requirements.txt"):
                continue
            src_file = Path(dirpath) / filename
            dst_file = dst_backend / rel_dir / filename
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            copied += 1

    for required in ("main.py", "requirements.txt"):
        if not (dst_backend / required).is_file():
            raise FileNotFoundError(f"Expected backend file missing after clean copy: {dst_backend / required}")
    return copied


def copy_app_payload(app_payload_dir: Path, *, frontend_dist: Path) -> None:
    # backend/
    backend_count = copy_clean_backend(BACKEND_DIR, app_payload_dir / "backend")
    _log(f"Copied clean backend payload ({backend_count} files)")

    # frontend/dist/
    dst_frontend_dist = app_payload_dir / "frontend" / "dist"
    shutil.copytree(
        frontend_dist,
        dst_frontend_dist,
        ignore=shutil.ignore_patterns(".DS_Store"),
    )
    if not (dst_frontend_dist / "index.html").is_file():
        raise FileNotFoundError(f"Copied frontend dist is missing index.html: {dst_frontend_dist}")
    _log(f"Copied frontend/dist payload ({_format_size(_dir_size(dst_frontend_dist))})")

    # scripts/
    dst_scripts = app_payload_dir / "scripts"
    dst_scripts.mkdir(parents=True, exist_ok=True)
    for script_name in BUNDLED_SCRIPTS:
        src_script = SCRIPTS_DIR / script_name
        if not src_script.is_file():
            raise FileNotFoundError(f"Required script missing: {src_script}")
        shutil.copy2(src_script, dst_scripts / script_name)
    _log(f"Copied scripts payload: {', '.join(BUNDLED_SCRIPTS)}")

    # android-shell/dist/AirDesk.apk (optional)
    if ANDROID_APK_PATH.is_file():
        dst_apk = app_payload_dir / "android-shell" / "dist" / ANDROID_APK_PATH.name
        dst_apk.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ANDROID_APK_PATH, dst_apk)
        _log(f"Copied optional Android shell APK: {dst_apk.name} ({_format_size(dst_apk.stat().st_size)})")
    else:
        _log(f"Optional Android APK not present at {ANDROID_APK_PATH}; skipping.")


def strip_all_xattrs(target: Path) -> None:
    """Clear FinderInfo/resource-fork/provenance detritus so codesign always succeeds."""
    xattr_bin = "/usr/bin/xattr"
    if Path(xattr_bin).is_file():
        subprocess.run(
            [xattr_bin, "-cr", str(target)],
            check=False,
            capture_output=True,
            text=True,
        )


def strip_quarantine(target: Path) -> None:
    """Strip any com.apple.quarantine extended attribute recursively."""
    xattr_bin = "/usr/bin/xattr"
    if Path(xattr_bin).is_file():
        subprocess.run(
            [xattr_bin, "-dr", "com.apple.quarantine", str(target)],
            check=False,
            capture_output=True,
            text=True,
        )


def sign_and_verify_bundle(app_path: Path) -> None:
    """Ad-hoc sign nested bridge + AirDesk.app and verify Info.plist and signature."""
    codesign_bin = "/usr/bin/codesign"
    plutil_bin = "/usr/bin/plutil"

    strip_all_xattrs(app_path)

    bridge_bin = app_path / "Contents" / "Resources" / "bin" / BRIDGE_BINARY_NAME
    if not bridge_bin.is_file():
        raise FileNotFoundError(f"Missing bundled AWDL bridge binary: {bridge_bin}")

    _log("Signing bundled airdesk-awdl-bridge helper ...")
    _run(
        [
            codesign_bin,
            "--force",
            "--sign",
            "-",
            "--identifier",
            BRIDGE_IDENTIFIER,
            str(bridge_bin),
        ]
    )

    _log(f"Signing macOS app bundle {app_path} ...")
    _run(
        [
            codesign_bin,
            "--force",
            "--deep",
            "--sign",
            "-",
            "--identifier",
            BUNDLE_IDENTIFIER,
            str(app_path),
        ]
    )

    verify_bundle(app_path, plutil_bin=plutil_bin, codesign_bin=codesign_bin)


def verify_bundle(
    app_path: Path,
    *,
    plutil_bin: str = "/usr/bin/plutil",
    codesign_bin: str = "/usr/bin/codesign",
) -> None:
    info_plist = app_path / "Contents" / "Info.plist"
    _run([plutil_bin, "-lint", str(info_plist)])
    _run([codesign_bin, "--verify", "--deep", "--strict", str(app_path)])


def _atomic_replace_dir(src_dir: Path, dst_dir: Path) -> None:
    """Atomically swap src_dir into dst_dir on the same filesystem with rollback."""
    backup_dir: Path | None = None
    if dst_dir.exists() or dst_dir.is_symlink():
        backup_dir = dst_dir.parent / f".{dst_dir.name}.old.{os.getpid()}"
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        os.rename(dst_dir, backup_dir)
    try:
        os.rename(src_dir, dst_dir)
    except Exception:
        if backup_dir is not None and backup_dir.exists() and not dst_dir.exists():
            os.rename(backup_dir, dst_dir)
        raise
    else:
        if backup_dir is not None and backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)


def build_app_bundle(
    *,
    output_path: Path,
    version: str,
    skip_swift_build: bool,
    skip_frontend_build: bool,
) -> Path:
    output_path = output_path.expanduser().resolve()
    if output_path.suffix != ".app":
        raise ValueError(f"--output path must end with '.app', got: {output_path}")

    app_binary = ensure_swift_binary(MAC_APP_PKG_DIR, EXECUTABLE_NAME, skip_build=skip_swift_build)
    bridge_binary = ensure_swift_binary(BRIDGE_PKG_DIR, BRIDGE_BINARY_NAME, skip_build=skip_swift_build)
    frontend_dist = ensure_frontend_dist(skip_build=skip_frontend_build)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    staging_parent = Path(tempfile.mkdtemp(prefix=".airdesk-bundle-", dir=output_path.parent))
    try:
        staging_app = staging_parent / output_path.name
        contents_dir = staging_app / "Contents"
        macos_dir = contents_dir / "MacOS"
        resources_dir = contents_dir / "Resources"
        bin_dir = resources_dir / "bin"
        app_payload_dir = resources_dir / "app"

        for d in (macos_dir, bin_dir, app_payload_dir):
            d.mkdir(parents=True, exist_ok=True)

        # Info.plist
        write_info_plist(contents_dir / "Info.plist", version=version)

        # Main executable
        dst_app_bin = macos_dir / EXECUTABLE_NAME
        shutil.copy2(app_binary, dst_app_bin)
        os.chmod(dst_app_bin, 0o755)

        # AWDL bridge binary
        dst_bridge_bin = bin_dir / BRIDGE_BINARY_NAME
        shutil.copy2(bridge_binary, dst_bridge_bin)
        os.chmod(dst_bridge_bin, 0o755)

        # Multi-resolution AppIcon.icns
        generate_app_icon(resources_dir / "AppIcon.icns")

        # Bundled app payload
        copy_app_payload(app_payload_dir, frontend_dist=frontend_dist)

        # Sign & verify in staging before touching existing output
        sign_and_verify_bundle(staging_app)

        # Atomic replace into final destination and re-verify
        _atomic_replace_dir(staging_app, output_path)
        verify_bundle(output_path)
    finally:
        shutil.rmtree(staging_parent, ignore_errors=True)

    _log(f"Built & verified bundle: {output_path} ({_format_size(_dir_size(output_path))})")
    return output_path


# ---------------------------------------------------------------------------
# 5. DMG Packaging
# ---------------------------------------------------------------------------


def create_dmg(app_path: Path, dmg_path: Path) -> Path:
    hdiutil_bin = "/usr/bin/hdiutil"
    ditto_bin = "/usr/bin/ditto"
    if not Path(hdiutil_bin).is_file():
        raise FileNotFoundError(f"Required macOS tool not found: {hdiutil_bin}")

    dmg_path = dmg_path.expanduser().resolve()
    dmg_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="airdesk-dmg-") as tmp_dir:
        staging_dir = Path(tmp_dir) / APP_NAME
        staging_dir.mkdir(parents=True, exist_ok=True)

        dst_app = staging_dir / app_path.name
        _run([ditto_bin, str(app_path), str(dst_app)])
        (staging_dir / "Applications").symlink_to("/Applications")

        _log(f"Creating compressed drag-to-Applications DMG: {dmg_path} ...")
        _run(
            [
                hdiutil_bin,
                "create",
                "-volname",
                APP_NAME,
                "-srcfolder",
                str(staging_dir),
                "-ov",
                "-format",
                "UDZO",
                str(dmg_path),
            ]
        )

    if not dmg_path.is_file() or dmg_path.stat().st_size == 0:
        raise RuntimeError(f"hdiutil did not produce a valid DMG at {dmg_path}")
    _log(f"Created DMG: {dmg_path} ({_format_size(dmg_path.stat().st_size)})")
    return dmg_path


# ---------------------------------------------------------------------------
# 6. Install to /Applications + Internal-Disk Venv + Seamless Data Migration
# ---------------------------------------------------------------------------


def _probe_python_version(python_bin: Path) -> tuple[int, int] | None:
    try:
        proc = subprocess.run(
            [str(python_bin), "-c", "import sys; print(sys.version_info.major, sys.version_info.minor)"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        parts = proc.stdout.strip().split()
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def _is_external_volume_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return str(resolved).startswith("/Volumes/")


def find_internal_python(min_version: tuple[int, int] = (3, 11)) -> str:
    """Find an internal-disk Python >= 3.11 interpreter (never inside /Volumes/*)."""
    candidates: list[Path] = [
        Path("/opt/homebrew/bin/python3"),
        Path("/opt/homebrew/bin/python3.14"),
        Path("/opt/homebrew/bin/python3.13"),
        Path("/opt/homebrew/bin/python3.12"),
        Path("/opt/homebrew/bin/python3.11"),
        Path("/usr/local/bin/python3"),
        Path("/Library/Frameworks/Python.framework/Versions/Current/bin/python3"),
    ]

    # Also inspect resolved base interpreter of current Python (e.g., Homebrew python behind a venv)
    for raw in (getattr(sys, "_base_executable", None), sys.executable):
        if raw:
            candidates.append(Path(raw).resolve())

    which_py = _locate_tool("python3")
    if which_py:
        candidates.append(Path(which_py))

    seen: set[Path] = set()
    for candidate in candidates:
        if not candidate.exists():
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if _is_external_volume_path(resolved):
            continue
        if not (resolved.is_file() and os.access(resolved, os.X_OK)):
            continue
        ver = _probe_python_version(resolved)
        if ver is not None and ver >= min_version:
            _log(f"Selected internal-disk Python {ver[0]}.{ver[1]}: {resolved}")
            return str(resolved)

    raise RuntimeError(
        f"No internal-disk Python >= {min_version[0]}.{min_version[1]} found (external /Volumes/* interpreters are excluded). "
        "Install Python 3.11+ via Homebrew (`brew install python`) and retry."
    )


def _venv_python_is_healthy_internal(venv_python: Path, min_version: tuple[int, int] = (3, 11)) -> bool:
    if not venv_python.exists():
        return False
    if _is_external_volume_path(venv_python):
        return False
    ver = _probe_python_version(venv_python)
    return ver is not None and ver >= min_version


def ensure_runtime_venv(venv_dir: Path, requirements_txt: Path) -> Path:
    """Initialize internal-disk Python runtime venv at ~/Library/Application Support/AirDesk/venv."""
    if not requirements_txt.is_file():
        raise FileNotFoundError(f"Backend requirements.txt not found: {requirements_txt}")

    venv_dir.parent.mkdir(parents=True, exist_ok=True)
    venv_python = venv_dir / "bin" / "python"

    # Recreate if existing venv is broken or linked to an external SSD (/Volumes/*)
    if venv_dir.exists() and not _venv_python_is_healthy_internal(venv_python):
        _log(f"Replacing unhealthy or external-volume venv at {venv_dir} ...")
        shutil.rmtree(venv_dir)

    base_python = find_internal_python()
    uv_bin = _locate_tool(
        "uv",
        (
            str(Path.home() / ".local" / "bin" / "uv"),
            "/opt/homebrew/bin/uv",
            "/usr/local/bin/uv",
        ),
    )

    installed_via_uv = False
    if uv_bin:
        try:
            if not venv_python.exists():
                _log(f"Creating internal-disk runtime venv with uv: {venv_dir}")
                _run([uv_bin, "venv", "--python", base_python, str(venv_dir)])
            _log(f"Installing runtime dependencies via uv from {requirements_txt} ...")
            _run(
                [
                    uv_bin,
                    "pip",
                    "install",
                    "--python",
                    str(venv_python),
                    "-r",
                    str(requirements_txt),
                ]
            )
            installed_via_uv = True
        except subprocess.CalledProcessError as exc:
            _log(f"uv runtime setup failed (exit {exc.returncode}); falling back to python3 -m venv + pip ...")

    if not installed_via_uv:
        pip_bin = venv_dir / "bin" / "pip"
        if not venv_python.exists() or not pip_bin.exists():
            if venv_dir.exists():
                shutil.rmtree(venv_dir)
            _log(f"Creating internal-disk runtime venv with python3 -m venv: {venv_dir}")
            _run([base_python, "-m", "venv", str(venv_dir)])
        _log(f"Installing runtime dependencies via pip from {requirements_txt} ...")
        _run([str(venv_python), "-m", "pip", "install", "-r", str(requirements_txt)])

    if _is_external_volume_path(venv_python):
        raise RuntimeError(
            f"Runtime venv interpreter unexpectedly resolves to an external volume: {venv_python.resolve()}"
        )

    _run([str(venv_python), "-c", RUNTIME_IMPORT_CHECK])
    _log(f"Internal-disk runtime venv ready: {venv_dir}")
    return venv_python


def migrate_user_data(
    legacy_cache_dir: Path = LEGACY_CACHE_DIR,
    app_support_dir: Path = APP_SUPPORT_DIR,
) -> list[str]:
    """Migrate lan_pin.txt (and settings.json) into Application Support if absent."""
    app_support_dir.mkdir(parents=True, exist_ok=True)
    migrated: list[str] = []

    for filename, mode in (("lan_pin.txt", 0o600), ("settings.json", 0o600)):
        src = legacy_cache_dir / filename
        dst = app_support_dir / filename
        if src.is_file() and not dst.exists():
            _atomic_write_bytes(dst, src.read_bytes(), mode=mode)
            migrated.append(filename)
            _log(f"Migrated {filename}: {src} -> {dst}")
        elif dst.exists():
            _log(f"Preserved existing {filename} at {dst}")

    return migrated


def install_app_bundle(
    built_app: Path,
    *,
    install_path: Path = INSTALL_APP_PATH,
    app_support_dir: Path = APP_SUPPORT_DIR,
    legacy_cache_dir: Path = LEGACY_CACHE_DIR,
) -> Path:
    """Atomically install AirDesk.app to /Applications, initialize runtime venv, and migrate user data."""
    ditto_bin = "/usr/bin/ditto"
    install_path = install_path.expanduser()
    install_parent = install_path.parent

    if not os.access(install_parent, os.W_OK):
        raise PermissionError(
            f"Cannot write to {install_parent}. Check directory permissions or copy {built_app} manually."
        )

    staging_dest = install_parent / f".{install_path.name}.new.{os.getpid()}"
    if staging_dest.exists():
        shutil.rmtree(staging_dest)

    try:
        _log(f"Copying {built_app} -> {staging_dest} (preserving permissions & symlinks) ...")
        _run([ditto_bin, str(built_app), str(staging_dest)])
        strip_quarantine(staging_dest)
        verify_bundle(staging_dest)

        _log(f"Atomically installing into {install_path} ...")
        _atomic_replace_dir(staging_dest, install_path)
    except Exception:
        shutil.rmtree(staging_dest, ignore_errors=True)
        raise

    strip_quarantine(install_path)
    verify_bundle(install_path)
    _log(f"Installed & verified: {install_path}")

    # Prepare logs dir & internal-disk Python runtime venv
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    bundled_requirements = install_path / "Contents" / "Resources" / "app" / "backend" / "requirements.txt"
    requirements_txt = bundled_requirements if bundled_requirements.is_file() else (BACKEND_DIR / "requirements.txt")
    ensure_runtime_venv(app_support_dir / "venv", requirements_txt)

    # Migrate LAN PIN and settings so already-paired iPads reconnect seamlessly
    migrate_user_data(legacy_cache_dir=legacy_cache_dir, app_support_dir=app_support_dir)
    return install_path


# ---------------------------------------------------------------------------
# 7. CLI Entrypoint
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build, ad-hoc sign, optionally package (.dmg), and install native macOS AirDesk.app.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Output .app bundle path (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help=(
            "Atomically install AirDesk.app to /Applications/AirDesk.app, initialize the internal-disk "
            "Python runtime venv at ~/Library/Application Support/AirDesk/venv, and migrate lan_pin.txt / settings.json."
        ),
    )
    parser.add_argument(
        "--dmg",
        action="store_true",
        help=f"Also create a drag-to-Applications compressed DMG (default: <output_dir>/{DEFAULT_DMG_FILENAME}).",
    )
    parser.add_argument(
        "--skip-swift-build",
        action="store_true",
        help="Skip running `swift build -c release` if AirDesk & airdesk-awdl-bridge binaries already exist.",
    )
    parser.add_argument(
        "--skip-frontend-build",
        action="store_true",
        help="Skip running `pnpm build` if frontend/dist/index.html already exists.",
    )
    parser.add_argument(
        "--version",
        default=DEFAULT_VERSION,
        help=f"Bundle CFBundleShortVersionString & CFBundleVersion (default: {DEFAULT_VERSION}).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if sys.platform != "darwin":
        print("[build_macos_app] Error: macOS (.app / iconutil / codesign / hdiutil) is required.", file=sys.stderr)
        return 1

    built_app = build_app_bundle(
        output_path=args.output,
        version=args.version,
        skip_swift_build=args.skip_swift_build,
        skip_frontend_build=args.skip_frontend_build,
    )

    if args.dmg:
        dmg_path = built_app.parent / DEFAULT_DMG_FILENAME
        create_dmg(built_app, dmg_path)

    if args.install:
        install_app_bundle(built_app)

    _log("All requested macOS packaging steps completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
