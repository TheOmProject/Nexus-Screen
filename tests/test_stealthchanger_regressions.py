"""Regression tests for v0.2.0-beta.7: multi-tool (StealthChanger) printers, print errors, read-only mode,
lost/restored Moonraker links and capability retries.

The real MoonrakerClient talks HTTP to a small fake Moonraker running in this process (localhost only), so
reconnection, Moonraker restarts and failed queries go through the same code as on a printer. The tool-changer
fixture is anonymised but mirrors the object list of the reported Voron 2.4 StealthChanger (5 tools): full object
names in toolchanger.tool_names / toolchanger.tool ("tool T0"), per-tool fan_generic part fans and no [fan], per-tool
neopixels, controller/exhaust fans, quad_gantry_level, no bed_mesh, no UNSELECT_TOOL. A second naming variant
("T0") covers older klipper-toolchanger builds. No address, hostname, serial or credential is used.

    QT_QPA_PLATFORM=offscreen python3 tests/test_stealthchanger_regressions.py [--captures DIR]
"""
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEventLoop, QTimer, qInstallMessageHandler
from PyQt6.QtWidgets import QApplication

qt_messages = []
qInstallMessageHandler(lambda _t, _c, msg: qt_messages.append(msg))
app = QApplication(sys.argv)

from nexus import theme  # noqa: E402  (after QApplication)
from nexus.app import MainWindow  # noqa: E402
from nexus.moonraker import client as client_mod  # noqa: E402
from nexus.moonraker.client import MoonrakerClient, normalise  # noqa: E402
from nexus.screens.control import control_notice  # noqa: E402

theme.load_fonts()
CAPTURES = sys.argv[sys.argv.index("--captures") + 1] if "--captures" in sys.argv else None
failures = []
callback_errors = []
_hook = sys.excepthook
sys.excepthook = lambda *exc: (callback_errors.append(exc[1]), _hook(*exc))


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what, flush=True)
    if not cond:
        failures.append(what)


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(cond, timeout_ms=8000, step=25):
    end = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < end:
        if cond():
            return True
        wait(step)
    return cond()


def capture(win, name):
    if CAPTURES:
        os.makedirs(CAPTURES, exist_ok=True)
        win.grab().save(os.path.join(CAPTURES, name + ".png"), "PNG")


