import datetime
import re

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image as ImageComponent
from astrbot.api.star import Context, Star
from astrbot.core.provider.entities import ProviderRequest

from .core.generator import (
    is_schedule_valid,
    render_schedule_display,
    render_timeline_block,
)
from .core.constants import STYLE_SUB_VARIANTS
from .core.page_api import PluginPageApi
from .core.service import DayflowService
from .core.utils import get_first_outfit
from .core.current_state import build_current_life_state, render_current_life_state

DAYFLOW_INJECTION_HEADER = "<DayFlow-Schedule>"
DAYFLOW_INJECTION_FOOTER = "</DayFlow-Schedule>"
_INJECTION_PATTERN = re.compile(
    re.escape(DAYFLOW_INJECTION_HEADER) + r".*?" + re.escape(DAYFLOW_INJECTION_FOOTER),
    flags=re.DOTALL,
)

PRESENCE_INJECTION_HEADER = "<DayFlow-Presence>"
PRESENCE_INJECTION_FOOTER = "</DayFlow-Presence>"
_PRESENCE_PATTERN = re.compile(
    re.escape(PRESENCE_INJECTION_HEADER) + r".*?" + re.escape(PRESENCE_INJECTION_FOOTER),
    flags=re.DOTALL,
)

SUB_ACTIVITY_INJECTION_HEADER = "<DayFlow-Current-Activity>"
SUB_ACTIVITY_INJECTION_FOOTER = "</DayFlow-Current-Activity>"
_SUB_ACTIVITY_PATTERN = re.compile(
    re.escape(SUB_ACTIVITY_INJECTION_HEADER) + r".*?" + re.escape(SUB_ACTIVITY_INJECTION_FOOTER),
    flags=re.DOTALL,
)


def _build_injection_text(data: dict) -> str | None:
    if not is_schedule_valid(data):
        return None
    outfit = str(data.get("outfit") or "").strip()
    schedule = str(data.get("schedule") or "").strip()
    date_str = str((data.get("meta") or {}).get("date") or "").strip()
    date_label = f"（{date_str}）" if date_str else ""
    parts = []
    if outfit:
        parts.append(f"当日初始穿搭参考{date_label}（实际以当前状态为准）：{outfit}")
    if schedule:
        parts.append(f"全天计划背景{date_label}（不代表此刻，当前活动和已生效穿搭以当前状态块为准）：\n{schedule}")
    body = "\n".join(parts)
    return f"{DAYFLOW_INJECTION_HEADER}\n{body}\n{DAYFLOW_INJECTION_FOOTER}"


def _remove_dayflow_injection(system_prompt: str | None) -> tuple[str, bool]:
    if not system_prompt:
        return system_prompt or "", False
    cleaned = _INJECTION_PATTERN.sub("", system_prompt)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, cleaned != system_prompt


def _build_presence_injection_text(body: str) -> str:
    return f"{PRESENCE_INJECTION_HEADER}\n{body}\n{PRESENCE_INJECTION_FOOTER}"


def _remove_presence_injection(system_prompt: str | None) -> tuple[str, bool]:
    if not system_prompt:
        return system_prompt or "", False
    cleaned = _PRESENCE_PATTERN.sub("", system_prompt)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, cleaned != system_prompt


def _build_sub_activity_injection_text(body: str) -> str:
    return f"{SUB_ACTIVITY_INJECTION_HEADER}\n{body}\n{SUB_ACTIVITY_INJECTION_FOOTER}"


def _remove_sub_activity_injection(system_prompt: str | None) -> tuple[str, bool]:
    if not system_prompt:
        return system_prompt or "", False
    cleaned = _SUB_ACTIVITY_PATTERN.sub("", system_prompt)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, cleaned != system_prompt


