"""Check the shorter CPU and GPU gate bodies at minimum neighbor spacing."""
from itertools import product

import pytest

from shamaos.hardware import logic
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.register_timing import _GATE
from shamaos.model import Vec3
from shamaos.resource_accounting import native_cell_inventory
from test_logic_cells import BoundedRedstone


@pytest.mark.parametrize("name", sorted(logic.FOLDED_TEMPLATES))
def test_folded_template_retains_pins_and_timing_and_reduces_literal_blocks(name):
    base = logic.template_for(name, narrow=True, packed=True)
    cell = logic.template_for(name, narrow=True, packed=True, folded=True)
    assert cell.width < base.width and cell.depth <= base.depth
    assert cell.edge_triggered == base.edge_triggered
    assert cell.pins.keys() == base.pins.keys()
    assert min(abs(a.x-b.x) for a, b in product(cell.pins.values(), repeat=2) if a != b) >= 2
    origin = Vec3(0, 0, 0)
    states = _literal_states(cell.emitter(origin, name))
    assert all(0 <= p.x < cell.width and -cell.depth < p.z <= 0 for p in states)
    assert all(states[p] == logic.DUST for p in cell.pins.values())
    assert len(states) < len(_literal_states(base.emitter(origin, name)))
    report = native_cell_inventory({(name, True, True, True): 1})
    assert report["literal_unique_cell_blocks"] == len(states)


@pytest.mark.parametrize("name,op", [
    ("BUF", lambda a: a),
    ("XOR", lambda a,b: a ^ b),
    ("XNOR", lambda a,b: 1 - (a ^ b)),
    ("MUX", lambda a,b,s: b if s else a),
    ("NMUX", lambda a,b,s: 1 - (b if s else a)),
])
def test_all_changes_are_glitch_free_with_neighbors_switching_too(name, op):
    cell = logic.template_for(name, narrow=True, packed=True, folded=True)
    stride = cell.width + 1
    offsets = (-stride, 0, stride)
    model = BoundedRedstone(p for x in offsets for p in cell.emitter(Vec3(x,0,0), name))
    inputs = [cell.pins[k] for k in "ABS" if k in cell.pins]
    y = cell.pins["Y"]
    ticks = _GATE[name]

    def drive(bits):
        for x in offsets:
            for pin, bit in zip(inputs, bits, strict=True):
                model.set_pin(pin.offset(dx=x), 1 - bit if x else bit)

    pairs = list(product((0,1), repeat=len(inputs)))
    for before, after in product(pairs, repeat=2):
        drive(before)
        model.advance(16)
        drive(after)
        rows = model.advance(ticks+3)
        assert [int(bool(row[y.x,y.y,y.z])) for row in rows] == (
            [op(*before)] * (ticks-1) + [op(*after)] * 4)
        for pin, bit in zip(inputs, after, strict=True):
            assert all(bool(row[pin.x,pin.y,pin.z]) == bit for row in rows)


def _word(path, width=16):
    from test_partition_density import _read

    cells = {}
    for bit in range(width):
        for k, d, q in (("a", 10, 100), ("b", 30, 120), ("q", 200, 300)):
            cells[f"{k}{bit}"] = {"type": "$_DFF_P_", "connections": {
                "C": [2], "D": [d+bit], "Q": [q+bit]}}
        cells[f"xor{bit}"] = {"type": "$_XOR_", "connections": {
            "A": [100+bit], "B": [120+bit], "Y": [200+bit]}}
    return _read(path, cells, {
        "clk": {"direction": "input", "bits": [2]},
        "a": {"direction": "input", "bits": list(range(10, 10 + width))},
        "b": {"direction": "input", "bits": list(range(30, 30 + width))},
        "q": {"direction": "output", "bits": list(range(300, 300 + width))}})


def test_complete_word_fits_fewer_chunks_and_survives_replay(tmp_path, monkeypatch):
    from collections import Counter
    from hashlib import sha256
    from experiments.partition_placement.raised_exports.geometry_manifest import write_manifest
    from shamaos.hardware import logic_compaction
    from shamaos.hardware.partition_placement import PlacedCluster
    from shamaos.hardware.register_timing import analyze_register_timing
    from test_geometry_manifest_replay import REPLAY
    from test_inner_gate_placement import OPTIONS
    from test_leaf_density import _literal_paths
    from test_low_profile_wiring import _routed

    graph = _word(tmp_path, 8)
    with monkeypatch.context() as patch:
        patch.setattr(logic_compaction, "fold_root_leaf", lambda ctx, node: node)
        prior, before = _routed(graph, **OPTIONS)
    part, after = _routed(graph, **OPTIONS)
    assert part.plan == prior.plan and after < before
    assert part.placed.unique_blocks < prior.placed.unique_blocks
    tile, = part.placed.modules.values()
    assert tile.physical.folded_gates and tile.physical.folded_registers
    old_chunks, old_paths = _literal_paths(prior.placed)
    new_chunks, new_paths = _literal_paths(part.placed)
    assert (old_chunks, new_chunks) == (before, after)
    assert old_paths.keys() == new_paths.keys()
    assert sum(new_paths.values()) <= sum(old_paths.values())
    times = [analyze_register_timing(p.plan, p.placed, period_ticks=512) for p in (prior, part)]
    assert times[1]["minimum_period_ticks"] <= times[0]["minimum_period_ticks"]
    assert times[1]["registers"] == 24 and times[1]["hold_ok"] and times[1]["setup_ok"]
    counts = part.native_cell_counts()
    assert counts["cells"] == 32
    leaf = PlacedCluster(**{k: getattr(part.placed, k) for k in PlacedCluster.__dataclass_fields__})
    path = tmp_path / "word.json.gz"
    write_manifest(path, leaf, provenance={"scope": "test-only"})
    doc = REPLAY.read_manifest(path, sha256(path.read_bytes()).hexdigest())
    restored = REPLAY.restore_manifest(doc)
    assert Counter(restored.iter_placements()) == Counter(leaf.iter_placements())
    assert _literal_paths(restored) == (after, new_paths)
    bad, = doc["modules"]
    bad["physical"]["folded_gates"] = 1
    with pytest.raises(ValueError, match="complete physical netlist"):
        REPLAY.restore_manifest(doc)


def test_smaller_geometry_is_rejected_when_its_clock_path_is_slower(tmp_path, monkeypatch):
    from shamaos.hardware import logic_compaction
    from test_inner_gate_placement import OPTIONS
    from test_low_profile_wiring import _routed

    calls = []
    def reject(plan, before, after):
        calls.append(after.unique_blocks)
        return False
    monkeypatch.setattr(logic_compaction, "_clock_fit", reject)
    part, _ = _routed(_word(tmp_path, 8), **OPTIONS)
    tile, = part.placed.modules.values()
    assert calls and all(n < part.placed.unique_blocks for n in calls)
    assert not tile.physical.folded_gates and not tile.physical.folded_registers
