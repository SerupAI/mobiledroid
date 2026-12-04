"""Self-healing scripts: matcher, recorder, runner, repair, OmniParser, service."""

import json
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agent.actions import Action, ActionType
from src.agent.agent import AgentStep
from src.automation import matcher, recorder
from src.automation.omniparser import OmniParserLocator, best_match
from src.automation.repair import LLMRepairer, parse_steps
from src.automation.runner import ScriptRunner
from src.automation.script import Script, Step, Target, fill_variables, missing_variables


def el(rid="", text="", desc="", cls="android.widget.Button", box=(0, 0, 100, 100)):
    l, t, r, b = box
    return {
        "resource_id": rid, "text": text, "content_desc": desc, "class": cls,
        "bounds": {"left": l, "top": t, "right": r, "bottom": b},
        "center": {"x": (l + r) // 2, "y": (t + b) // 2},
    }


POST_BTN = el(rid="com.app:id/post", text="Post", box=(400, 2000, 680, 2100))
CAPTION = el(rid="com.app:id/caption", cls="android.widget.EditText", box=(0, 300, 1080, 500))
LIKE_1 = el(rid="com.app:id/like", desc="Like", box=(50, 600, 150, 700))
LIKE_2 = el(rid="com.app:id/like", desc="Like", box=(50, 1600, 150, 1700))
CONTAINER = el(rid="com.app:id/feed", cls="android.widget.FrameLayout", box=(0, 0, 1080, 2400))


class FakeDevice:
    """Plays a sequence of UI screens; records every action."""

    def __init__(self, screens, size=(1080, 2400)):
        self.screens = list(screens)
        self.size = size
        self.actions = []

    async def ui_elements(self):
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    async def screenshot_b64(self):
        return "SHOT", *self.size

    async def screen_size(self):
        return self.size

    async def tap(self, x, y):
        self.actions.append(("tap", x, y))

    async def long_press(self, x, y, d):
        self.actions.append(("long_press", x, y, d))

    async def swipe(self, *a):
        self.actions.append(("swipe", *a))

    async def type_text(self, text):
        self.actions.append(("type", text))

    async def key(self, name):
        self.actions.append(("key", name))

    async def launch(self, package):
        self.actions.append(("launch", package))


async def no_sleep(_):
    return None


def runner(device, **kw):
    return ScriptRunner(device, sleep=no_sleep, rng=random.Random(1), **kw)


# ---------------------------------------------------------------- format


class TestScriptFormat:
    def test_round_trip(self):
        data = {
            "name": "post", "task": "Post a photo", "package": "com.app", "version": 3,
            "steps": [
                {"action": "launch", "package": "com.app"},
                {"action": "tap", "target": {"resource_id": "com.app:id/post", "label": "Post", "index": 1}},
                {"action": "type", "text": "{{caption}}"},
                {"action": "wait", "wait_ms": [500, 900]},
                {"action": "tap", "target": {"text": "Not now"}, "optional": True},
            ],
        }
        assert Script.from_dict(data).to_dict() == data

    def test_unknown_action_rejected(self):
        with pytest.raises(ValueError):
            Step.from_dict({"action": "teleport"})

    def test_variables(self):
        s = Script.from_dict({"name": "n", "task": "t", "steps": [{"action": "type", "text": "{{caption}} {{tag}}"}]})
        assert missing_variables(s, {"caption": "hi"}) == ["tag"]
        assert fill_variables("{{caption}}!", {"caption": "hi"}) == "hi!"
        assert fill_variables("{{nope}}", {"caption": "hi"}) == "{{nope}}"


# --------------------------------------------------------------- matcher


class TestMatcher:
    def test_find_by_id_and_index(self):
        t = Target(resource_id="com.app:id/like", index=1)
        assert matcher.find(t, [LIKE_2, LIKE_1]) is LIKE_2  # sorted by position

    def test_text_match_ignores_case(self):
        assert matcher.find(Target(text="post"), [POST_BTN]) is POST_BTN

    def test_no_selector_no_match(self):
        assert matcher.find(Target(label="something"), [POST_BTN]) is None

    def test_element_at_picks_smallest(self):
        assert matcher.element_at(100, 650, [CONTAINER, LIKE_1]) is LIKE_1

    def test_target_for_disambiguates_duplicate_ids(self):
        t = matcher.target_for(LIKE_2, [LIKE_1, LIKE_2])
        assert t.resource_id == "com.app:id/like" and t.content_desc == "Like"
        assert t.index == 1
        assert matcher.find(t, [LIKE_1, LIKE_2]) is LIKE_2


# -------------------------------------------------------------- recorder


def agent_step(n, action, result, elements=None):
    return AgentStep(step_number=n, action=action, result=result, ui_elements=elements or [], screen_size=(1080, 2400))


class TestRecorder:
    def test_records_selectors_not_pixels(self):
        steps = [
            agent_step(1, Action(ActionType.TAP, {"x": 0.5, "y": 0.85}, "tap post"), {"success": True, "x": 540, "y": 2050, "type": "tap"}, [CONTAINER, POST_BTN]),
            agent_step(2, Action(ActionType.TYPE, {"text": "hello"}, "caption"), {"success": True}),
            agent_step(3, Action(ActionType.TAP, {"x": 0.1, "y": 0.1}, "blank"), {"success": True, "x": 2000, "y": 2300}, [POST_BTN]),
            agent_step(4, Action(ActionType.TAP, {"x": 0.1, "y": 0.1}, "bad"), {"error": "boom"}),
            agent_step(5, Action(ActionType.DONE, {"result": "ok"}, "done"), {"completed": True}),
        ]
        script = recorder.record("post", "Post something", steps, package="com.app")
        assert [s.action for s in script.steps] == ["tap", "type", "tap"]
        assert script.steps[0].target.resource_id == "com.app:id/post"
        assert script.steps[0].point == [0.5, 0.8542]
        assert script.steps[1].text == "hello"
        assert script.steps[2].target is None and script.steps[2].point

    def test_guess_package(self):
        steps = [agent_step(1, Action(ActionType.BACK, {}, ""), {"success": True}, [POST_BTN, CAPTION, el(rid="android:id/content")])]
        assert recorder.guess_package(steps) == "com.app"


# ---------------------------------------------------------------- runner


@pytest.mark.asyncio
class TestRunner:
    async def test_runs_without_ai(self):
        dev = FakeDevice([[POST_BTN, CAPTION]])
        script = Script.from_dict({"name": "n", "task": "t", "steps": [
            {"action": "launch", "package": "com.app"},
            {"action": "type", "target": {"resource_id": "com.app:id/caption"}, "text": "{{caption}}"},
            {"action": "tap", "target": {"resource_id": "com.app:id/post"}},
            {"action": "back"},
        ]})
        result = await runner(dev).run(script, {"caption": "hello there"})
        assert result.success and result.repairs == 0 and result.script is None
        assert dev.actions == [
            ("launch", "com.app"), ("tap", 540, 400), ("type", "hello there"), ("tap", 540, 2050), ("key", "back"),
        ]

    async def test_waits_for_element_to_appear(self):
        dev = FakeDevice([[], [], [POST_BTN]])
        script = Script(name="n", task="t", steps=[Step("tap", target=Target(resource_id="com.app:id/post"))])
        assert (await runner(dev).run(script)).success

    async def test_optional_popup_is_skipped(self):
        dev = FakeDevice([[POST_BTN]])
        script = Script(name="n", task="t", steps=[
            Step("tap", target=Target(text="Not now"), optional=True, timeout_ms=1000),
            Step("tap", target=Target(resource_id="com.app:id/post")),
        ])
        result = await runner(dev).run(script)
        assert result.success and result.skipped == [0]
        assert dev.actions == [("tap", 540, 2050)]

    async def test_fails_without_repairer(self):
        dev = FakeDevice([[CAPTION]])
        script = Script(name="n", task="t", steps=[Step("tap", target=Target(resource_id="com.app:id/post"), timeout_ms=1000)])
        result = await runner(dev).run(script)
        assert not result.success and result.failed_step == 0 and "not found" in result.error

    async def test_repair_replaces_step_and_bumps_version(self):
        renamed = el(rid="com.app:id/share", text="Share", box=(400, 2000, 680, 2100))
        dev = FakeDevice([[renamed]])
        repairer = MagicMock()
        repairer.repair = AsyncMock(return_value=[Step("tap", target=Target(resource_id="com.app:id/share", label="Share"))])
        script = Script(name="n", task="t", version=4, steps=[Step("tap", target=Target(resource_id="com.app:id/post"), timeout_ms=1000)])

        result = await runner(dev, repairer=repairer).run(script)

        assert result.success and result.repairs == 1
        assert result.script.version == 5
        assert result.script.steps[0].target.resource_id == "com.app:id/share"
        assert dev.actions == [("tap", 540, 2050)]
        args = repairer.repair.call_args.args
        assert args[1] == 0 and "not found" in args[2]

    async def test_repairs_are_capped(self):
        dev = FakeDevice([[CAPTION]])
        repairer = MagicMock()
        repairer.repair = AsyncMock(return_value=[Step("tap", target=Target(resource_id="still:id/missing"), timeout_ms=1000)])
        script = Script(name="n", task="t", steps=[Step("tap", target=Target(resource_id="com.app:id/post"), timeout_ms=1000)])
        result = await runner(dev, repairer=repairer, max_repairs=2).run(script)
        assert not result.success and result.repairs == 2

    async def test_omniparser_used_when_ui_tree_lacks_element(self):
        dev = FakeDevice([[]])
        locator = MagicMock()
        locator.locate = AsyncMock(return_value=(300, 900))
        script = Script(name="n", task="t", steps=[Step("tap", target=Target(text="Buy", label="Buy button"), timeout_ms=1000)])
        result = await runner(dev, locator=locator).run(script)
        assert result.success and dev.actions == [("tap", 300, 900)]
        assert locator.locate.call_args.args[0] == "Buy button"

    async def test_missing_variable_fails_step(self):
        dev = FakeDevice([[]])
        script = Script(name="n", task="t", steps=[Step("type", text="{{caption}}")])
        result = await runner(dev).run(script, {})
        assert not result.success and "missing variable" in result.error

    async def test_swipe_uses_fractions(self):
        dev = FakeDevice([[]])
        script = Script(name="n", task="t", steps=[Step("swipe", swipe=[0.5, 0.8, 0.5, 0.2], duration_ms=400)])
        await runner(dev).run(script)
        assert dev.actions == [("swipe", 540, 1920, 540, 480, 400)]


# ---------------------------------------------------------------- repair


class TestRepair:
    def test_parse_steps_from_fenced_json(self):
        text = 'Sure.\n```json\n{"steps": [{"action": "tap", "target": {"text": "OK"}}], "reason": "renamed"}\n```'
        steps = parse_steps(text)
        assert steps[0].target.text == "OK"

    @pytest.mark.asyncio
    async def test_llm_repairer_sends_context(self):
        llm = MagicMock()
        llm.create_message = AsyncMock(return_value=(json.dumps({"steps": [{"action": "back"}]}), 321))
        rep = LLMRepairer(llm, model="claude-sonnet-5-5", screen_size=(1080, 2400))
        script = Script(name="n", task="Post a photo", steps=[Step("launch", package="com.app"), Step("tap", target=Target(text="Post"))])

        steps = await rep.repair(script, 1, "element not found: tap Post", [POST_BTN], "IMG")

        assert [s.action for s in steps] == ["back"] and rep.tokens_used == 321
        content = llm.create_message.call_args.kwargs["messages"][0]["content"]
        assert ">>> FAILED 1:" in content[0]["text"]
        assert "com.app:id/post" in content[0]["text"]
        assert content[1]["source"]["data"] == "IMG"


# ------------------------------------------------------------ omniparser


class TestOmniParser:
    ITEMS = [
        {"type": "text", "bbox": [0.1, 0.1, 0.3, 0.15], "interactivity": False, "content": "Welcome"},
        {"type": "icon", "bbox": [0.4, 0.8, 0.6, 0.9], "interactivity": True, "content": "Buy now "},
    ]

    def test_best_match(self):
        assert best_match("buy now", self.ITEMS)["content"] == "Buy now "
        assert best_match("Checkout", self.ITEMS) is None

    @pytest.mark.asyncio
    async def test_locate_converts_fractions_to_pixels(self, monkeypatch):
        response = MagicMock()
        response.json.return_value = {"parsed_content_list": self.ITEMS}
        client = MagicMock()
        client.post = AsyncMock(return_value=response)
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        monkeypatch.setattr("src.automation.omniparser.httpx.AsyncClient", lambda **kw: client)

        point = await OmniParserLocator("http://omni:8000").locate("Buy now", "B64", 1080, 2400)
        assert point == (540, 2040)
        assert client.post.call_args.args[0] == "http://omni:8000/parse/"


# --------------------------------------------------------------- service


@pytest.mark.asyncio
async def test_service_run_persists_repair(db_session, monkeypatch):
    from src.models.automation_script import AutomationScript
    from src.services import automation_service as svc

    renamed = el(rid="com.app:id/share", text="Share", box=(400, 2000, 680, 2100))
    dev = FakeDevice([[renamed]])
    monkeypatch.setattr(svc, "adb", MagicMock())
    monkeypatch.setattr(svc, "AdbDeviceIO", lambda device: dev)
    monkeypatch.setattr(svc, "ScriptRunner", lambda io, **kw: ScriptRunner(io, sleep=no_sleep, **kw))

    async def fake_config(self):
        return SimpleNamespace(provider_name="anthropic", api_key="k", model_name="claude-sonnet-5-5", temperature=0.0)

    monkeypatch.setattr(svc.AutomationService, "_llm_config", fake_config)
    llm = MagicMock()
    llm.create_message = AsyncMock(return_value=(
        json.dumps({"steps": [{"action": "tap", "target": {"resource_id": "com.app:id/share", "label": "Share"}}]}), 50
    ))
    monkeypatch.setattr(svc, "create_llm_client", lambda *a, **k: llm)

    row = AutomationScript(
        id="s1", name="post", task="Post", version=1,
        steps=[{"action": "tap", "target": {"resource_id": "com.app:id/post"}, "timeout_ms": 1000}],
    )
    db_session.add(row)
    await db_session.flush()

    result = await svc.AutomationService(db_session).run(row, "p1")

    assert result.success
    assert row.version == 2 and row.repair_count == 1 and row.run_count == 1 and row.success_count == 1
    assert row.steps[0]["target"]["resource_id"] == "com.app:id/share"
    assert row.ai_tokens_used == 50
