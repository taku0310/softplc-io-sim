"""Class 1 (UDP) I/O for the test scanner.

One UDP socket on port 2222 per process (UdpEndpoint) receives every T->O
stream and demultiplexes by connection id. Each connection has a sender thread
that emits one O->T packet per RPI.
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Callable

from . import cip

EIP_IO_PORT = 2222


class UdpEndpoint:
    """Process-wide UDP socket for class 1 traffic (bound to 0.0.0.0:2222)."""

    _instance: "UdpEndpoint | None" = None
    _instance_lock = threading.Lock()

    @classmethod
    def get(cls) -> "UdpEndpoint":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def __init__(self, port: int = EIP_IO_PORT):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", port))
        self._handlers: dict[int, Callable[[int, bytes, float], None]] = {}
        self._groups: dict[tuple[str, str], int] = {}
        self._lock = threading.Lock()
        threading.Thread(target=self._rx_loop, name="vrio-udp-rx", daemon=True).start()

    def register(self, t2o_conn_id: int, handler: Callable[[int, bytes, float], None]) -> None:
        with self._lock:
            self._handlers[t2o_conn_id] = handler

    def unregister(self, t2o_conn_id: int, handler=None) -> None:
        with self._lock:
            if handler is None or self._handlers.get(t2o_conn_id) is handler:
                self._handlers.pop(t2o_conn_id, None)

    def join(self, group: str, local_ip: str) -> None:
        with self._lock:
            key = (group, local_ip)
            if self._groups.get(key, 0) == 0:
                mreq = struct.pack("4s4s", socket.inet_aton(group), socket.inet_aton(local_ip))
                self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            self._groups[key] = self._groups.get(key, 0) + 1

    def leave(self, group: str, local_ip: str) -> None:
        with self._lock:
            key = (group, local_ip)
            n = self._groups.get(key, 0) - 1
            if n <= 0:
                self._groups.pop(key, None)
                mreq = struct.pack("4s4s", socket.inet_aton(group), socket.inet_aton(local_ip))
                try:
                    self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP, mreq)
                except OSError:
                    pass
            else:
                self._groups[key] = n

    def send(self, pkt: bytes, addr: tuple[str, int]) -> None:
        self.sock.sendto(pkt, addr)

    def _rx_loop(self) -> None:
        while True:
            try:
                pkt, _addr = self.sock.recvfrom(2048)
            except OSError:
                return
            now = time.monotonic()
            parsed = cip.parse_class1(pkt)
            if parsed is None:
                continue
            conn_id, _encap_seq, cip_seq, payload = parsed
            with self._lock:
                handler = self._handlers.get(conn_id)
            if handler is not None:
                handler(cip_seq, payload, now)


class Class1Io:
    """Sender thread and receive state for one class 1 connection."""

    def __init__(self, endpoint: UdpEndpoint, target: tuple[str, int], o2t_conn_id: int,
                 t2o_conn_id: int, rpi_s: float, heartbeat: bool, heartbeat_header: bool):
        self._ep = endpoint
        self._target = target
        self._o2t_id = o2t_conn_id
        self.t2o_conn_id = t2o_conn_id
        self._rpi_s = rpi_s
        self._heartbeat = heartbeat
        self._heartbeat_header = heartbeat_header
        self._output = bytes(8)
        self._run = False
        self._header_only_idle = False
        self._paused = threading.Event()
        self._stop = threading.Event()
        self._encap_seq = 0
        self._cip_seq = 0
        self._cond = threading.Condition()
        self._input = b""
        self.rx_count = 0
        self.last_rx = None
        self.max_rx_gap_s = 0.0
        self.max_tx_gap_s = 0.0
        self._last_tx = None
        endpoint.register(t2o_conn_id, self._on_rx)
        self._thread = threading.Thread(target=self._tx_loop, name=f"vrio-tx-{o2t_conn_id:08x}",
                                        daemon=True)
        self._thread.start()

    # ---- O->T ----
    def set_output(self, data: bytes) -> None:
        if len(data) != 8:
            raise ValueError("output data must be 8 bytes")
        self._output = bytes(data)

    def set_run(self, run: bool) -> None:
        self._run = bool(run)

    def set_header_only_idle(self, enabled: bool) -> None:
        self._header_only_idle = bool(enabled)

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._last_tx = None
        self._paused.clear()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)
        self._ep.unregister(self.t2o_conn_id, self._on_rx)

    def _payload(self) -> bytes:
        if self._heartbeat:
            return struct.pack("<I", 0) if self._heartbeat_header else b""
        if not self._run and self._header_only_idle:
            return struct.pack("<I", 0)
        return struct.pack("<I", 1 if self._run else 0) + self._output

    def _tx_loop(self) -> None:
        next_t = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            if next_t > now:
                time.sleep(next_t - now)
            next_t += self._rpi_s
            now = time.monotonic()
            if next_t < now:  # fell behind (scheduler hiccup): do not burst
                next_t = now + self._rpi_s
            if self._paused.is_set():
                continue
            self._encap_seq = (self._encap_seq + 1) & 0xFFFFFFFF
            self._cip_seq = (self._cip_seq + 1) & 0xFFFF
            pkt = cip.class1_packet(self._o2t_id, self._encap_seq, self._cip_seq, self._payload())
            try:
                self._ep.send(pkt, self._target)
            except OSError:
                pass
            if self._last_tx is not None:
                self.max_tx_gap_s = max(self.max_tx_gap_s, now - self._last_tx)
            self._last_tx = now

    # ---- T->O ----
    def _on_rx(self, _cip_seq: int, payload: bytes, now: float) -> None:
        with self._cond:
            if self.last_rx is not None:
                self.max_rx_gap_s = max(self.max_rx_gap_s, now - self.last_rx)
            self.last_rx = now
            self.rx_count += 1
            self._input = payload
            self._cond.notify_all()

    def reset_stats(self) -> None:
        with self._cond:
            self.max_rx_gap_s = 0.0
            self.max_tx_gap_s = 0.0

    def latest_input(self) -> bytes:
        with self._cond:
            return self._input

    def wait_input(self, pred: Callable[[bytes], bool], timeout_s: float) -> bytes:
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                if self.rx_count and pred(self._input):
                    return self._input
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"T->O condition not met within {timeout_s}s "
                                       f"(latest {self._input.hex()})")
                self._cond.wait(left)
