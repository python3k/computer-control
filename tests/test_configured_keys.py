from __future__ import annotations

from pathlib import Path

import pytest

from computer_controller.settings import CONFIG_FILE, ConfiguredKey, read_configured_keys, read_configured_port


def write_config(tmp_path: Path, text: str) -> Path:
    config_file = tmp_path / "computer-controller.json"
    config_file.write_text(text, encoding="utf-8")
    return config_file


def test_the_microphone_and_camera_keys_are_read_with_their_shift_qualifier(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"port": 8890, "keys": {"microphone": "0xDE", "camera": "shift+0xDE"}}')

    keys = read_configured_keys(config_file)

    assert keys == {
        "microphone": ConfiguredKey(purpose="microphone", key="0xDE", with_shift=False, config_file=config_file),
        "camera": ConfiguredKey(purpose="camera", key="0xDE", with_shift=True, config_file=config_file),
    }


def test_the_shift_qualifier_ignores_case_and_spaces(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"keys": {"camera": " Shift + scrolllock "}}')

    keys = read_configured_keys(config_file)

    assert (keys["camera"].key, keys["camera"].with_shift) == ("scrolllock", True)


def test_a_key_missing_from_the_file_is_not_bound(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"keys": {"microphone": "0xDE"}}')

    keys = read_configured_keys(config_file)

    assert "camera" not in keys


def test_no_keys_section_and_no_file_bind_no_key(tmp_path: Path) -> None:
    config_file = write_config(tmp_path, '{"port": 8890}')
    missing_file = tmp_path / "missing.json"

    assert read_configured_keys(config_file) == {}
    assert read_configured_keys(missing_file) == {}


@pytest.mark.parametrize(
    ("keys_text", "named"),
    [
        ('{"microphone": 222}', "keys.microphone"),
        ('{"microphone": ""}', "keys.microphone"),
        ('{"camera": "shift+"}', "keys.camera"),
        ('{"speaker": "0xDE"}', "keys.speaker"),
        ('["0xDE"]', "keys"),
    ],
)
def test_a_bad_key_value_fails_naming_the_file_and_the_key(tmp_path: Path, keys_text: str, named: str) -> None:
    config_file = write_config(tmp_path, f'{{"keys": {keys_text}}}')

    with pytest.raises(ValueError) as raised:
        read_configured_keys(config_file)

    message = str(raised.value)
    assert str(config_file) in message
    assert named in message


def test_a_key_names_its_setting_with_the_file_and_the_key(tmp_path: Path) -> None:
    config_file = tmp_path / "computer-controller.json"
    key = ConfiguredKey(purpose="camera", key="0xDE", with_shift=True, config_file=config_file)

    assert key.setting_name() == f"{config_file}: 'keys.camera'"


def test_the_repo_config_binds_the_microphone_to_scroll_lock_and_the_camera_to_the_key_left_of_1_with_shift() -> None:
    keys = read_configured_keys(CONFIG_FILE)

    assert (keys["microphone"].key, keys["microphone"].with_shift) == ("scrolllock", False)
    assert (keys["camera"].key, keys["camera"].with_shift) == ("0xDE", True)
    assert read_configured_port(CONFIG_FILE) == 8890
