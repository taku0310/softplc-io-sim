"""EtherNet/IP test scanner: plays the PLC (originator) against the virtual adapter."""
from __future__ import annotations

import random
import socket
import threading
from typing import Callable, Literal

from . import cip
from .io import EIP_IO_PORT, Class1Io, UdpEndpoint

EIP_TCP_PORT = 44818

ASSEMBLY_IN = 100       # T->O, 10 bytes, modeless
ASSEMBLY_OUT = 148      # O->T, 8 bytes + 32-bit run/idle header
ASSEMBLY_CONFIG = 199
HB_INPUT_ONLY = 197
HB_LISTEN_ONLY = 198
IN_SIZE = 10
OUT_SIZE = 8
RUN_IDLE_HEADER = 4
SEQ_COUNT = 2           # class 1 sequence count, part of the connection size
# A heartbeat O->T carries no data. Whether a 32-bit run/idle header goes with
# it is set here: OpENer only accepts a heartbeat that is the sequence count
# alone (size 2), see tests/integration and the Task 8 report.
HEARTBEAT_HEADER = False

Kind = Literal["owner", "input_only", "listen_only"]


class ForwardOpenRejected(Exception):
    def __init__(self, general_status: int, extended_status: int | None):
        self.general_status = general_status
        self.extended_status = extended_status
        ext = "-" if extended_status is None else f"0x{extended_status:04X}"
        super().__init__(f"Forward Open rejected: general 0x{general_status:02X}, extended {ext}")


