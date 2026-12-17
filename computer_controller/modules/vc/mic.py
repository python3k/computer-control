from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Protocol

import numpy as np

from .errors import ControllerError

SAMPLE_RATE = 16000
PIECE_MS = 30
PIECE_SAMPLES = SAMPLE_RATE * PIECE_MS // 1000

_BUFFER_COUNT = 8
_WAVE_MAPPER = 0xFFFFFFFF
_WAVE_FORMAT_PCM = 1
_WHDR_DONE = 0x00000001
_POLL_S = 0.003
_SILENT_DEVICE_LIMIT_S = 2.0

_MMSYSERR_BADDEVICEID = 2
_MMSYSERR_ALLOCATED = 4
_MMSYSERR_NODRIVER = 6
_MMSYSERR_NOMEM = 7
_OPEN_FAILURE_REASONS = {
    _MMSYSERR_BADDEVICEID: "no microphone is connected or enabled",
    _MMSYSERR_ALLOCATED: "another app holds the microphone",
    _MMSYSERR_NODRIVER: "the microphone has no driver",
    _MMSYSERR_NOMEM: "Windows could not allocate the microphone",
}

_winmm = ctypes.WinDLL("winmm")


class _WaveFormat(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WaveHeader(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


class Microphone(Protocol):
    def read_piece(self) -> np.ndarray: ...

    def close(self) -> None: ...


def loudness(samples: np.ndarray) -> float:
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))


def frame_levels(audio: np.ndarray) -> np.ndarray:
    frame_count = audio.size // PIECE_SAMPLES
    frames = audio[:frame_count * PIECE_SAMPLES].astype(np.float32).reshape(frame_count, PIECE_SAMPLES)
    return np.sqrt(np.mean(frames**2, axis=1))


def describe_open_failure(result: int) -> str:
    reason = _OPEN_FAILURE_REASONS.get(result, "Windows refused to open it")
    return f"The microphone could not be opened: {reason} (waveInOpen MMRESULT {result})."


class WaveInMicrophone:
    """The default Windows microphone, opened on creation, read as 30 ms pieces of 16 kHz mono int16 audio."""

    def __init__(self) -> None:
        self._handle = ctypes.c_void_p()
        self._buffers = [ctypes.create_string_buffer(PIECE_SAMPLES * 2) for _ in range(_BUFFER_COUNT)]
        self._headers = [_WaveHeader() for _ in range(_BUFFER_COUNT)]
        self._next = 0
        self._closed = False
        wave_format = _WaveFormat(_WAVE_FORMAT_PCM, 1, SAMPLE_RATE, SAMPLE_RATE * 2, 2, 16, 0)
        result = _winmm.waveInOpen(ctypes.byref(self._handle), _WAVE_MAPPER, ctypes.byref(wave_format), 0, 0, 0)
        if result != 0:
            raise ControllerError("MIC_NOT_AVAILABLE", describe_open_failure(result))
        try:
            for buffer, header in zip(self._buffers, self._headers):
                header.lpData = ctypes.cast(buffer, ctypes.c_void_p)
                header.dwBufferLength = len(buffer)
                self._check(_winmm.waveInPrepareHeader(self._handle, ctypes.byref(header), ctypes.sizeof(header)), "waveInPrepareHeader")
                self._check(_winmm.waveInAddBuffer(self._handle, ctypes.byref(header), ctypes.sizeof(header)), "waveInAddBuffer")
            self._check(_winmm.waveInStart(self._handle), "waveInStart")
        except ControllerError:
            self.close()
            raise

    def read_piece(self) -> np.ndarray:
        header = self._headers[self._next]
        deadline = time.monotonic() + _SILENT_DEVICE_LIMIT_S
        while not header.dwFlags & _WHDR_DONE:
            if time.monotonic() > deadline:
                raise ControllerError("MIC_NOT_AVAILABLE", f"The microphone stopped delivering audio for {_SILENT_DEVICE_LIMIT_S:.0f} s.")
            time.sleep(_POLL_S)
        data = ctypes.string_at(header.lpData, header.dwBytesRecorded)
        header.dwFlags &= ~_WHDR_DONE
        self._check(_winmm.waveInAddBuffer(self._handle, ctypes.byref(header), ctypes.sizeof(header)), "waveInAddBuffer")
        self._next = (self._next + 1) % _BUFFER_COUNT
        return np.frombuffer(data, dtype=np.int16).copy()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _winmm.waveInReset(self._handle)
        for header in self._headers:
            _winmm.waveInUnprepareHeader(self._handle, ctypes.byref(header), ctypes.sizeof(header))
        _winmm.waveInClose(self._handle)

    @staticmethod
    def _check(result: int, call: str) -> None:
        if result != 0:
            raise ControllerError("MIC_NOT_AVAILABLE", f"The microphone failed in {call} (MMRESULT {result}).")
