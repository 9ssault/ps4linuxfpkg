"""Who is actually holding the RAM, grouped by application.

RSS double-counts shared pages: every Chromium child looks like it owns the
whole browser. PSS from smaps_rollup divides shared pages between the processes
that map them, so summing PSS per group gives the honest number.
"""
from __future__ import annotations

import os

GROUPS = (
    ("helium", "helium (browser)"),
    ("chrome", "chromium (browser)"),
    ("firefox", "firefox (browser)"),
    ("opencode", "opencode (agent)"),
    ("oreosb", "oreosb (bots)"),
    ("hermes", "hermes gateway"),
    ("quickshell", "quickshell (shell)"),
    ("caelestia-discord", "caelestia gateway"),
    ("serpantinum", "serpantinum helpers"),
    ("kitty", "kitty (terminals)"),
    ("NotepadNext", "NotepadNext"),
    ("Hyprland", "Hyprland"),
    ("Xwayland", "Xwayland"),
    ("pipewire", "pipewire"),
    ("wireplumber", "wireplumber"),
    ("xdg-desktop-portal", "portals"),
    ("sober", "sober (roblox)"),
    ("java", "java (minecraft)"),
    ("python", "python (other)"),
    ("node", "node (other)"),
)


def pss_kb(pid: str) -> int:
    try:
        with open("/proc/%s/smaps_rollup" % pid, encoding="ascii") as fh:
            for line in fh:
                if line.startswith("Pss:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0


def label(comm: str, cmdline: str) -> str:
    haystack = cmdline or comm
    for needle, name in GROUPS:
        if needle in haystack:
            return name
    return comm[:22] or "unknown"


def ledger() -> list[dict]:
    """Every process accounted for, grouped, biggest first."""
    buckets: dict[str, dict] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/comm" % entry, encoding="utf-8", errors="replace") as fh:
                comm = fh.read().strip()
            with open("/proc/%s/cmdline" % entry, "rb") as fh:
                cmdline = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        size = pss_kb(entry)
        if not size:
            continue
        name = label(comm, cmdline)
        bucket = buckets.setdefault(name, {"name": name, "pss_kb": 0, "procs": 0,
                                           "pid": int(entry), "cmd": cmdline.strip()[:60],
                                           "pids": []})
        bucket["pss_kb"] += size
        bucket["procs"] += 1
        bucket["pids"].append(int(entry))
        if size > pss_kb(str(bucket["pid"])):
            bucket["pid"] = int(entry)
            bucket["cmd"] = cmdline.strip()[:60]
    return sorted(buckets.values(), key=lambda b: b["pss_kb"], reverse=True)


def total_mb(rows: list[dict] | None = None) -> float:
    rows = ledger() if rows is None else rows
    return sum(r["pss_kb"] for r in rows) / 1024.0