# ── fake Moonraker ─────────────────────────────────────────────────────────────
class FakePrinter:
    """Klipper/Moonraker state behind the fake HTTP API. tools=0: conventional single-extruder printer."""

    def __init__(self, tools=0, naming="object", extruder_map=None):
        self.tools = tools
        self.naming = naming  # "object": tool_names ["tool T0"…] (current klipper-toolchanger); "bare": ["T0"…]
        self.extruder_map = extruder_map  # tool index -> extruder object (default: tool i -> i-th extruder)
        self.toolhead_extruder = None  # set to model Klipper keeping the last extruder after a tool is parked
        self.extra = {}            # extra objects -> status (chamber sensor variants, …)
        self.extra_settings = {}
        self.pin_values = {"caselight": 1.0, "beeper": 0.0}
        self.tc_status = "ready"
        self.extruders = ["extruder"] + [f"extruder{i}" for i in range(1, max(tools, 1))]
        self.webhooks = ("ready", "Printer is ready")
        self.print_state, self.print_msg = "standby", ""
        self.active = "extruder"
        self.temps = {e: [24.0, 0.0] for e in self.extruders}
        self.temps["heater_bed"] = [23.0, 0.0]
        self.homed = "xyz"
        self.scripts = []
        self.lists = 0
        self.config_queries = 0
        self.fail_config = 0       # next N configfile queries answer 500
        self.lock = threading.Lock()

    def objects(self):
        objs = ["webhooks", "print_stats", "virtual_sdcard", "toolhead", "gcode_move", "motion_report",
                "idle_timeout", "heater_bed", "configfile", "gcode_macro PRINT_START", "probe"] + self.extruders
        if self.tools:  # as reported by the StealthChanger printer (anonymised)
            objs += ["toolchanger", "tool_probe_endstop", "quad_gantry_level", "controller_fan controller_fan",
                     "heater_fan exhaust_fan", "output_pin caselight", "output_pin beeper", "gcode_macro T0",
                     "gcode_macro LOAD_FILAMENT"]
            for i in range(self.tools):
                objs += [f"tool T{i}", f"heater_fan T{i}_hotend_fan", f"fan_generic T{i}_part_fan", f"neopixel T{i}",
                         f"tmc2209 {self.extruders[i]}"]
        else:
            objs += ["fan", "heater_fan hotend_fan", "bed_mesh"]
        return objs + list(self.extra)

    def tool_extruder(self, i):
        return (self.extruder_map or {}).get(i, self.extruders[i])

    def tool_number(self):
        return next((i for i in range(self.tools) if self.tool_extruder(i) == self.active), -1)

    def tool_name(self, i):
        return f"tool T{i}" if self.naming == "object" else f"T{i}"

    def status(self, name):
        if name == "webhooks":
            return {"state": self.webhooks[0], "state_message": self.webhooks[1]}
        if name == "print_stats":
            return {"state": self.print_state, "message": self.print_msg, "filename": "",
                    "print_duration": 0.0, "total_duration": 0.0, "filament_used": 0.0, "info": {}}
        if name == "toolhead":
            return {"extruder": self.toolhead_extruder if self.toolhead_extruder is not None else self.active,
                    "homed_axes": self.homed, "axis_minimum": [0, 0, -5, 0],
                    "axis_maximum": [350, 350, 330, 0], "position": [10, 10, 10, 0], "max_velocity": 300,
                    "max_accel": 5000, "square_corner_velocity": 5}
        if name in self.temps:
            t, target = self.temps[name]
            out = {"temperature": t, "target": target, "power": 0.0}
            if name.startswith("extruder"):
                out.update(can_extrude=t >= 170, pressure_advance=0.04 + 0.001 * self.extruders.index(name))
            return out
        if name == "toolchanger":
            n = self.tool_number()
            return {"name": "toolchanger", "status": self.tc_status, "tool": self.tool_name(n) if n >= 0 else None,
                    "tool_number": n, "detected_tool": None, "detected_tool_number": -1, "has_detection": False,
                    "tool_numbers": list(range(self.tools)), "tool_names": [self.tool_name(i) for i in range(self.tools)],
                    "params_safe_y": 120, "params_dropoff_path": [{"y": 9.5, "z": 4}]}
        if name.startswith("tool T"):
            i = int(name[6:])
            return {"name": f"tool T{i}", "toolchanger": "toolchanger", "tool_number": i, "extruder": self.tool_extruder(i),
                    "extruder_stepper": None, "fan": f"T{i}_part_fan", "active": i == self.tool_number(),
                    "gcode_x_offset": 0.0, "gcode_y_offset": 0.0, "gcode_z_offset": 0.0, "params_park_x": 10.0 + 85 * i}
        if name.startswith("neopixel "):
            return {"color_data": [[0.0, 0.0, 0.0, 0.0]]}
        if name.startswith("output_pin "):
            return {"value": self.pin_values.get(name[11:], 0.0)}
        if name in self.extra:
            return self.extra[name]
        if name == "gcode_move":
            return {"homing_origin": [0, 0, 0, 0], "gcode_position": [10, 10, 10, 0], "extrude_factor": 1.0}
        if name == "idle_timeout":
            return {"state": "Idle"}
        if name in ("fan",) or name.startswith(("heater_fan ", "fan_generic ", "controller_fan ")):
            return {"speed": 0.0}
        return {}

    def settings(self):
        s = {"heater_bed": {"min_temp": 0, "max_temp": 120}, "printer": {"kinematics": "corexy"},
             "gcode_macro print_start": {"gcode": "G28"}}
        for i, e in enumerate(self.extruders):
            s[e] = {"min_temp": 0, "max_temp": 300 - 10 * i, "min_extrude_temp": 170 + i,
                    "max_extrude_only_distance": 100 + i, "max_extrude_only_velocity": 20}
        s.update(self.extra_settings)
        s["output_pin caselight"] = {"pin": "PE6", "pwm": True, "value": 1.0, "scale": 1.0}
        s["output_pin beeper"] = {"pin": "PA8", "pwm": False}
        if self.tools:
            s["toolchanger"] = {}
            for i in range(self.tools):
                s[f"tool t{i}"] = {"extruder": self.tool_extruder(i), "tool_number": i, "fan": f"T{i}_part_fan"}
                s[f"fan_generic t{i}_part_fan"] = {"pin": f"nhk{i}:gpio5"}
        return s

    def gcode_help(self):
        cmds = {c: "" for c in ("SET_HEATER_TEMPERATURE", "TURN_OFF_HEATERS", "PID_CALIBRATE", "SAVE_CONFIG",
                                "SET_FAN_SPEED", "SET_GCODE_OFFSET", "FIRMWARE_RESTART", "PRINT_START",
                                "SET_PRESSURE_ADVANCE", "RESTORE_GCODE_STATE", "SAVE_GCODE_STATE", "SET_PIN")}
        if self.tools:  # the reported printer has SELECT_TOOL / INITIALIZE_TOOLCHANGER but no UNSELECT_TOOL
            cmds.update({c: "" for c in ("SELECT_TOOL", "INITIALIZE_TOOLCHANGER", "SET_TOOL_TEMPERATURE",
                                         "SET_LED", "LOAD_FILAMENT", "UNLOAD_FILAMENT", "T0", "T1")})
        return cmds


