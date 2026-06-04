"""
Modbus DI/DO Tester GUI — WAGO 750-362 + 750-430 (8x DI) + 750-530 (8x DO).

Tkinter GUI with:
  - Live DI/DO LED indicators
  - Clickable DO toggles
  - Workflow state machine visualization
  - Adjustable parameters
  - Lichtspektakel patterns
  - Event log

Reuses ModbusController from modbus_tester.py.
"""

import json
import os
import random
import threading
import time
import tkinter as tk
from tkinter import ttk
from datetime import datetime

from modbus_tester import ModbusController, NUM_CHANNELS

# ═══════════════════════════════════════════════════════════════════════════════
# Constants
# ═══════════════════════════════════════════════════════════════════════════════

BG = "#1e1e2e"
BG_FRAME = "#2a2a3d"
BG_LOG = "#0d0d1a"
FG = "#cdd6f4"
FG_DIM = "#6c7086"
GREEN_ON = "#40e040"
GREEN_OFF = "#1a3a1a"
RED_ON = "#e04040"
RED_OFF = "#3a1a1a"
ORANGE_ON = "#f0a020"
BLUE_ON = "#4080f0"
CYAN_ON = "#40d0d0"
WHITE_ON = "#e0e0e0"
YELLOW_ON = "#e0e040"

WF_COLORS = {
    "IDLE": "#6c7086",
    "DEBOUNCE": "#f0a020",
    "LIGHT_ON": YELLOW_ON,
    "CAPTURING": CYAN_ON,
    "INFERENCE": BLUE_ON,
    "RESULT": GREEN_ON,
}

SPEKTAKEL_MODI = [
    "lauflicht_links", "lauflicht_rechts", "ping_pong", "kitt_scanner",
    "blinken_alle", "wechselblinken", "random_chaos",
    "herzschlag", "regenbogen_welle",
]

LED_RADIUS = 14
POLL_MS = 100


# ═══════════════════════════════════════════════════════════════════════════════
# ToolTip
# ═══════════════════════════════════════════════════════════════════════════════

class ToolTip:
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip_window = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, event):
        x = event.x_root + 10
        y = event.y_root + 10
        self.tip_window = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tk.Label(tw, text=self.text, bg="#ffffe0", fg="#000",
                 font=("Consolas", 8), padx=4, pady=2).pack()

    def _hide(self, _event):
        if self.tip_window:
            self.tip_window.destroy()
            self.tip_window = None


# ═══════════════════════════════════════════════════════════════════════════════
# Lichtspektakel Engine (runs in thread, drives controller coils)
# ═══════════════════════════════════════════════════════════════════════════════

class SpektakelEngine:
    def __init__(self, controller: ModbusController):
        self.controller = controller
        self.running = False
        self._stop = threading.Event()
        self._thread = None
        self.mode = "lauflicht_links"
        self.speed = 0.1

    def start(self, mode: str, speed: float):
        self.stop()
        self.mode = mode
        self.speed = speed
        self.running = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)
        self._all_off()

    def _all_off(self):
        for i in range(8):
            self.controller.write_coil(i, False)

    def _set(self, states):
        for i, s in enumerate(states):
            self.controller.write_coil(i, s)

    def _wait(self, t=None):
        return self._stop.wait(timeout=t or self.speed)

    def _run(self):
        funcs = {
            "lauflicht_links": self._lauflicht_links,
            "lauflicht_rechts": self._lauflicht_rechts,
            "ping_pong": self._ping_pong,
            "kitt_scanner": self._kitt_scanner,
            "blinken_alle": self._blinken_alle,
            "wechselblinken": self._wechselblinken,
            "random_chaos": self._random_chaos,
            "herzschlag": self._herzschlag,
            "regenbogen_welle": self._regenbogen_welle,
        }
        fn = funcs.get(self.mode, self._lauflicht_links)
        while self.running and not self._stop.is_set():
            fn()
        self._all_off()

    def _lauflicht_links(self):
        for i in range(8):
            if self._stop.is_set(): return
            leds = [False]*8; leds[i] = True; self._set(leds); self._wait()

    def _lauflicht_rechts(self):
        for i in range(7, -1, -1):
            if self._stop.is_set(): return
            leds = [False]*8; leds[i] = True; self._set(leds); self._wait()

    def _ping_pong(self):
        for i in list(range(8)) + list(range(6, 0, -1)):
            if self._stop.is_set(): return
            leds = [False]*8; leds[i] = True; self._set(leds); self._wait()

    def _kitt_scanner(self):
        for i in list(range(8)) + list(range(6, 0, -1)):
            if self._stop.is_set(): return
            leds = [False]*8
            for j in range(max(0, i-2), min(8, i+1)):
                leds[j] = True
            self._set(leds); self._wait()

    def _blinken_alle(self):
        if self._stop.is_set(): return
        self._set([True]*8); self._wait()
        if self._stop.is_set(): return
        self._set([False]*8); self._wait()

    def _wechselblinken(self):
        if self._stop.is_set(): return
        self._set([i % 2 == 0 for i in range(8)]); self._wait()
        if self._stop.is_set(): return
        self._set([i % 2 == 1 for i in range(8)]); self._wait()

    def _random_chaos(self):
        if self._stop.is_set(): return
        self._set([random.choice([True, False]) for _ in range(8)]); self._wait()

    def _herzschlag(self):
        patterns = [
            [True,False,False,False,False,False,False,True],
            [False,True,False,False,False,False,True,False],
            [False,False,True,False,False,True,False,False],
            [False,False,False,True,True,False,False,False],
            [False]*8,
        ]
        for p in patterns:
            if self._stop.is_set(): return
            self._set(p); self._wait()
        self._wait(self.speed * 3)

    def _regenbogen_welle(self):
        for offset in range(8):
            if self._stop.is_set(): return
            leds = [False]*8
            for i in range(3):
                leds[(offset + i*2) % 8] = True
            self._set(leds); self._wait()


