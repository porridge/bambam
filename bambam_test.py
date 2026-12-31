#!/usr/bin/env python3
# Copyright (C) 2027 Zixu Toby He
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Tests for CapsLock and NumLock state restoration."""

import ctypes
import os
import sys
import unittest
from unittest import mock

import bambam


class FakeLockKeyBackend:
    def __init__(self, state=(False, False), get_error=None, set_error=None):
        self.state = state
        self.get_error = get_error
        self.set_error = set_error
        self.calls = []

    def get_state(self):
        self.calls.append('get_state')
        if self.get_error:
            raise self.get_error
        return self.state

    def set_state(self, state):
        self.calls.append(('set_state', state))
        if self.set_error:
            raise self.set_error
        self.state = state


class LockKeyRestorerTest(unittest.TestCase):
    def test_restores_initial_state_after_normal_exit(self):
        backend = FakeLockKeyBackend(state=(True, False))
        with bambam.LockKeyRestorer(backend=backend):
            backend.state = (False, True)  # the user toggles lock keys while playing
        self.assertEqual(backend.state, (True, False))
        self.assertEqual(backend.calls, ['get_state', ('set_state', (True, False))])

    def test_restores_initial_state_on_abnormal_exit(self):
        for exception_type in (SystemExit, KeyboardInterrupt, ValueError):
            with self.subTest(exception_type=exception_type):
                backend = FakeLockKeyBackend(state=(False, True))
                with self.assertRaises(exception_type):
                    with bambam.LockKeyRestorer(backend=backend):
                        backend.state = (True, False)
                        raise exception_type
                self.assertEqual(backend.state, (False, True))

    def test_restore_failure_does_not_mask_the_original_exception(self):
        backend = FakeLockKeyBackend(set_error=OSError('restore failed'))
        with self.assertLogs(level='WARNING') as logs:
            with self.assertRaises(ValueError):
                with bambam.LockKeyRestorer(backend=backend):
                    raise ValueError('game failed')
        self.assertIn('Could not restore CapsLock/NumLock state', '\n'.join(logs.output))

    def test_capture_failure_disables_restoration(self):
        backend = FakeLockKeyBackend(get_error=OSError('read failed'))
        with self.assertLogs(level='WARNING') as logs:
            with bambam.LockKeyRestorer(backend=backend):
                backend.calls.append('body')
        self.assertEqual(backend.calls, ['get_state', 'body'])
        self.assertIn('Could not read CapsLock/NumLock state', '\n'.join(logs.output))

    def test_no_backend_does_nothing(self):
        with mock.patch.object(bambam, '_detect_lock_key_backend', return_value=None) as detect:
            with bambam.LockKeyRestorer():
                pass
        detect.assert_called_once_with()


class BackendDetectionTest(unittest.TestCase):
    def test_unsupported_platform_returns_none(self):
        with mock.patch.object(sys, 'platform', 'darwin'):
            self.assertIsNone(bambam._detect_lock_key_backend())

    def test_windows_uses_win32_backend(self):
        sentinel = object()
        with mock.patch.object(sys, 'platform', 'win32'), \
                mock.patch.object(bambam._WindowsLockKeyBackend, 'load', return_value=sentinel) as load:
            self.assertIs(bambam._detect_lock_key_backend(), sentinel)
        load.assert_called_once_with()

    def test_linux_uses_x11_backend_only_for_x11(self):
        sentinel = object()
        cases = [
            ({'DISPLAY': ':0'}, True),
            ({}, False),
            ({'DISPLAY': ':0', 'WAYLAND_DISPLAY': 'wayland-0'}, False),
            ({'DISPLAY': ':0', 'XDG_SESSION_TYPE': 'wayland'}, False),
            ({'DISPLAY': ':0', 'WAYLAND_DISPLAY': 'wayland-0', 'SDL_VIDEODRIVER': 'x11'}, True),
        ]
        for environment, expected in cases:
            with self.subTest(environment=environment):
                with mock.patch.object(sys, 'platform', 'linux'), \
                        mock.patch.dict(os.environ, environment, clear=True), \
                        mock.patch.object(bambam._X11LockKeyBackend, 'load', return_value=sentinel) as load:
                    if expected:
                        self.assertIs(bambam._detect_lock_key_backend(), sentinel)
                        load.assert_called_once_with()
                    else:
                        self.assertIsNone(bambam._detect_lock_key_backend())
                        load.assert_not_called()


class FakeXlib:
    def __init__(self, locked_mods=0, num_lock_modifier=4, keypermod=2, xkb_status=0, lock_result=1, display=0x1234):
        self.locked_mods = locked_mods
        self.num_lock_keycode = 77
        self.xkb_status = xkb_status
        self.lock_result = lock_result
        self.display = display
        self.open_count = 0
        self.close_count = 0
        self.free_count = 0
        self.lock_requests = []
        keycodes = (ctypes.c_ubyte * (8 * keypermod))()
        if num_lock_modifier is not None:
            keycodes[num_lock_modifier * keypermod + keypermod - 1] = self.num_lock_keycode
        self.keymap = bambam._XModifierKeymap()
        self.keymap.max_keypermod = keypermod
        self.keymap.modifiermap = ctypes.cast(keycodes, ctypes.POINTER(ctypes.c_ubyte))
        self._keycodes = keycodes  # keeps the memory pointed to by keymap alive

    def XOpenDisplay(self, name):
        self.open_count += 1
        return self.display

    def XCloseDisplay(self, display):
        self.close_count += 1
        return 0

    def XkbGetState(self, display, device_spec, state):
        state._obj.locked_mods = self.locked_mods
        return self.xkb_status

    def XGetModifierMapping(self, display):
        return ctypes.pointer(self.keymap)

    def XkbKeycodeToKeysym(self, display, keycode, group, level):
        return 0xff7f if keycode == self.num_lock_keycode else 0

    def XFree(self, pointer):
        self.free_count += 1
        return 0

    def XkbLockModifiers(self, display, device_spec, affect, values):
        self.lock_requests.append((device_spec, affect, values))
        return self.lock_result


class X11LockKeyBackendTest(unittest.TestCase):
    def test_get_state_reads_lock_modifiers(self):
        xlib = FakeXlib(locked_mods=0b10010)
        self.assertEqual(bambam._X11LockKeyBackend(xlib).get_state(), (True, True))
        self.assertEqual((xlib.open_count, xlib.close_count, xlib.free_count), (1, 1, 1))

    def test_xkb_state_layout_matches_xlib(self):
        # XkbStateRec from XKBstr.h; a wrong layout would silently read the wrong field.
        self.assertEqual(bambam._XkbState.locked_mods.offset, 9)
        self.assertEqual(ctypes.sizeof(bambam._XkbState), 18)

    def test_get_state_discovers_num_lock_modifier(self):
        xlib = FakeXlib(locked_mods=1 << 6, num_lock_modifier=6, keypermod=1)
        self.assertEqual(bambam._X11LockKeyBackend(xlib).get_state(), (False, True))

    def test_get_state_without_num_lock_key_mapping(self):
        xlib = FakeXlib(locked_mods=0b11111110, num_lock_modifier=None)
        self.assertEqual(bambam._X11LockKeyBackend(xlib).get_state(), (True, False))

    def test_get_state_raises_if_xkb_query_fails(self):
        xlib = FakeXlib(xkb_status=1)
        with self.assertRaises(OSError):
            bambam._X11LockKeyBackend(xlib).get_state()
        self.assertEqual(xlib.close_count, 1)

    def test_get_state_raises_without_display(self):
        xlib = FakeXlib(display=None)
        with self.assertRaises(OSError):
            bambam._X11LockKeyBackend(xlib).get_state()
        self.assertEqual(xlib.open_count, 1)

    def test_set_state_sets_only_caps_and_num_lock_modifiers(self):
        xlib = FakeXlib()
        backend = bambam._X11LockKeyBackend(xlib)
        backend.set_state((False, True))
        backend.set_state((True, False))
        self.assertEqual(xlib.lock_requests, [(0x0100, 0b10010, 0b10000), (0x0100, 0b10010, 0b00010)])
        self.assertEqual((xlib.close_count, xlib.free_count), (2, 2))

    def test_set_state_raises_if_request_is_not_sent(self):
        xlib = FakeXlib(lock_result=0)
        with self.assertRaises(OSError):
            bambam._X11LockKeyBackend(xlib).set_state((False, False))
        self.assertEqual(xlib.close_count, 1)


class FakeUser32:
    _KEYUP = 0x0002

    def __init__(self, caps_lock=False, num_lock=False):
        self.state = {0x14: caps_lock, 0x90: num_lock}
        self.key_events = []

    def GetKeyState(self, virtual_key):
        return 0x8000 | int(self.state[virtual_key])  # high bit plus the toggle bit

    def keybd_event(self, virtual_key, scancode, flags, extra_info):
        self.key_events.append((virtual_key, scancode, flags, extra_info))
        if flags & self._KEYUP:
            self.state[virtual_key] = not self.state[virtual_key]


class WindowsLockKeyBackendTest(unittest.TestCase):
    def test_get_state(self):
        user32 = FakeUser32(caps_lock=True, num_lock=False)
        self.assertEqual(bambam._WindowsLockKeyBackend(user32).get_state(), (True, False))

    def test_set_state_only_toggles_keys_in_the_wrong_state(self):
        user32 = FakeUser32(caps_lock=False, num_lock=True)
        bambam._WindowsLockKeyBackend(user32).set_state((True, True))
        self.assertEqual(user32.key_events, [(0x14, 0x3a, 0, 0), (0x14, 0x3a, 0x0002, 0)])
        self.assertEqual(user32.state, {0x14: True, 0x90: True})

    def test_set_state_restores_both_keys(self):
        user32 = FakeUser32(caps_lock=True, num_lock=False)
        backend = bambam._WindowsLockKeyBackend(user32)
        backend.set_state((False, True))
        self.assertEqual(user32.key_events, [
            (0x14, 0x3a, 0, 0),
            (0x14, 0x3a, 0x0002, 0),
            (0x90, 0x45, 0x0001, 0),
            (0x90, 0x45, 0x0003, 0),
        ])
        self.assertEqual(backend.get_state(), (False, True))


class MainLockKeysTest(unittest.TestCase):
    def test_restores_on_normal_return(self):
        backend = FakeLockKeyBackend(state=(True, False))
        with mock.patch.object(bambam, 'Bambam'), \
                mock.patch.object(bambam, '_detect_lock_key_backend', return_value=backend):
            bambam.main()
        self.assertEqual(backend.calls, ['get_state', ('set_state', (True, False))])

    def test_restores_on_window_close_and_keyboard_interrupt(self):
        for exception_type in (SystemExit, KeyboardInterrupt):
            with self.subTest(exception_type=exception_type):
                backend = FakeLockKeyBackend(state=(False, True))
                with mock.patch.object(bambam, 'Bambam') as bambam_class, \
                        mock.patch.object(bambam, '_detect_lock_key_backend', return_value=backend):
                    bambam_class.return_value.run.side_effect = exception_type
                    with self.assertRaises(exception_type):
                        bambam.main()
                self.assertEqual(backend.calls, ['get_state', ('set_state', (False, True))])


if __name__ == '__main__':
    unittest.main()
