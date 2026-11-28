"""Modbus TCP server exposing IoState: PLC inputs = coils, PLC outputs = discrete inputs.

Address = byte*8 + bit, one Modbus bit per IO bit. Any unit id is accepted.
Requests outside the areas get IllegalAddress; registers are not supported.

pymodbus' generic datastores (SimData/ModbusSequentialDataBlock) copy their
values, so they cannot front live shared-memory state. The request handlers
only need three methods of the server's ``context`` (async_getValues,
async_setValues, device_ids), so we plug in our own.
"""
from __future__ import annotations

from collections.abc import Sequence

from pymodbus.constants import ExcCodes
from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice

from .iostate import IoState

COIL_FCS = (1, 5, 15)
DI_FCS = (2,)


class IoContext:
    def __init__(self, state: IoState):
        self._state = state

    def device_ids(self) -> list[int]:
        return [0]

    async def async_getValues(self, device_id: int, func_code: int, address: int, count: int = 1):
        if func_code in COIL_FCS:
            bits = self._state.modbus_input_bits()
        elif func_code in DI_FCS:
            bits = self._state.output_bits()
        else:
            return ExcCodes.ILLEGAL_FUNCTION
        if address < 0 or count < 1 or address + count > len(bits):
            return ExcCodes.ILLEGAL_ADDRESS
        return bits[address:address + count]

    async def async_setValues(self, device_id: int, func_code: int, address: int,
                              values: Sequence[bool] | Sequence[int]):
        if func_code not in (5, 15):
            return ExcCodes.ILLEGAL_FUNCTION
        if address < 0 or address + len(values) > len(self._state.modbus_input_bits()):
            return ExcCodes.ILLEGAL_ADDRESS  # checked up front: no partial writes
        for i, v in enumerate(values):
            self._state.set_modbus_input(address + i, bool(v))
        return None


def build_server(state: IoState, host: str = "0.0.0.0", port: int = 502) -> ModbusTcpServer:
    placeholder = SimDevice(0, simdata=[SimData(0, count=1, values=0, datatype=DataType.REGISTERS)])
    server = ModbusTcpServer(placeholder, address=(host, port))
    # Relies on pymodbus 3.16.x internals: requesthandler.handle_request calls
    # server.context.device_ids() / pdu.datastore_update(server.context, ...),
    # which use async_getValues/async_setValues. Hence the ~=3.16.2 pin.
    if not hasattr(server, "context"):
        raise RuntimeError("unsupported pymodbus: ModbusTcpServer has no 'context' attribute")
    server.context = IoContext(state)
    return server


async def run_modbus(state: IoState, host: str = "0.0.0.0", port: int = 502) -> None:
    server = build_server(state, host, port)
    try:
        await server.serve_forever()
    finally:
        await server.shutdown()
