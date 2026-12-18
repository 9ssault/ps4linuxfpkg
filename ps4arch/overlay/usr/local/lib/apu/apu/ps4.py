"""Platform surface of the PS4 APU: hwmon sensors, cpufreq policies, lightbar.

Everything is discovered at runtime. The stock ps4-fan driver exposes no PWM, so
the only software lever against a thermal lockup is capping package clock, which
is why this module owns cpufreq and nothing else.
"""
from __future__ import annotations

import glob
import os
from dataclasses import dataclass

HWMON = "/sys/class/hwmon"
CPUFREQ = "/sys/devices/system/cpu/cpufreq"
LEDS = "/sys/class/leds"

SENSOR_APU = "ps4_fan"
SENSOR_CPU = "k10temp"


def read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def read_int(path: str) -> int | None:
    value = read(path)
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def hwmon_dirs() -> list[str]:
    return sorted(glob.glob(os.path.join(HWMON, "hwmon*")))


def sensor_dir(name: str) -> str | None:
    for directory in hwmon_dirs():
        if read(os.path.join(directory, "name")) == name:
            return directory
    return None


def temp_mc(directory: str | None, channel: str = "temp1_input") -> int | None:
    if not directory:
        return None
    return read_int(os.path.join(directory, channel))


@dataclass(frozen=True)
class Sensors:
    apu_mc: int | None
    cpu_mc: int | None
    apu_crit_mc: int | None
    cpu_max_mc: int | None

    @property
    def hottest_mc(self) -> int | None:
        values = [v for v in (self.apu_mc, self.cpu_mc) if v is not None]
        return max(values) if values else None

    @property
    def crit_mc(self) -> int | None:
        values = [v for v in (self.apu_crit_mc, self.cpu_max_mc) if v is not None]
        return max(values) if values else None

    def as_dict(self) -> dict:
        return {
            "apu_mc": self.apu_mc,
            "cpu_mc": self.cpu_mc,
            "apu_crit_mc": self.apu_crit_mc,
            "cpu_max_mc": self.cpu_max_mc,
        }


def read_sensors() -> Sensors:
    apu = sensor_dir(SENSOR_APU)
    cpu = sensor_dir(SENSOR_CPU)
    return Sensors(
        apu_mc=temp_mc(apu),
        cpu_mc=temp_mc(cpu),
        apu_crit_mc=temp_mc(apu, "temp1_crit"),
        cpu_max_mc=temp_mc(cpu, "temp1_max"),
    )


class Cpu:
    """The cpufreq policies, treated as one ladder because all cores step together."""

    def __init__(self) -> None:
        self.policies = sorted(glob.glob(os.path.join(CPUFREQ, "policy*")))
        self.states = self._discover_states()

    def _discover_states(self) -> list[int]:
        """Fastest first, from the kernel rather than a hardcoded Jaguar table."""
        for policy in self.policies:
            raw = read(os.path.join(policy, "scaling_available_frequencies"))
            if raw:
                states = sorted({int(v) for v in raw.split() if v.isdigit()}, reverse=True)
                if states:
                    if read(os.path.join(policy, "scaling_available_frequencies")) == raw:
                        return states
        fallback = []
        for policy in self.policies:
            value = read_int(os.path.join(policy, "scaling_max_freq"))
            if value:
                fallback.append(value)
        return sorted(set(fallback), reverse=True) or [1600000]

    def current_max(self) -> int | None:
        return read_int(os.path.join(self.policies[0], "scaling_max_freq")) if self.policies else None

    def current_clock(self) -> int | None:
        if not self.policies:
            return None
        values = [read_int(os.path.join(p, "scaling_cur_freq")) for p in self.policies]
        live = [v for v in values if v]
        return max(live) if live else None

    def governor(self) -> str | None:
        return read(os.path.join(self.policies[0], "scaling_governor")) if self.policies else None

    def index_of(self, khz: int | None) -> int:
        if khz is None:
            return 0
        return min(range(len(self.states)), key=lambda i: abs(self.states[i] - khz))

    def apply(self, index: int) -> bool:
        """Write one rung to every policy. Returns False when not permitted."""
        target = str(self.states[index])
        ok = False
        for policy in self.policies:
            path = os.path.join(policy, "scaling_max_freq")
            try:
                with open(path, "w", encoding="ascii") as fh:
                    fh.write(target)
                ok = True
            except OSError:
                continue
        return ok


LED_ON = "1"
LED_OFF = "0"

#: Thermal state -> lightbar colour exposed by the ps4 LED class.
COLOURS = {
    "cool": "ps4:white:status",
    "warm": "ps4:orange_white:status",
    "hot": "ps4:orange:status",
    "crit": "ps4:orange_blue:status",
}


def lightbar(colour: str) -> bool:
    """Drive the PS4 status LED for one thermal state. Best effort, never raises."""
    wanted = COLOURS.get(colour)
    if not wanted:
        return False
    wrote = False
    for name in COLOURS.values():
        path = os.path.join(LEDS, name, "brightness")
        if not os.path.exists(path):
            continue
        try:
            with open(path, "w", encoding="ascii") as fh:
                fh.write(LED_ON if name == wanted else LED_OFF)
            wrote = wrote or name == wanted
        except OSError:
            continue
    return wrote


def loadavg() -> tuple[float, float, float]:
    try:
        one, five, fifteen = os.getloadavg()
        return one, five, fifteen
    except OSError:
        return 0.0, 0.0, 0.0


def meminfo() -> dict[str, int]:
    out: dict[str, int] = {}
    raw = read("/proc/meminfo")
    if not raw:
        return out
    for line in raw.splitlines():
        key, _, rest = line.partition(":")
        value = rest.strip().split()
        if value and value[0].isdigit():
            out[key] = int(value[0])  # kB
    return out