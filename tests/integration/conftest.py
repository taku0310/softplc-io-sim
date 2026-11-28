"""Fixtures for the end-to-end tests against the docker test stack.

Start the stack and run these with scripts/itest.sh. The tests run on the
host and reach the containers on the bridge network directly:
  VRIO_HOST         adapter address (default 172.30.250.10)
  VRIO_MODBUS_PORT  Modbus TCP port (default 502)
  VRIO_PANEL_URL    panel base URL (default http://172.30.250.10:8080)
  VRIO_COMPOSE_FILE compose file for host_control tests (default: next to this file)
Manual start: docker compose -f tests/integration/docker-compose.test.yml up -d --build
"""
from __future__ import annotations

import pytest

from itest_support import HOST, PLC_SERIAL, Modbus, panel_status, wait_until
from vrio_scanner.scanner import Scanner

_measurements: list[tuple[str, str]] = []


def pytest_terminal_summary(terminalreporter):
    if _measurements:
        terminalreporter.section("vrio measurements")
        for name, text in _measurements:
            terminalreporter.write_line(f"{name}: {text}")


@pytest.fixture
def measure(request):
    """measure("text") records a measured value for the end-of-run summary."""
    def rec(text: str) -> None:
        _measurements.append((request.node.name, text))
    return rec


@pytest.fixture
def modbus():
    m = Modbus()
    m.clear_coils()
    yield m
    try:
        m.clear_coils()
    finally:
        m.close()


@pytest.fixture
def scanners():
    """Factory: scanners(**kw) -> new Scanner (own TCP session, originator PLC_SERIAL
    unless orig_serial is given). All are closed at teardown."""
    made: list[Scanner] = []

    def make(**kw) -> Scanner:
        kw.setdefault("orig_serial", PLC_SERIAL)
        s = Scanner(HOST, **kw)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()
    # start the next test from a clean adapter: no IO connection left
    wait_until(lambda: panel_status()["io_conn_count"] == 0, 3.0, 0.05,
               "io_conn_count back to 0 after teardown")


@pytest.fixture
def owner(scanners):
    """A running Exclusive Owner connection (RPI 10 ms, Run, outputs 0)."""
    conn = scanners().forward_open("owner", rpi_ms=10)
    conn.set_run(True)
    conn.wait_input(lambda d: len(d) == 10, 1.0)
    wait_until(lambda: panel_status()["conn_state_label"] == "run", 1.0, 0.01, "conn_state run")
    return conn
