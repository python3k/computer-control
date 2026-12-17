from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[2]
DEFAULT_MODEL_DIR = REPO_DIR / "models" / "whisper-tiny-int8-ov"
DEFAULT_SPEECH_DETECTOR_DIR = REPO_DIR / "models" / "silero-vad"
_ON_OFF = {"on": True, "off": False}


@dataclass(slots=True, frozen=True)
class ControllerSettings:
    host: str
    port: int
    stop_confirm_timeout_s: float
    say_timeout_base_s: float
    say_timeout_per_word_s: float
    worker_restart_delay_s: float
    worker_restart_max_delay_s: float
    worker_stable_after_s: float
    silence_s: float
    max_turn_s: float
    device: str
    model_dir: Path
    steady_noise_s: float
    steady_noise_ratio: float
    barge_level: float
    barge_window: int
    barge_min_loud: int
    speech_detector_on: bool
    speech_detector_dir: Path
    barge_speech_score: float
    echo_tail_s: float
    idle_s: float
    voice_key: str
    ptt_key: str
    say_wait_for_turn_s: float
    stock_phrase_max_speech_s: float
    voice_volume: int | None
    voice_rate: int | None

    def __post_init__(self) -> None:
        if not self.idle_s > 0:
            raise ValueError(f"VC_IDLE_S must be more than 0 seconds, got {self.idle_s}.")
        if self.voice_volume is not None and not 0 <= self.voice_volume <= 100:
            raise ValueError(f"VC_VOICE_VOLUME must be from 0 to 100, got {self.voice_volume}.")
        if self.voice_rate is not None and not -10 <= self.voice_rate <= 10:
            raise ValueError(f"VC_VOICE_RATE must be from -10 to 10, got {self.voice_rate}.")
        if not 0 <= self.barge_speech_score <= 1:
            raise ValueError(f"VC_BARGE_SPEECH_SCORE must be from 0 to 1, got {self.barge_speech_score}.")

    @classmethod
    def from_env(cls) -> "ControllerSettings":
        return cls(
            host=os.getenv("VC_HOST", "127.0.0.1"),
            port=int(os.getenv("VC_PORT", "8885")),
            stop_confirm_timeout_s=float(os.getenv("VC_STOP_CONFIRM_TIMEOUT_S", "2.0")),
            say_timeout_base_s=float(os.getenv("VC_SAY_TIMEOUT_BASE_S", "10.0")),
            say_timeout_per_word_s=float(os.getenv("VC_SAY_TIMEOUT_PER_WORD_S", "2.0")),
            worker_restart_delay_s=float(os.getenv("VC_WORKER_RESTART_DELAY_S", "1.0")),
            worker_restart_max_delay_s=float(os.getenv("VC_WORKER_RESTART_MAX_DELAY_S", "30.0")),
            worker_stable_after_s=float(os.getenv("VC_WORKER_STABLE_AFTER_S", "60.0")),
            silence_s=float(os.getenv("VC_SILENCE_S", "3.0")),
            max_turn_s=float(os.getenv("VC_MAX_TURN_S", "120")),
            device=os.getenv("VC_DEVICE", "NPU").strip().upper(),
            model_dir=Path(os.getenv("VC_MODEL_DIR", str(DEFAULT_MODEL_DIR))),
            steady_noise_s=float(os.getenv("VC_STEADY_NOISE_S", "10")),
            steady_noise_ratio=float(os.getenv("VC_STEADY_NOISE_RATIO", "1.5")),
            barge_level=float(os.getenv("VC_BARGE_LEVEL", "2400")),
            # Provisional until the spoken live check records a real talk-over piece by piece (ADR-0005): the window of 10 pieces and 5 loud ones in it.
            barge_window=int(os.getenv("VC_BARGE_WINDOW", "10")),
            barge_min_loud=int(os.getenv("VC_BARGE_MIN_LOUD", "5")),
            speech_detector_on=_on_or_off("VC_SPEECH_DETECTOR", "on"),
            speech_detector_dir=Path(os.getenv("VC_SPEECH_DETECTOR_DIR", str(DEFAULT_SPEECH_DETECTOR_DIR))),
            # Provisional (ADR-0014, Q86_DETECTOR_TUNING_VALUES): Silero's usual 0.5, to be tuned in use; no measurement behind it yet.
            barge_speech_score=float(os.getenv("VC_BARGE_SPEECH_SCORE", "0.5")),
            echo_tail_s=float(os.getenv("VC_ECHO_TAIL_S", "0.8")),
            idle_s=float(os.getenv("VC_IDLE_S", "300")),
            voice_key=os.getenv("VC_VOICE_KEY", "capslock"),
            ptt_key=os.getenv("VC_PTT_KEY", "lshift"),
            # Provisional: ADR-0007's 10 s has no source; settle once the spoken check shows how long a picked-up turn runs.
            say_wait_for_turn_s=float(os.getenv("VC_SAY_WAIT_FOR_TURN_S", "10")),
            # Provisional: ADR-0008's 1.0 s has no source; settle once the live check shows whether typing passes the speech threshold.
            stock_phrase_max_speech_s=float(os.getenv("VC_STOCK_PHRASE_MAX_SPEECH_S", "1.0")),
            voice_volume=_whole_number_or_none("VC_VOICE_VOLUME"),
            voice_rate=_whole_number_or_none("VC_VOICE_RATE"),
        )


def _on_or_off(name: str, default: str) -> bool:
    raw = os.getenv(name, default).strip().lower()
    if raw not in _ON_OFF:
        raise ValueError(f"{name} must be on or off, got {raw!r}.")
    return _ON_OFF[raw]


def _whole_number_or_none(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} must be a whole number, got {raw!r}.") from None
