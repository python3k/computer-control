from __future__ import annotations

import os
from unittest.mock import patch
from pathlib import Path
import uuid

import pytest



from computer_controller.api.dc import ApprovalSession
from .conftest import TestClient, create_app
from computer_controller.modules.dc.executor import DesktopExecutor, Point, ScrollDispatch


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
    os.environ.pop("DESKTOP_CONTROLLER_AUTH_MODE", None)
    os.environ.pop("DESKTOP_CONTROLLER_BEARER_TOKEN", None)


def test_health_ok() -> None:
    app = create_app()
    client = TestClient(app)
    resp = client.get('/health')
    assert resp.status_code == 200
    assert resp.json()['status'] == 'ok'


def test_displays_endpoint_returns_at_least_one_screen() -> None:
    app = create_app()
    client = TestClient(app)
    resp = client.get('/displays')
    assert resp.status_code == 200
    body = resp.json()
    assert body['count'] >= 1
    assert body['primaryScreen'] >= 1
    assert len(body['items']) == body['count']


def test_capabilities_endpoint_returns_required_contract() -> None:
    app = create_app()
    client = TestClient(app)
    resp = client.get('/capabilities')

    assert resp.status_code == 200
    body = resp.json()
    assert body['protocolVersion'] == '1.0'
    assert 'controllerVersion' in body
    assert body['coordModes'] == ['virtual-desktop']
    assert body['actions']['moveMouse']['supported'] is True
    assert body['actions']['mouseClick']['supported'] is True
    assert body['actions']['scroll']['supported'] is True
    assert body['actions']['typeText']['supported'] is True


def test_auth_bearer_mode_rejects_missing_token() -> None:
    os.environ["DESKTOP_CONTROLLER_AUTH_MODE"] = "bearer"
    os.environ["DESKTOP_CONTROLLER_BEARER_TOKEN"] = "secret-token"
    app = create_app()
    client = TestClient(app)

    resp = client.get('/capabilities')

    assert resp.status_code == 401
    assert resp.json()['code'] == 'UNAUTHORIZED'


def test_auth_bearer_mode_accepts_matching_token() -> None:
    os.environ["DESKTOP_CONTROLLER_AUTH_MODE"] = "bearer"
    os.environ["DESKTOP_CONTROLLER_BEARER_TOKEN"] = "secret-token"
    app = create_app()
    client = TestClient(app)

    resp = client.get('/capabilities', headers={"Authorization": "Bearer secret-token"})

    assert resp.status_code == 200
    assert resp.json()['actions']['moveMouse']['supported'] is True


@pytest.mark.skip(reason="moves or clicks the real mouse")
def test_move_mouse_auto_accept_returns_structured_response() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'a-1',
        'actionType': 'moveMouse',
        'screen': 1,
        'approval': {'required': True, 'timeoutMs': 1000},
        'payload': {'x': 10, 'y': 10},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
    }
    resp = client.post('/actions/execute', json=req)
    assert resp.status_code == 200
    body = resp.json()
    assert body['actionId'] == 'a-1'
    assert 'code' in body
    assert body['details']['approvalMode'] == 'prompt'
    assert isinstance(body['details']['approvalVersion'], int)
    assert isinstance(body['details']['requiredApprovalVersion'], int)
    assert body['details']['screenResolved'] == 1
    assert body['details']['coordFrameId'].startswith('vdesk-')
    assert set(body['details']['requestedTarget'].keys()) == {'x', 'y'}
    assert set(body['details']['finalCursor'].keys()) == {'x', 'y'}


@pytest.mark.skip(reason="moves or clicks the real mouse")
def test_mouse_click_allows_atomic_click_at_coordinates() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'a-click-at',
        'actionType': 'mouseClick',
        'screen': 1,
        'approval': {'required': False, 'timeoutMs': 1000},
        'payload': {'button': 'left', 'clickCount': 1, 'x': 10, 'y': 10},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
    }
    resp = client.post('/actions/execute', json=req)
    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'
    assert body['details']['coordinateMode'] in {'absolute', 'screen_relative', 'absolute_clamped'}
    assert body['details']['coordFrameId'].startswith('vdesk-')
    assert set(body['details']['requestedTarget'].keys()) == {'x', 'y'}
    assert set(body['details']['finalCursor'].keys()) == {'x', 'y'}


