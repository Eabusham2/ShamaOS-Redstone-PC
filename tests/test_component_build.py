"""Tiny mapped fixture only. No synthesis, world files or runtime."""
import json
from pathlib import Path

import pytest

from shamaos import bounded_checkpoint as checkpoint, placement_restart as restart
from shamaos.component_build import place_component


@pytest.fixture
def component(tmp_path):
    source = (Path(__file__).resolve().parents[1] /
              "experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json")
    mapped = tmp_path / "pipeline.json"
    mapped.write_bytes(source.read_bytes())
    return dict(mapped=mapped, top="pipeline", directory=tmp_path / "component",
                port_budget=2, reserve_bytes=0)


def _stop(stage, **fields):
    if stage == "checkpoint":
        raise InterruptedError


def test_resume_restores_root_and_returns_reusable_sealing_inputs(component, monkeypatch, tmp_path):
    component.update(surface_y=-55, maximum_y=260, stacked_logic=True)
    directory = component["directory"]
    with pytest.raises(InterruptedError):
        place_component(**component, progress=_stop)
    receipt = json.loads((directory / "component.json").read_bytes())
    assert receipt["frontier_sha256"] == checkpoint.sha(directory / "placement/frontier.json")
    assert receipt["complete_sha256"] is None
    seen = []
    inputs = place_component(**component, progress=lambda stage, **fields: seen.append(stage))
    assert "restored" in seen and "placed" not in seen
    assert (inputs["surface_y"], inputs["maximum_y"]) == (-55, 260)
    assert inputs["mapped_sha256"] == checkpoint.sha(component["mapped"])
    assert inputs["graph_plan_sha256"] == checkpoint.sha(inputs["graph_plan"])
    assert inputs["expected_sha256"] == checkpoint.sha(inputs["artifact"])
    assert inputs["emitter_source_sha256"] == checkpoint.emitter_source_pins()
    identity = json.loads((directory / "placement/complete.json").read_bytes())["identity"]
    assert all(identity[key] for key in ("compact_wiring", "compact_io", "group_port_nets",
                                         "clock_only_padding", "shorter_row", "stacked_logic"))
    part = checkpoint.seal_placement(**inputs, cache=tmp_path / "seal")
    assert -55 < part.bounds.min.y <= part.bounds.max.y <= 260
    assert not list(tmp_path.rglob("level.dat"))

    def unexpected(*args, **kwargs):
        pytest.fail("a completed build must reuse the verified files")

    monkeypatch.setattr(restart, "prepare_plan", unexpected)
    monkeypatch.setattr(restart, "place_saved_plan", unexpected)
    assert place_component(**component) == inputs


def test_completed_build_rejects_changed_sources_policies_and_payloads(component, monkeypatch):
    inputs = place_component(**component, compact_io=False, compact_wiring=False)
    component.update(compact_io=False, compact_wiring=False)
    directory = component["directory"]
    for override in (dict(top="other"), dict(port_budget=None), dict(surface_y=-60), dict(maximum_y=319),
                     dict(stacked_logic=True), dict(compact_io=True), dict(compact_wiring=True)):
        with pytest.raises(ValueError, match="source, map or policy"):
            place_component(**{**component, **override})
    for path in (inputs["mapped"], inputs["graph_plan"], inputs["artifact"], directory / "plan/plan.json",
                 directory / "placement/frontier.json", directory / "placement/complete.json"):
        data = path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        with pytest.raises(ValueError, match="changed"):
            place_component(**component)
        path.write_bytes(data)
    pins = inputs["emitter_source_sha256"].copy()
    pins["model.py"] = "a" * 64
    monkeypatch.setattr(checkpoint, "emitter_source_pins", lambda: pins)
    with pytest.raises(ValueError, match="source, map or policy"):
        place_component(**component)


def test_untrusted_frontier_cannot_repin_its_own_payload(component):
    directory = component["directory"]
    with pytest.raises(InterruptedError):
        place_component(**component, progress=_stop)
    index = directory / "placement/frontier.json"
    original = index.read_bytes()
    data = json.loads(original)
    record, = data["roots"].values()
    artifact = Path(record["path"])
    artifact.write_bytes(b"x" * record["bytes"])
    record["sha256"] = checkpoint.sha(artifact)
    index.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="pinned component"):
        place_component(**component)
    index.write_bytes(original)
    with pytest.raises(ValueError, match="pinned component"):
        place_component(**component)
    (directory / "component.json").unlink()
    with pytest.raises(ValueError, match="trusted receipt"):
        place_component(**component)


