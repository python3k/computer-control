from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict, deque
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable

import websockets
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI

logger = logging.getLogger(__name__)

ENTRY_CAPACITY = 1000
PENDING_REQUEST_CAPACITY = 2000
SEEN_KEY_CAPACITY = 4000
FIRST_RETRY_DELAY_S = 1.0
MAX_RETRY_DELAY_S = 5.0
TAB_CHECK_INTERVAL_S = 0.5
ENABLED_DOMAINS = ("Runtime.enable", "Log.enable", "Network.enable")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _remote_object_text(remote: dict[str, Any]) -> str:
    if "value" in remote:
        value = remote["value"]
        return value if isinstance(value, str) else json.dumps(value)
    return remote.get("description") or remote.get("unserializableValue") or remote.get("type", "")


def _first_frame(stack_trace: dict[str, Any] | None) -> dict[str, Any]:
    frames = (stack_trace or {}).get("callFrames") or []
    return frames[0] if frames else {}


class PageEventLog:
    """Console messages and failed requests of one session, as capped lists with a running number."""

    def __init__(self, capacity: int = ENTRY_CAPACITY) -> None:
        self._console: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._network: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._console_dropped = 0
        self._network_dropped = 0
        self._next_seq = 1
        self._pending_requests: OrderedDict[str, dict[str, str]] = OrderedDict()
        self._seen_console_keys: OrderedDict[tuple, None] = OrderedDict()

    def record(self, method: str, params: dict[str, Any], tab_id: str | None) -> None:
        if method == "Runtime.consoleAPICalled":
            self._record_console_call(params, tab_id)
        elif method == "Runtime.exceptionThrown":
            self._record_exception(params, tab_id)
        elif method == "Log.entryAdded":
            self._record_log_entry(params, tab_id)
        elif method == "Network.requestWillBeSent":
            self._remember_request(params)
        elif method == "Network.responseReceived":
            self._record_error_response(params, tab_id)
        elif method == "Network.loadingFailed":
            self._record_loading_failure(params, tab_id)

    def console_since(self, since: int) -> dict[str, Any]:
        return self._read(self._console, since, self._console_dropped)

    def network_since(self, since: int) -> dict[str, Any]:
        return self._read(self._network, since, self._network_dropped)

    def _read(self, entries: deque[dict[str, Any]], since: int, dropped: int) -> dict[str, Any]:
        selected = [entry for entry in entries if entry["seq"] > since]
        next_since = selected[-1]["seq"] if selected else max(since, self._next_seq - 1)
        return {"entries": selected, "next_since": next_since, "dropped": dropped}

    def _append_console(self, entry: dict[str, Any], dedupe_key: tuple) -> None:
        if dedupe_key in self._seen_console_keys:
            return
        self._seen_console_keys[dedupe_key] = None
        if len(self._seen_console_keys) > SEEN_KEY_CAPACITY:
            self._seen_console_keys.popitem(last=False)
        if len(self._console) == self._console.maxlen:
            self._console_dropped += 1
        self._console.append({"seq": self._take_seq(), **entry})

    def _append_network(self, entry: dict[str, Any]) -> None:
        if len(self._network) == self._network.maxlen:
            self._network_dropped += 1
        self._network.append({"seq": self._take_seq(), **entry})

    def _take_seq(self) -> int:
        seq = self._next_seq
        self._next_seq += 1
        return seq

    def _record_console_call(self, params: dict[str, Any], tab_id: str | None) -> None:
        text = " ".join(_remote_object_text(arg) for arg in params.get("args", []))
        frame = _first_frame(params.get("stackTrace"))
        level = params.get("type", "log")
        entry = {
            "received_at": _now_iso(),
            "tab_id": tab_id,
            "source": "console",
            "level": level,
            "text": text,
            "url": frame.get("url") or None,
            "line": frame.get("lineNumber"),
        }
        self._append_console(entry, (tab_id, "console", level, text, params.get("timestamp")))

    def _record_exception(self, params: dict[str, Any], tab_id: str | None) -> None:
        details = params.get("exceptionDetails", {})
        exception = details.get("exception") or {}
        text = exception.get("description") or details.get("text") or "Uncaught exception"
        entry = {
            "received_at": _now_iso(),
            "tab_id": tab_id,
            "source": "exception",
            "level": "error",
            "text": text,
            "url": details.get("url") or None,
            "line": details.get("lineNumber"),
        }
        self._append_console(entry, (tab_id, "exception", text, params.get("timestamp")))

    def _record_log_entry(self, params: dict[str, Any], tab_id: str | None) -> None:
        log_entry = params.get("entry", {})
        text = log_entry.get("text", "")
        entry = {
            "received_at": _now_iso(),
            "tab_id": tab_id,
            "source": log_entry.get("source", "other"),
            "level": log_entry.get("level", "info"),
            "text": text,
            "url": log_entry.get("url") or None,
            "line": log_entry.get("lineNumber"),
        }
        self._append_console(entry, (tab_id, "log", entry["source"], text, log_entry.get("timestamp")))

    def _remember_request(self, params: dict[str, Any]) -> None:
        request = params.get("request", {})
        self._pending_requests[params.get("requestId", "")] = {
            "url": request.get("url", ""),
            "method": request.get("method", ""),
        }
        if len(self._pending_requests) > PENDING_REQUEST_CAPACITY:
            self._pending_requests.popitem(last=False)

    def _record_error_response(self, params: dict[str, Any], tab_id: str | None) -> None:
        response = params.get("response", {})
        status = response.get("status", 0)
        if status < 400:
            return
        request = self._pending_requests.get(params.get("requestId", ""), {})
        self._append_network({
            "received_at": _now_iso(),
            "tab_id": tab_id,
            "url": response.get("url") or request.get("url", ""),
            "method": request.get("method") or None,
            "resource_type": params.get("type"),
            "status": status,
            "status_text": response.get("statusText") or None,
            "error_text": None,
            "canceled": False,
            "blocked_reason": None,
        })

    def _record_loading_failure(self, params: dict[str, Any], tab_id: str | None) -> None:
        request = self._pending_requests.pop(params.get("requestId", ""), {})
        self._append_network({
            "received_at": _now_iso(),
            "tab_id": tab_id,
            "url": request.get("url", ""),
            "method": request.get("method") or None,
            "resource_type": params.get("type"),
            "status": None,
            "status_text": None,
            "error_text": params.get("errorText") or None,
            "canceled": bool(params.get("canceled", False)),
            "blocked_reason": params.get("blockedReason") or (params.get("corsErrorStatus") or {}).get("corsError"),
        })