def test_dry_run_mode_skips_live_click_side_effects() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    os.environ['DESKTOP_CONTROLLER_DRY_RUN'] = '1'
    try:
        with patch.object(DesktopExecutor, 'click', side_effect=AssertionError("click should not run in dry-run")):
            with patch.object(DesktopExecutor, 'move_mouse', side_effect=AssertionError("move_mouse should not run in dry-run")):
                app = create_app()
                client = TestClient(app)
                req = {
                    'actionId': 'a-dry-click',
                    'actionType': 'mouseClick',
                    'screen': 1,
                    'approval': {'required': False, 'timeoutMs': 1000},
                    'payload': {'button': 'left', 'clickCount': 1, 'x': 10, 'y': 10},
                    'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
                    'safety': {'abortOnUserInput': False},
                }
                resp = client.post('/actions/execute', json=req)
    finally:
        os.environ.pop('DESKTOP_CONTROLLER_DRY_RUN', None)
    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'
    assert body['details']['executionMode'] == 'dry_run'


def test_validation_error_on_partial_click_coordinates() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'a-2b',
        'actionType': 'mouseClick',
        'screen': 1,
        'payload': {'button': 'left', 'x': 10},
    }
    resp = client.post('/actions/execute', json=req)
    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'ACTION_INVALID_REQUEST'
    assert body['status'] == 'failed'


def test_validation_error_on_missing_payload_field() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'a-2',
        'actionType': 'moveMouse',
        'screen': 1,
        'payload': {'x': 10},
    }
    resp = client.post('/actions/execute', json=req)
    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'ACTION_INVALID_REQUEST'
    assert body['status'] == 'failed'


def test_key_chord_executes_successfully() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    with patch.object(DesktopExecutor, 'key_chord', return_value=None):
        app = create_app()
        client = TestClient(app)

        req = {
            'actionId': 'a-key-1',
            'actionType': 'keyChord',
            'screen': 1,
            'approval': {'required': False, 'timeoutMs': 1000},
            'payload': {'keys': ['alt', 'left'], 'holdMs': 60},
            'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
            'safety': {'abortOnUserInput': False},
        }
        resp = client.post('/actions/execute', json=req)
    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'
    assert body['status'] == 'success'


def test_type_text_executes_successfully() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    with patch.object(DesktopExecutor, 'type_text', return_value=None):
        app = create_app()
        client = TestClient(app)

        req = {
            'actionId': 'a-type-1',
            'actionType': 'typeText',
            'screen': 1,
            'approval': {'required': False, 'timeoutMs': 1000},
            'payload': {'text': 'hello'},
            'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
            'safety': {'abortOnUserInput': False},
        }
        resp = client.post('/actions/execute', json=req)
    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'
    assert body['status'] == 'success'


def test_second_required_action_reuses_trust_without_popup() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req1 = {
        'actionId': 'a-3',
        'actionType': 'scroll',
        'screen': 1,
        'approval': {'required': True, 'timeoutMs': 1000},
        'payload': {'deltaX': 0, 'deltaY': 0},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': True},
    }
    req2 = {
        'actionId': 'a-4',
        'actionType': 'scroll',
        'screen': 1,
        'approval': {'required': True, 'timeoutMs': 1000},
        'payload': {'deltaX': 0, 'deltaY': 0},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': True},
    }

    r1 = client.post('/actions/execute', json=req1)
    r2 = client.post('/actions/execute', json=req2)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()['details']['approvalMode'] == 'prompt'
    assert r2.json()['details']['approvalMode'] == 'trusted_session'


