from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

from .config import ControllerSettings
from .errors import ControllerError

logger = logging.getLogger(__name__)

WORKER_SCRIPT = Path(__file__).resolve().parent / "speech_worker.ps1"
WORKER_EXITED = "worker_exited"
FAILING_AFTER_QUICK_EXITS = 3
MAX_BACKOFF_EXPONENT = 30

Outcome = Literal["finished", "interrupted"]
# Provisional name and value (V34_ESC_STOPS_THE_VOICE): the smallest way for a caller to tell the user's Esc apart.
StopCause = Literal["esc"]


class WorkerProcess(Protocol):
    def send(self, line: str) -> None: ...

    def read_line(self) -> str | None: ...

    def is_alive(self) -> bool: ...

    def kill(self) -> None: ...


class PipedWorkerProcess:
    def __init__(self, command: list[str]) -> None:
        self._process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def send(self, line: str) -> None:
        self._process.stdin.write(line + "\n")
        self._process.stdin.flush()

    def read_line(self) -> str | None:
        line = self._process.stdout.readline()
        if line == "":
            return None
        return line.rstrip("\r\n")

    def is_alive(self) -> bool:
        return self._process.poll() is None

    def kill(self) -> None:
        self._process.kill()


class PowerShellWorkerProcess(PipedWorkerProcess):
    def __init__(self, silent: bool = False, voice_volume: int | None = None, voice_rate: int | None = None) -> None:
        command = powershell_worker_command(silent, voice_volume, voice_rate)
        super().__init__(command)


def powershell_worker_command(silent: bool, voice_volume: int | None, voice_rate: int | None) -> list[str]:
    command = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(WORKER_SCRIPT),
    ]
    if silent:
        command.append("-Silent")
    if voice_volume is not None:
        command.append(f"-VoiceVolume:{voice_volume}")
    if voice_rate is not None:
        command.append(f"-VoiceRate:{voice_rate}")
    return command


@dataclass(slots=True, frozen=True)
class Interruption:
    spoken_until_word: str | None
    spoken_s: float
    loudest_level: int

    def to_payload(self) -> dict[str, Any]:
        return {
            "spoken_until_word": self.spoken_until_word,
            "spoken_s": self.spoken_s,
            "loudest_level": self.loudest_level,
        }


@dataclass(slots=True, frozen=True)
class SpeechResult:
    outcome: Outcome
    spoken_until_word: str | None
    spoken_s: float
    loudest_level: int | None = None
    stopped_by: StopCause | None = None


@dataclass(slots=True)
class _Utterance:
    utterance_id: str
    limit_s: float
    started_at: float | None = None
    last_word: str | None = None
    last_word_audio_ms: int = 0
    end_event: str | None = None
    interruption: Interruption | None = None
    stopped_by: StopCause | None = None
    started_or_ended: threading.Event = field(default_factory=threading.Event)
    ended: threading.Event = field(default_factory=threading.Event)

    @property
    def spoken_s(self) -> float:
        return round(self.last_word_audio_ms / 1000, 2) if self.last_word is not None else 0.0

    def start(self) -> None:
        self.started_at = time.monotonic()
        self.started_or_ended.set()

    def end(self, end_event: str) -> None:
        self.end_event = end_event
        self.ended.set()
        self.started_or_ended.set()

    def result(self) -> SpeechResult:
        if self.end_event == "done":
            return SpeechResult(outcome="finished", spoken_until_word=self.last_word, spoken_s=self.spoken_s)
        interruption = self.interruption
        if interruption is None:
            return SpeechResult(outcome="interrupted", spoken_until_word=self.last_word, spoken_s=self.spoken_s, stopped_by=self.stopped_by)
        return SpeechResult(
            outcome="interrupted",
            spoken_until_word=interruption.spoken_until_word,
            spoken_s=interruption.spoken_s,
            loudest_level=interruption.loudest_level,
            stopped_by=self.stopped_by,
        )


