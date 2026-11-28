import asyncio

import pytest
from pymodbus.client import AsyncModbusTcpClient

from vrio_service.modbus import build_server


async def wait_for(pred, timeout=1.0):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(0.005)
    return pred()


@pytest.fixture
async def client(env):
    _, _, state = env
    server = build_server(state, "127.0.0.1", 0)
    await server.serve_forever(background=True)
    port = server.transport.sockets[0].getsockname()[1]
    c = AsyncModbusTcpClient("127.0.0.1", port=port)
    await c.connect()
    assert c.connected
    yield c
    c.close()
    await server.shutdown()


async def test_modbus_coil_write_reaches_shm(env, client):
    _, shm, _ = env
    r = await client.write_coil(10, True, device_id=1)
    assert not r.isError()
    assert await wait_for(lambda: shm.read_in()[1] & 0x04)
    r = await client.read_coils(10, count=1, device_id=1)
    assert r.bits[0] is True


async def test_other_unit_ids_work(env, client):
    _, shm, _ = env
    r = await client.write_coil(11, True, device_id=17)
    assert not r.isError()
    assert shm.read_in()[1] & 0x08


async def test_discrete_inputs_mirror_out(env, client):
    writer, _, state = env
    writer.write_out(b"\x81" + b"\0" * 7)
    for _ in range(10):
        state.poll_outputs()
        await asyncio.sleep(0.005)
    r = await client.read_discrete_inputs(0, count=64, device_id=1)
    assert not r.isError()
    assert r.bits[0] and r.bits[7] and not r.bits[1]


async def test_out_of_range_coil_write_is_illegal_address(env, client):
    r = await client.write_coil(80, True, device_id=1)
    assert r.isError() and r.exception_code == 2
    r = await client.read_coils(79, count=2, device_id=1)
    assert r.isError() and r.exception_code == 2
    r = await client.read_discrete_inputs(64, count=1, device_id=1)
    assert r.isError() and r.exception_code == 2
    r = await client.write_coil(79, True, device_id=1)
    assert not r.isError()
    r = await client.read_discrete_inputs(63, count=1, device_id=1)
    assert not r.isError()


async def test_discrete_inputs_are_read_only(env, client):
    writer, shm, state = env
    await client.write_coil(0, True, device_id=1)
    r = await client.read_discrete_inputs(0, count=8, device_id=1)
    assert not any(r.bits[:8])
    assert shm.read_in()[0] & 1  # coil went to input image, not to DI


async def test_main_runs_server_and_heartbeat(tmp_path, monkeypatch):
    import socket
    from pathlib import Path

    from vrio_service import __main__ as m
    from vrio_service.shm import SharedIo, create_for_test

    shm_dir = tmp_path
    writer = create_for_test(str(shm_dir / "vrio-x"), in_size=10, out_size=8)
    conf = tmp_path / "adapter.conf"
    conf.write_text("# c\nin_size=10\nout_size=8\nshm_name=/vrio-x\n")
    real_open = SharedIo.open
    monkeypatch.setattr(SharedIo, "open", classmethod(lambda cls, p, timeout_s=10.0: real_open(str(shm_dir / Path(p).name), timeout_s)))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    csv = Path(__file__).parents[2] / "generated/eic202-line1/modbus_map.csv"
    task = asyncio.create_task(m.main(["--conf", str(conf), "--csv", str(csv),
                                       "--modbus-host", "127.0.0.1", "--modbus-port", str(port)]))
    c = AsyncModbusTcpClient("127.0.0.1", port=port)
    for _ in range(100):
        await asyncio.sleep(0.02)
        await c.connect()
        if c.connected:
            break
    assert c.connected
    writer.write_out(b"\x02" + b"\0" * 7)
    r = None
    for _ in range(50):
        r = await c.read_discrete_inputs(0, count=8, device_id=1)
        if r.bits[1]:
            break
        await asyncio.sleep(0.01)
    assert r.bits[1]
    hb = writer._u32(176)
    await asyncio.sleep(0.25)
    assert writer._u32(176) > hb
    c.close()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    writer.close()


async def test_poll_loop_survives_stuck_out_seq(env, client, caplog):
    import struct

    from vrio_service import __main__ as m
    from vrio_service import shm as shm_mod

    writer, _, state = env
    task = asyncio.create_task(m.poll_loop(state))
    struct.pack_into("<I", writer.m, shm_mod.OFF_OUT_SEQ, 5)  # adapter killed mid-write
    await asyncio.sleep(0.5)
    assert not task.done()
    r = await client.read_discrete_inputs(0, count=8, device_id=1)  # server still serves
    assert not r.isError()
    writer.write_out(b"\x01" + b"\0" * 7)  # seq rounds to even again
    assert await wait_for(lambda: state.output_bits()[0], timeout=1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_fc15_writes_shared_memory_once(env, client, monkeypatch):
    _, shm, _ = env
    writes = []
    real = shm.write_in
    monkeypatch.setattr(shm, "write_in", lambda d: (writes.append(d), real(d)))
    r = await client.write_coils(8, [True, True, False, True], device_id=1)
    assert not r.isError()
    assert len(writes) == 1
    assert shm.read_in()[1] & 0x0F == 0x0B
    r = await client.read_coils(8, count=4, device_id=1)
    assert r.bits[:4] == [True, True, False, True]
