"""Keep hot files in page cache so the spinning disk leaves the path.

Root is a loop-mounted image on a 5400 RPM disk. Every cold launch pays a seek
plus a decrypt. The box has 5.8 GiB with ~1.7 GiB of anonymous memory, so most
RAM is idle; this spends it on the files the desktop opens all day using
POSIX_FADV_WILLNEED, which is a hint, not a lock — the kernel may still evict.
"""
from __future__ import annotations

import glob
import os
import time

HOT = (
    ("/usr/lib/dri/*.so", "mesa drivers, mapped every frame"),
    ("/usr/lib/libQt6*.so.6", "Qt, the shell's whole stack"),
    ("/usr/lib/libc.so.6", "libc"),
    ("/usr/lib/libstdc++.so.6", "libstdc++"),
    ("/usr/bin/kitty", "terminal"),
    ("/usr/bin/fish", "shell"),
    ("/usr/bin/hyprctl", "compositor control"),
    ("/usr/bin/quickshell", "shell process"),
    ("/opt/helium-browser-bin/helium", "browser binary"),
    ("/usr/share/fonts/**/*.ttf", "fonts, every text layout"),
    ("/usr/share/fonts/**/*.otf", "fonts, every text layout"),
    ("/usr/share/icons/**/*.svg", "icon theme"),
)

DEFAULT_BUDGET_MB = 600
MAX_FILES = 6000


def expand(patterns=HOT):
    """Every file the patterns match, biggest first, de-duplicated."""
    seen = {}
    for pattern, _why in patterns:
        for path in glob.glob(pattern, recursive=True):
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            if size and os.path.isfile(path):
                seen[path] = size
    return sorted(seen.items(), key=lambda item: item[1], reverse=True)


def choose(budget_mb=DEFAULT_BUDGET_MB, patterns=HOT):
    """A budget-limited subset: the biggest hot files that fit."""
    files = expand(patterns)
    picked, total, limit = [], 0, budget_mb * 1024 * 1024
    for path, size in files:
        if total + size > limit or len(picked) >= MAX_FILES:
            continue
        picked.append((path, size))
        total += size
    return picked


def touch(paths):
    """Ask the kernel to read these into page cache. Returns bytes scheduled."""
    scheduled = 0
    for path, size in paths:
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_WILLNEED)
            scheduled += size
        except (OSError, AttributeError):
            pass
        finally:
            os.close(fd)
    return scheduled


def meminfo():
    out = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                value = rest.strip().split()
                if value and value[0].isdigit():
                    out[key] = int(value[0])
    except OSError:
        pass
    return out


def status():
    files = choose()
    total = sum(size for _path, size in files)
    mem = meminfo()
    return {
        "files": len(files),
        "would_pin_kb": total // 1024,
        "available_kb": mem.get("MemAvailable"),
        "cache_kb": mem.get("Cached"),
        "budget_mb": DEFAULT_BUDGET_MB,
    }


def run_once(budget_mb=DEFAULT_BUDGET_MB):
    files = choose(budget_mb)
    started = time.time()
    scheduled = touch(files)
    return {
        "files": len(files),
        "scheduled_kb": scheduled // 1024,
        "seconds": round(time.time() - started, 2),
        "available_kb": meminfo().get("MemAvailable"),
    }