"""
Modbus DI/DO Tester — WAGO 750-362 with 750-430 (8x DI) and 750-530 (8x DO).

Standalone CLI tool for configuring, monitoring and testing digital I/O channels.
Includes a workflow engine that simulates the full inspection cycle:
  Sensor trigger -> Light ON -> Capture delay -> Capture -> Light OFF + Inference -> Result

Uses pymodbus==2.5.3 (stable 2.x API). Patterns adapted from
real_time_anomaly_detection_app_v4/hardware/modbus_manager.py.
"""

import argparse
import json
import logging
import os
import random
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

try:
    from pymodbus.client.sync import ModbusTcpClient
    MODBUS_AVAILABLE = True
except ImportError:
    MODBUS_AVAILABLE = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("modbus_tester")

NUM_CHANNELS = 8


# ═══════════════════════════════════════════════════════════════════════════════
# ModbusController — low-level hardware abstraction
# ═══════════════════════════════════════════════════════════════════════════════

class ModbusController:
    def __init__(self, ip: str = "192.168.1.157", port: int = 502,
                 timeout: int = 3, retries: int = 3):
        self.ip = ip
        self.port = port
        self.timeout = timeout
        self.retries = retries
        self.client = None
        self.connected = False
        self._lock = threading.Lock()
        self._pulse_timers: list = []
        self._resetting = False
        self.di_states = [False] * NUM_CHANNELS
        self.do_states = [False] * NUM_CHANNELS

    def connect(self) -> bool:
        if not MODBUS_AVAILABLE:
            logger.error("pymodbus nicht verfuegbar — pip install pymodbus==2.5.3")
            return False
        try:
            if self.client:
                try:
                    self.client.close()
                    time.sleep(0.3)
                except Exception:
                    pass
            self.client = ModbusTcpClient(
                self.ip, port=self.port,
                timeout=self.timeout, retries=self.retries,
                retry_on_empty=True,
            )
            self.connected = self.client.connect()
            if self.connected:
                logger.info("Verbunden mit %s:%d", self.ip, self.port)
            else:
                logger.error("Verbindung zu %s:%d fehlgeschlagen", self.ip, self.port)
            return self.connected
        except Exception as e:
            logger.error("Verbindungsfehler: %s", e)
            self.connected = False
            return False

    def disconnect(self) -> None:
        self.set_safe_state()
        self.connected = False
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None
        logger.info("Getrennt")

    def restart_controller(self) -> bool:
        """WAGO 750-362 Hardware-Reset: Register 0x2040 = 0xAA55."""
        try:
            tmp = ModbusTcpClient(self.ip, port=self.port, timeout=2)
            if not tmp.connect():
                return False
            tmp.write_register(0x2040, 0xAA55)
            logger.info("Controller-Reset gesendet (0x2040=0xAA55)")
            return True
        except Exception:
            return True  # WAGO reboots immediately — error is expected
        finally:
            try:
                tmp.close()
            except Exception:
                pass

    def read_all_di(self) -> list:
        """Liest 8 DI-Bits aus Input Register 0 (FC4).

        WAGO 750-362 + 750-430: DI-Bits liegen als Bitmask in
        Input Register 0 (FC4), nicht als Discrete Inputs (FC2).
        """
        if not self.connected or not self.client:
            return list(self.di_states)
        slave_failure = False
        try:
            with self._lock:
                result = self.client.read_input_registers(0, count=1)
                if result is None or result.isError():
                    slave_failure = self._is_slave_failure(result)
                    return list(self.di_states)
                word = result.registers[0]
                self.di_states = [bool((word >> i) & 1) for i in range(NUM_CHANNELS)]
                return list(self.di_states)
        except Exception as e:
            if "Connection" in str(e) or "timed out" in str(e).lower():
                self._handle_connection_lost(str(e))
            return list(self.di_states)
        finally:
            if slave_failure:
                self._handle_slave_failure()

    def write_coil(self, address: int, state: bool) -> bool:
        if not self.connected or not self.client:
            return False
        if not 0 <= address < NUM_CHANNELS:
            return False
        slave_failure = False
        try:
            with self._lock:
                result = self.client.write_coil(address, state)
                success = not result.isError()
                if success:
                    self.do_states[address] = state
                else:
                    slave_failure = self._is_slave_failure(result)
                    if not slave_failure:
                        logger.warning("Coil %d = %s: Schreibfehler", address, state)
                return success
        except Exception as e:
            logger.error("Coil %d Fehler: %s", address, e)
            if "Connection" in str(e) or "timed out" in str(e).lower():
                self._handle_connection_lost(str(e))
            return False
        finally:
            if slave_failure:
                self._handle_slave_failure()

    def toggle_coil(self, address: int) -> bool:
        new_state = not self.do_states[address]
        return self.write_coil(address, new_state)

    def pulse_coil(self, address: int, duration: float) -> None:
        if self.write_coil(address, True):
            def _off(a=address):
                self.write_coil(a, False)
                with self._lock:
                    try:
                        self._pulse_timers.remove(timer)
                    except ValueError:
                        pass
            timer = threading.Timer(duration, _off)
            timer.daemon = True
            with self._lock:
                self._pulse_timers.append(timer)
            timer.start()

    def set_safe_state(self) -> None:
        with self._lock:
            timers = list(self._pulse_timers)
            self._pulse_timers.clear()
        for t in timers:
            t.cancel()
        if self.connected and self.client:
            for i in range(NUM_CHANNELS):
                if self.do_states[i]:
                    self.write_coil(i, False)
            logger.info("Safe State: alle DOs auf LOW")

    def _handle_connection_lost(self, reason: str) -> None:
        logger.error("Verbindung verloren: %s", reason)
        self.connected = False

    def _is_slave_failure(self, result) -> bool:
        """Prueft ob der Controller im Watchdog-Fehlerzustand steckt."""
        return (hasattr(result, "exception_code")
                and result.exception_code == 4)

    def _handle_slave_failure(self) -> None:
        """Automatischer Recovery bei WAGO SlaveFailure (Watchdog-Sperre)."""
        if self._resetting:
            return
        self._resetting = True
        try:
            logger.warning("SlaveFailure erkannt — Watchdog-Sperre? "
                           "Starte Controller-Reset...")
            self.connected = False
            if self.client:
                try:
                    self.client.close()
                except Exception:
                    pass
                self.client = None

            if self.restart_controller():
                logger.info("Controller-Reset gesendet, warte auf Reboot...")
                import time
                time.sleep(5)
                if self.connect():
                    logger.info("Reconnect nach Reset erfolgreich")
                else:
                    logger.error("Reconnect nach Reset fehlgeschlagen")
            else:
                logger.error("Controller-Reset fehlgeschlagen")
        finally:
            self._resetting = False


