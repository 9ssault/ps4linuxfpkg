"""Command line surface. `apu` with no verb prints status."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

from . import boot, control, daemon, journal, ps4, state

DEFAULT_DB = os.environ.get("APU_DB", "/var/lib/apu/journal.db")


def temp(value: int | None) -> str:
    return "%.1fC" % (value / 1000.0) if value is not None else "--"


def clock(value: int | None) -> str:
    return "%.1f GHz" % (value / 1_000_000) if value else "--"


def cmd_status(args) -> int:
    st = state.read_state()
    if args.json:
        print(json.dumps(st, indent=2, sort_keys=True))
        return 0 if st else 1

    sensors = ps4.read_sensors()
    cpu = ps4.Cpu()

    if st is None:
        print("apu: daemon not running (no %s)" % state.STATE_PATH)
        print("     sensors: apu %s  cpu %s  crit %s" % (
            temp(sensors.apu_mc), temp(sensors.cpu_mc), temp(sensors.crit_mc)))
        print("     clock  : %s of %s  governor %s" % (
            clock(cpu.current_clock()), clock(cpu.current_max()), cpu.governor()))
        print("     start it: sudo systemctl start apu.service")
        return 1

    s = st.get("sensors", {})
    print("apu %s   profile %s" % (st.get("profile_label", ""), st.get("profile")))
    print("  apu     %s   (sensor trip %s)" % (temp(s.get("apu_mc")), temp(s.get("apu_crit_mc"))))
    print("  cpu     %s   (sensor max  %s)" % (temp(s.get("cpu_mc")), temp(s.get("cpu_max_mc"))))
    print("  clock   %s of %s cap   (hw max %s)   rung %s/%s   governor %s" % (
        clock(st.get("cur_khz")), clock(st.get("cap_khz")), clock(st.get("max_khz")),
        st.get("index"), max(0, len(st.get("states_khz") or []) - 1), st.get("governor")))
    print("  floor   %s   trip %s / %s   critical %s" % (
        clock(st.get("floor_khz")), temp(st.get("hot_mc")), temp(st.get("cool_mc")),
        temp(st.get("crit_mc"))))
    print("  load    %.2f %.2f %.2f" % tuple(st.get("load") or [0, 0, 0]))
    print("  memory  %.2f GiB free of %.2f GiB" % (
        (st.get("mem_avail_kb") or 0) / 1048576, (st.get("mem_total_kb") or 0) / 1048576))
    print("  light   %s" % (st.get("lightbar") or "off"))
    print("  age     %.0fs" % (time.time() - st.get("ts", 0)))
    return 0


def cmd_sensors(args) -> int:
    sensors = ps4.read_sensors()
    print(json.dumps(sensors.as_dict(), indent=2))
    return 0


def cmd_pin(args) -> int:
    from . import pin
    if args.status:
        doc = pin.status()
        print("hot files      %d (%.0f MiB)" % (doc["files"], doc["would_pin_kb"] / 1024))
        print("page cache     %.0f MiB" % ((doc["cache_kb"] or 0) / 1024))
        print("available      %.0f MiB" % ((doc["available_kb"] or 0) / 1024))
        return 0
    result = pin.run_once(args.budget)
    print("scheduled %d files, %.0f MiB into page cache in %ss (available now %.0f MiB)"
          % (result["files"], result["scheduled_kb"] / 1024, result["seconds"],
             (result["available_kb"] or 0) / 1024))
    return 0


def cmd_mem(args) -> int:
    from . import ledger
    rows = ledger.ledger()
    if args.json:
        print(json.dumps(rows, indent=None, separators=(",", ":")))
        return 0
    print("%-26s %8s %6s  %s" % ("group", "MiB", "procs", "largest process"))
    for row in rows[: args.limit]:
        print("%-26s %8.0f %6d  %s" % (row["name"], row["pss_kb"] / 1024,
                                       row["procs"], row["cmd"][:44]))
    print("%-26s %8.0f" % ("total accounted", ledger.total_mb(rows)))
    return 0


def cmd_log(args) -> int:
    try:
        conn = journal.connect(args.db, readonly=True)
    except Exception as exc:  # database missing or locked
        print("apu: cannot read journal: %s" % exc, file=sys.stderr)
        return 2
    try:
        if args.graph:
            rows = list(conn.execute(
                "SELECT ts, apu_mc, cpu_mc, cur_khz FROM samples"
                " WHERE ts >= ? ORDER BY ts",
                (time.time() - parse_duration(args.since),)))
            if not rows:
                print("no samples in the last %s" % args.since)
                return 0
            spark = "▁▂▃▄▅▆▇█"
            def line(field: str, lo: int, hi: int) -> str:
                out = []
                for row in rows:
                    value = row[field]
                    if value is None:
                        out.append(" ")
                        continue
                    scaled = min(max((value - lo) / (hi - lo), 0.0), 0.999)
                    out.append(spark[int(scaled * len(spark))])
                return "".join(out)
            print("apu  %s  %s..%s" % (temp(min(r["apu_mc"] or 999999 for r in rows)),
                                       temp(40000), temp(100000)))
            print("     " + line("apu_mc", 40000, 100000))
            print("cpu  " + line("cpu_mc", 40000, 100000))
            return 0

        rows = list(conn.execute(
            "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (args.lines,)))
        if not rows:
            print("no events yet")
            return 0
        for row in reversed(rows):
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["ts"]))
            if row["prev_khz"] and row["freq_khz"]:
                move = "%s->%s" % (clock(row["prev_khz"]), clock(row["freq_khz"]))
            else:
                move = clock(row["freq_khz"])
            print("%s  %-8s %s  %s  %s" % (
                stamp, row["kind"], temp(row["temp_mc"]), move, row["note"] or ""))
        return 0
    finally:
        conn.close()


def parse_duration(text: str) -> float:
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if text and text[-1] in units and text[:-1].isdigit():
        return float(text[:-1]) * units[text[-1]]
    return 3600.0


def cmd_profile(args) -> int:
    if args.name is None:
        st = state.read_state() or {}
        print(st.get("profile", state.load_profile(control.DEFAULT)))
        return 0
    if args.name not in control.PROFILES:
        print("unknown profile: %s (one of %s)" % (args.name, ", ".join(control.ORDER)),
              file=sys.stderr)
        return 2
    if not _send({"cmd": "profile", "name": args.name}):
        print("apu: daemon not running or /run/apu not writable", file=sys.stderr)
        return 2
    print("profile -> %s" % args.name)
    return 0


def _send(command: dict) -> bool:
    try:
        with open(os.path.join(state.RUN_DIR, "command.json"), "w", encoding="utf-8") as fh:
            json.dump(command, fh)
        return True
    except OSError:
        return False


def cmd_led(args) -> int:
    if args.colour == "off":
        ok = ps4.lightbar("off")
    else:
        ok = ps4.lightbar(args.colour)
    print("lightbar %s: %s" % (args.colour, "ok" if ok else "not available"))
    return 0 if ok else 1


def cmd_doctor(args) -> int:
    sensors = ps4.read_sensors()
    cpu = ps4.Cpu()
    st = state.read_state()
    checks = [
        ("ps4_fan sensor", ps4.sensor_dir(ps4.SENSOR_APU) is not None),
        ("k10temp sensor", ps4.sensor_dir(ps4.SENSOR_CPU) is not None),
        ("cpufreq policies", bool(cpu.policies)),
        ("cpufreq writable", _writable(os.path.join(cpu.policies[0], "scaling_max_freq"))
         if cpu.policies else False),
        ("lightbar", ps4.sensor_dir("x") is not None or os.path.isdir("/sys/class/leds/ps4:blue:status")),
        ("daemon state", st is not None),
        ("journal", os.path.exists(DEFAULT_DB) or os.path.exists(args.db)),
        ("service enabled", _unit_enabled()),
    ]
    for name, ok in checks:
        print("%-18s %s" % (name, "ok" if ok else "MISSING"))
    print("%-18s %s" % ("states", " ".join(str(s) for s in cpu.states)))
    print("%-18s %s" % ("temps", "apu %s cpu %s crit %s" % (
        temp(sensors.apu_mc), temp(sensors.cpu_mc), temp(sensors.crit_mc))))
    return 0 if all(ok for _, ok in checks) else 1


def _writable(path: str) -> bool:
    return os.access(path, os.W_OK)


def _unit_enabled() -> bool:
    try:
        return subprocess.run(["systemctl", "is-enabled", "apu.service"],
                              capture_output=True, text=True).stdout.strip() == "enabled"
    except OSError:
        return False


def cmd_daemon(args) -> int:
    return daemon.Daemon(args.db).run()


def cmd_boot(args) -> int:
    if args.gpu:
        print(boot.gpu_args())
        return 0
    if args.explain:
        print(boot.explain())
        return 0
    return boot.go(dry_run=args.dry_run, assume_yes=args.yes)


def cmd_tui(args) -> int:
    from . import tui
    if getattr(args, "dump", False):
        return tui.dump()
    return tui.run()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="apu", description="PS4 APU thermal and power control")
    p.add_argument("--db", default=DEFAULT_DB, help="journal path")
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("status", help="current state (default)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("tui", help="live control panel")
    s.add_argument("--dump", action="store_true", help="one frame, then exit")
    s.set_defaults(func=cmd_tui)

    s = sub.add_parser("daemon", help="run the control loop (systemd runs this)")
    s.set_defaults(func=cmd_daemon)

    s = sub.add_parser("log", help="throttle events, or a graph of the samples")
    s.add_argument("-n", "--lines", type=int, default=20)
    s.add_argument("--graph", action="store_true")
    s.add_argument("--since", default="6h")
    s.set_defaults(func=cmd_log)

    s = sub.add_parser("profile", help="show or set the thermal profile")
    s.add_argument("name", nargs="?", choices=control.ORDER)
    s.set_defaults(func=cmd_profile)

    s = sub.add_parser("sensors", help="raw sensor readings as json")
    s.set_defaults(func=cmd_sensors)

    s = sub.add_parser("mem", help="who is holding the RAM, grouped by application")
    s.add_argument("--json", action="store_true")
    s.add_argument("--limit", type=int, default=16)
    s.set_defaults(func=cmd_mem)

    s = sub.add_parser("pin", help="keep hot files in page cache (runs from a timer)")
    s.add_argument("--status", action="store_true")
    s.add_argument("--budget", type=int, default=600, help="MiB to schedule (default 600)")
    s.set_defaults(func=cmd_pin)

    s = sub.add_parser("led", help="test the lightbar")
    s.add_argument("colour", choices=["cool", "warm", "hot", "crit", "off"])
    s.set_defaults(func=cmd_led)

    s = sub.add_parser("doctor", help="check every interface this daemon needs")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("boot", help="reset into the PS4 system software")
    s.add_argument("--gpu", action="store_true", help="print the cmdline for the DPM test")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--explain", action="store_true")
    s.set_defaults(func=cmd_boot)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        # A bare `apu` in a shell is the panel; piped or scripted it is status.
        if sys.stdout.isatty() and os.environ.get("APU_NO_TUI") != "1":
            return cmd_tui(args)
        args.json = False
        return cmd_status(args)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())