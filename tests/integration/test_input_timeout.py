"""VRIO_INPUT_TIMEOUT_MS: no PLC connection while nobody writes the inputs over Modbus."""
import subprocess
import threading
import time

import pytest

from itest_support import COMPOSE_FILE, PLC_SERIAL, TIMEOUT_HOST, Modbus, panel_status, wait_until
from vrio_scanner.scanner import ForwardOpenRejected, Scanner

pytestmark = pytest.mark.integration
PANEL = f"http://{TIMEOUT_HOST}:8080"


def compose(*args):
    subprocess.run(["docker", "compose", "-f", COMPOSE_FILE, *args], check=True, capture_output=True, timeout=60)


def status():
    try:
        return panel_status(PANEL)
    except OSError:
        return None


class Writer:
    """Writes all inputs 0 every 100 ms, like a simulator whose sensors do not change."""

    def __init__(self):
        self._modbus = Modbus(TIMEOUT_HOST)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            self._modbus.clear_coils()
            time.sleep(0.1)

    def pause(self):
        """Stop writing but stay connected, like a simulator that hangs."""
        self._stop.set()
        self._thread.join()

    def stop(self):
        self.pause()
        self._modbus.close()


@pytest.fixture
def fresh():
    """The second device, just started: nobody has written yet."""
    compose("restart", "-t", "2", "adapter-timeout", "service-timeout")
    wait_until(lambda: (s := status()) and s["adapter_alive"], 30, 0.1, "device up")


@pytest.fixture
def scanner():
    with Scanner(TIMEOUT_HOST, orig_serial=PLC_SERIAL) as s:
        yield s


@pytest.fixture
def running(fresh, scanner):
    """(writer, connection): inputs written, PLC connected in Run with all outputs ON."""
    writer = Writer()
    try:
        time.sleep(0.8)  # the writes must last 0.5 s first
        conn = scanner.forward_open("owner", rpi_ms=10)
        conn.set_output(b"\xff" * 8)
        conn.set_run(True)
        wait_until(lambda: status()["conn_state_label"] == "run", 1, 0.02, "run")
        yield writer, conn
    finally:
        writer.stop()


def assert_refused(scanner):
    with pytest.raises(ForwardOpenRejected) as e:
        scanner.forward_open("owner", rpi_ms=10)
    assert e.value.general_status == 0x01
    assert e.value.extended_status == 0x0113


def outputs_off():
    m = Modbus(TIMEOUT_HOST)
    try:
        return m.di() == [False] * 64
    finally:
        m.close()


def test_refused_before_first_write(fresh, scanner):
    assert_refused(scanner)
    m = Modbus(TIMEOUT_HOST)
    try:
        m.clear_coils()
        time.sleep(0.7)
        assert_refused(scanner)  # one write is not a running simulator
    finally:
        m.close()
    writer = Writer()
    try:
        time.sleep(0.8)
        scanner.forward_open("owner", rpi_ms=10).wait_input(lambda d: len(d) == 10, 1)
    finally:
        writer.stop()


def test_same_value_writes_keep_connection(running):
    before = status()
    time.sleep(3)
    after = status()
    assert after["conn_state_label"] == "run"
    assert after["forward_open_count"] == before["forward_open_count"]
    assert after["timeout_count"] == before["timeout_count"]


def test_dropped_when_writes_stop(running, scanner, measure):
    writer, _conn = running
    assert not outputs_off()
    writer.pause()
    _, t = wait_until(lambda: status()["conn_state_label"] != "run" and outputs_off(), 2, 0.02, "dropped")
    measure(f"last write to outputs OFF: {t:.2f} s")
    assert t > 0.8
    assert_refused(scanner)


def test_service_stopped_drops_connection(running, measure):
    writer, conn = running
    writer.stop()
    t0 = time.monotonic()
    compose("stop", "-t", "0", "service-timeout")
    try:
        wait_until(lambda: time.monotonic() - conn.io.last_rx > 0.3, max(0.1, 2 - (time.monotonic() - t0)), 0.01,
                   "T->O stopped")
    finally:
        compose("start", "service-timeout")


def test_quick_restart_of_writer_drops_connection(running, scanner, measure):
    """Stop and start again within the timeout: the PLC must still see the Remote IO go away."""
    writer, _conn = running
    before = status()["forward_open_count"]
    t0 = time.monotonic()
    writer.stop()
    again = Writer()
    try:
        _, t = wait_until(lambda: status()["conn_state_label"] != "run" and outputs_off(), 0.5, 0.01, "dropped")
        measure(f"writer restarted to outputs OFF: {time.monotonic() - t0:.2f} s")
        assert_refused(scanner)
        time.sleep(0.8)
        scanner.forward_open("owner", rpi_ms=10)
        assert status()["forward_open_count"] == before + 1
    finally:
        again.stop()


def test_one_write_of_another_client_keeps_connection(running):
    before = status()["forward_open_count"]
    m = Modbus(TIMEOUT_HOST)
    m.write_coil(3, False)
    m.close()
    time.sleep(0.5)
    after = status()
    assert after["conn_state_label"] == "run"
    assert after["forward_open_count"] == before


def test_client_that_connects_for_each_write_lets_the_plc_connect(fresh, scanner):
    stop = threading.Event()

    def write():
        while not stop.is_set():
            m = Modbus(TIMEOUT_HOST)
            m.clear_coils()
            m.close()
            time.sleep(0.05)

    thread = threading.Thread(target=write, daemon=True)
    thread.start()
    try:
        time.sleep(1.0)
        scanner.forward_open("owner", rpi_ms=10).wait_input(lambda d: len(d) == 10, 1)
    finally:
        stop.set()
        thread.join()
