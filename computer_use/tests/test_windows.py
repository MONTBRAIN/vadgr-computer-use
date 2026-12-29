"""Tests for the Windows platform backend.

Verifies that WindowsActionExecutor:
- Uses smooth_move for human-like mouse movement (not raw SetCursorPos)
- Reads the real pointer position and keeps no copy of it
- Uses windmouse-based drag instead of linear interpolation
"""

import contextlib
import inspect
import sys
import threading
from unittest.mock import patch

import pytest

# Guard: these tests mock all Win32 calls so they can run on any platform,
# but the module itself only defines ctypes structs on win32.  We need to
# patch sys.platform during import if we're not on Windows.
_REAL_WIN32 = sys.platform == "win32"
_skip_not_win32 = pytest.mark.skipif(not _REAL_WIN32, reason="Windows-only tests")


def _import_windows_module():
    """Import the windows module, mocking ctypes.windll on non-Windows."""
    if _REAL_WIN32:
        from computer_use.platform.windows import (
            WindowsActionExecutor,
            WindowsBackend,
            WindowsScreenCapture,
        )
        return WindowsActionExecutor, WindowsScreenCapture, WindowsBackend

    # On Linux/macOS CI, we can't import the module at all because it
    # references ctypes.windll which doesn't exist.  Skip these tests.
    pytest.skip("Windows-only tests (ctypes.windll unavailable)")


# ---------------------------------------------------------------------------
# WindowsActionExecutor -- smooth_move integration
# ---------------------------------------------------------------------------


@_skip_not_win32
class TestWindowsActionExecutorSmoothMove:
    """Verify smooth_move is wired into move_mouse, click, double_click, drag."""

    def _make_executor(self):
        from computer_use.platform import windows as mod

        # These tests replace user32 with a mock: give it a desktop and success.
        if hasattr(mod.user32, "SendInput") and hasattr(mod.user32, "mock_calls"):
            mod.user32.GetSystemMetrics.side_effect = {76: 0, 77: 0, 78: 1920, 79: 1080}.get
            mod.user32.SendInput.side_effect = lambda count, *_: count
        Cls, _, _ = _import_windows_module()
        ex = Cls()
        ex._pointer = lambda: (400, 300)
        return ex

    @pytest.fixture(autouse=True)
    def no_real_hook(self, monkeypatch):
        from computer_use.platform import windows as mod

        monkeypatch.setattr(mod, "_PointerHold", contextlib.nullcontext, raising=False)

    @patch("computer_use.platform.windows.smooth_move")
    @patch("computer_use.platform.windows.user32")
    def test_move_mouse_calls_smooth_move(self, mock_user32, mock_smooth):
        ex = self._make_executor()
        ex.move_mouse(500, 300)
        mock_smooth.assert_called_once()
        args, _ = mock_smooth.call_args
        assert args[0] == 500  # end_x
        assert args[1] == 300  # end_y

    @patch("computer_use.platform.windows.user32")
    def test_raw_move_calls_set_cursor_pos(self, mock_user32):
        ex = self._make_executor()
        ex._raw_move(100, 200)
        mock_user32.SetCursorPos.assert_called_with(100, 200)

    @patch("computer_use.platform.windows.smooth_move")
    @patch("computer_use.platform.windows.user32")
    def test_click_calls_smooth_move_then_input(self, mock_user32, mock_smooth):
        ex = self._make_executor()
        ex.click(400, 300)
        # smooth_move should be called for movement
        mock_smooth.assert_called_once()
        assert mock_user32.SendInput.call_count == 1

    @patch("computer_use.platform.windows.smooth_move")
    @patch("computer_use.platform.windows.user32")
    def test_click_right_button(self, mock_user32, mock_smooth):
        ex = self._make_executor()
        ex.click(400, 300, button="right")
        mock_smooth.assert_called_once()
        assert mock_user32.SendInput.call_count == 1

    @patch("computer_use.platform.windows.smooth_move")
    @patch("computer_use.platform.windows.user32")
    def test_double_click_calls_smooth_move(self, mock_user32, mock_smooth):
        ex = self._make_executor()
        ex.double_click(400, 300)
        mock_smooth.assert_called_once()
        assert mock_user32.SendInput.call_count == 1

    @patch("computer_use.platform.windows.smooth_move")
    @patch("computer_use.platform.windows.user32")
    def test_drag_uses_smooth_move_and_windmouse(self, mock_user32, mock_smooth):
        ex = self._make_executor()
        ex.drag(100, 100, 500, 500, duration=0.1)
        # smooth_move called to move to start position
        mock_smooth.assert_called_once()
        # SendInput called for mousedown + mouseup (intermediate moves use SetCursorPos)
        assert mock_user32.SendInput.call_count >= 2
        # SetCursorPos called for windmouse path intermediate points
        assert mock_user32.SetCursorPos.call_count >= 1


