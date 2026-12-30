"""Routed native register handoffs, mapped control priorities and exact replay."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from itertools import product
import pickle

import pytest

from experiments.partition_placement.raised_exports.geometry_manifest import write_manifest
from shamaos import bounded_checkpoint as checkpoint
from shamaos.hardware import register_pair
from shamaos.hardware.logic import oriented_template, template_for
from shamaos.hardware.memory import DUST, repeater
from shamaos.hardware.partition_placement import PlacedCluster, translate_tile
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import input_clock_loads, iter_net_delays, iter_route_delays
from shamaos.model import Vec3
from shamaos.resource_accounting import native_cell_inventory
from test_dense_routes import _literal
from test_geometry_manifest_replay import REPLAY
from test_inner_gate_placement import OPTIONS
from test_leaf_density import _literal_paths
from test_low_profile_wiring import _routed
from test_mchprs_runtime import run_case
from test_partition_density import _read


def _word(tmp_path, *, width=4, kind="MUX", feedback="A", extra=False):
    """Use original scalar Yosys pins. Lower enabled families in Graph.read."""
    cells = {}
    sequential = kind.startswith("$_")
    ports = {"clk": {"direction": "input", "bits": [2]},
             "d": {"direction": "input", "bits": list(range(10, 10+width))},
             "en": {"direction": "input", "bits": [210] if sequential else list(range(210, 210+width))},
             "q": {"direction": "output", "bits": list(range(100, 100+width))}}
    if extra:
        ports["nq"] = {"direction": "output", "bits": list(range(410, 410+width))}
    if kind.startswith("$_SDFF"):
        ports["rst"] = {"direction": "input", "bits": [3]}
    for i in range(width):
        q, d, e, y = 100+i, 10+i, 210+i, 310+i
        if sequential:
            clocked = {"C": [2], "D": [d], "Q": [q], "E": [210]}
            if "rst" in ports:
                clocked["R"] = [3]
            cells[f"reg{i:02d}"] = {"type": kind, "connections": clocked}
            continue
        cells[f"reg{i:02d}"] = {"type": "$_DFF_P_", "connections": {"D": [y], "Q": [q], "C": [2]}}
        gate = {"A": [q], "B": [d], "S": [e], "Y": [y]}
        if kind in ("AO21", "AO22"):
            gate = {"A": [q], "B": [e], "C": [d], "Y": [y]}
            if kind == "AO22":
                gate["D"] = ["1"]
        if feedback == "B":
            gate["A"], gate["B"] = gate["B"], gate["A"]
        cells[f"gate{i:02d}"] = {"type": kind, "connections": gate}
        if extra:
            cells[f"sink{i:02d}"] = {"type": "$_NOT_", "connections": {"A": [q], "Y": [410+i]}}
    return _read(tmp_path, cells, ports)


def _compare(graph, monkeypatch):
    # Keep all other native-layout candidates in both assignments.
    with monkeypatch.context() as disabled:
        disabled.setattr(register_pair, "pair_trials", lambda *_: ())
        before, old_chunks = _routed(graph, native=True, **OPTIONS)
    after, new_chunks = _routed(graph, native=True, **OPTIONS)
    assert before.plan == after.plan
    assert new_chunks <= old_chunks and after.placed.unique_blocks < before.placed.unique_blocks
    assert after.bounds.size.x <= before.bounds.size.x and after.bounds.size.z <= before.bounds.size.z
    first, last = [analyze_register_timing(p.plan, p.placed, period_ticks=256) for p in (before, after)]
    assert last["complete"] and last["setup_ok"] and last["hold_ok"]
    assert last["minimum_clock_period_ticks"] <= first["minimum_clock_period_ticks"]
    assert input_clock_loads(after.plan, after.placed)["clk", 0][1] == first["registers"]
    assert len(list(iter_route_delays(after.plan, after.placed))) == after.plan["summary"]["original_sink_uses"]
    return after


def _check_cells(part):
    tile, = part.placed.modules.values()
    tile.physical.check_poses()
    cells = {}
    for name, base in tile.physical.cell_origins.items():
        template = tile.physical.cell_template(name)
        for block in template.emitter(base, name):
            assert block.pos not in cells, (block.pos, name, cells.get(block.pos))
            cells[block.pos] = name
    counts = part.native_cell_counts()
    assert counts["cells"] == part.graph.cell_count
    assert counts["literal_cell_placements"] == counts["literal_unique_cell_blocks"] == len(cells)
    states = _literal(tile)
    assert len(states) == part.placed.unique_blocks
    assert len(_literal(translate_tile(tile, Vec3(-71, 14, -125)))) == len(states)
    for net in tile.physical.nets:
        if net.bit in tile.tracks or not register_pair.is_pair_route(tile.physical, net):
            continue
        paths = tuple(iter_net_delays(tile, net))
        assert tuple(path.sink for path in paths) == net.sinks
        for path in paths:
            if path.sink.name.startswith("port:"):
                assert path.ticks >= 2
            else:
                assert path.ticks == 1
                assert states[path.source.pos.offset(dx=1)] == repeater("east")
    return tile


def _exercise(part, kind, feedback="A"):
    start = part.bounds.min
    shifted = part.translated(Vec3(24-start.x, 16-start.y, 32-start.z))
    width = len(shifted.output_ports["q"])
    mask = (1 << width)-1
    pins = lambda groups: {f"{name}:{i}": p for name, points in groups.items() for i,p in enumerate(points)}
    inputs, outputs = pins(shifted.input_ports), pins(shifted.output_ports)
    ticks = input_clock_loads(shifted.plan, shifted.placed)["clk", 0][0] + 64
    value = 0

    def bus(name, number):
        return {f"{name}:{i}": bool(number >> i & 1) for i in range(len(shifted.input_ports[name]))}

    def state():
        return {f"{name}:{i}": bool(value >> i & 1) != (name == "nq")
                for name in shifted.output_ports for i in range(width)}

    steps = []
    for data, enable, reset in product((0, mask, mask//3, mask-mask//3), (0, mask, mask//3, mask-mask//3),
                                       (0, 1) if "rst" in shifted.input_ports else (0,)):
        drive = bus("d", data) | bus("en", enable)
        if "rst" in shifted.input_ports:
            drive.update(bus("rst", reset))
        steps.append(dict(ticks=ticks, drive=drive, expect=state(), continuous=True))
        if kind.startswith("$_"):
            if reset and (kind.startswith("$_SDFFE_") or enable & 1):
                value = 0
            elif enable & 1:
                value = data
        elif kind in ("MUX", "NMUX"):
            take = enable if feedback == "A" else mask ^ enable
            value = (data & take) | (value & ~take)
            if kind == "NMUX":
                value ^= mask
        else:
            value = data | (value & enable)
        steps.extend([dict(ticks=ticks, drive={"clk:0": True}, expect=state()),
                      dict(ticks=ticks, drive=bus("d", mask ^ data) | bus("en", mask ^ enable),
                           expect=state(), continuous=True),
                      dict(ticks=ticks, drive={"clk:0": False}, expect=state(), continuous=True)])
    report = run_case(shifted.iter_placements(), inputs, outputs, steps, initial_ticks=ticks*2)
    assert not report["has_pending_ticks_after_scenario"]


@pytest.mark.parametrize("kind,feedback", tuple(product(("MUX", "NMUX", "AO21", "AO22"), ("A", "B"))))
def test_private_mux_feedback_and_export_are_separate_verified_paths(tmp_path, monkeypatch, kind, feedback):
    part = _compare(_word(tmp_path, kind=kind, feedback=feedback), monkeypatch)
    assert part.placed.packing["register_pairs"] == 4
    _check_cells(part)
    _exercise(part, kind, feedback)


@pytest.mark.parametrize("kind,width", [("$_DFFE_PP_", 8), ("$_SDFFCE_PP0P_", 2)])
def test_yosys_enable_and_enable_priority_reset_preserve_every_nand(tmp_path, monkeypatch, kind, width):
    graph = _word(tmp_path, kind=kind, width=width)
    part = _compare(graph, monkeypatch)
    tile = _check_cells(part)
    assert list(tile.physical.cell_poses.values()).count("return10") == width
    assert sum(g["cell_type"] == "$_NAND_" for g in graph.entities if g["kind"] == "cell") >= 3*width
    _exercise(part, kind)


def test_busy_q_keeps_its_original_trunk_and_only_y_to_d_takes_the_diode(tmp_path, monkeypatch):
    graph = _word(tmp_path, width=1, extra=True)
    part = _compare(graph, monkeypatch)
    tile = _check_cells(part)
    assert part.placed.packing["register_pair_mode"] == "forward"
    assert 100 in tile.tracks and len(next(n.sinks for n in tile.physical.nets if n.bit == 100)) == 3
    assert 310 not in tile.tracks
    _exercise(part, "MUX")


def test_reset_priority_and_reference_mode_do_not_require_pairing(tmp_path):
    graph = _word(tmp_path, width=1, kind="$_SDFFE_PP0P_")
    reference, _ = _routed(graph, **OPTIONS)
    assert "register_pair_mode" not in reference.placed.packing
    trial, _ = _routed(graph, native=True, **OPTIONS)
    assert trial.plan == reference.plan
    _exercise(trial, "$_SDFFE_PP0P_")


@pytest.mark.parametrize("pose", ("return4", "return6", "return7", "return8", "return10"))
def test_registered_return_keeps_seven_tick_q_setup_and_hold_contract(pose):
    cell = oriented_template("DFF", True, True, True, pose)
    regular = template_for("DFF")
    assert (cell.setup_ticks, cell.hold_ticks, cell.minimum_clock_half_period) == (
        regular.setup_ticks, regular.hold_ticks, regular.minimum_clock_half_period)
    root = Vec3(16, 12, 24)
    blocks = list(cell.emitter(root, "pair"))
    assert native_cell_inventory({("DFF", True, True, True, pose): 1})["literal_cell_placements"] == len(blocks)
    pins = {k: root.offset(p.x, p.y, p.z) for k,p in cell.pins.items()}
    out = pins.pop("Q")
    steps = []
    for high in (True, False, True, False):
        steps.extend([
            dict(ticks=cell.setup_ticks, drive={"D": high}, expect={"Q": not high}, continuous=True),
            dict(ticks=cell.hold_ticks, drive={"C": True}, expect={"Q": not high}, continuous=True),
            dict(ticks=7-cell.hold_ticks, drive={"D": not high}, expect={"Q": high}),
            dict(ticks=cell.minimum_clock_half_period-7, expect={"Q": high}, continuous=True),
            dict(ticks=cell.minimum_clock_half_period, drive={"C": False}, expect={"Q": high}, continuous=True),
        ])
    report = run_case(blocks, pins, {"Q": out}, steps, initial_ticks=32, capture_trace=True)
    trace = report["traces"]["Q"]
    for base in range(0, len(trace), cell.setup_ticks + 2*cell.minimum_clock_half_period):
        assert trace[base+cell.setup_ticks+5] != trace[base+cell.setup_ticks+6]


def test_manifest_chunk_archive_and_component_seal_roundtrip(tmp_path):
    part, _ = _routed(_word(tmp_path, feedback="B"), native=True, **OPTIONS)
    assert part.placed.packing["register_pairs"] == 4
    leaf = PlacedCluster(**{k: getattr(part.placed, k) for k in PlacedCluster.__dataclass_fields__})
    path = tmp_path / "pair.json.gz"
    write_manifest(path, leaf, provenance={"scope": "test-only"})
    doc = REPLAY.read_manifest(path, checkpoint.sha(path))
    restored = REPLAY.restore_manifest(doc)
    assert Counter(restored.iter_placements()) == Counter(leaf.iter_placements())
    assert _literal_paths(restored) == _literal_paths(leaf)
    artifact = tmp_path / "pair.pickle"
    artifact.write_bytes(pickle.dumps(part, protocol=5))
    pins = checkpoint.emitter_source_pins()
    assert "hardware/register_pair.py" in pins
    sealed = checkpoint.seal_partition(
        artifact, expected_sha256=checkpoint.sha(artifact), mapped=part.graph.source["path"],
        mapped_sha256=part.graph.source["container_sha256"], emitter_source_sha256=pins, cache=tmp_path / "seal")
    assert sealed.native_cell_counts() == part.native_cell_counts()
    assert list(sealed.iter_placements()) == list(part.iter_placements())
    for fault in ("wrong-return", "wrong-polarity"):
        changed = deepcopy(doc)
        poses = changed["modules"][0]["physical"]["cell_poses"]
        if fault == "wrong-return":
            poses["reg00"] = "return8"
        else:
            del poses["gate00"]
        with pytest.raises(ValueError):
            REPLAY.restore_manifest(changed)


def test_bad_direct_arm_and_feedback_as_clock_are_rejected(tmp_path):
    part, _ = _routed(_word(tmp_path), native=True, **OPTIONS)
    tile, = part.placed.modules.values()
    net = next(n for n in tile.physical.nets if n.bit == 100)
    assert len(net.sinks) == 2
    broken = replace(tile, escapes=dict(tile.escapes))
    tap = net.sinks[-1].pos
    broken.escapes[tap] = replace(broken.escapes[tap], branch_x=tap.x + 99)
    with pytest.raises(ValueError, match="escape"):
        list(iter_net_delays(broken, net))
    with pytest.raises(ValueError, match="escape"):
        list(broken.direct_run(net))
    physical = tile.physical
    with pytest.raises(ValueError, match="clock"):
        register_pair.reserve_pairs(physical, list(physical._iter_local_placements("test")), {100})
    broken = replace(tile, overrides={net.source.pos.offset(dx=1): DUST})
    with pytest.raises(ValueError, match="override"):
        list(broken.direct_run(net))


def test_eight_consecutive_feedback_edges_at_the_declared_minimum_clock_period(tmp_path):
    part, _ = _routed(_word(tmp_path, kind="NMUX"), native=True, **OPTIONS)
    base = part.bounds.min
    part = part.translated(Vec3(24-base.x, 16-base.y, 32-base.z))
    timing = analyze_register_timing(part.plan, part.placed, period_ticks=24)
    assert timing["minimum_clock_period_ticks"] == 24
    clock, count = input_clock_loads(part.plan, part.placed)["clk", 0]
    assert count == 4
    # Select the inverted feedback continuously. Every DFF must change on
    # every rising edge, even under the shortest permitted high and low.
    steps = [dict(ticks=12, drive={"clk": edge}) for _ in range(8) for edge in (True, False)]
    steps.append(dict(ticks=64))
    native = run_case(part.iter_placements(), {"clk": part.input_ports["clk"][0]},
                      {f"q{i}": p for i, p in enumerate(part.output_ports["q"])},
                      steps, initial_ticks=96, capture_trace=True)
    for output in timing["register_to_output"]:
        assert output["min_ticks"] == output["max_ticks"]
        trace = native["traces"][f"q{output['index']}"]
        edges = [j+1 for j in range(1, len(trace)) if trace[j] != trace[j-1]]
        assert edges == [clock + output["max_ticks"] + 24*i for i in range(8)]


def test_only_new_return_shapes_extend_resource_inventory(tmp_path):
    graph = _word(tmp_path, feedback="B")
    old, _ = _routed(graph, native=False, **OPTIONS)
    paired, _ = _routed(graph, native=True, **OPTIONS)
    assert old.plan == paired.plan
    old_tile, = old.placed.modules.values()
    new_tile, = paired.placed.modules.values()
    assert all(len(old_tile.physical.cell_variant(k)) == 4 for k in old_tile.physical.cell_types)
    keys = {k: new_tile.physical.cell_variant(k) for k in new_tile.physical.cell_types}
    assert all(len(v) == (5 if k.startswith("reg") else 4) for k,v in keys.items())
    assert {v[-1] for k,v in keys.items() if k.startswith("reg")} == {"return6"}
    for malformed in ("return1", "return12", "reverse-data"):
        with pytest.raises(ValueError):
            oriented_template("DFF", True, True, True, malformed)
    with pytest.raises(ValueError):
        oriented_template("MUX", True, True, True, "return6")


def test_new_pair_emitter_is_required_and_legacy_digests_retain_the_old_file_order(tmp_path):
    from hashlib import sha256

    root = tmp_path / "producer"
    for key in (*checkpoint._EMITTER_FILES, "hardware/partition_placement.py"):
        out = root / key
        out.parent.mkdir(exist_ok=True, parents=True)
        out.write_bytes((checkpoint.PACKAGE / key).read_bytes())
    pins = checkpoint.emitter_source_pins(root)
    assert checkpoint.verify_producer(pins, root)
    bridge = root / "hardware/leaf_bridges.py"
    bridge.write_text(bridge.read_text() + "\n# changed bridge\n")
    with pytest.raises(ValueError, match="recorded source"):
        checkpoint.verify_producer(pins, root)
    bridge.unlink()
    previous = checkpoint.emitter_source_pins(root)
    assert previous == {k: v for k, v in pins.items() if k != "hardware/leaf_bridges.py"}
    expected = "".join(previous[k] for k in (*checkpoint._BASE_EMITTER_FILES, "hardware/register_pair.py"))
    assert checkpoint._emitter_digest(previous) == sha256(expected.encode("ascii")).hexdigest()
    with pytest.raises(ValueError, match="unreviewed"):
        checkpoint.verify_producer(previous, root)
    path = root / "hardware/register_pair.py"
    path.write_text(path.read_text() + "\n# changed emitter\n")
    with pytest.raises(ValueError, match="recorded source"):
        checkpoint.verify_producer(previous, root)
    path.unlink()
    legacy = checkpoint.emitter_source_pins(root)
    assert legacy == {key: h for key,h in previous.items() if key != "hardware/register_pair.py"}
    expected = "".join(legacy[k] for k in checkpoint._BASE_EMITTER_FILES).encode("ascii")
    assert checkpoint._emitter_digest(legacy) == sha256(expected).hexdigest()
    with pytest.raises(ValueError, match="unreviewed"):
        checkpoint.verify_producer(legacy, root)
