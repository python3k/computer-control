from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware import Middleware

from ..modules.vc.config import DEFAULT_MODEL_DIR, DEFAULT_SPEECH_DETECTOR_DIR
from ..modules.vc.config import ControllerSettings as VcSettings
from ..modules.vc.errors import ControllerError
from ..modules.vc.hotkey import ESC_KEY_CODE, EscKey, Gesture, KeyName, KeyState, VoiceKey, WindowsKeyState, resolve_ptt_key, resolve_voice_key
from ..modules.vc.models import HealthResponse, ListenRequest, SayRequest, StartRequest, ToggleRequest, TurnMode
from ..modules.vc.speech_in import HeardTurn, NoTurn, SpeechIn
from ..modules.vc.speech_out import SpeechOut
from ..modules.vc.voice_switch import OffReason, VoiceSwitch
from ..settings import ControllerSettings
from .contract import ExceptionHandler

logger = logging.getLogger(__name__)

SERVICE_NAME = "voice-control"
IDLE_CHECK_S = 1.0
IDLE_CHECKS_PER_LIMIT = 4
TURN_CHECK_S = 0.03
# Provisional wording (Q16_KEY_MUTE_THEN_THE_CALL_DIES): the user asked for "the ending speech", not for this text.
CALL_ENDED_LINE = "Voice call ended."
# Provisional (R82_HUNG_SPEECH_WORKER_HOLDS_THE_SWITCH_LOCK): long enough for the line, short enough for a start waiting on it.
CALL_ENDED_LINE_LIMIT_S = 3.0
REPO_DIR = Path(__file__).resolve().parents[2]
# Provisional: the models sit in this repo's git-ignored models\vc folder until the user settles where they belong (HUMAN.md).
MODULE_MODEL_DIR = REPO_DIR / "models" / "vc" / "whisper-tiny-int8-ov"
MODULE_SPEECH_DETECTOR_DIR = REPO_DIR / "models" / "vc" / "silero-vad"


@dataclass(slots=True, frozen=True)
class KeyStates:
    key_state: KeyState | None = None
    talk_key_state: KeyState | None = None
    esc_key_state: KeyState | None = None


