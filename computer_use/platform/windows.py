# Copyright 2026 Victor Santiago Montaño Diaz
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Windows native platform backend using ctypes for direct Win32 API access."""

import ctypes
import ctypes.wintypes
import io
import logging
import random
import struct
import sys
import threading
import time

from computer_use.core.actions import ActionExecutor, consume_typing_plan
from computer_use.core.errors import ActionError, ScreenCaptureError
from computer_use.core.screenshot import ScreenCapture
from computer_use.core.smooth_move import (
    DRAG_GRAVITY,
    DRAG_MAX_VEL,
    DRAG_WIND,
    PRE_CLICK_BASE,
    PRE_CLICK_RAND,
    PRE_DRAG_BASE,
    PRE_DRAG_RAND,
    generate_delays,
    smooth_move,
    windmouse_path,
)
from computer_use.core.types import ForegroundWindow, Region, ScreenState
from computer_use.core.typing import TypingPlan
from computer_use.platform.base import PlatformBackend

logger = logging.getLogger("computer_use.platform.windows")

# Only load win32 types on Windows
_dpi_awareness_set = False
if sys.platform == "win32":
    # Enable per-monitor DPI awareness so coordinates match physical pixels
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        _dpi_awareness_set = True
    except Exception:
        pass  # Already set or shcore unavailable

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32

    class _MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", ctypes.wintypes.POINT),
            ("mouseData", ctypes.wintypes.DWORD),
            ("flags", ctypes.wintypes.DWORD),
            ("time", ctypes.wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    _HOOKPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        ctypes.c_int,
        ctypes.wintypes.WPARAM,
        ctypes.POINTER(_MSLLHOOKSTRUCT),
    )
    # A separate handle, so these signatures do not change the shared user32.
    _hooks = ctypes.WinDLL("user32")
    _hooks.SetWindowsHookExW.argtypes = [
        ctypes.c_int,
        _HOOKPROC,
        ctypes.wintypes.HINSTANCE,
        ctypes.wintypes.DWORD,
    ]
    _hooks.SetWindowsHookExW.restype = ctypes.wintypes.HHOOK
    _hooks.UnhookWindowsHookEx.argtypes = [ctypes.wintypes.HHOOK]
    _hooks.CallNextHookEx.argtypes = [
        ctypes.wintypes.HHOOK,
        ctypes.c_int,
        ctypes.wintypes.WPARAM,
        ctypes.POINTER(_MSLLHOOKSTRUCT),
    ]
    _hooks.CallNextHookEx.restype = ctypes.c_ssize_t
    _HOLD_WAIT_SECONDS = 1

    # Input event constants
    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_MIDDLEDOWN = 0x0020
    MOUSEEVENTF_MIDDLEUP = 0x0040
    MOUSEEVENTF_WHEEL = 0x0800
    MOUSEEVENTF_VIRTUALDESK = 0x4000
    MOUSEEVENTF_ABSOLUTE = 0x8000
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    # Virtual key codes
    VK_MAP = {
        "enter": 0x0D,
        "return": 0x0D,
        "tab": 0x09,
        "escape": 0x1B,
        "esc": 0x1B,
        "backspace": 0x08,
        "delete": 0x2E,
        "del": 0x2E,
        "up": 0x26,
        "down": 0x28,
        "left": 0x25,
        "right": 0x27,
        "home": 0x24,
        "end": 0x23,
        "pageup": 0x21,
        "pagedown": 0x22,
        "space": 0x20,
        "ctrl": 0x11,
        "control": 0x11,
        "alt": 0x12,
        "shift": 0x10,
        "super": 0x5B,
        "win": 0x5B,
        "f1": 0x70,
        "f2": 0x71,
        "f3": 0x72,
        "f4": 0x73,
        "f5": 0x74,
        "f6": 0x75,
        "f7": 0x76,
        "f8": 0x77,
        "f9": 0x78,
        "f10": 0x79,
        "f11": 0x7A,
        "f12": 0x7B,
    }

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.wintypes.LONG),
            ("dy", ctypes.wintypes.LONG),
            ("mouseData", ctypes.wintypes.DWORD),
            ("dwFlags", ctypes.wintypes.DWORD),
            ("time", ctypes.wintypes.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.wintypes.WORD),
            ("wScan", ctypes.wintypes.WORD),
            ("dwFlags", ctypes.wintypes.DWORD),
            ("time", ctypes.wintypes.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.wintypes.DWORD), ("union", INPUT_UNION)]


class WindowsScreenCapture(ScreenCapture):
    """Screenshot capture using Win32 GDI API."""

    def capture_full(self) -> ScreenState:
        if sys.platform != "win32":
            raise ScreenCaptureError("WindowsScreenCapture requires Windows")

        width = user32.GetSystemMetrics(0)
        height = user32.GetSystemMetrics(1)

        hdc_screen = user32.GetDC(0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
        gdi32.SelectObject(hdc_mem, hbmp)
        gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, 0, 0, 0x00CC0020)

        image_bytes = self._bitmap_to_png(hbmp, width, height)

        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)

        return ScreenState(
            image_bytes=image_bytes,
            width=width,
            height=height,
            scale_factor=self.get_scale_factor(),
        )

    def capture_region(self, region: Region) -> ScreenState:
        if sys.platform != "win32":
            raise ScreenCaptureError("WindowsScreenCapture requires Windows")

        hdc_screen = user32.GetDC(0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, region.width, region.height)
        gdi32.SelectObject(hdc_mem, hbmp)
        gdi32.BitBlt(
            hdc_mem,
            0,
            0,
            region.width,
            region.height,
            hdc_screen,
            region.x,
            region.y,
            0x00CC0020,
        )

        image_bytes = self._bitmap_to_png(hbmp, region.width, region.height)

        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)

        return ScreenState(
            image_bytes=image_bytes,
            width=region.width,
            height=region.height,
            scale_factor=self.get_scale_factor(),
        )

    def get_screen_size(self) -> tuple[int, int]:
        if sys.platform != "win32":
            raise ScreenCaptureError("WindowsScreenCapture requires Windows")
        return (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))

    def get_scale_factor(self) -> float:
        if sys.platform != "win32":
            return 1.0
        try:
            hdc = user32.GetDC(0)
            dpi = gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
            user32.ReleaseDC(0, hdc)
            return dpi / 96.0
        except Exception:
            return 1.0

    def _bitmap_to_png(self, hbmp, width: int, height: int) -> bytes:
        """Convert a Windows HBITMAP to PNG bytes using Pillow."""
        from PIL import Image

        # Get bitmap bits
        bmi = struct.pack(
            "IiiHHIIIIII",
            40,
            width,
            -height,
            1,
            32,
            0,
            0,
            0,
            0,
            0,
            0,
        )
        buf = ctypes.create_string_buffer(width * height * 4)
        hdc = user32.GetDC(0)
        gdi32.GetDIBits(hdc, hbmp, 0, height, buf, bmi, 0)
        user32.ReleaseDC(0, hdc)

        img = Image.frombuffer("RGBA", (width, height), buf, "raw", "BGRA", 0, 1)
        output = io.BytesIO()
        img.save(output, format="PNG")
        return output.getvalue()


def _is_real_move(message: int, flags: int) -> bool:
    """Tell a move of the real or remote mouse from one that a program sent."""
    return message == 0x0200 and not flags & 0x01  # WM_MOUSEMOVE, LLMHF_INJECTED


class _PointerHold:
    """Ignore moves of the real mouse while this is open.

    Buttons, the wheel and the keyboard still work. If Windows refuses the hook,
    input is sent without it, and the click still checks where it landed.
    """

    def __enter__(self):
        self.hook = None
        self._thread_id = 0
        self._closed = False
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(_HOLD_WAIT_SECONDS)
        return self

    def __exit__(self, *_exc) -> None:
        # The order matters. A late thread sets its id and then reads _closed, so
        # it either sees the flag or receives WM_QUIT. It never keeps the hook.
        self._closed = True
        _hooks.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)
        self._thread.join(_HOLD_WAIT_SECONDS)

    def _run(self) -> None:
        @_HOOKPROC
        def on_mouse(code, message, info):
            if code >= 0 and _is_real_move(message, info.contents.flags):
                return 1
            return _hooks.CallNextHookEx(None, code, message, info)

        msg = ctypes.wintypes.MSG()
        # Create the message queue first, so WM_QUIT cannot arrive before it.
        _hooks.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._thread_id = threading.get_native_id()
        if self._closed:
            return
        self.hook = _hooks.SetWindowsHookExW(14, on_mouse, None, 0)  # WH_MOUSE_LL
        self._ready.set()
        if not self.hook:
            logger.warning("Windows refused the mouse hook; another mouse can move a click")
            return
        # A held mouse must never outlive a stuck caller: WM_TIMER also ends it.
        _hooks.SetTimer(None, 0, 2000, None)
        while _hooks.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0 and msg.message != 0x0113:
            pass
        _hooks.UnhookWindowsHookEx(self.hook)


class WindowsActionExecutor(ActionExecutor):
    """Action execution using Win32 SendInput API with smooth mouse movement."""

    @staticmethod
    def _absolute(x: int, y: int) -> tuple[int, int]:
        """Scale a pixel to the 0..65535 range SendInput uses for the whole desktop.

        Windows rounds down when it scales back, so this rounds up and the
        pointer lands on the exact pixel.
        """
        left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        width, height = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        return -(-(x - left) * 65536 // width), -(-(y - top) * 65536 // height)

    def _send_at(self, x: int, y: int, *flags: int, data: int = 0) -> tuple[int, int]:
        """Move to a point and send button or wheel events there, as one input.

        The person can move the pointer between two calls, and a remote desktop
        client does so on its own. One SendInput call is not enough: another program's
        hook can make it last 30 ms, and a real move can land between our move
        and our press. So moves of the real mouse are ignored while it runs.

        Return where the pointer was, read before the real mouse can move again.
        """
        if sys.platform != "win32":
            raise ActionError("WindowsActionExecutor requires Windows")
        move = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        inputs = (INPUT * (1 + len(flags)))()
        for item, flag in zip(inputs, (move, *flags), strict=True):
            item.type = INPUT_MOUSE
            item.union.mi.dwFlags = flag
        inputs[0].union.mi.dx, inputs[0].union.mi.dy = self._absolute(x, y)
        if data:
            inputs[-1].union.mi.mouseData = data
        with _PointerHold():
            sent = user32.SendInput(len(inputs), inputs, ctypes.sizeof(INPUT))
            landed = self._pointer()
        if sent != len(inputs):
            raise ActionError(
                f"Windows accepted {sent} of {len(inputs)} mouse events. A window with "
                "higher privileges, or the lock screen, can block input."
            )
        return landed

    def _raw_move(self, x: int, y: int) -> None:
        """Low-level SetCursorPos. Used as the primitive for smooth_move."""
        user32.SetCursorPos(x, y)

    def _pointer(self) -> tuple[int, int]:
        """Return where the pointer really is, not where it was last sent."""
        point = ctypes.wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        return point.x, point.y

    def move_mouse(self, x: int, y: int) -> None:
        if sys.platform != "win32":
            raise ActionError("WindowsActionExecutor requires Windows")
        smooth_move(x, y, self._pointer, self._raw_move)

    def _click_at(self, x: int, y: int, *flags: int) -> None:
        """Press at a point, then make sure that the pointer was there."""
        self.move_mouse(x, y)
        time.sleep(PRE_CLICK_BASE + random.random() * PRE_CLICK_RAND)
        landed = self._send_at(x, y, *flags)
        if max(abs(landed[0] - x), abs(landed[1] - y)) > 2:
            raise ActionError(
                f"The pointer was at ({landed[0]}, {landed[1]}) instead of ({x}, {y}), so the "
                "click may have landed there. Another mouse can move it, or the point is "
                "outside the screen. Take a screenshot before you try again."
            )

    def click(self, x: int, y: int, button: str = "left") -> None:
        if button == "left":
            self._click_at(x, y, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
        elif button == "right":
            self._click_at(x, y, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
        elif button == "middle":
            self._click_at(x, y, MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP)

    def double_click(self, x: int, y: int) -> None:
        self._click_at(x, y, *(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP) * 2)

    def type_text(self, text: str) -> None:
        if sys.platform != "win32":
            raise ActionError("WindowsActionExecutor requires Windows")
        for char in text:
            self._type_char(char)
            time.sleep(0.02)

    def _type_char(self, char: str) -> bool:
        special = {"\n": 0x0D, "\r": 0x0D, "\t": 0x09}
        if char in special:
            self._send_key_event(special[char], down=True)
            self._send_key_event(special[char], down=False)
            return False
        # A human typing plan is segmented into extended grapheme clusters, so
        # one unit may contain multiple Unicode code points (for example a
        # combining sequence or a joined emoji). VkKeyScanW and ord() accept a
        # single code point only. Keep the complete unit intact and emit its
        # UTF-16 sequence through SendInput as one composition fallback.
        if len(char) != 1:
            self._send_unicode_char(char)
            return True
        vk = ctypes.windll.user32.VkKeyScanW(ord(char))
        if vk == -1:
            self._send_unicode_char(char)
            return True
        key_code = vk & 0xFF
        modifiers = (vk >> 8) & 0xFF
        held = [code for bit, code in ((1, 0x10), (2, 0x11), (4, 0x12)) if modifiers & bit]
        for code in held:
            self._send_key_event(code, down=True)
        try:
            self._send_key_event(key_code, down=True)
            self._send_key_event(key_code, down=False)
        finally:
            for code in reversed(held):
                self._send_key_event(code, down=False)
        return False

    def type_text_plan(self, plan: TypingPlan, *, cancelled=None, deadline=None) -> int:
        if sys.platform != "win32":
            raise ActionError("WindowsActionExecutor requires Windows")
        return consume_typing_plan(
            plan,
            self._type_char,
            cancelled=cancelled,
            deadline=deadline,
        )

    def key_press(self, keys: list[str]) -> None:
        if not keys:
            return
        vk_codes = []
        for key in keys:
            lower = key.lower()
            if lower in VK_MAP:
                vk_codes.append(VK_MAP[lower])
            elif len(key) == 1:
                vk = ctypes.windll.user32.VkKeyScanW(ord(key))
                vk_codes.append(vk & 0xFF)
            else:
                logger.warning("Unknown key: %s", key)
                continue

        for vk in vk_codes:
            self._send_key_event(vk, down=True)
        for vk in reversed(vk_codes):
            self._send_key_event(vk, down=False)

    def scroll(self, x: int, y: int, amount: int) -> None:
        self._send_at(x, y, MOUSEEVENTF_WHEEL, data=amount * 120)

    def drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        duration: float = 0.5,
    ) -> None:
        self.move_mouse(start_x, start_y)
        time.sleep(PRE_DRAG_BASE + random.random() * PRE_DRAG_RAND)
        self._send_at(start_x, start_y, MOUSEEVENTF_LEFTDOWN)
        path = windmouse_path(
            start_x,
            start_y,
            end_x,
            end_y,
            gravity=DRAG_GRAVITY,
            wind=DRAG_WIND,
            max_vel=DRAG_MAX_VEL,
        )
        delays = generate_delays(len(path), duration)
        for i, (px, py) in enumerate(path):
            self._raw_move(px, py)
            if i < len(delays):
                time.sleep(delays[i])
        self._send_at(end_x, end_y, MOUSEEVENTF_LEFTUP)

    def _send_key_event(self, vk: int, down: bool = True):
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.union.ki.wVk = vk
        inp.union.ki.wScan = 0
        inp.union.ki.dwFlags = 0 if down else KEYEVENTF_KEYUP
        inp.union.ki.time = 0
        inp.union.ki.dwExtraInfo = None
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _send_unicode_char(self, char: str):
        # SendInput's UTF-16 path reaches the focused application without a
        # window-message shortcut.
        encoded = char.encode("utf-16-le")
        for index in range(0, len(encoded), 2):
            scan = int.from_bytes(encoded[index : index + 2], "little")
            for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
                inp = INPUT()
                inp.type = INPUT_KEYBOARD
                inp.union.ki.wVk = 0
                inp.union.ki.wScan = scan
                inp.union.ki.dwFlags = flags
                inp.union.ki.time = 0
                inp.union.ki.dwExtraInfo = None
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


class WindowsBackend(PlatformBackend):
    """Windows native platform backend."""

    def __init__(self):
        self._capture = None
        self._executor = None

    def get_screen_capture(self) -> ScreenCapture:
        if self._capture is None:
            self._capture = WindowsScreenCapture()
        return self._capture

    def get_action_executor(self) -> ActionExecutor:
        if self._executor is None:
            self._executor = WindowsActionExecutor()
        return self._executor

    def is_available(self) -> bool:
        return sys.platform == "win32"

    def get_foreground_window(self) -> ForegroundWindow | None:
        if sys.platform != "win32":
            return None
        try:
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return None

            rect = ctypes.wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))

            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buf, 512)
            title = buf.value

            pid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            app_name = ""
            try:
                handle = kernel32.OpenProcess(0x1000, False, pid.value)
                if handle:
                    try:
                        name_buf = ctypes.create_unicode_buffer(512)
                        size = ctypes.wintypes.DWORD(512)
                        kernel32.QueryFullProcessImageNameW(handle, 0, name_buf, ctypes.byref(size))
                        full_path = name_buf.value
                        if full_path:
                            app_name = full_path.rsplit("\\", 1)[-1]
                    finally:
                        kernel32.CloseHandle(handle)
            except Exception:
                pass

            return ForegroundWindow(
                app_name=app_name,
                title=title,
                x=rect.left,
                y=rect.top,
                width=rect.right - rect.left,
                height=rect.bottom - rect.top,
                pid=pid.value,
            )
        except Exception:
            return None