# ═══════════════════════════════════════════════════════════════════════════════
# StateLogger — state change logging with timestamps
# ═══════════════════════════════════════════════════════════════════════════════

class StateLogger:
    def __init__(self, log_file: str = None):
        self.entries: list = []
        self.log_file = log_file
        self.prev_di = [None] * NUM_CHANNELS
        self.prev_do = [None] * NUM_CHANNELS
        self._file_handle = None
        if log_file:
            try:
                self._file_handle = open(log_file, "a", encoding="utf-8")
            except Exception as e:
                logger.warning("Log-Datei %s: %s", log_file, e)

    def log_event(self, ch_type: str, address: int, label: str,
                  old_state, new_state) -> None:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        old_str = self._state_str(old_state)
        new_str = self._state_str(new_state)
        if address >= 0:
            msg = f"[{ts}] {ch_type}{address} ({label}): {old_str} -> {new_str}"
        else:
            msg = f"[{ts}] {ch_type} ({label}): {old_str} -> {new_str}"
        self.entries.append({"ts": ts, "type": ch_type, "addr": address,
                             "label": label, "old": old_state, "new": new_state})
        print(f"  {msg}")
        if self._file_handle:
            try:
                self._file_handle.write(msg + "\n")
                self._file_handle.flush()
            except Exception:
                pass

    def check_di_changes(self, current: list, labels: list) -> list:
        changes = []
        for i in range(NUM_CHANNELS):
            if self.prev_di[i] is not None and current[i] != self.prev_di[i]:
                self.log_event("DI", i, labels[i], self.prev_di[i], current[i])
                changes.append((i, self.prev_di[i], current[i]))
            self.prev_di[i] = current[i]
        return changes

    def check_do_changes(self, current: list, labels: list) -> None:
        for i in range(NUM_CHANNELS):
            if self.prev_do[i] is not None and current[i] != self.prev_do[i]:
                self.log_event("DO", i, labels[i], self.prev_do[i], current[i])
            self.prev_do[i] = current[i]

    def get_recent(self, count: int = 20) -> list:
        return self.entries[-count:]

    def close(self) -> None:
        if self._file_handle:
            self._file_handle.close()

    @staticmethod
    def _state_str(val) -> str:
        if val is None:
            return "---"
        if isinstance(val, bool):
            return "HIGH" if val else "LOW"
        return str(val)


# ═══════════════════════════════════════════════════════════════════════════════
# WorkflowEngine — inspection cycle state machine
# ═══════════════════════════════════════════════════════════════════════════════

