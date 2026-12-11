from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app_paths import get_tools_dir
from backend.tablet_power import restore_connected_sync
from backend.usb_manager import (
    UsbManager,
    ensure_adb_installed,
    install_tablet_app,
    is_tablet_app_installed,
    locate_adb,
    open_tablet_app,
    open_tablet_browser,
)


def _try_open_on_tablet(adb: Path, port: int, serial: str | None = None) -> bool:
    if is_tablet_app_installed(adb, serial=serial):
        ok, _ = open_tablet_app(adb, port, auto_install=False, serial=serial)
        if ok:
            return True
    return open_tablet_browser(adb, port, serial=serial)


async def _prepare_usb(
    port: int,
    open_tablet: bool,
    *,
    allow_download: bool = True,
    quiet: bool = False,
) -> None:
    def _emit(message: str) -> None:
        if not quiet:
            print(message)

    adb = locate_adb()
    if adb is None:
        if not allow_download:
            _emit("[AirDesk] 未检测到 adb（iPad / 局域网模式无需 adb；如需连接 Android/鸿蒙 USB 平板可加 --adb）")
            return
        _emit("[AirDesk] 未检测到 adb，正在自动下载官方 Android Platform-Tools ...")
        tools_hint = get_tools_dir() / "platform-tools"
        try:
            adb = await ensure_adb_installed()
            if adb is None:
                _emit(f"[AirDesk] 自动下载 adb 未成功（请检查网络，或手动放入 {tools_hint}）")
                return
            _emit(f"[AirDesk] adb 已就绪: {adb}")
        except Exception as exc:
            _emit(f"[AirDesk] 自动下载 adb 失败（稍后可手动放入 {tools_hint}）: {exc}")
            return

    mgr = UsbManager(port)
    connected, model = await mgr.check()
    if connected:
        _emit(f"[AirDesk] 已检测到 USB 平板: {model or 'Android/HarmonyOS 设备'}")
        _emit(f"[AirDesk] 已自动打通 USB 本地回环端口: 127.0.0.1:{port}")
        if open_tablet:
            if _try_open_on_tablet(adb, port, serial=mgr.last_serial):
                _emit("[AirDesk] 已在平板端自动唤起 AirDesk 页面")
    else:
        _emit("[AirDesk] 暂未检测到已开启 USB 调试的平板（插上数据线并允许 USB 调试后会自动重连）")


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch AirDesk Companion Server")
    parser.add_argument("--port", type=int, default=int(os.getenv("AIRDESK_PORT", "18720")))
    parser.add_argument("--host", default=None, help="Bind address (defaults to AIRDESK_HOST or 127.0.0.1; 0.0.0.0 with --lan)")
    parser.add_argument("--lan", action="store_true", help="Bind 0.0.0.0 to allow iPad / LAN access")
    parser.add_argument("--open-tablet", action="store_true", help="Auto-open AirDesk URL on connected tablet")
    parser.add_argument("--skip-adb", action="store_true", help="Skip automatic ADB setup check")
    parser.add_argument("--adb", action="store_true", help="Auto-download Android Platform-Tools on macOS if adb is missing")
    parser.add_argument("--no-adb-download", action="store_true", help="Use installed adb if available without downloading Platform-Tools")
    parser.add_argument("--no-eco", action="store_true", help="Start with USB tablet eco mode disabled")
    parser.add_argument("--restore-tablet", action="store_true", help="Restore connected tablets and exit (stop AirDesk first)")
    parser.add_argument("--install-app", action="store_true", help="Install/update the native AirDesk Android shell APK on the connected tablet and exit")
    parser.add_argument("--quiet", "-q", action="store_true", help="Suppress interactive startup banner output (for headless/app-managed launches)")
    args = parser.parse_args()

    host = args.host if args.host is not None else ("0.0.0.0" if args.lan else os.getenv("AIRDESK_HOST", "127.0.0.1"))

    if args.install_app:
        adb = locate_adb()
        if adb is None and args.adb:
            adb = asyncio.run(ensure_adb_installed())
        if adb is None:
            print("[AirDesk] 未检测到 adb，请先运行一次 AirDesk（或传入 --adb）自动配置 adb。")
            return
        mgr = UsbManager(args.port)
        asyncio.run(mgr.check())
        ok, status = install_tablet_app(adb, serial=mgr.last_serial)
        print(f"[AirDesk] 平板端 App 安装{'成功' if ok else '失败'}: {status}")
        return

    if args.restore_tablet:
        restored = restore_connected_sync()
        if restored:
            print(f"[AirDesk] 已恢复平板设置: {', '.join(restored)}")
        else:
            print("[AirDesk] 未恢复任何平板；如有未恢复的设置，请连接平板并允许 USB 调试后重试。")
        return
    if args.no_eco:
        os.environ["AIRDESK_TABLET_ECO"] = "0"

    os.environ["AIRDESK_PORT"] = str(args.port)
    os.environ["AIRDESK_HOST"] = host

    import uvicorn
    from backend.main import create_app, discover_lan_info, is_loopback_host

    lan_mode = not is_loopback_host(host)
    server_ref: list[uvicorn.Server] = []
    sigterm_received = False

    def _on_sigterm(_signum: int, _frame: object) -> None:
        nonlocal sigterm_received
        sigterm_received = True
        if server_ref:
            server_ref[0].should_exit = True
        else:
            raise SystemExit(0)

    prev_sigterm = None
    installed_sigterm = False
    if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
        prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
        installed_sigterm = True

    try:
        if not args.quiet:
            print("=" * 56)
            print("  AirDesk · 桌面静谧伴侣屏 (iPad / Android / HarmonyOS)")
            print("=" * 56)

        if not args.skip_adb:
            allow_download = not args.no_adb_download and (
                sys.platform != "darwin" or args.adb or args.open_tablet
            )
            asyncio.run(_prepare_usb(args.port, args.open_tablet, allow_download=allow_download, quiet=args.quiet))

        if not args.quiet:
            print(f"  电脑本地预览地址  : http://127.0.0.1:{args.port}")
            if sys.platform == "darwin":
                from backend.awdl_manager import locate_awdl_bridge
                from backend.ios_usb_manager import IPAD_USB_MUX_PORT, USBMUXD_SOCKET_PATH

                info = discover_lan_info(host, args.port)
                native_disabled = os.getenv("AIRDESK_DISABLE_NATIVE_BRIDGE", "").strip().lower() in {"1", "true", "yes", "on"}
                if native_disabled:
                    print("  iPad 原生直连     : 已禁用 (AIRDESK_DISABLE_NATIVE_BRIDGE=1)")
                else:
                    usbmux_ready = os.path.exists(USBMUXD_SOCKET_PATH)
                    awdl_bin = locate_awdl_bridge()
                    print(
                        f"  iPad USB 直连     : {'就绪 (usbmuxd -> iPad 端口 ' + str(IPAD_USB_MUX_PORT) + ')' if usbmux_ready else '未检测到 /var/run/usbmuxd'}"
                    )
                    print(
                        f"  iPad 隔空直连AWDL : {'就绪 (' + awdl_bin.name + ', 服务 _airdesk._tcp)' if awdl_bin is not None else '未找到已编译二进制 (运行 swift build -c release 启用)'}"
                    )
                print(f"  iPad 扫码配对页   : http://127.0.0.1:{args.port}/pair")
                print(f"  iPad 4 位配对码   : {info['pin']}")
                for bridge_url in info.get("usbBridgeUrls") or []:
                    print(f"  USB 共享网桥地址  : {bridge_url}")
                if lan_mode:
                    if info.get("bonjourUrl"):
                        print(f"  iPad Bonjour 地址 : {info['bonjourUrl']}")
                    for lan_url in info.get("lanUrls") or []:
                        print(f"  局域网 IP 地址    : {lan_url}")
                else:
                    print("  网络模式          : 校园网隐身 (127.0.0.1，不向 Wi-Fi 暴露端口；iPad 原生壳支持 AWDL/USB 直连)")
                    print("  提示              : 如需 Safari PWA / 局域网网页访问，请加 --lan 参数启动")
            elif lan_mode:
                info = discover_lan_info(host, args.port)
                print(f"  iPad 扫码配对页   : http://127.0.0.1:{args.port}/pair")
                print(f"  局域网 4 位配对码 : {info['pin']}")
                if info.get("bonjourUrl"):
                    print(f"  iPad Bonjour 地址 : {info['bonjourUrl']}")
                for lan_url in info.get("lanUrls") or []:
                    print(f"  局域网 IP 地址    : {lan_url}")
            else:
                print(f"  平板 USB 访问地址 : http://127.0.0.1:{args.port}")
                print(f"  提示              : 如需 iPad 无线访问，请加 --lan 参数启动")
            eco_enabled = os.getenv("AIRDESK_TABLET_ECO", "1").strip().lower() not in {"0", "false", "off", "no"}
            if eco_enabled:
                print("  USB 平板省电模式已默认开启；按 Ctrl+C 停止服务时会自动恢复平板设置。")
            else:
                print("  USB 平板省电模式已关闭；按 Ctrl+C 停止服务。")
            print("=" * 56, flush=True)

        app = create_app(port=args.port, host=host)
        config = uvicorn.Config(
            app,
            host=host,
            port=args.port,
            log_level="warning",
            timeout_graceful_shutdown=3,
        )
        server = uvicorn.Server(config=config)
        server_ref.append(server)
        try:
            server.run()
        except KeyboardInterrupt:
            pass
    finally:
        if installed_sigterm and prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)

    if server_ref and not server_ref[0].started and not sigterm_received:
        sys.exit(uvicorn.STARTUP_FAILURE)


if __name__ == "__main__":
    main()
