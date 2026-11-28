import pathlib
import textwrap

import pytest

from vrio_gen.model import Device, IoListError, Signal, load_device

ROOT = pathlib.Path(__file__).resolve().parents[2]

MINIMAL = """
device:
  name: dev1
  ip: 192.168.250.1
inputs:
  - {byte: 0, bit: 0, name: S_A}
outputs:
  - {byte: 0, bit: 0, name: Y_A}
"""


def write(tmp_path, text):
    p = tmp_path / "io.yaml"
    p.write_text(textwrap.dedent(text), encoding="utf-8")
    return p


def test_defaults_are_nx_eic202(tmp_path):
    d = load_device(write(tmp_path, MINIMAL))
    assert isinstance(d, Device)
    assert (d.name, d.ip) == ("dev1", "192.168.250.1")
    assert d.vendor_id == 47
    assert d.device_type == 12
    assert d.product_code == 1660
    assert (d.rev_major, d.rev_minor) == (1, 3)
    assert d.serial == 0x12345678
    assert d.product_name == "NX-EIC202"
    assert (d.in_instance, d.in_size) == (100, 10)
    assert (d.out_instance, d.out_size) == (148, 8)
    assert d.config_instance == 199
    assert d.input_only_hb == 197
    assert d.listen_only_hb == 198
    assert d.inputs == (Signal(name="S_A", byte=0, bit=0),)
    assert d.outputs == (Signal(name="Y_A", byte=0, bit=0),)


def test_explicit_identity_and_assemblies(tmp_path):
    d = load_device(write(tmp_path, """
        device:
          name: dev1
          ip: 10.0.0.5
          identity: {vendor_id: 1, device_type: 2, product_code: 3, revision: "2.7", serial: 0x10, product_name: "X"}
          assemblies: {input: {instance: 101, size: 4}, output: {instance: 102, size: 2}, config: {instance: 103}, input_only_hb: 104, listen_only_hb: 105}
        inputs:
          - {byte: 3, bit: 7, name: S_A, desc: "d", fixed: 1}
        outputs: []
    """))
    assert (d.vendor_id, d.device_type, d.product_code) == (1, 2, 3)
    assert (d.rev_major, d.rev_minor, d.serial, d.product_name) == (2, 7, 0x10, "X")
    assert (d.in_instance, d.in_size, d.out_instance, d.out_size) == (101, 4, 102, 2)
    assert (d.config_instance, d.input_only_hb, d.listen_only_hb) == (103, 104, 105)
    assert d.inputs[0] == Signal(name="S_A", byte=3, bit=7, desc="d", fixed=1)


def test_duplicate_name_rejected(tmp_path):
    p = write(tmp_path, """
        device: {name: dev1, ip: 192.168.250.1}
        inputs:
          - {byte: 0, bit: 0, name: S_A}
          - {byte: 0, bit: 1, name: S_A}
        outputs: []
    """)
    with pytest.raises(IoListError, match="S_A"):
        load_device(p)


def test_duplicate_name_across_directions_rejected(tmp_path):
    p = write(tmp_path, """
        device: {name: dev1, ip: 192.168.250.1}
        inputs:
          - {byte: 0, bit: 0, name: SAME}
        outputs:
          - {byte: 0, bit: 0, name: SAME}
    """)
    with pytest.raises(IoListError, match="SAME"):
        load_device(p)


def test_duplicate_bit_rejected(tmp_path):
    p = write(tmp_path, """
        device: {name: dev1, ip: 192.168.250.1}
        inputs:
          - {byte: 0, bit: 0, name: S_A}
          - {byte: 0, bit: 0, name: S_B}
        outputs: []
    """)
    with pytest.raises(IoListError, match="S_B"):
        load_device(p)


def test_same_bit_in_other_direction_allowed(tmp_path):
    load_device(write(tmp_path, MINIMAL))


def test_byte_out_of_range_rejected(tmp_path):
    p = write(tmp_path, """
        device: {name: dev1, ip: 192.168.250.1}
        inputs:
          - {byte: 10, bit: 0, name: S_A}
        outputs: []
    """)
    with pytest.raises(IoListError, match="S_A"):
        load_device(p)


def test_output_byte_out_of_range_uses_output_size(tmp_path):
    p = write(tmp_path, """
        device: {name: dev1, ip: 192.168.250.1}
        inputs: []
        outputs:
          - {byte: 8, bit: 0, name: Y_A}
    """)
    with pytest.raises(IoListError, match="Y_A"):
        load_device(p)


def test_bit_out_of_range_rejected(tmp_path):
    p = write(tmp_path, """
        device: {name: dev1, ip: 192.168.250.1}
        inputs:
          - {byte: 0, bit: 8, name: S_A}
        outputs: []
    """)
    with pytest.raises(IoListError, match="S_A"):
        load_device(p)


@pytest.mark.parametrize("bad", ["1ABC", "A-B", "A B", "", "日本"])
def test_invalid_name_rejected(tmp_path, bad):
    p = write(tmp_path, f"""
        device: {{name: dev1, ip: 192.168.250.1}}
        inputs:
          - {{byte: 0, bit: 0, name: "{bad}"}}
        outputs: []
    """)
    with pytest.raises(IoListError):
        load_device(p)


def test_fixed_only_on_inputs(tmp_path):
    p = write(tmp_path, """
        device: {name: dev1, ip: 192.168.250.1}
        inputs: []
        outputs:
          - {byte: 0, bit: 0, name: Y_A, fixed: 1}
    """)
    with pytest.raises(IoListError, match="Y_A"):
        load_device(p)


@pytest.mark.parametrize("bad", [2, -1, "1", True])
def test_fixed_must_be_0_or_1(tmp_path, bad):
    p = write(tmp_path, f"""
        device: {{name: dev1, ip: 192.168.250.1}}
        inputs:
          - {{byte: 0, bit: 0, name: S_A, fixed: {bad!r}}}
        outputs: []
    """.replace("True", "true"))
    with pytest.raises(IoListError, match="S_A"):
        load_device(p)


@pytest.mark.parametrize("bad", ["Dev1", "-dev", "dev_1", "", "dev 1"])
def test_invalid_device_name_rejected(tmp_path, bad):
    p = write(tmp_path, MINIMAL.replace("name: dev1", f'name: "{bad}"'))
    with pytest.raises(IoListError, match="a-z0-9"):
        load_device(p)


def test_invalid_ip_rejected(tmp_path):
    p = write(tmp_path, MINIMAL.replace("192.168.250.1", "999.1.1.1"))
    with pytest.raises(IoListError, match="ip"):
        load_device(p)


def test_invalid_revision_rejected(tmp_path):
    p = write(tmp_path, """
        device:
          name: dev1
          ip: 192.168.250.1
          identity: {revision: "abc"}
        inputs: []
        outputs: []
    """)
    with pytest.raises(IoListError, match="revision"):
        load_device(p)


def test_missing_device_section_rejected(tmp_path):
    with pytest.raises(IoListError):
        load_device(write(tmp_path, "inputs: []\noutputs: []\n"))


def test_error_message_contains_filename(tmp_path):
    p = write(tmp_path, "device: {name: dev1}\n")
    with pytest.raises(IoListError, match="io.yaml"):
        load_device(p)


def test_sample_yaml_loads():
    d = load_device(ROOT / "io_list" / "sample.yaml")
    assert d.name == "eic202-line1"
    assert d.ip == "192.168.250.1"
    assert len(d.inputs) >= 6 and len(d.outputs) >= 4
    assert sum(1 for s in d.inputs if s.fixed == 1) == 1
