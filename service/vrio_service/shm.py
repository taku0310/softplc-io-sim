"""Python side of the shared-memory contract (see docs/shm-layout.md)."""
from __future__ import annotations

import mmap
import os
import struct
import time
from dataclasses import dataclass, fields

MAGIC = 0x4F495256
LAYOUT_VERSION = 1
SHM_SIZE = 256

CONN_NONE = 0
CONN_RUN = 1
CONN_IDLE = 2
CONN_TIMEOUT = 3

OFF_MAGIC = 0
OFF_VERSION = 4
OFF_IN_SIZE = 6
OFF_OUT_SIZE = 8
OFF_OUT_SEQ = 12
OFF_OUT = 16
OFF_IN_SEQ = 80
OFF_IN = 84
OFF_STATUS_SEQ = 148
OFF_STATUS = 152  # conn_state .. last_rx_ms (20 bytes)
OFF_ADAPTER_HB = 172
OFF_SERVICE_HB = 176
OFF_INPUT_WRITES = 180
OFF_WRITER_DISCONNECTS = 184
AREA_MAX = 64

_STATUS_FMT = "<BxHIIQ"  # conn_state, pad, io_conn_count, forward_open_count, timeout_count, last_rx_ms
_U32 = struct.Struct("<I")

READ_TRIES = 1000
FAST_TRIES = 10
RETRY_SLEEP_S = 0.0002  # worst case ~0.2 s before RuntimeError


@dataclass
class Status:
    conn_state: int = 0
    io_conn_count: int = 0
    forward_open_count: int = 0
    timeout_count: int = 0
    last_rx_ms: int = 0
    adapter_heartbeat: int = 0


class _Map:
    def __init__(self, path: str):
        self.path = path
        self._fd = os.open(path, os.O_RDWR)
        try:
            self.m = mmap.mmap(self._fd, SHM_SIZE)
        except Exception:
            os.close(self._fd)
            raise

    def close(self) -> None:
        if self.m is not None:
            self.m.close()
            os.close(self._fd)
            self.m = None

    def _u32(self, off: int) -> int:
        return _U32.unpack_from(self.m, off)[0]

    def _put_u32(self, off: int, v: int) -> None:
        _U32.pack_into(self.m, off, v & 0xFFFFFFFF)

    def _seq_read(self, seq_off: int, read):
        for i in range(READ_TRIES):
            s1 = self._u32(seq_off)
            if not s1 & 1:
                data = read()
                if self._u32(seq_off) == s1:
                    return data
            if i >= FAST_TRIES:
                time.sleep(RETRY_SLEEP_S)
        raise RuntimeError(f"seqlock read failed after {READ_TRIES} tries (seq offset {seq_off})")

    def _seq_write(self, seq_off: int, write) -> None:
        # Round up to even first: a writer killed mid-write leaves seq odd, which
        # would otherwise invert the parity forever and freeze every reader.
        s = (self._u32(seq_off) + 1) & ~1
        self._put_u32(seq_off, s + 1)  # odd
        write()
        self._put_u32(seq_off, s + 2)  # even


