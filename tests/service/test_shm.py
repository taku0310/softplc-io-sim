import mmap
import struct
import threading
import time

import pytest

from vrio_service import shm
from vrio_service.shm import SharedIo, create_for_test


@pytest.fixture
def pair(tmp_path):
    path = str(tmp_path / "vrio-test")
    w = create_for_test(path, in_size=10, out_size=8)
    s = SharedIo.open(path, timeout_s=1.0)
    yield w, s
    s.close()
    w.close()


def test_roundtrip_out_in_status(pair):
    w, s = pair
    w.write_out(bytes(range(1, 9)))
    assert s.read_out() == bytes(range(1, 9))
    s.write_in(bytes(range(10, 20)))
    assert s.read_in() == bytes(range(10, 20))
    w.write_status(conn_state=shm.CONN_RUN, io_conn_count=2, forward_open_count=3,
                   timeout_count=4, last_rx_ms=2**40 + 5)
    w.bump_adapter_heartbeat()
    w.bump_adapter_heartbeat()
    st = s.read_status()
    assert (st.conn_state, st.io_conn_count, st.forward_open_count,
            st.timeout_count, st.last_rx_ms, st.adapter_heartbeat) == (1, 2, 3, 4, 2**40 + 5, 2)
    s.bump_service_heartbeat()
    s.bump_service_heartbeat()
    raw = open(w.path, "rb").read()
    assert struct.unpack_from("<I", raw, 176)[0] == 2


def test_open_waits_for_magic(tmp_path):
    path = tmp_path / "vrio-empty"
    path.write_bytes(bytes(256))
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        SharedIo.open(str(path), timeout_s=0.3)
    assert time.monotonic() - t0 >= 0.25


def test_write_in_wrong_length_raises(pair):
    _, s = pair
    with pytest.raises(ValueError):
        s.write_in(b"\x00" * 9)


def test_reader_retries_while_seq_odd(pair):
    w, s = pair
    w.write_out(b"\x01" * 8)
    f = open(w.path, "r+b")
    m = mmap.mmap(f.fileno(), 256)
    struct.pack_into("<I", m, 12, 3)  # odd: write in progress
    result = []
    th = threading.Thread(target=lambda: result.append(s.read_out()))
    th.start()
    time.sleep(0.1)
    assert th.is_alive()
    m[16:24] = b"\x07" * 8
    struct.pack_into("<I", m, 12, 4)
    th.join(2)
    assert result == [b"\x07" * 8]
    m.close()
    f.close()


def test_reader_gives_up_if_seq_stuck_odd(pair):
    w, s = pair
    f = open(w.path, "r+b")
    m = mmap.mmap(f.fileno(), 256)
    struct.pack_into("<I", m, 12, 1)
    with pytest.raises(RuntimeError):
        s.read_out()
    m.close()
    f.close()


def test_layout_offsets(pair):
    w, s = pair
    s.write_in(bytes(range(100, 110)))
    w.write_out(b"\xaa" * 8)
    raw = open(w.path, "rb").read()
    assert len(raw) == 256
    assert struct.unpack_from("<I", raw, 0)[0] == 0x4F495256
    assert struct.unpack_from("<HHH", raw, 4) == (1, 10, 8)
    assert struct.unpack_from("<I", raw, 12)[0] == 2
    assert raw[16:24] == b"\xaa" * 8
    assert struct.unpack_from("<I", raw, 80)[0] == 2  # in_seq
    assert raw[84:94] == bytes(range(100, 110))


def test_write_in_recovers_from_odd_seq(pair):
    w, s = pair
    struct.pack_into("<I", s.m, shm.OFF_IN_SEQ, 7)  # service killed mid-write
    s.write_in(bytes(range(1, 11)))
    assert struct.unpack_from("<I", s.m, shm.OFF_IN_SEQ)[0] % 2 == 0
    assert s.read_in() == bytes(range(1, 11))
    s.write_in(bytes(range(11, 21)))
    assert s.read_in() == bytes(range(11, 21))


def test_writer_disconnects_offset(tmp_path):
    path = str(tmp_path / "vrio-disc")
    writer = create_for_test(path)
    shm = SharedIo.open(path, 1.0)
    shm.count_writer_disconnect()
    assert bytes(writer.m[184:188]) == b"\x01\x00\x00\x00"
    assert shm.writer_disconnects() == 1
    shm.close()
    writer.close()


def test_input_writes_offset_and_wrap(tmp_path):
    path = str(tmp_path / "vrio-count")
    writer = create_for_test(path)
    shm = SharedIo.open(path, 1.0)
    shm.count_input_write()
    assert bytes(writer.m[180:184]) == b"\x01\x00\x00\x00"
    writer.m[180:184] = b"\xff\xff\xff\xff"
    shm.count_input_write()
    assert shm.input_writes() == 0
    shm.close()
    writer.close()