class SpeechOut:
    """Owns the one long-running speech worker process and the utterances sent to it.

    A reader thread turns the worker's JSON event lines into utterance state, and starts a
    new worker, with a growing delay, when the current one exits.
    """

    def __init__(
        self,
        settings: ControllerSettings,
        launch: Callable[[], WorkerProcess] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._launch = launch or self._launch_powershell_worker
        self._sleep = sleep
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._interrupted_at_level: int | None = None
        self._release_mark_when_silent = False
        self._new_speech_blocked = False
        self._went_silent_at: float | None = None
        self._pending: dict[str, _Utterance] = {}
        self._answers_begun = 0
        self._next_number = 0
        self._process: WorkerProcess | None = None
        self._launched_at = 0.0
        self._reader: threading.Thread | None = None
        self._shutting_down = False
        self._quick_exits = 0
        self._backoff_steps = 0
        self._last_exit_at: str | None = None
        self.restarts = 0

    def start(self) -> None:
        self._process = self._launch()
        self._launched_at = time.monotonic()
        self._reader = threading.Thread(target=self._read_events, name="speech-worker-reader", daemon=True)
        self._reader.start()

    def _launch_powershell_worker(self) -> WorkerProcess:
        return PowerShellWorkerProcess(voice_volume=self._settings.voice_volume, voice_rate=self._settings.voice_rate)

    def shutdown(self) -> None:
        self._shutting_down = True
        process = self._process
        if process is not None:
            process.kill()

    @property
    def worker_alive(self) -> bool:
        process = self._process
        return process is not None and process.is_alive()

    @property
    def speaking(self) -> bool:
        with self._lock:
            return bool(self._pending)

    @property
    def answers_begun(self) -> int:
        with self._lock:
            return self._answers_begun

    def worker_status(self) -> dict[str, Any]:
        return {
            "alive": self.worker_alive,
            "restarts": self.restarts,
            "last_exit_at": self._last_exit_at,
            "failing": self._failing(),
        }

    def speak(self, text: str) -> SpeechResult:
        return self._speak(text, may_be_held_back=True, within_s=None)

    def speak_even_while_blocked(self, text: str, within_s: float) -> SpeechResult:
        return self._speak(text, may_be_held_back=False, within_s=within_s)

    def _speak(self, text: str, may_be_held_back: bool, within_s: float | None) -> SpeechResult:
        process = self._require_worker()
        single_line_text = " ".join(text.split())
        limit_s = self._say_limit_s(single_line_text)
        utterance, queued_ahead_s = self._register_utterance(limit_s)
        with self._send_lock:
            if may_be_held_back and self._cancel_if_held_back(utterance):
                return utterance.result()
            try:
                process.send(f"speak {utterance.utterance_id} {single_line_text}")
            except OSError as exc:
                self._release([utterance])
                raise ControllerError("ENGINE_NOT_READY", f"The speech worker did not accept the text ({exc}); it is being restarted.") from exc
        if within_s is None:
            start_bound_s = queued_ahead_s + self._settings.say_timeout_base_s
            ended_in_time = self._wait_for_end(utterance, start_bound_s)
            too_late = f"The voice did not start within {start_bound_s:.0f} s or did not finish within {limit_s:.0f} s of starting"
        else:
            ended_in_time = utterance.ended.wait(within_s)
            too_late = f"The voice did not finish within {within_s:.0f} s"
        if not ended_in_time and not utterance.ended.is_set():
            logger.warning("Voice did not finish %s in time; killing the speech worker", utterance.utterance_id)
            self._kill_and_release(process, [utterance])
            raise ControllerError("ENGINE_NOT_READY", f"{too_late}; the speech worker is being restarted.")
        if utterance.end_event == WORKER_EXITED:
            raise ControllerError("ENGINE_NOT_READY", "The speech worker exited while speaking; it is being restarted.")
        return utterance.result()

    def stop(self) -> bool:
        return self._stop(stopped_by=None)

    def stop_for_the_esc_key(self) -> bool:
        return self._stop(stopped_by="esc")

    def _stop(self, stopped_by: StopCause | None) -> bool:
        try:
            return self._stop_all(stopped_by)
        finally:
            with self._lock:
                self._release_mark_when_silent = True
                self._release_mark_if_silent()

    def block_new_speech(self) -> None:
        with self._lock:
            self._new_speech_blocked = True

    def allow_new_speech(self) -> None:
        with self._lock:
            self._new_speech_blocked = False

    def stop_all_and_block(self) -> bool:
        self.block_new_speech()
        return self.stop()

    def note_interruption(self, loudest_level: int) -> Interruption | None:
        with self._lock:
            waiting = list(self._pending.values())
            if not waiting:
                return None
            for utterance in waiting:
                utterance.interruption = Interruption(utterance.last_word, utterance.spoken_s, loudest_level)
            self._interrupted_at_level = loudest_level
            self._release_mark_when_silent = False
        return waiting[0].interruption

    def silent_for_s(self) -> float | None:
        with self._lock:
            if self._pending or self._went_silent_at is None:
                return None
            return time.monotonic() - self._went_silent_at

    def _stop_all(self, stopped_by: StopCause | None) -> bool:
        with self._lock:
            waiting = list(self._pending.values())
            if stopped_by is not None:
                for utterance in waiting:
                    utterance.stopped_by = stopped_by
        if not waiting:
            return False
        process = self._require_worker()
        with self._send_lock:
            try:
                process.send("stop")
            except OSError as exc:
                self._kill_and_release(process, waiting)
                raise ControllerError("ENGINE_NOT_READY", f"The speech worker did not accept the stop ({exc}); it was killed and is being restarted.") from exc
        if not self._wait_all(waiting, self._settings.stop_confirm_timeout_s):
            logger.warning("Voice did not confirm the stop; killing the speech worker")
            self._kill_and_release(process, waiting)
        return True

    def _cancel_if_held_back(self, utterance: _Utterance) -> bool:
        with self._lock:
            loudest_level = self._interrupted_at_level
            if loudest_level is None and not self._new_speech_blocked:
                return False
            if loudest_level is not None:
                utterance.interruption = Interruption(None, 0.0, loudest_level)
            self._pending.pop(utterance.utterance_id, None)
            self._note_if_silent()
        utterance.end("cancelled")
        return True

    def _note_if_silent(self) -> None:
        if not self._pending:
            self._went_silent_at = time.monotonic()
            self._release_mark_if_silent()

    def _release_mark_if_silent(self) -> None:
        if self._release_mark_when_silent and not self._pending:
            self._interrupted_at_level = None
            self._release_mark_when_silent = False

    def _say_limit_s(self, text: str) -> float:
        word_count = len(text.split())
        return self._settings.say_timeout_base_s + self._settings.say_timeout_per_word_s * word_count

    def _require_worker(self) -> WorkerProcess:
        process = self._process
        if process is None or not process.is_alive():
            raise ControllerError("ENGINE_NOT_READY", "The speech worker is not running; it is being restarted.")
        return process

    def _register_utterance(self, limit_s: float) -> tuple[_Utterance, float]:
        with self._lock:
            queued_ahead_s = sum(pending.limit_s for pending in self._pending.values())
            self._next_number += 1
            utterance = _Utterance(utterance_id=f"u{self._next_number}", limit_s=limit_s)
            if not self._pending:
                self._answers_begun += 1
            self._pending[utterance.utterance_id] = utterance
        return utterance, queued_ahead_s

    def _wait_for_end(self, utterance: _Utterance, start_bound_s: float) -> bool:
        if not utterance.started_or_ended.wait(start_bound_s):
            return False
        if utterance.ended.is_set():
            return True
        remaining_s = utterance.started_at + utterance.limit_s - time.monotonic()
        return utterance.ended.wait(max(0.0, remaining_s))

    def _kill_and_release(self, process: WorkerProcess, utterances: list[_Utterance]) -> None:
        try:
            process.kill()
        except OSError:
            logger.exception("Speech worker could not be killed")
        self._wait_all(utterances, self._settings.stop_confirm_timeout_s)
        self._release(utterances)

    def _release(self, utterances: list[_Utterance]) -> None:
        with self._lock:
            removed = [self._pending.pop(utterance.utterance_id, None) for utterance in utterances]
            if any(utterance is not None for utterance in removed):
                self._note_if_silent()
        for utterance in utterances:
            if not utterance.ended.is_set():
                utterance.end(WORKER_EXITED)

    @staticmethod
    def _wait_all(utterances: list[_Utterance], timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        for utterance in utterances:
            remaining_s = max(0.0, deadline - time.monotonic())
            if not utterance.ended.wait(remaining_s):
                return False
        return True

    def _failing(self) -> bool:
        if self._quick_exits < FAILING_AFTER_QUICK_EXITS:
            return False
        up_for_s = time.monotonic() - self._launched_at
        return not (self.worker_alive and up_for_s >= self._settings.worker_stable_after_s)

    def _read_events(self) -> None:
        while not self._shutting_down:
            try:
                self._read_one_event()
            except Exception:
                logger.exception("Speech worker event could not be handled")

    def _read_one_event(self) -> None:
        process = self._process
        line = process.read_line()
        if line is None:
            self._handle_worker_exit()
            return
        self._dispatch(line)

    def _handle_worker_exit(self) -> None:
        with self._lock:
            orphaned = list(self._pending.values())
            self._pending.clear()
            if orphaned:
                self._note_if_silent()
        for utterance in orphaned:
            utterance.end(WORKER_EXITED)
        self._last_exit_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        up_for_s = time.monotonic() - self._launched_at
        if up_for_s >= self._settings.worker_stable_after_s:
            self._quick_exits = 0
            self._backoff_steps = 0
        else:
            self._quick_exits += 1
        while not self._shutting_down:
            delay_s = self._next_restart_delay_s()
            logger.warning("Speech worker exited; restarting in %.1f s", delay_s)
            self._sleep(delay_s)
            if self._shutting_down:
                return
            try:
                process = self._launch()
            except Exception:
                logger.exception("Speech worker could not be started")
                self._quick_exits += 1
                continue
            self._process = process
            if self._shutting_down:
                process.kill()
                return
            self._launched_at = time.monotonic()
            self.restarts += 1
            return

    def _next_restart_delay_s(self) -> float:
        exponent = min(self._backoff_steps, MAX_BACKOFF_EXPONENT)
        growing_delay_s = self._settings.worker_restart_delay_s * 2**exponent
        self._backoff_steps = exponent + 1
        return min(growing_delay_s, self._settings.worker_restart_max_delay_s)

    def _dispatch(self, line: str) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("Speech worker sent a line that is not JSON: %r", line)
            return
        if not isinstance(event, dict):
            logger.warning("Speech worker sent JSON that is not an event object: %r", line)
            return
        name = event.get("event")
        if name == "error":
            logger.warning("Speech worker error: %s", event.get("message"))
            return
        with self._lock:
            utterance = self._pending.get(event.get("id"))
            if utterance is None:
                return
            if name == "started":
                utterance.start()
            elif name == "word":
                utterance.last_word = event.get("text")
                utterance.last_word_audio_ms = int(event.get("audio_ms", 0))
            elif name in ("done", "cancelled"):
                del self._pending[utterance.utterance_id]
                self._note_if_silent()
                utterance.end(name)
