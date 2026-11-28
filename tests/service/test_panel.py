from importlib import resources

from vrio_service.panel import make_app
from vrio_service.shm import CONN_RUN


async def make_client(aiohttp_client, env):
    _, shm, state = env
    return await aiohttp_client(make_app(state, shm))


async def test_state_lists_named_and_undefined_bits(aiohttp_client, env):
    c = await make_client(aiohttp_client, env)
    d = await (await c.get("/api/state")).json()
    assert len(d["inputs"]) == 80 and len(d["outputs"]) == 64
    i0 = d["inputs"][0]
    assert i0["name"] == "S_WORK_PRESENT" and i0["desc"] == "ワーク在荷"
    assert (i0["address"], i0["byte"], i0["bit"]) == (0, 0, 0)
    assert d["inputs"][4]["fixed"] is True and d["inputs"][4]["value"] is True
    assert d["inputs"][5]["name"] is None
    assert d["outputs"][0]["name"] == "Y_CONV_RUN"
    assert d["outputs"][9]["byte"] == 1 and d["outputs"][9]["bit"] == 1
    assert set(d["status"]) == {"conn_state", "conn_state_label", "io_conn_count",
                                "forward_open_count", "timeout_count", "rx_age_ms",
                                "adapter_alive"}


async def test_status_reflects_shm(aiohttp_client, env):
    writer, _, _ = env
    c = await make_client(aiohttp_client, env)
    s = (await (await c.get("/api/state")).json())["status"]
    assert s["conn_state"] == 0 and s["conn_state_label"] == "none" and s["rx_age_ms"] is None
    writer.write_status(conn_state=CONN_RUN, io_conn_count=2, forward_open_count=3,
                        timeout_count=1)
    s = (await (await c.get("/api/state")).json())["status"]
    assert (s["conn_state"], s["conn_state_label"], s["io_conn_count"],
            s["forward_open_count"], s["timeout_count"]) == (1, "run", 2, 3, 1)


async def test_adapter_alive_follows_heartbeat(aiohttp_client, env):
    import asyncio
    writer, _, _ = env
    c = await make_client(aiohttp_client, env)
    writer.bump_adapter_heartbeat()
    await asyncio.sleep(0.5)
    assert (await (await c.get("/api/state")).json())["status"]["adapter_alive"] is True
    await asyncio.sleep(1.3)
    assert (await (await c.get("/api/state")).json())["status"]["adapter_alive"] is False


async def test_rx_age(aiohttp_client, env):
    import time
    writer, _, _ = env
    c = await make_client(aiohttp_client, env)
    writer.write_status(last_rx_ms=int(time.monotonic() * 1000) - 50)
    s = (await (await c.get("/api/state")).json())["status"]
    assert 40 <= s["rx_age_ms"] < 2000


async def test_post_input_sets_value(aiohttp_client, env):
    _, shm, _ = env
    c = await make_client(aiohttp_client, env)
    r = await c.post("/api/inputs/2", json={"value": True})
    assert r.status == 200
    assert shm.read_in()[0] & 0x04
    d = await (await c.get("/api/state")).json()
    assert d["inputs"][2]["value"] is True
    await c.post("/api/inputs/2", json={"value": False})
    assert not shm.read_in()[0] & 0x04


async def test_override_endpoint(aiohttp_client, env):
    _, _, state = env
    c = await make_client(aiohttp_client, env)
    r = await c.post("/api/inputs/1/override", json={"enabled": True, "value": True})
    assert r.status == 200
    state.set_modbus_input(1, False)
    d = await (await c.get("/api/state")).json()
    assert d["inputs"][1]["value"] is True and d["inputs"][1]["override"] is True
    await c.post("/api/inputs/1/override", json={"enabled": False})
    d = await (await c.get("/api/state")).json()
    assert d["inputs"][1]["value"] is False and d["inputs"][1]["override"] is False


async def test_fixed_input_cannot_be_set(aiohttp_client, env):
    c = await make_client(aiohttp_client, env)
    assert (await c.post("/api/inputs/4", json={"value": False})).status == 409
    r = await c.post("/api/inputs/4/override", json={"enabled": True, "value": False})
    assert r.status == 409


async def test_bad_address_404(aiohttp_client, env):
    c = await make_client(aiohttp_client, env)
    assert (await c.post("/api/inputs/80", json={"value": True})).status == 404
    assert (await c.post("/api/inputs/80/override", json={"enabled": True})).status == 404
    assert (await c.post("/api/inputs/abc", json={"value": True})).status == 404
    assert (await c.post("/api/inputs/-1", json={"value": True})).status == 404


async def test_bad_body_400(aiohttp_client, env):
    c = await make_client(aiohttp_client, env)
    assert (await c.post("/api/inputs/0", data="nope")).status == 400
    assert (await c.post("/api/inputs/0", json={})).status == 400
    assert (await c.post("/api/inputs/0", json={"value": 1})).status == 400
    assert (await c.post("/api/inputs/0", json=[True])).status == 400
    assert (await c.post("/api/inputs/0/override", json={"enabled": "yes"})).status == 400
    assert (await c.post("/api/inputs/0/override",
                         json={"enabled": True, "value": 1})).status == 400


async def test_index_served_without_cdn(aiohttp_client, env):
    c = await make_client(aiohttp_client, env)
    r = await c.get("/")
    assert r.status == 200
    html = await r.text()
    assert "http://" not in html and "https://" not in html
    for p in ("/static/app.js", "/static/style.css"):
        t = await (await c.get(p)).text()
        assert "http://" not in t and "https://" not in t


def test_static_files_are_package_data():
    root = resources.files("vrio_service") / "static"
    for n in ("index.html", "app.js", "style.css"):
        assert (root / n).is_file()
