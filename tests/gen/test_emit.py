import csv
import io
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from vrio_gen.emit import (
    emit_adapter_conf,
    emit_compose,
    emit_modbus_csv,
    emit_modbus_md,
    generate,
)
from vrio_gen.model import Signal, load_device

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "io_list" / "sample.yaml"
MARK = "自動生成・編集禁止"


def dev():
    return load_device(SAMPLE)


def test_conf_contains_identity():
    lines = emit_adapter_conf(dev()).splitlines()
    assert "vendor_id=47" in lines
    assert "out_instance=148" in lines
    assert "shm_name=/vrio-eic202-line1" in lines
    assert "product_name=NX-EIC202" in lines


def test_csv_addresses():
    d = replace(
        dev(),
        inputs=(Signal("IN_A", 1, 2, "in", None),),
        outputs=(Signal("OUT_A", 0, 7),),
    )
    text = emit_modbus_csv(d)
    rows = list(csv.DictReader(l for l in text.splitlines() if not l.startswith("#")))
    by = {r["name"]: r for r in rows}
    assert by["IN_A"]["area"] == "coil" and by["IN_A"]["address"] == "10"
    assert by["IN_A"]["direction"] == "input"
    assert by["OUT_A"]["area"] == "discrete_input" and by["OUT_A"]["address"] == "7"
    assert by["OUT_A"]["direction"] == "output"
    assert list(rows[0]) == ["name", "direction", "area", "address", "byte", "bit", "desc", "fixed",
                             "register", "register_bit", "oip_address"]


def test_csv_register_columns():
    d = replace(
        dev(),
        inputs=(Signal("IN_A", 1, 2), Signal("IN_B", 9, 0)),
        outputs=(Signal("OUT_A", 7, 7),),
    )
    lines = [ln for ln in emit_modbus_csv(d).splitlines() if not ln.startswith("#")]
    got = {r["name"]: (r["register"], r["register_bit"], r["oip_address"])
           for r in csv.DictReader(lines)}
    assert got == {
        "IN_A": ("0", "10", "%IX1.2"),
        "IN_B": ("4", "8", "%IX9.0"),
        "OUT_A": ("3", "15", "%QX7.7"),
    }


def test_md_register_columns():
    rows = {ln.split("|")[1].strip(): ln for ln in emit_modbus_md(dev()).splitlines()
            if ln.startswith("| ")}
    assert "| 0.8 | %IX1.0 |" in rows["S_DOOR_CLOSED"]
    assert "| 0.8 | %QX1.0 |" in rows["Y_LAMP_GREEN"]


def build_contexts(compose_text):
    return {s["build"]["context"] for s in yaml.safe_load(compose_text)["services"].values()}


def test_build_context_default():
    assert build_contexts(emit_compose([dev()])) == {".."}


@pytest.mark.parametrize("path, written", [
    ("/srv/parts #1/sim", "/srv/parts #1/sim"),
    ("/srv/a: b/sim", "/srv/a: b/sim"),
    ("/srv/$HOME/部品", "/srv/$$HOME/部品"),  # compose reads $$ as a literal $
])
def test_build_context_special_characters(path, written):
    assert build_contexts(emit_compose([dev()], path)) == {written}


def test_build_context_empty_is_refused(tmp_path):
    (tmp_path / "io_list").mkdir()
    shutil.copy(SAMPLE, tmp_path / "io_list" / "sample.yaml")
    r = run_cli("--build-context", "", cwd=tmp_path)
    assert r.returncode == 2
    assert "--build-context" in r.stderr
    assert not (tmp_path / "generated").exists()


def test_build_context_option(tmp_path):
    (tmp_path / "io_list").mkdir()
    shutil.copy(SAMPLE, tmp_path / "io_list" / "sample.yaml")
    opt = ("--build-context", "../../../parts/x")
    assert run_cli(*opt, cwd=tmp_path).returncode == 0
    text = (tmp_path / "generated" / "docker-compose.yml").read_text(encoding="utf-8")
    assert build_contexts(text) == {"../../../parts/x"}
    assert run_cli(*opt, "--check", cwd=tmp_path).returncode == 0
    assert run_cli("--check", cwd=tmp_path).returncode == 1


def test_csv_fixed_and_single_comment_line():
    text = emit_modbus_csv(dev())
    lines = text.splitlines()
    assert lines[0].startswith("#")
    assert not lines[1].startswith("#")
    rows = list(csv.DictReader(lines[1:]))
    assert {r["name"]: r["fixed"] for r in rows}["S_ESTOP_OK"] == "1"
    assert {r["name"]: r["fixed"] for r in rows}["S_CYL_UP"] == ""


