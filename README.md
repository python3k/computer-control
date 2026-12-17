# computer-controller

Computer control for AI assistants, on Windows.

## What it is

A local service for Windows that gives an AI assistant hands, eyes, ears and a voice on your computer. The
assistant can:

- see the screen and use the mouse and keyboard,
- operate a browser and native Windows apps, and arrange their windows,
- talk with you and listen to you,
- take pictures and short clips with the camera, when you allow it.

It runs on your own computer only, and nothing is reachable from outside it.

> Status: **in progress.** The voice module (`/vc`) works; the other modules are being added one by one.

## Modules

| Path | Module | What it does |
|---|---|---|
| `/dc` | DC | the real screen, mouse and keyboard, on all monitors |
| `/dbc` | DBC | its own visible browser, driven by page elements |
| `/uiac` | UIAC | native Windows apps by name and role, and window placement |
| `/vc` | VC | speaks and listens |
| `/cc` | CC | stills and short clips from the camera; off after every start until enabled |

## Requirements

- Windows 11
- Python 3.14

## Install

```bat
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install -e .[test]
```

### Voice (optional)

To let the assistant listen, supply your own speech-to-text model. The repo ships no models.

- **Hardware:** an Intel Core Ultra processor with an NPU (the default, `VC_DEVICE=NPU`), or the CPU
  (`VC_DEVICE=CPU`). Other devices OpenVINO supports may work but are untested.
- **Model:** a light speech-to-text model with the Whisper architecture, converted to OpenVINO IR (the format
  OpenVINO GenAI loads), small enough for the NPU, in `models\vc\speech-to-text\` (or the folder
  `VC_MODEL_DIR` names).
- **Optional speech detector:** a voice activity model in ONNX format, in `models\vc\speech-detector\` (or
  `VC_SPEECH_DETECTOR_DIR`); OpenVINO runs it on the CPU. It lets the assistant
  notice when you start talking while it speaks; without it, that goes by loudness alone.

Check each model's licence when you download it. Without a speech-to-text model, the voice module still speaks but
cannot listen.

## Start, check, stop

```bat
start.bat     rem starts the app in a tab named CCTRL of the Windows Terminal window "controllers"
status.bat    rem checks that it answers
stop.bat      rem stops it cleanly
```

The app listens on `http://127.0.0.1:<port>`. The port is set in `computer-controller.json` in this folder
(`{"port": 8890}`; 8890 is used when the file or the value is missing), and the app, the scripts and the client
all read it there. The app runs once: `start.bat` prints `COMPUTER_CONTROLLER_ALREADY_RUNNING` and starts nothing
when the app already answers on that port. When another program holds the port, `start.bat` starts nothing, names
the port and the program holding it, asks you to free the port or set another one in `computer-controller.json`,
and ends with `PORT_<port>_HELD_BY_ANOTHER_SERVICE_NOT_STARTED` (exit code 1). `GET /health` names `computer-controller` and lists each module's
state. Each module's endpoints sit under its path, for example `GET /vc/status`.

## Using it with an AI assistant

The app works with any AI assistant that can make local HTTP calls. It only offers the API; the assistant also
needs instructions on how and when to use it, in whatever form it reads: a skill, or an instructions file such
as `CLAUDE.md` or `AGENTS.md`. The instructions should name this app's address and endpoints, the
safety rules (which actions need your go-ahead), and which module fits which job.

`templates\assistant-skill\` holds a template for exactly that. Fill in its placeholders yourself, or ask your
assistant to do it, to get a skill or an instructions file of your own.

## Settings

Set as environment variables before `start.bat`:

| Variable | Default | Meaning |
|---|---|---|
| `COMPUTER_CONTROLLER_HOST` | `127.0.0.1` | the address it listens on |
| `COMPUTER_CONTROLLER_TOKEN` | none | bearer token required on the DBC and UIAC routes when set |
| `COMPUTER_CONTROLLER_LOG_DIR` | `logs` | where the log files go |

## Logs

One file per module in `logs\` (`dc.log`, `vc.log`, ...). Console lines carry the module's label: `[DC]`, `[VC]`,
and so on.

## Tests

```bat
.venv\Scripts\python.exe -m pytest
```