class SharedIo(_Map):
    """Service-side view. Writes in/service_heartbeat, reads everything else."""

    def __init__(self, path: str):
        super().__init__(path)
        self.in_size = struct.unpack_from("<H", self.m, OFF_IN_SIZE)[0]
        self.out_size = struct.unpack_from("<H", self.m, OFF_OUT_SIZE)[0]

    @classmethod
    def open(cls, path: str, timeout_s: float = 10.0) -> "SharedIo":
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                if os.path.getsize(path) >= SHM_SIZE:
                    obj = cls(path)
                    magic = _U32.unpack_from(obj.m, OFF_MAGIC)[0]
                    ver = struct.unpack_from("<H", obj.m, OFF_VERSION)[0]
                    if magic == MAGIC and ver == LAYOUT_VERSION:
                        return obj
                    obj.close()
            except FileNotFoundError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"shared memory {path} not ready after {timeout_s}s")
            time.sleep(0.1 if deadline - time.monotonic() > 0.1 else 0.01)

    def read_out(self) -> bytes:
        return self._seq_read(OFF_OUT_SEQ, lambda: bytes(self.m[OFF_OUT:OFF_OUT + self.out_size]))

    def read_in(self) -> bytes:
        return self._seq_read(OFF_IN_SEQ, lambda: bytes(self.m[OFF_IN:OFF_IN + self.in_size]))

    def write_in(self, data: bytes) -> None:
        if len(data) != self.in_size:
            raise ValueError(f"in data must be {self.in_size} bytes, got {len(data)}")
        self._seq_write(OFF_IN_SEQ, lambda: self.m.__setitem__(slice(OFF_IN, OFF_IN + self.in_size), data))

    def read_status(self) -> Status:
        vals = self._seq_read(OFF_STATUS_SEQ, lambda: struct.unpack_from(_STATUS_FMT, self.m, OFF_STATUS))
        return Status(*vals, adapter_heartbeat=self._u32(OFF_ADAPTER_HB))

    def adapter_heartbeat(self) -> int:
        """adapter_heartbeat alone (outside the status seqlock, never blocks)."""
        return self._u32(OFF_ADAPTER_HB)

    def bump_service_heartbeat(self) -> None:
        self._put_u32(OFF_SERVICE_HB, self._u32(OFF_SERVICE_HB) + 1)

    def count_input_write(self) -> None:
        """Tell the adapter that something wrote the PLC inputs. Call after write_in()."""
        self._put_u32(OFF_INPUT_WRITES, (self.input_writes() + 1) & 0xFFFFFFFF)

    def input_writes(self) -> int:
        return self._u32(OFF_INPUT_WRITES)

    def count_writer_disconnect(self) -> None:
        """Tell the adapter that the client that kept writing the PLC inputs is gone."""
        self._put_u32(OFF_WRITER_DISCONNECTS, (self.writer_disconnects() + 1) & 0xFFFFFFFF)

    def writer_disconnects(self) -> int:
        return self._u32(OFF_WRITER_DISCONNECTS)


class SharedIoWriter(_Map):
    """Test double playing the adapter (C) side."""

    def __init__(self, path: str, in_size: int, out_size: int):
        if not (0 < in_size <= AREA_MAX and 0 < out_size <= AREA_MAX):
            raise ValueError("sizes must be 1..64")
        with open(path, "wb") as f:
            f.truncate(SHM_SIZE)
        super().__init__(path)
        self.in_size = in_size
        self.out_size = out_size
        struct.pack_into("<HHH", self.m, OFF_VERSION, LAYOUT_VERSION, in_size, out_size)
        self._put_u32(OFF_MAGIC, MAGIC)  # magic last: marks "ready"

    def write_out(self, data: bytes) -> None:
        if len(data) != self.out_size:
            raise ValueError(f"out data must be {self.out_size} bytes, got {len(data)}")
        self._seq_write(OFF_OUT_SEQ, lambda: self.m.__setitem__(slice(OFF_OUT, OFF_OUT + self.out_size), data))

    def write_status(self, **kw) -> None:
        names = {f.name for f in fields(Status)}
        bad = set(kw) - names
        if bad:
            raise TypeError(f"unknown status fields: {sorted(bad)}")
        hb = kw.pop("adapter_heartbeat", None)
        cur = Status(*struct.unpack_from(_STATUS_FMT, self.m, OFF_STATUS))
        for k, v in kw.items():
            setattr(cur, k, v)

        def w():
            struct.pack_into(_STATUS_FMT, self.m, OFF_STATUS, cur.conn_state, cur.io_conn_count,
                             cur.forward_open_count, cur.timeout_count, cur.last_rx_ms)
        self._seq_write(OFF_STATUS_SEQ, w)
        if hb is not None:
            self._put_u32(OFF_ADAPTER_HB, hb)

    def bump_adapter_heartbeat(self) -> None:
        self._put_u32(OFF_ADAPTER_HB, self._u32(OFF_ADAPTER_HB) + 1)


def create_for_test(path: str, in_size: int = 10, out_size: int = 8) -> SharedIoWriter:
    return SharedIoWriter(path, in_size, out_size)
