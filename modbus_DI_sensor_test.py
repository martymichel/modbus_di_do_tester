"""
Modbus DI Sensor-Test — WAGO 750-362 + 750-430 (8x DI)
========================================================
Ueberwacht DI0-DI7, zeigt Zustandswechsel mit Timestamp.
PNP-Sensoren an DI1 und DI2 angeschlossen.

WAGO Modbus Mapping (aus WBM):
  Modul 1: 750-4xx (DI) — Input Register 0, Bits 0-7  (FC3/FC4)
  Modul 2: 750-5xx (DO) — Output Coils 0-7             (FC5)
"""

import time
import logging
from pymodbus.client.sync import ModbusTcpClient

WAGO_IP = "192.168.1.157"
MODBUS_PORT = 502
POLL_INTERVAL = 0.05  # 50ms Polling

NUM_DI = 8
SENSOR_CHANNELS = [0, 1]  # DI1=Addr0, DI2=Addr1 (0-basiert)
DI_REGISTER = 0  # Input Register 0 enthaelt Bits 0-7 der 750-430

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%H:%M:%S",
)

LABELS = {
    0: "DI1 (Sensor 1)",
    1: "DI2 (Sensor 2)",
    2: "DI3", 3: "DI4", 4: "DI5", 5: "DI6", 6: "DI7", 7: "DI8",
}


def read_di_states(client):
    """Liest 8 DI-Bits aus Input Register 0 (FC4)."""
    result = client.read_input_registers(DI_REGISTER, count=1)
    if result is None or result.isError():
        return None
    word = result.registers[0]
    return [bool((word >> i) & 1) for i in range(NUM_DI)]


def main():
    client = ModbusTcpClient(WAGO_IP, port=MODBUS_PORT, timeout=3)

    if not client.connect():
        logging.error("Verbindung zu %s:%d fehlgeschlagen!", WAGO_IP, MODBUS_PORT)
        return

    logging.info("Verbunden mit %s:%d", WAGO_IP, MODBUS_PORT)
    logging.info("Lese DI via Input Register %d (FC4)", DI_REGISTER)
    logging.info("Ueberwache DI1 (Sensor 1) und DI2 (Sensor 2)")
    logging.info("Ctrl+C zum Beenden")
    print()

    prev_states = [None] * NUM_DI
    change_count = [0] * NUM_DI
    first_read = True

    try:
        while True:
            states = read_di_states(client)
            if states is None:
                logging.warning("Lesefehler — versuche erneut...")
                time.sleep(0.5)
                continue

            if first_read:
                print("  Aktueller Zustand:")
                for i in range(NUM_DI):
                    marker = " <<" if i in SENSOR_CHANNELS else ""
                    s = "HIGH" if states[i] else "LOW "
                    print(f"    [{i}] {LABELS[i]:20s}  {s}{marker}")
                print()
                prev_states = list(states)
                first_read = False
                continue

            for i in range(NUM_DI):
                if states[i] != prev_states[i]:
                    old = "HIGH" if prev_states[i] else "LOW"
                    new = "HIGH" if states[i] else "LOW"
                    change_count[i] += 1
                    edge = "RISING " if states[i] else "FALLING"
                    marker = " ***" if i in SENSOR_CHANNELS else ""
                    print(f"  {edge}  {LABELS[i]:20s}  {old} -> {new}  "
                          f"(#{change_count[i]}){marker}")

            prev_states = list(states)
            time.sleep(POLL_INTERVAL)

    except KeyboardInterrupt:
        print("\n")
        logging.info("Beendet. Statistik:")
        for i in range(NUM_DI):
            if change_count[i] > 0:
                print(f"    {LABELS[i]:20s}  {change_count[i]} Wechsel")
        if all(c == 0 for c in change_count):
            print("    Keine Zustandswechsel erkannt.")
    finally:
        client.close()
        logging.info("Verbindung geschlossen")


if __name__ == "__main__":
    main()