class Handler(BaseHTTPRequestHandler):
    printer = None

    def log_message(self, *_):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        p = self.printer
        url = urlsplit(self.path)
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        with p.lock:
            if url.path == "/printer/objects/list":
                p.lists += 1
                return self._send(200, {"result": {"objects": p.objects()}})
            if url.path == "/printer/objects/query":
                if "configfile" in query:
                    p.config_queries += 1
                    if p.fail_config > 0:
                        p.fail_config -= 1
                        return self._send(500, {"error": {"message": "Internal error"}})
                    return self._send(200, {"result": {"status": {"configfile": {"settings": p.settings()}}}})
                if p.webhooks[0] == "disconnected":
                    return self._send(503, {"error": {"message": "Klippy Disconnected"}})
                return self._send(200, {"result": {"eventtime": time.monotonic(),
                                                   "status": {unquote(k): p.status(unquote(k)) for k in query}}})
            if url.path == "/printer/gcode/help":
                return self._send(200, {"result": p.gcode_help()})
            if url.path == "/printer/info":
                return self._send(200, {"result": {"hostname": "printer", "state": p.webhooks[0]}})
        return self._send(404, {"error": {"message": "Not Found"}})

    def do_POST(self):
        p = self.printer
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        with p.lock:
            if self.path.startswith("/printer/gcode/script"):
                p.scripts.append(body.get("script", ""))
                return self._send(200, {"result": "ok"})
            p.scripts.append(f"POST {self.path}")
        return self._send(200, {"result": "ok"})


class FakeMoonraker:
    def __init__(self, printer, port=0):
        self.printer = printer
        handler = type("H", (Handler,), {"printer": printer})
        ThreadingHTTPServer.allow_reuse_address = True
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def session(printer, allow_commands=True):
    srv = FakeMoonraker(printer)
    src = MoonrakerClient("127.0.0.1", srv.port, 100, allow_commands=allow_commands)
    win = MainWindow(src)
    win.show()
    src.start()
    ok = wait_until(lambda: win._data.get("connected") and win._data.get("capabilities_ready")
                    and win._data.get("operations"))
    return srv, src, win, ok


def close(srv, win):
    win._source._timer.stop()  # a closed window's client must not keep polling a stopped server
    win._source._caps_timer.stop()
    win._source.blockSignals(True)  # an in-flight reply finishing later must not touch the next test
    win.close()
    win.deleteLater()
    wait(50)
    try:
        srv.stop()
    except Exception:
        pass


# ── 1. pure normalisation: states and active extruder ──────────────────────────
base = {"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"}, "heater_bed": {},
        "extruder": {"temperature": 30, "target": 0, "can_extrude": False},
        "extruder2": {"temperature": 215, "target": 215, "can_extrude": True, "pressure_advance": 0.05}}
d = normalise({**base, "toolhead": {"extruder": "extruder"}}, None)
check(d["active_extruder"] == "extruder" and d["nozzle"] == (30, 0), "conventional: nozzle = extruder")
d = normalise({**base, "toolhead": {"extruder": "extruder2"}}, None)
check(d["active_extruder"] == "extruder2" and d["nozzle"] == (215, 215) and d["extruder"]["can_extrude"]
      and d["extruder"]["pa"] == 0.05, "StealthChanger: nozzle, can_extrude and PA follow toolhead.extruder (T2)")
d = normalise({**base, "toolhead": {"extruder": ""}}, None)
check(d["active_extruder"] is None and d["nozzle"] is None and not d["extruder"]["can_extrude"],
      "no tool mounted: no nozzle reading, extrusion impossible")
d = normalise({k: v for k, v in base.items() if k != "extruder2"}, None)
check(d["active_extruder"] == "extruder" and d["nozzle"] == (30, 0), "no toolhead object reported: falls back to 'extruder'")
d = normalise({**base, "print_stats": {"state": "error", "message": "Tool not detected"}}, None)
check(d["state"] == "print_error" and d["message"] == "Tool not detected",
      "print_stats error (failed print, Klipper ready) -> print_error, not a Klipper error")
d = normalise({**base, "webhooks": {"state": "shutdown", "state_message": "MCU shutdown"},
               "print_stats": {"state": "error", "message": "x"}}, None)
check(d["state"] == "error" and d["message"] == "MCU shutdown", "Klipper shutdown stays 'error' with Klipper's message")
check(control_notice({"connected": False}, True).startswith("Disconnected"), "notice: disconnected")
check(control_notice({"connected": True, "state": "standby"}, False).startswith("View-only"), "notice: view-only mode")
check(control_notice({"connected": True, "state": "error"}, True).startswith("Klipper is not ready"),
      "notice: Klipper not ready (safety lock)")
check(control_notice({"connected": True, "state": "standby", "capabilities_ready": True}, True) is None,
      "notice: none when controls follow the printer")

# ── 2. conventional single-extruder printer, live client ───────────────────────
conv = FakePrinter(tools=0)
srv, src, win, ok = session(conv)
check(ok, "conventional: connected, capabilities read")
check(win._data["stealthchanger"] is None and win._data["active_extruder"] == "extruder", "conventional: no tool changer detected")
check(win._data["extruder_cfg"]["max_chunk"] == 100, "conventional: extrusion limits from [extruder]")
check(win.can("set_heater") and win.can("home") and win.can("preheat"), "conventional: controls available")
win.push(win.temperature_screen); wait(50)
win.temperature_screen.preset_tiles[0].click(); wait(400)
check(any("HEATER=extruder TARGET=220" in s and "HEATER=heater_bed TARGET=60" in s for s in conv.scripts),
      f"conventional: PLA preset heats extruder + bed ({conv.scripts[-1:]})")