class DayflowPlugin(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.context = context
        self.config = config or {}
        self.service = DayflowService(context=context, config=self.config)

    async def initialize(self):
        await self.service.initialize()
        # 注册优秀穿搭库 webui 后端 API
        self.page_api = PluginPageApi(
            context=self.context,
            curated_store=self.service.curated_store,
            outfit_designer=self.service.outfit_designer,
            service=self.service,
        )
        try:
            self.page_api.register()
        except Exception as e:
            logger.warning(f"[dayflow] 优秀库 webui API 注册失败: {e}")

    async def terminate(self):
        await self.service.terminate()

    async def get_life_context(self, session_id: str | None = None, persona_name: str | None = None, target_date: str | None = None) -> dict:
        return await self.service.get_life_context(session_id=session_id, persona_name=persona_name, target_date=target_date)

    async def get_current_life_context(self, session_id: str | None = None, persona_name: str | None = None) -> dict | None:
        now_dt = datetime.datetime.now().astimezone()
        resolved = await self.service._resolve_persona_context_internal(session_id=session_id, persona_name=persona_name)
        persona_cfg = self.service.get_persona_config(resolved.get("persona_name"), resolved.get("persona_id"))
        target_date = self._effective_schedule_date(persona_cfg, now_dt)
        data = await self.service.get_life_context(session_id=session_id, persona_name=persona_name, target_date=target_date)
        state = build_current_life_state(data, now_dt)
        if state is not None:
            state["selfie_context"] = render_current_life_state(state)
        return state

    def _effective_schedule_date(self, persona_cfg: dict | None, now_dt: datetime.datetime | None = None) -> str:
        now_dt = now_dt or datetime.datetime.now().astimezone()
        if persona_cfg:
            switch_h, switch_m = self.service._parse_hhmm(str(persona_cfg.get("schedule_switch_time") or "00:00"))
        else:
            switch_h, switch_m = 0, 0
        if now_dt.hour * 60 + now_dt.minute < switch_h * 60 + switch_m:
            now_dt = now_dt - datetime.timedelta(days=1)
        return now_dt.strftime("%Y-%m-%d")

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req: ProviderRequest):
        try:
            session_id = getattr(event, "unified_msg_origin", None)
            if not session_id:
                return

            if getattr(req, "system_prompt", None) is None:
                req.system_prompt = ""

            req.system_prompt, removed = _remove_dayflow_injection(req.system_prompt)
            req.system_prompt, _ = _remove_sub_activity_injection(req.system_prompt)
            now_dt = datetime.datetime.now().astimezone()
            if removed:
                logger.debug(f"[dayflow] 已清理上次注入: session={session_id}")

            resolved_ctx = await self.service._resolve_persona_context_internal(session_id=session_id)
            persona_cfg = self.service.get_persona_config(resolved_ctx.get("persona_name"), resolved_ctx.get("persona_id"))
            presence_level = int(persona_cfg.get("presence_injection_level", 2)) if persona_cfg else 2
            presence_interval = int(persona_cfg.get("presence_min_interval_minutes", 0)) if persona_cfg else 0

            injection_flags = []

            presence_body = self.service.build_presence_injection(
                session_id, level=presence_level, min_interval=presence_interval,
            )
            if presence_body is not None:
                req.system_prompt, _ = _remove_presence_injection(req.system_prompt)
                presence_injection = _build_presence_injection_text(presence_body)
                req.system_prompt += f"\n\n{presence_injection}"
                injection_flags.append(f"存在感(L{presence_level})")

            today = self._effective_schedule_date(persona_cfg, now_dt)
            data = await self.service.get_life_context(session_id=session_id, target_date=today)

            injection = _build_injection_text(data)
            if injection:
                req.system_prompt += f"\n\n{injection}"
                injection_flags.append("日程")

            current_state = build_current_life_state(data, now_dt)
            if current_state is not None:
                current_text = render_current_life_state(current_state)
                req.system_prompt += "\n\n" + _build_sub_activity_injection_text(current_text)
                injection_flags.append("当前状态")

            if injection_flags:
                logger.info(f"[dayflow] 注入: {', '.join(injection_flags)}, session={session_id}")
        except Exception as e:
            logger.warning(f"[dayflow] on_llm_request 注入失败: {e}")

    @filter.llm_tool(name="get_recent_dayflow_schedules")
    async def get_recent_dayflow_schedules(self, event: AstrMessageEvent):
        """仅在用户问及昨天或前几天（含昨晚、前天下午等口语说法）的日程、穿搭或当时做了什么时调用；先调用工具核对，回答以工具返回内容为准。"""
        try:
            resolved_ctx = await self.service._resolve_persona_context_internal(event=event)
            persona_cfg = self.service.get_persona_config(
                resolved_ctx.get("persona_name"), resolved_ctx.get("persona_id")
            )
            effective_today = self._effective_schedule_date(persona_cfg)
            anchor = datetime.datetime.strptime(effective_today, "%Y-%m-%d").date()
            dates = [
                (anchor - datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
                for offset in (1, 2, 3)
            ]
            candidate_keys = self.service._candidate_store_keys(resolved_ctx=resolved_ctx)
            if not candidate_keys:
                return "当前会话未识别到 Dayflow 人格，无法查询前几天的日程。"

            blocks = []
            for date_str in dates:
                found = None
                for key in candidate_keys:
                    found = self.service.recent_store.get_schedule(key, date_str)
                    if found:
                        break
                if not found:
                    for key in candidate_keys:
                        legacy = self.service.store.get_schedule_for_date(key, date_str)
                        if legacy and not (legacy.get("meta") or {}).get("error"):
                            found = {
                                "date": date_str,
                                "outfit": get_first_outfit(legacy),
                                "schedule": str(legacy.get("schedule") or "").strip(),
                            }
                            break
                if not found:
                    blocks.append(f"【{date_str}】\n无日程记录")
                    continue
                outfit = str(found.get("outfit") or "").strip()
                schedule = str(found.get("schedule") or "").strip()
                parts = [f"【{date_str}】"]
                if outfit:
                    parts.append(f"穿搭：{outfit}")
                parts.append(f"日程：{schedule or '无'}")
                blocks.append("\n".join(parts))

            return "\n\n".join(blocks)
        except Exception as e:
            logger.warning(f"[dayflow] 近三日日程工具失败: {e}")
            return "查询前三天日程失败，请稍后再试。"

    @filter.on_llm_response()
    async def on_llm_response(self, event: AstrMessageEvent, resp):
        try:
            session_id = getattr(event, "unified_msg_origin", None)
            if session_id and resp and getattr(resp, "completion_text", None):
                self.service.record_interaction(session_id)
        except Exception as e:
            logger.debug(f"[dayflow] on_llm_response 处理失败: {e}")

    def _should_send_image(self, persona_name: str) -> bool:
        persona = self.service.get_persona_config(persona_name)
        if persona is None:
            persona = self.service.cfg.find_persona(persona_name)
        return bool(persona.get("push_image_enabled", False)) if persona else False

    async def _send_schedule_result(self, event: AstrMessageEvent, persona_name: str, data: dict):
        text = render_schedule_display(data)
        if self._should_send_image(persona_name):
            image_bytes = await self.service._render_push_image(data, persona_name)
            if image_bytes is not None:
                logger.info(f"[dayflow] 图片渲染成功: persona={persona_name}")
                yield event.chain_result([ImageComponent.fromBytes(image_bytes)])
                return

        # OneBot(v11) 平台：文字版打包为合并转发聊天记录块，避免长文本刷屏。
        # 子消息以真实 bot 身份展示（QQ 昵称优先，其次 QQ 号）。
        # 合并转发在 NapCat 下不稳定（伪造转发节点包易失败 retcode=1200），
        # 因此不 yield 给框架发送（失败无法捕获），改为主动 await event.send 并降级。
        if event.get_platform_name() == "aiocqhttp":
            nodes = await self.service.build_schedule_nodes_for(data, platform_id=event.get_platform_id())
            if nodes is not None:
                try:
                    await event.send(MessageChain([nodes]))
                    return
                except Exception as e:
                    logger.warning(f"[dayflow] 合并转发发送失败，降级为分段文本: persona={persona_name}, err={e}")

        # 其他平台降级：QQ 转发消息单条 Node 字数限制（约 5000 字）导致完整日程发送失败，
        # 以第一个换装点（outfit_change）为界拆成两段发送。
        timeline = data.get("timeline")
        if isinstance(timeline, list) and len(timeline) > 1:
            change_idx = None
            for i, item in enumerate(timeline):
                if isinstance(item, dict) and str(item.get("outfit_change") or "").strip():
                    change_idx = i
                    break
            if change_idx is not None and change_idx > 0:
                from .core.utils import get_first_outfit
                outfit = get_first_outfit(data)
                summary = str(data.get("summary") or "").strip()
                part1 = f"👕 今日穿搭：{outfit}"
                if summary:
                    part1 += f"\n💬 {summary}"
                part1 += "\n📝 日程安排：\n" + render_timeline_block(timeline[:change_idx], start_idx=1)
                part2 = "📝 日程安排（续）：\n" + render_timeline_block(timeline[change_idx:], start_idx=change_idx + 1)
                yield event.plain_result(part1)
                yield event.plain_result(part2)
                return
        yield event.plain_result(text)

    async def _generate_for_event(self, event: AstrMessageEvent, persona_name: str, persona_desc: str, store_key: str, force_regenerate: bool = False, extra_requirement: str | None = None, reset_randoms: bool = False):
        if not self.service.is_persona_configured(persona_name):
            yield event.plain_result(f"当前人格未在 Dayflow 中启用：{persona_name}")
            return

        today = datetime.datetime.now().strftime("%Y-%m-%d")
        session_id = getattr(event, "unified_msg_origin", None)

        existing_before_lock = await self.service.get_life_context(
            session_id=session_id,
            persona_name=persona_name,
            target_date=today,
        )
        if is_schedule_valid(existing_before_lock) and not force_regenerate:
            async for result in self._send_schedule_result(event, persona_name, existing_before_lock):
                yield result
            return

        ok = await self.service.enter_generation(store_key)
        if not ok:
            existing_while_busy = await self.service.get_life_context(
                session_id=session_id,
                persona_name=persona_name,
                target_date=today,
            )
            if is_schedule_valid(existing_while_busy) and not force_regenerate:
                async for result in self._send_schedule_result(event, persona_name, existing_while_busy):
                    yield result
            else:
                yield event.plain_result(f"当前人格 {persona_name} 已有生成任务在进行中，请稍后再试。")
            return

        existing_after_lock = await self.service.get_life_context(
            session_id=session_id,
            persona_name=persona_name,
            target_date=today,
        )
        if is_schedule_valid(existing_after_lock) and not force_regenerate:
            await self.service.exit_generation(store_key)
            async for result in self._send_schedule_result(event, persona_name, existing_after_lock):
                yield result
            return

        if extra_requirement:
            yield event.plain_result(f"🪄 正在为 {persona_name} 定制今日日程，请稍候...")
        elif force_regenerate:
            yield event.plain_result(f"🪄 正在为 {persona_name} 强制重生成今日日程，请稍候...")
        else:
            yield event.plain_result(f"🪄 正在为 {persona_name} 生成今日日程，请稍候...")

        collected: list = []
        try:
            data = await self.service.generate_schedule(event=event, persona_name=store_key, persona_desc=persona_desc, target_date=today, auto_retry=True, extra_requirement=extra_requirement, force_regenerate=reset_randoms)
            if data.get("meta", {}).get("error"):
                collected.append(event.plain_result(f"⚠️ 生成失败：{data.get('memo', '未知错误')}"))
            else:
                persona_cfg = self.service.get_persona_config(persona_name)
                await self.service.save_generated(store_key, data)
                enable_subdivision = bool((persona_cfg or {}).get("enable_subdivision", False))
                if enable_subdivision:
                    sub_events = await self.service._generate_subdivision(
                        result=data,
                        persona_name=persona_name,
                        persona_desc=persona_desc,
                        persona=persona_cfg or {},
                        event=event,
                    )
                    if sub_events:
                        data["sub_events"] = sub_events
                        await self.service.save_generated(store_key, data)
                current_session = getattr(event, "unified_msg_origin", None)
                await self.service.push_schedule_to_targets(store_key, data, exclude_umo=current_session)
                async for result in self._send_schedule_result(event, persona_name, data):
                    collected.append(result)
        finally:
            await self.service.exit_generation(store_key)

        for result in collected:
            yield result

    @filter.command("今日日程", alias={"life_today", "dayflow_today"})
    async def dayflow_today(self, event: AstrMessageEvent):
        persona_ctx = await self.service.resolve_persona_context(event=event)
        persona_name = persona_ctx["persona_name"]
        if not self.service.is_persona_configured(persona_name, persona_ctx.get("persona_id")):
            yield event.plain_result(f"当前人格未在 Dayflow 中启用：{persona_name}")
            return

        today = datetime.datetime.now().strftime("%Y-%m-%d")
        today_schedule = await self.service.get_life_context(
            session_id=getattr(event, "unified_msg_origin", None),
            persona_name=persona_name,
            target_date=today,
        )

        if is_schedule_valid(today_schedule):
            async for result in self._send_schedule_result(event, persona_name, today_schedule):
                yield result
        else:
            yield event.plain_result(f"📅 {persona_name} 今天还没有日程，可以使用 /生成日程 来生成。")

    @filter.command("生成日程", alias={"life_renew", "dayflow_gen"})
    async def dayflow_generate(self, event: AstrMessageEvent):
        persona_ctx = await self.service.resolve_persona_context(event=event)
        persona_name = persona_ctx["persona_name"]
        persona_desc = persona_ctx["persona_desc"]
        if not self.service.is_persona_configured(persona_name, persona_ctx.get("persona_id")):
            yield event.plain_result(f"当前人格未在 Dayflow 中启用：{persona_name}")
            return
        store_key = self.service.normalize_persona_key(persona_name, persona_ctx.get("persona_id"))
        async for result in self._generate_for_event(event, persona_name, persona_desc, store_key, force_regenerate=True, reset_randoms=False):
            yield result

    @filter.command("定制日程", alias={"life_custom", "dayflow_custom"})
    async def dayflow_custom(self, event: AstrMessageEvent):
        message_str = str(getattr(event, "message_str", "") or "").strip()
        extra_requirement = ""
        for cmd in ("定制日程", "life_custom", "dayflow_custom"):
            if message_str.startswith(cmd):
                rest = message_str[len(cmd):].strip()
                if rest:
                    extra_requirement = rest
                break
        if not extra_requirement:
            yield event.plain_result("请提供定制要求，例如：/定制日程 今天穿洛丽塔，下午约会")
            return

        persona_ctx = await self.service.resolve_persona_context(event=event)
        persona_name = persona_ctx["persona_name"]
        persona_desc = persona_ctx["persona_desc"]
        if not self.service.is_persona_configured(persona_name, persona_ctx.get("persona_id")):
            yield event.plain_result(f"当前人格未在 Dayflow 中启用：{persona_name}")
            return
        store_key = self.service.normalize_persona_key(persona_name, persona_ctx.get("persona_id"))
        async for result in self._generate_for_event(
            event, persona_name, persona_desc, store_key,
            force_regenerate=True, extra_requirement=extra_requirement,
            reset_randoms=True,
        ):
            yield result

    @filter.command("明日日程", alias={"life_tomorrow", "dayflow_tomorrow"})
    async def dayflow_tomorrow(self, event: AstrMessageEvent):
        message_str = str(getattr(event, "message_str", "") or "").strip()
        requirement = ""
        for cmd in ("明日日程", "life_tomorrow", "dayflow_tomorrow"):
            if message_str.startswith(cmd):
                rest = message_str[len(cmd):].strip()
                if rest:
                    requirement = rest
                break
        if not requirement:
            yield event.plain_result("请提供定制要求，例如：/明日日程 穿洛丽塔，下午约会")
            return

        persona_ctx = await self.service.resolve_persona_context(event=event)
        persona_name = persona_ctx["persona_name"]
        if not self.service.is_persona_configured(persona_name, persona_ctx.get("persona_id")):
            yield event.plain_result(f"当前人格未在 Dayflow 中启用：{persona_name}")
            return
        store_key = self.service.normalize_persona_key(persona_name, persona_ctx.get("persona_id"))
        self.service.set_tomorrow_custom_request(store_key, requirement)
        tomorrow = (datetime.datetime.now() + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        yield event.plain_result(f"✅ 已为 {persona_name} 设置明日（{tomorrow}）定制日程要求：{requirement}")

    @filter.command("取消明日日程", alias={"life_cancel_tomorrow", "dayflow_cancel_tomorrow"})
    async def dayflow_cancel_tomorrow(self, event: AstrMessageEvent):
        persona_ctx = await self.service.resolve_persona_context(event=event)
        persona_name = persona_ctx["persona_name"]
        if not self.service.is_persona_configured(persona_name, persona_ctx.get("persona_id")):
            yield event.plain_result(f"当前人格未在 Dayflow 中启用：{persona_name}")
            return
        store_key = self.service.normalize_persona_key(persona_name, persona_ctx.get("persona_id"))
        if self.service.clear_tomorrow_custom_request(store_key):
            yield event.plain_result(f"✅ 已取消 {persona_name} 的明日定制日程要求")
        else:
            yield event.plain_result(f"ℹ️ {persona_name} 没有设置明日定制日程要求")

    @filter.command("查看人格日程", alias={"life_personas", "dayflow_personas"})
    async def dayflow_personas(self, event: AstrMessageEvent):
        lines = self.service.describe_personas()
        yield event.plain_result("已启用人格：\n" + "\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("dayflow_debug", alias={"查看日程调试", "日程调试"})
    async def dayflow_debug(self, event: AstrMessageEvent):
        snapshot = await self.service.build_debug_snapshot(event=event)
        yield event.plain_result(
            "[dayflow debug]\n"
            f"persona_name: {snapshot.get('persona_name', '')}\n"
            f"persona_source: {snapshot.get('persona_source', '')}\n"
            f"persona_desc_preview:\n{snapshot.get('persona_desc_preview', '')}\n\n"
            f"location: {snapshot.get('location', '')}\n"
            f"variation_configured: {snapshot.get('variation_configured', '')}\n"
            f"variation_effective: {snapshot.get('variation_effective', '')}\n"
            f"variation_definition: {snapshot.get('variation_definition', '')}\n\n"
            f"outfit_styles_pool: {snapshot.get('outfit_styles_pool', [])}\n"
            f"schedule_main_types_pool: {snapshot.get('schedule_main_types_pool', [])}\n"
            f"core_event_drivers_pool: {snapshot.get('core_event_drivers_pool', [])}\n"
            f"today_weather_pool: {snapshot.get('today_weather_pool', [])}\n\n"
            f"style_research_cache_hit: {snapshot.get('style_research_cache_hit', '')}\n"
            f"style_research_weather: {snapshot.get('style_research_weather', '')}\n"
            f"style_research_query_preview:\n{snapshot.get('style_research_query_preview', '')}\n\n"
            f"style_research_raw_response_preview:\n{snapshot.get('style_research_raw_response_preview', '')}\n\n"
            f"style_research_payload_preview:\n{snapshot.get('style_research_payload_preview', '')}\n\n"
            f"style_research_sources_preview:\n{snapshot.get('style_research_sources_preview', '')}\n\n"
            f"recent_chats_preview:\n{snapshot.get('recent_chats_preview', '')}\n\n"
            f"recent_diaries_preview:\n{snapshot.get('recent_diaries_preview', '')}\n\n"
            f"rendered_prompt_preview:\n{snapshot.get('rendered_prompt_preview', '')}"
        )

    @filter.command("今日细分", alias={"dayflow_sub", "查看细分"})
    async def show_subdivision(self, event: AstrMessageEvent):
        resolved_ctx = await self.service.resolve_persona_context(event=event)
        persona_name = resolved_ctx.get("persona_name") if resolved_ctx else None
        if not persona_name:
            yield event.plain_result("未识别到人格，无法查看细分")
            return

        sub_events = self.service.get_sub_events(persona_name)
        if not sub_events:
            yield event.plain_result(f"[{persona_name}] 今日无细分数据（未启用细分或细分未生成）")
            return

        today = datetime.datetime.now().strftime("%Y-%m-%d")
        store_key = self.service.normalize_persona_key(persona_name)
        data = self.service.store.get_schedule_for_date(store_key, today)
        timeline = data.get("timeline") if data else []

        lines = [f"📋 {persona_name} 今日细分 ({today})", ""]
        for entry in sub_events:
            if not isinstance(entry, dict):
                continue
            si = entry.get("source_index")
            items = entry.get("items") or []
            parent_title = ""
            if isinstance(si, int) and timeline and 0 <= si < len(timeline):
                parent_title = str(timeline[si].get("title") or "")
            lines.append(f"{'─' * 20}")
            lines.append(f"[{si}] {parent_title}")
            for item in items:
                ts = str(item.get("time_start") or "")
                te = str(item.get("time_end") or "")
                t = str(item.get("title") or "")
                d = str(item.get("detail") or "")
                line = f"  {ts}-{te} {t}"
                if d:
                    line += f"（{d}）"
                lines.append(line)

        yield event.plain_result("\n".join(lines))

    @filter.command("生成细分", alias={"dayflow_sub_gen", "重新生成细分"})
    async def generate_subdivision(self, event: AstrMessageEvent):
        resolved_ctx = await self.service.resolve_persona_context(event=event)
        persona_name = resolved_ctx.get("persona_name") if resolved_ctx else None
        if not persona_name:
            yield event.plain_result("未识别到人格，无法生成细分")
            return

        if not self.service.is_persona_configured(persona_name, resolved_ctx.get("persona_id") if resolved_ctx else None):
            yield event.plain_result(f"当前人格未在 Dayflow 中启用：{persona_name}")
            return

        persona_cfg = self.service.get_persona_config(persona_name) or self.service.cfg.find_persona(persona_name)
        if not persona_cfg:
            yield event.plain_result(f"未找到人格配置：{persona_name}")
            return

        if not bool(persona_cfg.get("enable_subdivision", False)):
            yield event.plain_result(f"⚠️ {persona_name} 未启用日程细分，请在配置中开启「启用日程细分」")
            return

        today = datetime.datetime.now().strftime("%Y-%m-%d")
        store_key = self.service.normalize_persona_key(persona_name)
        data = self.service.store.get_schedule_for_date(store_key, today)
        if not data or data.get("meta", {}).get("error"):
            yield event.plain_result(f"⚠️ {persona_name} 今日尚无有效日程，请先生成日程")
            return

        yield event.plain_result(f"🪄 正在为 {persona_name} 重新生成今日细分，请稍候...")

        try:
            sub_events = await self.service._generate_subdivision(
                result=data,
                persona_name=persona_name,
                persona_desc=resolved_ctx.get("persona_desc") or "",
                persona=persona_cfg,
                event=event,
            )
            if sub_events:
                data["sub_events"] = sub_events
                await self.service.save_generated(store_key, data)
                logger.info(f"[dayflow] 细分重新生成成功: persona={persona_name}, count={len(sub_events)}")

                timeline = data.get("timeline") or []
                lines = [f"✅ {persona_name} 今日细分已重新生成 ({today})", ""]
                for entry in sub_events:
                    if not isinstance(entry, dict):
                        continue
                    si = entry.get("source_index")
                    items = entry.get("items") or []
                    parent_title = ""
                    if isinstance(si, int) and timeline and 0 <= si < len(timeline):
                        parent_title = str(timeline[si].get("title") or "")
                    lines.append(f"{'─' * 20}")
                    lines.append(f"[{si}] {parent_title}")
                    for item in items:
                        ts = str(item.get("time_start") or "")
                        te = str(item.get("time_end") or "")
                        t = str(item.get("title") or "")
                        d = str(item.get("detail") or "")
                        line = f"  {ts}-{te} {t}"
                        if d:
                            line += f"（{d}）"
                        lines.append(line)
                yield event.plain_result("\n".join(lines))
            else:
                yield event.plain_result(f"⚠️ {persona_name} 细分生成失败，请稍后重试")
        except Exception as e:
            logger.warning(f"[dayflow] 生成细分异常: persona={persona_name}, error={e}")
            yield event.plain_result(f"⚠️ 细分生成异常：{e}")

    @filter.command("子款式", alias={"dayflow_variants", "查看子款式"})
    async def show_sub_variants(self, event: AstrMessageEvent):
        if not STYLE_SUB_VARIANTS:
            yield event.plain_result("当前没有可用的子款式数据")
            return
        lines = ["👗 风格子款式列表", ""]
        for style_name, variants in STYLE_SUB_VARIANTS.items():
            names = "；".join(v.get("name", "") for v in variants if v.get("name"))
            lines.append(f"{style_name}：")
            lines.append(f"{names}")
            lines.append("")
        yield event.plain_result("\n".join(lines))
