"""Entry point: python -m vrio_service --conf adapter.conf --csv modbus_map.csv"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from .iostate import IoState
from .modbus import run_modbus
from .panel import run_panel
from .shm import SharedIo

log = logging.getLogger("vrio_service")
POLL_S = 0.005
HEARTBEAT_S = 0.1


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
    return p.parse_args(argv)


async def poll_loop(state: IoState) -> None:
    while True:
        try:
            state.poll_outputs()
        except RuntimeError as e:  # e.g. adapter died mid-write: keep last outputs, keep serving
            log.warning("shared memory read failed, keeping last outputs: %s", e)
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
    ]
    try:
        async with asyncio.TaskGroup() as tg:
            for c in coros:
                tg.create_task(c)
    finally:
        shm.close()


if __name__ == "__main__":
    try:
        asyncio.run(main(sys.argv[1:]))
    except KeyboardInterrupt:
        pass
