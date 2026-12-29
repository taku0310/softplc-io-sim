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


# --- registers: bit n of byte b is register b//2, bit (b%2)*8+n -----------------
# The sample IO list fixes byte 0 bit 4 to 1, so read_in()[0] always has 0x10.

async def read_regs(client, fc, address, count):
    call = client.read_holding_registers if fc == 3 else client.read_input_registers
    return await call(address, count=count, device_id=1)


async def test_fc16_byte_order(env, client):
    _, shm, _ = env
    r = await client.write_registers(0, [0x0100], device_id=1)
    assert not r.isError()
    assert shm.read_in()[0:2] == b"\x10\x01"


async def test_fc16_all_zero_keeps_fixed(env, client):
    _, shm, _ = env
    r = await client.write_registers(0, [0] * 5, device_id=1)
    assert not r.isError()
    assert shm.read_in() == b"\x10" + b"\0" * 9


async def test_fc16_last_register(env, client):
    _, shm, _ = env
    r = await client.write_registers(4, [0x8001], device_id=1)
    assert not r.isError()
    assert shm.read_in()[8:10] == b"\x01\x80"


async def test_fc4_mirrors_outputs(env, client):
    writer, _, state = env
    writer.write_out(b"\x81\x02" + b"\0" * 5 + b"\x80")
    state.poll_outputs()
    r = await read_regs(client, 4, 0, 4)
    assert not r.isError()
    assert r.registers == [0x0281, 0, 0, 0x8000]


async def test_fc4_zero_when_outputs_invalid(env, client):
    writer, _, state = env
    writer.write_out(b"\xff" * 8)
    state.poll_outputs()
    state.set_outputs_valid(False)
    r = await read_regs(client, 4, 0, 4)
    assert not r.isError()
    assert r.registers == [0, 0, 0, 0]


async def test_fc3_shares_coils(env, client):
    await client.write_coil(10, True, device_id=1)
    r = await read_regs(client, 3, 0, 5)
    assert not r.isError()
    assert r.registers == [0x0400, 0, 0, 0, 0]


async def test_register_range(env, client):
    _, shm, _ = env
    before = shm.read_in()
    for r in (await client.write_registers(4, [0xFFFF, 0xFFFF], device_id=1),
              await read_regs(client, 3, 5, 1),
              await read_regs(client, 3, 4, 2),
              await read_regs(client, 4, 3, 2)):
        assert r.isError() and r.exception_code == 2
    assert shm.read_in() == before  # nothing was written, not even the valid register


async def test_fc16_is_one_shm_write(env, client, monkeypatch):
    _, shm, _ = env
    writes = []
    real = shm.write_in
    monkeypatch.setattr(shm, "write_in", lambda d: (writes.append(d), real(d)))
    r = await client.write_registers(0, [1, 2, 3, 4, 5], device_id=1)
    assert not r.isError()
    assert writes == [b"\x11\0\x02\0\x03\0\x04\0\x05\0"]


async def test_unsupported_register_functions(env, client):
    _, shm, _ = env
    before = shm.read_in()
    for r in (await client.write_register(0, 1, device_id=1),
              await client.mask_write_register(address=0, and_mask=0, or_mask=1, device_id=1),
              await client.readwrite_registers(read_address=0, read_count=1, write_address=0,
                                               values=[1], device_id=1)):
        assert r.isError() and r.exception_code == 1
    assert shm.read_in() == before


async def test_override_beats_register(env, client):
    _, shm, state = env
    state.set_override(0, True, True)
    r = await client.write_registers(0, [0], device_id=1)
    assert not r.isError()
    assert shm.read_in()[0] == 0x11


async def test_odd_size_area(tmp_path):
    from vrio_service.iostate import IoState
    from vrio_service.shm import SharedIo, create_for_test

    csv = tmp_path / "empty.csv"
    csv.write_text("name,direction,area,address,byte,bit,desc,fixed\n")
    path = str(tmp_path / "vrio-odd")
    writer = create_for_test(path, in_size=3, out_size=8)
    shm = SharedIo.open(path, timeout_s=1.0)
    server = build_server(IoState(shm, csv), "127.0.0.1", 0)
    await server.serve_forever(background=True)
    c = AsyncModbusTcpClient("127.0.0.1", port=server.transport.sockets[0].getsockname()[1])
    try:
        await c.connect()
        r = await c.write_registers(0, [0xFFFF, 0xFFFF], device_id=1)
        assert not r.isError()
        assert shm.read_in() == b"\xff\xff\xff"
        r = await read_regs(c, 3, 0, 2)
        assert r.registers == [0xFFFF, 0x00FF]
    finally:
        c.close()
        await server.shutdown()
        shm.close()
        writer.close()


# --- input_writes: the adapter drops the PLC when accepted Modbus writes stop -


