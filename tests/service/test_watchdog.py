import asyncio
import logging
import socket
import struct
from pathlib import Path

import pytest

from vrio_service import __main__ as m
from vrio_service import shm as shm_mod
from vrio_service.shm import SharedIo, create_for_test
from vrio_service.watchdog import AdapterLost, Watchdog

CSV = Path(__file__).parents[2] / "generated" / "eic202-line1" / "modbus_map.csv"


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_not_armed_before_first_heartbeat_change(env):
    """A slow-starting adapter (no heartbeat yet) does not trip the watchdog."""
    writer, shm, state = env
    clock = Clock()
    wd = Watchdog(shm, state, timeout_s=3.0, clock=clock)
    writer.write_out(b"\x01" + bytes(7))
    state.poll_outputs()
    for _ in range(100):
        clock.t += 1.0
        wd.check()
    assert state.output_bits()[0]


def test_stale_outputs_off_then_exit(env):
    writer, shm, state = env
    clock = Clock()
    wd = Watchdog(shm, state, timeout_s=3.0, clock=clock)
    writer.write_out(b"\x01" + bytes(7))
    state.poll_outputs()
    writer.bump_adapter_heartbeat()
    wd.check()  # armed
    clock.t += 0.9
    wd.check()
    assert state.output_bits()[0]
    clock.t += 0.2  # 1.1 s without a heartbeat: stale
    wd.check()
    assert not any(state.output_bits())
    writer.bump_adapter_heartbeat()  # adapter back before the timeout
    wd.check()
    assert state.output_bits()[0]
    clock.t += 2.9
    wd.check()
    assert not any(state.output_bits())
    clock.t += 0.2  # 3.1 s
    with pytest.raises(AdapterLost):
        wd.check()


def test_heartbeat_read_does_not_need_status_seqlock(env):
    writer, shm, state = env
    struct.pack_into("<I", writer.m, shm_mod.OFF_STATUS_SEQ, 7)  # stuck odd
    clock = Clock()
    wd = Watchdog(shm, state, timeout_s=3.0, clock=clock)
    writer.bump_adapter_heartbeat()
    wd.check()
    clock.t += 3.5
    with pytest.raises(AdapterLost):
        wd.check()


def test_service_exits_nonzero_when_adapter_heartbeat_stops(tmp_path, monkeypatch):
    writer = create_for_test(str(tmp_path / "vrio-x"), in_size=10, out_size=8)
    conf = tmp_path / "adapter.conf"
    conf.write_text("in_size=10\nout_size=8\nshm_name=/vrio-x\n")
    real_open = SharedIo.open
    monkeypatch.setattr(SharedIo, "open", classmethod(
        lambda cls, p, timeout_s=10.0: real_open(str(tmp_path / Path(p).name), timeout_s)))
    ports = []
    for _ in range(2):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            ports.append(s.getsockname()[1])

    async def beat_then_stop():
        for _ in range(5):
            writer.bump_adapter_heartbeat()
            await asyncio.sleep(0.05)

    argv = ["--conf", str(conf), "--csv", str(CSV), "--modbus-host", "127.0.0.1",
            "--modbus-port", str(ports[0]), "--panel-host", "127.0.0.1",
            "--panel-port", str(ports[1]), "--adapter-timeout", "0.5"]
    real_main = m.main

    async def main_with_beats(a):
        beat = asyncio.ensure_future(beat_then_stop())
        try:
            await real_main(a)
        finally:
            beat.cancel()
    monkeypatch.setattr(m, "main", main_with_beats)
    assert m.run(argv) == m.EXIT_ADAPTER_LOST
    writer.close()


async def test_poll_loop_warning_rate_limited(env, caplog):
    _, _, state = env
    clock = Clock()
    caplog.set_level(logging.INFO, logger="vrio_service")
    real_poll = state.poll_outputs
    failing = True

    def poll():
        if failing:
            raise RuntimeError("stuck")
        return real_poll()
    state.poll_outputs = poll

    task = asyncio.create_task(m.poll_loop(state, clock=clock))
    try:
        # ~200 failed polls spread over 10 s: first warning + one every 5 s
        for _ in range(200):
            clock.t += 0.05
            await asyncio.sleep(m.POLL_S * 1.2)
        warns = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert 2 <= len(warns) <= 3
        failing = False
        await asyncio.sleep(m.POLL_S * 3)
        assert any("recovered" in r.getMessage() for r in caplog.records)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
