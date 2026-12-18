"""Returning the console to Orbis.

There is no in-place path back. Booting Linux replaced the Orbis kernel in RAM
and Orbis offers no kexec target to return to, so the only door is a machine
reset — which, on this platform, lands in Orbis because the payload that booted
this kernel lived entirely in memory.

What this module removes is the *physical* part: no power button, no holding the
console, no guessing whether a warm reboot is safe. It flushes, stops the user
session, and asks the firmware for a clean reset.
"""
from __future__ import annotations

import os
import shutil
import subprocess

from . import ps4

FACTS = """\
How this platform boots
  · no EFI and no bootloader: /sys/firmware/efi is absent and /boot holds a
    bare vmlinuz + initramfs, so this kernel was handed to the machine by the
    jailbreak payload (browser UAF on 12.50) and lives in RAM only.
  · no kexec target: /sys/kernel/kexec_loaded is 0 and no Orbis image exists on
    disk, so there is nothing to kexec back into.
  · no suspend: /sys/power is absent, so there is no sleep state that would keep
    the jailbreak resident while Orbis ran.

Consequence
  Going to the PS4 system software is a reset, not a switch. Everything in RAM
  dies — including the jailbreak. Coming back in is the 12.50 BD-J disc again.
"""

REENTRY = """\
Getting back into Linux afterwards (12.50, Vue After Free)
  1. Boot normally. The console comes up in Orbis, unjailed. Nothing on disk
     changed, so the Arch install is exactly where you left it.
  2. Open the PS4 browser on the payload page served by Vue After Free and run
     the chain. That is why you left BD-JB behind — it is the reliable door.
  3. Send the Linux payload and point it at this install's vmlinuz + initramfs
     on /dev/mapper/ps4hdd.
  4. Linux boots with every project, service and session file intact.

  Keep the payload host reachable before you reset, or step 2 is a walk to the PC.
"""


def platform_facts() -> dict:
    efi = os.path.isdir("/sys/firmware/efi")
    kexec_target = ps4.read("/sys/kernel/kexec_loaded")
    suspend = os.path.isdir("/sys/power")
    return {
        "efi": efi,
        "kexec_loaded": kexec_target,
        "suspend": suspend,
        "product": ps4.read("/sys/class/dmi/id/product_name") or "unknown",
        "in_place_return": False,
    }


def preflight(dry_run: bool) -> int:
    print("preflight")
    print("  target        : Orbis (PS4 system software)")
    print("  method        : machine reset — no in-place return exists")
    if dry_run:
        print("  action        : would sync, stop user session, reset (dry run)")
        return 0

    try:
        os.sync()
        print("  sync          : done")
    except OSError as exc:
        print("  sync          : FAILED (%s)" % exc)
        return 2

    if shutil.which("systemctl") is None:
        print("  systemd       : missing, cannot reset cleanly")
        return 2

    result = subprocess.run(["systemctl", "stop", "user@1000.service"],
                            capture_output=True, text=True, timeout=45)
    print("  user session  : %s" % ("stopped" if result.returncode == 0
                                    else "left running (%s)" % (result.stderr.strip() or "n/a")))
    return 0


def go(*, dry_run: bool = False, assume_yes: bool = False) -> int:
    print(FACTS)
    print(REENTRY)
    if preflight(dry_run) != 0:
        return 2
    if dry_run:
        return 0

    if not assume_yes:
        try:
            answer = input("type ORBIS to reset into the PS4 system: ").strip()
        except EOFError:
            return 3
        if answer != "ORBIS":
            print("aborted, nothing changed.")
            return 3

    print("resetting. if the console sits on a black screen for more than a "
          "minute, hold the power button for 15 s and power it back on. "
          "Either way it boots Orbis.")
    return subprocess.run(["systemctl", "reboot"]).returncode


def gpu_args() -> str:
    """The cmdline the payload must send, with GPU clocking enabled."""
    current = (ps4.read("/proc/cmdline") or "").strip()
    without = " ".join(t for t in current.split() if not t.startswith("amdgpu.dpm="))
    enabled = without + " amdgpu.dpm=1"
    return (
        "The payload supplies this kernel's arguments; nothing on disk carries them.\n\n"
        "current:\n  %s\n\n"
        "for the GPU clock test, send:\n  %s\n\n"
        "if the console hangs at GPU init, power-cycle and send the current line again.\n"
        "nothing on disk changes, so recovery is just the old arguments.\n\n"
        "after boot, this file appearing means DPM is live:\n"
        "  /sys/class/drm/card0/device/power_dpm_force_performance_level\n"
        % (current, enabled)
    )


def explain() -> str:
    facts = platform_facts()
    return (
        "PS4 (%s). In-place return to Orbis: not possible — the Orbis kernel was "
        "replaced in RAM and there is no kexec target or suspend state to keep the "
        "jailbreak alive. A reset is the only door; the reset lands in Orbis because "
        "the jailbreak payload only ever existed in memory. kexec_loaded=%s, "
        "suspend=%s." % (facts["product"], facts["kexec_loaded"] or "0",
                         "yes" if facts["suspend"] else "no")
    )