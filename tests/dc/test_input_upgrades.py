from __future__ import annotations

import os
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest


from .conftest import TestClient, create_app
from computer_controller.modules.dc.executor import ControllerError, DesktopExecutor, Point
from computer_controller.modules.dc.models import ActionExecuteRequest
from computer_controller.modules.dc.snapshot.capture import _require_region_on_virtual_desktop
from computer_controller.modules.dc.snapshot.models import Region

VK_CONTROL = 0x11
VIRTUAL_DESKTOP = {'left': 0, 'top': -253, 'width': 3840, 'height': 1333}
BOUNDS = {'left': 0, 'top': 0, 'right': 1919, 'bottom': 1079}


@pytest.fixture(autouse=True)
def isolated_sqlite_path() -> None:
    path = Path(f"run/test-controller-state-{uuid.uuid4().hex}.sqlite3")
    os.environ["DESKTOP_CONTROLLER_SQLITE_PATH"] = str(path)
    os.environ["DESKTOP_CONTROLLER_APPROVAL_DISABLE"] = "1"
    yield
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass
    os.environ.pop("DESKTOP_CONTROLLER_APPROVAL_DISABLE", None)
    os.environ.pop("DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK", None)


def test_scroll_holds_the_modifier_keys_around_the_wheel() -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    events: list[tuple] = []
    with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(10, 10)), \
            patch.object(DesktopExecutor, '_key_event', lambda _s, code, key_up: events.append(('key', code, key_up))), \
            patch.object(DesktopExecutor, '_mouse_event', lambda _s, flags, data=0, dx=0, dy=0: events.append(('wheel', data))):
        DesktopExecutor.scroll(executor, 0, 120, modifiers=['ctrl'])

    assert events == [('key', VK_CONTROL, False), ('wheel', 120), ('key', VK_CONTROL, True)]


def test_scroll_releases_the_modifier_keys_when_the_wheel_fails() -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    keys: list[tuple] = []

    def failing_wheel(_s, flags, data=0, dx=0, dy=0):
        raise RuntimeError('wheel failed')

    with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(10, 10)), \
            patch.object(DesktopExecutor, '_key_event', lambda _s, code, key_up: keys.append((code, key_up))), \
            patch.object(DesktopExecutor, '_mouse_event', failing_wheel):
        with pytest.raises(RuntimeError):
            DesktopExecutor.scroll(executor, 0, 120, modifiers=['ctrl'])

    assert keys == [(VK_CONTROL, False), (VK_CONTROL, True)]


def test_scroll_action_passes_the_modifiers_to_the_executor() -> None:
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    with patch.object(DesktopExecutor, 'scroll') as scroll:
        scroll.return_value.mode = 'wheel'
        scroll.return_value.dispatched = True
        scroll.return_value.x = scroll.return_value.y = 10
        scroll.return_value.delta_x, scroll.return_value.delta_y = 0, 120
        scroll.return_value.steps_moved = 0
        scroll.return_value.coordinate_mode = 'current_pointer'
        client = TestClient(create_app())
        req = {
            'actionId': 'scroll-ctrl',
            'actionType': 'scroll',
            'approval': {'required': False, 'timeoutMs': 1000},
            'payload': {'deltaX': 0, 'deltaY': 120, 'modifiers': ['ctrl']},
        }
        body = client.post('/actions/execute', json=req).json()

    assert body['status'] == 'success'
    assert scroll.call_args.kwargs['modifiers'] == ['ctrl']


def test_scroll_rejects_modifiers_that_are_not_key_names() -> None:
    client = TestClient(create_app())
    req = {'actionId': 'scroll-bad-mod', 'actionType': 'scroll', 'payload': {'deltaX': 0, 'deltaY': 120, 'modifiers': 'ctrl'}}
    assert client.post('/actions/execute', json=req).json()['code'] == 'ACTION_INVALID_REQUEST'


@pytest.mark.parametrize(('real_moves', 'expected'), [(True, '_move_pointer_absolute'), (False, '_set_cursor')])
def test_glide_uses_real_moves_only_when_asked(real_moves: bool, expected: str) -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    calls: list[str] = []
    with patch.object(DesktopExecutor, '_move_pointer_absolute', lambda _s, x, y: calls.append('_move_pointer_absolute')), \
            patch.object(DesktopExecutor, '_set_cursor', lambda _s, x, y: calls.append('_set_cursor')), \
            patch('computer_controller.modules.dc.executor.time.sleep'):
        DesktopExecutor._interpolate_move(
            executor, Point(0, 0), Point(30, 0), {'durationMs': 0, 'steps': 3, 'easing': 'linear', 'realMoves': real_moves},
            BOUNDS, False,
        )

    assert calls == [expected] * 3


