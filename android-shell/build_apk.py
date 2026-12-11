from __future__ import annotations

import getpass
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

SHELL_DIR = Path(__file__).resolve().parent
ROOT_DIR = SHELL_DIR.parent


def _resolve_sdk_dir() -> Path:
    for var in ('ANDROID_HOME', 'ANDROID_SDK_ROOT'):
        if val := os.getenv(var, '').strip():
            candidate = Path(val)
            if candidate.is_dir():
                return candidate
    macos_sdk = Path.home() / 'Library' / 'Android' / 'sdk'
    if macos_sdk.is_dir():
        return macos_sdk
    return ROOT_DIR / 'backend' / 'tools' / 'android-sdk'


def _latest_subdir(parent: Path, preferred: str) -> Path:
    direct = parent / preferred
    if direct.is_dir():
        return direct
    if parent.is_dir():
        dirs = sorted((p for p in parent.iterdir() if p.is_dir()), reverse=True)
        if dirs:
            return dirs[0]
    return direct


SDK_DIR = _resolve_sdk_dir()
BUILD_TOOLS = _latest_subdir(SDK_DIR / 'build-tools', '34.0.0')
ANDROID_JAR = _latest_subdir(SDK_DIR / 'platforms', 'android-34') / 'android.jar'
DIST_APK = SHELL_DIR / 'dist' / 'AirDesk.apk'
KEYSTORE = SHELL_DIR / '.keystore' / 'airdesk.jks'
KEY_ALIAS = os.getenv('AIRDESK_KEY_ALIAS', 'airdesk').strip() or 'airdesk'


def _get_keystore_pass() -> str:
    if pw := os.getenv('AIRDESK_KEYSTORE_PASS', '').strip():
        return pw
    if sys.stdin.isatty():
        entered = getpass.getpass('Enter keystore password (min 6 chars): ').strip()
        if len(entered) >= 6:
            return entered
    raise RuntimeError('Set AIRDESK_KEYSTORE_PASS (>= 6 chars) before building a signed APK.')


def _redact(cmd: list[str]) -> list[str]:
    out: list[str] = []
    hide_next = False
    for part in cmd:
        text = str(part)
        if hide_next:
            out.append('***')
            hide_next = False
        elif text in ('-storepass', '-keypass', '--ks-pass', '--key-pass'):
            out.append(text)
            hide_next = True
        elif text.startswith('pass:'):
            out.append('pass:***')
        else:
            out.append(text)
    return out


def _run(cmd: list[str], cwd: Path = SHELL_DIR) -> None:
    print('+', ' '.join(_redact(cmd)))
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors='replace')
    if res.returncode != 0:
        if res.stdout:
            print(res.stdout)
        if res.stderr:
            print(res.stderr, file=sys.stderr)
        raise RuntimeError(f'Command failed ({res.returncode}): {cmd[0]}')


