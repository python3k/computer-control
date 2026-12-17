from __future__ import annotations

import json
from asyncio import to_thread
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import websockets


@dataclass(slots=True)
class CdpTarget:
    id: str
    title: str
    url: str
    websocket_url: str


class CdpBrowserClient:
    def __init__(self, debugging_port: int) -> None:
        self._base_url = f"http://127.0.0.1:{debugging_port}"

    async def list_targets(self) -> list[CdpTarget]:
        payload = await to_thread(self._read_json, f"{self._base_url}/json/list")
        targets = []
        for item in payload:
            if item.get("type") != "page":
                continue
            targets.append(
                CdpTarget(
                    id=item["id"],
                    title=item.get("title", ""),
                    url=item.get("url", ""),
                    websocket_url=item["webSocketDebuggerUrl"],
                )
            )
        return targets

    async def activate_target(self, target_id: str) -> None:
        await to_thread(self._read_text, f"{self._base_url}/json/activate/{target_id}")

    async def create_target(self, url: str) -> CdpTarget:
        item = await to_thread(self._create_target_sync, f"{self._base_url}/json/new?{url}")
        return CdpTarget(
            id=item["id"],
            title=item.get("title", ""),
            url=item.get("url", ""),
            websocket_url=item["webSocketDebuggerUrl"],
        )

    async def websocket_url_for_target(self, target_id: str) -> str:
        for target in await self.list_targets():
            if target.id == target_id:
                return target.websocket_url
        raise KeyError(target_id)

    @staticmethod
    def _read_json(url: str) -> list[dict[str, Any]]:
        with urlopen(url, timeout=5.0) as response:
            return json.loads(response.read().decode("utf-8"))

    @staticmethod
    def _read_text(url: str) -> str:
        with urlopen(url, timeout=5.0) as response:
            return response.read().decode("utf-8")

    @staticmethod
    def _read_json_object(url: str) -> dict[str, Any]:
        with urlopen(url, timeout=5.0) as response:
            return json.loads(response.read().decode("utf-8"))

    @staticmethod
    def _create_target_sync(url: str) -> dict[str, Any]:
        request = Request(url, method="PUT")
        try:
            with urlopen(request, timeout=5.0) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code != 405:
                raise
        with urlopen(url, timeout=5.0) as response:
            return json.loads(response.read().decode("utf-8"))


class CdpPageConnection:
    def __init__(self, websocket_url: str) -> None:
        self._websocket_url = websocket_url
        self._counter = 0

    async def __aenter__(self) -> "CdpPageConnection":
        self._websocket = await websockets.connect(self._websocket_url, max_size=4 * 1024 * 1024)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self._websocket.close()

    async def send(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self._counter += 1
        expected_id = self._counter
        await self._websocket.send(
            json.dumps({"id": expected_id, "method": method, "params": params or {}})
        )
        while True:
            message = json.loads(await self._websocket.recv())
            if message.get("id") != expected_id:
                continue
            if "error" in message:
                raise RuntimeError(message["error"])
            return message.get("result", {})