class VoiceCall:
    def __init__(self, settings: VcSettings, speech: SpeechOut, listening: SpeechIn, key_states: KeyStates) -> None:
        self._settings = settings
        self.speech = speech
        self.listening = listening
        self._voice = VoiceSwitch()
        self._toggle_lock = asyncio.Lock()
        self._event_loop: asyncio.AbstractEventLoop | None = None
        self._idle_checker: asyncio.Task[None] | None = None
        self._talk_key_state = key_states.talk_key_state
        self._voice_key: VoiceKey | None = None
        voice_key_name: KeyName | None = None
        if key_states.key_state is not None:
            voice_key_name = resolve_voice_key(settings.voice_key)
            self._voice_key = VoiceKey(voice_key_name, key_states.key_state, self._on_key_gesture)
        self._ptt_key_name: KeyName | None = None
        if self._talk_key_state is not None:
            self._ptt_key_name = resolve_ptt_key(settings.ptt_key, voice_key_name)
            listening.use_talk_key(self._talk_key_state.is_down)
        self._esc_key: EscKey | None = None
        if key_states.esc_key_state is not None:
            self._esc_key = EscKey(key_states.esc_key_state, self._on_esc_press)

    async def start_up(self) -> None:
        self.speech.start()
        event_loop = asyncio.get_running_loop()
        self.listening.start(event_loop)
        self._event_loop = event_loop
        if self._voice_key is not None:
            self._voice_key.start()
            async with self._toggle_lock:
                self._show_voice_on_the_light()
        if self._esc_key is not None:
            self._esc_key.start()
        self._idle_checker = asyncio.create_task(self._switch_off_when_idle())

    async def shut_down(self) -> None:
        if self._idle_checker is not None:
            self._idle_checker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._idle_checker
        if self._esc_key is not None:
            self._esc_key.shutdown()
        if self._voice_key is not None:
            self._voice_key.shutdown()
        self.listening.shutdown()
        self.speech.shutdown()

    def status(self) -> dict[str, Any]:
        idle_s = self._voice.idle_for_s()
        return {
            "ok": True,
            "service": SERVICE_NAME,
            "toggle_on": self._voice.voice_on,
            "enabled_by_caller": self._voice.enabled_by_caller,
            "off_reason": self._voice.off_reason,
            "state": self._current_state(),
            "mode": self._voice.mode,
            "idle_s": None if idle_s is None else round(idle_s, 1),
            "voice_key": None if self._voice_key is None else self._voice_key.status(),
            "ptt_key": self._ptt_key_status(),
            "speaking": self.speech.speaking,
            "voice_worker": self.speech.worker_status(),
            **self.listening.status(),
        }

    async def start(self, request: StartRequest | None) -> dict[str, Any]:
        options = request or StartRequest()
        took_over_a_voice = await self._start_voice(options.mode)
        if took_over_a_voice:
            logger.info("A start took over the voice")
            await self._silence_for_takeover()
        return {"ok": True, "toggle_on": True, "mode": options.mode, "listening": self.listening.listening}

    async def toggle(self, request: ToggleRequest) -> dict[str, Any]:
        async with self._toggle_lock:
            return await self._switch_voice(request.on, "toggle")

    async def say(self, request: SayRequest) -> dict[str, Any]:
        self._voice.touch()
        if not self._voice.may_speak:
            raise ControllerError("VOICE_OFF", "Voice is switched off; switch it on with POST /start or POST /toggle {\"on\": true}.")
        if self._voice.voice_on:
            self.listening.reopen_failed_microphone()
        waited_s = await self._wait_for_turn_to_end()
        result = await asyncio.to_thread(self.speech.speak, request.text)
        self._voice.touch()
        answer: dict[str, Any] = {
            "ok": True,
            "outcome": result.outcome,
            "spoken_until_word": result.spoken_until_word,
            "spoken_s": result.spoken_s,
        }
        if result.loudest_level is not None:
            answer["loudest_level"] = result.loudest_level
        if result.stopped_by is not None:
            answer["stopped_by"] = result.stopped_by
        if waited_s is not None:
            answer["waited_s"] = round(waited_s, 2)
        return answer

    async def stop_speaking(self) -> dict[str, Any]:
        stopped = await asyncio.to_thread(self.speech.stop)
        return {"ok": True, "stopped": stopped, "speaking": self.speech.speaking}

    async def listen(self, http_request: Request, request: ListenRequest | None) -> dict[str, Any]:
        options = request or ListenRequest()
        self._voice.touch()
        if self._voice.voice_on:
            turn = await self.listening.listen(options.timeout_s, http_request.is_disconnected)
            self._voice.touch()
        else:
            turn = self.listening.take_heard_turn() or await self._turn_sent_before_the_key_mute(options.timeout_s)
        if isinstance(turn, str):
            return {"ok": True, "outcome": turn}
        answer: dict[str, Any] = {
            "ok": True,
            "outcome": "turn",
            "text": turn.text,
            "unclear": turn.unclear,
            "ended": turn.ended,
            "audio_s": turn.audio_s,
            "transcribe_s": turn.transcribe_s,
        }
        if turn.unclear_reason is not None:
            answer["unclear_reason"] = turn.unclear_reason
        interrupted = turn.interrupted
        if interrupted is not None:
            answer["interrupted"] = interrupted.to_payload()
        return answer

    def _busy(self) -> bool:
        return self.speech.speaking or self.listening.activity() is not None

    def _current_state(self) -> str:
        if not self._voice.voice_on:
            return "off"
        if self.speech.speaking:
            return "speaking"
        return self.listening.activity() or "idle"

    def _ptt_key_status(self) -> dict[str, Any] | None:
        if self._ptt_key_name is None or self._talk_key_state is None:
            return None
        return {"name": self._ptt_key_name.name, "down": self._talk_key_state.is_down()}

    async def _silence_for_takeover(self) -> None:
        try:
            await self._block_and_stop("a start took over")
        finally:
            if self._voice.may_speak:
                self.speech.allow_new_speech()

    async def _block_and_stop(self, reason: str) -> None:
        self.speech.block_new_speech()
        try:
            stopped = await asyncio.to_thread(self.speech.stop)
        except ControllerError as error:
            logger.warning("The voice could not be stopped (%s): %s", reason, error.message)
            return
        if stopped:
            logger.info("Stopped the voice: %s", reason)

    def _vc_handles_the_voice_key(self) -> bool:
        return self._voice.mode == "continuous"

    def _show_voice_on_the_light(self) -> None:
        if not self._vc_handles_the_voice_key():
            return
        self._set_the_light(self._voice.voice_on)

    def _show_the_start_on_the_light(self, mode: TurnMode) -> None:
        if mode == "ptt":
            self._set_the_light(False)
            return
        self._show_voice_on_the_light()

    def _set_the_light(self, on: bool) -> None:
        if self._voice_key is None:
            return
        try:
            self._voice_key.show_on_light(on)
        except Exception:
            logger.exception("The voice key's light could not be set")

    async def _switch_voice(self, on: bool, switched_by: OffReason) -> dict[str, Any]:
        was_on = self._voice.set_voice(on, switched_by)
        self._show_voice_on_the_light()
        if not on:
            if switched_by == "key":
                self.listening.mute_after_sending_the_turn()
            else:
                self.listening.mute()
            if not self._voice.may_speak:
                await self._block_and_stop("voice switched off")
            return {"ok": True, "toggle_on": False, "listening": self.listening.listening}
        if not was_on:
            self.speech.allow_new_speech()
            self.listening.unmute()
        return {"ok": True, "toggle_on": True, "listening": self.listening.listening}

    async def _flip_voice_for_the_key(self, gesture: Gesture) -> dict[str, Any] | None:
        async with self._toggle_lock:
            if not self._vc_handles_the_voice_key():
                logger.info("The voice key (%s) was pressed in push-to-talk mode; VC leaves the key and its light alone", gesture)
                return None
            if not self._voice.enabled_by_caller:
                self._show_voice_on_the_light()
                logger.info("The voice key (%s) was pressed with no call started by POST /start or POST /toggle; the voice stays off", gesture)
                return None
            return await self._switch_voice(not self._voice.voice_on, "key")

    async def _switch_off_if_idle(self) -> None:
        async with self._toggle_lock:
            if not self._voice.idle_too_long(self._busy(), self._settings.idle_s):
                return
            if self._voice.voice_on:
                logger.info("Voice switched off after %.0f s with no activity", self._settings.idle_s)
                await self._switch_voice(False, "idle")
                return
            logger.info("The call muted by the voice key ended after %.0f s with no listen or say", self._settings.idle_s)
            self._voice.end_muted_call()
            self.speech.block_new_speech()
            self._show_voice_on_the_light()
            # Spoken while holding the lock, so no start can open the microphone and turn this line into a barge-in; its own short limit keeps that wait short.
            await self._say_the_call_ended()

    async def _say_the_call_ended(self) -> None:
        try:
            await asyncio.to_thread(self.speech.speak_even_while_blocked, CALL_ENDED_LINE, CALL_ENDED_LINE_LIMIT_S)
        except ControllerError as error:
            logger.warning("The line saying the call ended could not be spoken: %s", error.message)

    async def _switch_off_when_idle(self) -> None:
        check_every_s = min(IDLE_CHECK_S, self._settings.idle_s / IDLE_CHECKS_PER_LIMIT)
        while True:
            await asyncio.sleep(check_every_s)
            try:
                await self._switch_off_if_idle()
            except Exception:
                logger.exception("The idle check failed")

    async def _start_voice(self, mode: TurnMode) -> bool:
        async with self._toggle_lock:
            could_speak = self._voice.may_speak
            was_on = self._voice.start(mode)
            self._show_the_start_on_the_light(mode)
            self.listening.take_over(mode)
            if not was_on:
                self.speech.allow_new_speech()
        return could_speak

    async def _wait_for_turn_to_end(self) -> float | None:
        # Accepted risk (R63_TURN_STARTING_JUST_AFTER_THE_CHECK_IS_TALKED_OVER): speech that starts within about 0.1 to 0.3 s after this check is not yet a turn, so VC speaks over it.
        if not self.listening.turn_in_progress:
            return None
        began = time.perf_counter()
        deadline = began + self._settings.say_wait_for_turn_s
        while self.listening.turn_in_progress and time.perf_counter() < deadline:
            await asyncio.sleep(TURN_CHECK_S)
        return time.perf_counter() - began

    async def _turn_sent_before_the_key_mute(self, timeout_s: float) -> HeardTurn | NoTurn:
        if self._voice.off_reason != "key":
            return "muted"
        all_transcribed = await self.listening.wait_for_turns_being_sent_or_transcribed(timeout_s)
        turn = self.listening.take_heard_turn()
        if turn is not None:
            return turn
        return "muted" if all_transcribed else "timeout"

    async def _follow_key_gesture(self, gesture: Gesture) -> None:
        answer = await self._flip_voice_for_the_key(gesture)
        if answer is None:
            return
        logger.info("The voice key (%s) switched the voice %s", gesture, "on" if answer["toggle_on"] else "off")

    def _on_key_gesture(self, gesture: Gesture) -> None:
        future = asyncio.run_coroutine_threadsafe(self._follow_key_gesture(gesture), self._event_loop)
        future.add_done_callback(_log_key_failure)

    async def _stop_the_voice_for_the_esc_key(self) -> None:
        try:
            stopped = await asyncio.to_thread(self.speech.stop_for_the_esc_key)
        except ControllerError as error:
            logger.warning("The voice could not be stopped for the Esc key: %s", error.message)
            return
        if stopped:
            logger.info("Stopped the voice: the Esc key")

    def _on_esc_press(self) -> None:
        if not self.speech.speaking:
            return
        future = asyncio.run_coroutine_threadsafe(self._stop_the_voice_for_the_esc_key(), self._event_loop)
        future.add_done_callback(_log_esc_failure)


