from __future__ import annotations

from dataclasses import dataclass, field

import pytest

import computer_controller.modules.vc.speech_out as speech_out_module
from conftest import build_settings
from fake_speech_worker import FakeBehaviour, FakeWorkerProcess
from computer_controller.modules.vc.speech_out import WORKER_SCRIPT, SpeechOut, powershell_worker_command


@dataclass(slots=True)
class RecordingPowerShellWorker:
    launches: list[dict] = field(default_factory=list)

    def __call__(self, **parameters) -> FakeWorkerProcess:
        self.launches.append(parameters)
        return FakeWorkerProcess(FakeBehaviour())


def launch_default_worker(monkeypatch: pytest.MonkeyPatch, voice_volume: int | None, voice_rate: int | None) -> list[dict]:
    recorder = RecordingPowerShellWorker()
    monkeypatch.setattr(speech_out_module, "PowerShellWorkerProcess", recorder)
    speech = SpeechOut(build_settings(voice_volume=voice_volume, voice_rate=voice_rate))
    speech.start()
    speech.shutdown()
    return recorder.launches


def test_speech_out_launches_its_worker_with_the_voice_volume_and_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    launches = launch_default_worker(monkeypatch, voice_volume=40, voice_rate=-3)

    assert launches == [{"voice_volume": 40, "voice_rate": -3}]


def test_speech_out_launches_its_worker_without_a_volume_or_rate_when_they_are_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    launches = launch_default_worker(monkeypatch, voice_volume=None, voice_rate=None)

    assert launches == [{"voice_volume": None, "voice_rate": None}]


def test_the_worker_command_carries_the_voice_volume_and_rate() -> None:
    command = powershell_worker_command(silent=False, voice_volume=40, voice_rate=-3)

    assert command[-3:] == [str(WORKER_SCRIPT), "-VoiceVolume:40", "-VoiceRate:-3"]


def test_the_worker_command_leaves_out_a_volume_and_rate_that_are_not_set() -> None:
    command = powershell_worker_command(silent=True, voice_volume=None, voice_rate=None)

    assert command[-2:] == [str(WORKER_SCRIPT), "-Silent"]
    assert not any(part.startswith("-Voice") for part in command)


def test_the_worker_command_sends_a_volume_of_zero() -> None:
    command = powershell_worker_command(silent=False, voice_volume=0, voice_rate=None)

    assert command[-1] == "-VoiceVolume:0"
