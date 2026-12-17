from __future__ import annotations

import asyncio
import logging
import queue
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal

import numpy as np

from .config import ControllerSettings
from .errors import ControllerError
from .mic import Microphone, WaveInMicrophone
from .models import TurnMode
from .speech_detector import SpeechDetector
from .speech_out import Interruption, SpeechOut
from .stt import SpeechToText, UnclearReason
from .turns import FinishedTurn, TurnDetector, TurnEnd, TurnSettings

logger = logging.getLogger(__name__)

_IDLE_WAIT_S = 0.1
DISCONNECT_POLL_S = 0.5
TRANSCRIBED_TURN_CHECK_S = 0.03

NoTurn = Literal["timeout", "abandoned", "taken_over", "muted"]
Activity = Literal["hearing", "transcribing", "listening"]


@dataclass(slots=True, frozen=True)
class QueuedFailure:
    error: ControllerError
    open_attempt: int


@dataclass(slots=True, frozen=True)
class MutedAfterSending:
    generation: int


@dataclass(slots=True, frozen=True)
class HeardTurn:
    text: str
    unclear: bool
    ended: TurnEnd
    audio_s: float
    transcribe_s: float
    interrupted: Interruption | None = None
    unclear_reason: UnclearReason | None = None


class AudioLoop:
    """The one thread that owns the microphone.

    It keeps the microphone open while listening is wanted, feeds every piece to one turn detector for as long
    as the microphone stays open, and hands finished turns on without waiting for them to be transcribed. Each
    piece is also scored by the speech detector, which starts afresh at each open, so a barge-in needs speech and
    not only loudness while the detector is ready. While the voice speaks, a barge-in found by the turn detector
    stops the voice from another thread, so reading never pauses, and the turn it started carries how far the
    voice got.

    `close_after_sending_the_turn` closes the microphone like a plain close, but first ends the turn being heard and
    hands it on, then calls `on_sent_and_closed` with the listen generation of that close, so the caller answers its
    waiting `listen` calls only once the sent turn is on its way.
    """

    def __init__(
        self,
        settings: ControllerSettings,
        open_microphone: Callable[[], Microphone],
        on_turn: Callable[[FinishedTurn, Interruption | None], None],
        on_failure: Callable[[ControllerError, int, int], None],
        on_open: Callable[[int], None],
        voice: SpeechOut | None = None,
        on_sent_and_closed: Callable[[int], None] | None = None,
        speech_detector: SpeechDetector | None = None,
    ) -> None:
        self._settings = settings
        self._speech_detector = speech_detector
        self._open_microphone = open_microphone
        self._on_turn = on_turn
        self._on_failure = on_failure
        self._on_open = on_open
        self._voice = voice
        self._wanted = threading.Event()
        self._want_lock = threading.Lock()
        self._want_generation = 0
        self._close_requests = 0
        self._open_attempts = 0
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self._detector: TurnDetector | None = None
        self._interruption: Interruption | None = None
        self._talk_key: Callable[[], bool] | None = None
        self._on_sent_and_closed = on_sent_and_closed
        self._send_before_close = False
        self._send_generation = 0
        self.push_to_talk = False
        self.mic_open = False
        self.last_error: str | None = None
        self.noise_steps = 0

    def use_talk_key(self, is_down: Callable[[], bool]) -> None:
        self._talk_key = is_down

    def close_after_sending_the_turn(self) -> None:
        with self._want_lock:
            self._send_before_close = True
            self._send_generation = self._want_generation
        self.want(False)

    def _send_turn_being_heard(self, detector: TurnDetector) -> None:
        with self._want_lock:
            send = self._send_before_close
        if not send:
            return
        turn = detector.end_turn_now()
        if turn is not None:
            logger.info("The voice key's mute sent the turn being heard (%.1f s)", turn.audio_s)
            self._hand_on(turn, detector)

    def _report_sent_and_closed(self) -> None:
        with self._want_lock:
            send = self._send_before_close
            generation = self._send_generation
            self._send_before_close = False
        if send and self._on_sent_and_closed is not None:
            self._on_sent_and_closed(generation)

    def _talk_key_down(self) -> bool | None:
        talk_key = self._talk_key
        if talk_key is None or not self.push_to_talk:
            return None
        return talk_key()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="audio-loop", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stopping.set()
        self._wanted.set()
        thread = self._thread
        if thread is not None:
            thread.join(2)

    def want(self, wanted: bool) -> int:
        with self._want_lock:
            if wanted:
                self._want_generation += 1
                self._wanted.set()
            else:
                self._close_requests += 1
                self._wanted.clear()
            return self._want_generation

    @property
    def turn_in_progress(self) -> bool:
        detector = self._detector
        return detector is not None and detector.turn_in_progress

    @property
    def turn_being_sent(self) -> bool:
        with self._want_lock:
            send = self._send_before_close
        # A send asked for after the loop already closed stays pending until the next open; without mic_open a muted listen would wait out its timeout for it.
        return send and self.mic_open

    @property
    def listening(self) -> bool:
        return self._wanted.is_set()

    def status(self) -> dict[str, Any]:
        detector = self._detector
        return {
            "open": self.mic_open,
            "turn_in_progress": self.turn_in_progress,
            "background_level": None if detector is None or detector.background_level is None else round(detector.background_level),
            "speech_threshold": None if detector is None or detector.speech_threshold is None else round(detector.speech_threshold),
            "last_error": self.last_error,
            "noise_steps": self.noise_steps,
            "barge_level": None if detector is None else round(detector.barge_level),
            "last_answer_loudest_level": None if detector is None or detector.last_answer_loudest_level is None else round(detector.last_answer_loudest_level),
        }

    def _voice_state(self) -> tuple[bool, bool, int]:
        voice = self._voice
        if voice is None:
            return False, False, 0
        speaking = voice.speaking
        silent_for_s = voice.silent_for_s()
        answers_begun = voice.answers_begun
        in_echo_tail = silent_for_s is not None and silent_for_s < self._settings.echo_tail_s
        return speaking, in_echo_tail, answers_begun

    def _run(self) -> None:
        while not self._stopping.is_set():
            if not self._wanted.wait(_IDLE_WAIT_S):
                continue
            if self._stopping.is_set():
                return
            self._listen_while_wanted()

    def _listen_while_wanted(self) -> None:
        with self._want_lock:
            wanted_since_generation = self._want_generation
            close_requests_at_open = self._close_requests
        self._open_attempts += 1
        open_attempt = self._open_attempts
        try:
            microphone = self._open_microphone()
        except ControllerError as error:
            self._fail(error, open_attempt, wanted_since_generation)
            return
        self.mic_open = True
        self.last_error = None
        self._on_open(open_attempt)
        turn_settings = TurnSettings.from_settings(self._settings)
        detector = TurnDetector(turn_settings)
        self._forget_what_the_speech_detector_heard()
        self._report_sent_and_closed()
        self._detector = detector
        _, _, answers_seen = self._voice_state()
        try:
            while not self._stopping.is_set() and self._wanted.is_set() and self._close_requests == close_requests_at_open:
                piece = microphone.read_piece()
                speaking, in_echo_tail, answers_begun = self._voice_state()
                new_answer = answers_begun != answers_seen
                answers_seen = answers_begun
                talk_key_down = self._talk_key_down()
                speech_score = self._score_speech(piece)
                turn = detector.feed(piece, speaking, in_echo_tail, new_answer, talk_key_down, speech_score)
                barge_in_loudest = detector.take_barge_in()
                if barge_in_loudest is not None:
                    self._stop_the_voice(barge_in_loudest)
                if turn is not None:
                    self._hand_on(turn, detector)
            self._send_turn_being_heard(detector)
        except ControllerError as error:
            self._fail(error, open_attempt)
        except Exception as exc:
            logger.exception("The audio loop failed while reading the microphone")
            self._fail(ControllerError("CONTROLLER_INTERNAL_ERROR", f"Listening failed: {exc}"), open_attempt)
        finally:
            self._detector = None
            self._interruption = None
            self._close(microphone)
            self._report_sent_and_closed()

    def _forget_what_the_speech_detector_heard(self) -> None:
        speech_detector = self._speech_detector
        if speech_detector is not None:
            speech_detector.reset()

    def _score_speech(self, piece: np.ndarray) -> float | None:
        speech_detector = self._speech_detector
        if speech_detector is None:
            return None
        return speech_detector.score(piece)

    def _stop_the_voice(self, loudest_level: float) -> None:
        voice = self._voice
        if voice is None:
            return
        self._interruption = voice.note_interruption(round(loudest_level))
        if self._interruption is None:
            logger.info("The user talked just after VC stopped (loudest %.0f); nothing left to stop", loudest_level)
            return
        logger.info("The user talked over VC (loudest %.0f); stopping the voice", loudest_level)
        stopper = threading.Thread(target=self._stop_voice, args=(voice,), name="voice-stop", daemon=True)
        stopper.start()

    @staticmethod
    def _stop_voice(voice: SpeechOut) -> None:
        try:
            voice.stop()
        except ControllerError as error:
            logger.warning("The voice could not be stopped for a barge-in: %s", error.message)

    def _hand_on(self, turn: FinishedTurn, detector: TurnDetector) -> None:
        interruption = None
        if turn.barged_in:
            interruption = self._interruption
            self._interruption = None
        if turn.ended == "noise":
            self.noise_steps += 1
            logger.info("Steady noise learned as the background (now %.0f); %.1f s of speech before it kept", detector.background_level, turn.audio_s)
            if turn.audio.size == 0:
                return
        self._on_turn(turn, interruption)

    def _close(self, microphone: Microphone) -> None:
        try:
            microphone.close()
        except Exception:
            logger.exception("The microphone could not be closed")
        self.mic_open = False

    def _fail(self, error: ControllerError, open_attempt: int, wanted_since_generation: int | None = None) -> None:
        logger.warning("Listening stopped: %s", error.message)
        self.last_error = error.message
        with self._want_lock:
            cutoff = self._want_generation if wanted_since_generation is None else wanted_since_generation
            if self._want_generation == cutoff:
                self._wanted.clear()
        self._on_failure(error, cutoff, open_attempt)


