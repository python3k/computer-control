"""Orchestration for API snapshot flow."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from .capture import capture_png_bytes
from .models import SnapshotMeta, SnapshotRequest, SnapshotResponse
from .storage import (
    append_index,
    ensure_runtime_dirs,
    sha256,
    storage_root,
    timestamp_iso,
    workspace_root,
)


def take_snapshot(req: SnapshotRequest) -> SnapshotResponse:
    root, shots_dir = ensure_runtime_dirs(storage_root())
    wroot = workspace_root(root)

    snapshot_id = str(uuid4())
    timestamp = timestamp_iso()
    latest_path = root / "latest.png"
    archive_path = shots_dir / f"{timestamp.replace(':', '-')}.png"

    png_bytes, width, height = capture_png_bytes(
        req.screen,
        req.region,
        req.maxWidth,
        draw_cursor=req.drawCursor,
        overlay=req.overlay,
    )
    latest_path.write_bytes(png_bytes)

    if req.persist:
        archive_path.write_bytes(png_bytes)
        index_path = archive_path
    else:
        index_path = latest_path

    meta = SnapshotMeta(
        snapshot_id=snapshot_id,
        created_at=timestamp,
        file_path=str(index_path),
        file_size_bytes=latest_path.stat().st_size,
        sha256=sha256(latest_path),
        width=width,
        height=height,
    )
    append_index(wroot, meta)

    return SnapshotResponse(
        id=snapshot_id,
        path=str(index_path),
        width=width,
        height=height,
        timestamp=timestamp,
        activeWindowTitle=None,
    )
