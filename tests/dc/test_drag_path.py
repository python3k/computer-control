from __future__ import annotations

import math
import os
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest


from .conftest import TestClient, create_app
from computer_controller.modules.dc.executor import ControllerError, DesktopExecutor, Point

LEFT_DOWN = 0x0002
LEFT_UP = 0x0004
SCREEN_BOUNDS = {
    'screen': 1, 'left': 0, 'top': 0, 'right': 1919, 'bottom': 1079, 'width': 1920, 'height': 1080, 'isPrimary': True,
}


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


class RecordedInput:
    """Stands in for the real input calls of DesktopExecutor and records them in order."""

    def __init__(self, cursor_override: Point | None = None) -> None:
        self.events: list[tuple[str, object]] = []
        self._last = Point(0, 0)
        self._cursor_override = cursor_override

    def move(self, x: int, y: int) -> None:
        self._last = Point(x, y)
        self.events.append(('move', (x, y)))

    def button(self, flags: int, data: int = 0, dx: int = 0, dy: int = 0) -> None:
        self.events.append(('button', flags))

    def cursor(self) -> Point:
        return self._cursor_override if self._cursor_override is not None else self._last

    def moves_while_pressed(self) -> list[tuple[int, int]]:
        press = self.events.index(('button', LEFT_DOWN))
        release = self.events.index(('button', LEFT_UP))
        return [e[1] for e in self.events[press:release] if e[0] == 'move']


def run_drag_path(recorded: RecordedInput, points: list[dict], abort_on_user_input: bool = True, hold_button: bool = True):
    executor = DesktopExecutor.__new__(DesktopExecutor)
    with patch.object(DesktopExecutor, 'resolve_target_point', lambda _self, x, y, _b: (Point(x, y), 'absolute')), \
            patch.object(DesktopExecutor, 'move_mouse', return_value=(1, Point(0, 0), 'absolute')), \
            patch.object(DesktopExecutor, '_move_pointer_absolute', recorded.move), \
            patch.object(DesktopExecutor, '_mouse_event', recorded.button), \
            patch.object(DesktopExecutor, 'get_cursor', recorded.cursor), \
            patch('computer_controller.modules.dc.executor.time.sleep') as sleep:
        steps = DesktopExecutor.drag_path(
            executor, points, 'left', 400.0, 3.0, SCREEN_BOUNDS, abort_on_user_input, hold_button=hold_button,
        )
    return steps, sleep


def test_capabilities_advertise_drag_path() -> None:
    client = TestClient(create_app())
    assert client.get('/capabilities').json()['actions']['dragPath']['supported'] is True


def test_execute_rejects_a_drag_path_with_a_single_point() -> None:
    client = TestClient(create_app())
    req = {'actionId': 'dp-one-point', 'actionType': 'dragPath', 'payload': {'points': [{'x': 10, 'y': 10}]}}
    body = client.post('/actions/execute', json=req).json()
    assert body['status'] == 'failed'
    assert body['code'] == 'ACTION_INVALID_REQUEST'


def test_execute_rejects_a_negative_pause() -> None:
    client = TestClient(create_app())
    req = {
        'actionId': 'dp-negative-pause',
        'actionType': 'dragPath',
        'payload': {'points': [{'x': 10, 'y': 10}, {'x': 20, 'y': 20, 'pauseMs': -5}]},
    }
    assert client.post('/actions/execute', json=req).json()['code'] == 'ACTION_INVALID_REQUEST'


def test_execute_passes_points_and_defaults_to_the_executor() -> None:
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    with patch.object(DesktopExecutor, 'drag_path', return_value=42) as drag_path, \
            patch.object(DesktopExecutor, 'get_cursor', return_value=Point(30, 40)):
        client = TestClient(create_app())
        req = {
            'actionId': 'dp-dispatch',
            'actionType': 'dragPath',
            'approval': {'required': False, 'timeoutMs': 1000},
            'payload': {'points': [{'x': 10, 'y': 10}, {'x': 30, 'y': 40, 'pauseMs': 200}]},
            'safety': {'abortOnUserInput': False},
        }
        body = client.post('/actions/execute', json=req).json()

    assert body['status'] == 'success'
    points, button, speed, step, _bounds, abort = drag_path.call_args.args
    assert points == [{'x': 10, 'y': 10, 'pauseMs': 0}, {'x': 30, 'y': 40, 'pauseMs': 200}]
    assert (button, speed, step, abort) == ('left', 400.0, 3.0, False)
    assert drag_path.call_args.kwargs['hold_button'] is True
    assert body['details']['stepsExecuted'] == 42


