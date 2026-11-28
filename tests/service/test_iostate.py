FIXED = 4  # S_ESTOP_OK: fixed=1


def test_fixed_applied_at_start(env):
    _, shm, state = env
    assert shm.read_in()[0] & 0x10
    assert state.input_bits()[FIXED]


def test_fixed_bit_ignores_modbus(env):
    _, shm, state = env
    state.set_modbus_input(FIXED, False)
    assert shm.read_in()[0] & 0x10


def test_fixed_bit_ignores_override(env):
    _, shm, state = env
    state.set_override(FIXED, True, False)
    assert shm.read_in()[0] & 0x10


def test_modbus_value_reaches_shm(env):
    _, shm, state = env
    state.set_modbus_input(10, True)
    assert shm.read_in()[1] & 0x04
    state.set_modbus_input(10, False)
    assert not shm.read_in()[1] & 0x04


def test_override_wins_over_modbus(env):
    _, shm, state = env
    state.set_modbus_input(0, True)
    state.set_override(0, True, False)
    assert not shm.read_in()[0] & 1
    assert state.overrides() == {0: False}
    state.set_modbus_input(1, False)
    state.set_override(1, True, True)
    assert shm.read_in()[0] & 2


def test_override_release_restores_modbus_value(env):
    _, shm, state = env
    state.set_modbus_input(0, True)
    state.set_override(0, True, False)
    state.set_override(0, False)
    assert shm.read_in()[0] & 1
    assert state.overrides() == {}


def test_out_of_range_input_rejected(env):
    _, _, state = env
    import pytest
    with pytest.raises(IndexError):
        state.set_modbus_input(80, True)


def test_poll_outputs_reports_changes(env):
    writer, _, state = env
    assert state.poll_outputs() is False
    writer.write_out(b"\x81" + b"\0" * 7)
    assert state.poll_outputs() is True
    assert state.poll_outputs() is False
    bits = state.output_bits()
    assert len(bits) == 64 and bits[0] and bits[7] and not bits[1]
