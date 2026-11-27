"""近几日日程的独立留存区。

与全局日程保留期（schedule_retention_days）解耦：全局历史只留今天与前两天，
而「近三日日程」工具需要前三天。这里只保存查询所需的最少字段，
独立裁剪，硬上限 7 天，避免本地数据无限膨胀。
"""

import datetime
import json
import threading
from pathlib import Path
from typing import Any

from astrbot.api import logger

from .utils import get_first_outfit

MAX_RECENT_SCHEDULE_DAYS = 7
DEFAULT_RECENT_SCHEDULE_DAYS = 5  # 今天 + 前三天 + 1 天跨天缓冲（schedule_switch_time 会让基准日回退）


class RecentScheduleStore:
    def __init__(self, data_dir: str | Path, retention_days: int = DEFAULT_RECENT_SCHEDULE_DAYS):
        self.data_dir = Path(data_dir)
        self.state_file = self.data_dir / "dayflow_recent_schedules.json"
        self.retention_days = self.normalize_days(retention_days)
        self.records: dict[str, dict[str, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def normalize_days(value) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return DEFAULT_RECENT_SCHEDULE_DAYS
        return max(1, min(parsed, MAX_RECENT_SCHEDULE_DAYS))

    def set_retention_days(self, value):
        self.retention_days = self.normalize_days(value)
        self.prune()
        self.save()

    @staticmethod
    def _parse_date(date_str: str) -> datetime.date | None:
        try:
            return datetime.datetime.strptime(str(date_str), "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return None

    def _cutoff_date(self) -> datetime.date:
        return datetime.date.today() - datetime.timedelta(days=self.retention_days - 1)

    def _kept(self, date_str: str) -> bool:
        parsed = self._parse_date(date_str)
        return parsed is not None and parsed >= self._cutoff_date()

    def prune(self):
        cutoff = self._cutoff_date()
        kept_store: dict[str, dict[str, dict[str, Any]]] = {}
        for persona_key, by_date in self.records.items():
            kept = {
                date_str: entry
                for date_str, entry in by_date.items()
                if (parsed := self._parse_date(date_str)) is not None and parsed >= cutoff
            }
            if kept:
                kept_store[persona_key] = kept
        self.records = kept_store

    def initialize(self):
        try:
            if self.state_file.exists():
                payload = json.loads(self.state_file.read_text(encoding="utf-8"))
                raw = payload.get("records", {}) if isinstance(payload, dict) else {}
                if isinstance(raw, dict):
                    for persona_key, by_date in raw.items():
                        if not isinstance(by_date, dict):
                            continue
                        valid: dict[str, dict[str, Any]] = {}
                        for date_str, entry in by_date.items():
                            if not isinstance(entry, dict) or not self._kept(date_str):
                                continue
                            valid[str(date_str)] = {
                                "date": str(date_str),
                                "persona_name": str(entry.get("persona_name") or persona_key),
                                "outfit": str(entry.get("outfit") or ""),
                                "schedule": str(entry.get("schedule") or ""),
                            }
                        if valid:
                            self.records[str(persona_key)] = valid
        except Exception as e:
            logger.warning(f"[dayflow] 近三日日程留存加载失败: {e}")
        self.prune()
        self.save()

    def save(self):
        with self._lock:
            try:
                self.state_file.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = self.state_file.with_suffix(".tmp")
                payload = {
                    "saved_at": datetime.datetime.now().isoformat(),
                    "retention_days": self.retention_days,
                    "records": self.records,
                }
                tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp_path.replace(self.state_file)
            except Exception as e:
                logger.warning(f"[dayflow] 近三日日程留存保存失败: {e}")

    def save_schedule(self, persona_key: str, data: dict):
        meta = data.get("meta") or {}
        date_str = str(meta.get("date") or "").strip()
        if not date_str or meta.get("error") or not self._kept(date_str):
            return
        entry = {
            "date": date_str,
            "persona_name": str(meta.get("persona_name") or persona_key),
            "outfit": get_first_outfit(data),
            "schedule": str(data.get("schedule") or "").strip(),
        }
        with self._lock:
            self.records.setdefault(str(persona_key), {})[date_str] = entry
            self.prune()
        self.save()

    def get_schedule(self, persona_key: str, date_str: str) -> dict | None:
        with self._lock:
            entry = self.records.get(str(persona_key), {}).get(str(date_str))
            return dict(entry) if entry else None
