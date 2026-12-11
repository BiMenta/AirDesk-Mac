from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    """Return the writable data/cache directory (settings, PIN, stats, weather, covers, lyrics)."""
    env = os.getenv('AIRDESK_DATA_DIR', '').strip()
    if env:
        return Path(env).expanduser()
    return ROOT / 'backend' / '.cache'


def get_tools_dir() -> Path:
    """Return the writable tools directory (e.g. downloaded Android Platform-Tools)."""
    env = os.getenv('AIRDESK_TOOLS_DIR', '').strip()
    if env:
        return Path(env).expanduser()
    if os.getenv('AIRDESK_DATA_DIR', '').strip():
        return get_data_dir() / 'tools'
    return ROOT / 'backend' / 'tools'


def get_log_path() -> Path:
    """Return the writable log file path."""
    env = os.getenv('AIRDESK_LOG_FILE', '').strip()
    if env:
        return Path(env).expanduser()
    return get_data_dir() / 'airdesk_tray.log'


def get_frontend_dist_dir() -> Path:
    """Return the built frontend static assets directory."""
    env = os.getenv('AIRDESK_FRONTEND_DIST', '').strip()
    if env:
        return Path(env).expanduser()
    return ROOT / 'frontend' / 'dist'
