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

The voice module also needs its model files in `models\vc\`.

## Start, check, stop

```bat
start.bat     rem starts the app in a tab named CCTRL of the Windows Terminal window "controllers"
status.bat    rem checks that it answers
stop.bat      rem stops it cleanly
```

The app listens on `http://127.0.0.1:8890`. `GET /health` names `computer-controller` and lists each module's
state. Each module's endpoints sit under its path, for example `GET /vc/status`.

## Using it with an AI assistant

The app works with any AI assistant that can make local HTTP calls. It only offers the API; the assistant also
needs instructions on how and when to use it, in whatever form it reads: a skill, or an instructions file such
as `CLAUDE.md` or `AGENTS.md`. The instructions should name this app's address and endpoints, the
safety rules (which actions need your go-ahead), and which module fits which job. No such instructions are
included in this repo.

## Settings

Set as environment variables before `start.bat`:

| Variable | Default | Meaning |
|---|---|---|
| `COMPUTER_CONTROLLER_PORT` | `8890` | the port |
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
