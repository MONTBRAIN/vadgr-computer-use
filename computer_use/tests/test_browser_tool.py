# Copyright 2026 Victor Santiago Montaño Diaz
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0

"""The browser / browser_eval MCP tools against a FakeBridge (no browser)."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from computer_use.browser import tool as T
from computer_use.browser.bridge import BridgeStatus, FakeBridge
from computer_use.browser.protocol import BrowserError, BrowserErrorCode

pytestmark = pytest.mark.usefixtures("schema_six_typing_runtime")


class TestOpRouting:
    def test_navigate_maps_params(self):
        fake = FakeBridge(responses={"navigate": {"url": "u", "title": "t"}})
        out = T.browser(op="navigate", bridge=fake, url="https://e.com")
        assert out == {"url": "u", "title": "t"}
        assert fake.calls == [("navigate", {"url": "https://e.com", "wait": "load"})]

    def test_click_passes_selector(self):
        fake = FakeBridge(responses={"click": {"clicked": True}})
        out = T.browser(op="click", bridge=fake, selector="#submit")
        assert out == {"clicked": True}
        assert fake.calls[0][0] == "click"
        assert fake.calls[0][1]["selector"] == "#submit"

    def test_fill_forwards_text_and_flags(self):
        fake = FakeBridge(responses={"fill": {"typed": 5}})
        out = T.browser(op="fill", bridge=fake, selector="#n", text="hello", submit=True)
        assert out == {"typed": 5}
        params = fake.calls[0][1]
        assert params["selector"] == "#n"
        assert params["text"] == "hello"
        assert params["submit"] is True

    def test_human_type_streams_one_validated_schedule(self):
        def respond(**params):
            stream = params["typing_stream"]
            action = stream["action"]
            if action == "finish":
                return {"human": True, "units": 3}
            if action == "chunk":
                return {"completed_units": stream["confirmed_units"] + len(stream["units"])}
            return {"completed_units": 0}

        fake = FakeBridge(responses={"human_type_stream": respond})
        result = T.browser(
            op="type",
            bridge=fake,
            selector="#n",
            text="abc",
            human=True,
            wpm=60,
            iki_cv=0,
        )
        assert result == {"human": True, "units": 3}
        actions = [params["typing_stream"]["action"] for _, params in fake.calls]
        assert actions == ["begin", "chunk", "finish"]
        assert callable(fake.calls[0][1]["_cancelled"])
        begin = fake.calls[0][1]["typing_stream"]
        assert begin["nominal_wpm"] == 60
        chunk = fake.calls[1][1]["typing_stream"]
        delays = [unit["delay_before_ms"] for unit in chunk["units"]]
        assert delays[0] == 0
        assert delays[1] == pytest.approx(delays[2])
        assert delays[1] > 0

    def test_default_human_type_allows_a_plan_longer_than_sixty_seconds(self):
        def respond(**params):
            stream = params["typing_stream"]
            action = stream["action"]
            if action == "finish":
                return {"human": True, "units": 80}
            if action == "chunk":
                return {"completed_units": stream["confirmed_units"] + len(stream["units"])}
            return {"completed_units": 0}

        fake = FakeBridge(responses={"human_type_stream": respond})
        result = T.browser(
            op="type",
            bridge=fake,
            selector="#n",
            text="a" * 80,
            human=True,
            wpm=10,
            iki_cv=0,
        )
        assert result["units"] == 80
        assert fake.calls[0][1]["typing_stream"]["predicted_ms"] > 60_000

    def test_explicit_human_deadline_refuses_before_bridge_dispatch(self):
        fake = FakeBridge()
        with pytest.raises(ToolError, match="typing_deadline_exceeded"):
            T.browser(
                op="type",
                bridge=fake,
                selector="#n",
                text="abcdef",
                human=True,
                wpm=10,
                iki_cv=0,
                timeout=100,
            )
        assert fake.calls == []

    def test_explicit_deadline_cannot_be_extended_by_finish_transport(
        self, monkeypatch
    ):
        now = [0.0]
        monkeypatch.setattr(T.time, "monotonic", lambda: now[0])

        def respond(**params):
            action = params["typing_stream"]["action"]
            if action == "finish":
                now[0] = 0.006
                return {"human": True, "units": 0}
            return {"completed_units": 0}

        fake = FakeBridge(responses={"human_type_stream": respond})
        with pytest.raises(ToolError, match="typing_deadline_exceeded"):
            T.browser(
                op="type",
                bridge=fake,
                selector="#n",
                text="",
                human=True,
                timeout=5,
            )
        actions = [params["typing_stream"]["action"] for _, params in fake.calls]
        assert actions == ["begin", "finish", "abort"]

    def test_human_stream_aborts_after_a_dispatched_chunk_fails(self):
        actions = []

        def respond(**params):
            action = params["typing_stream"]["action"]
            actions.append(action)
            if action == "chunk":
                raise BrowserError(BrowserErrorCode.NOT_CONNECTED, "lost after dispatch")
            return {"completed_units": 0}

        fake = FakeBridge(responses={"human_type_stream": respond})
        with pytest.raises(ToolError, match="typing_state_uncertain"):
            T.browser(
                op="type",
                bridge=fake,
                selector="#n",
                text="abc",
                human=True,
            )
        assert actions == ["begin", "chunk", "abort"]

    def test_invalid_human_options_fail_before_bridge_dispatch(self):
        fake = FakeBridge()
        with pytest.raises(ToolError):
            T.browser(op="type", bridge=fake, selector="#n", text="abc", wpm=60)
        assert fake.calls == []

    def test_query_defaults(self):
        fake = FakeBridge(responses={"query": []})
        T.browser(op="query", bridge=fake, selector=".x")
        params = fake.calls[0][1]
        assert params["by"] == "css"
        assert params["all"] is False

    def test_press_forwards_key(self):
        fake = FakeBridge(responses={"press": {"pressed": "Enter"}})
        out = T.browser(op="press", bridge=fake, key="Enter", selector="#x")
        assert out == {"pressed": "Enter"}
        params = fake.calls[0][1]
        assert params["key"] == "Enter"
        assert params["selector"] == "#x"

    def test_accessibility_tree_op(self):
        fake = FakeBridge(responses={"accessibility_tree": {"nodes": []}})
        out = T.browser(op="accessibility_tree", bridge=fake)
        assert out == {"nodes": []}
        assert fake.calls[0][0] == "accessibility_tree"

    def test_unknown_op_raises_tool_error(self):
        fake = FakeBridge()
        with pytest.raises(ToolError):
            T.browser(op="teleport", bridge=fake)

    def test_eval_is_not_a_browser_op(self):
        # `eval` is the separate browser_eval tool, not reachable via browser().
        fake = FakeBridge()
        with pytest.raises(ToolError):
            T.browser(op="eval", bridge=fake, expression="1+1")


class TestStatusOp:
    def test_status_returns_dict(self):
        st = BridgeStatus(connected=True, browsers=["chrome"], setup=True, reason=None)
        fake = FakeBridge(status=st)
        out = T.browser(op="status", bridge=fake)
        assert out == {
            "connected": True,
            "browsers": ["chrome"],
            "setup": True,
            "reason": None,
            "profiles": [],
        }

    def test_status_carries_profiles(self):
        st = BridgeStatus(
            connected=True,
            browsers=["chrome"],
            setup=True,
            reason=None,
            profiles=[
                {
                    "profile_id": "work",
                    "browser": "chrome",
                    "is_current": True,
                    "sample_tab_titles": ["Gmail"],
                }
            ],
        )
        fake = FakeBridge(status=st)
        out = T.browser(op="status", bridge=fake)
        assert out["profiles"][0]["profile_id"] == "work"

    def test_status_never_touches_a_page(self):
        fake = FakeBridge(connected=False)
        out = T.browser(op="status", bridge=fake)
        assert out["connected"] is False
        # status must not have gone through send()
        assert fake.calls == []


class TestErrorMapping:
    def test_browser_error_becomes_tool_error_with_remediation(self):
        err = BrowserError(
            BrowserErrorCode.NOT_CONNECTED,
            "no session",
            remediation="open Chrome",
            fallback="use screenshot fallback",
        )
        fake = FakeBridge(responses={"click": err})
        with pytest.raises(ToolError) as ei:
            T.browser(op="click", bridge=fake, selector="#x")
        text = str(ei.value)
        assert "no session" in text
        assert "open Chrome" in text
        assert "use screenshot fallback" in text

    def test_op_failed_carries_page_reason(self):
        err = BrowserError(BrowserErrorCode.OP_FAILED, "no element matches #x")
        fake = FakeBridge(responses={"click": err})
        with pytest.raises(ToolError) as ei:
            T.browser(op="click", bridge=fake, selector="#x")
        assert "no element matches #x" in str(ei.value)


class TestTargetingOps:
    def test_use_target_owned_default(self):
        fake = FakeBridge(
            responses={
                "use_target": {"browser": "chrome", "window_id": 42, "tab_id": 137, "created": True}
            }
        )
        out = T.browser(op="use_target", bridge=fake)
        assert out["created"] is True
        params = fake.calls[0][1]
        assert params == {"window_id": None, "tab_id": None, "mode": "owned"}

    def test_use_target_by_id(self):
        fake = FakeBridge(responses={"use_target": {"window_id": 3, "tab_id": 9}})
        T.browser(op="use_target", bridge=fake, window_id=3, tab_id=9, mode="attach")
        params = fake.calls[0][1]
        assert params["window_id"] == 3
        assert params["tab_id"] == 9
        assert params["mode"] == "attach"

    def test_target_lost_surfaces_as_terminal_tool_error(self):
        # A closed pinned tab/window is terminal + non-retryable, with remediation.
        err = BrowserError(
            BrowserErrorCode.TARGET_LOST,
            "the pinned tab/window was closed",
            remediation="re-run use_target",
        )
        assert err.retryable is False
        fake = FakeBridge(responses={"hover": err})
        with pytest.raises(ToolError) as ei:
            T.browser(op="hover", bridge=fake, selector=".menu")
        assert "closed" in str(ei.value)


class TestProfilesOpGroup:
    def test_list_sends_only_the_sub_op(self):
        payload = {
            "profiles": [
                {
                    "profile_id": "work",
                    "browser": "chrome",
                    "is_current": True,
                    "sample_tab_titles": ["Gmail"],
                }
            ]
        }
        fake = FakeBridge(responses={"profiles": payload})
        out = T.profiles(op="list", bridge=fake)
        assert out is payload
        assert fake.calls == [("profiles", {"op": "list"})]

    def test_use_forwards_profile_id(self):
        fake = FakeBridge(
            responses={"profiles": {"profile_id": "work", "browser": "chrome", "is_current": True}}
        )
        out = T.profiles(op="use", bridge=fake, profile_id="work")
        assert out["is_current"] is True
        assert fake.calls == [("profiles", {"op": "use", "profile_id": "work"})]

    def test_profile_ambiguous_surfaces_as_terminal_tool_error(self):
        err = BrowserError(
            BrowserErrorCode.PROFILE_AMBIGUOUS,
            "multiple browser profiles are connected and none is selected. "
            "Connected profiles: work (...); home (...)",
            remediation="choose one with profiles(op='use', profile_id=...)",
        )
        assert err.retryable is False
        fake = FakeBridge(responses={"navigate": err})
        with pytest.raises(ToolError) as ei:
            T.browser(op="navigate", bridge=fake, url="https://e.com")
        text = str(ei.value)
        assert "profile_ambiguous" in text
        assert "work" in text and "home" in text


class TestUseTargetProfile:
    def test_use_target_without_profile_id_omits_it(self):
        # Back-compat: a use_target call with no profile_id sends no profile_id
        # key (an old single-profile setup is unchanged).
        fake = FakeBridge(responses={"use_target": {"window_id": 1, "tab_id": 2}})
        T.browser(op="use_target", bridge=fake)
        assert "profile_id" not in fake.calls[0][1]

    def test_use_target_forwards_profile_id_when_given(self):
        fake = FakeBridge(responses={"use_target": {"window_id": 1, "tab_id": 2}})
        T.browser(op="use_target", bridge=fake, profile_id="work", tab_id=9)
        params = fake.calls[0][1]
        assert params["profile_id"] == "work"
        assert params["tab_id"] == 9


class TestInteractionOps:
    def test_hover_forwards_reveals(self):
        fake = FakeBridge(responses={"hover": {"hovered": True, "revealed": True}})
        out = T.browser(op="hover", bridge=fake, selector=".menu", reveals=".submenu")
        assert out == {"hovered": True, "revealed": True}
        params = fake.calls[0][1]
        assert params["selector"] == ".menu"
        assert params["reveals"] == ".submenu"

    def test_dialog_arms_by_default(self):
        fake = FakeBridge(responses={"dialog": {"armed": True}})
        T.browser(op="dialog", bridge=fake, action="accept", text="hi")
        params = fake.calls[0][1]
        assert params == {"action": "accept", "text": "hi", "arm": True}

    def test_element_state_forwards(self):
        fake = FakeBridge(responses={"element_state": {"visible": True}})
        out = T.browser(op="element_state", bridge=fake, selector="#x")
        assert out == {"visible": True}
        assert fake.calls[0][0] == "element_state"

    def test_focus_and_blur(self):
        fake = FakeBridge(responses={"focus": {"focused": True}, "blur": {"focused": False}})
        assert T.browser(op="focus", bridge=fake, selector="#x")["focused"] is True
        assert T.browser(op="blur", bridge=fake, selector="#x")["focused"] is False

    def test_clear_self_verifies(self):
        fake = FakeBridge(responses={"clear": {"value": "", "ok": True}})
        out = T.browser(op="clear", bridge=fake, selector="#x")
        assert out == {"value": "", "ok": True}

    def test_get_value_forwards(self):
        fake = FakeBridge(responses={"get_value": {"value": "hello"}})
        out = T.browser(op="get_value", bridge=fake, selector="#x")
        assert out == {"value": "hello"}

    def test_snapshot_paginates(self):
        fake = FakeBridge(responses={"snapshot": {"nodes": [], "next_cursor": 50}})
        T.browser(op="snapshot", bridge=fake, roles=["button"], limit=50)
        params = fake.calls[0][1]
        assert params["roles"] == ["button"]
        assert params["limit"] == 50

    def test_query_forwards_limit_and_cursor(self):
        fake = FakeBridge(responses={"query": {"nodes": []}})
        T.browser(op="query", bridge=fake, selector=".x", limit=25, cursor=25)
        params = fake.calls[0][1]
        assert params["limit"] == 25
        assert params["cursor"] == 25


class TestUploadPathTranslation:
    def test_native_paths_pass_through(self, monkeypatch):
        monkeypatch.setattr(T, "_upload_platform", lambda: "linux")
        fake = FakeBridge(responses={"upload": {"uploaded": 1, "ok": True}})
        T.browser(op="upload", bridge=fake, selector="input", files=["/home/u/cv.pdf"])
        assert fake.calls[0][1]["files"] == ["/home/u/cv.pdf"]

    def test_wsl_paths_rewritten_to_windows_before_the_wire(self, monkeypatch):
        # The WSL boundary: Windows Chrome cannot read a cua-side WSL path.
        monkeypatch.setattr(T, "_upload_platform", lambda: "wsl")
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
        fake = FakeBridge(responses={"upload": {"uploaded": 2, "ok": True}})
        T.browser(
            op="upload",
            bridge=fake,
            selector="input",
            files=["/mnt/c/Users/me/cv.pdf", "/home/u/photo.png"],
        )
        assert fake.calls[0][1]["files"] == [
            "C:\\Users\\me\\cv.pdf",
            "\\\\wsl.localhost\\Ubuntu\\home\\u\\photo.png",
        ]


class TestScreenshotIsAPixelTool:
    def test_browser_screenshot_op_redirects_to_pixel_tool(self):
        fake = FakeBridge()
        with pytest.raises(ToolError) as ei:
            T.browser(op="screenshot", bridge=fake)
        assert "pixel" in str(ei.value).lower()
        # It must not have gone through the bridge.
        assert fake.calls == []


class TestTabsOpGroup:
    def test_list_sends_only_the_sub_op(self):
        tree = {"windows": [{"window_id": 42, "owned": True, "tabs": []}]}
        fake = FakeBridge(responses={"tabs": tree})
        out = T.tabs(op="list", bridge=fake)
        assert out is tree
        # Wire op is "tabs"; the sub-op rides in params.op (no keyword collision).
        assert fake.calls == [("tabs", {"op": "list"})]

    def test_open_maps_params_and_returns_target(self):
        result = {
            "window_id": 42,
            "tab_id": 200,
            "url": "https://x",
            "created": True,
            "target": {"window_id": 42, "tab_id": 200, "url": "https://x"},
        }
        fake = FakeBridge(responses={"tabs": result})
        out = T.tabs(op="open", bridge=fake, url="https://x")
        # The per-op target context is threaded through onto the tool result.
        assert out["target"] == {"window_id": 42, "tab_id": 200, "url": "https://x"}
        params = fake.calls[0][1]
        assert params["op"] == "open"
        assert params["url"] == "https://x"
        assert params["background"] is True

    def test_switch_forwards_tab_id(self):
        fake = FakeBridge(responses={"tabs": {"tab_id": 90, "is_current": True}})
        T.tabs(op="switch", bridge=fake, tab_id=90)
        assert fake.calls[0][1] == {"op": "switch", "tab_id": 90}

    def test_close_defaults_force_false(self):
        fake = FakeBridge(responses={"tabs": {"closed": True, "tab_id": 88}})
        T.tabs(op="close", bridge=fake, tab_id=88)
        assert fake.calls[0][1] == {"op": "close", "tab_id": 88, "force": False}

    def test_close_user_tab_refusal_surfaces_as_tool_error(self):
        err = BrowserError(
            BrowserErrorCode.OP_FAILED, "refusing to close user tab 88 without force=true"
        )
        fake = FakeBridge(responses={"tabs": err})
        with pytest.raises(ToolError) as ei:
            T.tabs(op="close", bridge=fake, tab_id=88)
        assert "without force" in str(ei.value)

    def test_target_lost_from_a_tabs_op_is_terminal(self):
        err = BrowserError(
            BrowserErrorCode.TARGET_LOST,
            "the pinned tab was closed",
            remediation="run tabs(op='list') then use_target",
        )
        assert err.retryable is False
        fake = FakeBridge(responses={"tabs": err})
        with pytest.raises(ToolError) as ei:
            T.tabs(op="switch", bridge=fake, tab_id=1)
        assert "closed" in str(ei.value)


class TestOpenAfterTheWindowWasClosed:
    """The user can close the window an agent works in; a new tab still opens."""

    GONE = "tab 7 is owned by another browser client none"

    @staticmethod
    def _bridge(error, live_tabs, retry=None):
        """Refuse the first open with `error`, then answer with `retry`."""
        answers = [error, retry or {"window_id": 2, "tab_id": 9, "created": True}]

        def tabs(**params):
            if params["op"] == "list":
                return {"windows": [{"window_id": 1, "tabs": [{"tab_id": t} for t in live_tabs]}]}
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return FakeBridge(responses={"tabs": tabs, "use_target": {"window_id": 2}})

    @staticmethod
    def _conflict(message):
        return BrowserError(BrowserErrorCode.TARGET_OWNED, message)

    @staticmethod
    def _asked_for_a_new_window(fake):
        return ("use_target", {"mode": "owned"}) in fake.calls

    def test_open_recovers_when_the_named_tab_no_longer_exists(self):
        fake = self._bridge(self._conflict(self.GONE), live_tabs=[8])
        out = T.tabs(op="open", bridge=fake, url="https://x", background=False)
        assert out == {"window_id": 2, "tab_id": 9, "created": True}
        assert self._asked_for_a_new_window(fake)
        assert fake.calls[-1] == ("tabs", {"op": "open", "url": "https://x", "background": False})

    def test_open_recovers_when_the_named_window_no_longer_exists(self):
        gone = self._conflict("window 5 is owned by another browser client none")
        fake = self._bridge(gone, live_tabs=[8])
        assert T.tabs(op="open", bridge=fake)["created"] is True

    def test_open_recovers_when_the_browser_names_the_closed_window(self):
        """Nobody listed the tabs since the user closed it, so the browser refuses."""
        gone = BrowserError(BrowserErrorCode.OP_FAILED, "No window with id: 5.")
        fake = self._bridge(gone, live_tabs=[8])
        assert T.tabs(op="open", bridge=fake)["created"] is True
        assert self._asked_for_a_new_window(fake)

    @pytest.mark.parametrize(
        ("message", "live_tabs"),
        [
            pytest.param(GONE, [7], id="the tab still exists"),
            pytest.param(
                "tab 7 is owned by another browser client abc123", [8], id="another live client"
            ),
            pytest.param(
                "window 1 is owned by another browser client none", [8], id="the window still exists"
            ),
        ],
    )
    def test_a_real_ownership_refusal_stays_a_refusal(self, message, live_tabs):
        fake = self._bridge(self._conflict(message), live_tabs=live_tabs)
        with pytest.raises(ToolError):
            T.tabs(op="open", bridge=fake)
        assert not self._asked_for_a_new_window(fake)

    def test_an_explicit_window_is_never_replaced(self):
        fake = self._bridge(self._conflict(self.GONE), live_tabs=[8])
        with pytest.raises(ToolError):
            T.tabs(op="open", bridge=fake, window_id=5)
        assert not self._asked_for_a_new_window(fake)

    def test_a_lost_client_identity_still_needs_an_explicit_target(self):
        lost = BrowserError(BrowserErrorCode.TARGET_LOST, "identity is no longer valid")
        fake = self._bridge(lost, live_tabs=[8])
        with pytest.raises(ToolError):
            T.tabs(op="open", bridge=fake)
        assert not self._asked_for_a_new_window(fake)

    def test_a_second_refusal_is_reported_and_not_retried_again(self):
        fake = self._bridge(
            self._conflict(self.GONE), live_tabs=[8], retry=self._conflict("window 2 is orphaned")
        )
        with pytest.raises(ToolError, match="window 2"):
            T.tabs(op="open", bridge=fake)
        assert sum(call[1].get("op") == "open" for call in fake.calls) == 2


class TestWindowsOpGroup:
    def test_list_sends_only_the_sub_op(self):
        out = {"windows": [{"window_id": 42, "owned": True, "tab_count": 1}]}
        fake = FakeBridge(responses={"windows": out})
        assert T.windows(op="list", bridge=fake) is out
        assert fake.calls == [("windows", {"op": "list"})]

    def test_open_defaults_unfocused(self):
        fake = FakeBridge(responses={"windows": {"window_id": 77, "created": True}})
        T.windows(op="open", bridge=fake, url="https://x")
        assert fake.calls[0][1] == {"op": "open", "url": "https://x", "focused": False}

    def test_focus_forwards_window_id(self):
        fake = FakeBridge(responses={"windows": {"focused": True, "window_id": 61}})
        T.windows(op="focus", bridge=fake, window_id=61)
        assert fake.calls[0][1] == {"op": "focus", "window_id": 61}

    def test_close_defaults_force_false(self):
        fake = FakeBridge(responses={"windows": {"closed": True, "window_id": 42}})
        T.windows(op="close", bridge=fake, window_id=42)
        assert fake.calls[0][1] == {"op": "close", "window_id": 42, "force": False}


class TestPerOpTargetContext:
    def test_a_normal_op_result_threads_the_target_context_through(self):
        # The extension adds `target` to every result; cua passes it through so
        # the agent sees which tab it just acted on.
        result = {
            "typed": 4,
            "value": "lofi",
            "ok": True,
            "target": {"window_id": 42, "tab_id": 137, "url": "https://www.youtube.com/"},
        }
        fake = FakeBridge(responses={"fill": result})
        out = T.browser(op="fill", bridge=fake, selector="#q", text="lofi")
        assert out["target"] == {
            "window_id": 42,
            "tab_id": 137,
            "url": "https://www.youtube.com/",
        }


class TestOpUnsupportedForOldExtension:
    def test_tabs_op_unsupported_on_an_extension_lacking_it(self):
        # An older extension whose supported_ops has no `tabs` -> op_unsupported.
        from computer_use.browser.bridge import (
            BrowserSession,
            NativeMessagingBridge,
        )

        bridge = NativeMessagingBridge(auto_register=False)
        bridge.register_session(
            BrowserSession(
                browser="chrome", ext_version="0.5.0", supported_ops=["navigate", "click"]
            )
        )
        with pytest.raises(BrowserError) as ei:
            bridge.send("tabs", op="list")
        assert ei.value.code is BrowserErrorCode.OP_UNSUPPORTED


class TestBrowserEval:
    def test_eval_routes_to_eval_op(self):
        fake = FakeBridge(responses={"eval": {"value": 2}})
        out = T.browser_eval(expression="1+1", bridge=fake)
        assert out == {"value": 2}
        assert fake.calls == [("eval", {"expression": "1+1"})]

    def test_eval_error_maps_to_tool_error(self):
        err = BrowserError(BrowserErrorCode.OP_FAILED, "ReferenceError: foo")
        fake = FakeBridge(responses={"eval": err})
        with pytest.raises(ToolError) as ei:
            T.browser_eval(expression="foo", bridge=fake)
        assert "ReferenceError" in str(ei.value)