class WorkflowEngine:
    """
    State machine for the inspection workflow:
      IDLE -> LIGHT_ON -> CAPTURING -> INFERENCE -> RESULT -> IDLE
    """
    STATES = ("IDLE", "LIGHT_ON", "CAPTURING", "INFERENCE", "RESULT")

    def __init__(self, controller: ModbusController, state_logger: StateLogger,
                 config: dict):
        self.controller = controller
        self.logger = state_logger
        self.state = "IDLE"
        self.enabled = False
        self._stop_event = threading.Event()
        self._cycle_thread = None
        self._alt_counter = 0

        # Config defaults
        self.trigger_di = config.get("trigger_di", 0)
        self.trigger_edge = config.get("trigger_edge", "rising")
        self.debounce_s = config.get("debounce_s", 0.05)
        self.light_do = config.get("light_do", 0)
        self.result_do = config.get("result_do", 1)
        self.result_mode = config.get("result_mode", "ok_pulse")
        self.capture_delay_s = config.get("capture_delay_s", 0.2)
        self.capture_duration_s = config.get("capture_duration_s", 0.5)
        self.inference_duration_s = config.get("inference_duration_s", 1.0)
        self.result_pulse_s = config.get("result_pulse_s", 1.0)
        self.simulate_result = config.get("simulate_result", "random")
        self.cooldown_s = config.get("cooldown_s", 0.5)
        self.name = config.get("name", "Inspektions-Zyklus")

        self._last_cycle_end = 0.0
        self.stats = {"total": 0, "ok": 0, "nok": 0, "total_time": 0.0}

    def start(self) -> None:
        self.enabled = True
        self._stop_event.clear()
        logger.info("Workflow '%s' aktiviert — warte auf Trigger DI%d (%s)",
                     self.name, self.trigger_di, self.trigger_edge)

    def stop(self) -> None:
        self.enabled = False
        self._stop_event.set()
        if self._cycle_thread and self._cycle_thread.is_alive():
            self._cycle_thread.join(timeout=5)
        self.state = "IDLE"
        logger.info("Workflow gestoppt")

    def on_di_change(self, address: int, old_state: bool, new_state: bool) -> None:
        if not self.enabled or address != self.trigger_di:
            return
        if self.state != "IDLE":
            return

        triggered = False
        if self.trigger_edge == "rising" and not old_state and new_state:
            triggered = True
        elif self.trigger_edge == "falling" and old_state and not new_state:
            triggered = True
        elif self.trigger_edge == "both":
            triggered = True

        if not triggered:
            return

        elapsed = time.monotonic() - self._last_cycle_end
        if elapsed < self.cooldown_s:
            return

        # --- Entprellzeit: Signal muss stabil anliegen ---
        if self.debounce_s > 0:
            expected = new_state
            time.sleep(self.debounce_s)
            di_states = self.controller.read_all_di()
            if di_states[address] != expected:
                self.logger.log_event("WF", address, "Entprellt (Fehlausloesung)",
                                      expected, di_states[address])
                return

        self._cycle_thread = threading.Thread(target=self._run_cycle, daemon=True)
        self._cycle_thread.start()

    def manual_trigger(self) -> None:
        if self.state != "IDLE":
            logger.warning("Workflow laeuft bereits (State: %s)", self.state)
            return
        self._cycle_thread = threading.Thread(target=self._run_cycle, daemon=True)
        self._cycle_thread.start()

    def _run_cycle(self) -> None:
        cycle_start = time.monotonic()
        try:
            # --- LIGHT_ON ---
            self.state = "LIGHT_ON"
            self.controller.write_coil(self.light_do, True)
            self.logger.log_event("WF", self.light_do, "Licht EIN", False, True)
            if self._wait(self.capture_delay_s):
                return

            # --- CAPTURING ---
            self.state = "CAPTURING"
            self.logger.log_event("WF", -1, "Capture", "start",
                                  f"{self.capture_duration_s}s")
            if self._wait(self.capture_duration_s):
                return

            # --- INFERENCE ---
            self.state = "INFERENCE"
            self.controller.write_coil(self.light_do, False)
            self.logger.log_event("WF", self.light_do, "Licht AUS", True, False)
            self.logger.log_event("WF", -1, "Inferenz", "start",
                                  f"{self.inference_duration_s}s")
            if self._wait(self.inference_duration_s):
                return

            # --- RESULT ---
            self.state = "RESULT"
            is_ok = self._get_result()
            result_str = "OK" if is_ok else "NOK"
            self.logger.log_event("WF", self.result_do, f"Ergebnis {result_str}",
                                  "---", result_str)

            if self.result_mode == "ok_pulse":
                if is_ok:
                    self.controller.pulse_coil(self.result_do, self.result_pulse_s)
            elif self.result_mode == "nok_pulse":
                if not is_ok:
                    self.controller.pulse_coil(self.result_do, self.result_pulse_s)
            else:
                self.controller.pulse_coil(self.result_do, self.result_pulse_s)

            cycle_time = time.monotonic() - cycle_start
            self.stats["total"] += 1
            self.stats["ok" if is_ok else "nok"] += 1
            self.stats["total_time"] += cycle_time

            self._wait(self.result_pulse_s)

        except Exception as e:
            logger.error("Workflow-Fehler: %s", e)
        finally:
            self.state = "IDLE"
            self._last_cycle_end = time.monotonic()

    def _wait(self, seconds: float) -> bool:
        """Wait with stop-event check. Returns True if stopped."""
        return self._stop_event.wait(timeout=seconds)

    def _get_result(self) -> bool:
        if self.simulate_result == "ok":
            return True
        elif self.simulate_result == "nok":
            return False
        elif self.simulate_result == "alternating":
            self._alt_counter += 1
            return self._alt_counter % 2 == 0
        else:  # random
            return random.random() > 0.3  # 70% OK, 30% NOK

    def get_config_dict(self) -> dict:
        return {
            "name": self.name,
            "enabled": self.enabled,
            "trigger_di": self.trigger_di,
            "trigger_edge": self.trigger_edge,
            "debounce_s": self.debounce_s,
            "light_do": self.light_do,
            "result_do": self.result_do,
            "result_mode": self.result_mode,
            "capture_delay_s": self.capture_delay_s,
            "capture_duration_s": self.capture_duration_s,
            "inference_duration_s": self.inference_duration_s,
            "result_pulse_s": self.result_pulse_s,
            "simulate_result": self.simulate_result,
            "cooldown_s": self.cooldown_s,
        }