def test_header_marks_generated():
    d = dev()
    outs = [emit_adapter_conf(d), emit_modbus_csv(d), emit_modbus_md(d), emit_compose([d])]
    for o in outs:
        assert MARK in o.splitlines()[0]
    assert outs[0].startswith("#") and outs[1].startswith("#") and outs[3].startswith("#")
    assert outs[2].startswith("<!--")
    assert "python -m vrio_gen" in outs[0].splitlines()[0]


def test_compose_per_device():
    d1 = dev()
    d2 = replace(d1, name="eic202-line2", ip="192.168.250.2")
    c = yaml.safe_load(emit_compose([d2, d1]))
    svcs = c["services"]
    assert sorted(svcs) == [
        "eic202-line1-adapter", "eic202-line1-service",
        "eic202-line2-adapter", "eic202-line2-service",
    ]
    for d in (d1, d2):
        a, s = svcs[f"{d.name}-adapter"], svcs[f"{d.name}-service"]
        assert s["network_mode"] == f"service:{d.name}-adapter"
        assert a["ipc"] == "shareable"
        assert s["ipc"] == f"service:{d.name}-adapter"
        assert a["networks"]["vrio_net"]["ipv4_address"] == d.ip
        assert a["command"] == ["/opt/vrio/OpENer", "eth0"]
        assert a["environment"]["VRIO_CONF"] == "/etc/vrio/adapter.conf"
        assert f"./{d.name}/adapter.conf:/etc/vrio/adapter.conf:ro" in a["volumes"]
        assert f"./{d.name}/adapter.conf:/etc/vrio/adapter.conf:ro" in s["volumes"]
        assert f"./{d.name}/modbus_map.csv:/etc/vrio/modbus_map.csv:ro" in s["volumes"]
        assert s["command"] == (
            "python -m vrio_service --conf /etc/vrio/adapter.conf --csv /etc/vrio/modbus_map.csv"
        )
        assert a["image"] == "vrio-adapter:latest" and s["image"] == "vrio-service:latest"
        assert a["restart"] == s["restart"] == "unless-stopped"
        # restarting the adapter (via compose) restarts the service into its new netns/shm
        assert s["depends_on"] == {
            f"{d.name}-adapter": {"condition": "service_started", "restart": True}
        }
    # The macvlan network is created once outside compose (scripts/create-network.sh)
    # so the Soft PLC container can join it too, and it survives `down`.
    assert c["networks"]["vrio_net"] == {"external": True, "name": "${VRIO_NETWORK:-vrio_net}"}


def test_generate_paths_and_determinism(tmp_path):
    io_dir = tmp_path / "io"
    io_dir.mkdir()
    shutil.copy(SAMPLE, io_dir / "sample.yaml")
    out = tmp_path / "gen"
    r = generate(io_dir, out)
    assert set(r) == {
        out / "eic202-line1" / "adapter.conf",
        out / "eic202-line1" / "modbus_map.csv",
        out / "eic202-line1" / "modbus_map.md",
        out / "docker-compose.yml",
    }
    assert r == generate(io_dir, out)


def run_cli(*args, cwd):
    return subprocess.run(
        [sys.executable, "-m", "vrio_gen", *args], cwd=cwd, capture_output=True, text=True
    )


def test_check_detects_stale(tmp_path):
    io_dir = tmp_path / "io_list"
    io_dir.mkdir()
    shutil.copy(SAMPLE, io_dir / "sample.yaml")
    assert run_cli(cwd=tmp_path).returncode == 0
    assert run_cli("--check", cwd=tmp_path).returncode == 0
    target = tmp_path / "generated" / "eic202-line1" / "adapter.conf"
    target.write_text(target.read_text() + "x=1\n")
    r = run_cli("--check", cwd=tmp_path)
    assert r.returncode == 1
    assert "adapter.conf" in r.stdout + r.stderr


def test_committed_generated_is_current():
    """NFR-08: generated/ in the repository matches io_list/."""
    r = run_cli("--check", cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr


def test_md_notes_coil_read_semantics():
    assert "最後に書いた値" in emit_modbus_md(dev())


def test_compose_input_timeout():
    services = yaml.safe_load(emit_compose([dev()]))["services"]
    adapter = services["eic202-line1-adapter"]["environment"]
    assert adapter["VRIO_INPUT_TIMEOUT_MS"] == "${VRIO_INPUT_TIMEOUT_MS:-0}"
    assert "environment" not in services["eic202-line1-service"]