check(win.temperature_screen.cards["extruder"].label == "Nozzle", "conventional: card labelled 'Nozzle'")
conv.temps["extruder"] = [182.0, 220.0]
check(wait_until(lambda: win.home.temps._vals.get("nozzle") == (182, 220)), "temperature update reaches Home")
check(wait_until(lambda: win._root.topbar._temps[0] == ("N", 182)), "temperature update reaches the top bar")
win.control.set_data(win._data, True)
check(win.control.notice is None, "conventional + commands: Control shows no warning")
capture(win, "01-conventional-temperature")
close(srv, win)

# ── 3. StealthChanger with T2 mounted ──────────────────────────────────────────
sc = FakePrinter(tools=5)
sc.active = "extruder2"
sc.temps["extruder"] = [24.0, 0.0]
sc.temps["extruder2"] = [150.0, 0.0]
srv, src, win, ok = session(sc)
check(ok, "StealthChanger: connected, capabilities read")
d = win._data
check(d["stealthchanger"] and d["stealthchanger"]["active"] == 2 and len(d["stealthchanger"]["tools"]) == 5,
      "StealthChanger: 5 tools, T2 active")
check(d["nozzle"] == (150.0, 0.0), f"StealthChanger: nozzle shows T2, not docked T0 ({d['nozzle']})")
check(d["extruder_cfg"]["min_extrude_temp"] == 172 and d["extruder_cfg"]["max_chunk"] == 102,
      "StealthChanger: extrusion limits from [extruder2]")
check(set(d["limits"]) >= {"extruder", "extruder1", "extruder2", "extruder3", "extruder4", "heater_bed"},
      "StealthChanger: heater limits for every tool")
win.push(win.temperature_screen); wait(50)
card = win.temperature_screen.cards["extruder"]
check(card.key == "extruder2" and card.label == "Nozzle T2", f"Temperature card follows T2 ({card.key}, {card.label})")
capture(win, "02-stealthchanger-temperature-T2")
win.temperature_screen.preset_tiles[1].click(); wait(400)
check(sc.scripts and "HEATER=extruder2 TARGET=230" in sc.scripts[-1] and "HEATER=extruder " not in sc.scripts[-1] + " ",
      f"preset heats mounted T2, never docked T0 ({sc.scripts[-1:]})")
win.open_keypad("extruder2"); wait(30)
check(win.keypad.isVisible(), "keypad opens for extruder2 (no KeyError on tool heaters)")
win.keypad.hide()
# Filament load heats the mounted tool and waits for it
win.back(); win.push(win.filament_screen); wait(50)
n = len(sc.scripts)
check(win.filament_job.start("Loading", 50, 5, temp=220), "load starts on T2")
wait(400)
check(any("HEATER=extruder2 TARGET=220" in s for s in sc.scripts[n:]), f"load heats T2 ({sc.scripts[n:]})")
check(win.filament_job.state == "Heating", "load waits while T2 heats")
# tool change while heating: the job must stop, nothing extruded with the new tool
sc.active = "extruder3"
sc.temps["extruder3"] = [230.0, 230.0]
check(wait_until(lambda: win.filament_job.state == "Idle"), "tool change while heating cancels the load")
wait(300)
check(not any("G1 E" in s for s in sc.scripts), "no extrusion sent after the tool change")
# temperatures of the new tool show immediately
check(wait_until(lambda: win._data.get("nozzle") == (230.0, 230.0)), "nozzle reading switches to T3 after the change")
# no tool mounted
sc.active = ""
check(wait_until(lambda: win._data.get("active_extruder") is None), "unmounted: no active extruder")
win.back(); win.push(win.temperature_screen); wait(100)
check(not win.temperature_screen.cards["extruder"].isVisible(), "unmounted: no nozzle card")
check(not any(t.isEnabled() for t in win.temperature_screen.preset_tiles), "unmounted: presets disabled")
check(not win.filament_job.start("Loading", 50, 5, temp=220), "unmounted: filament load refused")
check(win.can("tool_select"), "unmounted: tool selection still available")
close(srv, win)

# ── 3b. real klipper-toolchanger object format ───────────────────────────────
from nexus.moonraker import stealthchanger as sc_mod  # noqa: E402
real_tc = {"tool_names": ["tool T0", "tool T1", "tool T2"], "tool_numbers": [0, 1, 2], "tool": "tool T1",
           "tool_number": 1, "status": "ready"}
objs = {"toolchanger": real_tc,
        "tool T0": {"extruder": "extruder2", "fan": "T0_part_fan"},
        "tool T1": {"extruder": "extruder", "fan": "T1_part_fan"},
        "tool T2": {"extruder": "extruder1", "fan": "T2_part_fan"}}
parsed = sc_mod.parse(objs, {"tool T1": {"color": "#FF0000", "material": "PETG"}})
check(parsed["tools"] == ["T0", "T1", "T2"], f"tool_names 'tool T0' shown as 'T0' ({parsed['tools']})")
check(parsed["active"] == 1, "active tool from tool_number with object names")
check([t["extruder"] for t in parsed["details"]] == ["extruder2", "extruder", "extruder1"],
      "each tool's extruder read from its 'tool Tn' object (non-sequential mapping)")