def test_resolve_target_point_supports_relative_and_absolute_modes() -> None:
    ex = DesktopExecutor()
    bounds = {'left': 1920, 'top': -200, 'right': 3839, 'bottom': 879, 'width': 1920, 'height': 1080, 'screen': 2}

    p_abs, mode_abs = ex.resolve_target_point(2000, 100, bounds)
    assert mode_abs == 'absolute'
    assert (p_abs.x, p_abs.y) == (2000, 100)

    p_rel, mode_rel = ex.resolve_target_point(80, 120, bounds)
    assert mode_rel == 'screen_relative'
    assert (p_rel.x, p_rel.y) == (2000, -80)


@pytest.mark.skip(reason="moves or clicks the real mouse")
def test_legacy_actions_array_request_is_accepted() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'legacy-1',
        'screen': 1,
        'approval': {'required': False, 'timeoutMs': 1000},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
        'actions': [{'type': 'moveMouse', 'x': 10, 'y': 10}],
    }
    resp = client.post('/actions/execute', json=req)
    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'
    assert body['status'] == 'success'


def test_required_approval_is_auto_accepted_without_popup() -> None:
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'popup-ok-1',
        'actionType': 'scroll',
        'screen': 1,
        'approval': {'required': True, 'timeoutMs': 1000},
        'payload': {'deltaX': 0, 'deltaY': 0},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
    }

    resp = client.post('/actions/execute', json=req)

    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'


def test_executor_scroll_dispatches_vertical_wheel_input_with_current_pointer() -> None:
    ex = DesktopExecutor.__new__(DesktopExecutor)

    with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(640, 480)):
        with patch.object(DesktopExecutor, '_mouse_event') as mouse_event:
            with patch.object(DesktopExecutor, 'move_mouse') as move_mouse:
                dispatch = DesktopExecutor.scroll(ex, 0, 480)

    move_mouse.assert_not_called()
    mouse_event.assert_called_once_with(DesktopExecutor.MOUSEEVENTF_WHEEL, data=480)
    assert dispatch.mode == 'wheel'
    assert dispatch.dispatched is True
    assert dispatch.x == 640
    assert dispatch.y == 480
    assert dispatch.delta_x == 0
    assert dispatch.delta_y == 480
    assert dispatch.coordinate_mode == 'current_pointer'
    assert dispatch.steps_moved == 0


@pytest.mark.parametrize(
    ('delta_x', 'delta_y', 'expected_flag', 'expected_data'),
    [
        (0, 480, DesktopExecutor.MOUSEEVENTF_WHEEL, 480),
        (0, -480, DesktopExecutor.MOUSEEVENTF_WHEEL, -480),
        (240, 0, DesktopExecutor.MOUSEEVENTF_HWHEEL, 240),
        (-240, 0, DesktopExecutor.MOUSEEVENTF_HWHEEL, -240),
    ],
)
def test_executor_scroll_preserves_wheel_delta_sign(
    delta_x: int,
    delta_y: int,
    expected_flag: int,
    expected_data: int,
) -> None:
    ex = DesktopExecutor.__new__(DesktopExecutor)

    with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(10, 20)):
        with patch.object(DesktopExecutor, '_mouse_event') as mouse_event:
            dispatch = DesktopExecutor.scroll(ex, delta_x, delta_y)

    mouse_event.assert_called_once_with(expected_flag, data=expected_data)
    assert dispatch.dispatched is True
    assert dispatch.delta_x == delta_x
    assert dispatch.delta_y == delta_y


def test_executor_scroll_can_target_coordinates_before_wheel_dispatch() -> None:
    ex = DesktopExecutor.__new__(DesktopExecutor)
    bounds = {'left': 0, 'top': 0, 'right': 1919, 'bottom': 1079, 'width': 1920, 'height': 1080, 'screen': 1}

    with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(5, 6)):
        with patch.object(DesktopExecutor, 'move_mouse', return_value=(3, Point(960, 540), 'absolute')) as move_mouse:
            with patch.object(DesktopExecutor, '_mouse_event') as mouse_event:
                dispatch = DesktopExecutor.scroll(
                    ex,
                    0,
                    480,
                    x=960,
                    y=540,
                    motion={'durationMs': 0, 'steps': 1, 'easing': 'linear'},
                    bounds=bounds,
                    abort_on_user_input=False,
                )

    move_mouse.assert_called_once()
    mouse_event.assert_called_once_with(DesktopExecutor.MOUSEEVENTF_WHEEL, data=480)
    assert dispatch.x == 960
    assert dispatch.y == 540
    assert dispatch.coordinate_mode == 'absolute'
    assert dispatch.steps_moved == 3


