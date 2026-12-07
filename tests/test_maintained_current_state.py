"""Offline regression contracts for the personally maintained DayFlow changes.

Run with: python -B -m unittest discover -s tests -p test_maintained_current_state.py -v
Only synthetic data is used. Namespace packages load the real pure modules without
executing the plugin entry point. AST extraction executes the actual selected
entry-point/service methods, with their infrastructure replaced by local mocks;
it does not validate AstrBot registration, deployment, or image-model behavior.
"""
from __future__ import annotations

import ast
import copy
import datetime
import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "core"
PACKAGE = "_maintained_dayflow_regression"
TZ = datetime.timezone(datetime.timedelta(hours=8))
DAY = "2030-01-02"
MORNING_OUTFIT = "synthetic morning: T-shirt, trousers, low ponytail"
FUTURE_OUTFIT = "synthetic evening: pajamas, loose hair"


def _load_pure_core(name):
    """Avoid both package __init__ files and bytecode filesystem writes."""
    for package_name, directory in ((PACKAGE, ROOT), (PACKAGE + ".core", CORE)):
        if package_name not in sys.modules:
            package = types.ModuleType(package_name)
            package.__path__ = [str(directory)]
            sys.modules[package_name] = package
    qualified_name = PACKAGE + ".core." + name
    spec = importlib.util.spec_from_file_location(qualified_name, CORE / (name + ".py"))
    if spec is None or spec.loader is None:
        raise ImportError("Cannot load pure core module: " + name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[qualified_name] = module
    old_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old_bytecode
    return module


def _extract_exports(path, *, functions=(), assignments=(), class_name=None,
                     methods=(), namespace=None):
    """Compile selected real AST nodes, omitting framework imports/decorators."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    selected = []
    found = set()
    wanted_functions = set(functions)
    wanted_assignments = set(assignments)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted_functions:
            extracted = copy.deepcopy(node)
            extracted.decorator_list = []
            selected.append(extracted)
            found.add(node.name)
        elif isinstance(node, ast.Assign):
            names = {target.id for target in node.targets if isinstance(target, ast.Name)}
            if names & wanted_assignments:
                selected.append(copy.deepcopy(node))
                found.update(names & wanted_assignments)
        elif isinstance(node, ast.ClassDef) and node.name == class_name:
            extracted = copy.deepcopy(node)
            extracted.bases = []
            extracted.keywords = []
            extracted.decorator_list = []
            extracted.body = []
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name in methods:
                    extracted_method = copy.deepcopy(method)
                    extracted_method.decorator_list = []
                    extracted.body.append(extracted_method)
                    found.add(method.name)
            selected.append(extracted)
            found.add(class_name)
    expected = wanted_functions | wanted_assignments | set(methods)
    if class_name:
        expected.add(class_name)
    if expected - found:
        raise AssertionError(f"Missing real definitions in {path}: {sorted(expected - found)}")
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
        ast.alias(name="annotations")], level=0), *selected], type_ignores=[])
    result = dict(namespace or {})
    exec(compile(ast.fix_missing_locations(module), str(path), "exec"), result)
    return result


UTILS = _load_pure_core("utils")
STATE = _load_pure_core("current_state")
_load_pure_core("constants")
CONFIG = _load_pure_core("config")
GENERATOR = _extract_exports(CORE / "generator.py", functions=("is_schedule_valid",))
SERVICE = _extract_exports(
    CORE / "service.py", class_name="DayflowService",
    methods=("normalize_persona_key", "_normalize_style_key", "_style_cache_key",
             "_uses_student_daily_outfit", "_parse_hhmm"),
)
MAIN = _extract_exports(
    ROOT / "main.py", class_name="DayflowPlugin",
    methods=("get_current_life_context", "_effective_schedule_date", "on_llm_request"),
    functions=("_build_injection_text", "_remove_dayflow_injection",
               "_build_presence_injection_text", "_remove_presence_injection",
               "_build_sub_activity_injection_text", "_remove_sub_activity_injection"),
    assignments=("DAYFLOW_INJECTION_HEADER", "DAYFLOW_INJECTION_FOOTER", "_INJECTION_PATTERN",
                 "PRESENCE_INJECTION_HEADER", "PRESENCE_INJECTION_FOOTER", "_PRESENCE_PATTERN",
                 "SUB_ACTIVITY_INJECTION_HEADER", "SUB_ACTIVITY_INJECTION_FOOTER",
                 "_SUB_ACTIVITY_PATTERN"),
    namespace={"datetime": datetime, "re": re,
               "is_schedule_valid": GENERATOR["is_schedule_valid"],
               "build_current_life_state": STATE.build_current_life_state,
               "render_current_life_state": STATE.render_current_life_state},
)


def _at(hour, minute=0, *, day=2):
    return datetime.datetime(2030, 1, day, hour, minute, tzinfo=TZ)


def _item(start, end, title, detail="", outfit_change=None):
    return {"time_start": start, "time_end": end, "title": title,
            "detail": detail, "outfit_change": outfit_change}


def _schedule():
    return {
        "meta": {"date": DAY, "persona_name": "synthetic-persona"},
        "outfit": "stale top-level morning outfit",
        "schedule": "synthetic full-day schedule, including future evening activities",
        "timeline": [
            _item("08:00", "12:00", "synthetic morning", outfit_change=MORNING_OUTFIT),
            _item("12:00", "14:00", "synthetic lunch"),
            _item("14:00", "17:00", "synthetic library block",
                  "read first, then take notes; parent summary contains multiple actions"),
            _item("18:00", "23:00", "synthetic evening", outfit_change=FUTURE_OUTFIT),
        ],
        "sub_events": [{"source_index": 2, "items": [
            _item("14:00", "15:30", "synthetic reading", "read at a synthetic desk"),
            _item("15:30", "17:00", "synthetic notes", "write synthetic notes"),
        ]}],
    }


class CurrentStateTests(unittest.TestCase):
    def test_1440_selects_only_the_active_child(self):
        state = STATE.build_current_life_state(_schedule(), _at(14, 40))
        self.assertEqual(state["activity"]["title"], "synthetic library block")
        self.assertEqual(state["sub_activity"]["title"], "synthetic reading")
        self.assertEqual(state["sub_activity"]["detail"], "read at a synthetic desk")
        self.assertEqual(state["current_time"], "2030-01-02T14:40:00+08:00")
        self.assertEqual(state["schedule_date"], DAY)

    def test_1530_moves_to_the_next_child_at_the_half_open_boundary(self):
        data = _schedule()
        self.assertEqual(STATE.build_current_life_state(data, _at(15, 29))["sub_activity"]["title"],
                         "synthetic reading")
        self.assertEqual(STATE.build_current_life_state(data, _at(15, 30))["sub_activity"]["title"],
                         "synthetic notes")
        self.assertIsNone(STATE.build_current_life_state(data, _at(17)))

    def test_parent_boundary_selects_the_next_parent(self):
        data = _schedule()
        self.assertEqual(STATE.build_current_life_state(data, _at(13, 59))["activity"]["title"],
                         "synthetic lunch")
        self.assertEqual(STATE.build_current_life_state(data, _at(14))["activity"]["title"],
                         "synthetic library block")

    def test_null_outfit_change_inherits_the_latest_started_change(self):
        state = STATE.build_current_life_state(_schedule(), _at(14, 40))
        self.assertEqual(state["outfit"], MORNING_OUTFIT)
        self.assertNotEqual(state["outfit"], FUTURE_OUTFIT)

    def test_effective_change_overrides_stale_top_level_outfit(self):
        data = _schedule()
        self.assertNotEqual(data["outfit"], MORNING_OUTFIT)
        self.assertEqual(STATE.build_current_life_state(data, _at(14, 40))["outfit"], MORNING_OUTFIT)
        self.assertEqual(STATE.build_current_life_state(data, _at(18))["outfit"], FUTURE_OUTFIT)

    def test_no_top_level_or_started_change_does_not_borrow_a_future_outfit(self):
        data = _schedule()
        data.pop("outfit")
        data["timeline"][0]["outfit_change"] = None
        state = STATE.build_current_life_state(data, _at(14, 40))
        self.assertEqual(state["outfit"], "")
        text = STATE.render_current_life_state(state)
        self.assertIn("未知，不提前使用未来换装", text)
        self.assertNotIn(FUTURE_OUTFIT, text)

    def test_top_level_outfit_is_available_when_no_change_has_started(self):
        data = _schedule()
        data["timeline"][0]["outfit_change"] = None
        self.assertEqual(STATE.build_current_life_state(data, _at(14, 40))["outfit"], data["outfit"])

    def test_conflicting_latest_outfit_changes_produce_unknown_outfit(self):
        data = _schedule()
        data["timeline"].append(_item("08:00", "09:00", "past duplicate",
                                      outfit_change="conflicting synthetic outfit"))
        state = STATE.build_current_life_state(data, _at(14, 40))
        self.assertIsNotNone(state)
        self.assertEqual(state["outfit"], "")

    def test_cross_midnight_uses_the_schedule_date_axis(self):
        data = {"meta": {"date": DAY}, "timeline": [
            _item("23:00", "02:00", "synthetic overnight", outfit_change=MORNING_OUTFIT)],
            "sub_events": [{"source_index": 0, "items": [
                _item("23:00", "00:30", "before midnight"),
                _item("00:30", "02:00", "after midnight", "overnight synthetic desk"),
            ]}]}
        self.assertIsNone(STATE.build_current_life_state(data, _at(1)))
        state = STATE.build_current_life_state(data, _at(1, day=3))
        self.assertEqual(state["schedule_date"], DAY)
        self.assertEqual(state["sub_activity"]["title"], "after midnight")
        self.assertEqual(state["outfit"], MORNING_OUTFIT)
        self.assertIsNone(STATE.build_current_life_state(data, _at(2, day=3)))

    def test_invalid_or_unavailable_metadata_is_rejected(self):
        for value in (None, [], "not a day", {}, {"meta": []}, {"meta": ["bad"]},
                      {"meta": {"date": "not-a-date"}},
                      {"meta": {"date": DAY, "error": "synthetic no-data"}}):
            with self.subTest(value=value):
                self.assertIsNone(STATE.build_current_life_state(value, _at(14, 40)))

    def test_stale_or_future_schedule_days_are_rejected(self):
        for date in ("2029-12-31", "2030-01-03"):
            data = _schedule()
            data["meta"]["date"] = date
            with self.subTest(date=date):
                self.assertIsNone(STATE.build_current_life_state(data, _at(14, 40)))
        self.assertIsNone(STATE.build_current_life_state(_schedule(), _at(14, 40, day=3)))

    def test_missing_or_invalid_timeline_is_rejected(self):
        for timeline in (None, {}, [], [_item("invalid", "17:00", "bad time")],
                         [_item("14:00", "14:00", "zero length")]):
            data = _schedule()
            data["timeline"] = timeline
            with self.subTest(timeline=timeline):
                self.assertIsNone(STATE.build_current_life_state(data, _at(14, 40)))

    def test_overlapping_active_parents_are_ambiguous(self):
        data = _schedule()
        data["timeline"].append(_item("14:30", "16:00", "ambiguous parent"))
        self.assertIsNone(STATE.build_current_life_state(data, _at(14, 40)))

    def test_missing_nonlist_or_empty_sub_events_fall_back_to_parent(self):
        for value in (None, {}, "bad", []):
            data = _schedule()
            data["sub_events"] = value
            with self.subTest(value=value):
                state = STATE.build_current_life_state(data, _at(14, 40))
                self.assertIsNone(state["sub_activity"])
                self.assertIn(data["timeline"][2]["detail"], STATE.render_current_life_state(state))
        data = _schedule()
        data.pop("sub_events")
        self.assertIsNone(STATE.build_current_life_state(data, _at(14, 40))["sub_activity"])

    def test_invalid_or_unreliable_child_groups_fall_back_to_parent(self):
        invalid_groups = {
            "missing items": {"source_index": 2},
            "nonlist items": {"source_index": 2, "items": {}},
            "empty items": {"source_index": 2, "items": []},
            "non-dict child": {"source_index": 2, "items": [None]},
            "invalid time": {"source_index": 2, "items": [_item("bad", "17:00", "bad")]},
            "overlap": {"source_index": 2, "items": [
                _item("14:00", "16:00", "first"), _item("15:00", "17:00", "second")]},
            "starts before parent": {"source_index": 2, "items": [_item("13:59", "15:00", "bad")]},
            "ends after parent": {"source_index": 2, "items": [_item("14:00", "17:01", "bad")]},
            "blank active child": {"source_index": 2, "items": [_item("14:00", "17:00", "", "")]},
            "child gap": {"source_index": 2, "items": [_item("15:00", "17:00", "later")]},
            "wrong source": {"source_index": 1, "items": [_item("14:00", "17:00", "wrong")]},
            "string source": {"source_index": "2", "items": [_item("14:00", "17:00", "wrong")]},
            "invalid inactive sibling": {"source_index": 2, "items": [
                _item("14:00", "15:00", "otherwise valid"),
                _item("16:00", "17:01", "invalid sibling")]},
        }
        for label, group in invalid_groups.items():
            with self.subTest(reason=label):
                data = _schedule()
                data["sub_events"] = [group]
                state = STATE.build_current_life_state(data, _at(14, 40))
                self.assertIsNotNone(state)
                self.assertIsNone(state["sub_activity"])
                self.assertIn(data["timeline"][2]["detail"], STATE.render_current_life_state(state))

    def test_duplicate_child_groups_and_boolean_source_do_not_claim_a_parent(self):
        data = _schedule()
        data["sub_events"].append(copy.deepcopy(data["sub_events"][0]))
        self.assertIsNone(STATE.build_current_life_state(data, _at(14, 40))["sub_activity"])
        data = _schedule()
        data["timeline"] = [data["timeline"][2]]
        data["sub_events"][0]["source_index"] = False
        self.assertIsNone(STATE.build_current_life_state(data, _at(14, 40))["sub_activity"])

    def test_rendering_uses_current_child_without_repeating_parent_action_sequence(self):
        data = _schedule()
        text = STATE.render_current_life_state(STATE.build_current_life_state(data, _at(14, 40)))
        self.assertIn("synthetic reading", text)
        self.assertNotIn("synthetic notes", text)
        self.assertNotIn(data["timeline"][2]["detail"], text)
        self.assertIn(MORNING_OUTFIT, text)
        self.assertNotIn(FUTURE_OUTFIT, text)

    def test_selecting_and_rendering_do_not_mutate_the_input_day(self):
        data = _schedule()
        original = copy.deepcopy(data)
        state = STATE.build_current_life_state(data, _at(14, 40))
        STATE.render_current_life_state(state)
        self.assertEqual(data, original)


class EntryPointContracts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.logger = mock.Mock(spec=("debug", "info", "warning"))
        self.logger_patch = mock.patch.dict(MAIN, {"logger": self.logger})
        self.logger_patch.start()
        self.addCleanup(self.logger_patch.stop)
        self.plugin = MAIN["DayflowPlugin"]()
        self.service = SERVICE["DayflowService"]()
        self.service._resolve_persona_context_internal = mock.AsyncMock(return_value={
            "persona_name": "synthetic-persona", "persona_id": "synthetic-id"})
        self.service.get_persona_config = mock.Mock(return_value={"schedule_switch_time": "07:00"})
        self.service.get_life_context = mock.AsyncMock(return_value=_schedule())
        self.service.build_presence_injection = mock.Mock(return_value=None)
        self.plugin.service = self.service
        self.event = types.SimpleNamespace(unified_msg_origin="synthetic:test:session")

    def _freeze(self, instant):
        clock = mock.Mock()
        clock.now.return_value.astimezone.return_value = instant
        patcher = mock.patch.dict(MAIN, {"datetime": types.SimpleNamespace(
            datetime=clock, timedelta=datetime.timedelta)})
        patcher.start()
        self.addCleanup(patcher.stop)
        return clock

    async def test_getter_uses_one_clock_and_explicit_effective_day(self):
        clock = self._freeze(_at(14, 40))
        state = await self.plugin.get_current_life_context(
            session_id="synthetic:test:session", persona_name="synthetic-persona")
        clock.now.assert_called_once_with()
        self.service.get_life_context.assert_awaited_once_with(
            session_id="synthetic:test:session", persona_name="synthetic-persona", target_date=DAY)
        self.assertEqual(state["sub_activity"]["title"], "synthetic reading")
        self.assertIn(MORNING_OUTFIT, state["selfie_context"])
        self.assertNotIn(FUTURE_OUTFIT, state["selfie_context"])

    async def test_getter_before_switch_uses_previous_schedule_day(self):
        self._freeze(_at(1, day=3))
        data = {"meta": {"date": DAY}, "timeline": [
            _item("23:00", "02:00", "overnight", outfit_change=MORNING_OUTFIT)]}
        self.service.get_life_context.return_value = data
        state = await self.plugin.get_current_life_context(session_id="synthetic:test:session")
        self.assertEqual(state["schedule_date"], DAY)
        self.assertEqual(self.service.get_life_context.await_args.kwargs["target_date"], DAY)

    async def test_getter_at_switch_uses_new_day(self):
        self._freeze(_at(7, day=3))
        self.service.get_life_context.return_value = {"meta": {"date": "2030-01-03"},
            "timeline": [_item("07:00", "08:00", "new synthetic day")]}
        state = await self.plugin.get_current_life_context(session_id="synthetic:test:session")
        self.assertEqual(state["schedule_date"], "2030-01-03")
        self.assertEqual(self.service.get_life_context.await_args.kwargs["target_date"], "2030-01-03")

    async def test_getter_no_data_returns_no_current_state(self):
        self._freeze(_at(14, 40))
        self.service.get_life_context.return_value = {"meta": {"date": DAY, "error": "no data"}}
        self.assertIsNone(await self.plugin.get_current_life_context(session_id="synthetic:test:session"))

    async def test_no_data_cleans_stale_schedule_and_current_state_injections(self):
        self._freeze(_at(14, 40))
        self.service.get_life_context.return_value = {"meta": {"date": DAY, "error": "no data"}}
        req = types.SimpleNamespace(system_prompt=(
            "keep synthetic system policy\n<DayFlow-Schedule>stale schedule</DayFlow-Schedule>\n"
            "<DayFlow-Current-Activity>stale state</DayFlow-Current-Activity>"))
        await self.plugin.on_llm_request(self.event, req)
        self.assertEqual(req.system_prompt, "keep synthetic system policy")
        self.service.get_life_context.assert_awaited_once_with(
            session_id="synthetic:test:session", target_date=DAY)
        self.logger.warning.assert_not_called()

    async def test_read_error_still_cleans_stale_injections(self):
        self._freeze(_at(14, 40))
        self.service.get_life_context.side_effect = RuntimeError("synthetic read failure")
        req = types.SimpleNamespace(system_prompt=(
            "keep policy\n<DayFlow-Schedule>stale</DayFlow-Schedule>\n"
            "<DayFlow-Current-Activity>stale</DayFlow-Current-Activity>"))
        await self.plugin.on_llm_request(self.event, req)
        self.assertEqual(req.system_prompt, "keep policy")
        self.logger.warning.assert_called_once()
        self.assertIn("synthetic read failure", self.logger.warning.call_args.args[0])

    async def test_hook_replaces_old_blocks_and_keeps_one_current_block(self):
        clock = self._freeze(_at(14, 40))
        req = types.SimpleNamespace(system_prompt=(
            "keep policy\n<DayFlow-Schedule>stale</DayFlow-Schedule>\n"
            "<DayFlow-Current-Activity>stale</DayFlow-Current-Activity>"))
        await self.plugin.on_llm_request(self.event, req)
        clock.now.assert_called_once_with()
        self.assertEqual(req.system_prompt.count("<DayFlow-Schedule>"), 1)
        self.assertEqual(req.system_prompt.count("<DayFlow-Current-Activity>"), 1)
        self.assertIn("keep policy", req.system_prompt)
        self.assertNotIn("<DayFlow-Schedule>stale</DayFlow-Schedule>", req.system_prompt)
        self.assertNotIn("<DayFlow-Current-Activity>stale</DayFlow-Current-Activity>", req.system_prompt)
        current = req.system_prompt.split("<DayFlow-Current-Activity>", 1)[1].split(
            "</DayFlow-Current-Activity>", 1)[0]
        self.assertIn("synthetic reading", current)
        self.assertNotIn("synthetic notes", current)
        self.assertIn(MORNING_OUTFIT, current)
        self.assertNotIn(FUTURE_OUTFIT, current)
        self.assertIn("全天计划背景", req.system_prompt)
        self.logger.warning.assert_not_called()

    async def test_hook_before_switch_uses_same_previous_day_as_getter(self):
        clock = self._freeze(_at(1, day=3))
        self.service.get_life_context.return_value = {"meta": {"date": DAY},
            "schedule": "synthetic overnight background", "timeline": [
                _item("23:00", "02:00", "overnight", outfit_change=MORNING_OUTFIT)]}
        req = types.SimpleNamespace(system_prompt="keep policy")
        await self.plugin.on_llm_request(self.event, req)
        clock.now.assert_called_once_with()
        self.assertEqual(self.service.get_life_context.await_args.kwargs["target_date"], DAY)
        self.assertIn("有效日程日期：" + DAY, req.system_prompt)
        self.assertIn("2030-01-03T01:00:00+08:00", req.system_prompt)
        self.logger.warning.assert_not_called()


class DailyPolicyContracts(unittest.TestCase):
    def setUp(self):
        self.service = SERVICE["DayflowService"]()
        self.service.cfg = CONFIG.DayflowConfig({"personas": [
            {"select_persona": "feibao", "aliases": ["synthetic-feibao"],
             "display_name": "Synthetic Alias"},
            {"select_persona": "synthetic-other"},
        ]})

    def test_all_ten_daily_styles_are_enabled_only_for_target_persona(self):
        styles = ("校园休闲风", "卫衣牛仔风", "针织开衫日常风", "简洁T恤日常风", "衬衫休闲风",
                  "运动休闲风", "图书馆自习简约风", "宿舍舒适居家风", "日常出行通勤风", "清新裙装日常风")
        for style in styles:
            with self.subTest(style=style):
                self.assertTrue(self.service._uses_student_daily_outfit("synthetic-feibao", style))
                self.assertFalse(self.service._uses_student_daily_outfit("synthetic-other", style))
                self.assertTrue(self.service._style_cache_key("feibao", style).endswith("::student_daily_v1"))

    def test_actual_config_aliases_share_target_daily_cache_key(self):
        expected = self.service._style_cache_key("feibao", "卫衣牛仔风")
        self.assertEqual(expected, "feibao::卫衣牛仔风::student_daily_v1")
        for alias in ("synthetic-feibao", "synthetic alias", " FEIBAO "):
            with self.subTest(alias=alias):
                self.assertEqual(self.service._style_cache_key(alias, "卫衣牛仔风"), expected)

    def test_other_personas_and_themed_styles_keep_original_cache_namespace(self):
        self.assertFalse(self.service._uses_student_daily_outfit("feibao", "synthetic cosplay"))
        self.assertFalse(self.service._uses_student_daily_outfit(None, "卫衣牛仔风"))
        self.assertEqual(self.service._style_cache_key("feibao", "synthetic cosplay"),
                         "feibao::syntheticcosplay")
        self.assertEqual(self.service._style_cache_key("synthetic-other", "卫衣牛仔风"),
                         "synthetic-other::卫衣牛仔风")
        self.assertEqual(self.service._style_cache_key(None, "卫衣牛仔风"), "__global__::卫衣牛仔风")


if __name__ == "__main__":
    unittest.main()