check(parsed["details"][1]["fan"] == "T1_part_fan", "tool part fan reported")
check(parsed["details"][1]["material"] == "PETG" and parsed["details"][1]["color"] == "#FF0000",
      "colour/material saved under the old 'tool T1' key still found")
parsed = sc_mod.parse({"toolchanger": {**real_tc, "tool_number": None, "tool": "tool T2"}, **{k: v for k, v in objs.items() if k != "toolchanger"}})
check(parsed["active"] == 2, "active tool from the 'tool' name when tool_number is missing")
bare = sc_mod.parse({"toolchanger": {"tool_names": ["T0", "T1"], "tool_numbers": [0, 1], "tool": "T1", "tool_number": -1},
                     "tool T0": {"extruder": "extruder"}, "tool T1": {"extruder": "extruder1"}})
check(bare["tools"] == ["T0", "T1"] and bare["active"] == 1 and bare["details"][1]["extruder"] == "extruder1",
      "bare tool names ('T0') still supported")
none = sc_mod.parse({"toolchanger": {**real_tc, "tool_number": -1, "tool": None}})
check(none["active"] is None, "tool_number -1: no active tool")
from nexus.moonraker.client import active_extruder  # noqa: E402
kept = {**objs, "toolhead": {"extruder": "extruder2"},
        "toolchanger": {**real_tc, "tool_number": -1, "tool": None}}
check(active_extruder(kept, sc_mod.parse(kept)) is None,
      "no tool mounted although Klipper keeps the last extruder in toolhead.extruder -> no active extruder")
changing = {**objs, "toolhead": {"extruder": "extruder"}, "toolchanger": {**real_tc, "status": "changing"}}
check(active_extruder(changing, sc_mod.parse(changing)) is None, "tool change in progress -> no active extruder")
mismatch = {**objs, "toolhead": {"extruder": "extruder3"}, "toolchanger": real_tc}  # T1 says [extruder]
check(active_extruder(mismatch, sc_mod.parse(mismatch)) is None, "tool/extruder disagreement -> fail safe (None)")
agree = {**objs, "toolhead": {"extruder": "extruder"}, "toolchanger": real_tc}
check(active_extruder(agree, sc_mod.parse(agree)) == "extruder", "tool and toolhead agree -> that extruder")

mp = FakePrinter(tools=5, extruder_map={0: "extruder1", 1: "extruder"})
mp.active = "extruder"  # tool T1 mounted, which drives [extruder]
mp.temps["extruder"] = [201.0, 205.0]
srv, src, win, ok = session(mp)
check(ok, "real format: connected")
d = win._data
check(d["stealthchanger"]["tools"] == ["T0", "T1", "T2", "T3", "T4"] and d["stealthchanger"]["active"] == 1,
      f"real format: tools T0..T4, T1 active ({d['stealthchanger']['tools']}, {d['stealthchanger']['active']})")
check(d["nozzle"] == (201.0, 205.0), "real format: nozzle follows toolhead.extruder of the mounted tool")
win.push(win.temperature_screen); wait(80)
check(win.temperature_screen.cards["extruder"].label == "Nozzle T1",
      f"real format: card names the tool, not the object ({win.temperature_screen.cards['extruder'].label})")
check(not win.can("tool_park") and win.can("tool_select") and win.can("tc_initialize"),
      "only registered tool commands offered (no UNSELECT_TOOL on this printer)")
fans = {f["id"]: f["kind"] for f in d["fans"]}
check(fans.get("fan_generic T1_part_fan") == "generic" and "fan" not in fans and fans.get("controller_fan controller_fan") == "auto",
      "per-tool part fans are generic fans; no [fan] -> no M106 card")
check(len(d["lights"]) == 6 and any(l["id"] == "output_pin caselight" for l in d["lights"]),
      f"per-tool neopixels and the caselight pin listed ({[l['id'] for l in d['lights']]})")
check(d["macros"].get("PRINT_START") is not None, "macros read from the real-style config")
win.open_addon("stealthchanger"); wait(120)
check(win.stack.currentWidget() is win.sc_dashboard, "StealthChanger dashboard opens")
capture(win, "05-stealthchanger-dashboard")
win.push(win.sc_controls); wait(120)
check(not win.sc_controls.park.isEnabled(), "Park disabled when UNSELECT_TOOL is not registered")
check([b._text for b in win.sc_controls.tool_buttons[:5]] == ["T0", "T1", "T2", "T3", "T4"],
      "tool buttons show T0..T4")
capture(win, "06-stealthchanger-controls")
win.sc_controls.detail.material_btn.click(); wait(80)
win.material_picker.hide()
# Klipper keeps [extruder] in toolhead.extruder after T1 is parked: nothing may heat or extrude
mp.toolhead_extruder = "extruder"
mp.active = ""
check(wait_until(lambda: win._data["stealthchanger"]["active"] is None), "parked: tool changer reports no tool")
check(win._data.get("active_extruder") is None and win._data.get("nozzle") is None,
      "parked + stale toolhead.extruder: no active extruder, no nozzle reading")
