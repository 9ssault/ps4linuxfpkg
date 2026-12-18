"""State file: one small JSON document the TUI, the bar and any script can read.

Written atomically so a reader never sees a half-written document, and written
world-readable so the unprivileged TUI can read it while the daemon runs as root.
"""
from __future__ import annotations

import json
import os
import time

RUN_DIR = os.environ.get("APU_RUN_DIR", "/run/apu")
STATE_PATH = os.path.join(RUN_DIR, "state.json")
TIMELINE_PATH = os.path.join(RUN_DIR, "timeline.json")
PROFILE_PATH = "/var/lib/apu/profile"

WINDOW = 240  # samples kept for the TUI graph; at 1 Hz this is four minutes


def ensure_dir() -> None:
    os.makedirs(RUN_DIR, exist_ok=True)


def write_json_atomic(path: str, payload: dict) -> None:
    ensure_dir()
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def read_state() -> dict | None:
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def read_timeline() -> list[dict]:
    try:
        with open(TIMELINE_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


class Timeline:
    """Rolling window persisted with the state, so the TUI survives a restart."""

    def __init__(self) -> None:
        self.points = read_timeline()[-WINDOW:]

    def push(self, apu_mc: int | None, cpu_mc: int | None, cur_khz: int | None) -> None:
        self.points.append({
            "t": round(time.time(), 1),
            "a": apu_mc,
            "c": cpu_mc,
            "f": cur_khz,
        })
        del self.points[:-WINDOW]

    def flush(self) -> None:
        write_json_atomic(TIMELINE_PATH, self.points)


def load_profile(default: str) -> str:
    try:
        with open(PROFILE_PATH, encoding="utf-8") as fh:
            name = fh.read().strip()
        return name or default
    except OSError:
        return default


def save_profile(name: str) -> None:
    os.makedirs(os.path.dirname(PROFILE_PATH), exist_ok=True)
    tmp = PROFILE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(name + "\n")
    os.replace(tmp, PROFILE_PATH)