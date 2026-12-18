"""The daemon: one control loop, one journal, one state file."""
from __future__ import annotations

import json
import os
import signal
import sys
import time

from . import control, journal, ps4, state

TICK_S = 1.0
SAMPLE_EVERY_S = 5
PRUNE_EVERY_S = 3600
DEFAULT_DB = os.environ.get("APU_DB", "/var/lib/apu/journal.db")


class Daemon:
    def __init__(self, db_path: str = DEFAULT_DB) -> None:
        self.cpu = ps4.Cpu()
        self.db_path = db_path
        self.conn = journal.connect(db_path)
        self.profile_name = state.load_profile(control.DEFAULT)
        if self.profile_name not in control.PROFILES:
            self.profile_name = control.DEFAULT
        self.timeline = state.Timeline()
        self.index = 0
        self.floor = control.clamp_floor(self.profile(), self.cpu.states)
        self.last_change = 0.0
        self.last_sample = 0.0
        self.last_prune = time.time()
        self.light = ""
        self.running = True

    def profile(self) -> control.Profile:
        return control.PROFILES[self.profile_name]

    # -- lifecycle ---------------------------------------------------------

    def announce(self, kind: str, note: str | None = None, **fields) -> None:
        journal.record_event(self.conn, kind=kind, profile=self.profile_name,
                             note=note, **fields)

    def restore_clock(self) -> None:
        """Leaving the daemon must not leave the box capped."""
        self.cpu.apply(0)

    def stop(self, *_args) -> None:
        self.running = False

    # -- control from the TUI ---------------------------------------------

    def unit_command(self, verb: str, unit: str) -> None:
        """Run a service verb as root, on behalf of the unprivileged TUI.

        The list is deliberately closed and the unit name is validated, so a
        malformed command file cannot turn the daemon into a shell.
        """
        import re
        import subprocess

        if verb not in ("start", "stop", "restart"):
            return
        if not re.fullmatch(r"[A-Za-z0-9@_.-]{1,64}\.service", unit):
            journal.record_event(self.conn, kind="unit", profile=self.profile_name,
                                 note="refused: %r is not a unit name" % unit[:40])
            return
        try:
            done = subprocess.run(["systemctl", "--user" if unit.startswith(("app-", "session-"))
                                   else "--system", verb, unit],
                                  capture_output=True, text=True, timeout=25)
            ok = done.returncode == 0
            detail = (done.stdout or done.stderr).strip().splitlines()
            note = "%s %s: %s" % (verb, unit, detail[-1][:80] if detail else ("ok" if ok else "failed"))
        except (OSError, subprocess.SubprocessError) as exc:
            note = "%s %s: %s" % (verb, unit, exc)
        journal.record_event(self.conn, kind="unit", profile=self.profile_name, note=note)

    def poll_command(self) -> None:
        """The TUI is unprivileged, so it asks by dropping a file in /run/apu."""
        path = os.path.join(state.RUN_DIR, "command.json")
        try:
            with open(path, encoding="utf-8") as fh:
                command = json.load(fh)
        except (OSError, ValueError):
            return
        try:
            os.unlink(path)
        except OSError:
            pass

        action = command.get("cmd")
        if action == "profile" and command.get("name") in control.PROFILES:
            self.profile_name = command["name"]
            self.floor = control.clamp_floor(self.profile(), self.cpu.states)
            state.save_profile(self.profile_name)
            self.index = min(self.index, self.floor)
            self.cpu.apply(self.index)
            self.last_change = time.monotonic()
            journal.record_event(self.conn, kind="profile", profile=self.profile_name,
                                 freq_khz=self.cpu.states[self.index],
                                 note="profile switched from the TUI")
        elif action == "unit":
            self.unit_command(command.get("verb", "status"), command.get("unit", ""))
        elif action == "reset":
            self.index = 0
            self.cpu.apply(0)
            self.last_change = time.monotonic()
            journal.record_event(self.conn, kind="reset", profile=self.profile_name,
                                 freq_khz=self.cpu.states[0],
                                 note="clock restored to full")

    # -- one step ----------------------------------------------------------

    def step(self) -> None:
        self.poll_command()
        now = time.monotonic()
        sensors = ps4.read_sensors()
        hottest = sensors.hottest_mc

        if hottest is not None:
            before = self.index
            decision = control.decide(
                index=self.index,
                states=self.cpu.states,
                profile=self.profile(),
                temperature_mc=hottest,
                now=now,
                last_change=self.last_change,
                crit_mc=control.DEFAULT_CRIT_MC,
            )
            if decision.index != before:
                if self.cpu.apply(decision.index):
                    self.index = decision.index
                    self.last_change = now
                    journal.record_event(
                        self.conn,
                        kind=decision.reason or "step",
                        temp_mc=hottest,
                        apu_mc=sensors.apu_mc,
                        cpu_mc=sensors.cpu_mc,
                        freq_khz=self.cpu.states[self.index],
                        prev_khz=self.cpu.states[before],
                        profile=self.profile_name,
                        top=journal.top_processes(5) if decision.reason == "critical" else None,
                        note=None if decision.reason != "critical"
                        else "critical temperature, forced to the floor",
                    )

        self.timeline.push(sensors.apu_mc, sensors.cpu_mc, self.cpu.current_clock())

        colour = self._colour(sensors)
        if colour != self.light:
            if ps4.lightbar(colour):
                self.light = colour

        self._write_state(sensors)

        if now - self.last_sample >= SAMPLE_EVERY_S:
            self.last_sample = now
            self.timeline.flush()
            avail = ps4.meminfo().get("MemAvailable")
            journal.record_sample(
                self.conn, apu_mc=sensors.apu_mc, cpu_mc=sensors.cpu_mc,
                cur_khz=self.cpu.current_clock(), max_khz=self.cpu.current_max(),
                load1=ps4.loadavg()[0], mem_kb=avail,
            )
        if time.time() - self.last_prune >= PRUNE_EVERY_S:
            self.last_prune = time.time()
            journal.prune(self.conn)

    def _colour(self, sensors: ps4.Sensors) -> str:
        temp = sensors.hottest_mc
        if temp is None:
            return "cool"
        if temp >= control.DEFAULT_CRIT_MC:
            return "crit"
        if temp >= self.profile().hot_mc:
            return "hot"
        if temp >= self.profile().cool_mc:
            return "warm"
        return "cool"

    def _write_state(self, sensors: ps4.Sensors) -> None:
        mem = ps4.meminfo()
        one, five, fifteen = ps4.loadavg()
        state.write_json_atomic(state.STATE_PATH, {
            "ts": time.time(),
            "pid": os.getpid(),
            "profile": self.profile_name,
            "profile_label": self.profile().label,
            "index": self.index,
            "states_khz": self.cpu.states,
            "max_khz": self.cpu.states[0],
            "cap_khz": self.cpu.current_max(),
            "cur_khz": self.cpu.current_clock(),
            "governor": self.cpu.governor(),
            "floor_khz": self.cpu.states[self.floor],
            "hot_mc": self.profile().hot_mc,
            "cool_mc": self.profile().cool_mc,
            "crit_mc": control.DEFAULT_CRIT_MC,
            "sensors": sensors.as_dict(),
            "load": [round(one, 2), round(five, 2), round(fifteen, 2)],
            "mem_total_kb": mem.get("MemTotal"),
            "mem_avail_kb": mem.get("MemAvailable"),
            "lightbar": self.light,
        })

    # -- main --------------------------------------------------------------

    def run(self) -> int:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self.stop)
        self.index = 0
        self.cpu.apply(0)
        self.announce("start", note="daemon started, clock at full")
        self.last_change = time.monotonic()
        try:
            while self.running:
                started = time.monotonic()
                try:
                    self.step()
                except Exception as exc:  # a bad sensor must not kill the guard
                    print("apu: loop error: %r" % (exc,), file=sys.stderr)
                elapsed = time.monotonic() - started
                time.sleep(max(0.0, TICK_S - elapsed))
        finally:
            self.restore_clock()
            self.announce("stop", note="daemon stopped, clock restored")
            self.timeline.flush()
            self.conn.close()
        return 0


def main() -> int:
    return Daemon().run()