n = len(mp.scripts)
win._reset_to(win.home); win.push(win.temperature_screen); wait(100)
check(not any(t.isEnabled() for t in win.temperature_screen.preset_tiles), "parked + stale: presets disabled")
check(not win.temperature_screen.cards["extruder"].isVisible(), "parked + stale: no nozzle card")
check(not win.filament_job.start("Loading", 50, 5, temp=220), "parked + stale: filament load refused")
win.home.temps.set_data(win._data)
check(win.home.temps._active is None, "parked + stale: Home nozzle tile not editable")
wait(300)
check(not any("SET_HEATER_TEMPERATURE HEATER=extruder" in s_ for s_ in mp.scripts[n:]),
      f"parked + stale: no heater command sent ({mp.scripts[n:]})")
mp.toolhead_extruder = None
mp.tc_status = "changing"
mp.active = "extruder2"
check(wait_until(lambda: win._data.get("stealthchanger", {}).get("status") == "changing"), "tool change in progress seen")
check(win._data.get("active_extruder") is None, "tool change in progress: nozzle actions off")
mp.tc_status = "ready"
check(wait_until(lambda: win._data.get("active_extruder") == "extruder2"), "after the change: mounted tool's extruder")
close(srv, win)

# ── 4. failed print vs Klipper shutdown ───────────────────────────────────────
pr = FakePrinter(tools=5)
pr.print_state, pr.print_msg = "error", "Tool not detected, expected 1. Aborting the print."
srv, src, win, ok = session(pr)
check(ok and win._data["state"] == "print_error", "failed print reported as print_error")
wait(200)
check(not win.error_dialog.isVisible(), "failed print: no 'Klipper reported an error' dialog / Restart Klipper prompt")
check(win.can("home") and win.can("set_heater") and win.can("tool_select"),
      "failed print: Klipper is ready, controls stay usable")
check(win._root.topbar.label() == "Print Failed", f"top bar says Print Failed ({win._root.topbar.label()})")
check(win.home.status._view and win.home.status._view[0] == "print_error"
      and "Tool not detected" in win.home.status._view[2], "Home shows the print's own error message")
win._reset_to(win.home); wait(50)
capture(win, "03-print-failed-home")
pr.webhooks = ("shutdown", "MCU 'tool2' shutdown: Timer too close")
check(wait_until(lambda: win._data.get("state") == "error"), "Klipper shutdown -> error")
check(wait_until(win.error_dialog.isVisible), "Klipper shutdown: error dialog shown")
check(not win.can("home") and not win.can("set_heater") and not win.can("tool_select") and not win.can("extrude"),
      "Klipper shutdown: motion, heaters and tool changes locked")
check(win.can("firmware_restart"), "Klipper shutdown: FIRMWARE_RESTART still offered (recovery)")
win.control.set_data(win._data, True)
check(win.control.notice.startswith("Klipper is not ready"), "Control explains the safety lock")
close(srv, win)

# ── 5. view-only install (no --allow-commands) ────────────────────────────────
ro = FakePrinter(tools=5)
srv, src, win, ok = session(ro, allow_commands=False)
check(ok, "view-only: connected")
check(win._root.topbar.label().endswith("View only"), f"view-only: top bar says so ({win._root.topbar.label()})")
win._on_section("control"); wait(50)
check(win.control.notice and win.control.notice.startswith("View-only"), "view-only: Control explains greyed controls")
capture(win, "04-view-only-control")
check(not win.can("home") and not win.run("home", axes="") and not win.run("set_heater", heater="extruder", target=200.0),
      "view-only: nothing can be sent")
wait(300)
check(ro.scripts == [], f"view-only: no request ever reached Moonraker ({ro.scripts})")
close(srv, win)

# ── 6. lost link, Moonraker restart, recovery ─────────────────────────────────
lk = FakePrinter(tools=5)
srv, src, win, ok = session(lk)
port = srv.port
check(ok, "link: connected")
win.push(win.move_screen); wait(100)
check(any(b.isEnabled() for b in win.move_screen.home_btns.values()), "link: Move home buttons enabled while connected")
lists_before = lk.lists
srv.stop()
check(wait_until(lambda: not win._last_data.get("connected"), 12000), "link lost detected")
wait(100)
check(not win.can("home") and not src._allowed("standby"), "link lost: controller and client refuse commands")
check(not any(b.isEnabled() for b in win.move_screen.home_btns.values()), "link lost: open screen greys its controls")
check(win._root.topbar._state == "offline", "link lost: top bar shows Disconnected")
win.control.set_data(win._last_data, True)
check(win.control.notice.startswith("Disconnected"), "link lost: Control says Disconnected (not view-only)")
check(not win.run("home", axes=""), "link lost: run() refused")
check(not src.run("home", axes="") and not src.call("klipper_restart"), "link lost: client refuses ordinary commands")
check(src.emergency_stop(), "link lost: client still attempts EMERGENCY_STOP (a failed poll never blocks it)")
wait(300)
win.confirm_dialog.hide()  # the attempt fails against the stopped server and is reported, as intended
srv = FakeMoonraker(lk, port)  # Moonraker restarted on the same port
check(wait_until(lambda: win._data.get("connected") and win._data.get("capabilities_ready"), 20000),
      "Moonraker restart: reconnected automatically")