def test_drag_path_endpoint_returns_metadata() -> None:
    profile = {
        'coordFrameId': 'vdesk-test-path',
        'identityConfidence': 'high',
        'virtualScreen': {'x': 0, 'y': 0, 'w': 1920, 'h': 1080},
        'monitors': [{'id': 1, 'stableDeviceId': 'A', 'x': 0, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1.0, 'isPrimary': True}],
    }
    with patch.object(DesktopExecutor, 'get_environment_profile', return_value=profile), \
            patch.object(DesktopExecutor, 'resolve_screen', return_value=SCREEN_BOUNDS), \
            patch.object(DesktopExecutor, 'drag_path', return_value=17) as drag_path, \
            patch.object(DesktopExecutor, 'get_cursor', return_value=Point(120, 80)):
        client = TestClient(create_app())
        req = {
            'points': [{'x': 100, 'y': 100}, {'x': 110, 'y': 90}, {'x': 120, 'y': 80, 'pauseMs': 300}],
            'speedPxPerSec': 600,
            'safety': {'abortOnUserInput': False},
        }
        body = client.post('/actions/mouse/drag-path', json=req).json()

    drag_path.assert_called_once()
    assert body['actionId'].startswith('mouse-drag-path-')
    assert body['status'] == 'success'
    assert body['details']['pointCount'] == 3
    assert body['details']['stepsExecuted'] == 17
    assert body['details']['finalCursor'] == {'x': 120, 'y': 80}
    assert body['details']['coordFrameId'] == 'vdesk-test-path'


def test_drag_path_endpoint_rejects_a_single_point() -> None:
    client = TestClient(create_app())
    body = client.post('/actions/mouse/drag-path', json={'points': [{'x': 1, 'y': 1}]}).json()
    assert body['code'] == 'ACTION_INVALID_REQUEST'


def test_drag_path_presses_follows_every_point_with_real_moves_and_releases() -> None:
    recorded = RecordedInput()
    steps, sleep = run_drag_path(recorded, [{'x': 0, 'y': 0}, {'x': 30, 'y': 0, 'pauseMs': 250}, {'x': 30, 'y': 30}])

    assert [e for e in recorded.events if e[0] == 'button'] == [('button', LEFT_DOWN), ('button', LEFT_UP)]
    moves = recorded.moves_while_pressed()
    assert (30, 0) in moves
    assert any(x == 30 and 0 < y < 30 for x, y in moves)
    assert moves[-1] == (30, 30)
    assert 0.25 in [c.args[0] for c in sleep.call_args_list]
    assert steps > 2


def test_drag_path_releases_the_button_when_the_user_moves_the_mouse() -> None:
    recorded = RecordedInput(cursor_override=Point(900, 900))
    with pytest.raises(ControllerError) as raised:
        run_drag_path(recorded, [{'x': 0, 'y': 0}, {'x': 40, 'y': 0}])

    assert raised.value.code == 'ACTION_INTERRUPTED_BY_USER'
    assert recorded.events[-1] == ('button', LEFT_UP)


def test_drag_path_without_holding_moves_through_every_point_and_never_presses() -> None:
    recorded = RecordedInput()
    run_drag_path(recorded, [{'x': 0, 'y': 0}, {'x': 30, 'y': 0}, {'x': 30, 'y': 30}], hold_button=False)

    assert [e for e in recorded.events if e[0] == 'button'] == []
    moves = [e[1] for e in recorded.events if e[0] == 'move']
    assert (30, 0) in moves
    assert moves[-1] == (30, 30)