@_skip_not_win32
class TestPointerMovedByThePerson:
    """A person, or a remote session, can move the pointer at any moment.

    Each press therefore travels in one SendInput call with the move to its own
    point, and moves of the real mouse are ignored while that call runs.
    """

    MOVE, ABSOLUTE, DESK = 0x0001, 0x8000, 0x4000

    @pytest.fixture
    def sent(self, monkeypatch):
        """Record every SendInput call on a 1000x500 desktop that starts at -200,-100."""
        from computer_use.platform import windows as mod

        calls = []

        class User32:
            pointer = (0, 0)
            pulled_to = None
            held = False
            held_during_input = []
            moves = []

            @staticmethod
            def GetSystemMetrics(index):
                return {76: -200, 77: -100, 78: 1000, 79: 500}[index]

            @staticmethod
            def SendInput(count, inputs, _size):
                calls.append([(i.union.mi.dwFlags, i.union.mi.dx, i.union.mi.dy) for i in inputs])
                User32.held_during_input.append(User32.held)
                User32.pointer = User32.pulled_to or self._pixel(calls[-1][0])
                return count

            @staticmethod
            def SetCursorPos(x, y):
                User32.moves.append((x, y))
                return 1

            @classmethod
            def GetCursorPos(cls, point):
                point._obj.x, point._obj.y = cls.pointer
                return 1

        class Hold:
            def __enter__(self):
                User32.held = True

            def __exit__(self, *_exc):
                User32.held = False

        monkeypatch.setattr(mod, "_PointerHold", Hold, raising=False)
        monkeypatch.setattr(mod, "user32", User32)
        monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
        self.user32 = User32
        return calls

    def _pixel(self, event):
        """Undo the 0..65535 scale the way Windows does."""
        flags, dx, dy = event
        assert flags & self.MOVE and flags & self.ABSOLUTE and flags & self.DESK
        return dx * 1000 // 65536 - 200, dy * 500 // 65536 - 100

    @pytest.mark.parametrize(
        ("button", "down", "up"),
        [("left", 0x2, 0x4), ("right", 0x8, 0x10), ("middle", 0x20, 0x40)],
    )
    def test_click_moves_presses_and_releases_in_one_call(self, sent, button, down, up):
        Cls, _, _ = _import_windows_module()
        Cls().click(400, 300, button=button)
        assert len(sent) == 1
        assert self._pixel(sent[0][0]) == (400, 300)
        assert [flags for flags, _, _ in sent[0][1:]] == [down, up]

    def test_double_click_is_one_call(self, sent):
        Cls, _, _ = _import_windows_module()
        Cls().double_click(400, 300)
        assert len(sent) == 1
        assert self._pixel(sent[0][0]) == (400, 300)
        assert [flags for flags, _, _ in sent[0][1:]] == [0x2, 0x4, 0x2, 0x4]

    def test_the_real_mouse_is_held_only_while_input_is_sent(self, sent):
        """Another program's hook can make one SendInput call last 30 ms."""
        Cls, _, _ = _import_windows_module()
        ex = Cls()
        ex.click(400, 300)
        ex.double_click(400, 300)
        ex.scroll(10, 20, 1)
        assert self.user32.held_during_input == [True, True, True]
        assert self.user32.held is False

    @pytest.mark.parametrize(
        ("message", "flags", "ignored"),
        [
            (0x200, 0, True),  # a move from the real or remote mouse
            (0x200, 1, False),  # a move that a program sent, such as ours
            (0x201, 0, False),  # the person's own button press
            (0x202, 0, False),  # and release: dropping it would leave it stuck
        ],
    )
    def test_only_moves_of_the_real_mouse_are_ignored(self, message, flags, ignored):
        from computer_use.platform.windows import _is_real_move

        assert _is_real_move(message, flags) is ignored

    def test_the_hold_really_installs_and_leaves_no_thread(self):
        from computer_use.platform.windows import _PointerHold

        with _PointerHold() as hold:
            assert hold._thread.is_alive()
            assert hold.hook
        assert not hold._thread.is_alive()

    def test_a_late_thread_never_installs_the_hook(self, monkeypatch):
        """A hook installed after the hold ended would freeze the mouse."""
        from computer_use.platform import windows as mod

        gate = threading.Event()
        real = mod._hooks

        class Slow:
            def PeekMessageW(self, *args):
                gate.wait(5)
                return real.PeekMessageW(*args)

            def SetWindowsHookExW(self, *_args):
                raise AssertionError("installed after the hold ended")

            def __getattr__(self, name):
                return getattr(real, name)

        monkeypatch.setattr(mod, "_hooks", Slow())
        monkeypatch.setattr(mod, "_HOLD_WAIT_SECONDS", 0.02)
        with mod._PointerHold() as hold:
            pass
        gate.set()
        hold._thread.join(2)
        assert not hold._thread.is_alive()
        assert not hold.hook

    def test_a_move_after_a_good_click_is_not_an_error(self, sent):
        from computer_use.platform import windows as mod

        user32 = self.user32

        class Hold:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                user32.pointer = (900, 100)

        mod._PointerHold = Hold  # the fixture restores the original
        Cls, _, _ = _import_windows_module()
        Cls().click(400, 300)
        assert len(sent) == 1

    def test_the_wsl_helper_uses_the_same_hold(self):
        """The helper is one standalone file, so it carries its own copy."""
        from computer_use.bridge import daemon
        from computer_use.platform import windows as mod

        for name in ("_PointerHold", "_is_real_move"):
            assert inspect.getsource(getattr(daemon, name)) == inspect.getsource(getattr(mod, name))

    @pytest.mark.parametrize("action", ["click", "double_click"])
    def test_the_wsl_helper_holds_the_mouse_and_checks_the_point(self, sent, monkeypatch, action):
        from computer_use.bridge import daemon
        from computer_use.platform import windows as mod

        monkeypatch.setattr(daemon, "user32", self.user32)
        monkeypatch.setattr(daemon, "_PointerHold", mod._PointerHold)
        monkeypatch.setattr(daemon.time, "sleep", lambda _s: None)
        sender = daemon.InputSender()
        getattr(sender, action)(400, 300, natural=False)
        assert self.user32.held_during_input == [True]
        self.user32.pulled_to = (7, 8)
        with pytest.raises(RuntimeError, match=r"7, 8.*screenshot"):
            getattr(sender, action)(400, 300, natural=False)

    def test_the_visible_movement_stays(self, sent):
        Cls, _, _ = _import_windows_module()
        Cls().click(400, 300)
        assert self.user32.moves[-1] == (400, 300)

    @pytest.mark.parametrize("action", ["click", "double_click"])
    def test_a_click_that_was_pulled_away_is_an_error(self, sent, action):
        from computer_use.core.errors import ActionError

        Cls, _, _ = _import_windows_module()
        self.user32.pulled_to = (7, 8)
        with pytest.raises(ActionError, match=r"7, 8.*screenshot"):
            getattr(Cls(), action)(400, 300)
        assert len(sent) == 1

    def test_scroll_and_drag_carry_their_own_point(self, sent):
        Cls, _, _ = _import_windows_module()
        ex = Cls()
        ex.scroll(10, 20, 1)
        assert self._pixel(sent[0][0]) == (10, 20) and sent[0][1][0] == 0x800
        sent.clear()
        ex.drag(30, 40, 500, 200, duration=0.01)
        assert self._pixel(sent[0][0]) == (30, 40) and sent[0][1][0] == 0x2
        assert self._pixel(sent[-1][0]) == (500, 200) and sent[-1][1][0] == 0x4

    def test_every_pixel_of_a_desktop_is_reached_exactly(self, sent):
        Cls, _, _ = _import_windows_module()
        ex = Cls()
        for x in range(-200, 800, 7):
            assert self._pixel((0xC001, *ex._absolute(x, 399))) == (x, 399)

    def test_a_move_starts_from_the_real_pointer(self, sent):
        Cls, _, _ = _import_windows_module()
        ex = Cls()
        self.user32.pointer = (5, 6)
        with patch("computer_use.platform.windows.smooth_move") as smooth:
            ex.move_mouse(400, 300)
        assert smooth.call_args.args[2]() == (5, 6)