def test_scroll_action_reports_dispatched_wheel_metadata() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'scroll-meta-1',
        'actionType': 'scroll',
        'screen': 1,
        'approval': {'required': False, 'timeoutMs': 1000},
        'payload': {'direction': 'vertical', 'amount': 480, 'mode': 'wheel', 'x': 960, 'y': 540},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
    }

    with patch.object(
        DesktopExecutor,
        'scroll',
        return_value=ScrollDispatch(
            mode='wheel',
            dispatched=True,
            x=960,
            y=540,
            delta_x=0,
            delta_y=480,
            steps_moved=3,
            coordinate_mode='absolute',
        ),
    ) as scroll:
        with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(960, 540)):
            resp = client.post('/actions/execute', json=req)

    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'
    assert body['details']['requestedTarget'] == {'x': 960, 'y': 540}
    assert body['details']['coordinateMode'] == 'absolute'
    assert body['details']['result'] == {
        'action': 'scroll',
        'mode': 'wheel',
        'dispatched': True,
        'direction': 'vertical',
        'amount': 480,
        'deltaX': 0,
        'deltaY': 480,
        'x': 960,
        'y': 540,
        'coordinateMode': 'absolute',
        'stepsMoved': 3,
    }
    scroll.assert_called_once()


def test_legacy_scroll_action_accepts_direction_amount_payload() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'legacy-scroll-1',
        'screen': 1,
        'approval': {'required': False, 'timeoutMs': 1000},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
        'actions': [{'type': 'scroll', 'direction': 'vertical', 'amount': 240}],
    }

    with patch.object(
        DesktopExecutor,
        'scroll',
        return_value=ScrollDispatch(
            mode='wheel',
            dispatched=True,
            x=50,
            y=60,
            delta_x=0,
            delta_y=240,
            steps_moved=0,
            coordinate_mode='current_pointer',
        ),
    ):
        with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(50, 60)):
            resp = client.post('/actions/execute', json=req)

    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'
    assert body['details']['result']['direction'] == 'vertical'
    assert body['details']['result']['amount'] == 240


def test_approval_session_sticky_trust_until_cursor_moves() -> None:
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '0'

    class FakeExecutor:
        def __init__(self) -> None:
            self.x = 100
            self.y = 100

        def get_cursor(self):
            class P:
                def __init__(self, x: int, y: int) -> None:
                    self.x = x
                    self.y = y
            return P(self.x, self.y)

    ex = FakeExecutor()
    session = ApprovalSession(ex, lambda: False)  # type: ignore[arg-type]

    assert session.requires_popup(True) is True
    session.note_prompt_approved()
    session.note_action_completed()
    assert session.requires_popup(True) is False

    ex.x = 130
    ex.y = 135
    assert session.requires_popup(True) is True


def test_required_approval_trust_session_still_applies() -> None:
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '0'
    with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(100, 100)):
        app = create_app()
        client = TestClient(app)

        req1 = {
            'actionId': 'p-1',
            'actionType': 'scroll',
            'screen': 1,
            'approval': {'required': True, 'timeoutMs': 1000},
            'payload': {'deltaX': 0, 'deltaY': 0},
            'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
            'safety': {'abortOnUserInput': False},
        }
        req2 = {
            'actionId': 'p-2',
            'actionType': 'scroll',
            'screen': 1,
            'approval': {'required': True, 'timeoutMs': 1000},
            'payload': {'deltaX': 0, 'deltaY': 0},
            'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
            'safety': {'abortOnUserInput': False},
        }

        r1 = client.post('/actions/execute', json=req1)
        r2 = client.post('/actions/execute', json=req2)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()['details']['approvalMode'] == 'prompt'
    assert r2.json()['details']['approvalMode'] == 'trusted_session'