class SpeechIn:
    """Listening: the audio loop, one transcription thread, and the one queue of unread turns.

    The app decides whether the microphone is wanted (the voice is on) and passes each decision on here. Waiting
    `listen` calls and unread turns live on the event loop; the two threads hand results over with
    `call_soon_threadsafe`, so a turn is either given to a waiting call or kept, never lost between the two.
    """

    def __init__(
        self,
        settings: ControllerSettings,
        voice: SpeechOut | None = None,
        stt: SpeechToText | None = None,
        open_microphone: Callable[[], Microphone] = WaveInMicrophone,
        speech_detector: SpeechDetector | None = None,
    ) -> None:
        self._stt = stt or SpeechToText(settings)
        self._speech_detector = speech_detector or SpeechDetector(settings)
        self._audio_loop = AudioLoop(settings, open_microphone, self._queue_for_transcription, self._report_failure, self._report_open, voice, self._queue_muted_answer, self._speech_detector)
        self._finished_turns: queue.Queue[tuple[FinishedTurn, Interruption | None, int] | MutedAfterSending | None] = queue.Queue()
        self._transcriber: threading.Thread | None = None
        self._event_loop: asyncio.AbstractEventLoop | None = None
        self._starts = 0
        self._waiters: list[tuple[int, int, asyncio.Future[HeardTurn | NoTurn]]] = []
        self._unread: deque[HeardTurn | ControllerError | QueuedFailure] = deque()
        self._transcribing_lock = threading.Lock()
        self._transcribing = 0

    def start(self, event_loop: asyncio.AbstractEventLoop) -> None:
        self._event_loop = event_loop
        self._stt.start()
        self._speech_detector.start()
        self._audio_loop.start()
        self._transcriber = threading.Thread(target=self._transcribe_turns, name="transcriber", daemon=True)
        self._transcriber.start()

    def shutdown(self) -> None:
        self._audio_loop.shutdown()
        self._finished_turns.put(None)

    @property
    def listening(self) -> bool:
        return self._audio_loop.listening

    def status(self) -> dict[str, Any]:
        return {
            "listening": self.listening,
            "microphone": self._audio_loop.status(),
            "speech_to_text": self._stt.status(),
            "speech_detector": self._speech_detector.status(),
        }

    def take_over(self, mode: TurnMode) -> None:
        self._starts += 1
        self._unread.clear()
        for _, _, future in self._waiters:
            if not future.done():
                future.set_result("taken_over")
        self._audio_loop.push_to_talk = mode == "ptt"
        self._audio_loop.want(True)

    def use_talk_key(self, is_down: Callable[[], bool]) -> None:
        self._audio_loop.use_talk_key(is_down)

    def mute_after_sending_the_turn(self) -> None:
        if not self._audio_loop.mic_open:
            # Accepted risk (R131_ACCEPTED_RISK_UNDERSTATED): with the microphone not open, a waiting listen answers muted at once, ahead of a turn from before still being transcribed.
            self.mute()
            return
        self._audio_loop.close_after_sending_the_turn()

    def mute(self) -> None:
        for _, _, future in self._waiters:
            if not future.done():
                future.set_result("muted")
        self._audio_loop.want(False)

    def unmute(self) -> None:
        self._audio_loop.want(True)

    def activity(self) -> Activity | None:
        if self._audio_loop.turn_in_progress:
            return "hearing"
        with self._transcribing_lock:
            transcribing = self._transcribing > 0
        if transcribing:
            return "transcribing"
        for _, _, future in self._waiters:
            if not future.done():
                return "listening"
        return None

    @property
    def turn_in_progress(self) -> bool:
        return self._audio_loop.turn_in_progress

    async def wait_for_turns_being_sent_or_transcribed(self, limit_s: float) -> bool:
        event_loop = asyncio.get_running_loop()
        deadline = event_loop.time() + limit_s
        while self._turn_being_sent_or_transcribed():
            if event_loop.time() >= deadline:
                return False
            await asyncio.sleep(TRANSCRIBED_TURN_CHECK_S)
        # The transcriber hands a turn to the event loop before it counts the turn done; one more pass lets that hand-over run.
        await asyncio.sleep(0)
        return True

    def _turn_being_sent_or_transcribed(self) -> bool:
        if self._audio_loop.turn_in_progress or self._audio_loop.turn_being_sent:
            return True
        with self._transcribing_lock:
            return self._transcribing > 0

    def take_heard_turn(self) -> HeardTurn | None:
        for item in self._unread:
            if isinstance(item, QueuedFailure):
                continue
            self._unread.remove(item)
            return self._unwrap(item)
        return None

    def reopen_failed_microphone(self) -> None:
        if not self._audio_loop.listening:
            logger.info("Opening the microphone again before speaking, after it failed")
            self._audio_loop.want(True)

    async def listen(
        self,
        timeout_s: float,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> HeardTurn | NoTurn:
        if self._unread:
            return self._unwrap(self._unread.popleft())
        self._stt.require_ready()
        event_loop = asyncio.get_running_loop()
        future: asyncio.Future[HeardTurn | NoTurn] = event_loop.create_future()
        generation = self._audio_loop.want(True)
        waiter = (generation, self._starts, future)
        self._waiters.append(waiter)
        answered = False
        try:
            deadline = event_loop.time() + timeout_s
            while True:
                remaining_s = deadline - event_loop.time()
                if remaining_s <= 0:
                    return "timeout"
                await asyncio.wait({future}, timeout=min(DISCONNECT_POLL_S, remaining_s))
                if is_disconnected is not None and await is_disconnected():
                    logger.info("A listen call was abandoned by its client")
                    return "abandoned"
                if future.done():
                    answered = True
                    return future.result()
        finally:
            self._waiters.remove(waiter)
            self._pass_on_undelivered_turn(waiter, answered)

    def _pass_on_undelivered_turn(self, waiter: tuple[int, int, asyncio.Future[HeardTurn | NoTurn]], answered: bool) -> None:
        _, registered_at_start, future = waiter
        if not future.done():
            future.cancel()
            return
        if answered or future.cancelled():
            return
        item = self._undelivered_item(future)
        if item is None or registered_at_start != self._starts:
            return
        for _, _, other in reversed(self._waiters):
            if not other.done():
                self._settle(other, item)
                return
        self._unread.appendleft(item)

    @staticmethod
    def _undelivered_item(future: asyncio.Future[HeardTurn | NoTurn]) -> HeardTurn | ControllerError | None:
        error = future.exception()
        if error is not None:
            if isinstance(error, ControllerError) and error.code == "TRANSCRIPTION_FAILED":
                return error
            return None
        result = future.result()
        return result if isinstance(result, HeardTurn) else None

    @staticmethod
    def _settle(future: asyncio.Future[HeardTurn | NoTurn], item: HeardTurn | ControllerError) -> None:
        if isinstance(item, ControllerError):
            future.set_exception(item)
        else:
            future.set_result(item)

    @staticmethod
    def _unwrap(item: HeardTurn | ControllerError | QueuedFailure) -> HeardTurn:
        if isinstance(item, QueuedFailure):
            raise item.error
        if isinstance(item, ControllerError):
            raise item
        return item

    def _queue_for_transcription(self, turn: FinishedTurn, interruption: Interruption | None) -> None:
        with self._transcribing_lock:
            self._transcribing += 1
        heard_at_start = self._starts
        self._finished_turns.put((turn, interruption, heard_at_start))

    def _transcribe_turns(self) -> None:
        while True:
            item = self._finished_turns.get()
            if item is None:
                return
            if isinstance(item, MutedAfterSending):
                self._call_on_event_loop(self._answer_waiters_muted, item.generation)
                continue
            turn, interruption, heard_at_start = item
            self._stt.wait_until_loaded()
            heard = self._transcribe(turn, interruption)
            self._hand_over(heard, heard_at_start)
            with self._transcribing_lock:
                self._transcribing -= 1

    def _transcribe(self, turn: FinishedTurn, interruption: Interruption | None) -> HeardTurn | ControllerError:
        try:
            transcript = self._stt.transcribe(turn.audio, turn.speech_threshold, turn.push_to_talk)
        except ControllerError as error:
            return self._with_interruption(error, interruption)
        except Exception as exc:
            logger.exception("Whisper failed on a %.1f s turn", turn.audio_s)
            error = ControllerError("TRANSCRIPTION_FAILED", f"Whisper failed on this {turn.audio_s:.1f} s turn ({exc}); ask the user to say it again.")
            return self._with_interruption(error, interruption)
        return HeardTurn(
            text=transcript.text,
            unclear=transcript.unclear,
            ended=turn.ended,
            audio_s=round(turn.audio_s, 2),
            transcribe_s=transcript.transcribe_s,
            interrupted=interruption,
            unclear_reason=transcript.unclear_reason,
        )

    @staticmethod
    def _with_interruption(error: ControllerError, interruption: Interruption | None) -> ControllerError:
        if interruption is None:
            return error
        details = {"interrupted": interruption.to_payload()}
        return ControllerError(error.code, error.message, details)

    def _queue_muted_answer(self, generation: int) -> None:
        self._finished_turns.put(MutedAfterSending(generation))

    def _answer_waiters_muted(self, generation: int) -> None:
        for registered_at, _, future in self._waiters:
            if registered_at <= generation and not future.done():
                future.set_result("muted")

    def _hand_over(self, item: HeardTurn | ControllerError, heard_at_start: int) -> None:
        self._call_on_event_loop(self._deliver, item, heard_at_start)

    def _report_failure(self, error: ControllerError, generation: int, open_attempt: int) -> None:
        self._call_on_event_loop(self._fail_waiters, error, generation, open_attempt)

    def _report_open(self, open_attempt: int) -> None:
        self._call_on_event_loop(self._drop_failures_older_than, open_attempt)

    def _drop_failures_older_than(self, open_attempt: int) -> None:
        kept = [item for item in self._unread if not (isinstance(item, QueuedFailure) and item.open_attempt < open_attempt)]
        self._unread = deque(kept)

    def _call_on_event_loop(self, callback: Callable[..., None], *arguments: Any) -> None:
        event_loop = self._event_loop
        if event_loop is None or event_loop.is_closed():
            logger.warning("Listening result dropped: the service is shutting down")
            return
        event_loop.call_soon_threadsafe(callback, *arguments)

    def _deliver(self, item: HeardTurn | ControllerError, heard_at_start: int) -> None:
        if heard_at_start != self._starts:
            logger.info("A turn heard before the last start finished transcribing after it; it is dropped")
            return
        for _, _, future in reversed(self._waiters):
            if future.done():
                continue
            self._settle(future, item)
            return
        self._unread.append(item)

    def _fail_waiters(self, error: ControllerError, generation: int, open_attempt: int) -> None:
        if not self._waiters:
            self._keep_failure_for_next_listen(error, open_attempt)
            return
        for registered_at, _, future in self._waiters:
            if registered_at <= generation and not future.done():
                future.set_exception(error)

    def _keep_failure_for_next_listen(self, error: ControllerError, open_attempt: int) -> None:
        kept = [item for item in self._unread if not isinstance(item, QueuedFailure)]
        kept.append(QueuedFailure(error, open_attempt))
        self._unread = deque(kept)