check(lk.lists > lists_before, "reconnect re-read the object list (subscriptions restored)")
check(wait_until(lambda: any(b.isEnabled() for b in win.move_screen.home_btns.values())),
      "reconnect: controls on the open screen come back")
lk.temps["extruder"] = [99.0, 0.0]
check(wait_until(lambda: win._data["nozzle"] == (99.0, 0.0)), "reconnect: fresh readings after recovery")
# Klippy disconnected behind a working Moonraker: Moonraker's own message, not a Qt transport string
lk.webhooks = ("disconnected", "")
check(wait_until(lambda: "Klippy Disconnected" in (win._last_data.get("message") or "")),
      f"Klippy down: shows Moonraker's message ({win._last_data.get('message')})")
lk.webhooks = ("startup", "Klipper starting")
lists = lk.lists
check(wait_until(lambda: win._data.get("connected") and win._data.get("state") == "error"), "Klipper startup -> error state")
lk.webhooks = ("ready", "Printer is ready")
check(wait_until(lambda: lk.lists > lists and win._data.get("state") == "standby"),
      "Klipper ready again: objects and capabilities re-read")
close(srv, win)

# ── 7. capability queries retried after a failure ────────────────────────────
client_mod.CAPS_RETRY_MS = 200
cp = FakePrinter(tools=5)
cp.fail_config = 2
srv = FakeMoonraker(cp)
src = MoonrakerClient("127.0.0.1", srv.port, 100, allow_commands=True)
win = MainWindow(src)
win.show()
src.start()
check(wait_until(lambda: win._data.get("connected")), "caps: connected")
check(not win._data.get("capabilities_ready") or cp.config_queries >= 3, "caps: not ready while configfile fails")
check(wait_until(lambda: win._data.get("capabilities_ready"), 10000), "caps: configfile retried until it answers")
check(cp.config_queries >= 3 and "extruder4" in win._data["limits"], f"caps: limits loaded after {cp.config_queries} tries")
check(win.can("set_heater") and win.can("preheat"), "caps: heater controls usable after the retry")
close(srv, win)

# ── 9. chamber sensor, output_pin lights, per-tool temperatures ──────────────
client_mod.CAPS_RETRY_MS = 2000
from nexus.moonraker import devices as dev  # noqa: E402
from nexus.moonraker.client import find_chamber  # noqa: E402
from nexus.screens.lighting import light_command  # noqa: E402

check(find_chamber({"extruder", "heater_bed"}) is None, "no chamber object -> no chamber")
check(find_chamber({"temperature_sensor chamber", "temperature_sensor Chamber_Temp"}) == "temperature_sensor chamber",
      "standard chamber name preferred")
check(find_chamber({"temperature_sensor Chamber_Temp"}) == "temperature_sensor Chamber_Temp", "custom name 'Chamber_Temp' found")
check(find_chamber({"temperature_sensor enclosure", "heater_generic enclosure_heater"}) == "heater_generic enclosure_heater",
      "custom names: a heater beats a sensor")
check(find_chamber({"temperature_sensor raspberry_pi", "temperature_sensor mcu_temp"}) is None,
      "unrelated sensors (pi, mcu) are not a chamber")
for name, want in (("caselight", True), ("chamber_light", True), ("Case_Lights", True), ("led_strip", True),
                   ("light_bar", True), ("beeper", False), ("fan_relay", False), ("heater_enable", False),
                   ("ps_on", False), ("status_led", False), ("led_power", False)):
    check(dev.is_light_pin(f"output_pin {name}") is want, f"output_pin {name}: light={want}")
pins = dev.pin_config({"output_pin caselight": {"pwm": True, "scale": 1.0}, "output_pin beeper": {"pwm": False},
                       "output_pin lamp": {"pwm": False, "scale": 10.0}})
check(set(pins) == {"caselight", "lamp"}, f"pin config only for light pins ({pins})")
lights = dev.parse_lights({"output_pin caselight": {"value": 0.5}, "output_pin lamp": {"value": 1.0},
                           "output_pin beeper": {"value": 1.0}, "neopixel T0": {"color_data": [[1, 0, 0, 0]]}}, pins)
by = {l["id"]: l for l in lights}
check(set(by) == {"output_pin caselight", "output_pin lamp", "neopixel T0"}, "lights: LEDs + light pins, no beeper")
check(by["output_pin caselight"]["kind"] == "pin" and by["output_pin caselight"]["pwm"] and by["output_pin caselight"]["color"][0] == 0.5,
      "caselight: PWM pin light at 50 %")
check(light_command(by["output_pin caselight"], (1, 1, 1), 0.3) == ("set_pin", {"pin": "caselight", "value": 0.3}),
      "PWM pin light dims with SET_PIN")
check(light_command(by["output_pin lamp"], (1, 1, 1), 0.3) == ("set_pin", {"pin": "lamp", "value": 10.0}),
      "on/off pin light: any brightness = full scale (no fake dimming)")
