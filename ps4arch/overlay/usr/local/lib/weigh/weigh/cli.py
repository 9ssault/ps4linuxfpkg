"""weigh command line: scan, init, apply, audit, report, top."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from . import plan as planning
from . import probe

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
YELLOW = "\033[33m"
GREEN = "\033[32m"


def colour(text: str, code: str) -> str:
    return text if not sys.stdout.isatty() else code + text + RESET


def cmd_scan(args) -> int:
    plan = planning.scan(args.kind, args.limit)
    print(planning.to_toml(plan, probe.mem_total_kb()))
    return 0


def cmd_init(args) -> int:
    path = planning.CONFIG
    if os.path.exists(path) and not args.force:
        print("%s exists (use --force to replace)" % path, file=sys.stderr)
        return 2
    plan = planning.scan("system", args.limit) if args.draft else planning.Plan()
    if not plan.budgets:
        plan.budgets = [planning.Budget(unit="hermes-gateway.service", max_bytes=256 * 1024 ** 2),
                        planning.Budget(unit="docker.service", max_bytes=768 * 1024 ** 2)]
    if args.draft:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(planning.to_toml(plan, probe.mem_total_kb()))
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(EXAMPLE)
    print("wrote %s" % path)
    return 0


def cmd_apply(args) -> int:
    try:
        plan = planning.load(args.config)
    except FileNotFoundError:
        print("no %s — run `weigh init --draft` first" % args.config, file=sys.stderr)
        return 2
    except Exception as exc:
        print("cannot read %s: %s" % (args.config, exc), file=sys.stderr)
        return 2

    ok, message = plan.headroom_ok(probe.mem_total_kb())
    print(("headroom  " if ok else "headroom  ") + (
        colour(message, GREEN) if ok else colour(message, YELLOW)))

    written = planning.write_dropins(plan, dry_run=args.dry_run)
    for path, changed in written:
        print("  %-62s %s" % (path, "updated" if changed else "unchanged"))

    if args.dry_run:
        return 0
    subprocess.run(["systemctl", "daemon-reload"], check=False)
    print("daemon-reload done")
    user_manager = _user_manager_env()
    if user_manager:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False,
                       env=user_manager, capture_output=True)
        subprocess.run(["systemctl", "--user", "try-reload-or-restart",
                        *[b.unit for b in plan.budgets if b.kind == "user"]],
                       check=False, env=user_manager, capture_output=True)
        print("user manager reloaded")
    for budget in plan.budgets:
        if budget.kind == "user":
            continue
        state = subprocess.run(["systemctl", "is-active", budget.unit],
                               capture_output=True, text=True).stdout.strip()
        if state != "active":
            continue
        subprocess.run(["systemctl", "set-property", "--runtime", budget.unit,
                        "MemoryMax=%d" % (budget.max_bytes or 2 ** 63)],
                       check=False, capture_output=True)
    print("applied to running units")
    return 0


def cmd_audit(args) -> int:
    total = probe.mem_total_kb()
    issues: list[tuple[str, str]] = []
    counts: dict[str, int] = {}
    committed = 0

    for kind in ("system", "user"):
        for svc in probe.footprint(kind):
            tag = "%s/%s" % (kind, svc.unit)
            live = svc.live or 0
            if svc.max:
                committed += svc.max
                if live > svc.max * 0.85:
                    issues.append((tag, "at %s of a %s cap"
                                   % (colour(planning.format_size(live), YELLOW),
                                      planning.format_size(svc.max))))
            elif svc.state == "active" and live > 300 * 1024 ** 2:
                issues.append((tag, "using %s with no MemoryMax"
                               % colour(planning.format_size(live), RED)))
            if (svc.restart == "always" and (svc.restart_sec or 0) < 1
                    and not _shipped(svc.fragment)):
                issues.append((tag, "Restart=always with RestartSec<%ds — a crash "
                                    "loop is a fork bomb" % 1))
            if svc.state == "failed":
                # drkonqi and coredump helpers fail in families; count them once.
                family = svc.unit.split("@")[0]
                counts[family] = counts.get(family, 0) + 1

    for family, count in sorted(counts.items(), key=lambda kv: -kv[1]):
        issues.append((family, "%d failed instance(s)%s"
                       % (count, " — look at `journalctl -u %s`" % family if count > 1 else "")))

    # Timers whose target is not healthy are the silent class: they fire and do nothing.
    try:
        timers = subprocess.run(["systemctl", "list-timers", "--all", "--no-legend",
                                 "--plain", "--no-pager"], capture_output=True,
                                text=True, timeout=10).stdout
        for line in timers.splitlines():
            parts = line.split()
            for token in parts:
                if token.endswith(".service"):
                    state = subprocess.run(["systemctl", "is-active", token],
                                           capture_output=True, text=True).stdout.strip()
                    if state == "failed":
                        issues.append(("timer", "%s fires into failed %s" % (parts[-1], token)))
    except (OSError, subprocess.SubprocessError):
        pass

    print("%s — %d units, %s committed of %s"
          % (colour("audit", BOLD), len(probe.footprint("system")) + len(probe.footprint("user")),
             planning.format_size(committed), planning.format_size(total * 1024)))
    print("available now: %d MiB   swap: %s"
          % (probe.available_mb(), planning.format_size(probe.swap_total_kb() * 1024)))
    print()
    if not issues:
        print(colour("nothing to fix", GREEN))
        return 0
    for tag, message in issues:
        print("  %-42s %s" % (tag, message))
    print()
    print("%d finding(s)" % len(issues))
    return 1 if args.strict else 0


def cmd_report(args) -> int:
    rows = probe.footprint("system") + probe.footprint("user")
    print("%s  %-36s %-10s %-10s %-10s %-9s %s"
          % (colour("KIND", BOLD), "UNIT", "ANON", "CACHE", "MAX", "OOM", "STATE"))
    for svc in rows[: args.limit]:
        if not svc.live:
            continue
        cap = planning.format_size(svc.max) if svc.max else "—"
        style = YELLOW if svc.max and svc.live > svc.max * 0.85 else ""
        print("%-5s %-36s %-10s %-10s %-10s %-9s %s"
              % (svc.kind, svc.unit[:36], planning.format_size(svc.live),
                 planning.format_size(svc.cache), cap,
                 svc.oom if svc.oom is not None else "—",
                 colour(svc.state, style or (GREEN if svc.state == "active" else RED))))

    for name, path in (("system.slice", probe.SLICES["system"]),
                       ("user.slice", probe.SLICES["user"])):
        psi = probe.pressure(path)
        if psi["some"] or psi["full"]:
            print("%-5s %-36s pressure some=%.1f%% full=%.1f%%"
                  % ("psi", name, psi["some"], psi["full"]))
    return 0


def cmd_top(args) -> int:
    rows = []
    for kind in ("system", "user"):
        for svc in probe.footprint(kind):
            if not svc.live:
                continue
            rows.append({
                "unit": svc.unit,
                "kind": svc.kind,
                "mem_kb": svc.live // 1024,
                "cache_kb": (svc.cache or 0) // 1024,
                "max_kb": (svc.max // 1024) if svc.max else 0,
                "oom": svc.oom,
                "state": svc.state,
            })
    rows.sort(key=lambda r: r["mem_kb"], reverse=True)
    rows = rows[: args.limit]
    if args.json:
        print(json.dumps(rows, separators=(",", ":")))
        return 0
    for row in rows:
        print("%-38s %8d MiB %8s %s" % (
            row["unit"][:38], row["mem_kb"] // 1024,
            (planning.format_size(row["max_kb"] * 1024) if row["max_kb"] else "—"),
            row["state"]))
    return 0


def cmd_status(args) -> int:
    total = probe.mem_total_kb()
    avail = probe.available_mb()
    print("memory   %d MiB available of %d MiB" % (avail, total // 1024))
    print("swap     %s" % planning.format_size(probe.swap_total_kb() * 1024))
    for name, path in (("system", probe.SLICES["system"]), ("user", probe.SLICES["user"])):
        psi = probe.pressure(path)
        print("pressure %-7s some=%.1f%% full=%.1f%%" % (name, psi["some"], psi["full"]))
    print("config   %s %s" % (planning.CONFIG,
                              "" if os.path.exists(planning.CONFIG) else "(missing)"))
    counts = {}
    for svc in probe.footprint("system") + probe.footprint("user"):
        counts[svc.state] = counts.get(svc.state, 0) + 1
    print("units    %s" % ", ".join("%s=%d" % kv for kv in sorted(counts.items())))
    return 0


EXAMPLE = """\
# weigh — memory budgets and OOM policy.
#
# Every entry becomes /etc/systemd/system/<unit>.d/50-weigh.conf.
# `weigh apply` refuses to write nothing here silently: it reports headroom
# first, so an oversubscribed plan is visible before it kills a service.