class PageEventListener:
    """Keeps one DevTools connection to the session's active tab open and feeds its events into a PageEventLog."""

    def __init__(
        self,
        active_tab_id: Callable[[], str | None],
        websocket_url_for_tab: Callable[[str], Awaitable[str]],
        log: PageEventLog | None = None,
    ) -> None:
        self._active_tab_id = active_tab_id
        self._websocket_url_for_tab = websocket_url_for_tab
        self.log = log or PageEventLog()
        self._task: asyncio.Task[None] | None = None
        self.connected_tab_id: str | None = None

    @property
    def listening(self) -> bool:
        return self.connected_tab_id is not None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None
        self.connected_tab_id = None

    async def _run(self) -> None:
        delay = FIRST_RETRY_DELAY_S
        while True:
            tab_id = self._active_tab_id()
            if tab_id is not None:
                try:
                    websocket_url = await self._websocket_url_for_tab(tab_id)
                    await self._listen(websocket_url, tab_id)
                    delay = FIRST_RETRY_DELAY_S
                    continue
                except asyncio.CancelledError:
                    raise
                except (OSError, KeyError, ConnectionClosed, InvalidHandshake, InvalidURI, TimeoutError) as exc:
                    logger.debug("page events: listener for tab %s lost its connection: %s", tab_id, exc)
                finally:
                    self.connected_tab_id = None
            await asyncio.sleep(delay)
            delay = min(delay * 2, MAX_RETRY_DELAY_S)

    async def _listen(self, websocket_url: str, tab_id: str) -> None:
        async with websockets.connect(websocket_url, max_size=4 * 1024 * 1024) as websocket:
            for command_id, method in enumerate(ENABLED_DOMAINS, start=1):
                await websocket.send(json.dumps({"id": command_id, "method": method, "params": {}}))
            self.connected_tab_id = tab_id
            while self._active_tab_id() == tab_id:
                try:
                    raw = await asyncio.wait_for(websocket.recv(), timeout=TAB_CHECK_INTERVAL_S)
                except TimeoutError:
                    continue
                message = json.loads(raw)
                if "method" in message:
                    self.log.record(message["method"], message.get("params", {}), tab_id)