def test_drag_path_without_holding_still_stops_when_the_user_moves_the_mouse() -> None:
    recorded = RecordedInput(cursor_override=Point(900, 900))
    with pytest.raises(ControllerError) as raised:
        run_drag_path(recorded, [{'x': 0, 'y': 0}, {'x': 40, 'y': 0}], hold_button=False)

    assert raised.value.code == 'ACTION_INTERRUPTED_BY_USER'
    assert [e for e in recorded.events if e[0] == 'button'] == []


def ellipse_points(width: int, height: int, points_per_loop: int, loops: int) -> list[dict]:
    return [
        {
            'x': round(500 + width / 2 * math.cos(2 * math.pi * k / points_per_loop)),
            'y': round(400 + height / 2 * math.sin(2 * math.pi * k / points_per_loop)),
        }
        for k in range(points_per_loop * loops + 1)
    ]


def test_hover_path_traces_two_ellipse_loops_in_about_0_7_s_each_one_move_per_point() -> None:
    points = ellipse_points(104, 50, 28, 2)
    recorded = RecordedInput()
    executor = DesktopExecutor.__new__(DesktopExecutor)
    with patch.object(DesktopExecutor, 'resolve_target_point', lambda _self, x, y, _b: (Point(x, y), 'absolute')), \
            patch.object(DesktopExecutor, 'move_mouse', return_value=(1, Point(0, 0), 'absolute')), \
            patch.object(DesktopExecutor, '_move_pointer_absolute', recorded.move), \
            patch.object(DesktopExecutor, '_mouse_event', recorded.button), \
            patch.object(DesktopExecutor, 'get_cursor', recorded.cursor), \
            patch('computer_controller.modules.dc.executor.time.sleep') as sleep:
        DesktopExecutor.drag_path(executor, points, 'left', 360.0, 9.0, SCREEN_BOUNDS, True, hold_button=False)

    moves = [e[1] for e in recorded.events if e[0] == 'move']
    waits = [c.args[0] for c in sleep.call_args_list]
    assert moves == [(p['x'], p['y']) for p in points]
    assert sum(waits) / 2 == pytest.approx(0.7, abs=0.05)
    assert max(waits) < 0.04
    assert [e for e in recorded.events if e[0] == 'button'] == []


def test_execute_passes_hold_button_false_to_the_executor() -> None:
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    with patch.object(DesktopExecutor, 'drag_path', return_value=5) as drag_path, \
            patch.object(DesktopExecutor, 'get_cursor', return_value=Point(30, 40)):
        client = TestClient(create_app())
        req = {
            'actionId': 'dp-hover',
            'actionType': 'dragPath',
            'approval': {'required': False, 'timeoutMs': 1000},
            'payload': {'points': [{'x': 10, 'y': 10}, {'x': 30, 'y': 40}], 'holdButton': False},
            'safety': {'abortOnUserInput': False},
        }
        body = client.post('/actions/execute', json=req).json()

    assert body['status'] == 'success'
    assert drag_path.call_args.kwargs['hold_button'] is False


def test_drag_path_endpoint_passes_hold_button_false_to_the_executor() -> None:
    profile = {
        'coordFrameId': 'vdesk-test-hover',
        'identityConfidence': 'high',
        'virtualScreen': {'x': 0, 'y': 0, 'w': 1920, 'h': 1080},
        'monitors': [{'id': 1, 'stableDeviceId': 'A', 'x': 0, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1.0, 'isPrimary': True}],
    }
    with patch.object(DesktopExecutor, 'get_environment_profile', return_value=profile), \
            patch.object(DesktopExecutor, 'resolve_screen', return_value=SCREEN_BOUNDS), \
            patch.object(DesktopExecutor, 'drag_path', return_value=9) as drag_path, \
            patch.object(DesktopExecutor, 'get_cursor', return_value=Point(120, 80)):
        client = TestClient(create_app())
        req = {'points': [{'x': 100, 'y': 100}, {'x': 120, 'y': 80}], 'holdButton': False, 'safety': {'abortOnUserInput': False}}
        body = client.post('/actions/mouse/drag-path', json=req).json()

    assert body['status'] == 'success'
    assert drag_path.call_args.kwargs['hold_button'] is False


def test_capabilities_advertise_that_holding_the_button_is_optional() -> None:
    client = TestClient(create_app())
    assert client.get('/capabilities').json()['actions']['dragPath']['holdButtonOptional'] is True
