from __future__ import annotations

import asyncio
import csv
import math
import plistlib
import subprocess
import sys
import time

import psutil

from backend.schemas import SystemMetrics


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    if isinstance(value, str):
        try:
            parsed = float(value)
            return parsed if math.isfinite(parsed) else None
        except ValueError:
            return None
    return None


def _decode_ioreg_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode('utf-8', errors='replace').rstrip('\x00').strip()
    if isinstance(value, str):
        return value.rstrip('\x00').strip()
    return ''


class SystemCollector:
    def __init__(self, gpu_ttl: float = 2.0) -> None:
        self.gpu_ttl = gpu_ttl
        self._gpu: dict = {}
        self._expires = 0.0
        self._lock = asyncio.Lock()

    async def collect(self) -> SystemMetrics:
        memory = psutil.virtual_memory()
        cpu = psutil.cpu_percent(interval=None)
        async with self._lock:
            if time.monotonic() >= self._expires:
                self._gpu = await asyncio.to_thread(self._query_gpu)
                self._expires = time.monotonic() + self.gpu_ttl
        return SystemMetrics(
            cpu_percent=cpu, ram_percent=memory.percent,
            ram_used_gb=round((memory.total - memory.available) / 1024**3, 2),
            ram_total_gb=round(memory.total / 1024**3, 2), **self._gpu,
        )

    @classmethod
    def _query_gpu(cls) -> dict:
        if sys.platform == 'darwin':
            return cls._query_gpu_macos()
        return cls._query_gpu_nvidia()

    @staticmethod
    def _query_gpu_nvidia() -> dict:
        run_kwargs: dict = {
            'capture_output': True,
            'text': True,
            'encoding': 'utf-8',
            'errors': 'replace',
            'check': True,
            'timeout': 2,
        }
        if sys.platform == 'win32':
            run_kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            result = subprocess.run(
                ['nvidia-smi', '--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu',
                 '--format=csv,noheader,nounits'],
                **run_kwargs,
            )
            row = next((r for r in csv.reader(result.stdout.splitlines(), skipinitialspace=True) if len(r) == 5), None)
        except (OSError, subprocess.SubprocessError, csv.Error):
            return {}
        if not row or not row[0].strip():
            return {}

        util, used, total, temp = map(_finite_number, row[1:])
        return dict(gpu_available=True, gpu_name=row[0].strip(), gpu_percent=util,
                    vram_used_gb=round(used / 1024, 2) if used is not None else None,
                    vram_total_gb=round(total / 1024, 2) if total is not None else None,
                    gpu_temp_c=int(temp) if temp is not None else None)

    @staticmethod
    def _query_gpu_macos() -> dict:
        try:
            result = subprocess.run(
                ['ioreg', '-r', '-d', '1', '-w', '0', '-c', 'IOAccelerator', '-a'],
                capture_output=True, check=True, timeout=2,
            )
            payload = plistlib.loads(result.stdout) if result.stdout else []
        except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
            return {}

        entries = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])
        candidates = [entry for entry in entries if isinstance(entry, dict)]
        if not candidates:
            return {}

        def _entry_rank(entry: dict) -> tuple[int, int, float]:
            stats = entry.get('PerformanceStatistics')
            has_stats = 1 if isinstance(stats, dict) and bool(stats) else 0
            has_discrete = 1 if isinstance(stats, dict) and 'vramFreeBytes' in stats else 0
            util = 0.0
            if isinstance(stats, dict):
                for key in ('Device Utilization %', 'Renderer Utilization %', 'Tiler Utilization %', 'GPU Activity(%)'):
                    val = _finite_number(stats.get(key))
                    if val is not None:
                        util = val
                        break
            return (has_stats, has_discrete, util)

        entry = max(candidates, key=_entry_rank)
        stats = entry.get('PerformanceStatistics')
        if not isinstance(stats, dict):
            stats = {}

        gpu_name = (
            _decode_ioreg_text(entry.get('model'))
            or _decode_ioreg_text(entry.get('IORegistryEntryName'))
            or _decode_ioreg_text(entry.get('IOClass'))
        )
        if not gpu_name:
            return {}

        gpu_percent: float | None = None
        for key in ('Device Utilization %', 'Renderer Utilization %', 'Tiler Utilization %', 'GPU Activity(%)'):
            val = _finite_number(stats.get(key))
            if val is not None:
                gpu_percent = round(max(0.0, min(100.0, val)), 1)
                break

        has_discrete_vram = 'vramFreeBytes' in stats or 'VRAM,totalMB' in entry or 'VRAM,totalsize' in entry
        has_unified_keys = (
            'In use system memory' in stats
            or 'Alloc system memory' in stats
            or _decode_ioreg_text(entry.get('IOClass')).startswith('AGXAccelerator')
        )

        gpu_unified_memory = False
        vram_used_gb: float | None = None
        vram_total_gb: float | None = None

        if has_discrete_vram and not (has_unified_keys and 'vramFreeBytes' not in stats):
            used_bytes = _finite_number(stats.get('vramUsedBytes'))
            free_bytes = _finite_number(stats.get('vramFreeBytes'))
            total_bytes: float | None = None
            if used_bytes is not None and free_bytes is not None and (used_bytes + free_bytes) > 0:
                total_bytes = used_bytes + free_bytes
            else:
                raw_total = _finite_number(entry.get('VRAM,totalsize'))
                raw_mb = _finite_number(entry.get('VRAM,totalMB'))
                if raw_total is not None and raw_total > 0:
                    total_bytes = raw_total
                elif raw_mb is not None and raw_mb > 0:
                    total_bytes = raw_mb * 1024**2
            if used_bytes is not None and used_bytes >= 0:
                vram_used_gb = round(used_bytes / 1024**3, 2)
            if total_bytes is not None and total_bytes > 0:
                vram_total_gb = round(total_bytes / 1024**3, 2)
        elif has_unified_keys:
            gpu_unified_memory = True
            in_use_bytes = _finite_number(stats.get('In use system memory'))
            if in_use_bytes is None:
                in_use_bytes = _finite_number(stats.get('Alloc system memory'))
            if in_use_bytes is not None and in_use_bytes >= 0:
                vram_used_gb = round(in_use_bytes / 1024**3, 2)
            total_ram = psutil.virtual_memory().total
            if total_ram > 0:
                vram_total_gb = round(total_ram / 1024**3, 2)

        gpu_temp_c: int | None = None
        raw_temp = _finite_number(stats.get('Temperature(C)'))
        if raw_temp is not None and 0 < raw_temp < 150:
            gpu_temp_c = int(round(raw_temp))

        metrics: dict = {
            'gpu_available': True,
            'gpu_name': gpu_name,
            'gpu_percent': gpu_percent,
            'vram_used_gb': vram_used_gb,
            'vram_total_gb': vram_total_gb,
            'gpu_temp_c': gpu_temp_c,
        }
        if 'gpu_unified_memory' in SystemMetrics.model_fields:
            metrics['gpu_unified_memory'] = gpu_unified_memory
        return metrics