# ═══════════════════════════════════════════════════════════════════════════════
# GUI Application
# ═══════════════════════════════════════════════════════════════════════════════

class TesterGUI:
    def __init__(self):
        self.controller = ModbusController()
        self.spektakel = SpektakelEngine(self.controller)
        self.monitoring = False
        self._mon_thread = None
        self.prev_di = [None] * NUM_CHANNELS
        self.log_entries = []

        # Workflow state
        self.wf_enabled = False
        self.wf_state = "IDLE"
        self.wf_stop = threading.Event()
        self.wf_thread = None
        self.wf_stats = {"total": 0, "ok": 0, "nok": 0, "total_time": 0.0}
        self._last_cycle_end = 0.0

        self.config_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "tester_config.json")
        self.do_channel_labels = [f"DO{i}" for i in range(NUM_CHANNELS)]
        self.di_channel_labels = [f"DI{i}" for i in range(NUM_CHANNELS)]

        self._build_ui()
        self._load_config()

    # ── UI Construction ───────────────────────────────────────────────────

    def _build_ui(self):
        self.root = tk.Tk()
        self.root.title("Modbus DI/DO Tester — WAGO 750-362")
        self.root.configure(bg=BG)
        self.root.geometry("1100x760")
        self.root.minsize(950, 650)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("TButton", padding=4)
        style.configure("TLabelframe", background=BG_FRAME, foreground=FG)
        style.configure("TLabelframe.Label", background=BG_FRAME, foreground=FG)

        # ── Top: Connection bar ───────────────────────────────────────────
        conn_frame = ttk.Frame(self.root)
        conn_frame.pack(fill=tk.X, padx=8, pady=(8, 4))

        ttk.Label(conn_frame, text="IP:").pack(side=tk.LEFT, padx=(0, 4))
        self.ip_var = tk.StringVar(value="192.168.1.157")
        tk.Entry(conn_frame, textvariable=self.ip_var, width=16,
                 bg=BG_FRAME, fg=FG, insertbackground=FG).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(conn_frame, text="Port:").pack(side=tk.LEFT, padx=(0, 4))
        self.port_var = tk.StringVar(value="502")
        tk.Entry(conn_frame, textvariable=self.port_var, width=6,
                 bg=BG_FRAME, fg=FG, insertbackground=FG).pack(side=tk.LEFT, padx=(0, 8))

        self.btn_connect = ttk.Button(conn_frame, text="Verbinden",
                                       command=self._on_connect)
        self.btn_connect.pack(side=tk.LEFT, padx=4)
        self.btn_disconnect = ttk.Button(conn_frame, text="Trennen",
                                          command=self._on_disconnect, state=tk.DISABLED)
        self.btn_disconnect.pack(side=tk.LEFT, padx=4)

        self.conn_canvas = tk.Canvas(conn_frame, width=20, height=20,
                                      bg=BG, highlightthickness=0)
        self.conn_canvas.pack(side=tk.LEFT, padx=8)
        self.conn_led = self.conn_canvas.create_oval(2, 2, 18, 18, fill=RED_OFF,
                                                      outline="#333")
        self.conn_label = ttk.Label(conn_frame, text="Getrennt", foreground=FG_DIM)
        self.conn_label.pack(side=tk.LEFT)

        # Poll interval
        ttk.Label(conn_frame, text="Poll ms:").pack(side=tk.RIGHT, padx=(8, 4))
        self.poll_var = tk.StringVar(value="100")
        tk.Entry(conn_frame, textvariable=self.poll_var, width=5,
                 bg=BG_FRAME, fg=FG, insertbackground=FG).pack(side=tk.RIGHT)

        # ── Main area: left (DI/DO + settings) and right (log) ────────────
        main = ttk.Frame(self.root)
        main.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        left = ttk.Frame(main)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        right = ttk.Frame(main)
        right.pack(side=tk.RIGHT, fill=tk.BOTH, padx=(8, 0))

        # ── DI / DO LEDs ──────────────────────────────────────────────────
        io_frame = ttk.Frame(left)
        io_frame.pack(fill=tk.X, pady=(0, 4))

        # DI block
        di_lf = tk.LabelFrame(io_frame, text=" Digital Inputs (750-430) ",
                               bg=BG_FRAME, fg=FG, padx=8, pady=8)
        di_lf.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))

        self.di_leds = []
        self.di_labels = []
        for i in range(NUM_CHANNELS):
            f = tk.Frame(di_lf, bg=BG_FRAME)
            f.pack(side=tk.LEFT, padx=4, pady=2)
            c = tk.Canvas(f, width=LED_RADIUS*2+4, height=LED_RADIUS*2+4,
                          bg=BG_FRAME, highlightthickness=0)
            c.pack()
            led = c.create_oval(2, 2, LED_RADIUS*2+2, LED_RADIUS*2+2,
                                fill=GREEN_OFF, outline="#444")
            self.di_leds.append((c, led))
            lbl = tk.Label(f, text=f"DI{i}", bg=BG_FRAME, fg=FG_DIM, font=("Consolas", 8))
            lbl.pack()
            self.di_labels.append(lbl)

        # DO block
        do_lf = tk.LabelFrame(io_frame, text=" Digital Outputs (750-530) ",
                               bg=BG_FRAME, fg=FG, padx=8, pady=8)
        do_lf.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

        self.do_leds = []
        self.do_labels = []
        for i in range(NUM_CHANNELS):
            f = tk.Frame(do_lf, bg=BG_FRAME)
            f.pack(side=tk.LEFT, padx=4, pady=2)
            c = tk.Canvas(f, width=LED_RADIUS*2+4, height=LED_RADIUS*2+4,
                          bg=BG_FRAME, highlightthickness=0, cursor="hand2")
            c.pack()
            led = c.create_oval(2, 2, LED_RADIUS*2+2, LED_RADIUS*2+2,
                                fill=RED_OFF, outline="#444")
            c.bind("<Button-1>", lambda e, idx=i: self._on_do_click(idx))
            self.do_leds.append((c, led))
            lbl = tk.Label(f, text=f"DO{i}", bg=BG_FRAME, fg=FG_DIM, font=("Consolas", 8))
            lbl.pack()
            self.do_labels.append(lbl)

        do_btn_frame = tk.Frame(do_lf, bg=BG_FRAME)
        do_btn_frame.pack(side=tk.LEFT, padx=(12, 0))
        ttk.Button(do_btn_frame, text="Alle AUS",
                   command=self._on_all_off).pack(pady=2)

        # ── Workflow visualization ────────────────────────────────────────
        wf_lf = tk.LabelFrame(left, text=" Workflow — Inspektions-Zyklus ",
                               bg=BG_FRAME, fg=FG, padx=8, pady=8)
        wf_lf.pack(fill=tk.X, pady=4)

        # State pipeline
        pipe_frame = tk.Frame(wf_lf, bg=BG_FRAME)
        pipe_frame.pack(fill=tk.X, pady=(0, 8))

        self.wf_state_labels = {}
        wf_display_states = ["IDLE", "DEBOUNCE", "LIGHT_ON", "CAPTURING",
                             "INFERENCE", "RESULT"]
        wf_display_names = ["IDLE", "ENTPRELL", "LICHT", "CAPTURE",
                            "INFERENZ", "ERGEBNIS"]
        for i, (state, name) in enumerate(zip(wf_display_states, wf_display_names)):
            if i > 0:
                tk.Label(pipe_frame, text="\u2192", bg=BG_FRAME, fg=FG_DIM,
                         font=("Consolas", 12)).pack(side=tk.LEFT, padx=2)
            lbl = tk.Label(pipe_frame, text=f" {name} ", bg="#333", fg=FG_DIM,
                           font=("Consolas", 10, "bold"), relief=tk.RAISED, padx=6, pady=2)
            lbl.pack(side=tk.LEFT, padx=1)
            self.wf_state_labels[state] = lbl

        # Workflow buttons + stats
        wf_ctrl = tk.Frame(wf_lf, bg=BG_FRAME)
        wf_ctrl.pack(fill=tk.X)

        self.btn_wf_start = ttk.Button(wf_ctrl, text="Start",
                                        command=self._on_wf_start)
        self.btn_wf_start.pack(side=tk.LEFT, padx=2)
        self.btn_wf_stop = ttk.Button(wf_ctrl, text="Stop",
                                       command=self._on_wf_stop, state=tk.DISABLED)
        self.btn_wf_stop.pack(side=tk.LEFT, padx=2)
        self.btn_wf_trigger = ttk.Button(wf_ctrl, text="Manuell",
                                          command=self._on_wf_trigger)
        self.btn_wf_trigger.pack(side=tk.LEFT, padx=2)
        ttk.Button(wf_ctrl, text="Reset Stats",
                   command=self._on_wf_reset_stats).pack(side=tk.LEFT, padx=2)

        self.wf_stats_label = tk.Label(wf_ctrl, text="Zyklen: 0  OK: 0  NOK: 0",
                                        bg=BG_FRAME, fg=FG, font=("Consolas", 9))
        self.wf_stats_label.pack(side=tk.RIGHT, padx=8)

        # ── Settings (two columns) ───────────────────────────────────────
        settings_frame = ttk.Frame(left)
        settings_frame.pack(fill=tk.X, pady=4)

        # Workflow settings
        wf_set_lf = tk.LabelFrame(settings_frame, text=" Workflow-Parameter ",
                                   bg=BG_FRAME, fg=FG, padx=8, pady=6)
        wf_set_lf.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 4))

        self.wf_vars = {}
        cur_row = 0

        # ── Section headers ──
        tk.Label(wf_set_lf, text="TRIGGER", bg=BG_FRAME, fg=ORANGE_ON,
                 font=("Consolas", 8, "bold")).grid(
            row=cur_row, column=0, columnspan=2, sticky=tk.W, pady=(0, 2))
        tk.Label(wf_set_lf, text="TIMINGS", bg=BG_FRAME, fg=CYAN_ON,
                 font=("Consolas", 8, "bold")).grid(
            row=cur_row, column=2, columnspan=2, sticky=tk.W, pady=(0, 2))
        cur_row += 1

        # Helper to add a label + widget row
        def _add_label(r, c, text):
            tk.Label(wf_set_lf, text=text, bg=BG_FRAME, fg=FG_DIM,
                     font=("Consolas", 8), anchor=tk.E).grid(
                row=r, column=c, sticky=tk.E, padx=(0, 4), pady=1)

        def _add_entry(r, c, key, default, width=8):
            var = tk.StringVar(value=default)
            self.wf_vars[key] = var
            tk.Entry(wf_set_lf, textvariable=var, width=width,
                     bg=BG, fg=FG, insertbackground=FG,
                     font=("Consolas", 9)).grid(
                row=r, column=c, sticky=tk.W, padx=(0, 12), pady=1)

        def _add_spinbox(r, c, key, default):
            var = tk.StringVar(value=default)
            self.wf_vars[key] = var
            tk.Spinbox(wf_set_lf, from_=0, to=7, textvariable=var, width=4,
                       bg=BG, fg=FG, insertbackground=FG, buttonbackground=BG_FRAME,
                       font=("Consolas", 9)).grid(
                row=r, column=c, sticky=tk.W, padx=(0, 12), pady=1)

        def _add_option(r, c, key, default, options):
            var = tk.StringVar(value=default)
            self.wf_vars[key] = var
            tk.OptionMenu(wf_set_lf, var, *options).grid(
                row=r, column=c, sticky=tk.W, padx=(0, 12), pady=1)

        # Row 1: Trigger DI | Entprellung
        _add_label(cur_row, 0, "Trigger DI:")
        _add_spinbox(cur_row, 1, "trigger_di", "0")
        _add_label(cur_row, 2, "Entprellung s:")
        _add_entry(cur_row, 3, "debounce_s", "0.05")
        cur_row += 1

        # Row 2: Flanke | Capture Delay
        _add_label(cur_row, 0, "Flanke:")
        _add_option(cur_row, 1, "trigger_edge", "rising",
                    ["rising", "falling", "both"])
        _add_label(cur_row, 2, "Cap. Delay s:")
        _add_entry(cur_row, 3, "capture_delay_s", "0.2")
        cur_row += 1

        # Row 3: Licht DO | Capture Dauer
        _add_label(cur_row, 0, "Licht DO:")
        _add_spinbox(cur_row, 1, "light_do", "0")
        _add_label(cur_row, 2, "Cap. Dauer s:")
        _add_entry(cur_row, 3, "capture_duration_s", "0.5")
        cur_row += 1

        # ── SIMULATION header ──
        tk.Label(wf_set_lf, text="SIMULATION", bg=BG_FRAME, fg=BLUE_ON,
                 font=("Consolas", 8, "bold")).grid(
            row=cur_row, column=0, columnspan=2, sticky=tk.W, pady=(4, 2))
        cur_row += 1

        # Row 4: Sim. Ergebnis | Inferenz Dauer
        _add_label(cur_row, 0, "Sim. Ergebnis:")
        _add_option(cur_row, 1, "simulate_result", "random",
                    ["random", "ok", "nok", "alternating"])
        _add_label(cur_row, 2, "Inferenz s:")
        _add_entry(cur_row, 3, "inference_duration_s", "1.0")
        cur_row += 1

        # Row 5: (empty left) | Ergebnis Puls
        _add_label(cur_row, 2, "Ergebnis Puls s:")
        _add_entry(cur_row, 3, "result_pulse_s", "1.0")
        cur_row += 1

        # Row 6: (empty left) | Cooldown
        _add_label(cur_row, 2, "Cooldown s:")
        _add_entry(cur_row, 3, "cooldown_s", "0.5")
        cur_row += 1

        # Speichern button
        ttk.Button(wf_set_lf, text="Speichern",
                   command=self._save_config).grid(
            row=cur_row, column=2, columnspan=2, pady=(4, 0), sticky=tk.E)

        # ── Ergebnis DO-Zuordnung (OK/NOK checkboxes) ────────────────────
        result_do_lf = tk.LabelFrame(left, text=" Ergebnis — DO-Zuordnung ",
                                      bg=BG_FRAME, fg=FG, padx=8, pady=6)
        result_do_lf.pack(fill=tk.X, pady=4)

        tk.Label(result_do_lf, text="OK:", bg=BG_FRAME, fg=GREEN_ON,
                 font=("Consolas", 9, "bold")).grid(
            row=0, column=0, sticky=tk.E, padx=(0, 8))
        self.ok_do_vars = []
        self._ok_do_cbs = []
        for i in range(NUM_CHANNELS):
            var = tk.BooleanVar(value=False)
            self.ok_do_vars.append(var)
            cb = tk.Checkbutton(result_do_lf, text=f"DO{i}", variable=var,
                                bg=BG_FRAME, fg=FG, selectcolor=BG,
                                activebackground=BG_FRAME, activeforeground=FG,
                                font=("Consolas", 8))
            cb.grid(row=0, column=i+1, padx=2)
            self._ok_do_cbs.append(cb)

        tk.Label(result_do_lf, text="NOK:", bg=BG_FRAME, fg=RED_ON,
                 font=("Consolas", 9, "bold")).grid(
            row=1, column=0, sticky=tk.E, padx=(0, 8))
        self.nok_do_vars = []
        self._nok_do_cbs = []
        for i in range(NUM_CHANNELS):
            var = tk.BooleanVar(value=False)
            self.nok_do_vars.append(var)
            cb = tk.Checkbutton(result_do_lf, text=f"DO{i}", variable=var,
                                bg=BG_FRAME, fg=FG, selectcolor=BG,
                                activebackground=BG_FRAME, activeforeground=FG,
                                font=("Consolas", 8))
            cb.grid(row=1, column=i+1, padx=2)
            self._nok_do_cbs.append(cb)

        # Lichtspektakel settings
        sp_lf = tk.LabelFrame(settings_frame, text=" Lichtspektakel ",
                               bg=BG_FRAME, fg=FG, padx=8, pady=6)
        sp_lf.pack(side=tk.LEFT, fill=tk.BOTH, padx=(4, 0))

        tk.Label(sp_lf, text="Pattern:", bg=BG_FRAME, fg=FG_DIM,
                 font=("Consolas", 8)).grid(row=0, column=0, sticky=tk.E, padx=(0, 4))
        self.spektakel_var = tk.StringVar(value=SPEKTAKEL_MODI[0])
        tk.OptionMenu(sp_lf, self.spektakel_var, *SPEKTAKEL_MODI).grid(
            row=0, column=1, sticky=tk.W, pady=2)

        tk.Label(sp_lf, text="Speed s:", bg=BG_FRAME, fg=FG_DIM,
                 font=("Consolas", 8)).grid(row=1, column=0, sticky=tk.E, padx=(0, 4))
        self.speed_var = tk.StringVar(value="0.1")
        tk.Entry(sp_lf, textvariable=self.speed_var, width=6,
                 bg=BG, fg=FG, insertbackground=FG,
                 font=("Consolas", 9)).grid(row=1, column=1, sticky=tk.W, pady=2)

        self.btn_sp_start = ttk.Button(sp_lf, text="Start",
                                        command=self._on_sp_start)
        self.btn_sp_start.grid(row=2, column=0, pady=(4, 0), padx=2)
        self.btn_sp_stop = ttk.Button(sp_lf, text="Stop",
                                       command=self._on_sp_stop, state=tk.DISABLED)
        self.btn_sp_stop.grid(row=2, column=1, pady=(4, 0), padx=2)

        # ── Event Log (right side) ───────────────────────────────────────
        log_lf = tk.LabelFrame(right, text=" Event Log ",
                                bg=BG_FRAME, fg=FG, padx=4, pady=4)
        log_lf.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(log_lf, width=44, height=30,
                                 bg=BG_LOG, fg=GREEN_ON,
                                 font=("Consolas", 9),
                                 state=tk.DISABLED, wrap=tk.NONE,
                                 highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(log_lf, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(fill=tk.BOTH, expand=True)

        # Log color tags
        self.log_text.tag_configure("ok", foreground=GREEN_ON)
        self.log_text.tag_configure("nok", foreground=RED_ON)
        self.log_text.tag_configure("error", foreground="#ff6060")
        self.log_text.tag_configure("state", foreground=CYAN_ON)
        self.log_text.tag_configure("info", foreground=FG_DIM)

        ttk.Button(log_lf, text="Log leeren",
                   command=self._on_clear_log).pack(pady=(4, 0))

    # ── Connection ────────────────────────────────────────────────────────

    def _on_connect(self):
        self.controller.ip = self.ip_var.get().strip()
        self.controller.port = int(self.port_var.get().strip())
        self._log("Verbinde mit %s:%d..." % (self.controller.ip, self.controller.port))

        def do_connect():
            ok = self.controller.connect()
            self.root.after(0, lambda: self._after_connect(ok))
        threading.Thread(target=do_connect, daemon=True).start()

    def _after_connect(self, ok):
        if ok:
            self.conn_canvas.itemconfig(self.conn_led, fill=GREEN_ON)
            self.conn_label.config(text="Verbunden", foreground=GREEN_ON)
            self.btn_connect.config(state=tk.DISABLED)
            self.btn_disconnect.config(state=tk.NORMAL)
            self._log("Verbunden mit %s:%d" % (self.controller.ip, self.controller.port))
            self._start_monitoring()
        else:
            self.conn_canvas.itemconfig(self.conn_led, fill=RED_ON)
            self.conn_label.config(text="Fehler", foreground=RED_ON)
            self._log("Verbindung fehlgeschlagen!")

    def _on_disconnect(self):
        self._on_wf_stop()
        self._on_sp_stop()
        self._stop_monitoring()
        self.controller.disconnect()
        self.conn_canvas.itemconfig(self.conn_led, fill=RED_OFF)
        self.conn_label.config(text="Getrennt", foreground=FG_DIM)
        self.btn_connect.config(state=tk.NORMAL)
        self.btn_disconnect.config(state=tk.DISABLED)
        self._log("Getrennt")

    # ── Monitoring ────────────────────────────────────────────────────────

    def _start_monitoring(self):
        if self.monitoring:
            return
        self.monitoring = True
        self._mon_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._mon_thread.start()

    def _stop_monitoring(self):
        self.monitoring = False
        if self._mon_thread:
            self._mon_thread.join(timeout=2)

    def _monitor_loop(self):
        while self.monitoring:
            if not self.controller.connected:
                if self.controller._resetting:
                    # Controller-Reset laeuft — warten statt abbrechen
                    time.sleep(1)
                    continue
                self.root.after(0, lambda: self._after_connect(False))
                break

            di = self.controller.read_all_di()
            do = list(self.controller.do_states)
            self.root.after(0, self._update_leds, di, do)

            # DI change detection + workflow trigger
            for i in range(NUM_CHANNELS):
                if self.prev_di[i] is not None and di[i] != self.prev_di[i]:
                    old, new = self.prev_di[i], di[i]
                    edge = "RISING" if new else "FALLING"
                    self.root.after(0, self._log,
                                    f"{edge}  DI{i}  {'LOW' if old else 'HIGH'} -> {'HIGH' if new else 'LOW'}")
                    if self.wf_enabled:
                        self._wf_on_di_change(i, old, new)
                self.prev_di[i] = di[i]

            try:
                interval = max(int(self.poll_var.get()), 10) / 1000.0
            except ValueError:
                interval = POLL_MS / 1000.0
            time.sleep(interval)

    def _update_leds(self, di, do):
        for i in range(NUM_CHANNELS):
            c, led = self.di_leds[i]
            c.itemconfig(led, fill=GREEN_ON if di[i] else GREEN_OFF)
            self.di_labels[i].config(fg=FG if di[i] else FG_DIM)

            c, led = self.do_leds[i]
            c.itemconfig(led, fill=RED_ON if do[i] else RED_OFF)
            self.do_labels[i].config(fg=FG if do[i] else FG_DIM)

    # ── DO Click ──────────────────────────────────────────────────────────

    def _on_do_click(self, idx):
        if not self.controller.connected:
            return
        new = not self.controller.do_states[idx]
        self.controller.write_coil(idx, new)
        self._log(f"DO{idx} -> {'HIGH' if new else 'LOW'}")

    def _on_all_off(self):
        if not self.controller.connected:
            return
        self.controller.set_safe_state()
        self._log("Alle DOs -> LOW")

    # ── Workflow ──────────────────────────────────────────────────────────

    def _on_wf_start(self):
        if not self.controller.connected:
            self._log("Nicht verbunden!", "error")
            return
        self.wf_enabled = True
        self.wf_stop.clear()
        self.btn_wf_start.config(state=tk.DISABLED)
        self.btn_wf_stop.config(state=tk.NORMAL)
        self._log(f"Workflow gestartet — warte auf DI{self.wf_vars['trigger_di'].get()} "
                  f"({self.wf_vars['trigger_edge'].get()})")

    def _on_wf_stop(self):
        self.wf_enabled = False
        self.wf_stop.set()
        if self.wf_thread and self.wf_thread.is_alive():
            self.wf_thread.join(timeout=3)
        self.wf_state = "IDLE"
        self.root.after(0, self._update_wf_display)
        self.btn_wf_start.config(state=tk.NORMAL)
        self.btn_wf_stop.config(state=tk.DISABLED)

    def _on_wf_trigger(self):
        if not self.controller.connected:
            self._log("Nicht verbunden!", "error")
            return
        if self.wf_state != "IDLE":
            self._log("Workflow laeuft bereits")
            return
        self.wf_stop.clear()
        self.wf_thread = threading.Thread(target=self._wf_run_cycle, daemon=True)
        self.wf_thread.start()
        self._log("Manueller Trigger", "state")

    def _on_wf_reset_stats(self):
        self.wf_stats = {"total": 0, "ok": 0, "nok": 0, "total_time": 0.0}
        self.root.after(0, self._update_wf_display)

    def _wf_on_di_change(self, address, old_state, new_state):
        try:
            trigger_di = int(self.wf_vars["trigger_di"].get())
        except ValueError:
            return
        if address != trigger_di:
            return
        if self.wf_state != "IDLE":
            return

        edge = self.wf_vars["trigger_edge"].get()
        triggered = False
        if edge == "rising" and not old_state and new_state:
            triggered = True
        elif edge == "falling" and old_state and not new_state:
            triggered = True
        elif edge == "both":
            triggered = True

        if not triggered:
            return

        try:
            cooldown = float(self.wf_vars["cooldown_s"].get())
        except ValueError:
            cooldown = 0.5
        if time.monotonic() - self._last_cycle_end < cooldown:
            return

        self.wf_stop.clear()
        self.wf_thread = threading.Thread(target=self._wf_run_cycle, daemon=True)
        self.wf_thread.start()

    def _wf_set_state(self, state):
        self.wf_state = state
        self.root.after(0, self._update_wf_display)

    def _wf_wait(self, seconds):
        return self.wf_stop.wait(timeout=seconds)

    def _wf_run_cycle(self):
        cycle_start = time.monotonic()
        try:
            # Parse all params once
            debounce = float(self.wf_vars["debounce_s"].get())
            light_do = int(self.wf_vars["light_do"].get())
            capture_delay = float(self.wf_vars["capture_delay_s"].get())
            capture_dur = float(self.wf_vars["capture_duration_s"].get())
            inference_dur = float(self.wf_vars["inference_duration_s"].get())
            result_pulse = float(self.wf_vars["result_pulse_s"].get())
            sim_result = self.wf_vars["simulate_result"].get()
        except ValueError:
            self.root.after(0, self._log, "Fehler: Ungueltige Parameter!")
            return

        try:
            # DEBOUNCE
            if debounce > 0:
                self._wf_set_state("DEBOUNCE")
                self.root.after(0, self._log, f"Entprellzeit {debounce}s...")
                if self._wf_wait(debounce): return
                trigger_di = int(self.wf_vars["trigger_di"].get())
                di = self.controller.read_all_di()
                edge = self.wf_vars["trigger_edge"].get()
                expected = True if edge == "rising" else False if edge == "falling" else di[trigger_di]
                if edge in ("rising", "falling") and di[trigger_di] != expected:
                    self.root.after(0, self._log, "Entprellt — Fehlausloesung")
                    return

            # LIGHT_ON
            self._wf_set_state("LIGHT_ON")
            self.controller.write_coil(light_do, True)
            self.root.after(0, self._log, f"Licht EIN (DO{light_do})")
            if self._wf_wait(capture_delay): return

            # CAPTURING
            self._wf_set_state("CAPTURING")
            self.root.after(0, self._log, f"Capture ({capture_dur}s)")
            if self._wf_wait(capture_dur): return

            # INFERENCE
            self._wf_set_state("INFERENCE")
            self.controller.write_coil(light_do, False)
            self.root.after(0, self._log, f"Licht AUS — Inferenz ({inference_dur}s)")
            if self._wf_wait(inference_dur): return

            # RESULT
            self._wf_set_state("RESULT")
            if sim_result == "ok":
                is_ok = True
            elif sim_result == "nok":
                is_ok = False
            elif sim_result == "alternating":
                is_ok = self.wf_stats["total"] % 2 == 0
            else:
                is_ok = random.random() > 0.3

            result_str = "OK" if is_ok else "NOK"
            result_tag = "ok" if is_ok else "nok"

            # Collect active DO addresses from checkboxes
            do_vars = self.ok_do_vars if is_ok else self.nok_do_vars
            dos_to_pulse = [i for i, var in enumerate(do_vars) if var.get()]

            self.root.after(0, self._log,
                            f"Ergebnis: {result_str} -> DOs {dos_to_pulse}", result_tag)

            if dos_to_pulse:
                for addr in dos_to_pulse:
                    self.controller.write_coil(addr, True)
                self._wf_wait(result_pulse)
                for addr in dos_to_pulse:
                    self.controller.write_coil(addr, False)
            else:
                self._wf_wait(result_pulse)

            cycle_time = time.monotonic() - cycle_start
            self.wf_stats["total"] += 1
            self.wf_stats["ok" if is_ok else "nok"] += 1
            self.wf_stats["total_time"] += cycle_time

        except Exception as e:
            self.root.after(0, self._log, f"WF Fehler: {e}")
        finally:
            self.wf_state = "IDLE"
            self._last_cycle_end = time.monotonic()
            self.root.after(0, self._update_wf_display)

    def _update_wf_display(self):
        for state, lbl in self.wf_state_labels.items():
            if state == self.wf_state:
                lbl.config(bg=WF_COLORS.get(state, "#555"), fg="#000")
            else:
                lbl.config(bg="#333", fg=FG_DIM)
        s = self.wf_stats
        txt = f"Zyklen: {s['total']}  OK: {s['ok']}  NOK: {s['nok']}"
        if s["total"] > 0:
            avg = s["total_time"] / s["total"]
            pct = s["ok"] / s["total"] * 100
            txt += f"  Avg: {avg:.2f}s  OK: {pct:.0f}%"
        self.wf_stats_label.config(text=txt)

    # ── Config Persistence ────────────────────────────────────────────────

    def _load_config(self):
        if not os.path.isfile(self.config_path):
            return
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except (json.JSONDecodeError, OSError):
            return

        # Connection (IP/Port) wird bewusst NICHT aus Config geladen —
        # der User gibt sie immer ueber das GUI-Eingabefeld ein.

        # Channel labels
        for ch in cfg.get("di_channels", []):
            addr = ch.get("address", -1)
            if 0 <= addr < NUM_CHANNELS:
                self.di_channel_labels[addr] = ch.get("label", f"DI{addr}")
                self.di_labels[addr].config(text=self.di_channel_labels[addr])
        for ch in cfg.get("do_channels", []):
            addr = ch.get("address", -1)
            if 0 <= addr < NUM_CHANNELS:
                self.do_channel_labels[addr] = ch.get("label", f"DO{addr}")
                self.do_labels[addr].config(text=self.do_channel_labels[addr])

        # Tooltips for DO checkboxes
        for i in range(NUM_CHANNELS):
            tip = self.do_channel_labels[i]
            ToolTip(self._ok_do_cbs[i], tip)
            ToolTip(self._nok_do_cbs[i], tip)

        # Workflow params
        wf = cfg.get("workflow", {})
        for key in ("trigger_di", "trigger_edge", "debounce_s", "capture_delay_s",
                     "capture_duration_s", "inference_duration_s", "result_pulse_s",
                     "cooldown_s", "light_do", "simulate_result"):
            if key in wf and key in self.wf_vars:
                self.wf_vars[key].set(str(wf[key]))

        # OK/NOK DO migration
        if "ok_dos" in wf:
            ok_dos = wf["ok_dos"]
            nok_dos = wf.get("nok_dos", [])
        elif "result_do" in wf:
            result_do = wf["result_do"]
            result_mode = wf.get("result_mode", "ok_pulse")
            if result_mode == "ok_pulse":
                ok_dos, nok_dos = [result_do], []
            elif result_mode == "nok_pulse":
                ok_dos, nok_dos = [], [result_do]
            else:
                ok_dos, nok_dos = [result_do], [result_do]
        else:
            ok_dos, nok_dos = [], []

        for i in range(NUM_CHANNELS):
            self.ok_do_vars[i].set(i in ok_dos)
            self.nok_do_vars[i].set(i in nok_dos)

    def _save_config(self):
        try:
            cfg = {
                "connection": {
                    "ip": self.ip_var.get().strip(),
                    "port": int(self.port_var.get().strip()),
                    "timeout": 3, "retries": 3,
                },
                "polling": {
                    "interval_ms": int(self.poll_var.get().strip()),
                    "log_file": "modbus_tester.log",
                },
                "di_channels": [
                    {"address": i, "label": self.di_channel_labels[i]}
                    for i in range(NUM_CHANNELS)
                ],
                "do_channels": [
                    {"address": i, "label": self.do_channel_labels[i]}
                    for i in range(NUM_CHANNELS)
                ],
                "workflow": {
                    "name": "Inspektions-Zyklus",
                    "enabled": self.wf_enabled,
                    "trigger_di": int(self.wf_vars["trigger_di"].get()),
                    "trigger_edge": self.wf_vars["trigger_edge"].get(),
                    "debounce_s": float(self.wf_vars["debounce_s"].get()),
                    "light_do": int(self.wf_vars["light_do"].get()),
                    "ok_dos": [i for i in range(NUM_CHANNELS)
                               if self.ok_do_vars[i].get()],
                    "nok_dos": [i for i in range(NUM_CHANNELS)
                                if self.nok_do_vars[i].get()],
                    "capture_delay_s": float(self.wf_vars["capture_delay_s"].get()),
                    "capture_duration_s": float(
                        self.wf_vars["capture_duration_s"].get()),
                    "inference_duration_s": float(
                        self.wf_vars["inference_duration_s"].get()),
                    "result_pulse_s": float(self.wf_vars["result_pulse_s"].get()),
                    "simulate_result": self.wf_vars["simulate_result"].get(),
                    "cooldown_s": float(self.wf_vars["cooldown_s"].get()),
                },
            }
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
            self._log("Config gespeichert", "info")
        except Exception as e:
            self._log(f"Config Fehler: {e}", "error")

    # ── Lichtspektakel ────────────────────────────────────────────────────

    def _on_sp_start(self):
        if not self.controller.connected:
            self._log("Nicht verbunden!")
            return
        mode = self.spektakel_var.get()
        try:
            speed = float(self.speed_var.get())
        except ValueError:
            speed = 0.1
        self.spektakel.start(mode, speed)
        self.btn_sp_start.config(state=tk.DISABLED)
        self.btn_sp_stop.config(state=tk.NORMAL)
        self._log(f"Spektakel: {mode} ({speed}s)")

    def _on_sp_stop(self):
        self.spektakel.stop()
        self.btn_sp_start.config(state=tk.NORMAL)
        self.btn_sp_stop.config(state=tk.DISABLED)

    # ── Log ───────────────────────────────────────────────────────────────

    def _log(self, msg, tag=None):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = f"[{ts}] {msg}\n"
        self.log_text.config(state=tk.NORMAL)
        if tag:
            self.log_text.insert(tk.END, line, tag)
        else:
            self.log_text.insert(tk.END, line)
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _on_clear_log(self):
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.config(state=tk.DISABLED)

    # ── Lifecycle ─────────────────────────────────────────────────────────

    def _on_close(self):
        self._on_wf_stop()
        self._on_sp_stop()
        self._stop_monitoring()
        if self.controller.connected:
            self.controller.disconnect()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    TesterGUI().run()
