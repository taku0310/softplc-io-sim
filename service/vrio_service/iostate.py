"""IO state: decides the input image written to shared memory.

Input precedence (in ``_compose_inputs``, the single place): fixed -> override -> Modbus value.
"""
from __future__ import annotations

import csv
from pathlib import Path

from .shm import SharedIo


def _read_fixed(signals_csv: Path, nbits: int) -> dict[int, bool]:
    with open(signals_csv, newline="", encoding="utf-8") as f:
        lines = [ln for ln in f if not ln.startswith("#")]
    fixed: dict[int, bool] = {}
    for row in csv.DictReader(lines):
        if row["direction"] != "input" or row["fixed"] not in ("0", "1"):
            continue
        addr = int(row["address"])
        if not 0 <= addr < nbits:
            raise ValueError(f"{row['name']}: address {addr} outside input area ({nbits} bits)")
        fixed[addr] = row["fixed"] == "1"
    return fixed


def _read_signals(signals_csv: Path) -> dict[tuple[str, int], tuple[str, str]]:
    with open(signals_csv, newline="", encoding="utf-8") as f:
        lines = [ln for ln in f if not ln.startswith("#")]
    return {(r["direction"], int(r["address"])): (r["name"], r["desc"])
            for r in csv.DictReader(lines)}


def _unpack(data: bytes) -> list[bool]:
    return [bool(data[i >> 3] >> (i & 7) & 1) for i in range(len(data) * 8)]


class IoState:
    def __init__(self, shm: SharedIo, signals_csv: Path):
        self._shm = shm
        self._n_in = shm.in_size * 8
        self._n_out = shm.out_size * 8
        self._fixed = _read_fixed(Path(signals_csv), self._n_in)
        self._signals = _read_signals(Path(signals_csv))
        # Seed from what the adapter is sending now, so a service restart keeps the
        # PLC inputs at their last values (Review Focus 3). Overrides start empty.
        try:
            self._modbus = _unpack(shm.read_in())[:self._n_in]
        except RuntimeError:
            self._modbus = [False] * self._n_in
        self._overrides: dict[int, bool] = {}
        self._outputs_valid = True  # False while the adapter heartbeat is stale
        try:
            self._out = _unpack(shm.read_out())
        except RuntimeError:  # adapter mid-write/dead: start with outputs off
            self._out = [False] * self._n_out
        self._compose_inputs()  # apply fixed bits right away

    def _check(self, addr: int) -> None:
        if not 0 <= addr < self._n_in:
            raise IndexError(f"input address {addr} out of range 0..{self._n_in - 1}")

    def _compose_inputs(self) -> None:
        buf = bytearray(self._shm.in_size)
        for i in range(self._n_in):
            v = self._modbus[i]
            if i in self._overrides:
                v = self._overrides[i]
            if i in self._fixed:
                v = self._fixed[i]
            if v:
                buf[i >> 3] |= 1 << (i & 7)
        self._shm.write_in(bytes(buf))

    def set_modbus_input(self, addr: int, value: bool) -> None:
        self._check(addr)
        self._modbus[addr] = bool(value)
        self._compose_inputs()

    def set_modbus_inputs(self, addr: int, values) -> None:
        """Set consecutive bits from addr, then write shared memory once (Modbus FC15)."""
        values = [bool(v) for v in values]
        if values:
            self._check(addr)
            self._check(addr + len(values) - 1)
        self._modbus[addr:addr + len(values)] = values
        self._compose_inputs()

    def count_modbus_write(self) -> None:
        """An accepted Modbus write, also one that changed no value."""
        self._shm.count_input_write()

    def modbus_writes(self) -> int:
        return self._shm.input_writes()

    def count_writer_disconnect(self) -> None:
        self._shm.count_writer_disconnect()

    def set_override(self, addr: int, enabled: bool, value: bool = False) -> None:
        self._check(addr)
        if enabled:
            self._overrides[addr] = bool(value)
        else:
            self._overrides.pop(addr, None)
        self._compose_inputs()

    def signal(self, direction: str, addr: int) -> tuple[str, str] | None:
        """(name, desc) of the defined signal at this bit, or None. direction: input/output."""
        return self._signals.get((direction, addr))

    def is_fixed(self, addr: int) -> bool:
        return addr in self._fixed

    def input_bits(self) -> list[bool]:
        return _unpack(self._shm.read_in())

    def output_bits(self) -> list[bool]:
        """PLC outputs as last read; all OFF while the adapter is not alive."""
        if not self._outputs_valid:
            return [False] * self._n_out
        return list(self._out)

    def set_outputs_valid(self, valid: bool) -> None:
        self._outputs_valid = bool(valid)

    def modbus_input_bits(self) -> list[bool]:
        """Values as last written via Modbus (what a coil read returns)."""
        return list(self._modbus)

    def overrides(self) -> dict[int, bool]:
        return dict(self._overrides)

    def poll_outputs(self) -> bool:
        new = _unpack(self._shm.read_out())
        changed = new != self._out
        self._out = new
        return changed
