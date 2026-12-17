from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from computer_controller.modules.cc.camera_worker import WORKER_SCRIPT, PipedWorkerProcess, powershell_worker_command

pytestmark = pytest.mark.camera_worker

CLIP_FRAMES_HARNESS = Path(__file__).resolve().parent / "clip_frames_harness.ps1"


def test_the_real_worker_starts_and_answers_ping_without_touching_the_camera() -> None:
    process = PipedWorkerProcess(powershell_worker_command("Integrated Webcam"))
    try:
        ready = json.loads(process.read_line())
        process.send(json.dumps({"command": "ping", "id": "p1"}))
        pong = json.loads(process.read_line())
        process.send("not json")
        complaint = json.loads(process.read_line())
    finally:
        process.kill()

    assert ready == {"event": "ready", "id": None}
    assert pong == {"event": "pong", "id": "p1"}
    assert complaint["event"] == "error"


def test_the_real_worker_extracts_jpeg_frames_from_an_mp4_file_without_the_camera(tmp_path: Path) -> None:
    command = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(CLIP_FRAMES_HARNESS),
        "-WorkerPath",
        str(WORKER_SCRIPT),
        "-OutFolder",
        str(tmp_path),
    ]
    completed = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    assert completed.returncode == 0, completed.stderr
    last_line = completed.stdout.strip().splitlines()[-1]
    frames = json.loads(last_line)

    first_frame_bytes = Path(frames[0]["path"]).read_bytes()
    assert len(frames) == 2
    assert first_frame_bytes[:3] == b"\xff\xd8\xff"
    assert [(frame["width"], frame["height"]) for frame in frames] == [(320, 240), (320, 240)]
    assert [frame["at_s"] for frame in frames] == pytest.approx([0.5, 1.5], abs=0.05)
    first_red, first_green, first_blue = frames[0]["centre_rgb"]
    assert first_red > 180 and first_green < 70 and first_blue < 70
    second_red, second_green, second_blue = frames[1]["centre_rgb"]
    assert second_blue > 180 and second_red < 70 and second_green < 70