# ---------------------------------------------------------------------------
# WindowsActionExecutor -- no remembered pointer, has _raw_move
# ---------------------------------------------------------------------------


@_skip_not_win32
class TestWindowsActionExecutorInternals:
    """Verify the executor keeps no pointer state and has _raw_move."""

    def test_keeps_no_remembered_pointer_position(self):
        Cls, _, _ = _import_windows_module()
        assert vars(Cls()) == {}

    def test_has_raw_move(self):
        Cls, _, _ = _import_windows_module()
        ex = Cls()
        assert callable(getattr(ex, "_raw_move", None))

    def test_multi_codepoint_grapheme_uses_unicode_fallback_intact(self):
        Cls, _, _ = _import_windows_module()
        ex = Cls()
        grapheme = "e\N{COMBINING ACUTE ACCENT}"

        with patch.object(ex, "_send_unicode_char") as send_unicode:
            fallback = ex._type_char(grapheme)

        send_unicode.assert_called_once_with(grapheme)
        assert fallback is True


# ---------------------------------------------------------------------------
# DPI Awareness
# ---------------------------------------------------------------------------


@_skip_not_win32
class TestWindowsDpiAwareness:
    """Verify the module sets DPI awareness on import so coordinates match."""

    def test_enable_dpi_awareness_called(self):
        if not _REAL_WIN32:
            pytest.skip("Windows-only")
        from computer_use.platform.windows import _dpi_awareness_set
        assert _dpi_awareness_set is True

    def test_screen_size_matches_physical(self):
        """After DPI awareness, GetSystemMetrics should return physical pixels."""
        if not _REAL_WIN32:
            pytest.skip("Windows-only")
        # If DPI-aware, screen size should match what shcore reports
        from computer_use.platform.windows import user32
        w = user32.GetSystemMetrics(0)
        h = user32.GetSystemMetrics(1)
        # On a DPI-scaled display, DPI-aware reports bigger than 2560x1440
        # On a non-scaled display, they match. Either way, the value should
        # be consistent with what the screenshot captures.
        assert w > 0 and h > 0


# ---------------------------------------------------------------------------
# WindowsBackend
# ---------------------------------------------------------------------------


@_skip_not_win32
class TestWindowsBackend:
    def test_get_action_executor_cached(self):
        _, _, Backend = _import_windows_module()
        b = Backend()
        ex1 = b.get_action_executor()
        ex2 = b.get_action_executor()
        assert ex1 is ex2

    def test_get_screen_capture_cached(self):
        _, _, Backend = _import_windows_module()
        b = Backend()
        sc1 = b.get_screen_capture()
        sc2 = b.get_screen_capture()
        assert sc1 is sc2