async def test_modbus_write_counted(env, client):
    _, shm, _ = env
    assert shm.input_writes() == 0
    await client.write_coil(8, True, device_id=1)
    assert shm.input_writes() == 1
    await client.write_coils(0, [False] * 8, device_id=1)
    assert shm.input_writes() == 2
    await client.write_registers(0, [0] * 5, device_id=1)
    await client.write_registers(0, [0] * 5, device_id=1)  # same values count too
    assert shm.input_writes() == 4


async def test_rejected_write_not_counted(env, client):
    _, shm, _ = env
    assert (await client.write_coil(80, True, device_id=1)).isError()
    assert (await client.write_registers(5, [0], device_id=1)).isError()
    assert (await client.write_register(0, 1, device_id=1)).isError()
    assert shm.input_writes() == 0


async def test_panel_write_not_counted(env, client):
    _, shm, state = env
    state.set_override(8, True, True)
    state.set_modbus_input(9, True)
    assert shm.input_writes() == 0


# --- writer_disconnects: the adapter drops the PLC at once when a writer hangs up -


async def second_client(client):
    c = AsyncModbusTcpClient("127.0.0.1", port=client.comm_params.port)
    await c.connect()
    assert c.connected
    return c


async def write_for(c, seconds):
    """Write all inputs every 20 ms, like a running simulator."""
    end = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < end:
        assert not (await c.write_registers(0, [0] * 5, device_id=1)).isError()
        await asyncio.sleep(0.02)


async def test_writer_disconnect_counted_once(env, client):
    _, shm, _ = env
    c = await second_client(client)
    await write_for(c, 0.2)
    assert shm.writer_disconnects() == 0
    c.close()
    assert await wait_for(lambda: shm.writer_disconnects() == 1)


async def test_disconnect_without_accepted_write_not_counted(env, client):
    _, shm, _ = env
    c = await second_client(client)
    await c.read_input_registers(0, count=4, device_id=1)
    assert (await c.write_registers(5, [0], device_id=1)).isError()
    c.close()
    await asyncio.sleep(0.1)
    assert shm.writer_disconnects() == 0


async def test_client_that_connects_for_each_write_not_counted(env, client):
    _, shm, _ = env
    for _ in range(3):
        c = await second_client(client)
        await c.write_registers(0, [0] * 5, device_id=1)
        await c.write_coil(3, True, device_id=1)
        c.close()
    await asyncio.sleep(0.1)
    assert shm.input_writes() == 6
    assert shm.writer_disconnects() == 0


async def test_old_writer_disconnect_not_counted_while_another_writes(env, client):
    _, shm, _ = env
    old = await second_client(client)
    await write_for(old, 0.2)
    await write_for(client, 0.2)
    old.close()
    await write_for(client, 0.1)
    assert shm.writer_disconnects() == 0
    client.close()
    assert await wait_for(lambda: shm.writer_disconnects() == 1)


async def test_single_write_of_another_client_does_not_hide_a_disconnect(env, client):
    _, shm, _ = env
    c = await second_client(client)
    await write_for(c, 0.2)
    await client.write_coil(3, True, device_id=1)
    c.close()
    assert await wait_for(lambda: shm.writer_disconnects() == 1)


async def test_own_shutdown_not_counted(env):
    """A service restart shorter than the timeout keeps the PLC connected."""
    _, shm, state = env
    server = build_server(state, "127.0.0.1", 0)
    await server.serve_forever(background=True)
    c = AsyncModbusTcpClient("127.0.0.1", port=server.transport.sockets[0].getsockname()[1])
    await c.connect()
    await write_for(c, 0.2)
    await server.shutdown()
    await asyncio.sleep(0.1)
    c.close()
    assert shm.writer_disconnects() == 0


async def test_write_handled_after_the_disconnect_is_followed_by_another_count(env, client):
    """pymodbus handles a request some loop turns after its arrival. The adapter must not take
    such a write for the first one of the next simulator."""
    _, shm, state = env
    reader, writer = await asyncio.open_connection("127.0.0.1", client.comm_params.port)
    frame = bytes.fromhex("0001 0000 0006 01 05 0003 ff00")
    for _ in range(8):
        writer.write(frame)
        await reader.readexactly(12)
        await asyncio.sleep(0.02)
    events = []
    count_write, count_disconnect = state.count_modbus_write, state.count_writer_disconnect
    state.count_modbus_write = lambda: (events.append("write"), count_write())
    state.count_writer_disconnect = lambda: (events.append("disconnect"), count_disconnect())
    writer.write(frame)
    writer.close()
    assert await wait_for(lambda: "write" in events and "disconnect" in events)
    await asyncio.sleep(0.05)
    assert events[-1] == "disconnect", events
