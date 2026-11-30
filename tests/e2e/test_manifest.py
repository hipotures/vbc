"""Manifest (concat_transcode) inputs as live recorders produce them."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import expected_tree
from media import _ffmpeg


def _frame_sizes(path: Path) -> list[str]:
    return subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "frame=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.split()


def _resolution_change_recording(path: Path) -> None:
    """One MP4 whose video switches from 320x640 to 360x640 mid-stream.

    TikTok live recordings do this (640x1280 -> 720x1280); the second SPS
    travels in-band, so probing the stream still reports the first size.
    """
    segments = []
    for size in ("320x640", "360x640"):
        segment = path.with_name(f"{size}.ts")
        _ffmpeg(
            "-f", "lavfi", "-i", f"testsrc2=duration=2:size={size}:rate=25,noise=alls=40:allf=t",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-f", "mpegts", str(segment),
        )
        segments.append(segment)
    joined = path.with_name("joined.ts")
    joined.write_bytes(b"".join(segment.read_bytes() for segment in segments))
    _ffmpeg("-i", str(joined), "-c", "copy", "-f", "mp4", str(path))
    for temp in (*segments, joined):
        temp.unlink()


def test_recording_with_mid_stream_resolution_change(tmp_path, serve_factory):
    root = tmp_path / "work"
    videos, meta, src = root / "videos", root / "meta", root / "src"
    for directory in (videos, meta, src):
        directory.mkdir(parents=True)
    part = src / "rec_20260101_120000_part001.mp4"
    _resolution_change_recording(part)
    assert sorted(set(_frame_sizes(part))) == ["320,640", "360,640"]

    output = root / "target" / "rec_20260101_120000.mp4"
    manifest = {
        "schema_version": 1,
        "request_id": "e2e-resize",
        "created_at": "2026-01-01T12:00:00Z",
        "producer": {
            "app": "ttracker",
            "username": "e2e",
            "recording_id": "rec_20260101_120000",
            "source_size_bytes": part.stat().st_size,
            "source_latest_mtime_ns": part.stat().st_mtime_ns,
        },
        "operation": "concat_transcode",
        "inputs": [str(part)],
        "output_path": str(output),
        "source_policy": "keep",
        "compression_profile": "tiktok",
        "error_policy": {"missing_input": "fail"},
    }
    (meta / "req.json").write_text(json.dumps(manifest) + "\n")
    config = expected_tree.write_config(root, meta, videos)

    serve = serve_factory(["--config", str(config)])
    final = serve.wait_for(lambda s: s["run_status"] == "idle" and s["discovery"]["finished"])

    errors = serve.http.get("/api/v1/errors").json()["entries"]
    assert errors == []
    assert (final["counters"]["completed"], final["counters"]["failed"]) == (1, 0)
    assert list(root.rglob("*.err")) == []
    # Every frame survives and comes out at the first part's size.
    assert _frame_sizes(output) == ["320,640"] * 100
    assert serve.stop() == 0
