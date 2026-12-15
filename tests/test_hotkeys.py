import ctypes
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from core.hotkeys import (
    HOTKEY_EMERGENCY,
    HOTKEY_MINI_WINDOW,
    HOTKEY_PAUSE,
    HOTKEY_START_STOP,
    GlobalHotkeys,
)


class GlobalHotkeysTests(unittest.TestCase):
    def run_listener(self, *, unavailable=(), messages=()):
        status = []
        triggered = []
        listener = GlobalHotkeys(triggered.append, lambda: status.append((
            listener.registration_finished,
            listener.emergency_ready,
            listener.is_registered(HOTKEY_MINI_WINDOW),
            listener.failed,
        )))
        self.assertFalse(listener.is_registered(HOTKEY_MINI_WINDOW))

        user32 = Mock()
        user32.RegisterHotKey.side_effect = lambda _hwnd, hotkey_id, _mods, _vk: hotkey_id not in unavailable
        pending = iter(messages)

        def get_message(message, *_args):
            hotkey_id = next(pending, None)
            if hotkey_id is None:
                return 0
            message._obj.message = 0x0312
            message._obj.wParam = hotkey_id
            return 1

        user32.GetMessageW.side_effect = get_message
        kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 123)
        with patch.object(ctypes, 'windll', SimpleNamespace(user32=user32, kernel32=kernel32), create=True):
            listener._run()
        return status, triggered, user32

    def test_f11_uses_plain_nonrepeating_registration_and_dispatches(self):
        status, triggered, user32 = self.run_listener(messages=(HOTKEY_MINI_WINDOW,))

        self.assertCountEqual(user32.RegisterHotKey.call_args_list, [
            call(None, HOTKEY_START_STOP, 0x4004, 0x78),
            call(None, HOTKEY_PAUSE, 0x4004, 0x79),
            call(None, HOTKEY_EMERGENCY, 0x4004, 0x77),
            call(None, HOTKEY_MINI_WINDOW, 0x4000, 0x7A),
        ])
        self.assertEqual(status[0], (True, True, True, []))
        self.assertEqual(status[-1][:3], (True, False, False))
        self.assertEqual(triggered, [HOTKEY_MINI_WINDOW])
        user32.UnregisterHotKey.assert_any_call(None, HOTKEY_MINI_WINDOW)

    def test_f11_conflict_keeps_emergency_hotkey_ready(self):
        status, triggered, user32 = self.run_listener(
            unavailable=(HOTKEY_MINI_WINDOW,), messages=(HOTKEY_EMERGENCY,),
        )

        self.assertEqual(status[0], (True, True, False, [HOTKEY_MINI_WINDOW]))
        self.assertEqual(triggered, [HOTKEY_EMERGENCY])
        self.assertNotIn(call(None, HOTKEY_MINI_WINDOW), user32.UnregisterHotKey.call_args_list)

    def test_stale_or_unknown_hotkeys_do_not_trigger_actions(self):
        _, triggered, _ = self.run_listener(
            unavailable=(HOTKEY_START_STOP,), messages=(HOTKEY_START_STOP, 999, HOTKEY_PAUSE),
        )
        self.assertEqual(triggered, [HOTKEY_PAUSE])

    def test_duplicate_start_stop_and_restart_do_not_leave_a_second_listener(self):
        triggered = []
        listening = threading.Event()
        closing = threading.Event()
        listener = GlobalHotkeys(triggered.append, lambda: None)
        user32 = Mock()
        user32.RegisterHotKey.return_value = True
        user32.PostThreadMessageW.side_effect = lambda *_: closing.set()
        kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 123)

        def get_message(message, *_args):
            listening.set()
            if not closing.wait(1):
                return 0
            # An already-queued hotkey can be returned before WM_QUIT.
            message._obj.message = 0x0312
            message._obj.wParam = HOTKEY_START_STOP
            return 1

        user32.GetMessageW.side_effect = get_message
        with patch.object(GlobalHotkeys, 'available', True), patch.object(
                ctypes, 'windll', SimpleNamespace(user32=user32, kernel32=kernel32), create=True):
            for attempt in (1, 2):
                listening.clear()
                closing.clear()
                listener.start()
                try:
                    self.assertTrue(listening.wait(1))
                    worker = listener._thread
                    listener.start()
                    self.assertIs(worker, listener._thread)
                    self.assertTrue(listener.emergency_ready)
                finally:
                    listener.stop()
                self.assertFalse(worker.is_alive())
                self.assertFalse(listener.emergency_ready)
                self.assertEqual(user32.UnregisterHotKey.call_count, attempt * 4)
        self.assertEqual(triggered, [])


if __name__ == '__main__':
    unittest.main()
