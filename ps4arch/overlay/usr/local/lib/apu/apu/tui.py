"""`apu tui` — the PS4 control panel (Textual).

Live thermal, memory, services and journal in one window. The app is a pure
reader: it takes /run/apu/state.json and weigh's probe module, and asks the root
daemon for changes by dropping /run/apu/command.json.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

from rich.table import Table
from rich.text import Text

from textual import work
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import (
    Button, DataTable, Footer, Header, Label, Sparkline, Static, TabbedContent, TabPane,
)

from . import control, journal, ps4, state

try:
    from weigh import probe as wprobe
except ImportError:
    for _candidate in ("/home/abc/Projects/weigh", "/usr/local/lib/weigh"):
        sys.path.insert(0, _candidate)
    try:
        from weigh import probe as wprobe
    except ImportError:
        wprobe = None

CMD_PATH = os.path.join(state.RUN_DIR, "command.json")
SORTS = ("anon", "cap", "name")
TEMP_MIN, TEMP_MAX = 40.0, 100.0


# ---------------------------------------------------------------- formatting

def fmt_temp(temp_mc: int | None) -> str:
    return "  --.-C" if temp_mc is None else "%6.1fC" % (temp_mc / 1000.0)


def temp_colour(temp_mc: int | None, crit: int | None) -> str:
    if temp_mc is None:
        return "dim"
    if crit is not None and temp_mc >= crit:
        return "bold white on red"
    if temp_mc >= 85_000:
        return "bold red"
    if temp_mc >= 78_000:
        return "yellow"
    if temp_mc >= 68_000:
        return "green"
    return "cyan"


def bar(value: int | None, ceiling: int, width: int = 18) -> Text:
    if value is None or ceiling <= 0:
        return Text("░" * width, style="dim")
    filled = min(width, int(round(width * value / ceiling)))
    colour = "green" if value < 0.7 * ceiling else "yellow" if value < 0.9 * ceiling else "red"
    return Text("█" * filled + "░" * (width - filled), style=colour)


def khz(value: int | None) -> str:
    return "%.1f GHz" % (value / 1_000_000) if value else "--"


def gib(kb: int | None) -> str:
    return "%.2f GiB" % (kb / 1048576) if kb else "--"


def mib(value: int | None) -> str:
    return "%d MiB" % (value // 1048576) if value else "—"


# ---------------------------------------------------------------- renderables

def thermal_view(st: dict, timeline: list[dict]) -> Table:
    sensors = st.get("sensors", {})
    apu_mc, cpu_mc = sensors.get("apu_mc"), sensors.get("cpu_mc")
    crit = st.get("crit_mc")
    states = st.get("states_khz") or []
    idx = st.get("index", 0)

    grid = Table.grid(padding=(0, 2))
    grid.add_column(justify="right", style="dim", width=10)
    grid.add_column(width=22)
    grid.add_column(style="dim")

    grid.add_row("APU", Text(fmt_temp(apu_mc), style=temp_colour(apu_mc, crit)),
                 bar(apu_mc or 0, 100_000))
    grid.add_row("CPU", Text(fmt_temp(cpu_mc), style=temp_colour(cpu_mc, crit)),
                 bar(cpu_mc or 0, 100_000))
    grid.add_row("critical", Text(fmt_temp(crit), style="dim"),
                 "sensor trip %s" % fmt_temp(sensors.get("apu_crit_mc")))
    grid.add_row("clock", Text(khz(st.get("cur_khz")), style="bold white"),
                 "%s cap   %s hardware" % (khz(st.get("cap_khz")), khz(st.get("max_khz"))))
    grid.add_row("rung", Text("%d/%d" % (idx, max(0, len(states) - 1)), style="bold"),
                 "  ".join("%.1f" % (s / 1e6) for s in states))
    grid.add_row("governor", Text(st.get("governor") or "--"), "")
    load = st.get("load") or [0, 0, 0]
    grid.add_row("load", Text("%.2f  %.2f  %.2f" % tuple(load)), "1m 5m 15m")
    grid.add_row("lightbar", Text(st.get("lightbar") or "off"), "")
    grid.add_row("profile", Text(st.get("profile", ""), style="bold cyan"),
                 st.get("profile_label", ""))
    return grid


def memory_view(rig: "Rig") -> Table:
    grid = Table.grid(padding=(0, 2))
    grid.add_column(justify="right", style="dim", width=10)
    grid.add_column(width=22)
    grid.add_column(style="dim")

    used = max(0, rig.mem_total_kb - rig.mem_avail_kb)
    grid.add_row("used", Text(gib(used), style="bold"),
                 bar(used, rig.mem_total_kb or 1) + Text("  of " + gib(rig.mem_total_kb)))
    grid.add_row("free", Text(gib(rig.mem_avail_kb)),
                 "%d%% available" % (100 * rig.mem_avail_kb // max(1, rig.mem_total_kb)))
    grid.add_row("swap", Text(gib(rig.swap_kb)), "zram + file")
    grid.add_row("pressure", Text("%.1f%% / %.1f%%" % (rig.pressure["some"],
                                                       rig.pressure["full"])),
                 "some / full stall")
    grid.add_row("budgeted", Text(mib(rig.committed)), "%d units with a MemoryMax"
                 % rig.budgeted_count)
    return grid


def audit_rows(rig: "Rig") -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    failed: dict[str, int] = {}
    for svc in rig.services:
        live = svc.live or 0
        if svc.max and live > svc.max * 0.85:
            out.append((svc.unit, "cap", "%s of a %s cap" % (mib(live), mib(svc.max))))
        elif not svc.max and svc.state == "active" and live > 300 * 1048576:
            out.append((svc.unit, "budget", "%s with no MemoryMax" % mib(live)))
        if svc.state == "failed":
            family = svc.unit.split("@")[0]
            failed[family] = failed.get(family, 0) + 1
    for family, count in sorted(failed.items(), key=lambda kv: -kv[1]):
        out.append((family, "failed", "%d instance(s)" % count))
    return out


# ---------------------------------------------------------------- data source

class Rig:
    def __init__(self) -> None:
        self.services: list = []
        self.mem_total_kb = 0
        self.mem_avail_kb = 0
        self.swap_kb = 0
        self.pressure = {"some": 0.0, "full": 0.0}
        self.committed = 0
        self.budgeted_count = 0
        self.error: str | None = None

    def load(self) -> None:
        if wprobe is None:
            self.error = "weigh not installed"
            return
        rows = wprobe.footprint_fast("system") + wprobe.footprint_fast("user")
        self.services = [r for r in rows if r.live or r.state == "failed"]
        self.mem_total_kb = wprobe.mem_total_kb()
        self.mem_avail_kb = wprobe.available_mb() * 1024
        self.swap_kb = wprobe.swap_total_kb()
        self.pressure = wprobe.pressure(wprobe.SLICES["system"])
        capped = [r for r in rows if r.max]
        self.committed = sum(r.max for r in capped)
        self.budgeted_count = len(capped)
        self.error = None

    def sorted(self, mode: str) -> list:
        rows = list(self.services)
        if mode == "cap":
            rows.sort(key=lambda s: (s.max or 0) - (s.live or 0), reverse=True)
        elif mode == "name":
            rows.sort(key=lambda s: s.unit)
        else:
            rows.sort(key=lambda s: s.live or 0, reverse=True)
        return rows


# ---------------------------------------------------------------- modal

class ConfirmScreen(ModalScreen[bool]):
    """Yes/no for anything that stops something."""

    BINDINGS = [("escape", "dismiss(False)", "cancel")]

    def __init__(self, title: str, detail: str, dangerous: bool = True) -> None:
        super().__init__()
        self._title = title
        self._detail = detail
        self._dangerous = dangerous

    def compose(self) -> ComposeResult:
        with Vertical(id="boot-box"):
            yield Label("[b]%s[/b]\n" % self._title, markup=True)
            yield Label(self._detail)
            yield Button("Do it", variant="error" if self._dangerous else "primary",
                         id="confirm-yes")
            yield Button("Cancel", id="confirm-no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-yes")


class BootScreen(ModalScreen[bool]):

    BINDINGS = [("escape", "dismiss(False)", "cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(id="boot-box"):
            yield Label("[b]Return to Orbis[/b]\n", markup=True)
            yield Label("The console powers off and the next boot is the PS4\n"
                        "system software. Vue After Free needs a reachable host\n"
                        "after the reset — have the payload host up first.\n")
            yield Label("Nothing on disk changes. The Arch install survives.")
            yield Button("Reset", variant="error", id="boot-yes")
            yield Button("Stay", variant="primary", id="boot-no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "boot-yes")


# ---------------------------------------------------------------- app

class ApuApp(App):
    TITLE = "apu"
    SUB_TITLE = "PS4 control"
    CSS = """
    Screen { background: $surface; }
    TabbedContent { height: 1fr; }
    TabPane { padding: 1 2; }
    #thermal { height: auto; border: round $primary; padding: 1 2; }
    #memory { height: auto; border: round $success; padding: 1 2; }
    .spark { height: 3; margin: 1 0; }
    #spark-apu { color: $error; }
    #spark-cpu { color: $warning; }
    DataTable { height: 1fr; border: round $accent; }
    #svc-hint { height: 1; color: $text-muted; }
    BootScreen { align: center middle; }
    #boot-box { width: 60; height: auto; border: round $error; background: $surface; padding: 1 2; }
    #boot-box Button { margin: 1 2 0 0; }
    """
    BINDINGS = [
        ("p", "cycle_profile", "Profile"),
        ("r", "restore", "Restore clock"),
        ("m", "cycle_sort", "Sort"),
        ("t", "cycle_tab", "Next tab"),
        ("g", "game_start", "Start game"),
        ("G", "game_stop", "Stop game"),
        ("f", "game_recover", "Revert"),
        ("1", "set_profile('quiet')", "Quiet"),
        ("2", "set_profile('balanced')", "Balanced"),
        ("3", "set_profile('stream')", "Stream"),
        ("4", "set_profile('max')", "Max"),
        ("b", "boot", "To Orbis"),
        ("k", "stop_unit", "Stop"),
        ("s", "start_unit", "Start"),
        ("R", "restart_unit", "Restart"),
        ("x", "kill_group", "Kill procs"),
        ("q", "quit", "Quit"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.rig = Rig()
        self.sort_mode = "anon"
        self.events: list = []
        self.timeline: list[dict] = []
        self.state_doc: dict | None = None
        self.proc_rows: list[dict] = []
        self.game_profiles: list[dict] = []
        self.mem_units: list = []
        self.svc_units: list = []

    # -- layout ------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent(initial="tab-thermal"):
            with TabPane("Game", id="tab-game"):
                yield Static(id="game-panel", markup=False)
                yield Label("profiles · [b]g[/b] start · [b]G[/b] stop · [b]r[/b] recover",
                            markup=True)
                yield DataTable(id="game-table")
            with TabPane("Thermal", id="tab-thermal"):
                yield Static(id="thermal", markup=False)
                yield Label("APU · last 4 minutes")
                yield Sparkline(id="spark-apu")
                yield Label("CPU · last 4 minutes")
                yield Sparkline(id="spark-cpu")
            with TabPane("Memory", id="tab-memory"):
                yield Static(id="memory", markup=False)
                yield Label("top consumers · [b]m[/b] changes sort", markup=True)
                yield DataTable(id="mem-table")
            with TabPane("Processes", id="tab-procs"):
                yield Label("grouped by application, PSS — shared pages counted once",
                            markup=False)
                yield DataTable(id="proc-table")
            with TabPane("Services", id="tab-services"):
                yield Label(id="svc-hint")
                yield DataTable(id="svc-table")
            with TabPane("Events", id="tab-events"):
                yield DataTable(id="evt-table")
            with TabPane("Audit", id="tab-audit"):
                yield DataTable(id="audit-table")
        yield Footer()

    def on_mount(self) -> None:
        signal.signal(signal.SIGHUP, lambda *_: self.exit())
        self.set_interval(2.0, self._terminal_alive)
        for table_id, columns in (
            ("#mem-table", ("unit", "anon", "cache", "cap", "state")),
            ("#proc-table", ("group", "MiB", "procs", "largest process")),
            ("#svc-table", ("unit", "anon", "cache", "cap", "oom", "state")),
            ("#evt-table", ("time", "kind", "temp", "clock", "detail")),
            ("#audit-table", ("unit", "kind", "detail")),
            ("#game-table", ("profile", "cores", "units", "launch")),
        ):
            table = self.query_one(table_id, DataTable)
            table.add_columns(*columns)
            table.cursor_type = "row"
            table.zebra_stripes = True

        self.timeline = state.read_timeline()
        self.refresh_state()
        self.load_rig()
        self.set_interval(1.0, self.refresh_state)
        self.set_interval(2.0, self.refresh_events)
        self.set_interval(6.0, self.load_rig)

    # -- workers -----------------------------------------------------------

    @work(thread=True, exclusive=True, group="rig")
    def load_rig(self) -> None:
        try:
            self.rig.load()
            from . import ledger as ledger_mod
            self.proc_rows = ledger_mod.ledger()
        except Exception as exc:                        # keep the UI alive
            self.rig.error = "%s" % exc
        self.call_from_thread(self.refresh_rig_panels)

    # -- refresh -----------------------------------------------------------

    def _terminal_alive(self) -> None:
        """A dead pty must not leave this spinning in the background."""
        if not sys.stdin.isatty():
            self.exit()

    def refresh_state(self) -> None:
        self.state_doc = state.read_state()
        self.timeline = state.read_timeline()
        doc = self.state_doc

        thermal = self.query_one("#thermal", Static)
        if doc is None:
            thermal.update(Text("apu daemon is not running\nsudo systemctl start apu.service",
                                style="bold yellow"))
        else:
            thermal.update(thermal_view(doc, self.timeline))
            self.sub_title = "%s · %.1fC · %s" % (
                doc.get("profile", ""),
                (doc.get("sensors", {}).get("apu_mc") or 0) / 1000.0,
                khz(doc.get("cur_khz")),
            )

        apu = [p["a"] / 1000.0 for p in self.timeline if p.get("a") is not None]
        cpu = [p["c"] / 1000.0 for p in self.timeline if p.get("c") is not None]
        self.query_one("#spark-apu", Sparkline).data = apu or [0.0]
        self.query_one("#spark-cpu", Sparkline).data = cpu or [0.0]

    def refresh_rig_panels(self) -> None:
        self.query_one("#memory", Static).update(memory_view(self.rig))
        self.fill_mem_table()
        self.fill_svc_table()
        self.fill_proc_table()
        self.fill_audit_table()
        self.query_one("#svc-hint", Label).update(
            "sorted by %s · %d units · press m to change" % (self.sort_mode, len(self.rig.services))
            if not self.rig.error else "[red]%s[/red]" % self.rig.error)

    def fill_mem_table(self) -> None:
        table = self.query_one("#mem-table", DataTable)
        table.clear()
        self.mem_units = self.rig.sorted(self.sort_mode)[:14]
        for svc in self.mem_units:
            table.add_row(svc.unit, mib(svc.live), mib(svc.cache), mib(svc.max),
                          svc.state, key="%s:%s" % (svc.kind, svc.unit))

    def fill_svc_table(self) -> None:
        table = self.query_one("#svc-table", DataTable)
        table.clear()
        self.svc_units = self.rig.sorted(self.sort_mode)[:40]
        for svc in self.svc_units:
            table.add_row(svc.unit, mib(svc.live), mib(svc.cache), mib(svc.max),
                          str(svc.oom) if svc.oom is not None else "—",
                          svc.state, key="%s:%s" % (svc.kind, svc.unit))



    def fill_game_table(self) -> None:
        table = self.query_one("#game-table", DataTable)
        table.clear()
        self.game_profiles = forge_profiles()
        for row in self.game_profiles:
            table.add_row(row["name"], row["cores"], str(row["units"]), row["launch"] or "—",
                          key=row["name"])

        panel = self.query_one("#game-panel", Static)
        state = forge_state()
        if state and forge_alive(state.get("pid")):
            started = state.get("started") or time.time()
            body = Text()
            body.append("session   ", style="dim")
            body.append("%s\n" % state.get("profile"), style="bold cyan")
            body.append("command   %s\n" % state.get("command"))
            body.append("running   %s\n" % fmt_span(time.time() - started))
            last = forge_last_session()
            if last:
                fps = last.get("fps") or {}
                therm = last.get("thermals") or {}
                if fps:
                    body.append("fps       avg %s  p1 %s  1%% low %s\n"
                                % (fps.get("avg"), fps.get("p1"), fps.get("low1")))
                body.append("thermal   throttles %s" % therm.get("throttles", 0))
            panel.update(body)
        else:
            last = forge_last_session()
            text = Text()
            text.append("no session running\n", style="yellow")
            text.append("select a profile and press g to start it\n", style="dim")
            if last:
                text.append("\nlast       %s · %s · %s MiB peak\n"
                            % (last.get("profile"), fmt_span(last.get("seconds") or 0),
                               last.get("peak_mb")))
                fps = last.get("fps") or {}
                if fps:
                    text.append("           avg %s fps, 1%% low %s\n"
                                % (fps.get("avg"), fps.get("low1")))
            panel.update(text)

    def fill_proc_table(self) -> None:
        table = self.query_one("#proc-table", DataTable)
        table.clear()
        for row in self.proc_rows[:24]:
            table.add_row(row["name"], "%.0f" % (row["pss_kb"] / 1024),
                          str(row["procs"]), row["cmd"], key=row["name"])

    def fill_audit_table(self) -> None:
        table = self.query_one("#audit-table", DataTable)
        table.clear()
        rows = audit_rows(self.rig)
        for unit, kind, detail in rows:
            table.add_row(unit, kind, detail, key="%s:%s" % (unit, kind))
        if not rows:
            table.add_row("—", "—", "nothing to fix")

    def refresh_events(self) -> None:
        db = os.environ.get("APU_DB", "/var/lib/apu/journal.db")
        try:
            conn = journal.connect(db, readonly=True)
            rows = journal.recent_events(conn, 25)
            conn.close()
        except Exception:
            rows = []
        table = self.query_one("#evt-table", DataTable)
        table.clear()
        if not rows:
            table.add_row("—", "—", "—", "—", "no threshold events yet")
            return
        for row in rows:
            detail = row["note"] or ""
            if row["kind"] in ("hot", "critical") and row["top"]:
                try:
                    detail = detail or ", ".join(t["comm"] for t in json.loads(row["top"])[:4])
                except (TypeError, ValueError):
                    pass
            move = ""
            if row["prev_khz"] and row["freq_khz"]:
                move = "%.1f→%.1f" % (row["prev_khz"] / 1e6, row["freq_khz"] / 1e6)
            table.add_row(
                time.strftime("%H:%M:%S", time.localtime(row["ts"])),
                row["kind"],
                fmt_temp(row["temp_mc"]).strip(),
                move,
                detail,
            )

    # -- actions -----------------------------------------------------------

    def _send(self, command: dict) -> None:
        try:
            with open(CMD_PATH, "w", encoding="utf-8") as fh:
                json.dump(command, fh)
            self.notify(json.dumps(command), title="sent", timeout=1.5)
        except OSError as exc:
            self.notify("cannot reach the daemon: %s" % exc, severity="error")

    def action_cycle_profile(self) -> None:
        current = (self.state_doc or {}).get("profile", control.DEFAULT)
        idx = control.ORDER.index(current) if current in control.ORDER else 0
        self._send({"cmd": "profile", "name": control.ORDER[(idx + 1) % len(control.ORDER)]})

    def action_set_profile(self, name: str) -> None:
        self._send({"cmd": "profile", "name": name})

    def action_restore(self) -> None:
        self._send({"cmd": "reset"})

    def action_cycle_sort(self) -> None:
        self.sort_mode = SORTS[(SORTS.index(self.sort_mode) + 1) % len(SORTS)]
        self.fill_mem_table()
        self.fill_svc_table()
        self.query_one("#svc-hint", Label).update(
            "sorted by %s · %d units · press m to change" % (self.sort_mode, len(self.rig.services)))

    def action_cycle_tab(self) -> None:
        tabs = self.query_one(TabbedContent)
        order = ["tab-game", "tab-thermal", "tab-memory", "tab-procs",
                 "tab-services", "tab-events", "tab-audit"]
        current = tabs.active
        nxt = order[(order.index(current) + 1) % len(order)] if current in order else order[0]
        tabs.active = nxt

    def _active_tab(self) -> str:
        return self.query_one(TabbedContent).active

    def _picked(self, table_id: str, rows: list):
        table = self.query_one(table_id, DataTable)
        index = table.cursor_row
        if rows and 0 <= index < len(rows):
            return rows[index]
        return None

    def _selected_service(self):
        tab = self._active_tab()
        if tab == "tab-memory":
            return self._picked("#mem-table", self.mem_units)
        if tab == "tab-services":
            return self._picked("#svc-table", self.svc_units)
        return None

    @work(thread=True, group="act")
    def run_command(self, argv: list[str], what: str) -> None:
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=25)
            ok = done.returncode == 0
            message = (done.stdout or done.stderr).strip()[:70] or ("ok" if ok else "failed")
        except (OSError, subprocess.SubprocessError) as exc:
            ok, message = False, str(exc)[:70]
        self.call_from_thread(self.notify, "%s: %s" % (what, message),
                              severity="information" if ok else "error", timeout=3)
        self.call_from_thread(self.load_rig)

    def _confirm_then(self, title: str, detail: str, action) -> None:
        def done(confirmed: bool | None) -> None:
            if confirmed:
                action()
        self.push_screen(ConfirmScreen(title, detail), done)

    def _unit_ask(self, verb: str, svc) -> None:
        """System units belong to the root daemon; the TUI only asks it.

        Nothing here may ever run sudo: this panel is used from a tab the
        operator is looking at, and a password prompt mid-list is a bug.
        """
        self._send({"cmd": "unit", "verb": verb, "unit": svc.unit})

    def action_stop_unit(self) -> None:
        svc = self._selected_service()
        if svc is None:
            self.notify("select a row in Memory or Services", severity="warning")
            return
        self._confirm_then(
            "Stop %s?" % svc.unit,
            "frees about %s of anonymous memory\nstate: %s" % (mib(svc.live), svc.state),
            lambda: self._unit_ask("stop", svc))

    def action_start_unit(self) -> None:
        svc = self._selected_service()
        if svc is None:
            self.notify("select a row in Memory or Services", severity="warning")
            return
        self._unit_ask("start", svc)

    def action_restart_unit(self) -> None:
        svc = self._selected_service()
        if svc is None:
            self.notify("select a row in Memory or Services", severity="warning")
            return
        self._unit_ask("restart", svc)

    def action_kill_group(self) -> None:
        if self._active_tab() != "tab-procs":
            self.notify("the Process tab is where kill works", severity="warning")
            return
        row = self._picked("#proc-table", self.proc_rows)
        if row is None:
            self.notify("select a group first", severity="warning")
            return
        pids = [p for p in row.get("pids", []) if p > 1 and p != os.getpid()]

        def kill() -> None:
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    continue
            self.notify("SIGTERM to %d process(es) in %s" % (len(pids), row["name"]))
            self.set_timer(1.5, self.load_rig)

        self._confirm_then(
            "Kill %s?" % row["name"],
            "SIGTERM to %d process(es), freeing about %.0f MiB"
            % (len(pids), row["pss_kb"] / 1024), kill)

    def _forge(self, argv: list[str], detach: bool = False) -> None:
        try:
            if detach:
                subprocess.Popen(argv, start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.notify("started: %s" % " ".join(argv))
            else:
                done = subprocess.run(argv, capture_output=True, text=True, timeout=30)
                self.notify((done.stdout or done.stderr).strip()[:70] or "ok")
        except (OSError, subprocess.SubprocessError) as exc:
            self.notify("forge: %s" % exc, severity="error", timeout=4)

    def action_game_start(self) -> None:
        if self._active_tab() != "tab-game":
            self.notify("open the Game tab first", severity="warning")
            return
        row = self._picked("#game-table", self.game_profiles)
        if row is None:
            self.notify("select a profile first", severity="warning")
            return
        if forge_state() and forge_alive((forge_state() or {}).get("pid")):
            self.notify("a session is already running", severity="warning")
            return
        self._forge(["forge", "run", row["name"]], detach=True)

    def action_game_stop(self) -> None:
        self._forge(["forge", "stop"])

    def action_game_recover(self) -> None:
        self._forge(["forge", "recover"])

    def action_boot(self) -> None:
        def done(confirmed: bool | None) -> None:
            if not confirmed:
                return
            self.exit(result="boot")
        self.push_screen(BootScreen(), done)


# ---------------------------------------------------------------- entry points

STATE_DIR = os.path.join(os.path.expanduser("~"), ".local/state/forge")
FORGE_STATE = os.path.join(STATE_DIR, "state.json")
FORGE_SESSIONS = os.path.join(STATE_DIR, "sessions")

def forge_state() -> dict | None:
    try:
        with open(FORGE_STATE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def forge_last_session() -> dict | None:
    try:
        files = sorted(os.listdir(FORGE_SESSIONS))
    except OSError:
        return None
    for name in reversed(files):
        try:
            with open(os.path.join(FORGE_SESSIONS, name), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            continue
    return None


def forge_profiles() -> list[dict]:
    """Read the profile table the way forge itself does, without importing it."""
    rows = []
    for name in ("minecraft", "roblox", "horizon", "default"):
        rows.append({"name": name, "cores": "0-3", "units": 0, "launch": ""})
    try:
        sys.path.insert(0, "/home/abc/Projects/forge")
        from forge import profiles as forge_profiles_mod  # type: ignore
        table = forge_profiles_mod.load()
        rows = [{"name": n,
                 "cores": ",".join(str(c) for c in p.cores),
                 "units": len(p.stop_units),
                 "launch": p.launch}
                for n, p in ((n, table[n]) for n in ("minecraft", "roblox", "horizon", "default")
                             if n in table)]
    except Exception:
        pass
    return rows


def fmt_span(seconds: float) -> str:
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return "%dh%02dm" % (hours, minutes) if hours else "%dm%02ds" % (minutes, sec)


def forge_alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False



def run() -> int:
    if not sys.stdout.isatty():
        return dump()
    app = ApuApp()
    result = app.run()
    if result == "boot":
        from . import boot
        return boot.go(assume_yes=False)
    return 0


def dump() -> int:
    """One frame, no alt screen — for pipes, logs and screenshots."""
    from rich.console import Console

    console = Console()
    doc = state.read_state()
    rig = Rig()
    try:
        rig.load()
    except Exception as exc:
        rig.error = str(exc)

    if doc is None:
        console.print(Text("apu daemon is not running", style="bold yellow"))
    else:
        console.print(thermal_view(doc, state.read_timeline()))
    console.print()
    console.print(memory_view(rig))
    console.print()
    table = Table(title="SERVICES", title_justify="left")
    for column in ("unit", "anon", "cache", "cap", "state"):
        table.add_column(column, justify="right" if column != "unit" else "left")
    for svc in rig.sorted("anon")[:10]:
        table.add_row(svc.unit, mib(svc.live), mib(svc.cache), mib(svc.max), svc.state)
    console.print(table)
    return 0