def test_move_without_a_motion_field_glides_for_450_ms_in_20_steps() -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    default_motion = ActionExecuteRequest.model_validate(
        {'actionId': 'default-glide', 'actionType': 'moveMouse', 'payload': {'x': 30, 'y': 0}},
    ).motion.model_dump()
    positions: list[tuple[int, int]] = []
    with patch.object(DesktopExecutor, '_set_cursor', lambda _s, x, y: positions.append((x, y))), \
            patch('computer_controller.modules.dc.executor.time.sleep') as sleep:
        steps = DesktopExecutor._interpolate_move(executor, Point(0, 0), Point(300, 0), default_motion, BOUNDS, False)

    xs = [x for x, _ in positions]
    assert steps == 20
    assert len(sleep.call_args_list) == 20
    assert all(c.args[0] == pytest.approx(0.0225) for c in sleep.call_args_list)
    assert len(positions) == 20
    assert all(earlier < later for earlier, later in zip(xs, xs[1:]))
    assert positions[-1] == (300, 0)


def test_move_with_zero_duration_jumps_in_one_step_without_waiting() -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    with patch.object(DesktopExecutor, '_set_cursor', lambda _s, x, y: None), \
            patch('computer_controller.modules.dc.executor.time.sleep') as sleep:
        steps = DesktopExecutor._interpolate_move(
            executor, Point(0, 0), Point(30, 0), {'durationMs': 0, 'steps': 1, 'easing': 'linear'}, BOUNDS, False,
        )

    assert steps == 1
    sleep.assert_not_called()


def test_region_with_negative_coordinates_on_the_virtual_desktop_is_accepted() -> None:
    _require_region_on_virtual_desktop(Region(x=2000, y=-200, w=400, h=300), VIRTUAL_DESKTOP)


def test_region_outside_the_virtual_desktop_is_rejected() -> None:
    with pytest.raises(ValueError, match='outside the virtual desktop'):
        _require_region_on_virtual_desktop(Region(x=2000, y=-400, w=400, h=300), VIRTUAL_DESKTOP)


def test_focus_reports_the_foreground_window_and_the_user_idle_time() -> None:
    window = {'hwnd': 4242, 'title': 'Untitled - Paint', 'className': 'MSPaintApp', 'processId': 777}
    with patch.object(DesktopExecutor, 'get_foreground_window', return_value=window), \
            patch.object(DesktopExecutor, 'get_user_idle_ms', return_value=1500):
        body = TestClient(create_app()).get('/focus').json()

    assert body['status'] == 'ok'
    assert body['foregroundWindow'] == window
    assert body['userIdleMs'] == 1500


def test_focus_works_against_the_real_desktop() -> None:
    body = TestClient(create_app()).get('/focus').json()
    assert body['code'] == 'OK'
    assert body['userIdleMs'] >= 0
    assert set(body['foregroundWindow']) == {'hwnd', 'title', 'className', 'processId'}


@pytest.mark.parametrize(('key', 'expected'), [('numpad0', 0x60), ('numpad5', 0x65), ('numpad9', 0x69), ('NumLock', 0x90),
                                             ('delete', 0x2E), ('del', 0x2E)])
def test_keypad_digits_and_num_lock_are_key_names(key: str, expected: int) -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    assert DesktopExecutor._resolve_vk_code(executor, key) == expected


@pytest.mark.parametrize(('key', 'expected'), [('f1', 0x70), ('F5', 0x74), ('f12', 0x7B)])
def test_function_keys_f1_to_f12_are_key_names(key: str, expected: int) -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    assert DesktopExecutor._resolve_vk_code(executor, key) == expected


@pytest.mark.parametrize('key', ['f0', 'f13', 'f24'])
def test_function_keys_beyond_f12_are_unsupported(key: str) -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    with pytest.raises(ControllerError):
        DesktopExecutor._resolve_vk_code(executor, key)


@pytest.mark.parametrize(('key', 'expected'), [
    ('+', 0x6B), ('plus', 0x6B), ('-', 0x6D), ('minus', 0x6D),
    ('*', 0x6A), ('multiply', 0x6A), ('/', 0x6F), ('divide', 0x6F),
])
def test_number_pad_operator_keys_have_symbol_and_word_names(key: str, expected: int) -> None:
    executor = DesktopExecutor.__new__(DesktopExecutor)
    assert DesktopExecutor._resolve_vk_code(executor, key) == expected
