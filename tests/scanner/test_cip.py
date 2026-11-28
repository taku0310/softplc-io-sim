"""Unit tests for the EtherNet/IP encoding used by the test scanner."""
import struct

import pytest

from vrio_scanner import cip


def test_register_session_bytes():
    pkt = cip.register_session()
    cmd, length, session, status = struct.unpack_from("<HHII", pkt, 0)
    assert cmd == 0x0065
    assert length == 4
    assert session == 0 and status == 0
    assert len(pkt) == 24 + 4
    proto, options = struct.unpack_from("<HH", pkt, 24)
    assert proto == 1 and options == 0


def test_forward_open_path_contains_key_and_points():
    path = cip.connection_path(
        cip.ElectronicKey(vendor_id=47, device_type=12, product_code=1660, rev=(1, 3)),
        config=199, o2t=148, t2o=100)
    assert b"\x34\x04" in path
    assert b"\x2C\x94" in path
    assert b"\x2C\x64" in path
    assert b"\x24\xC7" in path
    # key, class Assembly, config, O->T, T->O, in that order
    assert path.index(b"\x34\x04") < path.index(b"\x24\xC7") < path.index(b"\x2C\x94") < path.index(b"\x2C\x64")
    assert len(path) % 2 == 0


def test_forward_open_request_layout():
    path = cip.connection_path(cip.ElectronicKey(47, 12, 1660, (1, 3)), 199, 148, 100)
    req = cip.forward_open_request(
        t2o_conn_id=0x11223344, conn_serial=0x5566, orig_vendor=0x1234, orig_serial=0xCAFEBABE,
        timeout_mult=4, o2t_rpi_us=10000, o2t_params=cip.net_params(14), t2o_rpi_us=10000,
        t2o_params=cip.net_params(12, multicast=False), path=path)
    assert req[0] == 0x54
    assert req[1:6] == b"\x02\x20\x06\x24\x01"
    body = req[6:]
    o2t_id, t2o_id, serial, vendor, oserial, mult = struct.unpack_from("<IIHHIB", body, 2)
    assert (o2t_id, t2o_id, serial, vendor, oserial, mult) == (0, 0x11223344, 0x5566, 0x1234, 0xCAFEBABE, 0)
    o2t_rpi, o2t_p, t2o_rpi, t2o_p, ttype, plen = struct.unpack_from("<IHIHBB", body, 22)
    assert (o2t_rpi, t2o_rpi) == (10000, 10000)
    assert o2t_p == 0x4000 | 0x0800 | 14  # point-to-point, scheduled, fixed, 14 bytes
    assert t2o_p == 0x4000 | 0x0800 | 12
    assert ttype == 0x01  # class 1, cyclic
    assert plen * 2 == len(path) and body[36:] == path


def test_net_params_multicast():
    assert cip.net_params(12, multicast=True) == 0x2000 | 0x0800 | 12


def test_forward_open_reply_parse():
    # Success reply: service 0xD4, reserved, general status 0, ext size 0, then
    # O->T id, T->O id, serial, vendor, orig serial, O->T API, T->O API, reply size, reserved
    reply = (b"\xD4\x00\x00\x00"
             + struct.pack("<IIHHIIIBB", 0xA1B2C3D4, 0x01020304, 0x5566, 0x1234, 0xCAFEBABE,
                           10000, 10000, 0, 0))
    r = cip.parse_forward_open_reply(reply)
    assert r.general_status == 0
    assert r.o2t_conn_id == 0xA1B2C3D4
    assert r.t2o_conn_id == 0x01020304
    assert r.o2t_api_us == 10000 and r.t2o_api_us == 10000


def test_forward_open_reply_parse_error():
    reply = b"\xD4\x00\x01\x01" + struct.pack("<H", 0x0114) + b"\x00" * 10
    r = cip.parse_forward_open_reply(reply)
    assert r.general_status == 0x01
    assert r.extended_status == (0x0114,)


def test_sendrrdata_roundtrip():
    pkt = cip.send_rr_data(0xDEADBEEF, b"\x01\x02\x03")
    cmd, length, session = struct.unpack_from("<HHI", pkt, 0)
    assert cmd == 0x006F and session == 0xDEADBEEF and length == len(pkt) - 24
    # null address item + unconnected data item
    assert cip.unwrap_rr_data(pkt[24:]) == b"\x01\x02\x03"


def test_class1_o2t_packet_and_t2o_parse():
    pkt = cip.class1_packet(conn_id=0x10, encap_seq=7, cip_seq=3, payload=b"\x01\x00\x00\x00" + b"\xAA" * 8)
    item_count, addr_type, addr_len, cid, seq = struct.unpack_from("<HHHII", pkt, 0)
    assert (item_count, addr_type, addr_len, cid, seq) == (2, 0x8002, 8, 0x10, 7)
    dtype, dlen, cseq = struct.unpack_from("<HHH", pkt, 14)
    assert dtype == 0x00B1 and dlen == 2 + 12 and cseq == 3
    parsed = cip.parse_class1(pkt)
    assert parsed == (0x10, 7, 3, b"\x01\x00\x00\x00" + b"\xAA" * 8)


def test_parse_list_identity():
    item = struct.pack("<H", 1)  # encapsulation protocol version
    item += struct.pack(">hHI8s", 2, 44818, 0xAC1EFA0A, b"\x00" * 8)
    item += struct.pack("<HHHBBHI", 47, 12, 1660, 1, 3, 0, 305419896)
    item += bytes([9]) + b"NX-EIC202" + b"\x03"
    data = struct.pack("<HHH", 1, 0x000C, len(item)) + item
    ident = cip.parse_list_identity(data)
    assert ident == {"vendor_id": 47, "device_type": 12, "product_code": 1660,
                     "rev_major": 1, "rev_minor": 3, "product_name": "NX-EIC202",
                     "serial": 305419896}


@pytest.mark.parametrize("mult,code", [(4, 0), (8, 1), (16, 2), (512, 7)])
def test_timeout_multiplier_code(mult, code):
    assert cip.timeout_multiplier_code(mult) == code


def test_timeout_multiplier_invalid():
    with pytest.raises(ValueError):
        cip.timeout_multiplier_code(5)
