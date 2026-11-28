"""Emit adapter.conf, Modbus map (CSV/MD) and docker-compose.yml from the IO list."""
from __future__ import annotations

import csv
import io
import ipaddress
from pathlib import Path

from .model import Device, IoListError, Signal, load_device

MARK = "自動生成・編集禁止"


def _note(d_or_src: str) -> str:
    return f"{MARK}: {d_or_src} から生成。変更は IOリストを編集して python -m vrio_gen を実行"


def _src(d: Device) -> str:
    return f"io_list/*.yaml (device {d.name})"


def emit_adapter_conf(d: Device) -> str:
    lines = [
        f"# {_note(_src(d))}",
        f"vendor_id={d.vendor_id}",
        f"device_type={d.device_type}",
        f"product_code={d.product_code}",
        f"rev_major={d.rev_major}",
        f"rev_minor={d.rev_minor}",
        f"serial={d.serial}",
        f"product_name={d.product_name}",
        f"in_instance={d.in_instance}",
        f"in_size={d.in_size}",
        f"out_instance={d.out_instance}",
        f"out_size={d.out_size}",
        f"config_instance={d.config_instance}",
        f"input_only_hb={d.input_only_hb}",
        f"listen_only_hb={d.listen_only_hb}",
        f"shm_name=/vrio-{d.name}",
    ]
    return "\n".join(lines) + "\n"


def _rows(d: Device) -> list[tuple[str, str, str, Signal]]:
    # PLC inputs (adapter T->O) are Modbus coils; PLC outputs are discrete inputs.
    rows = [(s.name, "input", "coil", s) for s in d.inputs]
    rows += [(s.name, "output", "discrete_input", s) for s in d.outputs]
    return sorted(rows, key=lambda r: (r[1] != "input", r[3].byte * 8 + r[3].bit))


def emit_modbus_csv(d: Device) -> str:
    buf = io.StringIO()
    buf.write(f"# {_note(_src(d))}\n")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["name", "direction", "area", "address", "byte", "bit", "desc", "fixed"])
    for name, direction, area, s in _rows(d):
        w.writerow([
            name, direction, area, s.byte * 8 + s.bit, s.byte, s.bit, s.desc,
            "" if s.fixed is None else s.fixed,
        ])
    return buf.getvalue()


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|")


def emit_modbus_md(d: Device) -> str:
    out = [
        f"<!-- {_note(_src(d))} -->",
        "",
        f"# Modbus割付: {d.name} ({d.ip})",
        "",
        "PLC入力はCoil、PLC出力はDiscrete Input。アドレスは `byte*8+bit`。",
        "",
        "Coilの読み出しは、Modbus/パネルで最後に書いた値を返す（固定値・強制を反映した、"
        "PLCに送っている値ではない）。",
        "",
        "| 名前 | 方向 | 領域 | アドレス | byte | bit | 説明 | 固定値 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, direction, area, s in _rows(d):
        fixed = "" if s.fixed is None else str(s.fixed)
        out.append(
            f"| {name} | {direction} | {area} | {s.byte * 8 + s.bit} | {s.byte} | {s.bit} "
            f"| {_md_cell(s.desc)} | {fixed} |"
        )
    return "\n".join(out) + "\n"


def emit_compose(devices: list[Device]) -> str:
    L = [
        f"# {_note('io_list/*.yaml')}",
        "services:",
    ]
    for d in sorted(devices, key=lambda x: x.name):
        a = f"{d.name}-adapter"
        conf = f"./{d.name}/adapter.conf:/etc/vrio/adapter.conf:ro"
        csvm = f"./{d.name}/modbus_map.csv:/etc/vrio/modbus_map.csv:ro"
        L += [
            f"  {a}:",
            "    image: vrio-adapter:latest",
            "    build:",
            "      context: ..",
            "      dockerfile: adapter/Dockerfile",
            "    restart: unless-stopped",
            "    ipc: shareable",
            '    command: ["/opt/vrio/OpENer", "eth0"]',
            "    environment:",
            "      VRIO_CONF: /etc/vrio/adapter.conf",
            "    volumes:",
            f"      - {conf}",
            "    networks:",
            "      vrio_net:",
            f"        ipv4_address: {d.ip}",
            f"  {d.name}-service:",
            "    image: vrio-service:latest",
            "    build:",
            "      context: ..",
            "      dockerfile: service/Dockerfile",
            "    restart: unless-stopped",
            f"    network_mode: service:{a}",
            f"    ipc: service:{a}",
            "    depends_on:",
            f"      {a}:",
            "        condition: service_started",
            "        restart: true",
            "    command: python -m vrio_service --conf /etc/vrio/adapter.conf"
            " --csv /etc/vrio/modbus_map.csv",
            "    volumes:",
            f"      - {conf}",
            f"      - {csvm}",
        ]
    L += [
        "networks:",
        "  vrio_net:",
        "    driver: macvlan",
        "    driver_opts:",
        '      parent: "${VRIO_PARENT_IF}"',
        "    ipam:",
        "      config:",
        '        - subnet: "${VRIO_SUBNET:-192.168.250.0/24}"',
        # IPAM bookkeeping only: without it docker may reserve the subnet's first
        # address (= the usual device IP) as gateway and refuse ipv4_address.
        '          gateway: "${VRIO_GATEWAY:-192.168.250.254}"',
    ]
    return "\n".join(L) + "\n"


def generate(io_dir: Path, out_dir: Path) -> dict[Path, str]:
    io_dir, out_dir = Path(io_dir), Path(out_dir)
    paths = sorted(io_dir.glob("*.yaml"))
    devices = [load_device(p) for p in paths]
    for key, what in ((lambda d: d.name, "device name"),
                      (lambda d: ipaddress.IPv4Address(d.ip), "device ip")):
        seen: dict = {}
        for p, d in zip(paths, devices):
            k = key(d)
            if k in seen:
                raise IoListError(f"{p.name}: duplicate {what} {str(k)!r} (also in {seen[k]})")
            seen[k] = p.name
    devices.sort(key=lambda d: d.name)
    result: dict[Path, str] = {}
    for d in devices:
        base = out_dir / d.name
        result[base / "adapter.conf"] = emit_adapter_conf(d)
        result[base / "modbus_map.csv"] = emit_modbus_csv(d)
        result[base / "modbus_map.md"] = emit_modbus_md(d)
    result[out_dir / "docker-compose.yml"] = emit_compose(devices)
    return result
