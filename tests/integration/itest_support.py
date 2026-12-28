"""Shared helpers for the integration tests (environment, panel, Modbus, polling)."""
from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path

from pymodbus.client import ModbusTcpClient

HOST = os.environ.get("VRIO_HOST", "172.30.250.10")
# The same device with VRIO_INPUT_TIMEOUT_MS=1000
TIMEOUT_HOST = os.environ.get("VRIO_TIMEOUT_HOST", "172.30.250.11")
MODBUS_PORT = int(os.environ.get("VRIO_MODBUS_PORT", "502"))
PANEL_URL = os.environ.get("VRIO_PANEL_URL", f"http://{HOST}:8080").rstrip("/")
COMPOSE_FILE = os.environ.get("VRIO_COMPOSE_FILE",
                              str(Path(__file__).with_name("docker-compose.test.yml")))
# One originator identity for the whole run, like a single Soft PLC. OpENer keeps a
# timed-out Exclusive Owner and lets only the same originator replace it.
PLC_SERIAL = 0x00502001
OTHER_PLC_SERIAL = 0x00502002
N_DI = 64     # PLC outputs: 8 bytes
N_COIL = 80   # PLC inputs: 10 bytes

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def panel_state(url: str = PANEL_URL) -> dict:
    with _opener.open(url + "/api/state", timeout=2) as r:
        return json.load(r)


def panel_status(url: str = PANEL_URL) -> dict:
    return panel_state(url)["status"]


def wait_until(pred, timeout_s: float, interval_s: float = 0.002, what: str = "condition"):
    """Poll pred() until truthy; returns (value, elapsed_s). Raises AssertionError on timeout."""
    t0 = time.monotonic()
    while True:
        v = pred()
        if v:
            return v, time.monotonic() - t0
        if time.monotonic() - t0 > timeout_s:
            raise AssertionError(f"{what} not met within {timeout_s}s")
        time.sleep(interval_s)


class Modbus:
    def __init__(self, host: str = HOST):
        self.client = ModbusTcpClient(host, port=MODBUS_PORT, timeout=2)
        if not self.client.connect():
            raise RuntimeError(f"cannot connect to Modbus {host}:{MODBUS_PORT}")

    def di(self) -> list[bool]:
        r = self.client.read_discrete_inputs(0, count=N_DI, device_id=1)
        assert not r.isError(), r
        return list(r.bits[:N_DI])

    def write_coil(self, addr: int, value: bool) -> None:
        r = self.client.write_coil(addr, value, device_id=1)
        assert not r.isError(), r

    def clear_coils(self) -> None:
        r = self.client.write_coils(0, [False] * N_COIL, device_id=1)
        assert not r.isError(), r

    def close(self) -> None:
        self.client.close()