def test_env_endpoint_returns_phase1_contract() -> None:
    fake_profile = {
        'coordFrameId': 'vdesk-deadbeef',
        'identityConfidence': 'high',
        'virtualScreen': {'x': -1920, 'y': 0, 'w': 3840, 'h': 1080},
        'monitors': [
            {
                'id': 1,
                'stableDeviceId': 'DISPLAY#A1B2C3',
                'x': 0,
                'y': 0,
                'w': 1920,
                'h': 1080,
                'dpiScale': 1.0,
                'isPrimary': True,
            }
        ],
    }
    with patch.object(DesktopExecutor, 'get_environment_profile', return_value=fake_profile):
        app = create_app()
        client = TestClient(app)
        resp = client.get('/env')

    assert resp.status_code == 200
    body = resp.json()
    assert body['status'] == 'ok'
    assert body['code'] == 'OK'
    assert body['coordFrameId'] == fake_profile['coordFrameId']
    assert body['identityConfidence'] == 'high'
    assert body['virtualScreen'] == fake_profile['virtualScreen']
    assert body['monitors'] == fake_profile['monitors']
    assert 'startedAt' in body
    assert 'finishedAt' in body
    assert 'timestamp' in body


def test_cursor_endpoint_returns_canonical_coordinates() -> None:
    fake_profile = {
        'coordFrameId': 'vdesk-cursor',
        'identityConfidence': 'high',
        'virtualScreen': {'x': 0, 'y': 0, 'w': 1920, 'h': 1080},
        'monitors': [],
    }
    with patch.object(DesktopExecutor, 'get_environment_profile', return_value=fake_profile):
        with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(321, 654)):
            app = create_app()
            client = TestClient(app)
            resp = client.get('/cursor')

    assert resp.status_code == 200
    body = resp.json()
    assert body['status'] == 'ok'
    assert body['code'] == 'OK'
    assert body['cursor'] == {'x': 321, 'y': 654}
    assert body['coordFrameId'] == 'vdesk-cursor'
    assert body['coordFrameType'] == 'virtual_desktop_physical_px'
    assert 'startedAt' in body
    assert 'finishedAt' in body
    assert 'timestamp' in body


def test_action_idempotency_replays_same_response_for_same_action_id() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'idem-1',
        'actionType': 'scroll',
        'screen': 1,
        'approval': {'required': False, 'timeoutMs': 1000},
        'payload': {'deltaX': 0, 'deltaY': 0},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
    }
    r1 = client.post('/actions/execute', json=req)
    r2 = client.post('/actions/execute', json=req)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json() == r2.json()


def test_action_idempotency_conflict_for_same_action_id_different_payload() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req1 = {
        'actionId': 'idem-2',
        'actionType': 'scroll',
        'screen': 1,
        'approval': {'required': False, 'timeoutMs': 1000},
        'payload': {'deltaX': 0, 'deltaY': 10},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
    }
    req2 = {
        'actionId': 'idem-2',
        'actionType': 'scroll',
        'screen': 1,
        'approval': {'required': False, 'timeoutMs': 1000},
        'payload': {'deltaX': 0, 'deltaY': 20},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
    }
    first = client.post('/actions/execute', json=req1)
    second = client.post('/actions/execute', json=req2)
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()['code'] == 'ACTION_IDEMPOTENCY_CONFLICT'


def test_action_idempotency_persists_across_app_restart() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'

    req = {
        'actionId': 'idem-restart-1',
        'actionType': 'scroll',
        'screen': 1,
        'approval': {'required': False, 'timeoutMs': 1000},
        'payload': {'deltaX': 0, 'deltaY': 10},
        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
        'safety': {'abortOnUserInput': False},
    }

    app1 = create_app()
    client1 = TestClient(app1)
    r1 = client1.post('/actions/execute', json=req)
    assert r1.status_code == 200

    app2 = create_app()
    client2 = TestClient(app2)
    r2 = client2.post('/actions/execute', json=req)
    assert r2.status_code == 200
    assert r1.json() == r2.json()



