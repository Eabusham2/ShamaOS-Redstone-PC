"""The smaller temporary format must preserve the full, ordered state comparison."""
from io import BytesIO
from types import SimpleNamespace

import pytest

from shamaos import literal_union as union
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.model import Placement, Vec3


def test_packed_runs_keep_exact_cross_region_duplicates_and_conflicts(tmp_path):
    points = [Placement(Vec3(i-2305, 319, -513), DUST if i%10 else repeater("east"), "bus")
              for i in range(5000)]
    blocks = [*points[::-1], *points[::9], *points[::17]]
    opts = dict(temporary_parent=tmp_path, run_records=320, merge_fan_in=3)
    original = union.literal_union(blocks, **opts)
    assert union.literal_union(blocks, packed=True, **opts) == original
    assert original["literal_unique_blocks"] == 5000 and original["intermediate_merge_passes"] >= 2
    with pytest.raises(ValueError, match="incompatible blocks"):
        union.literal_union([*blocks, Placement(points[0].pos, SUPPORT, "collision")], packed=True, **opts)
    assert not list(tmp_path.iterdir())


def test_packed_partial_pages_round_trip_and_detect_corruption(tmp_path, monkeypatch):
    path = tmp_path / "run"
    rows = [union.RECORD.pack(i, i%4) for i in range(1+2*union._BATCH)]
    union._write_run(path, iter(rows), True)
    b = path.read_bytes()
    assert len(b) < union.RECORD.size*len(rows)//4
    assert list(union._packed_records(BytesIO(b))) == rows
    for bad in [b[:1], b[:19], b[:-1], b[:-1] + bytes([b[-1]^1])]:
        with pytest.raises(ValueError):
            list(union._packed_records(BytesIO(bad)))
    monkeypatch.setattr(union.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(OSError, match="temporary disk"):
        union._write_run(path, rows, True)
