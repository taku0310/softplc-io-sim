from pathlib import Path

import pytest

from vrio_service.iostate import IoState
from vrio_service.shm import SharedIo, create_for_test

CSV = Path(__file__).parents[2] / "generated" / "eic202-line1" / "modbus_map.csv"


@pytest.fixture
def env(tmp_path):
    path = str(tmp_path / "vrio-test")
    writer = create_for_test(path, in_size=10, out_size=8)
    shm = SharedIo.open(path, timeout_s=1.0)
    state = IoState(shm, CSV)
    yield writer, shm, state
    shm.close()
    writer.close()