def test_take_screenshot_action() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'a-screenshot-1',
        'actionType': 'takeScreenshot',
        'screen': 1,
        'approval': {'required': False},
        'payload': {'persist': False},
    }
    with patch('computer_controller.api.dc.take_snapshot') as mock_take_snapshot:
        mock_take_snapshot.return_value.model_dump.return_value = {
            'id': 'snap-1',
            'path': '/path/to/snapshot.png',
            'width': 1920,
            'height': 1080,
            'timestamp': '2023-01-01T12:00:00Z',
            'activeWindowTitle': 'Test Window',
        }
        resp = client.post('/actions/execute', json=req)

    assert resp.status_code == 200
    body = resp.json()
    assert body['actionId'] == 'a-screenshot-1'
    assert body['status'] == 'success'
    assert body['code'] == 'OK'
    details = body['details']
    assert details['snapshot']['id'] == 'snap-1'
    assert details['snapshot']['path'] == '/path/to/snapshot.png'
    assert details['finalCursor']['x'] is not None


def test_take_screenshot_uses_top_level_screen_for_snapshot_request() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    app = create_app()
    client = TestClient(app)

    req = {
        'actionId': 'a-screenshot-2',
        'actionType': 'takeScreenshot',
        'screen': 2,
        'approval': {'required': False},
        'payload': {'persist': False},
    }
    with patch('computer_controller.api.dc.take_snapshot') as mock_take_snapshot:
        mock_take_snapshot.return_value.model_dump.return_value = {
            'id': 'snap-2',
            'path': '/path/to/snapshot-2.png',
            'width': 1920,
            'height': 1080,
            'timestamp': '2023-01-01T12:00:00Z',
            'activeWindowTitle': None,
        }
        with patch.object(DesktopExecutor, 'resolve_screen', return_value={
            'screen': 2, 'left': 1920, 'top': 0, 'right': 3839, 'bottom': 1079, 'width': 1920, 'height': 1080, 'isPrimary': False,
        }):
            resp = client.post('/actions/execute', json=req)

    assert resp.status_code == 200
    called_req = mock_take_snapshot.call_args.args[0]
    assert called_req.screen == 2

def test_actions_mouse_move_endpoint_returns_rich_metadata_for_multi_monitor_targets() -> None:
    os.environ['DESKTOP_CONTROLLER_APPROVAL_MODE'] = 'auto_accept'
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'

    fake_profile = {
        'coordFrameId': 'vdesk-test-move',
        'identityConfidence': 'high',
        'virtualScreen': {'x': 0, 'y': 0, 'w': 3840, 'h': 1080},
        'monitors': [
            {'id': 1, 'stableDeviceId': 'DISPLAY#A', 'x': 0, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1.0, 'isPrimary': True},
            {'id': 2, 'stableDeviceId': 'DISPLAY#B', 'x': 1920, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1.0, 'isPrimary': False},
        ],
    }
    screen_two_bounds = {
        'screen': 2, 'left': 1920, 'top': 0, 'right': 3839, 'bottom': 1079, 'width': 1920, 'height': 1080, 'isPrimary': False,
    }
    with patch.object(DesktopExecutor, 'get_environment_profile', return_value=fake_profile):
        with patch.object(DesktopExecutor, 'resolve_screen', return_value=screen_two_bounds):
            with patch.object(DesktopExecutor, 'move_mouse', return_value=(5, Point(2000, 100), 'absolute')) as mock_move_mouse:
                with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(2000, 100)):
                    app = create_app()
                    client = TestClient(app)

                    req = {
                        'x': 2000,
                        'y': 100,
                        'screen': 2, # Target screen 2
                        'motion': {'durationMs': 0, 'steps': 1, 'easing': 'linear'},
                        'safety': {'abortOnUserInput': False},
                    }
                    resp = client.post('/actions/mouse/move', json=req)

    mock_move_mouse.assert_called_once()
    assert resp.status_code == 200
    body = resp.json()
    assert body['actionId'].startswith('mouse-move-')
    assert body['status'] == 'success'
    assert body['code'] == 'OK'
    details = body['details']
    assert details['screenRequested'] == 2
    assert details['screenResolved'] == 2
    assert details['coordFrameId'] == 'vdesk-test-move'
    assert details['screenBounds']['width'] == 1920
    assert details['requestedTarget'] == {'x': 2000, 'y': 100}
    assert details['finalCursor'] == {'x': 2000, 'y': 100}
    assert details['stepsExecuted'] == 5
    assert details['executionMode'] == 'live'


