"""Entry point: python -m vrio_service --conf adapter.conf --csv modbus_map.csv"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from pathlib import Path

from .iostate import IoState
from .modbus import run_modbus
from .panel import run_panel
from .shm import SharedIo
from .watchdog import AdapterLost, Watchdog

log = logging.getLogger("vrio_service")
POLL_S = 0.005
HEARTBEAT_S = 0.1
WARN_EVERY_S = 5.0
EXIT_ADAPTER_LOST = 3


def read_conf(path: Path) -> dict[str, str]:
    conf: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        conf[k.strip()] = v.strip()
    return conf


def parse_args(argv) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="vrio_service")
    p.add_argument("--conf", type=Path, required=True, help="adapter.conf")
    p.add_argument("--csv", type=Path, required=True, help="modbus_map.csv")
    p.add_argument("--modbus-host", default="0.0.0.0")
    p.add_argument("--modbus-port", type=int, default=502)
    p.add_argument("--panel-host", default="0.0.0.0")
    p.add_argument("--panel-port", type=int, default=8080)
    p.add_argument("--adapter-timeout", type=float, default=3.0,
                   help="exit (for the restart policy) when adapter_heartbeat is unchanged "
                        "this many seconds (default 3.0)")
    return p.parse_args(argv)


async def poll_loop(state: IoState, clock=time.monotonic) -> None:
    failing_since: float | None = None
    last_warn = 0.0
    while True:
        try:
            state.poll_outputs()
            if failing_since is not None:
                log.info("shared memory read recovered after %.1f s", clock() - failing_since)
                failing_since = None
        except RuntimeError as e:  # e.g. adapter died mid-write: keep last outputs, keep serving
            now = clock()
            if failing_since is None:
                failing_since = last_warn = now
                log.warning("shared memory read failed, keeping last outputs: %s", e)
            elif now - last_warn >= WARN_EVERY_S:
                last_warn = now
                log.warning("shared memory read still failing (%.0f s): %s", now - failing_since, e)
        await asyncio.sleep(POLL_S)


async def heartbeat_loop(shm: SharedIo) -> None:
    while True:
        shm.bump_service_heartbeat()
        await asyncio.sleep(HEARTBEAT_S)


async def main(argv=None) -> None:
    args = parse_args(argv)
    conf = read_conf(args.conf)
    shm = SharedIo.open("/dev/shm" + conf["shm_name"])
    if (shm.in_size, shm.out_size) != (int(conf["in_size"]), int(conf["out_size"])):
        raise SystemExit("shared memory sizes differ from adapter.conf")
    state = IoState(shm, args.csv)
    # To add a component, append its coroutine here.
    coros = [
        run_modbus(state, args.modbus_host, args.modbus_port),
        run_panel(state, shm, args.panel_host, args.panel_port),
        poll_loop(state),
        heartbeat_loop(shm),
        Watchdog(shm, state, args.adapter_timeout).run(),
    ]
    try:
        async with asyncio.TaskGroup() as tg:
            for c in coros:
                tg.create_task(c)
    finally:
        shm.close()


def run(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(main(argv))
    except KeyboardInterrupt:  # SIGINT (also the container's STOPSIGNAL)
        pass
    except ExceptionGroup as eg:  # from the TaskGroup in main()
        lost, rest = eg.split(AdapterLost)
        if lost is None or rest is not None:
            raise
        log.error("%s; exiting so the restart policy reattaches to the adapter",
                  lost.exceptions[0])
        return EXIT_ADAPTER_LOST
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