[defaults]
oom = 100
# total is informational — the headroom check uses real MemTotal.
total = "5.80 GiB"

[service."docker.service"]
kind = "system"
max = "768 MiB"
high = 0.75
oom = -200          # infra the desktop leans on: kill last
note = "containers live here; give it room or Docker sheds containers first"

[service."hermes-gateway.service"]
kind = "system"
max = "256 MiB"
oom = 250           # restarts cleanly, so it is a good victim
restart_sec = 5

[service."caelestia-discord-gateway.service"]
kind = "user"
max = "192 MiB"
oom = 300
restart_sec = 5
"""


def _shipped(fragment: str) -> bool:
    """True for units that came with the distro: their restart policy is not ours."""
    return fragment.startswith(("/usr/lib", "/lib", "/usr/share"))


def _user_manager_env() -> dict | None:
    """env for talking to the operator's user manager when weigh runs as root."""
    sudo_user = os.environ.get("SUDO_USER")
    if not sudo_user or sudo_user == "root":
        return None
    import pwd
    try:
        uid = pwd.getpwnam(sudo_user).pw_uid
    except KeyError:
        return None
    env = dict(os.environ)
    env["XDG_RUNTIME_DIR"] = "/run/user/%d" % uid
    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/user/%d/bus" % uid
    return env


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="weigh", description="memory budgets and OOM policy")
    p.add_argument("--config", default=planning.CONFIG)
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("scan", help="draft a weigh.toml from what is running now")
    s.add_argument("--kind", default="system", choices=["system", "user"])
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("init", help="write weigh.toml")
    s.add_argument("--draft", action="store_true", help="start from a scan instead of the example")
    s.add_argument("--force", action="store_true")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("apply", help="write drop-ins and reload systemd")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_apply)

    s = sub.add_parser("audit", help="find units that can hurt the box")
    s.add_argument("--strict", action="store_true", help="exit non-zero on any finding")
    s.set_defaults(func=cmd_audit)

    s = sub.add_parser("report", help="memory per unit, with pressure")
    s.add_argument("--limit", type=int, default=25)
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("top", help="biggest consumers")
    s.add_argument("--json", action="store_true")
    s.add_argument("--limit", type=int, default=12)
    s.set_defaults(func=cmd_top)

    s = sub.add_parser("status", help="one screen of memory state")
    s.set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        return cmd_status(args)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())