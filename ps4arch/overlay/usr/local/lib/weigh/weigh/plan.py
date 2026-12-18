"""Budgets to systemd drop-ins.

The plan is computed, printed and diffed before anything is written, because a
bad MemoryMax on this box does not slow the machine down — it kills a service.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field

from . import probe

CONFIG = "/etc/weigh/weigh.toml"
DROPIN_DIR = "/etc/systemd/system"
USER_DROPIN_DIR = os.path.expanduser("~/.config/systemd/user")
MARKER = "# managed by weigh — edited by hand it will be overwritten"

#: A slice of total RAM that stays free for page cache, kernel and the desktop.
HEADROOM = 0.18


SIZE_UNITS = {
    "B": 1,
    "K": 1024, "KB": 1024, "KIB": 1024,
    "M": 1024 ** 2, "MB": 1024 ** 2, "MIB": 1024 ** 2,
    "G": 1024 ** 3, "GB": 1024 ** 3, "GIB": 1024 ** 3,
    "T": 1024 ** 4, "TB": 1024 ** 4, "TIB": 1024 ** 4,
}


def parse_size(text: str | int | None) -> int | None:
    if text is None:
        return None
    if isinstance(text, int):
        return text
    raw = text.strip().upper().replace(" ", "")
    if not raw or raw in ("NONE", "INFINITY"):
        return None
    for suffix in sorted(SIZE_UNITS, key=len, reverse=True):
        if raw.endswith(suffix):
            try:
                return int(float(raw[:-len(suffix)]) * SIZE_UNITS[suffix])
            except ValueError:
                break
    try:
        return int(raw)
    except ValueError:
        raise ValueError("cannot read a size from %r (use e.g. \"512 MiB\")" % text)


def format_size(value: int | None) -> str:
    if not value:
        return "—"
    for unit, scale in (("GiB", 1024 ** 3), ("MiB", 1024 ** 2), ("KiB", 1024)):
        if value >= scale:
            return "%.2f %s" % (value / scale, unit)
    return "%d B" % value


@dataclass
class Budget:
    unit: str
    kind: str = "system"
    max_bytes: int | None = None
    high: float = 0.75          # MemoryHigh as a fraction of max
    oom: int | None = None
    restart_sec: int | None = None
    note: str = ""


@dataclass
class Plan:
    defaults_oom: int = 100
    budgets: list[Budget] = field(default_factory=list)

    @property
    def committed(self) -> int:
        return sum(b.max_bytes or 0 for b in self.budgets)

    def headroom_ok(self, total_kb: int) -> tuple[bool, str]:
        total = total_kb * 1024
        allowance = int(total * (1 - HEADROOM))
        if self.committed > allowance:
            return False, ("budgets total %s, allowance is %s (%.0f%% of %s) — "
                           "trim or the OOM killer still decides"
                           % (format_size(self.committed), format_size(allowance),
                              (1 - HEADROOM) * 100, format_size(total)))
        return True, ("budgets total %s of %s allowed — %s stays for cache and kernel"
                      % (format_size(self.committed), format_size(allowance),
                         format_size(total - self.committed)))


def load(path: str = CONFIG) -> Plan:
    with open(path, "rb") as fh:
        data = tomllib.load(fh)

    plan = Plan(defaults_oom=int(data.get("defaults", {}).get("oom", 100)))
    total = [data.get("defaults", {}).get("total", None)]
    if total[0]:
        scale = parse_size(total[0])
    else:
        scale = None

    for unit, body in (data.get("service") or {}).items():
        size = parse_size(body.get("max")) or parse_size(body.get("budget"))
        if size is None and scale and body.get("share"):
            size = int(scale * float(body["share"]))
        plan.budgets.append(Budget(
            unit=unit,
            kind=body.get("kind", "system"),
            max_bytes=size,
            high=float(body.get("high", 0.75)),
            oom=int(body["oom"]) if "oom" in body else None,
            restart_sec=int(body["restart_sec"]) if "restart_sec" in body else None,
            note=body.get("note", ""),
        ))
    return plan


def render_dropin(budget: Budget) -> str:
    lines = [MARKER, "[Service]"]
    if budget.max_bytes:
        lines.append("MemoryMax=%d" % budget.max_bytes)
        lines.append("MemoryHigh=%d" % int(budget.max_bytes * budget.high))
    if budget.oom is not None:
        lines.append("OOMScoreAdjust=%d" % budget.oom)
    if budget.restart_sec is not None:
        lines.append("Restart=always")
        lines.append("RestartSec=%d" % budget.restart_sec)
    return "\n".join(lines) + "\n"


def user_dropin_root() -> str:
    """Where a --user unit's drop-in belongs.

    weigh runs as root (it writes /etc/systemd/system), but a user unit lives in
    the operator's home. SUDO_USER is the only reliable way to find it from here.
    """
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and sudo_user != "root":
        import pwd
        try:
            return os.path.join(pwd.getpwnam(sudo_user).pw_dir, ".config/systemd/user")
        except KeyError:
            pass
    return USER_DROPIN_DIR


def dropin_path(budget: Budget) -> str:
    root = DROPIN_DIR if budget.kind == "system" else user_dropin_root()
    return os.path.join(root, "%s.d" % budget.unit, "50-weigh.conf")


def write_dropins(plan: Plan, *, dry_run: bool = False) -> list[tuple[str, bool]]:
    written = []
    for budget in plan.budgets:
        path = dropin_path(budget)
        body = render_dropin(budget)
        changed = True
        try:
            with open(path, encoding="utf-8") as fh:
                changed = fh.read() != body
        except OSError:
            pass
        if changed and not dry_run:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.replace(tmp, path)
        written.append((path, changed))
    return written


def oom_rank(state: str, restart: str, mem: int | None) -> int:
    """Higher kills first. Infrastructure that the desktop depends on ranks low."""
    score = 100
    if restart == "always":
        score += 150                     # cheap to lose, comes back
    if state != "active":
        score += 100
    if mem and mem > 512 * 1024 ** 2:
        score += 50
    return max(-900, min(900, score))


def scan(kind: str = "system", limit: int = 20) -> Plan:
    """Draft budgets from what is running now, rounded up for headroom."""
    plan = Plan()
    for svc in probe.footprint(kind)[:limit]:
        live = svc.live
        if not live or svc.state != "active":
            continue
        # Round up to the next 16 MiB step so the cap is not tripped by a
        # transient allocation that the service makes on its own schedule.
        target = max(64 * 1024 ** 2, (int(live * 1.4) // (16 * 1024 ** 2) + 1) * 16 * 1024 ** 2)
        plan.budgets.append(Budget(
            unit=svc.unit,
            kind=kind,
            max_bytes=target,
            oom=oom_rank(svc.state, svc.restart, live),
        ))
    return plan


def to_toml(plan: Plan, total_kb: int) -> str:
    out = ["# weigh — memory budgets for a %s machine" % format_size(total_kb * 1024),
           "# generated by `weigh scan`; edit the numbers, keep the structure",
           "",
           "[defaults]",
           "oom = %d" % plan.defaults_oom,
           "total = \"%s\"" % format_size(total_kb * 1024),
           ""]
    for budget in plan.budgets:
        out.append("[service.\"%s\"]" % budget.unit)
        out.append("kind = \"%s\"" % budget.kind)
        out.append("max = \"%s\"" % format_size(budget.max_bytes))
        out.append("high = %.2f" % budget.high)
        if budget.oom is not None:
            out.append("oom = %d" % budget.oom)
        if budget.restart_sec is not None:
            out.append("restart_sec = %d" % budget.restart_sec)
        out.append("")
    return "\n".join(out)