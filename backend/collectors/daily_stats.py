from __future__ import annotations

import logging
import os
import tempfile
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from backend.app_paths import get_data_dir
from backend.schemas import AiStateEnvelope, DailySummary, DailyTopTrack, MediaState

_DEFAULT_DAILY_STATS_PATH = get_data_dir() / 'daily_stats.json'
DAILY_STATS_PATH = _DEFAULT_DAILY_STATS_PATH
STATS_PATH = DAILY_STATS_PATH
LOG = logging.getLogger(__name__)


class _StoredStats(BaseModel):
    date: str
    songs_played: int = 0
    listening_seconds: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    tracks: list[DailyTopTrack] = Field(default_factory=list)
    ai_completed: int = 0
    ai_by_provider: dict[str, int] = Field(default_factory=dict)
    focus_minutes: int = 0
    seen_ai_keys: list[str] = Field(default_factory=list)


def _local_date() -> str:
    return date.today().isoformat()


class DailyStatsCollector:
    def __init__(self, path: Path | None = None, date_fn: Callable[[], str] | None = None) -> None:
        if path is not None:
            self.path = path
        elif DAILY_STATS_PATH != _DEFAULT_DAILY_STATS_PATH:
            self.path = DAILY_STATS_PATH
        elif STATS_PATH != _DEFAULT_DAILY_STATS_PATH:
            self.path = STATS_PATH
        else:
            self.path = DAILY_STATS_PATH
        self._date_fn = _local_date if date_fn is None else date_fn
        self._dirty = False
        try:
            self._stats = _StoredStats.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            self._stats = _StoredStats(date=self._date_fn())
        except (OSError, ValidationError):
            LOG.warning('Could not read daily stats; starting with empty counters', exc_info=True)
            self._stats = _StoredStats(date=self._date_fn())
        self._seen_ai = dict.fromkeys(self._stats.seen_ai_keys[-256:])
        self._tracks = {(track.title, track.artist): track.count for track in self._stats.tracks}
        self._reset_playback()
        self._saved_listening_minutes = self._listening_minutes
        self._rollover()

    @property
    def _listening_minutes(self) -> int:
        return int(self._stats.listening_seconds // 60)

    def _reset_playback(self) -> None:
        self._active_track: tuple[str, str] | None = None
        self._counted = False
        self._last_media_save: float | None = None
        self.break_media()

    def break_media(self) -> None:
        """End continuous playback without counting a paused track twice on resume."""
        self._last_poll: float | None = None
        self._dwell = 0.0

    def _rollover(self) -> bool:
        today = self._date_fn()
        if today == self._stats.date:
            return False
        self._stats = _StoredStats(date=today)
        self._tracks.clear()
        self._reset_playback()
        self._saved_listening_minutes = 0
        # Keep dedup keys: completed tasks may still be in the next day's envelope.
        self._dirty = True
        return True

    def record_media(self, media: MediaState, now_mono: float | None = None) -> bool:
        rolled_over = self._rollover()
        title = media.title.strip()
        if not (media.is_available and media.is_playing and title):
            self.break_media()
            return rolled_over

        now = time.monotonic() if now_mono is None else now_mono
        if self._last_media_save is None:
            self._last_media_save = now
        delta = 0.0 if self._last_poll is None else min(3.0, max(0.0, now - self._last_poll))
        self._last_poll = now
        previous_minutes = self._listening_minutes
        if delta:
            self._stats.listening_seconds += delta
            self._dirty = True

        track = (title, media.artist.strip())
        if track != self._active_track:
            self._active_track = track
            self._dwell = 0.0
            self._counted = False
        else:
            self._dwell += delta

        if not self._counted and self._dwell >= 25.0:
            self._counted = True
            self._stats.songs_played += 1
            self._tracks[track] = self._tracks.get(track, 0) + 1
            self._dirty = True
            self.flush()
            self._last_media_save = now
            return True

        minutes = self._listening_minutes
        if minutes > self._saved_listening_minutes and now - self._last_media_save >= 60.0:
            self.flush()
            self._last_media_save = now
        return rolled_over or minutes != previous_minutes

    def record_ai(self, envelope: AiStateEnvelope) -> bool:
        rolled_over = self._rollover()
        changed = False
        for task in envelope.tasks:
            if task.status != 'completed':
                continue
            key = f'{task.id}:{task.started_at or task.updated_at}'
            if key in self._seen_ai:
                continue
            self._seen_ai[key] = None
            self._stats.ai_completed += 1
            by_provider = self._stats.ai_by_provider
            by_provider[task.provider] = by_provider.get(task.provider, 0) + 1
            changed = True
        if changed:
            while len(self._seen_ai) > 256:
                del self._seen_ai[next(iter(self._seen_ai))]
            self._dirty = True
            self.flush()
        return rolled_over or changed

    def record_focus(self, minutes: int) -> bool:
        self._rollover()
        self._stats.focus_minutes += max(1, min(240, minutes))
        self._dirty = True
        self.flush()
        return True

    def summary(self) -> DailySummary:
        self._rollover()
        top_track = None
        if self._tracks:
            title, artist = top = max(self._tracks, key=self._tracks.__getitem__)
            top_track = DailyTopTrack(title=title, artist=artist, count=self._tracks[top])
        return DailySummary(
            date=self._stats.date, songs_played=self._stats.songs_played,
            listening_minutes=self._listening_minutes, top_track=top_track,
            ai_completed=self._stats.ai_completed, ai_by_provider=dict(self._stats.ai_by_provider),
            focus_minutes=self._stats.focus_minutes,
        )

    def flush(self) -> None:
        if not self._dirty:
            return
        self._stats.tracks = [DailyTopTrack(title=title, artist=artist, count=count)
                              for (title, artist), count in self._tracks.items()]
        self._stats.seen_ai_keys = list(self._seen_ai)
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', delete=False,
                                             dir=self.path.parent) as file:
                tmp = Path(file.name)
                file.write(self._stats.model_dump_json())
                file.flush()
                os.fsync(file.fileno())
            tmp.replace(self.path)
            self._dirty = False
            self._saved_listening_minutes = self._listening_minutes
        except OSError:
            LOG.warning('Could not save daily stats', exc_info=True)
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    LOG.warning('Could not remove daily stats temporary file', exc_info=True)