check(light_command(by["neopixel T0"], (1, 0, 0), 0.5)[0] == "set_led", "LEDs still use SET_LED")

# live: StealthChanger without chamber sensor, with caselight
cl = FakePrinter(tools=5)
srv, src, win, ok = session(cl)
check(ok and win._data["chamber_present"] is False and win._data["chamber"] is None, "no chamber sensor reported as absent")
check([t for t, _ in win._root.topbar._temps] == ["N", "B"], f"top bar: no 'C' slot without a chamber ({win._root.topbar._temps})")
win._reset_to(win.home); wait(50)
check([t[0] for t in win.home.temps.tiles()] == ["nozzle", "bed"], "Home: Nozzle and Bed only, no empty Chamber tile")
capture(win, "11-home-no-chamber-per-tool-temps")
check(src._valid("set_pin", {"pin": "caselight", "value": 0.4}), "SET_PIN accepted for the detected caselight")
check(not src._valid("set_pin", {"pin": "beeper", "value": 1.0}), "SET_PIN refused for a pin that is not a light")
check(not src._valid("set_pin", {"pin": "caselight", "value": 1.5}), "SET_PIN refused above the pin's scale")
_led = {"r": 1.0, "g": 0.5, "b": 0.0}
check(src._valid("set_led", {"led": "T0", **_led}), "SET_LED accepted for a plain LED name")
for bad in ("T0\nG28", "T0\rM112", "T0\0"):
    check(not src._valid("set_led", {"led": bad, **_led}), f"text parameter with a line break refused (no extra G-code line): {bad!r}")
check(src._valid("console", {"script": "M117 a\nM117 b"}), "console script may still be several lines (user typed, --allow-commands)")
win.push(win.lighting_screen); wait(80)
cards = [c for c in win.lighting_screen.cards if c.isVisible()]
pin_card = next((c for c in win.lighting_screen.cards if c.light and c.light["id"] == "output_pin caselight"), None)
if pin_card is None:  # caselight may be on the second page (6 lights, 4 per page)
    win.lighting_screen.next.click(); wait(80)
    pin_card = next((c for c in win.lighting_screen.cards if c.isVisible() and c.light and c.light["id"] == "output_pin caselight"), None)
check(pin_card is not None, "Lighting shows the chamber caselight")
if pin_card:
    check(not any(d.isVisible() for d in pin_card.dots) and not pin_card.custom.isVisible(), "caselight card: no colour controls")
    n = len(cl.scripts)
    pin_card._step(-1); wait(900)
    check(any(s_.startswith("SET_PIN PIN=caselight VALUE=0.900") for s_ in cl.scripts[n:]),
          f"caselight dims independently with SET_PIN ({cl.scripts[n:]})")
    capture(win, "12-lighting-caselight")
# per-tool temperatures on Home
cl.temps["extruder2"] = [212.0, 215.0]
win._reset_to(win.home)
check(wait_until(lambda: win.home.addons._view and win.home.addons._view[0][2][2] == (212, True)),
      "Home: each tool's own temperature (T2 heating) is shown")
check(len(win.home.addons._view[0][2]) == 5, "one temperature per detected tool (5)")
capture(win, "13-home-tool-heating")
close(srv, win)

# live: two-tool changer with a custom-named chamber sensor; one not reporting yet
two = FakePrinter(tools=2)
two.extra = {"temperature_sensor Chamber_Temp": {"temperature": 41.6}}
srv, src, win, ok = session(two)
check(ok and win._data["chamber_present"] and win._data["chamber"][0] == 41.6, "custom-named chamber sensor read (41.6 °C)")
check([t for t, _ in win._root.topbar._temps] == ["N", "B", "C"] and win._root.topbar._temps[2][1] == 42, "top bar shows C 42")
check(len(win.home.addons._view[0][2]) == 2, "two tools -> two tool temperatures (count detected, not assumed)")
close(srv, win)
lag = FakePrinter(tools=0)
lag.extra = {"temperature_sensor chamber": {}}  # present, no reading yet
srv, src, win, ok = session(lag)
check(ok and win._data["chamber_present"] and win._data["chamber"] == (None, None),
      "chamber present but not reporting: kept as '--', not treated as missing")
check(win._root.topbar._temps[-1] == ("C", None), "top bar keeps 'C --' for a silent sensor")
check(win.home.addons._view is None or not win.home.addons.has_content(), "conventional printer: no tool-changer section")
close(srv, win)

# ── 8. Qt warnings ────────────────────────────────────────────────────────────
from nexus.screens.video_preview import VideoPreviewScreen  # noqa: E402
vp = VideoPreviewScreen()
vp.grab()
check(not [m for m in qt_messages if "Could not parse stylesheet" in m],
      f"no 'Could not parse stylesheet' warnings ({[m for m in qt_messages if 'stylesheet' in m][:2]})")
check(not callback_errors, f"no exceptions in Qt callbacks/paint ({callback_errors[:3]})")

print(f"\n{len(failures)} failure(s)", flush=True)
sys.stdout.flush()
os._exit(1 if failures else 0)  # skip Qt teardown: server threads may still be draining sockets
