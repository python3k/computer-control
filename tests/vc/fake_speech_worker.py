from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass, field

WORD_AUDIO_MS = 400
PAUSE_LIMIT_S = 3.0


@dataclass(slots=True, frozen=True)
class FakeBehaviour:
    pause_after_words: int | None = None
    never_ends: bool = False
    noise_lines: tuple[str, ...] = ()
    send_fails_on: frozenset[str] = frozenset()
    queued: bool = False
    word_delay_s: float = 0.0
    word_after_stop: bool = False


class FakeWorkerProcess:
    """Speaks nothing: answers the speech worker's line protocol with scripted events.

    With pause_after_words set, an utterance stops after that many words and waits until
    it is released or stopped (or PAUSE_LIMIT_S passes), so a test can stop it at a known word.
    With never_ends set, it reports the words but never sends done or cancelled, even on stop.
    With queued set, one speaker thread speaks the texts one after another, as the Windows voice does.
    With word_after_stop set, a stopped utterance reports one more word before it is cancelled, as the Windows
    voice can when the stop arrives mid-word.
    """

    def __init__(self, behaviour: FakeBehaviour, exits_at_start: bool = False) -> None:
        self._behaviour = behaviour
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._work: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self._alive = True
        self._stop_requested = threading.Event()
        self._release = threading.Event()
        self.paused = threading.Event()
        self.commands: list[str] = []
        for noise_line in behaviour.noise_lines:
            self._lines.put(noise_line)
        self._emit({"event": "ready", "id": None})
        if behaviour.queued:
            speaker = threading.Thread(target=self._speak_in_order, daemon=True)
            speaker.start()
        if exits_at_start:
            self.die()

    def send(self, line: str) -> None:
        if not self._alive:
            raise BrokenPipeError("fake worker is dead")
        command = line.split(" ", 1)[0]
        if command in self._behaviour.send_fails_on:
            raise BrokenPipeError(f"fake worker refuses {command}")
        self.commands.append(line)
        if line == "stop":
            self._stop_requested.set()
            return
        _, utterance_id, text = line.split(" ", 2)
        if self._behaviour.queued:
            self._work.put((utterance_id, text))
            return
        self._stop_requested.clear()
        thread = threading.Thread(target=self._speak, args=(utterance_id, text), daemon=True)
        thread.start()

    def read_line(self) -> str | None:
        return self._lines.get()

    def is_alive(self) -> bool:
        return self._alive

    def kill(self) -> None:
        self.die()

    def die(self) -> None:
        self._alive = False
        self._lines.put(None)
        self._work.put(None)

    def release(self) -> None:
        self._release.set()

    def _speak_in_order(self) -> None:
        while True:
            item = self._work.get()
            if item is None:
                return
            utterance_id, text = item
            if self._stop_requested.is_set():
                self._emit({"event": "cancelled", "id": utterance_id})
            else:
                self._speak(utterance_id, text)
            if self._work.empty():
                self._stop_requested.clear()

    def _speak(self, utterance_id: str, text: str) -> None:
        self._emit({"event": "started", "id": utterance_id})
        if self._behaviour.pause_after_words == 0:
            self.paused.set()
            self._wait_for_release_or_stop()
            if self._stop_requested.is_set():
                self._emit({"event": "cancelled", "id": utterance_id})
                return
        position = 0
        words = text.split()
        for number, word in enumerate(words, start=1):
            if self._behaviour.word_delay_s:
                time.sleep(self._behaviour.word_delay_s)
            self._emit_word(utterance_id, word, number, position)
            position += len(word) + 1
            if number == self._behaviour.pause_after_words:
                self.paused.set()
                self._wait_for_release_or_stop()
            if self._stop_requested.is_set() and not self._behaviour.never_ends:
                if self._behaviour.word_after_stop and number < len(words):
                    self._emit_word(utterance_id, words[number], number + 1, position)
                self._emit({"event": "cancelled", "id": utterance_id})
                return
        self.paused.set()
        if not self._behaviour.never_ends:
            self._emit({"event": "done", "id": utterance_id})

    def _wait_for_release_or_stop(self) -> None:
        deadline = time.monotonic() + PAUSE_LIMIT_S
        while not self._release.is_set() and not self._stop_requested.is_set() and self._alive:
            if time.monotonic() >= deadline:
                return
            self._release.wait(0.01)

    def _emit_word(self, utterance_id: str, word: str, number: int, position: int) -> None:
        self._emit({"event": "word", "id": utterance_id, "text": word, "audio_ms": number * WORD_AUDIO_MS, "char_position": position})

    def _emit(self, event: dict) -> None:
        if self._alive:
            self._lines.put(json.dumps(event))


@dataclass(slots=True)
class FakeWorkerLauncher:
    behaviour: FakeBehaviour = field(default_factory=FakeBehaviour)
    launch_fails_on: frozenset[int] = frozenset()
    quick_exit_on: frozenset[int] = frozenset()
    hold_launch_on: int | None = None
    attempts: int = 0
    launched: list[FakeWorkerProcess] = field(default_factory=list)
    launched_event: threading.Condition = field(default_factory=threading.Condition)
    held_launch_entered: threading.Event = field(default_factory=threading.Event)
    held_launch_release: threading.Event = field(default_factory=threading.Event)

    def __call__(self) -> FakeWorkerProcess:
        self.attempts += 1
        if self.attempts in self.launch_fails_on:
            raise RuntimeError(f"fake launch {self.attempts} fails")
        if self.attempts == self.hold_launch_on:
            self.held_launch_entered.set()
            self.held_launch_release.wait(5)
        exits_at_start = self.attempts in self.quick_exit_on
        process = FakeWorkerProcess(self.behaviour, exits_at_start=exits_at_start)
        with self.launched_event:
            self.launched.append(process)
            self.launched_event.notify_all()
        return process

    @property
    def current(self) -> FakeWorkerProcess:
        return self.launched[-1]

    def wait_for_launch_count(self, count: int, timeout_s: float = 5.0) -> bool:
        with self.launched_event:
            return self.launched_event.wait_for(lambda: len(self.launched) >= count, timeout_s)
