from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from backend.app_paths import get_data_dir
from backend.schemas import TabletEcoOptions
from backend.usb_manager import TOOLS_DIR, UsbManager, locate_adb, parse_devices

BACKUP_PATH = get_data_dir() / 'tablet_eco_backup.json'
GLOBAL_OPTIONS = {
    'wifi_on': ('wifi', '已暂停 Wi-Fi'),
    'bluetooth_on': ('bluetooth', '已暂停蓝牙'),
    'zen_mode': ('dnd', '已开启勿扰'),
    'auto_sync': ('background_sync', '已暂停自动同步'),
}
GLOBAL_KEYS = tuple(GLOBAL_OPTIONS)
RADIO_ON = {'wifi_on': ('1', '2'), 'bluetooth_on': ('1',)}
REFRESH_KEYS = ('system:min_refresh_rate', 'system:peak_refresh_rate',
                'secure:user_refresh_rate', 'system:hw_screen_refresh_rate')
AdbRunner = Callable[..., Awaitable[str | None]]
LOG = logging.getLogger(__name__)


class TabletPowerManager:
    def __init__(self, backup_path: Path | None = None, adb_runner: AdbRunner = UsbManager._adb) -> None:
        self.backup_path = BACKUP_PATH if backup_path is None else backup_path
        self._adb = adb_runner
        self._lock = asyncio.Lock()

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.backup_path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        # Do not treat a damaged backup as missing and overwrite the originals.
        if not isinstance(data, dict) or any(not isinstance(entry, dict) for entry in data.values()):
            raise ValueError('Invalid tablet eco backup')
        for backup in data.values():
            # Older interrupted applies did not journal globals before writing.
            # If there is no summary, restore those legacy backups conservatively.
            summary = backup.setdefault('applied_summary', [
                label for key, (_, label) in GLOBAL_OPTIONS.items()
                if (backup.get(key) in RADIO_ON[key] if key in RADIO_ON
                    else key != 'auto_sync' or backup.get(key) != '0')
            ])
            for key in backup.pop('restored_globals', []):
                if key in GLOBAL_OPTIONS and GLOBAL_OPTIONS[key][1] in summary:
                    summary.remove(GLOBAL_OPTIONS[key][1])
        return data

    def _save(self, backups: dict[str, dict]) -> None:
        self.backup_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', delete=False,
                                             dir=self.backup_path.parent) as file:
                temp_path = Path(file.name)
                json.dump(backups, file, ensure_ascii=False)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp_path, self.backup_path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def has_backup(self, serial: str) -> bool:
        return serial in self._load()

    def _shell(self, executable: Path, serial: str) -> AdbRunner:
        async def shell(*args: str) -> str | None:
            return await self._adb(executable, '-s', serial, 'shell', *args)

        return shell

    @staticmethod
    async def _change(shell: AdbRunner, *args: str) -> str | None:
        # Don't let restoration race a mutation still running in an ADB subprocess.
        task = asyncio.create_task(shell(*args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def _toggle_radio(self, shell: AdbRunner, key: str, enable: bool) -> bool:
        radio = GLOBAL_OPTIONS[key][0]
        if await self._change(shell, 'svc', radio, 'enable' if enable else 'disable') is not None:
            return True
        # HarmonyOS can report exit 137 even after the radio changed state.
        current = await shell('settings', 'get', 'global', key)
        return (current or '').strip() in (RADIO_ON[key] if enable else ('0',))

    async def apply_eco(self, executable: Path, serial: str,
                        options: TabletEcoOptions | None = None) -> tuple[bool, list[str]]:
        async with self._lock:
            return await self._apply_eco(executable, serial, options or TabletEcoOptions())

    async def _apply_eco(self, executable: Path, serial: str, opts: TabletEcoOptions) -> tuple[bool, list[str]]:
        shell = self._shell(executable, serial)

        async def change(*args: str) -> str | None:
            return await self._change(shell, *args)

        backups = self._load()
        disabled = {key for key, (option, _) in GLOBAL_OPTIONS.items() if not getattr(opts, option)}
        if len(disabled) == len(GLOBAL_KEYS) and not opts.refresh_60hz:
            if serial not in backups:
                return True, []
            return await self._restore(shell, backups, serial), []

        if serial not in backups:
            originals = {}
            refresh_rates = {}
            for ns, key in [('global', key) for key in GLOBAL_KEYS] + [key.split(':') for key in REFRESH_KEYS]:
                value = await shell('settings', 'get', ns, key)
                if value is None:
                    # An ADB failure is not the same as Android's unset value.
                    return False, []
                value = value.strip()
                if ns == 'global':
                    originals[key] = None if value in ('', 'null') else value
                else:
                    refresh_rates[f'{ns}:{key}'] = None if value in ('', 'null') else value
            backups[serial] = {**originals, 'refresh_rates': refresh_rates, 'touched_refresh_keys': [],
                               'applied_summary': []}
            self._save(backups)

        backup = backups[serial]
        restored = await self._restore_items(shell, backups, serial, disabled, refresh=not opts.refresh_60hz)
        active = backup['applied_summary']
        pending_globals = set(backup.get('pending_globals', []))
        summary = []

        async def apply_global(key: str, mutate: Callable[[], Awaitable[bool]]) -> None:
            label = GLOBAL_OPTIONS[key][1]
            # Successful writes are tracked by applied_summary, preserving the
            # existing backup shape. Journal new writes before issuing ADB.
            journal = label not in active and key not in pending_globals
            if journal:
                pending_globals.add(key)
                backup['pending_globals'] = sorted(pending_globals)
                self._save(backups)
            ok = await mutate()
            if ok:
                summary.append(label)
                if label not in active:
                    active.append(label)
            if journal or (ok and key in pending_globals):
                pending_globals.remove(key)
                if pending_globals:
                    backup['pending_globals'] = sorted(pending_globals)
                else:
                    backup.pop('pending_globals', None)
                self._save(backups)

        async def apply_dnd() -> bool:
            return (await change('cmd', 'notification', 'set_dnd', 'priority') is not None
                    or await change('settings', 'put', 'global', 'zen_mode', '1') is not None)

        async def pause_sync() -> bool:
            return await change('settings', 'put', 'global', 'auto_sync', '0') is not None

        if opts.background_sync and await change('am', 'kill-all') is not None:
            summary.append('已清理后台缓存')
        if opts.dnd:
            await apply_global('zen_mode', apply_dnd)
        if opts.refresh_60hz and await self._apply_refresh(change, backups, backup):
            summary.append('刷新率已降至 60Hz')
        for key, on_values in RADIO_ON.items():
            if key not in disabled and backup[key] in on_values:
                await apply_global(key, lambda: self._toggle_radio(shell, key, False))
        if opts.background_sync and backup['auto_sync'] != '0':
            await apply_global('auto_sync', pause_sync)

        # Retain previously mutated globals even if an ADB retry fails.
        global_labels = {label for _, label in GLOBAL_OPTIONS.values()}
        backup['applied_summary'] = summary + [label for label in active if label in global_labels and label not in summary]
        self._save(backups)
        return restored and bool(summary), summary

    async def _apply_refresh(self, change: AdbRunner, backups: dict[str, dict], backup: dict) -> bool:
        refresh_keys = ['system:peak_refresh_rate', 'system:min_refresh_rate']
        hw_rate = backup['refresh_rates'].get('system:hw_screen_refresh_rate')
        try:
            if hw_rate is not None and float(hw_rate) > 60:
                refresh_keys.append('system:hw_screen_refresh_rate')
        except ValueError:
            pass
        touched = list(backup.get('touched_refresh_keys', []))
        pending = list(backup.get('pending_refresh_keys', []))
        refresh_applied = False
        for name in refresh_keys:
            ns, key = name.split(':')
            previously_pending = name in pending
            if name not in touched and not previously_pending:
                pending.append(name)
                backup['pending_refresh_keys'] = pending
                self._save(backups)
            if await change('settings', 'put', ns, key, '60') is not None:
                refresh_applied = True
                if name not in touched:
                    touched.append(name)
                if name in pending:
                    pending.remove(name)
            elif name in pending and not previously_pending:
                pending.remove(name)
            backup['touched_refresh_keys'] = touched
            if pending:
                backup['pending_refresh_keys'] = pending
            else:
                backup.pop('pending_refresh_keys', None)
            self._save(backups)
        return refresh_applied

    async def restore(self, executable: Path, serial: str) -> bool:
        async with self._lock:
            backups = self._load()
            if serial not in backups:
                return False
            return await self._restore(self._shell(executable, serial), backups, serial)

    async def _restore(self, shell: AdbRunner, backups: dict[str, dict], serial: str) -> bool:
        if not await self._restore_items(shell, backups, serial, set(GLOBAL_KEYS), refresh=True):
            return False
        del backups[serial]
        self._save(backups)
        return True

    async def _restore_items(self, shell: AdbRunner, backups: dict[str, dict], serial: str,
                             globals_to_restore: set[str], *, refresh: bool) -> bool:
        backup = backups[serial]
        summary = backup['applied_summary']
        pending_globals = set(backup.get('pending_globals', []))
        failed = False

        async def put_original(ns: str, key: str, value: str | None) -> bool:
            if value is None:
                return await self._change(shell, 'settings', 'delete', ns, key) is not None
            return await self._change(shell, 'settings', 'put', ns, key, shlex.quote(value)) is not None

        for key, (_, label) in GLOBAL_OPTIONS.items():
            if key not in globals_to_restore or (label not in summary and key not in pending_globals):
                continue
            if key in RADIO_ON:
                ok = await self._toggle_radio(shell, key, True)
            elif key == 'zen_mode':
                zen = backup[key]
                mode = {'0': 'off', '1': 'priority', '2': 'none', '3': 'alarms'}.get(zen or '0')
                dnd_ok = mode is not None and await self._change(shell, 'cmd', 'notification', 'set_dnd', mode) is not None
                setting_ok = await put_original('global', key, zen)
                ok = setting_ok or (zen is not None and dnd_ok)
            else:
                ok = await put_original('global', key, backup[key])
            if not ok:
                failed = True
                continue
            if label in summary:
                summary.remove(label)
            pending_globals.discard(key)
            if pending_globals:
                backup['pending_globals'] = sorted(pending_globals)
            else:
                backup.pop('pending_globals', None)
            self._save(backups)

        if refresh:
            touched = backup.get('touched_refresh_keys', [])
            pending = backup.get('pending_refresh_keys', [])
            rates = backup.get('refresh_rates', {})
            for name in dict.fromkeys(touched + pending):
                if name not in REFRESH_KEYS or name not in rates:
                    failed = True
                    continue
                ns, key = name.split(':')
                if not await put_original(ns, key, rates[name]):
                    failed = True
                    continue
                if name in touched:
                    touched.remove(name)
                if name in pending:
                    pending.remove(name)
                if not pending:
                    backup.pop('pending_refresh_keys', None)
                self._save(backups)
        return not failed


def restore_connected_sync(tools_dir: Path = TOOLS_DIR, backup_path: Path | None = None) -> list[str]:
    """Restore backups for authorized USB devices without starting AirDesk."""
    async def run() -> list[str]:
        executable = locate_adb(tools_dir)
        if executable is None:
            return []
        manager = TabletPowerManager(backup_path, UsbManager._adb)
        devices = parse_devices(await UsbManager._adb(executable, 'devices', '-l') or '')
        restored = []
        for serial, _ in devices:
            try:
                if await manager.restore(executable, serial):
                    restored.append(serial)
            except (OSError, ValueError):
                LOG.exception('Could not restore tablet eco backup for %s', serial)
        return restored

    return asyncio.run(run())