def test_later_interruption_restores_only_committed_subtrees(component, monkeypatch):
    place, save = restart.place_saved_plan, restart._save_json
    monkeypatch.setattr(restart, "place_saved_plan", lambda **kw: place(**kw, checkpoint_leaves=1))
    checkpoints = []

    def interrupted(path, data, reserve):
        if path.name == "component.json" and data["frontier"]:
            checkpoints.append(json.loads(data["frontier"]))
            if len(checkpoints) == 2:
                raise InterruptedError
        save(path, data, reserve)

    with monkeypatch.context() as patch:
        patch.setattr(restart, "_save_json", interrupted)
        with pytest.raises(InterruptedError):
            place_component(**component)
    index = component["directory"] / "placement/frontier.json"
    assert json.loads(index.read_bytes()) == checkpoints[1]
    retained = []
    place_component(**component, progress=lambda stage, **fields:
                    retained.extend(fields["retained_roots"]) if stage == "plan" else None)
    assert retained == [int(k) for k in checkpoints[0]["roots"]]


@pytest.mark.parametrize("pin", ["plan_sha256", "frontier_sha256", "complete_sha256"])
def test_interruption_between_file_publication_and_receipt(component, monkeypatch, pin):
    save = restart._save_json
    directory = component["directory"]

    def interrupted(path, data, reserve):
        if path.name == "component.json" and data[pin] is not None:
            raise InterruptedError
        save(path, data, reserve)

    with monkeypatch.context() as patch:
        patch.setattr(restart, "_save_json", interrupted)
        with pytest.raises(InterruptedError):
            place_component(**component)
    result = place_component(**component)
    assert checkpoint.sha(result["artifact"]) == result["expected_sha256"]
    assert list(directory.rglob(".interrupted-*"))


def test_invalid_settings_cannot_create_a_receipt(component):
    for settings in (dict(maximum_y=True), dict(surface_y=285), dict(port_budget=0), dict(port_budget=129),
                     dict(compact_io=1), dict(dense_logic=1), dict(reserve_bytes=-1)):
        with pytest.raises(ValueError, match="invalid component"):
            place_component(**{**component, **settings})
    assert not component["directory"].exists()


def test_dense_logic_receipt_resumes_only_with_identical_grouping_and_wiring(component, tmp_path):
    component.update(dense_logic=True, stacked_logic=True, packed_geometry=True)
    with pytest.raises(InterruptedError):
        place_component(**component, progress=_stop)
    directory = component["directory"]
    assert json.loads((directory / "plan/plan.json").read_bytes())["dense_groups"] is True
    assert json.loads((directory / "placement/frontier.json").read_bytes())["identity"]["dense_logic"] is True
    with pytest.raises(ValueError, match="source, map or policy"):
        place_component(**{**component, "dense_logic": False})
    stages = []
    inputs = place_component(**component, progress=lambda stage, **kw: stages.append(stage))
    assert "restored" in stages
    part = checkpoint.seal_placement(**inputs, cache=tmp_path / "dense-seal", reuse_geometry=True,
                                     period_ticks=512)
    try:
        timing = part.register_timing()
        assert timing["complete"] and timing["hold_ok"] and timing["registers"] == 2
        assert timing["setup_ok"] and timing["clock_period_ok"]
        assert part.bounds.min.y == -60 and part.bounds.max.y <= 285
    finally:
        part.close()


def test_stacked_rows_are_receipted_and_rechecked_on_resume(component, tmp_path):
    component.update(dense_logic=True, native_layout=True, localize=True, stacked_rows=True,
                     stacked_logic=True, packed_geometry=True)
    with pytest.raises(InterruptedError):
        place_component(**component, progress=_stop)
    tree = component["directory"]
    record = json.loads((tree/"placement/frontier.json").read_bytes())
    assert record["identity"]["stacked_rows"]
    assert json.loads((tree/"plan/plan.json").read_bytes())["localize"]
    for key in ("stacked_rows","localize"):
        with pytest.raises(ValueError, match="source, map or policy"):
            place_component(**{**component,key:False})
    pins = place_component(**component)
    part = checkpoint.seal_placement(**pins,cache=tmp_path/"index",reuse_geometry=True,
                                     period_ticks=2048)
    try:
        timing = part.register_timing()
        assert timing["registers"]==2 and timing["complete"] and timing["clock_period_ok"]
        assert timing["hold_ok"] and timing["setup_ok"]
        assert len({p.pos for p in part.iter_placements()}) == part.circuit_blocks
    finally:
        part.close()
