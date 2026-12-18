"""Throttle journal: what happened, when, and what was running at the time.

SQLite in rollback-journal mode (not WAL) on purpose: the TUI opens this file
read-only as an unprivileged user while the root daemon writes it, and WAL needs
write access to its -wal/-shm companions even just to read.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY,
    ts        REAL NOT NULL,
    kind      TEXT NOT NULL,          -- hot | cool | critical | profile | start | stop
    temp_mc   INTEGER,
    apu_mc    INTEGER,
    cpu_mc    INTEGER,
    freq_khz  INTEGER,
    prev_khz  INTEGER,
    profile   TEXT,
    top       TEXT,                   -- json: [{"comm","pid","cpu_pct","rss_kb"}]
    note      TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);

CREATE TABLE IF NOT EXISTS samples (
    ts       REAL PRIMARY KEY,
    apu_mc   INTEGER,
    cpu_mc   INTEGER,
    cur_khz  INTEGER,
    max_khz  INTEGER,
    load1    REAL,
    mem_kb   INTEGER
);
"""

RETENTION_S = 30 * 24 * 3600


def connect(path: str, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        uri = "file:%s?mode=ro" % path
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        conn = sqlite3.connect(path, timeout=5.0)
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    return conn


def record_event(conn: sqlite3.Connection, *, kind: str, temp_mc: int | None = None,
                 apu_mc: int | None = None, cpu_mc: int | None = None,
                 freq_khz: int | None = None, prev_khz: int | None = None,
                 profile: str | None = None, top: list[dict] | None = None,
                 note: str | None = None) -> None:
    conn.execute(
        "INSERT INTO events (ts, kind, temp_mc, apu_mc, cpu_mc, freq_khz, prev_khz,"
        " profile, top, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (time.time(), kind, temp_mc, apu_mc, cpu_mc, freq_khz, prev_khz, profile,
         json.dumps(top, separators=(",", ":")) if top else None, note),
    )
    conn.commit()


def record_sample(conn: sqlite3.Connection, *, apu_mc: int | None, cpu_mc: int | None,
                  cur_khz: int | None, max_khz: int | None, load1: float,
                  mem_kb: int | None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO samples (ts, apu_mc, cpu_mc, cur_khz, max_khz, load1, mem_kb)"
        " VALUES (?,?,?,?,?,?,?)",
        (time.time(), apu_mc, cpu_mc, cur_khz, max_khz, load1, mem_kb),
    )
    conn.commit()


def recent_events(conn: sqlite3.Connection, limit: int = 12) -> list[sqlite3.Row]:
    return list(conn.execute(
        "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,)))


def events_since(conn: sqlite3.Connection, seconds: float) -> list[sqlite3.Row]:
    return list(conn.execute(
        "SELECT * FROM events WHERE ts >= ? ORDER BY ts", (time.time() - seconds,)))


def prune(conn: sqlite3.Connection, retention_s: int = RETENTION_S) -> int:
    cutoff = time.time() - retention_s
    deleted = conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,)).rowcount
    deleted += conn.execute("DELETE FROM samples WHERE ts < ?", (cutoff,)).rowcount
    conn.commit()
    return deleted


def top_processes(limit: int = 5) -> list[dict]:
    """A cheap /proc walk: who is eating CPU right now, for the event context."""
    total_ticks = 0
    raw = None
    try:
        with open("/proc/stat", encoding="ascii") as fh:
            raw = fh.readline().split()
        total_ticks = sum(int(v) for v in raw[1:] if v.isdigit())
    except (OSError, ValueError):
        pass

    rows = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % entry, encoding="utf-8", errors="replace") as fh:
                fields = fh.read().rsplit(") ", 1)[-1].split()
            with open("/proc/%s/comm" % entry, encoding="utf-8", errors="replace") as fh:
                comm = fh.read().strip()
            with open("/proc/%s/statm" % entry, encoding="ascii") as fh:
                rss_pages = int(fh.read().split()[1])
        except (OSError, ValueError, IndexError):
            continue
        utime, stime = int(fields[11]), int(fields[12])
        rows.append({
            "pid": int(entry),
            "comm": comm[:24],
            "ticks": utime + stime,
            "rss_kb": rss_pages * 4,
        })

    if not rows:
        return []
    # Absolute ticks are lifetime totals; the caller only needs a rank, and the
    # busiest long-lived process is the right answer often enough for a journal.
    rows.sort(key=lambda r: (r["rss_kb"], r["ticks"]), reverse=True)
    for row in rows:
        row["cpu_pct"] = round(100.0 * row["ticks"] / total_ticks, 1) if total_ticks else 0.0
    return rows[:limit]