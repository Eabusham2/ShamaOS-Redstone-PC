"""Two-level data turns on mapped registers, including serialization."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
import pickle

import pytest

from experiments.partition_placement.raised_exports.geometry_manifest import write_manifest
from shamaos import bounded_checkpoint as checkpoint
from shamaos.hardware import leaf_trunks
from shamaos.hardware.partition_placement import PlacedCluster
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import iter_net_delays, input_clock_loads
from shamaos.model import Vec3
from test_dense_routes import _literal
from test_geometry_manifest_replay import REPLAY
from test_inner_gate_placement import OPTIONS
from test_low_profile_wiring import _routed
from test_mchprs_runtime import run_case
from test_partition_density import _read, _lanes


def _pair(tmp_path,monkeypatch,depth=3):
    graph = _read(tmp_path,*_lanes(8,depth))
    with monkeypatch.context() as disabled:
        disabled.setattr(leaf_trunks,"lower_group",lambda context,node:node)
        old,a = _routed(graph,native=True,**OPTIONS)
    part,b = _routed(graph,native=True,**OPTIONS)
    assert old.plan==part.plan and b<=a
    assert part.placed.unique_blocks < old.placed.unique_blocks
    assert input_clock_loads(part.plan,part.placed)==input_clock_loads(old.plan,old.placed)
    before,after = [analyze_register_timing(graph_part.plan,graph_part.placed) for graph_part in (old,part)]
    assert after["complete"] and before["registers"] == after["registers"] == 16
    assert after["hold_ok"] and after["minimum_clock_period_ticks"]<=before["minimum_clock_period_ticks"]
    assert any(t.lower_bits for t in part.placed.all_modules().values())
    return old,part


@pytest.mark.parametrize("depth",[3,4])
def test_only_unprogrammed_data_can_use_a_lower_row(tmp_path,monkeypatch,depth):
    original,part = _pair(tmp_path,monkeypatch,depth)
    for key,t in part.placed.all_modules().items():
        if not t.lower_bits:
            continue
        leaf_trunks.verify_lower_rows(t)
        states = _literal(t)
        assert len(states)<=part.placed.unique_blocks
        peer = original.placed.all_modules()[key]
        for net in t.physical.nets:
            previous, = (other for other in peer.physical.nets if other.bit==net.bit)
            a = list(iter_net_delays(peer,previous))
            b = list(iter_net_delays(t,net))
            assert all(y.ticks<=x.ticks for x,y in zip(a,b,strict=True))
            if net.bit in t.clock_delays:
                assert net.bit not in t.lower_bits
                assert [p.ticks for p in b]==[p.ticks for p in a]
        bad = replace(t,lower_bits=t.lower_bits|set(t.clock_delays))
        with pytest.raises(ValueError):
            checkpoint.checked_dataclass(bad,type(t))
        bit = next(iter(t.lower_bits))
        offsets = {**t.row_offsets,bit:t.row_offsets[bit]+1000}
        with pytest.raises(ValueError,match="approach"):
            leaf_trunks.verify_lower_rows(replace(t,row_offsets=offsets))


def test_lower_leaf_cache_and_replay_bind_exact_stairs(tmp_path,monkeypatch):
    _,part = _pair(tmp_path,monkeypatch)
    leaf = PlacedCluster(**{k:getattr(part.placed,k) for k in PlacedCluster.__dataclass_fields__})
    path = tmp_path/"lower.json.gz"
    write_manifest(path,leaf,provenance={"scope":"isolated"})
    doc = REPLAY.read_manifest(path,checkpoint.sha(path))
    restored = REPLAY.restore_manifest(doc)
    assert Counter(restored.iter_placements())==Counter(leaf.iter_placements())
    for bad in ([True],[2],[9999],[],[55,55]):
        changed = deepcopy(doc)
        item = next(r for r in changed["modules"] if "lower_bits" in r)
        item["lower_bits"] = bad
        with pytest.raises(ValueError):
            REPLAY.restore_manifest(changed)
    artifact = tmp_path/"lower.pickle"
    artifact.write_bytes(pickle.dumps(part,protocol=5))
    sealed = checkpoint.seal_partition(artifact,expected_sha256=checkpoint.sha(artifact),
        mapped=part.graph.source["path"],mapped_sha256=part.graph.source["container_sha256"],
        emitter_source_sha256=checkpoint.emitter_source_pins(),cache=tmp_path/"index")
    try:
        assert list(sealed.iter_placements())==list(part.iter_placements())
    finally:
        sealed.close()


@pytest.mark.parametrize("depth",[3,4])
def test_registered_fanout_and_both_stair_directions_in_engine(tmp_path,monkeypatch,depth):
    _,part = _pair(tmp_path,monkeypatch,depth)
    start = part.bounds.min
    body = part.translated(Vec3(32-start.x,16-start.y,32-start.z))
    inputs = {f"{k}{i}":p for k,v in body.input_ports.items() for i,p in enumerate(v)}
    outputs = {f"q{i}":p for i,p in enumerate(body.output_ports["q"])}
    def word(k,v):
        return {f"{k}{i}":bool(v&(1<<i)) for i in range(8)}
    ticks = input_clock_loads(part.plan,part.placed)["clk",0][0]+112
    steps = []
    value = 0
    for v in (255,0,170,85,125,207,254,227,255,0):
        data = v
        for _ in range(depth-2):
            data = data & ((data<<1)|(data>>7))
        steps.append(dict(ticks=ticks,drive=word("d",v),continuous=True,expect=word("q",value)))
        for _ in range(2):
            steps.append(dict(ticks=ticks,drive={"clk0":True},expect=word("q",value)))
            steps.append(dict(ticks=ticks,drive={"clk0":False},expect=word("q",value),continuous=True))
            value = data
    result = run_case(body.iter_placements(), inputs, outputs, steps, initial_ticks=ticks*2)
    assert not result["has_pending_ticks_after_scenario"]


@pytest.mark.parametrize("name",["u_cpu","u_gpu"])
def test_glass_case_and_colored_supports_keep_lower_bus_live(tmp_path,monkeypatch,name):
    """Use the repository's extended block registry, with no world writer."""
    import os
    from pathlib import Path
    from shamaos.hardware.appearance import PARTITION_PALETTE, AppearancePlan, AppearanceRegion
    from shamaos.hardware.casing import TINT,STAINED
    from shamaos.hardware.memory import SUPPORT
    from shamaos.model import Placement
    from test_component_casing import _run
    runner = os.environ.get("SHAMA_MCHPRS_CASED_RUNNER")
    if not runner or not Path(runner).is_file():
        pytest.skip("requires an interpreted runner prepared with --tinted-glass")
    _,part = _pair(tmp_path,monkeypatch,4)
    start = part.bounds.min
    body = part.translated(Vec3(32-start.x,16-start.y,32-start.z))
    style = AppearancePlan((AppearanceRegion(name,body.bounds,PARTITION_PALETTE[name]),))
    before = list(body.iter_placements())
    circuit = list(style.placements(before))
    for a,b in zip(before,circuit,strict=True):
        assert a.pos==b.pos and (a.block==SUPPORT or a.block==b.block)
    panels,stats = _run(style,circuit)
    assert stats["added_chunks"]==0 and stats["added_blocks"]>0
    assert TINT in panels.values() and set(panels.values()).intersection(STAINED.values())
    full = [*circuit,*(Placement(p,b,name) for p,b in panels.items())]
    inputs = {f"{k}{i}":p for k,v in body.input_ports.items() for i,p in enumerate(v)}
    outputs = {f"q{i}":p for i,p in enumerate(body.output_ports["q"])}
    assert all(p.offset(dz=1) not in panels for p in inputs.values())
    ticks = input_clock_loads(part.plan,part.placed)["clk",0][0]+112
    def bits(k,v):
        return {f"{k}{i}":bool((v>>i)&1) for i in range(8)}
    steps = []
    for value in (255,0,127,239,207,255,0):
        steps.append(dict(ticks=ticks,drive=bits("d",value)))
        answer = value
        for _ in range(2):
            answer &= (answer<<1)|(answer>>7)
        for _ in range(2):
            steps.extend([dict(ticks=ticks,drive={"clk0":True}),dict(ticks=ticks,drive={"clk0":False})])
        steps[-1]["expect"] = bits("q",answer)
    result = run_case(full,inputs,outputs,steps,initial_ticks=ticks*2,runner=runner)
    assert not result["has_pending_ticks_after_scenario"]