def _log_key_failure(future: concurrent.futures.Future[None]) -> None:
    error = future.exception()
    if error is not None:
        logger.error("The voice key's toggle failed: %s", error)


def _log_esc_failure(future: concurrent.futures.Future[None]) -> None:
    error = future.exception()
    if error is not None:
        logger.error("The Esc key's stop failed: %s", error)


def build_vc_settings(app_settings: ControllerSettings) -> VcSettings:
    own_settings = VcSettings.from_env()
    model_dir = MODULE_MODEL_DIR if own_settings.model_dir == DEFAULT_MODEL_DIR else own_settings.model_dir
    speech_detector_dir = MODULE_SPEECH_DETECTOR_DIR if own_settings.speech_detector_dir == DEFAULT_SPEECH_DETECTOR_DIR else own_settings.speech_detector_dir
    return dataclasses.replace(
        own_settings,
        host=app_settings.host,
        port=app_settings.port,
        model_dir=model_dir,
        speech_detector_dir=speech_detector_dir,
    )


def read_windows_keys(settings: VcSettings) -> KeyStates:
    voice_key = resolve_voice_key(settings.voice_key)
    ptt_key = resolve_ptt_key(settings.ptt_key, voice_key)
    key_state = WindowsKeyState(voice_key.code)
    talk_key_state = WindowsKeyState(ptt_key.code)
    esc_key_state = WindowsKeyState(ESC_KEY_CODE)
    return KeyStates(key_state=key_state, talk_key_state=talk_key_state, esc_key_state=esc_key_state)


