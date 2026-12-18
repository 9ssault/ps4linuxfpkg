"""Everything weigh reads from systemd and the kernel.

No daemon and no polling: systemd already accounts for memory per cgroup, so
this module is a thin, cached reader over `systemctl show` and /sys.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from functools import lru_cache

PROPS = (
    "Id", "LoadState", "ActiveState", "SubState", "MainPID",
    "MemoryCurrent", "MemoryHigh", "MemoryMax", "OOMScoreAdjust",
    "Restart", "RestartUSec", "FragmentPath", "DropInPaths", "ControlGroup",
)

SLICES = {
    "system": "/sys/fs/cgroup/system.slice",
    "user": "/sys/fs/cgroup/user.slice",
}


def _run(argv: list[str], timeout: float = 10.0) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout


@lru_cache(maxsize=8)
def unit_names(kind: str = "system") -> tuple[str, ...]:
    flag = "--system" if kind == "system" else "--user"
    out = _run(["systemctl", flag, "list-units", "--type=service", "--all",
                "--plain", "--no-legend", "--no-pager"])
    names = []
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0].endswith(".service"):
            names.append(parts[0])
    return tuple(sorted(names))


def unit_props(unit: str, kind: str = "system") -> dict[str, str]:
    flag = "--system" if kind == "system" else "--user"
    out = _run(["systemctl", flag, "show", unit,
                "--property=" + ",".join(PROPS)])
    props = {}
    for line in out.splitlines():
        key, _, value = line.partition("=")
        props[key.strip()] = value.strip()
    return props


def as_bytes(value: str | None) -> int | None:
    """systemd prints memory as an integer, 'infinity', or '[not set]'."""
    if not value or not value.isdigit():
        return None
    return int(value)


def as_seconds(value: str | None) -> float | None:
    if not value or value in ("infinity", "[not set]"):
        return None
    # Longest suffix first: "100ms" also ends with "s".
    for suffix, scale in (("ms", 0.001), ("us", 0.000001), ("min", 60), ("h", 3600), ("s", 1)):
        if value.endswith(suffix):
            try:
                return float(value[:-len(suffix)]) * scale
            except ValueError:
                return None
    if value.isdigit():
        return float(value) / 1_000_000
    return None


def mem_total_kb() -> int:
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


def swap_total_kb() -> int:
    total = 0
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("SwapTotal:"):
                    total = int(line.split()[1])
    except OSError:
        pass
    return total


@dataclass
class Service:
    unit: str
    kind: str
    state: str
    mem: int | None          # memory.current: anon + file + kernel, what the cap sees
    high: int | None
    max: int | None
    oom: int | None
    restart: str
    restart_sec: float | None
    dropins: list[str]
    anon: int | None = None  # charged anonymous memory: what actually causes an OOM
    cache: int | None = None
    fragment: str = ""       # unit file, to tell shipped units from the operator's

    @property
    def live(self) -> int | None:
        """Anonymous memory when it is known, else the cgroup total."""
        return self.anon if self.anon else self.mem

    @property
    def is_container(self) -> bool:
        return is_container_unit(self.unit)


def is_container_unit(unit: str) -> bool:
    """Session and slice units pool their children: budgeting them is meaningless."""
    return (unit.startswith(("user@", "session-", "app-", "user-"))
            or unit.endswith((".slice", ".scope")))


def memory_stat(control_group: str | None) -> dict[str, int]:
    """Anonymous vs file memory for a unit, straight from its cgroup.

    MemoryCurrent alone is misleading: page cache a service has touched is
    charged to it and shows up as gigabytes even though the kernel will drop it
    under pressure. Anonymous memory is the number that causes an OOM.
    """
    if not control_group:
        return {}
    path = os.path.join("/sys/fs/cgroup", control_group.lstrip("/"), "memory.stat")
    out: dict[str, int] = {}
    try:
        with open(path, encoding="ascii") as fh:
            for line in fh:
                key, _, value = line.partition(" ")
                if value.strip().isdigit():
                    out[key] = int(value)
    except (OSError, ValueError):
        return {}
    return out


def _service_from_props(p: dict[str, str], kind: str) -> Service:
    stats = memory_stat(p.get("ControlGroup"))
    return Service(
        unit=p.get("Id", "?"),
        kind=kind,
        state=p.get("ActiveState", "?"),
        mem=as_bytes(p.get("MemoryCurrent")),
        high=as_bytes(p.get("MemoryHigh")),
        max=as_bytes(p.get("MemoryMax")),
        oom=int(p["OOMScoreAdjust"]) if p.get("OOMScoreAdjust", "").lstrip("-").isdigit() else None,
        restart=p.get("Restart", "no"),
        restart_sec=as_seconds(p.get("RestartUSec")),
        dropins=[d for d in (p.get("DropInPaths") or "").split() if d],
        anon=stats.get("anon"),
        cache=stats.get("file"),
        fragment=p.get("FragmentPath", ""),
    )


def service(unit: str, kind: str = "system") -> Service:
    return _service_from_props(unit_props(unit, kind), kind)


def footprint_fast(kind: str = "system", *, include_containers: bool = False) -> list[Service]:
    """One systemctl call for every unit.

    The per-unit version costs two process spawns each; on this APU that is
    several seconds across ~170 units, which is too slow for a live panel.
    """
    units = [u for u in unit_names(kind)
             if include_containers or not is_container_unit(u)]
    if not units:
        return []
    flag = "--system" if kind == "system" else "--user"
    out = _run(["systemctl", flag, "show", "--property=" + ",".join(PROPS), *units],
               timeout=25)
    rows: list[Service] = []
    for block in out.split("\n\n"):
        props: dict[str, str] = {}
        for line in block.splitlines():
            key, _, value = line.partition("=")
            if key:
                props[key.strip()] = value.strip()
        if props.get("Id"):
            rows.append(_service_from_props(props, kind))
    rows.sort(key=lambda s: s.live or 0, reverse=True)
    return rows


def footprint(kind: str = "system", *, include_containers: bool = False) -> list[Service]:
    rows = []
    for unit in unit_names(kind):
        if not include_containers and is_container_unit(unit):
            continue
        try:
            rows.append(service(unit, kind))
        except (subprocess.SubprocessError, OSError):
            continue
    rows.sort(key=lambda s: s.live or 0, reverse=True)
    return rows


def pressure(path: str) -> dict[str, float]:
    """PSI: how long tasks stalled waiting for memory, in percent of wall time."""
    out = {"some": 0.0, "full": 0.0}
    target = os.path.join(path, "memory.pressure")
    try:
        with open(target, encoding="ascii") as fh:
            for line in fh:
                parts = line.split()
                if not parts:
                    continue
                kind = parts[0]
                for token in parts[1:]:
                    if token.startswith("avg10="):
                        out[kind] = float(token.split("=")[1])
    except (OSError, ValueError):
        pass
    return out


def available_mb() -> int:
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0