"""IO list model and validation for the virtual Remote IO (NX-EIC202 emulator)."""
from __future__ import annotations

import ipaddress
import pathlib
import re
from dataclasses import dataclass

import yaml

DEVICE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SIGNAL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
REVISION_RE = re.compile(r"^(\d+)\.(\d+)$")
U8, U16, U32 = 0xFF, 0xFFFF, 0xFFFFFFFF
AREA_MAX = 64  # bytes per assembly (shared-memory layout)
PRODUCT_NAME_MAX = 32  # CIP SHORT_STRING in the Identity object


class IoListError(ValueError):
    """Invalid IO list. The message names the file and, where relevant, the signal."""


@dataclass(frozen=True)
class Signal:
    name: str
    byte: int
    bit: int
    desc: str = ""
    fixed: int | None = None


@dataclass(frozen=True)
class Device:
    name: str
    ip: str
    vendor_id: int
    device_type: int
    product_code: int
    rev_major: int
    rev_minor: int
    serial: int
    product_name: str
    in_instance: int
    in_size: int
    out_instance: int
    out_size: int
    config_instance: int
    input_only_hb: int
    listen_only_hb: int
    inputs: tuple[Signal, ...]
    outputs: tuple[Signal, ...]


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def load_device(path: pathlib.Path) -> Device:
    path = pathlib.Path(path)

    def err(msg: str) -> IoListError:
        return IoListError(f"{path.name}: {msg}")

    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise err(f"invalid YAML: {e}") from e
    if not isinstance(doc, dict):
        raise err("top level must be a mapping")

    dev = doc.get("device")
    if not isinstance(dev, dict):
        raise err("missing 'device' section")

    def section(parent: dict, key: str, where: str) -> dict:
        v = parent.get(key, {})
        if v is None:
            v = {}
        if not isinstance(v, dict):
            raise err(f"'{where}{key}' must be a mapping")
        return v

    def get_int(parent: dict, key: str, default: int, where: str,
                lo: int = 0, hi: int = U16) -> int:
        v = parent.get(key, default)
        if not _is_int(v) or not lo <= v <= hi:
            raise err(f"'{where}{key}' must be an integer in {lo}..{hi}, got {v!r}")
        return v

    name = dev.get("name")
    if not isinstance(name, str) or not DEVICE_NAME_RE.fullmatch(name):
        raise err(
            f"device name {name!r} is invalid: must match {DEVICE_NAME_RE.pattern} "
            "(lowercase a-z0-9 and '-', not starting with '-'; used in container/shm names)"
        )
    ip = dev.get("ip")
    try:
        ipaddress.IPv4Address(ip)
    except (ValueError, TypeError) as e:
        raise err(f"device ip {ip!r} is not a valid IPv4 address") from e

    ident = section(dev, "identity", "device.")
    rev = ident.get("revision", "1.3")
    m = REVISION_RE.fullmatch(rev) if isinstance(rev, str) else None
    if not m:
        raise err(f"identity revision {rev!r} must be a string like \"1.3\"")
    if int(m.group(1)) > U8 or int(m.group(2)) > U8:
        raise err(f"identity revision {rev!r}: major and minor must be 0..{U8}")
    product_name = ident.get("product_name", "NX-EIC202")
    if not isinstance(product_name, str):
        raise err("identity product_name must be a string")
    if len(product_name.encode("utf-8")) > PRODUCT_NAME_MAX:
        raise err(f"identity product_name {product_name!r} longer than {PRODUCT_NAME_MAX} bytes")

    asm = section(dev, "assemblies", "device.")
    asm_in = section(asm, "input", "device.assemblies.")
    asm_out = section(asm, "output", "device.assemblies.")
    asm_cfg = section(asm, "config", "device.assemblies.")
    w = "device.assemblies."
    in_size = get_int(asm_in, "size", 10, w + "input.", 1, AREA_MAX)
    out_size = get_int(asm_out, "size", 8, w + "output.", 1, AREA_MAX)

    def signals(key: str, size: int) -> tuple[Signal, ...]:
        items = doc.get(key)
        if items is None:
            items = []
        if not isinstance(items, list):
            raise err(f"'{key}' must be a list")
        out = []
        for i, it in enumerate(items):
            if not isinstance(it, dict):
                raise err(f"{key}[{i}] must be a mapping")
            sname = it.get("name")
            label = sname if isinstance(sname, str) and sname else f"{key}[{i}]"
            if not isinstance(sname, str) or not SIGNAL_NAME_RE.fullmatch(sname):
                raise err(f"{label}: name {sname!r} must match {SIGNAL_NAME_RE.pattern}")
            byte, bit = it.get("byte"), it.get("bit")
            if not _is_int(byte) or not 0 <= byte < size:
                raise err(f"{sname}: byte {byte!r} out of range 0..{size - 1} in {key}")
            if not _is_int(bit) or not 0 <= bit <= 7:
                raise err(f"{sname}: bit {bit!r} out of range 0..7")
            desc = it.get("desc", "")
            if not isinstance(desc, str):
                raise err(f"{sname}: desc must be a string")
            fixed = it.get("fixed")
            if "fixed" in it:
                if key != "inputs":
                    raise err(f"{sname}: 'fixed' is only allowed on inputs")
                if not _is_int(fixed) or fixed not in (0, 1):
                    raise err(f"{sname}: fixed must be 0 or 1, got {fixed!r}")
            out.append(Signal(name=sname, byte=byte, bit=bit, desc=desc, fixed=fixed))
        return tuple(out)

    inputs = signals("inputs", in_size)
    outputs = signals("outputs", out_size)

    seen_names: set[str] = set()
    for direction, sigs in (("inputs", inputs), ("outputs", outputs)):
        seen_bits: set[tuple[int, int]] = set()
        for s in sigs:
            if s.name in seen_names:
                raise err(f"{s.name}: duplicate signal name")
            seen_names.add(s.name)
            if (s.byte, s.bit) in seen_bits:
                raise err(f"{s.name}: duplicate bit {s.byte}.{s.bit} in {direction}")
            seen_bits.add((s.byte, s.bit))

    return Device(
        name=name,
        ip=ip,
        vendor_id=get_int(ident, "vendor_id", 47, "identity."),
        device_type=get_int(ident, "device_type", 12, "identity."),
        product_code=get_int(ident, "product_code", 1660, "identity."),
        rev_major=int(m.group(1)),
        rev_minor=int(m.group(2)),
        serial=get_int(ident, "serial", 0x12345678, "identity.", 0, U32),
        product_name=product_name,
        in_instance=get_int(asm_in, "instance", 100, w + "input.", 1, U16),
        in_size=in_size,
        out_instance=get_int(asm_out, "instance", 148, w + "output.", 1, U16),
        out_size=out_size,
        config_instance=get_int(asm_cfg, "instance", 199, w + "config.", 1, U16),
        input_only_hb=get_int(asm, "input_only_hb", 197, w, 1, U16),
        listen_only_hb=get_int(asm, "listen_only_hb", 198, w, 1, U16),
        inputs=inputs,
        outputs=outputs,
    )
