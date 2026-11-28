"""Adapter watchdog.

The service shares the adapter container's network namespace and /dev/shm.
When the adapter container restarts it gets new ones, and this process would
keep serving the old ones (unreachable Modbus/panel, frozen outputs). So:

- while adapter_heartbeat has not changed for ``stale_s``, PLC outputs read
  all-OFF (stale outputs are never served);
- after ``timeout_s`` without a change, ``AdapterLost`` is raised and the
  service exits non-zero; the restart policy starts it again in the adapter's
  current namespace and shared memory.

The clock starts at the first observed heartbeat change, so an adapter that is
slow to reach its main loop at startup never trips it.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .iostate import IoState
from .shm import SharedIo

log = logging.getLogger("vrio_service")
SAMPLE_S = 0.1
STALE_S = 1.0


class AdapterLost(Exception):
    """adapter_heartbeat stopped changing for longer than the timeout."""


class Watchdog:
    def __init__(self, shm: SharedIo, state: IoState, timeout_s: float = 3.0,
                 stale_s: float = STALE_S, clock=time.monotonic):
        self._shm = shm
        self._state = state
        self._timeout_s = timeout_s
        self._stale_s = min(stale_s, timeout_s)
        self._clock = clock
        self._value = shm.adapter_heartbeat()
        self._changed_at: float | None = None  # None: no change seen yet

    def check(self) -> None:
        now = self._clock()
        v = self._shm.adapter_heartbeat()
        if v != self._value:
            self._value = v
            if self._changed_at is not None and now - self._changed_at > self._stale_s:
                log.info("adapter heartbeat back")
            self._changed_at = now
        if self._changed_at is None:
            return
        age = now - self._changed_at
        self._state.set_outputs_valid(age <= self._stale_s)
        if age > self._timeout_s:
            raise AdapterLost(f"adapter heartbeat unchanged for {age:.1f} s "
                              f"(limit {self._timeout_s:.1f} s)")

    async def run(self) -> None:
        while True:
            self.check()
            await asyncio.sleep(SAMPLE_S)
