from __future__ import annotations

import re
from pathlib import Path

import pytest

from computer_controller.settings import (
    CONFIG_FILE,
    DEFAULT_AUTO_MUTE_AFTER_S,
    read_configured_auto_mute_after_s,
    read_configured_end_of_turn_pause,
    read_configured_speech_to_text_model,
)


def write_config(tmp_path: Path, text: str) -> Path:
    config_file = tmp_path / "computer-controller.json"
    config_file.write_text(text, encoding="utf-8")
    return config_file


def test_the_end_of_turn_pause_is_read_from_the_voice_section(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"port": 8890, "voice": {"end_of_turn_pause_s": 1.0}}')

    pause_s = read_configured_end_of_turn_pause(config_file)

    assert pause_s == 1.0


def test_a_whole_number_pause_is_read_as_seconds(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"voice": {"end_of_turn_pause_s": 2}}')

    pause_s = read_configured_end_of_turn_pause(config_file)

    assert pause_s == 2.0


@pytest.mark.parametrize("text", ['{"port": 8890}', '{"voice": {}}'])
def test_a_missing_pause_entry_reads_as_not_configured(tmp_path: Path, text: str) -> None:
    config_file = write_config(tmp_path, text)

    pause_s = read_configured_end_of_turn_pause(config_file)

    assert pause_s is None


def test_a_missing_file_reads_as_not_configured(tmp_path: Path) -> None:
    pause_s = read_configured_end_of_turn_pause(tmp_path / "absent.json")

    assert pause_s is None


@pytest.mark.parametrize("value", ["0", "-1.5", '"2"', "true", "null"])
def test_a_pause_that_is_not_a_positive_number_fails_naming_the_file_and_the_entry(tmp_path: Path, value: str) -> None:
    config_file = write_config(tmp_path, '{"voice": {"end_of_turn_pause_s": ' + value + "}}")

    with pytest.raises(ValueError, match=re.escape(f"{config_file}: 'voice.end_of_turn_pause_s'")):
        read_configured_end_of_turn_pause(config_file)


def test_a_voice_section_that_is_not_an_object_fails_naming_the_file(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"voice": 2}')

    with pytest.raises(ValueError, match=re.escape(f"{config_file}: 'voice'")):
        read_configured_end_of_turn_pause(config_file)


def test_the_speech_to_text_model_is_read_from_the_voice_section(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"voice": {"end_of_turn_pause_s": 1.0, "speech_to_text_model": "base"}}')

    model = read_configured_speech_to_text_model(config_file)

    assert model == "base"


@pytest.mark.parametrize("text", ['{"port": 8890}', '{"voice": {"end_of_turn_pause_s": 1.0}}'])
def test_a_missing_speech_to_text_model_entry_reads_as_not_configured(tmp_path: Path, text: str) -> None:
    config_file = write_config(tmp_path, text)

    model = read_configured_speech_to_text_model(config_file)

    assert model is None


def test_a_missing_file_reads_as_no_speech_to_text_model(tmp_path: Path) -> None:
    model = read_configured_speech_to_text_model(tmp_path / "absent.json")

    assert model is None


@pytest.mark.parametrize("value", ['"tiny/base"', '"tiny\\\\base"', '"C:\\\\models"', '".."', '"."', '""', '" "', "2", "null"])
def test_a_speech_to_text_model_that_is_not_a_plain_folder_name_fails_naming_the_file_and_the_entry(tmp_path: Path, value: str) -> None:
    config_file = write_config(tmp_path, '{"voice": {"speech_to_text_model": ' + value + "}}")

    with pytest.raises(ValueError, match=re.escape(f"{config_file}: 'voice.speech_to_text_model'")):
        read_configured_speech_to_text_model(config_file)


def test_the_auto_mute_time_is_read_from_the_voice_section(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"voice": {"auto_mute_after_s": 90}}')

    auto_mute_after_s = read_configured_auto_mute_after_s(config_file)

    assert auto_mute_after_s == 90.0


@pytest.mark.parametrize("text", ['{"port": 8890}', '{"voice": {"end_of_turn_pause_s": 1.0}}'])
def test_a_missing_auto_mute_entry_means_one_hour(tmp_path: Path, text: str) -> None:
    config_file = write_config(tmp_path, text)

    auto_mute_after_s = read_configured_auto_mute_after_s(config_file)

    assert auto_mute_after_s == DEFAULT_AUTO_MUTE_AFTER_S == 3600.0


@pytest.mark.parametrize("value", ["0", "-1", '"60"', "true", "null"])
def test_an_auto_mute_time_that_is_not_a_positive_number_fails_naming_the_file_and_the_entry(tmp_path: Path, value: str) -> None:
    config_file = write_config(tmp_path, '{"voice": {"auto_mute_after_s": ' + value + "}}")

    with pytest.raises(ValueError, match=re.escape(f"{config_file}: 'voice.auto_mute_after_s'")):
        read_configured_auto_mute_after_s(config_file)


def test_the_shipped_config_auto_mutes_after_one_hour() -> None:
    auto_mute_after_s = read_configured_auto_mute_after_s(CONFIG_FILE)

    assert auto_mute_after_s == 3600.0