class Connection:
    """One class 1 IO connection. O->T is sent by a thread once per RPI."""

    def __init__(self, scanner: "Scanner", kind: Kind, conn_serial: int, path: bytes,
                 reply: cip.ForwardOpenReply, io: Class1Io, mcast: tuple[str, str] | None):
        self._scanner = scanner
        self.scanner = scanner
        self.kind = kind
        self.conn_serial = conn_serial
        self._path = path
        self.o2t_conn_id = reply.o2t_conn_id
        self.t2o_conn_id = reply.t2o_conn_id
        self.o2t_api_us = reply.o2t_api_us
        self.t2o_api_us = reply.t2o_api_us
        self.io = io
        self._mcast = mcast
        self._closed = False

    def set_output(self, data: bytes) -> None:
        self.io.set_output(data)

    def set_run(self, run: bool) -> None:
        self.io.set_run(run)

    def set_header_only_idle(self, enabled: bool) -> None:
        self.io.set_header_only_idle(enabled)

    def pause_sending(self) -> None:
        self.io.pause()

    def resume_sending(self) -> None:
        self.io.resume()

    def latest_input(self) -> bytes:
        return self.io.latest_input()

    def wait_input(self, pred: Callable[[bytes], bool], timeout_s: float) -> bytes:
        return self.io.wait_input(pred, timeout_s)

    def _stop_io(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.io.stop()
        if self._mcast is not None:
            self.io._ep.leave(*self._mcast)
        self._scanner._forget(self)

    def forward_close(self) -> None:
        """Stop sending and send a Forward Close. Raises if the target rejects it."""
        if self._closed:
            return
        self._stop_io()
        reply = self._scanner._request(cip.forward_close_request(
            conn_serial=self.conn_serial, orig_vendor=self._scanner.orig_vendor,
            orig_serial=self._scanner.orig_serial, path=self._path))
        r = cip.parse_cip_reply(reply)
        if r.general_status != 0:
            raise RuntimeError(f"Forward Close failed: 0x{r.general_status:02X} {r.extended_status}")

    def drop(self) -> None:
        """Stop sending without a Forward Close (the target will time out)."""
        self._stop_io()


class Scanner:
    """An originator with its own TCP session (and its own originator serial)."""

    def __init__(self, host: str, *, vendor_id: int = 47, device_type: int = 12,
                 product_code: int = 1660, rev: tuple[int, int] = (1, 3),
                 key_compat: bool = False, port: int = EIP_TCP_PORT, timeout_s: float = 3.0,
                 orig_vendor: int = 0xFFF0, orig_serial: int | None = None):
        self.host = host
        self.port = port
        self.key = cip.ElectronicKey(vendor_id, device_type, product_code, tuple(rev), key_compat)
        # Originator identity. OpENer lets only the same originator (vendor id +
        # serial) take over an Exclusive Owner that timed out.
        self.orig_vendor = orig_vendor
        self.orig_serial = random.getrandbits(32) if orig_serial is None else orig_serial
        self._conn_serial = random.getrandbits(16)
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._conns: list[Connection] = []
        self._connect()

    def _connect(self) -> None:
        self._sock = socket.create_connection((self.host, self.port), timeout=self._timeout_s)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.local_ip = self._sock.getsockname()[0]
        self.session = 0
        self._sock.sendall(cip.register_session())
        cmd, _length, session, status, _data = self._recv_encap()
        if cmd != cip.CMD_REGISTER_SESSION or status != 0:
            raise ConnectionError(f"RegisterSession failed: status 0x{status:X}")
        self.session = session

    def reconnect(self) -> None:
        """New TCP session with the same originator identity, as a PLC does after a
        connection loss. Connections of the old session stop sending (no Forward Close)."""
        for conn in list(self._conns):
            conn.drop()
        try:
            self._sock.close()
        except OSError:
            pass
        self._connect()

    # ---- encapsulation ----
    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("target closed the TCP session")
            buf += chunk
        return buf

    def _recv_encap(self):
        head = self._recv_exact(cip.ENCAP_HEADER.size)
        cmd, length, session, status = cip.parse_encap_header(head)
        return cmd, length, session, status, self._recv_exact(length)

    def _request(self, cip_message: bytes) -> bytes:
        with self._lock:
            self._sock.sendall(cip.send_rr_data(self.session, cip_message))
            cmd, _l, _s, status, data = self._recv_encap()
        if cmd != cip.CMD_SEND_RR_DATA or status != 0:
            raise ConnectionError(f"SendRRData failed: command 0x{cmd:X} status 0x{status:X}")
        self._last_items = cip.rr_items(data)
        return cip.unwrap_rr_data(data)

    def list_identity(self) -> dict:
        with self._lock:
            self._sock.sendall(cip.list_identity())
            cmd, _l, _s, status, data = self._recv_encap()
        if cmd != cip.CMD_LIST_IDENTITY or status != 0:
            raise ConnectionError(f"ListIdentity failed: status 0x{status:X}")
        ident = cip.parse_list_identity(data)
        ident.pop("serial", None)
        return ident

    # ---- connections ----
    def forward_open(self, kind: Kind = "owner", rpi_ms: int = 10, timeout_mult: int = 4,
                     config_data: bytes = b"", t2o_multicast: bool = False) -> Connection:
        o2t_point = {"owner": ASSEMBLY_OUT, "input_only": HB_INPUT_ONLY,
                     "listen_only": HB_LISTEN_ONLY}[kind]
        heartbeat = kind != "owner"
        if heartbeat:
            o2t_size = SEQ_COUNT + (RUN_IDLE_HEADER if HEARTBEAT_HEADER else 0)
        else:
            o2t_size = SEQ_COUNT + RUN_IDLE_HEADER + OUT_SIZE
        t2o_size = SEQ_COUNT + IN_SIZE
        path = cip.connection_path(self.key, ASSEMBLY_CONFIG, o2t_point, ASSEMBLY_IN, config_data)
        self._conn_serial = (self._conn_serial + 1) & 0xFFFF
        serial = self._conn_serial
        t2o_id = random.getrandbits(32) | 1
        rpi_us = rpi_ms * 1000
        req = cip.forward_open_request(
            t2o_conn_id=t2o_id, conn_serial=serial, orig_vendor=self.orig_vendor,
            orig_serial=self.orig_serial, timeout_mult=timeout_mult,
            o2t_rpi_us=rpi_us, o2t_params=cip.net_params(o2t_size),
            t2o_rpi_us=rpi_us, t2o_params=cip.net_params(t2o_size, multicast=t2o_multicast),
            path=path)
        ep = UdpEndpoint.get()  # bind 2222 before the target starts producing
        reply = cip.parse_forward_open_reply(self._request(req))
        if reply.general_status != 0:
            ext = reply.extended_status[0] if reply.extended_status else None
            raise ForwardOpenRejected(reply.general_status, ext)
        mcast = None
        if t2o_multicast:
            for typ, body in self._last_items:
                if typ == cip.ITEM_SOCKADDR_T2O:
                    group, _port = cip.parse_sockaddr(body)
                    mcast = (group, self.local_ip)
                    ep.join(*mcast)
        io = Class1Io(ep, (self.host, EIP_IO_PORT), reply.o2t_conn_id, reply.t2o_conn_id,
                      rpi_us / 1e6, heartbeat, HEARTBEAT_HEADER)
        conn = Connection(self, kind, serial, path, reply, io, mcast)
        self._conns.append(conn)
        return conn

    def _forget(self, conn: Connection) -> None:
        if conn in self._conns:
            self._conns.remove(conn)

    def close(self) -> None:
        """Forward Close every open connection (best effort), then end the session."""
        for conn in list(self._conns):
            try:
                conn.forward_close()
            except (OSError, ConnectionError, RuntimeError):
                conn.drop()
        try:
            self._sock.sendall(cip.unregister_session(self.session))
        except OSError:
            pass
        self._sock.close()

    def __enter__(self) -> "Scanner":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
