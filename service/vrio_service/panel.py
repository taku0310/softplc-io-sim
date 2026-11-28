"""Web panel (FR-11): monitor and manually operate IO. Plain aiohttp + static files."""
from __future__ import annotations

import asyncio
import time
from importlib import resources

from aiohttp import web

from .iostate import IoState
from .shm import SharedIo

CONN_LABELS = {0: "none", 1: "run", 2: "idle", 3: "timeout"}
ALIVE_WINDOW_S = 1.0
SAMPLE_S = 0.2
_STATIC = resources.files("vrio_service") / "static"


class _Heartbeat:
    """Remembers when adapter_heartbeat last changed."""

    def __init__(self, shm: SharedIo):
        self._shm = shm
        self._value: int | None = None
        self._changed_at = float("-inf")

    def sample(self) -> None:
        v = self._shm.read_status().adapter_heartbeat
        if self._value is not None and v != self._value:
            self._changed_at = time.monotonic()
        self._value = v

    @property
    def alive(self) -> bool:
        return time.monotonic() - self._changed_at <= ALIVE_WINDOW_S


def _bits(state: IoState, direction: str, values: list[bool]) -> list[dict]:
    overrides = state.overrides() if direction == "input" else {}
    out = []
    for addr, v in enumerate(values):
        sig = state.signal(direction, addr)
        out.append({
            "address": addr, "byte": addr >> 3, "bit": addr & 7,
            "name": sig[0] if sig else None, "desc": sig[1] if sig else None,
            "value": v,
            "fixed": direction == "input" and state.is_fixed(addr),
            "override": addr in overrides,
        })
    return out


async def _body(request: web.Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="JSON body required")
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="JSON object required")
    return body


def _bool(body: dict, key: str, required: bool = True, default: bool = False) -> bool:
    if key not in body:
        if required:
            raise web.HTTPBadRequest(text=f"'{key}' required")
        return default
    if not isinstance(body[key], bool):
        raise web.HTTPBadRequest(text=f"'{key}' must be boolean")
    return body[key]


def make_app(state: IoState, shm: SharedIo) -> web.Application:
    hb = _Heartbeat(shm)
    n_in = shm.in_size * 8

    def addr_of(request: web.Request) -> int:
        try:
            addr = int(request.match_info["address"])
        except ValueError:
            raise web.HTTPNotFound(text="bad address")
        if not 0 <= addr < n_in:
            raise web.HTTPNotFound(text="address out of range")
        return addr

    async def get_state(request: web.Request) -> web.Response:
        st = shm.read_status()
        now_ms = time.monotonic_ns() // 1_000_000
        return web.json_response({
            "status": {
                "conn_state": st.conn_state,
                "conn_state_label": CONN_LABELS.get(st.conn_state, "unknown"),
                "io_conn_count": st.io_conn_count,
                "forward_open_count": st.forward_open_count,
                "timeout_count": st.timeout_count,
                "rx_age_ms": max(0, now_ms - st.last_rx_ms) if st.last_rx_ms else None,
                "adapter_alive": hb.alive,
            },
            "inputs": _bits(state, "input", state.input_bits()),
            "outputs": _bits(state, "output", state.output_bits()),
        })

    async def post_input(request: web.Request) -> web.Response:
        addr = addr_of(request)
        value = _bool(await _body(request), "value")
        if state.is_fixed(addr):
            raise web.HTTPConflict(text="fixed bit")
        state.set_modbus_input(addr, value)
        return web.json_response({"ok": True})

    async def post_override(request: web.Request) -> web.Response:
        addr = addr_of(request)
        body = await _body(request)
        enabled = _bool(body, "enabled")
        value = _bool(body, "value", required=False)
        if enabled and state.is_fixed(addr):
            raise web.HTTPConflict(text="fixed bit")
        state.set_override(addr, enabled, value)
        return web.json_response({"ok": True})

    async def index(request: web.Request) -> web.Response:
        return web.Response(text=(_STATIC / "index.html").read_text(encoding="utf-8"),
                            content_type="text/html")

    async def static(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        if name not in ("app.js", "style.css"):
            raise web.HTTPNotFound()
        ctype = "text/javascript" if name.endswith(".js") else "text/css"
        return web.Response(text=(_STATIC / name).read_text(encoding="utf-8"),
                            content_type=ctype)

    async def sampler_ctx(app: web.Application):
        async def run():
            while True:
                try:
                    hb.sample()
                except RuntimeError:
                    pass
                await asyncio.sleep(SAMPLE_S)

        hb.sample()
        task = asyncio.create_task(run())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    app = web.Application()
    app.cleanup_ctx.append(sampler_ctx)
    app.router.add_get("/", index)
    app.router.add_get("/static/{name}", static)
    app.router.add_get("/api/state", get_state)
    app.router.add_post("/api/inputs/{address}", post_input)
    app.router.add_post("/api/inputs/{address}/override", post_override)
    return app


async def run_panel(state: IoState, shm: SharedIo, host: str, port: int) -> None:
    runner = web.AppRunner(make_app(state, shm))
    await runner.setup()
    try:
        await web.TCPSite(runner, host, port).start()
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
