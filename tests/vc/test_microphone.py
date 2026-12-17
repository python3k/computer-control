from __future__ import annotations

import numpy as np

from computer_controller.modules.vc.mic import describe_open_failure, loudness


def test_a_microphone_held_by_another_app_is_named_in_the_message() -> None:
    message = describe_open_failure(4)

    assert "another app holds the microphone" in message
    assert "MMRESULT 4" in message


def test_a_missing_microphone_is_named_in_the_message() -> None:
    message = describe_open_failure(2)

    assert "no microphone" in message


def test_an_unknown_failure_still_carries_its_code() -> None:
    message = describe_open_failure(99)

    assert "MMRESULT 99" in message


def test_loudness_is_the_root_mean_square_of_the_samples() -> None:
    assert loudness(np.array([300, -300, 300, -300], dtype=np.int16)) == 300.0
    assert loudness(np.zeros(0, dtype=np.int16)) == 0.0
