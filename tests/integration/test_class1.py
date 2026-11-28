"""End-to-end class 1 tests: test scanner (PLC role) <-> adapter <-> service (Modbus, panel)."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time

import pytest

from itest_support import COMPOSE_FILE, OTHER_PLC_SERIAL, Modbus, panel_status, wait_until
from vrio_scanner.scanner import ForwardOpenRejected

pytestmark = pytest.mark.integration

OUT_BIT0 = b"\x01" + bytes(7)
OUT_ON = b"\x07\x01" + bytes(6)  # Y_CONV_RUN, Y_CYL_DOWN, Y_STOPPER, Y_LAMP_GREEN


def _all_di_false(modbus) -> bool:
    return not any(modbus.di())


def _outputs_on(owner, modbus):
    owner.set_output(OUT_ON)
    wait_until(lambda: modbus.di()[0] and modbus.di()[8], 0.5, what="outputs reach DI")


def test_identity_matches(scanners):
    ident = scanners().list_identity()
    assert ident == {"vendor_id": 47, "device_type": 12, "product_code": 1660,
                     "rev_major": 1, "rev_minor": 3, "product_name": "NX-EIC202"}


def test_wrong_key_rejected(scanners):
    with pytest.raises(ForwardOpenRejected) as ei:
        scanners(product_code=1661).forward_open("owner")
    assert ei.value.general_status == 0x01
    assert ei.value.extended_status == 0x0114  # vendor id or product code mismatch


def test_output_bits_reach_modbus(owner, modbus, measure):
    assert _all_di_false(modbus)
    t0 = time.monotonic()
    owner.set_output(OUT_BIT0)
    _, dt = wait_until(lambda: modbus.di()[0], 0.2, what="DI 0 True")
    measure(f"O->T output -> Modbus DI 0: {dt * 1000:.1f} ms (bound 200 ms)")
    assert time.monotonic() - t0 <= 0.2
    di = modbus.di()
    assert di[0] and not any(di[1:])


def test_modbus_coil_reaches_t2o(owner, modbus, measure):
    assert not owner.latest_input()[1] & 0x04
    t0 = time.monotonic()
    modbus.write_coil(10, True)
    data = owner.wait_input(lambda d: d[1] & 0x04, 0.1)
    dt = time.monotonic() - t0
    measure(f"Modbus coil 10 -> T->O byte1 bit2: {dt * 1000:.1f} ms (NFR-02 bound 100 ms)")
    assert dt <= 0.1
    assert data[1] == 0x04


def test_idle_clears_outputs(owner, modbus, measure):
    _outputs_on(owner, modbus)
    owner.set_run(False)
    _, dt = wait_until(lambda: _all_di_false(modbus), 0.2, what="all DI False after Idle")
    measure(f"Idle header -> all DI False: {dt * 1000:.1f} ms")
    assert panel_status()["conn_state_label"] == "idle"
    # outputs written while Idle are not applied
    owner.set_output(OUT_ON)
    time.sleep(0.1)
    assert _all_di_false(modbus)
    owner.set_run(True)
    wait_until(lambda: modbus.di()[0], 0.2, what="DI back after Run")


def test_idle_header_only_clears_outputs(owner, modbus, measure):
    """Review Focus 5: an Idle packet with no data (header only) clears the outputs."""
    _outputs_on(owner, modbus)
    owner.set_header_only_idle(True)
    owner.set_run(False)
    _, dt = wait_until(lambda: _all_di_false(modbus), 0.2, what="all DI False after header-only Idle")
    measure(f"header-only Idle -> all DI False: {dt * 1000:.1f} ms")
    st = panel_status()
    assert st["conn_state_label"] == "idle"
    time.sleep(0.1)  # 10 x RPI with header-only packets: no timeout
    st2 = panel_status()
    assert st2["conn_state_label"] == "idle" and st2["timeout_count"] == st["timeout_count"]
    owner.set_header_only_idle(False)
    owner.set_run(True)
    wait_until(lambda: modbus.di()[0], 0.2, what="DI back after Run")


def test_timeout_clears_and_reconnect(owner, modbus, scanners, measure):
    _outputs_on(owner, modbus)
    before = panel_status()["timeout_count"]
    owner.pause_sending()
    _, dt = wait_until(lambda: _all_di_false(modbus), 0.2,
                       what="all DI False within 200 ms of pause (timeout 4 x 10 ms)")
    measure(f"pause -> all DI False: {dt * 1000:.1f} ms (bound 200 ms, timeout 40 ms)")
    st, _ = wait_until(lambda: (s := panel_status())["conn_state_label"] == "timeout" and s,
                       1.0, 0.01, "panel conn_state timeout")
    assert st["timeout_count"] == before + 1
    # OpENer drops the originator's TCP session after the timeout. The PLC reconnects
    # with a new session and the same originator identity (vendor id, serial).
    plc = owner.scanner
    plc.reconnect()
    conn = plc.forward_open("owner")
    conn.set_run(True)
    conn.set_output(OUT_BIT0)
    conn.wait_input(lambda d: len(d) == 10, 1.0)
    wait_until(lambda: modbus.di()[0], 0.5, what="DI 0 after reconnect")
    assert panel_status()["conn_state_label"] == "run"


@pytest.mark.parametrize("length", [0, 4, 400])
def test_forward_open_accepts_any_config_length(scanners, length):
    """Review Focus 1."""
    cfg = bytes((i * 7 + 1) & 0xFF for i in range(length))
    conn = scanners().forward_open("owner", config_data=cfg)
    conn.set_run(True)
    conn.wait_input(lambda d: len(d) == 10, 1.0)
    conn.forward_close()


def test_second_exclusive_owner_rejected(owner, scanners):
    """Review Focus 2."""
    with pytest.raises(ForwardOpenRejected) as ei:
        scanners(orig_serial=OTHER_PLC_SERIAL).forward_open("owner")
    assert ei.value.general_status == 0x01
    assert ei.value.extended_status == 0x0106  # ownership conflict
    n = owner.io.rx_count
    time.sleep(0.2)
    assert owner.io.rx_count >= n + 10  # first owner's T->O continues
    st = panel_status()
    assert st["conn_state_label"] == "run" and st["io_conn_count"] == 1


def test_input_only_and_listen_only(scanners, modbus):
    # Input Only alone (point-to-point T->O): fully verified, data follows the coils
    io_conn = scanners().forward_open("input_only")
    io_conn.wait_input(lambda d: len(d) == 10, 1.0)
    modbus.write_coil(10, True)
    io_conn.wait_input(lambda d: d[1] & 0x04, 0.1)
    assert panel_status()["io_conn_count"] == 1
    io_conn.forward_close()
    wait_until(lambda: panel_status()["io_conn_count"] == 0, 1.0, 0.02, "Input Only closed")

    # Listen Only next to a running Exclusive Owner (point-to-point T->O on both)
    owner = scanners().forward_open("owner")
    owner.set_run(True)
    owner.wait_input(lambda d: len(d) == 10, 1.0)
    lo = scanners().forward_open("listen_only")
    lo.wait_input(lambda d: d[1] & 0x04, 1.0)
    modbus.write_coil(10, False)
    lo.wait_input(lambda d: not d[1] & 0x04, 0.1)
    owner.wait_input(lambda d: not d[1] & 0x04, 0.1)
    wait_until(lambda: panel_status()["io_conn_count"] == 2, 1.0, 0.02, "EO + LO counted")


def test_listen_only_multicast(scanners):
    """R9: Listen Only sharing a multicast T->O producer with the Exclusive Owner.

    The Forward Opens must succeed. Receiving the multicast stream on the host
    from the docker bridge is best effort.
    """
    owner = scanners().forward_open("owner", t2o_multicast=True)
    owner.set_run(True)
    lo = scanners().forward_open("listen_only", t2o_multicast=True)
    assert lo.t2o_conn_id == owner.t2o_conn_id  # same producer
    wait_until(lambda: panel_status()["io_conn_count"] == 2, 1.0, 0.02, "EO + LO counted")
    try:
        lo.wait_input(lambda d: len(d) == 10, 1.0)
    except TimeoutError:
        pytest.xfail("multicast T->O from the docker bridge not received on this host")


@pytest.mark.host_control
def test_service_restart_keeps_connection(owner, measure):
    """Review Focus 3: restarting the service does not disturb the class 1 connection."""
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not available on this host")
    # an input set before the restart must keep its value throughout (no drop to 0)
    m = Modbus()
    try:
        m.write_coil(10, True)
    finally:
        m.close()
    owner.wait_input(lambda d: d[1] & 0x04, 0.1)
    before = panel_status()
    owner.io.reset_stats()
    t0 = time.monotonic()
    n0 = owner.io.rx_count
    lost = []
    stop = threading.Event()

    def watch_input():
        while not stop.is_set():
            d = owner.latest_input()
            if not d[1] & 0x04:
                lost.append(time.monotonic() - t0)
            time.sleep(0.002)
    watcher = threading.Thread(target=watch_input, daemon=True)
    watcher.start()
    try:
        subprocess.run(["docker", "compose", "-f", COMPOSE_FILE, "restart", "service"],
                       check=True, capture_output=True, timeout=60)
        st, _ = wait_until(lambda: _try_status(), 30.0, 0.2, "panel back after restart")
        time.sleep(0.5)
    finally:
        stop.set()
        watcher.join()
    assert not lost, f"T->O byte1 bit2 dropped during the restart (at {lost[0]:.3f} s)"
    elapsed = time.monotonic() - t0
    rx = owner.io.rx_count - n0
    age = time.monotonic() - owner.io.last_rx
    gap = owner.io.max_rx_gap_s
    measure(f"service restart: {elapsed:.2f} s, max T->O gap {gap * 1000:.1f} ms, "
            f"rx {rx} packets (expected ~{elapsed / 0.01:.0f}), last rx {age * 1000:.1f} ms ago")
    # T->O kept flowing through the restart and is still flowing now
    assert gap < 0.04, "T->O interrupted (gap >= connection timeout)"
    assert age < 0.04, "T->O stopped"
    assert rx >= 0.9 * elapsed / 0.01, "T->O packets missing during the restart"
    st = panel_status()
    assert st["timeout_count"] == before["timeout_count"]
    assert st["conn_state_label"] == "run" and st["io_conn_count"] == 1
    assert st["forward_open_count"] == before["forward_open_count"]
    # the new service instance drives the T->O data and reports the kept coil
    m = Modbus()
    try:
        r = m.client.read_coils(10, count=1, device_id=1)
        assert not r.isError() and r.bits[0] is True, "coil 10 not kept across restart"
        m.write_coil(10, False)
        owner.wait_input(lambda d: not d[1] & 0x04, 0.1)
        m.write_coil(10, True)
        owner.wait_input(lambda d: d[1] & 0x04, 0.1)
        m.write_coil(10, False)
        owner.wait_input(lambda d: not d[1] & 0x04, 0.1)
    finally:
        m.close()


@pytest.mark.host_control
def test_adapter_restart_alone_service_recovers(scanners, measure):
    """I2: restarting only the adapter container (as its restart policy would after a
    crash) gives it a new netns and /dev/shm; the service must follow it."""
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not available on this host")
    cid = subprocess.run(["docker", "compose", "-f", COMPOSE_FILE, "ps", "-q", "adapter"],
                         check=True, capture_output=True, text=True, timeout=30).stdout.strip()
    assert cid
    t0 = time.monotonic()
    # docker restart (not compose): compose's depends_on restart does not apply, so
    # this exercises the service watchdog
    subprocess.run(["docker", "restart", cid], check=True, capture_output=True, timeout=60)
    wait_until(lambda: (s := _try_status()) and s["adapter_alive"], 20.0, 0.2,
               "panel reachable with adapter_alive after adapter restart")
    elapsed = time.monotonic() - t0
    measure(f"adapter restart alone -> service back with adapter_alive: {elapsed:.1f} s")
    m = Modbus()
    try:
        m.clear_coils()
        conn = scanners().forward_open("owner")
        conn.set_run(True)
        conn.wait_input(lambda d: len(d) == 10, 1.0)
        m.write_coil(10, True)
        conn.wait_input(lambda d: d[1] & 0x04, 0.1)
        conn.set_output(OUT_BIT0)
        wait_until(lambda: m.di()[0], 0.5, what="DI 0 after adapter restart")
        m.clear_coils()
    finally:
        m.close()


def _try_status():
    try:
        return panel_status()
    except OSError:
        return None


def test_rpi10_60s_no_timeout(owner, modbus, measure):
    """NFR-01: 60 s at RPI 10 ms without a single timeout."""
    before = panel_status()
    owner.io.reset_stats()
    n0 = owner.io.rx_count
    t_end = time.monotonic() + 60
    i = 0
    while time.monotonic() < t_end:
        owner.set_output(bytes([i & 0xFF]) + bytes(7))
        i += 1
        time.sleep(0.05)
    st = panel_status()
    rx = owner.io.rx_count - n0
    measure(f"60 s RPI 10 ms: rx {rx} packets, max T->O gap {owner.io.max_rx_gap_s * 1000:.1f} ms, "
            f"max O->T gap {owner.io.max_tx_gap_s * 1000:.1f} ms, "
            f"timeout_count {before['timeout_count']} -> {st['timeout_count']}")
    assert st["timeout_count"] == before["timeout_count"]
    assert st["conn_state_label"] == "run"
    assert st["forward_open_count"] == before["forward_open_count"]
    assert rx >= 5400  # ~6000 expected