# ═══════════════════════════════════════════════════════════════════════════════
# TesterApp — CLI shell + monitoring
# ═══════════════════════════════════════════════════════════════════════════════

class TesterApp:
    def __init__(self, config: dict, config_path: str):
        conn = config.get("connection", {})
        self.controller = ModbusController(
            ip=conn.get("ip", "192.168.1.100"),
            port=int(conn.get("port", 502)),
            timeout=int(conn.get("timeout", 3)),
            retries=int(conn.get("retries", 3)),
        )
        polling = config.get("polling", {})
        self.poll_interval = int(polling.get("interval_ms", 100)) / 1000.0
        log_file = polling.get("log_file")

        self.state_logger = StateLogger(log_file)

        di_ch = config.get("di_channels", [])
        do_ch = config.get("do_channels", [])
        self.di_labels = [f"DI{i}" for i in range(NUM_CHANNELS)]
        self.do_labels = [f"DO{i}" for i in range(NUM_CHANNELS)]
        for ch in di_ch:
            idx = int(ch.get("address", 0))
            if 0 <= idx < NUM_CHANNELS:
                self.di_labels[idx] = ch.get("label", f"DI{idx}")
        for ch in do_ch:
            idx = int(ch.get("address", 0))
            if 0 <= idx < NUM_CHANNELS:
                self.do_labels[idx] = ch.get("label", f"DO{idx}")

        wf_cfg = config.get("workflow", {})
        self.workflow = WorkflowEngine(self.controller, self.state_logger, wf_cfg)

        self.config = config
        self.config_path = config_path
        self.monitoring = False
        self._mon_thread = None
        self.scanning = False
        self._scan_thread = None
        self.running = True

    def run(self) -> None:
        print("=" * 60)
        print("  Modbus DI/DO Tester — WAGO 750-362")
        print(f"  Ziel: {self.controller.ip}:{self.controller.port}")
        print("  'help' fuer Kommandouebersicht, 'quit' zum Beenden")
        print("=" * 60)
        self._cli_loop()

    def _cli_loop(self) -> None:
        while self.running:
            try:
                raw = input(">> ").strip()
            except (EOFError, KeyboardInterrupt):
                self._cmd_quit()
                break
            if not raw:
                continue
            parts = raw.split()
            cmd = parts[0].lower()
            args = parts[1:]

            try:
                if cmd == "connect":
                    self._cmd_connect(args)
                elif cmd == "disconnect":
                    self._cmd_disconnect()
                elif cmd == "reconnect":
                    self._cmd_disconnect()
                    self._cmd_connect([])
                elif cmd == "reset":
                    self._cmd_reset()
                elif cmd == "status":
                    self._cmd_status()
                elif cmd == "di":
                    self._cmd_di()
                elif cmd == "do":
                    self._cmd_do(args)
                elif cmd == "mon":
                    self._cmd_mon(args)
                elif cmd == "scan":
                    self._cmd_scan(args)
                elif cmd == "wf":
                    self._cmd_wf(args)
                elif cmd == "log":
                    self._cmd_log(args)
                elif cmd == "save":
                    self._cmd_save()
                elif cmd == "help":
                    self._cmd_help()
                elif cmd in ("quit", "q", "exit"):
                    self._cmd_quit()
                else:
                    print(f"  Unbekannt: '{cmd}' — 'help' fuer Hilfe")
            except Exception as e:
                print(f"  Fehler: {e}")

    # ── Connection ────────────────────────────────────────────────────────

    def _cmd_connect(self, args: list) -> None:
        if args:
            self.controller.ip = args[0]
            if len(args) > 1:
                self.controller.port = int(args[1])
        if self.controller.connect():
            print(f"  Verbunden mit {self.controller.ip}:{self.controller.port}")
        else:
            print("  Verbindung fehlgeschlagen")

    def _cmd_disconnect(self) -> None:
        self._stop_monitoring()
        self._stop_scan()
        self.workflow.stop()
        self.controller.disconnect()

    def _cmd_reset(self) -> None:
        print("  Sende WAGO Controller-Reset...")
        if self.controller.restart_controller():
            print("  Reset gesendet. Controller startet neu (~4s).")
            self.controller.connected = False
        else:
            print("  Reset fehlgeschlagen")

    def _cmd_status(self) -> None:
        status = "VERBUNDEN" if self.controller.connected else "GETRENNT"
        print(f"  Status:     {status}")
        print(f"  Ziel:       {self.controller.ip}:{self.controller.port}")
        print(f"  Monitoring: {'EIN' if self.monitoring else 'AUS'} "
              f"({int(self.poll_interval * 1000)}ms)")
        print(f"  Workflow:   {self.workflow.state} "
              f"({'aktiv' if self.workflow.enabled else 'inaktiv'})")

    # ── DI / DO ───────────────────────────────────────────────────────────

    def _cmd_di(self) -> None:
        states = self.controller.read_all_di()
        print("  Digital Inputs:")
        for i in range(NUM_CHANNELS):
            s = "HIGH" if states[i] else "LOW "
            print(f"    DI{i} [{s}]  {self.di_labels[i]}")

    def _cmd_do(self, args: list) -> None:
        if not args:
            print("  Digital Outputs:")
            for i in range(NUM_CHANNELS):
                s = "HIGH" if self.controller.do_states[i] else "LOW "
                print(f"    DO{i} [{s}]  {self.do_labels[i]}")
            return

        if args[0] == "all":
            if len(args) > 1 and args[1] == "off":
                self.controller.set_safe_state()
                print("  Alle DOs -> LOW")
            elif len(args) > 1 and args[1] == "on":
                for i in range(NUM_CHANNELS):
                    self.controller.write_coil(i, True)
                print("  Alle DOs -> HIGH")
            return

        try:
            addr = int(args[0])
        except ValueError:
            print("  Syntax: do <0-7> on|off|toggle|pulse [dauer]")
            return

        if not 0 <= addr < NUM_CHANNELS:
            print("  Adresse muss 0-7 sein")
            return

        if len(args) < 2:
            s = "HIGH" if self.controller.do_states[addr] else "LOW"
            print(f"  DO{addr} = {s} ({self.do_labels[addr]})")
            return

        action = args[1].lower()
        if action == "on":
            if self.controller.write_coil(addr, True):
                print(f"  DO{addr} -> HIGH")
        elif action == "off":
            if self.controller.write_coil(addr, False):
                print(f"  DO{addr} -> LOW")
        elif action == "toggle":
            if self.controller.toggle_coil(addr):
                s = "HIGH" if self.controller.do_states[addr] else "LOW"
                print(f"  DO{addr} -> {s}")
        elif action == "pulse":
            dur = float(args[2]) if len(args) > 2 else 1.0
            self.controller.pulse_coil(addr, dur)
            print(f"  DO{addr} Puls {dur}s")
        else:
            print("  Aktionen: on, off, toggle, pulse [dauer]")

    # ── Monitoring ────────────────────────────────────────────────────────

    def _cmd_mon(self, args: list) -> None:
        if not args:
            if self.monitoring:
                print(f"  Monitoring laeuft ({int(self.poll_interval * 1000)}ms)")
            else:
                self._start_monitoring()
            return

        if args[0] == "stop":
            self._stop_monitoring()
            return

        try:
            ms = int(args[0])
            self.poll_interval = max(ms, 10) / 1000.0
            print(f"  Poll-Intervall: {int(self.poll_interval * 1000)}ms")
            if not self.monitoring:
                self._start_monitoring()
        except ValueError:
            print("  Syntax: mon [stop|<ms>]")

    def _start_monitoring(self) -> None:
        if self.monitoring:
            return
        if not self.controller.connected:
            print("  Nicht verbunden — zuerst 'connect'")
            return
        self.monitoring = True
        self._mon_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._mon_thread.start()
        print(f"  Monitoring gestartet ({int(self.poll_interval * 1000)}ms)")

    def _stop_monitoring(self) -> None:
        if not self.monitoring:
            return
        self.monitoring = False
        if self._mon_thread:
            self._mon_thread.join(timeout=2)
        print("  Monitoring gestoppt")

    def _monitor_loop(self) -> None:
        while self.monitoring and self.running:
            if not self.controller.connected:
                time.sleep(0.5)
                continue

            di_states = self.controller.read_all_di()
            changes = self.state_logger.check_di_changes(di_states, self.di_labels)
            self.state_logger.check_do_changes(
                list(self.controller.do_states), self.do_labels)

            for addr, old, new in changes:
                self.workflow.on_di_change(addr, old, new)

            time.sleep(self.poll_interval)

    # ── Scan (live display) ───────────────────────────────────────────────

    def _cmd_scan(self, args: list) -> None:
        if args and args[0] == "stop":
            self._stop_scan()
            return
        if self.scanning:
            print("  Scan laeuft bereits — 'scan stop' zum Beenden")
            return
        if not self.controller.connected:
            print("  Nicht verbunden — zuerst 'connect'")
            return
        if not self.monitoring:
            self._start_monitoring()
        self.scanning = True
        self._scan_thread = threading.Thread(target=self._scan_loop, daemon=True)
        self._scan_thread.start()
        print("  Scan gestartet — Enter druecken zum Beenden")

    def _stop_scan(self) -> None:
        if not self.scanning:
            return
        self.scanning = False
        if self._scan_thread:
            self._scan_thread.join(timeout=2)
        print("  Scan gestoppt")

    def _scan_loop(self) -> None:
        while self.scanning and self.running:
            os.system("cls" if os.name == "nt" else "clear")
            status = "VERBUNDEN" if self.controller.connected else "GETRENNT"
            print(f"=== Modbus DI/DO Tester — {self.controller.ip}:{self.controller.port}"
                  f" — {status} ===")
            print()

            # DI states
            di_line = ""
            lbl_line = ""
            for i in range(NUM_CHANNELS):
                s = "HIGH" if self.controller.di_states[i] else "LOW "
                di_line += f" [{i}:{s}]"
                lbl = self.di_labels[i][:8].ljust(8)
                lbl_line += f"  {lbl} "
            print(f"  DI:{di_line}")
            print(f"      {lbl_line}")

            # DO states
            do_line = ""
            lbl_line = ""
            for i in range(NUM_CHANNELS):
                s = "HIGH" if self.controller.do_states[i] else "LOW "
                do_line += f" [{i}:{s}]"
                lbl = self.do_labels[i][:8].ljust(8)
                lbl_line += f"  {lbl} "
            print(f"  DO:{do_line}")
            print(f"      {lbl_line}")
            print()

            # Workflow status
            wf = self.workflow
            wf_status = f"State: {wf.state}"
            if wf.enabled:
                wf_status += " (aktiv)"
            else:
                wf_status += " (inaktiv)"
            print(f"  Workflow: {wf_status}")
            if wf.stats["total"] > 0:
                avg = wf.stats["total_time"] / wf.stats["total"]
                print(f"  Zyklen: {wf.stats['total']}  "
                      f"OK: {wf.stats['ok']}  NOK: {wf.stats['nok']}  "
                      f"Avg: {avg:.2f}s")
            print()

            # Last log entries
            recent = self.state_logger.get_recent(5)
            if recent:
                print("  Letzte Events:")
                for e in recent:
                    old_s = StateLogger._state_str(e["old"])
                    new_s = StateLogger._state_str(e["new"])
                    if e["addr"] >= 0:
                        print(f"    [{e['ts']}] {e['type']}{e['addr']} "
                              f"({e['label']}): {old_s} -> {new_s}")
                    else:
                        print(f"    [{e['ts']}] {e['type']} "
                              f"({e['label']}): {old_s} -> {new_s}")

            print()
            print("  Enter druecken zum Beenden | "
                  f"Poll: {int(self.poll_interval * 1000)}ms")
            time.sleep(0.5)

    # ── Workflow ──────────────────────────────────────────────────────────

    def _cmd_wf(self, args: list) -> None:
        if not args:
            self._wf_status()
            return

        sub = args[0].lower()
        if sub == "start":
            if not self.controller.connected:
                print("  Nicht verbunden — zuerst 'connect'")
                return
            if not self.monitoring:
                self._start_monitoring()
            self.workflow.start()
        elif sub == "stop":
            self.workflow.stop()
        elif sub == "trigger":
            if not self.controller.connected:
                print("  Nicht verbunden")
                return
            self.workflow.manual_trigger()
            print("  Manueller Trigger ausgeloest")
        elif sub == "set":
            self._wf_set(args[1:])
        elif sub == "result":
            if len(args) > 1:
                mode = args[1].lower()
                valid = ("ok", "nok", "random", "alternating", "alt")
                if mode == "alt":
                    mode = "alternating"
                if mode in valid:
                    self.workflow.simulate_result = mode
                    print(f"  Simuliertes Ergebnis: {mode}")
                else:
                    print(f"  Gueltige Modi: {', '.join(valid)}")
            else:
                print(f"  Aktuell: {self.workflow.simulate_result}")
        elif sub == "stats":
            self._wf_stats()
        elif sub == "reset":
            self.workflow.stats = {"total": 0, "ok": 0, "nok": 0, "total_time": 0.0}
            print("  Statistiken zurueckgesetzt")
        else:
            print("  wf [start|stop|trigger|set|result|stats|reset]")

    def _wf_status(self) -> None:
        wf = self.workflow
        print(f"  Workflow:  {wf.name}")
        print(f"  State:     {wf.state} ({'aktiv' if wf.enabled else 'inaktiv'})")
        print(f"  Trigger:   DI{wf.trigger_di} ({self.di_labels[wf.trigger_di]}) "
              f"edge={wf.trigger_edge}  entprellzeit={wf.debounce_s}s")
        print(f"  Licht:     DO{wf.light_do} ({self.do_labels[wf.light_do]})")
        print(f"  Ergebnis:  DO{wf.result_do} ({self.do_labels[wf.result_do]}) "
              f"mode={wf.result_mode}")
        print(f"  Timings:   delay={wf.capture_delay_s}s  "
              f"capture={wf.capture_duration_s}s  "
              f"inferenz={wf.inference_duration_s}s  "
              f"puls={wf.result_pulse_s}s")
        print(f"  Simulate:  {wf.simulate_result}  cooldown={wf.cooldown_s}s")
        self._wf_stats()

    def _wf_stats(self) -> None:
        s = self.workflow.stats
        print(f"  Zyklen:    {s['total']}  OK: {s['ok']}  NOK: {s['nok']}")
        if s["total"] > 0:
            avg = s["total_time"] / s["total"]
            pct = s["ok"] / s["total"] * 100
            print(f"  Avg-Zeit:  {avg:.2f}s  OK-Rate: {pct:.0f}%")

    def _wf_set(self, args: list) -> None:
        if len(args) < 2:
            print("  Syntax: wf set <parameter> <wert>")
            print("  Parameter: trigger_di, trigger_edge, light_do, result_do, "
                  "result_mode,")
            print("             capture_delay_s, capture_duration_s, "
                  "inference_duration_s,")
            print("             result_pulse_s, cooldown_s")
            return
        key = args[0]
        val = args[1]
        wf = self.workflow

        float_keys = {"debounce_s", "capture_delay_s", "capture_duration_s",
                       "inference_duration_s", "result_pulse_s", "cooldown_s"}
        int_keys = {"trigger_di", "light_do", "result_do"}
        str_keys = {"trigger_edge", "result_mode"}

        if key in float_keys:
            setattr(wf, key, float(val))
            print(f"  {key} = {float(val)}")
        elif key in int_keys:
            v = int(val)
            if not 0 <= v < NUM_CHANNELS:
                print("  Wert muss 0-7 sein")
                return
            setattr(wf, key, v)
            print(f"  {key} = {v}")
        elif key in str_keys:
            setattr(wf, key, val)
            print(f"  {key} = {val}")
        else:
            print(f"  Unbekannter Parameter: {key}")

    # ── Log ───────────────────────────────────────────────────────────────

    def _cmd_log(self, args: list) -> None:
        count = int(args[0]) if args else 20
        entries = self.state_logger.get_recent(count)
        if not entries:
            print("  Keine Log-Eintraege")
            return
        print(f"  Letzte {len(entries)} Events:")
        for e in entries:
            old_s = StateLogger._state_str(e["old"])
            new_s = StateLogger._state_str(e["new"])
            if e["addr"] >= 0:
                print(f"    [{e['ts']}] {e['type']}{e['addr']} "
                      f"({e['label']}): {old_s} -> {new_s}")
            else:
                print(f"    [{e['ts']}] {e['type']} "
                      f"({e['label']}): {old_s} -> {new_s}")

    # ── Save ──────────────────────────────────────────────────────────────

    def _cmd_save(self) -> None:
        self.config["connection"]["ip"] = self.controller.ip
        self.config["connection"]["port"] = self.controller.port
        self.config["polling"]["interval_ms"] = int(self.poll_interval * 1000)
        self.config["di_channels"] = [
            {"address": i, "label": self.di_labels[i]} for i in range(NUM_CHANNELS)
        ]
        self.config["do_channels"] = [
            {"address": i, "label": self.do_labels[i]} for i in range(NUM_CHANNELS)
        ]
        self.config["workflow"] = self.workflow.get_config_dict()
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)
            print(f"  Config gespeichert: {self.config_path}")
        except Exception as e:
            print(f"  Fehler beim Speichern: {e}")

    # ── Quit ──────────────────────────────────────────────────────────────

    def _cmd_quit(self) -> None:
        print("  Beende...")
        self.running = False
        self._stop_scan()
        self._stop_monitoring()
        self.workflow.stop()
        if self.controller.connected:
            self.controller.disconnect()
        self.state_logger.close()

    # ── Help ──────────────────────────────────────────────────────────────

    def _cmd_help(self) -> None:
        print("""
  === Modbus DI/DO Tester — Kommandos ===

  Verbindung:
    connect [ip] [port]    Verbinden (Default aus Config)
    disconnect             Trennen (Safe State)
    reconnect              Neu verbinden
    reset                  WAGO Controller-Reset (0x2040)
    status                 Verbindungsstatus

  Digitale Ein-/Ausgaenge:
    di                     Alle 8 DI-Zustaende lesen
    do                     Alle 8 DO-Zustaende anzeigen
    do <0-7> on|off        DO setzen
    do <0-7> toggle        DO umschalten
    do <0-7> pulse [s]     DO pulsen (Default: 1s)
    do all off|on          Alle DOs setzen

  Monitoring:
    mon                    Monitoring starten (DI-Polling)
    mon stop               Monitoring stoppen
    mon <ms>               Poll-Intervall aendern
    scan                   Live-Anzeige aller Kanaele
    scan stop              Live-Anzeige stoppen

  Workflow (Inspektions-Zyklus):
    wf                     Workflow-Status + Config anzeigen
    wf start               Workflow aktivieren (wartet auf Sensor)
    wf stop                Workflow deaktivieren
    wf trigger             Zyklus manuell ausloesen
    wf set <key> <val>     Parameter aendern
    wf result <mode>       Ergebnis-Modus: ok|nok|random|alt
    wf stats               Statistiken anzeigen
    wf reset               Statistiken zuruecksetzen

    Workflow-Ablauf:
      Sensor -> Entprellzeit -> Licht EIN -> Capture Delay ->
      Capture -> Licht AUS + Inferenz -> Ergebnis (OK/NOK Puls) -> IDLE

  Sonstiges:
    log [n]                Letzte n Log-Eintraege (Default: 20)
    save                   Config speichern
    help                   Diese Hilfe
    quit / q / exit        Beenden
""")


# ═══════════════════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════════════════

def load_config(path: str) -> dict:
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    logger.info("Config %s nicht gefunden — verwende Defaults", path)
    return {}


def main():
    parser = argparse.ArgumentParser(
        description="Modbus DI/DO Tester — WAGO 750-362")
    parser.add_argument("--config", default="tester_config.json",
                        help="Config-Datei (Default: tester_config.json)")
    parser.add_argument("--ip", help="Controller-IP ueberschreiben")
    parser.add_argument("--port", type=int, help="Controller-Port ueberschreiben")
    parser.add_argument("--sim", action="store_true",
                        help="Simulator-Modus (127.0.0.1:5020)")
    args = parser.parse_args()

    config_path = args.config
    if not os.path.isabs(config_path):
        config_path = os.path.join(os.path.dirname(__file__) or ".", config_path)

    config = load_config(config_path)

    if args.sim:
        config.setdefault("connection", {})["ip"] = "127.0.0.1"
        config.setdefault("connection", {})["port"] = 5020
    if args.ip:
        config.setdefault("connection", {})["ip"] = args.ip
    if args.port:
        config.setdefault("connection", {})["port"] = args.port

    app = TesterApp(config, config_path)
    app.run()


if __name__ == "__main__":
    main()