def create_voice_call(settings: VcSettings, key_states: KeyStates) -> VoiceCall:
    speech = SpeechOut(settings)
    listening = SpeechIn(settings, speech)
    return VoiceCall(settings, speech, listening, key_states)


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    error = ControllerError("INVALID_REQUEST", _describe_validation_errors(exc))
    return JSONResponse(status_code=422, content=error.to_payload())


async def controller_error_handler(request: Request, exc: ControllerError) -> JSONResponse:
    return JSONResponse(exc.to_payload())


async def internal_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s", request.url.path)
    error = ControllerError("CONTROLLER_INTERNAL_ERROR", str(exc))
    return JSONResponse(error.to_payload())


def _describe_validation_errors(exc: RequestValidationError) -> str:
    parts = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        parts.append(f"{location}: {error.get('msg')}")
    return "; ".join(parts)


class VcModule:
    name = "vc"
    label = "VC"
    prefix = "/vc"
    requires_auth = False
    exception_handlers: Mapping[type[Exception], ExceptionHandler] = {
        RequestValidationError: validation_exception_handler,
        ControllerError: controller_error_handler,
        Exception: internal_error_handler,
    }
    middleware: Sequence[Middleware] = ()

    def __init__(
        self,
        build_settings: Callable[[ControllerSettings], VcSettings] = build_vc_settings,
        read_keys: Callable[[VcSettings], KeyStates] = read_windows_keys,
        create_call: Callable[[VcSettings, KeyStates], VoiceCall] = create_voice_call,
    ) -> None:
        self._build_settings = build_settings
        self._read_keys = read_keys
        self._create_call = create_call
        self._call: VoiceCall | None = None

    @property
    def call(self) -> VoiceCall:
        if self._call is None:
            raise RuntimeError("VC is not started.")
        return self._call

    def build_router(self, settings: ControllerSettings) -> APIRouter:
        router = APIRouter()

        @router.get("/health", response_model=HealthResponse)
        async def health() -> HealthResponse:
            return HealthResponse(status="ok", service=SERVICE_NAME)

        @router.get("/status")
        async def status() -> dict[str, Any]:
            return self.call.status()

        @router.post("/start")
        async def start(request: StartRequest | None = None) -> dict[str, Any]:
            return await self.call.start(request)

        @router.post("/toggle")
        async def toggle(request: ToggleRequest) -> dict[str, Any]:
            return await self.call.toggle(request)

        @router.post("/say")
        async def say(request: SayRequest) -> dict[str, Any]:
            return await self.call.say(request)

        @router.post("/stop-speaking")
        async def stop_speaking() -> dict[str, Any]:
            return await self.call.stop_speaking()

        @router.post("/listen")
        async def listen(http_request: Request, request: ListenRequest | None = None) -> dict[str, Any]:
            return await self.call.listen(http_request, request)

        return router

    async def start(self, settings: ControllerSettings) -> None:
        vc_settings = self._build_settings(settings)
        key_states = self._read_keys(vc_settings)
        call = self._create_call(vc_settings, key_states)
        await call.start_up()
        self._call = call

    async def stop(self) -> None:
        call = self._call
        if call is None:
            return
        self._call = None
        await call.shut_down()