def test_actions_keyboard_type_endpoint_returns_metadata() -> None:
    os.environ['DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK'] = '1'
    fake_profile = {
        'coordFrameId': 'vdesk-type',
        'identityConfidence': 'high',
        'virtualScreen': {'x': 0, 'y': 0, 'w': 1920, 'h': 1080},
        'monitors': [{'id': 1, 'stableDeviceId': 'DISPLAY#A', 'x': 0, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1.0, 'isPrimary': True}],
    }
    with patch.object(DesktopExecutor, 'get_environment_profile', return_value=fake_profile):
        with patch.object(DesktopExecutor, 'resolve_screen', return_value={
            'screen': 1, 'left': 0, 'top': 0, 'right': 1919, 'bottom': 1079, 'width': 1920, 'height': 1080, 'isPrimary': True,
        }):
            with patch.object(DesktopExecutor, 'type_text', return_value=None) as mock_type_text:
                with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(400, 500)):
                    app = create_app()
                    client = TestClient(app)
                    resp = client.post('/actions/keyboard/type', json={'screen': 1, 'text': 'hello'})

    mock_type_text.assert_called_once_with('hello')
    assert resp.status_code == 200
    body = resp.json()
    assert body['code'] == 'OK'
    assert body['details']['coordFrameId'] == 'vdesk-type'
    assert body['details']['screenBounds']['width'] == 1920
    assert body['details']['result'] == {'action': 'typeText', 'length': 5}


def test_cursor_move_endpoint_returns_final_cursor_and_frame() -> None:
    fake_profile = {
        'coordFrameId': 'vdesk-move',
        'identityConfidence': 'high',
        'virtualScreen': {'x': 0, 'y': 0, 'w': 1920, 'h': 1080},
        'monitors': [],
    }
    with patch.object(DesktopExecutor, 'get_environment_profile', return_value=fake_profile):
        with patch.object(DesktopExecutor, 'move_mouse_canonical', return_value=(3, Point(400, 520))):
            with patch.object(DesktopExecutor, 'get_cursor', return_value=Point(401, 521)):
                app = create_app()
                client = TestClient(app)
                resp = client.post('/cursor/move', json={'x': 400, 'y': 520, 'motion': {'durationMs': 0}})

    assert resp.status_code == 200
    body = resp.json()
    assert body['status'] == 'success'
    assert body['coordFrameId'] == 'vdesk-move'
    assert body['requestedTarget'] == {'x': 400, 'y': 520}
    assert body['finalCursor'] == {'x': 401, 'y': 521}
    assert body['stepsExecuted'] == 3
    assert 'timestamp' in body


def test_coord_frame_id_is_deterministic_for_monitor_reorder() -> None:
    virtual = {'x': -1920, 'y': 0, 'w': 3840, 'h': 1080}
    monitors_a = [
        {'id': 2, 'stableDeviceId': 'DISPLAY#B', 'x': -1920, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1.0, 'isPrimary': False},
        {'id': 1, 'stableDeviceId': 'DISPLAY#A', 'x': 0, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1.0, 'isPrimary': True},
    ]
    monitors_b = [
        {'id': 9, 'stableDeviceId': 'DISPLAY#A', 'x': 0, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1.0001, 'isPrimary': True},
        {'id': 7, 'stableDeviceId': 'DISPLAY#B', 'x': -1920, 'y': 0, 'w': 1920, 'h': 1080, 'dpiScale': 1, 'isPrimary': False},
    ]

    frame_a = DesktopExecutor.build_coord_frame_id(virtual, monitors_a)
    frame_b = DesktopExecutor.build_coord_frame_id(virtual, monitors_b)

    assert frame_a == frame_b
    assert frame_a.startswith('vdesk-')
