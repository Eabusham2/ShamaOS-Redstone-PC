"""Contact windows, literal isolation and clocked operation after folding."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from shamaos import bounded_checkpoint as cp, placement_restart, port_shelf, processor_refresh
from shamaos.geometry_archive import ChunkedWriter
from shamaos.hardware import crossing_channels as channels, leaf_clearance
from shamaos.hardware.bounded_facade import EgressCluster
from shamaos.hardware.external_router import _Escape
from shamaos.hardware.local_router import LocalTile
from shamaos.hardware.partition_placement import PlacementError, _literal_states
from shamaos.hardware.processor_channels import _isolate, _turns
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.model import Box, Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_fabric_routes import _literal_ticks
from test_interior_rows import _processor
from test_mchprs_runtime import run_case
from test_pin_array import _checked


def _corridor(banked):
    moves = {}
    nets, escapes = [], {}
    for i in range(6):
        a, b = Vec3(30*i+30, 5, 64), Vec3(30*i+248, 5, 322)
        src, dst = Endpoint("a"+str(i), "out", a, True), Endpoint("b"+str(i), "in", b, False)
        nets.append(RoutedNet(i, src, (dst,), 0))
        escapes[a] = _Escape(a, 70, a.x+20, branch_direction=1)
        escapes[b] = _Escape(b, 328, b.x+20, branch_direction=-1)
        moves[i] = (164+4*i, ((64,70,a.x+20,1), (322,328,b.x+20,-1)))
    body = PhysicalNetlist("domain-1", Vec3(0,2,0), {}, {}, {}, {}, tuple(nets), (), minimum_build_y=2)
    t = LocalTile(body, escapes, {i:i for i in range(6)}, 164, 24, 28)
    tiles = {("domain",1):t}
    turns = _turns(tiles, 24)
    legal = {n.bit:tuple(p.pos in turns for p in (n.source, *n.sinks)) for n in nets}
    selected = channels._assign(moves, legal, 64, 80, 334, None, banked=banked)
    updated = channels._route_tile(t, ("domain",1), 64, 80, selected, {})
    return t, updated


@pytest.mark.parametrize("banked", [False, True])
def test_surplus_turns_replay_independently_without_crossing_another_wire(banked):
    old, new = _corridor(banked)
    assert all(new.escapes[n.source.pos].branch_direction == -1 for n in new.physical.nets)
    cp.checked_dataclass(new, LocalTile)
    ghost = EgressCluster(0, Box(Vec3(0,2,0), Vec3(0,2,0)), (), {}, {}, {}, 0)
    group = EgressCluster(1, Box(Vec3(0,2,0), Vec3(450,28,350)), (ghost,),
                          {("domain",1):new}, {}, {}, 0)
    checked = _isolate(SimpleNamespace(minimum_y=2), group)
    states = _literal_states(new.iter_placements())
    assert len(states) == checked.unique_blocks
    for a,b in zip(old.physical.nets, new.physical.nets, strict=True):
        before, = iter_net_delays(old, a)
        after, = iter_net_delays(new, b)
        assert _literal_ticks(states, after.source.pos, after.sink.pos) == after.ticks <= before.ticks


def test_reversed_driver_turns_deliver_independent_pulses():
    _, tile = _corridor(True)
    lines = tile.physical.nets
    inputs = {str(n.bit):n.source.pos.offset(dz=-2) for n in lines}
    outputs = {str(n.bit):n.sinks[0].pos for n in lines}
    steps = [dict(ticks=120, drive={key:bool(v & (1 << int(key))) for key in inputs})
             for v in (1, 42, 21, 63, 0)]
    report = run_case(tile.iter_placements(), inputs, outputs, steps, capture_trace=True)
    for n in lines:
        key = str(n.bit)
        path, = iter_net_delays(tile, n)
        expected = [s["drive"][key] for s in steps for _ in range(s["ticks"])]
        assert report["traces"][key] == ([False]*(path.ticks-1)+expected)[:len(expected)]


def test_alternate_slots_require_every_affected_stair_to_clear():
    arms = ((18,24,12,1), (18,27,60,1), (180,186,210,-1))
    mask, back, front = channels._outside(arms, (True,False,False), 18, 76, 250)
    assert mask == 0
    mask, _, _ = channels._outside(arms, (True,True,False), 18, 76, 250)
    assert mask and mask.bit_length()-1 <= min(back)-12
    assert channels._mask(17, 16) == 0


def test_channel_folding_is_opt_in_for_processors_only():
    with pytest.raises(ValueError, match="CPU or GPU"):
        processor_refresh.optimize(None, None, None, 287, "u_registers", fold_channels=True)
    with pytest.raises(ValueError, match="CPU or GPU"):
        processor_refresh.optimize(None, None, None, 287, "u_cpu", fold_channels=1)


def _leaf(length):
    from shamaos.hardware.local_router import _direct_escapes
    from shamaos.hardware.partition_placement import _leaf_literal_summary
    origin = Vec3(44, 16, 66)
    entry = origin.offset(dy=1)
    exit_wire = entry.offset(dx=2)
    data, output = entry.offset(dz=length), exit_wire.offset(dz=length)
    wires = (RoutedNet(4, Endpoint("port:d[0]", "d", data, True),
                       (Endpoint("buf", "A", entry, False),), 0),
             RoutedNet(5, Endpoint("buf", "Y", exit_wire, True),
                       (Endpoint("port:q[0]", "q", output, False),), 0))
    phy = PhysicalNetlist("leaf-0", origin, {"buf":origin}, {"buf":"BUF"},
                          {"d":(data,)}, {"q":(output,)}, wires, (), packed_cells=True, folded_gates=True)
    tile = LocalTile(phy, _direct_escapes(data, entry) | _direct_escapes(output, exit_wire), {},
                     0, origin.y+7, origin.y+11)
    box, blocks = _leaf_literal_summary(tile)
    return EgressCluster(0, box, (), {("leaf",0):tile}, {"d":data, "q":output}, {}, blocks)


def test_leaf_cut_removes_only_flat_legs_and_retains_both_terminals():
    node = _leaf(128)
    saved = deepcopy(node)
    trial = leaf_clearance.shorten_leaf(node)
    assert node == saved
    assert trial.unique_blocks < node.unique_blocks
    assert trial.terminals == node.terminals and trial.bounds.max == node.bounds.max
    assert node.unique_blocks-trial.unique_blocks == trial.packing["trimmed_leaf"]*4
    literal = _literal_states(trial.iter_placements())
    assert len(literal) == trial.unique_blocks
    tile = trial.modules["leaf",0]
    for net in tile.physical.nets:
        after, = iter_net_delays(tile, net)
        assert _literal_ticks(literal, after.source.pos, after.sink.pos) == after.ticks
    assert leaf_clearance.shorten_leaf(trial) is trial
    short = _leaf(10)
    assert leaf_clearance.shorten_leaf(short) is short


def _fitted(tmp_path):
    part, ctx = _processor(tmp_path, 8)
    root, _, _ = port_shelf.interior_row_root(ctx, part.graph, part.placed, 114, "u_cpu")
    original = replace(part, placed=deepcopy(root))
    revised = processor_refresh.optimize(ctx, part.graph, root, 114, "u_cpu", fold_channels=True)
    return original, revised, ctx


def test_the_complete_channel_recipe_reopens_and_matches_all_receivers(tmp_path):
    prior, candidate, ctx = _fitted(tmp_path)
    assert candidate.bounds.size.z < prior.bounds.size.z
    assert candidate.unique_blocks < prior.placed.unique_blocks
    dz = candidate.bounds.max.z-prior.bounds.max.z
    assert {i:p.offset(dz=dz) for i,p in prior.placed.exposed_ports.items()} == candidate.exposed_ports
    path = tmp_path/"folded.pickle"
    with path.open("wb") as out:
        ChunkedWriter(out, protocol=5).dump(candidate)
    saved = placement_restart._read(path, cp.sha(path), cp.geometry_reader(path.stat().st_size, path))
    assert saved == candidate
    placement_restart._verify_subtree(ctx, saved, saved.cluster_id, 114)
    reloaded = _checked(prior, saved)
    assert reloaded.input_clock_loads()["clk",0][1] == 16
    assert reloaded.input_clock_loads()["clk",0][0] <= prior.input_clock_loads()["clk",0][0]


def test_two_rows_preserve_the_clocked_words(tmp_path):
    prior, candidate, _ = _fitted(tmp_path)
    start = candidate.bounds.min
    unit = replace(prior, placed=candidate).translated(Vec3(16-start.x, 16-start.y, 16-start.z))
    inputs = {f"{k}{i}":p for k,pins in unit.input_ports.items() for i,p in enumerate(pins)}
    outputs = {f"q{i}":p for i,p in enumerate(unit.output_ports["q"])}
    ticks = unit.input_clock_loads()["clk",0][0]+300
    steps = []
    for word in (255, 0, 119, 219, 63, 170, 110, 129):
        steps.append(dict(ticks=ticks, drive={f"d{i}":bool(word & (1<<i)) for i in range(8)}))
        for _ in range(2):
            word &= (word << 1) | (word >> 7)
            steps.extend((dict(ticks=ticks, drive={"clk0":True}), dict(ticks=ticks, drive={"clk0":False})))
        steps[-1]["expect"] = {f"q{i}":bool(word & (1<<i)) for i in range(8)}
    report = run_case(unit.iter_placements(), inputs, outputs, steps, initial_ticks=2*ticks)
    assert not report["has_pending_ticks_after_scenario"]


def test_shortened_leaf_still_drives_the_original_output_contact():
    new = leaf_clearance.shorten_leaf(_leaf(128))
    assert new.packing["trimmed_leaf"] > 0
    words = (False, True, False, True, True, False)
    steps = [dict(ticks=40, drive={"d":value}, expect={"q":value}) for value in words]
    report = run_case(new.iter_placements(), {"d":new.terminals["d"]}, {"q":new.terminals["q"]}, steps)
    assert not report["has_pending_ticks_after_scenario"]


def test_channels_cannot_import_a_lower_plane_or_change_a_direct_clock(tmp_path):
    part, ctx = _processor(tmp_path, 16)
    original, _, _ = port_shelf.interior_row_root(ctx, part.graph, part.placed, 114, "u_gpu")
    core, = [n for n in original.children if not n.exposed_ports]
    rear = min(c.bounds.max.z for c in core.children)
    before = deepcopy(original)
    with pytest.raises(PlacementError, match="mixed lower"):
        channels._routes(core, rear)
    assert before == original
