from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from computer_controller.api.vc import VcModule
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.vc.speech_out import SpeechOut
from computer_controller.settings import ControllerSettings as AppSettings

STATUS_FIELDS = {
    "ok", "service", "toggle_on", "enabled_by_caller", "off_reason", "state", "mode", "idle_s", "voice_key", "ptt_key",
    "speaking", "voice_worker", "listening", "microphone", "speech_to_text", "speech_detector",
}


def test_health_answers_under_vc_with_the_voice_control_service_name(client: TestClient) -> None:
    response = client.get("http://testserver/vc/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok", "service": "voice-control"})


def test_status_answers_under_vc_with_every_field_the_skill_reads(client: TestClient) -> None:
    response = client.get("http://testserver/vc/status")

    body = response.json()
    assert response.status_code == 200
    assert set(body) == STATUS_FIELDS
    assert (body["ok"], body["service"], body["state"]) == (True, "voice-control", "off")


def test_start_answers_under_vc_with_the_call_switched_on(client: TestClient) -> None:
    response = client.post("http://testserver/vc/start", json={"mode": "continuous"})

    assert response.status_code == 200
    assert response.json() == {"ok": True, "toggle_on": True, "mode": "continuous", "listening": True}


def test_toggle_off_answers_under_vc(client: TestClient, started: dict) -> None:
    response = client.post("http://testserver/vc/toggle", json={"on": False})

    assert (response.status_code, response.json()) == (200, {"ok": True, "toggle_on": False, "listening": False})


def test_say_with_the_voice_off_answers_voice_off_with_status_200(client: TestClient) -> None:
    response = client.post("http://testserver/vc/say", json={"text": "Hello"})

    assert response.status_code == 200
    assert response.json() == {
        "ok": False,
        "error": {"code": "VOICE_OFF", "message": "Voice is switched off; switch it on with POST /start or POST /toggle {\"on\": true}."},
    }


def test_say_with_the_voice_on_answers_the_outcome(client: TestClient, started: dict) -> None:
    response = client.post("http://testserver/vc/say", json={"text": "Hello"})

    body = response.json()
    assert response.status_code == 200
    assert {"ok", "outcome", "spoken_until_word", "spoken_s"} <= set(body)
    assert body["ok"] is True


def test_stop_speaking_answers_under_vc(client: TestClient) -> None:
    response = client.post("http://testserver/vc/stop-speaking")

    assert (response.status_code, response.json()) == (200, {"ok": True, "stopped": False, "speaking": False})


def test_listen_with_the_voice_off_answers_muted(client: TestClient) -> None:
    response = client.post("http://testserver/vc/listen", json={"timeout_s": 0.1})

    assert (response.status_code, response.json()) == (200, {"ok": True, "outcome": "muted"})


@pytest.mark.parametrize(("path", "body"), [("/vc/say", {}), ("/vc/toggle", {"on": "maybe"}), ("/vc/start", {"mode": "loud"})])
def test_a_bad_body_answers_422_with_invalid_request(client: TestClient, path: str, body: dict) -> None:
    response = client.post(f"http://testserver{path}", json=body)

    reply = response.json()
    assert response.status_code == 422
    assert reply["ok"] is False
    assert reply["error"]["code"] == "INVALID_REQUEST"
    assert set(reply["error"]) == {"code", "message"}


def test_an_unexpected_error_answers_controller_internal_error(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_to_stop(self: SpeechOut) -> bool:
        raise RuntimeError("the worker vanished")

    monkeypatch.setattr(SpeechOut, "stop", fail_to_stop)

    response = client.post("http://testserver/vc/stop-speaking")

    assert response.json() == {"ok": False, "error": {"code": "CONTROLLER_INTERNAL_ERROR", "message": "the worker vanished"}}


def test_an_unknown_path_under_vc_answers_404(client: TestClient) -> None:
    response = client.get("http://testserver/vc/nothing-here")

    assert response.status_code == 404


def test_a_route_before_start_answers_controller_internal_error(tmp_path) -> None:
    module = VcModule()
    app_settings = AppSettings(host="127.0.0.1", port=8890, auth_mode="disabled", bearer_token=None, log_dir=tmp_path)
    app = create_controller_app(app_settings, [module])
    test_client = TestClient(app, raise_server_exceptions=False)

    response = test_client.get("/vc/status")

    assert response.json() == {"ok": False, "error": {"code": "CONTROLLER_INTERNAL_ERROR", "message": "VC is not started."}}


def test_stop_without_a_start_does_nothing() -> None:
    module = VcModule()

    asyncio.run(module.stop())