def _render_app_icon(size: int) -> Image.Image:
    # Supersample 3x for razor-sharp launcher icon on MatePad Air 3x display.
    canvas = size * 3
    img = Image.new('RGBA', (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = int(canvas * 0.04)
    radius = int(canvas * 0.22)
    draw.rounded_rectangle(
        (pad, pad, canvas - pad, canvas - pad),
        radius=radius,
        fill='#0b0d13',
        outline='#263147',
        width=max(2, canvas // 48),
    )
    # Soft inner ambient halo
    glow_pad = int(canvas * 0.18)
    draw.ellipse((glow_pad, int(canvas * 0.12), canvas - glow_pad, int(canvas * 0.72)), fill=(78, 134, 214, 28))
    # Signature tapered rising arch "A"
    w = max(4, int(canvas * 0.07))
    pts = [
        (int(canvas * 0.23), int(canvas * 0.73)),
        (int(canvas * 0.37), int(canvas * 0.40)),
        (int(canvas * 0.44), int(canvas * 0.28)),
        (int(canvas * 0.50), int(canvas * 0.24)),
        (int(canvas * 0.56), int(canvas * 0.28)),
        (int(canvas * 0.63), int(canvas * 0.40)),
        (int(canvas * 0.77), int(canvas * 0.73)),
    ]
    draw.line(pts, fill='#d8e8ff', width=w, joint='curve')
    bar_y = int(canvas * 0.59)
    bar_h = max(3, int(canvas * 0.048))
    draw.rounded_rectangle(
        (int(canvas * 0.37), bar_y, int(canvas * 0.63), bar_y + bar_h),
        radius=bar_h // 2,
        fill='#90b8ec',
    )
    return img.resize((size, size), Image.Resampling.LANCZOS)


def generate_icons() -> None:
    densities = {
        'mipmap-mdpi': 48,
        'mipmap-hdpi': 72,
        'mipmap-xhdpi': 96,
        'mipmap-xxhdpi': 144,
        'mipmap-xxxhdpi': 192,
    }
    for folder, px in densities.items():
        target = SHELL_DIR / 'res' / folder
        target.mkdir(parents=True, exist_ok=True)
        _render_app_icon(px).save(target / 'ic_launcher.png', format='PNG')


def _find_keytool() -> str:
    if found := shutil.which('keytool'):
        return found
    res = subprocess.run(['java', '-XshowSettings:properties', '-version'], capture_output=True, text=True, errors='replace')
    for line in ((res.stdout or '') + '\n' + (res.stderr or '')).splitlines():
        if 'java.home =' in line:
            java_home = Path(line.split('=', 1)[1].strip())
            candidate = java_home / 'bin' / ('keytool.exe' if sys.platform == 'win32' else 'keytool')
            if candidate.is_file():
                return str(candidate)
    return 'keytool'


def ensure_keystore(key_pass: str) -> None:
    if KEYSTORE.is_file():
        return
    KEYSTORE.parent.mkdir(parents=True, exist_ok=True)
    _run([
        _find_keytool(), '-genkeypair', '-v',
        '-keystore', str(KEYSTORE),
        '-alias', KEY_ALIAS,
        '-keyalg', 'RSA',
        '-keysize', '2048',
        '-validity', '10000',
        '-storepass', key_pass,
        '-keypass', key_pass,
        '-dname', 'CN=AirDesk, OU=Desktop, O=AirDesk, L=Local, S=Local, C=CN',
    ])


def build() -> Path:
    aapt2 = BUILD_TOOLS / ('aapt2.exe' if sys.platform == 'win32' else 'aapt2')
    d8 = BUILD_TOOLS / ('d8.bat' if sys.platform == 'win32' else 'd8')
    zipalign = BUILD_TOOLS / ('zipalign.exe' if sys.platform == 'win32' else 'zipalign')
    apksigner = BUILD_TOOLS / ('apksigner.bat' if sys.platform == 'win32' else 'apksigner')
    for tool in (aapt2, d8, zipalign, apksigner, ANDROID_JAR):
        if not tool.is_file():
            raise FileNotFoundError(
                f'Missing Android SDK component: {tool} (set ANDROID_HOME to your Android SDK root)'
            )

    key_pass = _get_keystore_pass()
    generate_icons()
    ensure_keystore(key_pass)

    build_dir = SHELL_DIR / 'build'
    if build_dir.exists():
        shutil.rmtree(build_dir)
    flat_zip = build_dir / 'res.zip'
    gen_dir = build_dir / 'gen'
    obj_dir = build_dir / 'obj'
    dex_dir = build_dir / 'dex'
    for d in (gen_dir, obj_dir, dex_dir, DIST_APK.parent):
        d.mkdir(parents=True, exist_ok=True)

    _run([str(aapt2), 'compile', '--dir', str(SHELL_DIR / 'res'), '-o', str(flat_zip)])

    unaligned = build_dir / 'unaligned.apk'
    _run([
        str(aapt2), 'link',
        '-o', str(unaligned),
        '-I', str(ANDROID_JAR),
        '--manifest', str(SHELL_DIR / 'AndroidManifest.xml'),
        '--java', str(gen_dir),
        '-R', str(flat_zip),
        '--auto-add-overlay',
    ])

    java_files = [str(p) for p in (SHELL_DIR / 'src').rglob('*.java')]
    java_files.extend(str(p) for p in gen_dir.rglob('*.java'))
    _run([
        'javac', '--release', '8', '-encoding', 'UTF-8',
        '-classpath', str(ANDROID_JAR),
        '-d', str(obj_dir),
        *java_files,
    ])

    class_files = [str(p) for p in obj_dir.rglob('*.class')]
    _run([str(d8), '--min-api', '26', '--lib', str(ANDROID_JAR), '--output', str(dex_dir), *class_files])

    with zipfile.ZipFile(unaligned, 'a', compression=zipfile.ZIP_DEFLATED) as apk:
        apk.write(dex_dir / 'classes.dex', 'classes.dex')

    aligned = build_dir / 'aligned.apk'
    _run([str(zipalign), '-f', '-p', '4', str(unaligned), str(aligned)])

    _run([
        str(apksigner), 'sign',
        '--ks', str(KEYSTORE),
        '--ks-key-alias', KEY_ALIAS,
        '--ks-pass', f'pass:{key_pass}',
        '--key-pass', f'pass:{key_pass}',
        '--out', str(DIST_APK),
        str(aligned),
    ])
    _run([str(apksigner), 'verify', str(DIST_APK)])
    print(f'[AirDesk APK] Built & verified: {DIST_APK} ({DIST_APK.stat().st_size:,} bytes)')
    return DIST_APK


if __name__ == '__main__':
    build()
