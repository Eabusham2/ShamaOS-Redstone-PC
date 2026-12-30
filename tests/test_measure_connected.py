"""Whole-board measurement uses the production pins, shell, and clock checks."""

import json
from pathlib import Path

import pytest

from shamaos import machine_build as machine
from shamaos.hardware.partition_placement import PlacementError
from shamaos.model import Vec3
from tools import measure_connected as tool
from test_machine_build import CHILD, SHELL, _tiny, _logic


def _study(tmp_path):
    source = tmp_path / "pipeline.json"
    source.write_bytes(CHILD.read_bytes())
    return tool.Study(tmp_path, "balanced", tool.generator.load_config(tool.ROOT/"configs/default.toml"),
                      {"u_pipeline": ("pipeline", source)}, SHELL, SHELL, SHELL, {}, "1"*64)


def test_relay_placement_requires_full_fresh_audit(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "RESERVE", 0)
    original = _study(tmp_path)
    report = original.measure_one("u_pipeline")
    assert report["clock_receivers"] == report["registers"] == 2
    assert not report["connected"] and not report["in_game_verified"]
    receipt = tmp_path/"transfer.json"
    original.save_receipts(receipt)

    def unexpected(*args, **kwargs):
        pytest.fail("the completed geometry should be re-audited without a new placement")
    monkeypatch.setattr(tool,"place_component",unexpected)
    fresh = _study(tmp_path)
    fresh.key = "2"*64
    fresh.load_receipts([receipt])
    checks = []
    real = tool.cp.seal_placement
    def audit(**kwargs):
        checks.append(kwargs["artifact"])
        return real(**kwargs)
    monkeypatch.setattr(tool.cp, "seal_placement", audit)
    assert fresh.measure_one("u_pipeline") == report
    assert len(checks) == 1
    checks[0].write_bytes(b"changed geometry")
    with pytest.raises(ValueError, match="changed"):
        fresh.measure_one("u_pipeline")
    assert not list(tmp_path.rglob("level.dat"))


@pytest.mark.parametrize("damage", ["missing", "wrong-map", "bad-options", "unknown-emitter", "outside"])
def test_relay_refuses_wrong_placement_inputs(tmp_path, monkeypatch, damage):
    monkeypatch.setattr(tool, "RESERVE", 0)
    original = _study(tmp_path)
    original.pins("u_pipeline")
    receipt = tmp_path/"transfer.json"
    row = original.receipts["u_pipeline"]
    if damage == "wrong-map":
        row["map"] = "7"*64
    elif damage == "bad-options":
        row["options"]["port_budget"] = 8
    elif damage == "unknown-emitter":
        row["emitter"].clear()
    elif damage == "outside":
        row["artifact"] = "../elsewhere"
    original.save_receipts(receipt)
    if damage == "missing":
        record = json.loads(receipt.read_bytes())
        del record["parts"]["u_pipeline"]
        receipt.write_text(json.dumps(record))
    fresh = _study(tmp_path)
    with pytest.raises(ValueError, match="invalid measurement|incompatible map|moved component"):
        fresh.load_receipts([receipt])
        fresh.pins("u_pipeline")


def test_equivalent_checkpoint_directories_still_require_exact_plan_and_geometry(tmp_path, monkeypatch):
    import shutil
    monkeypatch.setattr(tool, "RESERVE", 0)
    original = _study(tmp_path)
    expected = original.measure_one("u_pipeline")
    left, right = tmp_path/"left.json", tmp_path/"right.json"
    original.save_receipts(left)
    row = original.receipts["u_pipeline"]
    other = "2"*64
    shutil.copytree(tmp_path/"parts"/original.key, tmp_path/"parts"/other)
    row["producer"] = other
    for key in ("graph_plan","artifact"):
        row[key] = row[key].replace(original.key, other)
    original.save_receipts(right)
    for pair in ([left,right],[right,left]):
        fresh = _study(tmp_path)
        fresh.load_receipts(pair)
        assert fresh.measure_one("u_pipeline") == expected
    for key in ("sha256","plan_sha256"):
        previous = row[key]
        row[key] = "a"*64
        original.save_receipts(right)
        with pytest.raises(ValueError,match="conflicting component"):
            _study(tmp_path).load_receipts([left,right])
        row[key] = previous
    original.save_receipts(right)
    (tmp_path/row["graph_plan"]).write_bytes(b"changed")
    fresh = _study(tmp_path)
    fresh.load_receipts([left,right])
    with pytest.raises(ValueError, match="changed"):
        fresh.measure_one("u_pipeline")


def test_named_trial_rewires_every_pin_and_refuses_unknown_layout(tmp_path, monkeypatch):
    _tiny(tmp_path,monkeypatch)
    with machine.machine_factory(tmp_path/"build",reserve_bytes=0,progress=lambda *a,**k:None) as factory:
        logic = _logic(factory, tmp_path)
        child = dict(logic.partitions)["u_pipeline"]
        source = Path(logic.shell.source["path"])
        settings = dict(origin=Vec3(0,-56,0),minimum_y=-60)
        result = machine.connect_components({"u_pipeline":child}, source, layouts=["ordered"], **settings)
        assert result.shell.source["layout"] == "ordered"
        assert result.shell.wiring.timing["registers"] >= 2
        assert len(result.shell.physical.nets) == len(logic.shell.physical.nets)
        with pytest.raises(PlacementError,match="no connected machine"):
            machine.connect_components({"u_pipeline":child},source,layouts=["typo"],**settings)
        with pytest.raises(ValueError,match="floorplan"):
            machine.connect_components({"u_pipeline":child},source,layouts=[],**settings)
    assert not list(tmp_path.rglob("level.dat"))
