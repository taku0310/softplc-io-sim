"""EtherNet/IP and CIP encoding used by the test scanner (pure functions, no I/O).

All multi-byte fields are little endian unless noted (the ListIdentity socket
address is big endian, as on the wire).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

# Encapsulation commands
CMD_LIST_IDENTITY = 0x0063
CMD_REGISTER_SESSION = 0x0065
CMD_UNREGISTER_SESSION = 0x0066
CMD_SEND_RR_DATA = 0x006F

# CPF item types
ITEM_NULL = 0x0000
ITEM_LIST_IDENTITY = 0x000C
ITEM_CONNECTED_ADDRESS = 0x00A1
ITEM_CONNECTED_DATA = 0x00B1
ITEM_UNCONNECTED_DATA = 0x00B2
ITEM_SEQUENCED_ADDRESS = 0x8002
ITEM_SOCKADDR_T2O = 0x8001

SVC_FORWARD_OPEN = 0x54
SVC_FORWARD_CLOSE = 0x4E
CONNECTION_MANAGER_PATH = b"\x20\x06\x24\x01"

ENCAP_HEADER = struct.Struct("<HHII8sI")  # command, length, session, status, context, options

_TIMEOUT_MULT = {4: 0, 8: 1, 16: 2, 32: 3, 64: 4, 128: 5, 256: 6, 512: 7}


def encap(command: int, data: bytes = b"", session: int = 0, context: bytes = b"\x00" * 8) -> bytes:
    return ENCAP_HEADER.pack(command, len(data), session, 0, context, 0) + data


def parse_encap_header(buf: bytes) -> tuple[int, int, int, int]:
    """-> (command, length, session, status)"""
    cmd, length, session, status, _ctx, _opt = ENCAP_HEADER.unpack_from(buf, 0)
    return cmd, length, session, status


def register_session() -> bytes:
    return encap(CMD_REGISTER_SESSION, struct.pack("<HH", 1, 0))


def unregister_session(session: int) -> bytes:
    return encap(CMD_UNREGISTER_SESSION, b"", session)


def list_identity() -> bytes:
    return encap(CMD_LIST_IDENTITY)


def send_rr_data(session: int, cip_message: bytes, timeout_s: int = 0) -> bytes:
    data = struct.pack("<IHH", 0, timeout_s, 2)
    data += struct.pack("<HH", ITEM_NULL, 0)
    data += struct.pack("<HH", ITEM_UNCONNECTED_DATA, len(cip_message)) + cip_message
    return encap(CMD_SEND_RR_DATA, data, session)


def _cpf_items(buf: bytes, offset: int = 0) -> list[tuple[int, bytes]]:
    (count,) = struct.unpack_from("<H", buf, offset)
    off = offset + 2
    items = []
    for _ in range(count):
        typ, length = struct.unpack_from("<HH", buf, off)
        off += 4
        items.append((typ, bytes(buf[off:off + length])))
        off += length
    return items


def rr_items(data: bytes) -> list[tuple[int, bytes]]:
    """SendRRData payload (after the encapsulation header) -> CPF items."""
    return _cpf_items(data, 6)


def unwrap_rr_data(data: bytes) -> bytes:
    """SendRRData payload (after the encapsulation header) -> CIP message."""
    for typ, body in rr_items(data):
        if typ == ITEM_UNCONNECTED_DATA:
            return body
    raise ValueError("no unconnected data item")


def parse_sockaddr(item: bytes) -> tuple[str, int]:
    """Sockaddr Info item body (big endian sockaddr_in) -> (ip, port)."""
    _family, port, addr = struct.unpack_from(">hH4s", item, 0)
    return ".".join(str(b) for b in addr), port


def parse_list_identity(data: bytes) -> dict:
    """ListIdentity payload (after the encapsulation header) -> identity dict."""
    for typ, item in _cpf_items(data, 0):
        if typ != ITEM_LIST_IDENTITY:
            continue
        off = 2 + 16  # protocol version, socket address
        vendor, dtype, pcode, rmaj, rmin, _status, serial = struct.unpack_from("<HHHBBHI", item, off)
        off += 14
        name_len = item[off]
        name = item[off + 1:off + 1 + name_len].decode("ascii", "replace")
        return {"vendor_id": vendor, "device_type": dtype, "product_code": pcode,
                "rev_major": rmaj, "rev_minor": rmin, "product_name": name, "serial": serial}
    raise ValueError("no identity item")


@dataclass(frozen=True)
class ElectronicKey:
    vendor_id: int
    device_type: int
    product_code: int
    rev: tuple[int, int]
    compat: bool = False

    def segment(self) -> bytes:
        major = (self.rev[0] & 0x7F) | (0x80 if self.compat else 0)
        return struct.pack("<BBHHHBB", 0x34, 0x04, self.vendor_id, self.device_type,
                           self.product_code, major, self.rev[1])


def _logical(kind: int, value: int) -> bytes:
    """8- or 16-bit logical segment. kind: 0x20 class, 0x24 instance, 0x2C connection point."""
    if value <= 0xFF:
        return bytes([kind, value])
    return struct.pack("<BBH", kind | 1, 0, value)


def connection_path(key: ElectronicKey | None, config: int, o2t: int, t2o: int,
                    config_data: bytes = b"") -> bytes:
    """[electronic key, class Assembly, config instance, O->T point, T->O point, (config data)]."""
    path = key.segment() if key is not None else b""
    path += _logical(0x20, 0x04) + _logical(0x24, config) + _logical(0x2C, o2t) + _logical(0x2C, t2o)
    if config_data:
        if len(config_data) % 2:
            config_data += b"\x00"
        words = len(config_data) // 2
        if words > 0xFF:
            raise ValueError("config data too long for a simple data segment")
        path += bytes([0x80, words]) + config_data
    return path


def net_params(size: int, multicast: bool = False, priority: int = 2, variable: bool = False) -> int:
    """16-bit network connection parameters (Forward Open, not Large Forward Open).

    priority: 0 low, 1 high, 2 scheduled, 3 urgent. size includes the class 1
    sequence count and any run/idle header.
    """
    if not 0 <= size <= 0x1FF:
        raise ValueError("size out of range")
    ctype = 1 if multicast else 2
    return (ctype << 13) | (priority << 10) | (0x200 if variable else 0) | size


def timeout_multiplier_code(mult: int) -> int:
    try:
        return _TIMEOUT_MULT[mult]
    except KeyError:
        raise ValueError(f"timeout multiplier must be one of {sorted(_TIMEOUT_MULT)}") from None


def forward_open_request(*, t2o_conn_id: int, conn_serial: int, orig_vendor: int, orig_serial: int,
                         timeout_mult: int, o2t_rpi_us: int, o2t_params: int, t2o_rpi_us: int,
                         t2o_params: int, path: bytes, o2t_conn_id: int = 0,
                         transport: int = 0x01, tick: int = 0x0A, timeout_ticks: int = 0x0E) -> bytes:
    """Forward Open (0x54) to the Connection Manager. transport 0x01 = class 1, cyclic, client."""
    if len(path) % 2:
        raise ValueError("connection path must be word aligned")
    body = struct.pack("<BBIIHHIB3xIHIHBB", tick, timeout_ticks, o2t_conn_id, t2o_conn_id,
                       conn_serial, orig_vendor, orig_serial, timeout_multiplier_code(timeout_mult),
                       o2t_rpi_us, o2t_params, t2o_rpi_us, t2o_params, transport, len(path) // 2)
    return bytes([SVC_FORWARD_OPEN, len(CONNECTION_MANAGER_PATH) // 2]) + CONNECTION_MANAGER_PATH + body + path


def forward_close_request(*, conn_serial: int, orig_vendor: int, orig_serial: int, path: bytes,
                          tick: int = 0x0A, timeout_ticks: int = 0x0E) -> bytes:
    body = struct.pack("<BBHHIBx", tick, timeout_ticks, conn_serial, orig_vendor, orig_serial,
                       len(path) // 2)
    return bytes([SVC_FORWARD_CLOSE, len(CONNECTION_MANAGER_PATH) // 2]) + CONNECTION_MANAGER_PATH + body + path


@dataclass(frozen=True)
class CipReply:
    service: int
    general_status: int
    extended_status: tuple[int, ...]
    data: bytes


def parse_cip_reply(msg: bytes) -> CipReply:
    service, _reserved, status, ext_words = struct.unpack_from("<BBBB", msg, 0)
    ext = struct.unpack_from(f"<{ext_words}H", msg, 4) if ext_words else ()
    return CipReply(service, status, tuple(ext), bytes(msg[4 + 2 * ext_words:]))


@dataclass(frozen=True)
class ForwardOpenReply:
    general_status: int
    extended_status: tuple[int, ...]
    o2t_conn_id: int = 0
    t2o_conn_id: int = 0
    o2t_api_us: int = 0
    t2o_api_us: int = 0
    app_reply: bytes = b""


def parse_forward_open_reply(msg: bytes) -> ForwardOpenReply:
    r = parse_cip_reply(msg)
    if r.service != (SVC_FORWARD_OPEN | 0x80):
        raise ValueError(f"not a Forward Open reply: service 0x{r.service:02X}")
    if r.general_status != 0:
        return ForwardOpenReply(r.general_status, r.extended_status)
    o2t, t2o, _ser, _ven, _oser, o2t_api, t2o_api, app_words = struct.unpack_from("<IIHHIIIB", r.data, 0)
    app = r.data[26:26 + 2 * app_words]
    return ForwardOpenReply(0, (), o2t, t2o, o2t_api, t2o_api, app)


# ---- Class 1 (UDP) packets -------------------------------------------------

def class1_packet(conn_id: int, encap_seq: int, cip_seq: int, payload: bytes) -> bytes:
    """Sequenced address item + connected data item (16-bit CIP sequence count + payload)."""
    data = struct.pack("<H", cip_seq & 0xFFFF) + payload
    return (struct.pack("<HHHII", 2, ITEM_SEQUENCED_ADDRESS, 8, conn_id, encap_seq & 0xFFFFFFFF)
            + struct.pack("<HH", ITEM_CONNECTED_DATA, len(data)) + data)


def parse_class1(pkt: bytes) -> tuple[int, int, int, bytes] | None:
    """-> (conn_id, encap_seq, cip_seq, payload) or None if not a class 1 data packet."""
    try:
        items = _cpf_items(pkt, 0)
    except struct.error:
        return None
    conn_id = encap_seq = None
    data = None
    for typ, body in items:
        if typ == ITEM_SEQUENCED_ADDRESS and len(body) == 8:
            conn_id, encap_seq = struct.unpack("<II", body)
        elif typ == ITEM_CONNECTED_DATA and len(body) >= 2:
            data = body
    if conn_id is None or data is None:
        return None
    (cip_seq,) = struct.unpack_from("<H", data, 0)
    return conn_id, encap_seq, cip_seq, data[2:]
