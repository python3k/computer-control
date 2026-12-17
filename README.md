# computer-controller

> Status: **planned, not built yet.** Nothing in this repo runs so far.

One local Windows application that bundles the five computer controllers into a single process on a single port,
with one start and one stop:

| Path | Module | Ported from | What it does |
|---|---|---|---|
| `/dc` | DC | `desktop-controller` | the real screen, mouse and keyboard, on all monitors |
| `/dbc` | DBC | `desktop-browser-controller` | its own visible Chrome/Edge, driven by page elements |
| `/uiac` | UIAC | `uia-controller` | native apps through the Windows UI Automation tree, window placement |
| `/vc` | VC | `voice-control` | speech in (Whisper on the NPU) and speech out (the Windows voice) |
| `/cc` | CC | `camera-control` | stills and short clips from the camera; off after every start until enabled |

Each module answers exactly as its original service does, only under its own path: `/uiac/windows` answers as
`uia-controller`'s `/windows` does. `/health` at the root names `computer-controller` and lists each module's state.

**Default port: `8890`** (provisional; chosen to be free of the original controllers' ports 8877, 8000, 8879, 8885
and 8886, so the old and new can run side by side while switching).

## How it is built

- **Python 3.14**, one virtual environment for all modules.
- **The original controller repos are never changed.** Each module's core is copied into
  `computer_controller/modules/<module>/` unchanged; its web interface (`app.py`) is copied into
  `computer_controller/api/<module>.py`. Everything that bundles them (startup, shutdown, health, logs, auth)
  lives in `computer_controller/` itself.
- **Bringing an improvement over** from an original repo means copying that module again with the sync script and
  running its tests.
- **Logs:** one file per module in `logs/` (`dc.log`, `dbc.log`, `uiac.log`, `vc.log`, `cc.log`), and console lines
  prefixed `[DC]`, `[DBC]`, `[UIAC]`, `[VC]`, `[CC]`.
- **Auth:** optional bearer token on the DBC and UIAC routes, as in the originals; DC, VC and CC have none.

## How to use

Not available yet. Planned: `start.bat`, `stop.bat` and `status.bat`, running the app as one tab in the
`controllers` Windows Terminal window. The `computer-control` Claude Code skill will switch to this app once it
passes its live check; until then it uses the original services.

## Out of scope

The phone controller (PC) is not part of this app.
