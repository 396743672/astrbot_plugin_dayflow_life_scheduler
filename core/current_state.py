"""Read-only selection of the current state from an existing DayFlow day."""
from __future__ import annotations

import datetime

from .utils import parse_hhmm_to_minutes


def _bounds(item: dict) -> tuple[int, int] | None:
    start = parse_hhmm_to_minutes(str(item.get("time_start") or ""))
    end = parse_hhmm_to_minutes(str(item.get("time_end") or ""))
    if start is None or end is None or start == end:
        return None
    return start, end + (1440 if end < start else 0)


def _activity(item: dict) -> dict:
    return {key: str(item.get(key) or "").strip() for key in
            ("time_start", "time_end", "title", "detail")}


def build_current_life_state(data: dict, now_dt: datetime.datetime) -> dict | None:
    """Use one clock and day; never read/write stores or guess a future outfit."""
    if not isinstance(data, dict):
        return None
    meta = data.get("meta") or {}
    if not isinstance(meta, dict) or meta.get("error"):
        return None
    try:
        day = datetime.date.fromisoformat(str(meta.get("date") or ""))
    except (ValueError, TypeError):
        return None
    day_offset = (now_dt.date() - day).days
    if day_offset not in (0, 1):
        return None
    elapsed = day_offset * 1440 + now_dt.hour * 60 + now_dt.minute
    timeline = data.get("timeline")
    if not isinstance(timeline, list):
        return None
    entries = [(i, item, _bounds(item)) for i, item in enumerate(timeline)
               if isinstance(item, dict)]
    active = [(i, item, bounds) for i, item, bounds in entries
              if bounds and bounds[0] <= elapsed < bounds[1]]
    if len(active) != 1:
        return None
    source_index, parent, parent_bounds = active[0]
    outfit = str(data.get("outfit") or "").strip()
    changes = [(bounds[0], str(item.get("outfit_change") or "").strip())
               for _, item, bounds in entries
               if bounds and bounds[0] <= elapsed and
               str(item.get("outfit_change") or "").strip()]
    if changes:
        latest_start = max(start for start, _ in changes)
        latest = {text for start, text in changes if start == latest_start}
        outfit = latest.pop() if len(latest) == 1 else ""

    # A sub-event must belong to this parent and fit inside its time interval.
    sub_activity = None
    sub_events = data.get("sub_events")
    if not isinstance(sub_events, list):
        sub_events = []
    groups = [group for group in sub_events
              if isinstance(group, dict) and
              type(group.get("source_index")) is int and
              group["source_index"] == source_index]
    if len(groups) == 1 and isinstance(groups[0].get("items"), list):
        sub_intervals = []
        valid = True
        for item in groups[0]["items"]:
            bounds = _bounds(item) if isinstance(item, dict) else None
            if bounds is None:
                valid = False
                break
            start, end = bounds
            if start < parent_bounds[0] and parent_bounds[1] > 1440:
                start, end = start + 1440, end + 1440
            if not (parent_bounds[0] <= start < end <= parent_bounds[1]):
                valid = False
                break
            sub_intervals.append((start, end, item))
        ordered = sorted(sub_intervals, key=lambda entry: entry[0])
        if any(left[1] > right[0] for left, right in zip(ordered, ordered[1:])):
            valid = False
        matches = [item for start, end, item in ordered if start <= elapsed < end]
        if valid and len(matches) == 1:
            candidate = _activity(matches[0])
            if candidate["title"] or candidate["detail"]:
                sub_activity = candidate
    return {
        "current_time": now_dt.isoformat(timespec="seconds"),
        "schedule_date": day.isoformat(),
        "persona_name": str(meta.get("persona_name") or ""),
        "activity": _activity(parent),
        "sub_activity": sub_activity,
        "outfit": outfit,
    }


def render_current_life_state(state: dict) -> str:
    parent = state["activity"]
    sub = state.get("sub_activity")
    lines = [
        "实际当前时间：" + state["current_time"],
        "有效日程日期：" + state["schedule_date"],
        f"当前主时段：{parent['time_start']}-{parent['time_end']} {parent['title']}",
    ]
    if sub:
        lines.extend([
            f"此刻活动（场景首要依据）：{sub['time_start']}-{sub['time_end']} {sub['title']}",
            "此刻细节：" + sub["detail"],
        ])
    else:
        lines.append("当前主时段细节（没有可靠细分，勿将多个动作同时当作此刻）：" + parent["detail"])
    lines.append("当前已生效穿搭及已知发型：" + (state["outfit"] or "未知，不提前使用未来换装"))
    lines.append(
        "当前聊天与本人自拍均以以上状态为准；未获本轮用户明确指定回溯或变更时，"
        "生图参数采用当前活动环境、已生效穿搭及其中明确给出的发型。"
        "全天计划、历史对话及参考图里的衣服和场景不能覆盖当前状态；"
        "已有穿搭依据时不再追问，未提供的细节不要虚构为事实。"
    )
    return "\n".join(lines)
