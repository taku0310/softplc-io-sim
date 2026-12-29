"""Modbus TCP server exposing IoState, as bits and as registers.

Bits:      PLC inputs = coils (FC1/5/15), PLC outputs = discrete inputs (FC2).
           Address = byte*8 + bit.
Registers: PLC inputs = holding registers (FC3/16), PLC outputs = input registers (FC4).
           Two bytes per register, the lower-numbered byte in the low half: bit n of
           byte b is register b//2, bit (b%2)*8 + n.

Coils and holding registers are two views of the same values. Any unit id is
accepted. Requests outside the areas get IllegalAddress, other functions
(FC6/22/23 included) IllegalFunction. In an area with an odd number of bytes the
high half of the last register reads 0 and is ignored when written.

pymodbus' generic datastores (SimData/ModbusSequentialDataBlock) copy their
values, so they cannot front live shared-memory state. The request handlers
only need three methods of the server's ``context`` (async_getValues,
async_setValues, device_ids), so we plug in our own.
"""
from __future__ import annotations

from collections.abc import Sequence

from pymodbus.constants import ExcCodes
from pymodbus.server import ModbusTcpServer
from pymodbus.server.requesthandler import ServerRequestHandler
from pymodbus.simulator import DataType, SimData, SimDevice

from .iostate import IoState

COIL_FCS = (1, 5, 15)
DI_FCS = (2,)
READ_HOLDING_FC = 3
READ_INPUT_REGISTERS_FC = 4
WRITE_HOLDING_FC = 16
REGISTER_BITS = 16
STEADY_S = 0.1  # writes over at least this long: a client that keeps writing
RECENT_S = 1.0  # a client that wrote within this time is still writing


def bits_to_registers(bits: Sequence[bool]) -> list[int]:
    """Pack bits, 16 per register, the first bit lowest. A short last register is 0-filled."""
    return [
        sum(1 << i for i, on in enumerate(bits[start:start + REGISTER_BITS]) if on)
        for start in range(0, len(bits), REGISTER_BITS)
    ]


def registers_to_bits(regs: Sequence[int]) -> list[bool]:
    return [bool(r >> i & 1) for r in regs for i in range(REGISTER_BITS)]


class IoContext:
    def __init__(self, state: IoState):
        self._state = state

    def device_ids(self) -> list[int]:
        return [0]

    async def async_getValues(self, device_id: int, func_code: int, address: int, count: int = 1):
        if func_code in COIL_FCS:
            values = self._state.modbus_input_bits()
        elif func_code in DI_FCS:
            values = self._state.output_bits()
        elif func_code == READ_HOLDING_FC:
            values = bits_to_registers(self._state.modbus_input_bits())
        elif func_code == READ_INPUT_REGISTERS_FC:
            values = bits_to_registers(self._state.output_bits())
        else:
            return ExcCodes.ILLEGAL_FUNCTION
        if address < 0 or count < 1 or address + count > len(values):
            return ExcCodes.ILLEGAL_ADDRESS
        return values[address:address + count]

    async def async_setValues(self, device_id: int, func_code: int, address: int,
                              values: Sequence[bool] | Sequence[int]):
        if func_code not in (5, 15, WRITE_HOLDING_FC):
            return ExcCodes.ILLEGAL_FUNCTION
        n_bits = len(self._state.modbus_input_bits())
        if func_code == WRITE_HOLDING_FC:
            n_regs = (n_bits + REGISTER_BITS - 1) // REGISTER_BITS
            if address < 0 or address + len(values) > n_regs:
                return ExcCodes.ILLEGAL_ADDRESS
            address *= REGISTER_BITS
            values = registers_to_bits(values)[:n_bits - address]
        if address < 0 or address + len(values) > n_bits:
            return ExcCodes.ILLEGAL_ADDRESS  # checked up front: no partial writes
        self._state.set_modbus_inputs(address, values)  # one shared-memory write
        self._state.count_modbus_write()
        return None


class IoRequestHandler(ServerRequestHandler):
    """One client. Reports when the client that keeps writing the PLC inputs is gone.

    Not reported, because the PLC inputs are still being looked after:
    - a client whose writes lasted less than STEADY_S: a tool, or a client that connects
      anew for each write;
    - a client that leaves while another one keeps writing;
    - our own shutdown (a short service restart keeps the PLC connected).
    """

    def __init__(self, server: ModbusTcpServer, state: IoState):
        super().__init__(server, server.trace_packet, server.trace_pdu, server.trace_connect)
        self._state = state
        self._first_write: float | None = None
        self._last_write = 0.0
        self._reported = False

    def _steady(self) -> bool:
        return self._first_write is not None and self._last_write - self._first_write >= STEADY_S

    def _another_writes(self) -> bool:
        now = self.loop.time()
        return any(c is not self and c._steady() and now - c._last_write < RECENT_S
                   for c in self.server.active_connections.values())

    async def handle_request(self, pdu, addr=None) -> None:
        before = self._state.modbus_writes()
        await super().handle_request(pdu, addr)  # does not yield, so any new write is this client's
        if self._state.modbus_writes() == before:
            return
        self._last_write = self.loop.time()
        if self._first_write is None:
            self._first_write = self._last_write
        if self._reported:  # it arrived before the disconnect but was handled after it
            self._state.count_writer_disconnect()

    def callback_disconnected(self, exc: Exception | None) -> None:
        super().callback_disconnected(exc)
        if self._steady() and not self.server.is_closing and not self._another_writes():
            self._reported = True
            self._state.count_writer_disconnect()


def build_server(state: IoState, host: str = "0.0.0.0", port: int = 502) -> ModbusTcpServer:
    placeholder = SimDevice(0, simdata=[SimData(0, count=1, values=0, datatype=DataType.REGISTERS)])
    server = ModbusTcpServer(placeholder, address=(host, port))
    # Relies on pymodbus 3.16.x internals: requesthandler.handle_request calls
    # server.context.device_ids() / pdu.datastore_update(server.context, ...),
    # which use async_getValues/async_setValues. Hence the ~=3.16.2 pin.
    if not hasattr(server, "context"):
        raise RuntimeError("unsupported pymodbus: ModbusTcpServer has no 'context' attribute")
    server.context = IoContext(state)
    server.callback_new_connection = lambda: IoRequestHandler(server, state)
    return server


async def run_modbus(state: IoState, host: str = "0.0.0.0", port: int = 502) -> None:
    server = build_server(state, host, port)
    try:
        await server.serve_forever()
    finally:
        await server.shutdown()
