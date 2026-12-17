"""Snapshot storage and metadata index helpers."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .models import SnapshotMeta


def storage_root() -> Path:
    root = os.getenv("SNAPSHOTTER_STORAGE_DIR", "./run/snapshots")
    return Path(root).expanduser().resolve()


def workspace_root(root: Path) -> Path:
    return root.parent


def ensure_runtime_dirs(root: Path) -> tuple[Path, Path]:
    shots_dir = root / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    return root, shots_dir


def timestamp_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def append_index(root: Path, meta: SnapshotMeta) -> None:
    index_file = root / "index.jsonl"
    latest_file = root / "latest.txt"
    root.mkdir(parents=True, exist_ok=True)
    with index_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(meta), ensure_ascii=True) + "\n")
    latest_file.write_text(meta.snapshot_id, encoding="utf-8")
