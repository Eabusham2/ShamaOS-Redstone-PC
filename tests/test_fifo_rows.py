"""Decode the shipped circuit and exercise real input FIFO bus wires in memory."""
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from shamaos import bounded_checkpoint as cp, circuit_library, direct_tiles
from shamaos.fifo_rows import _fifo_ok, _source
from shamaos.hardware.input_timing import CORE_STATE_WIDTHS
from shamaos.hardware.partition_placement import PlacementError
from shamaos.hardware.route_timing import iter_net_delays
from test_mchprs_runtime import run_case


@pytest.fixture(scope="module")
def assembled(tmp_path_factory):
    folder=circuit_library.FOLDER
    chip=folder/"u_input.chip"
    entry=json.loads((folder/"index.json").read_text())["circuits"]["u_input"]
    with cp.checked_stream(chip,entry["sha256"]) as stream:
        records=direct_tiles._Records(stream)
        header=direct_tiles._header(records)
        payload=records.read(b"M")
        assert sha256(payload).hexdigest()==entry["native"]==header["map_sha256"]
    temp=tmp_path_factory.mktemp("fifo")
    mapped=temp/"mapped.json"
    mapped.write_bytes(payload)
    expected=direct_tiles._spec(entry["identity"],"shama_input",-61,287,header["identity"]["period_ticks"])
    part=direct_tiles._load(chip,entry["sha256"],expected,mapped)
    part.audit()
    return part,mapped


def test_recognize_all_original_fifo_qs_and_reject_a_swapped_ack_bit(assembled,tmp_path):
    part,mapped=assembled
    module=_source(part.graph,mapped)
    assert sum(CORE_STATE_WIDTHS.values())==344
    q={b for name in CORE_STATE_WIDTHS for b in module["netnames"][name]["bits"]}
    assert len(q)==344
    assert all(len(module["netnames"][f"compact_fifo[{i}]"]["bits"])==17 for i in range(16))
    assert part.input_clock_loads()["clk",0][1]==344
    damaged=json.loads(mapped.read_text())
    pins=damaged["modules"]["shama_input"]["ports"]["event_ack_data"]["bits"]
    pins[:2]=reversed(pins[:2])
    changed=tmp_path/"swapped.json"
    changed.write_text(json.dumps(damaged))
    forged=SimpleNamespace(source=dict(top="shama_input",container_sha256=cp.sha(changed)))
    with pytest.raises(PlacementError,match="original"):
        _source(forged,changed)


def test_fifo_keeps_setup_hold_and_every_ack_payload_lane():
    inputs=[dict(port="event_ack",index=0,max_ticks=41)]
    inputs.extend(dict(port="event_ack_data",index=i,max_ticks=48) for i in range(26))
    fifo=dict(registers=344,capture_bits=26,acknowledgment_clock="core_clk",
              minimum_period_ticks=300,minimum_hold_margin_ticks=13,setup_ok=True,hold_ok=True)
    before=dict(registers=344,minimum_clock_period_ticks=296,minimum_hold_margin_ticks=23,
                input_fifo=fifo,constant_outputs=[],input_to_register=inputs,
                register_to_output=[],input_to_output=[])
    assert _fifo_ok(before,dict(before,minimum_clock_period_ticks=283))
    assert not _fifo_ok(before,dict(before,input_to_register=inputs[:-1]))
    assert not _fifo_ok(before,dict(before,input_to_register=[*inputs[:-1],dict(inputs[-1],max_ticks=49)]))
    for change in ({"minimum_hold_margin_ticks":12},{"acknowledgment_clock":"raw"},{"capture_bits":25},
                   {"minimum_period_ticks":301},{"hold_ok":False},{"setup_ok":False}):
        assert not _fifo_ok(before,dict(before,input_fifo=dict(fifo,**change)))


def test_original_directed_map_matches_queue_records_at_each_edge(assembled,tmp_path):
    """Exercise every installed register. The vector oracle is independent."""
    from graphlib import TopologicalSorter
    from test_compact_input_queue import vectors

    part,mapped=assembled
    m=_source(part.graph,mapped)
    operators={
        "$_AND_":lambda a,b:a&b, "$_OR_":lambda a,b:a|b,
        "$_NAND_":lambda a,b:1^(a&b), "$_NOR_":lambda a,b:1^(a|b),
        "$_XOR_":lambda a,b:a^b, "$_XNOR_":lambda a,b:1^a^b,
        "$_ANDNOT_":lambda a,b:a&(1^b), "$_ORNOT_":lambda a,b:a|(1^b),
        "$_NOT_":lambda a:1^a, "BUF":lambda a:a,
        "$_AOI3_":lambda a,b,c:1^((a&b)|c), "$_AOI4_":lambda a,b,c,d:1^((a&b)|(c&d)),
        "$_OAI3_":lambda a,b,c:1^((a|b)&c), "$_OAI4_":lambda a,b,c,d:1^((a|b)&(c|d)),
        "$_MUX_":lambda a,b,s:b if s else a, "$_NMUX_":lambda a,b,s:1^(b if s else a),
        "AO22":lambda a,b,c,d:(a&b)|(c&d), "CARRY_JOIN":lambda a,b,c:(a&(1^b))|c,
        "WRITE_GUARD":lambda a,b:a&(1^b), "OR4":max,"OR8":max,
    }
    gates,registers={},{}
    state={"0":0,"1":1}
    ports={name:r["bits"] for name,r in m["ports"].items()}
    for cell in m["cells"].values():
        kind=cell["type"]
        pins=cell["connections"]
        if kind=="DFF":
            assert pins["C"]==ports["clk"]
            q,=pins["Q"]
            registers[q],=pins["D"]
            state[q]=0
        else:
            out,=pins["Y"]
            deps=tuple(pins[key][0] for key in sorted(pins) if key!="Y")
            gates[out]=operators[kind],deps
    assert len(gates)+len(registers)==3336 and len(registers)==344
    top=TopologicalSorter({k:deps for k,(_,deps) in gates.items()})
    schedule=[(k,*gates[k])for k in top.static_order() if k in gates]
    def settle():
        for net,op,deps in schedule:
            state[net]=op(*map(state.__getitem__,deps))
    def bus(keys):
        return sum(state[k]<<i for i,k in enumerate(keys))
    inputs=[pin for key in ("event_ack_data","event_ack","controller","kb_cols","kb_rows","rst")
            for pin in ports[key]]
    outputs=[pin for key in ("event_valid","event_code","key_code","controller_latched","input_overflow",
                             "queued_count","keyboard_shift") for pin in ports[key]]
    labels={key:m["netnames"][key]["bits"] for key in CORE_STATE_WIDTHS}
    history=[p for name in ("capture_epoch","count_storage","prev_rows","prev_cols",
                              "prev_controller","prev_event_ack") for p in labels[name]]
    path=tmp_path/"fifo.hex"
    length=vectors(path,16)
    for edge,line in enumerate(path.read_text().splitlines(),start=1):
        pins,expected=(int(v,16) for v in line.split())
        state.update((p,(pins>>i)&1) for i,p in enumerate(inputs))
        settle()
        state.update({q:state[d] for q,d in registers.items()})
        settle()
        public=bus(outputs)
        count=bus(ports["queued_count"])
        assert 0<=count<=16
        packed=0
        for i in range(count):
            slot=bus(labels[f"compact_fifo[{i}]"])
            symbol=slot&127
            event=symbol if 16<=symbol<=25 else 1|((symbol+(128 if symbol<4 else 0))<<8)
            packed|=(((slot>>7)<<16)|event)<<(26*i)
        actual=public|(packed<<37)|(bus(history)<<(37+26*16))
        assert actual==expected, f"queue changed at edge {edge}"
    assert edge==length


def test_native_fifo_tier_traces_match_literal_repeater_delays(assembled):
    """Exercise actual clock, payload, data and internal wires in both rebuilt tiers."""
    part,mapped=assembled
    ports=_source(part.graph,mapped)["ports"]
    by_bit={b:k for k,row in ports.items() for b in row["bits"] if type(b) is int}
    core,=(child for child in part.placed.children if not child.exposed_ports)
    lower,=(child for child in core.children if child.cluster_id==69)
    for tier in (core,lower):
        paths=[]
        for tile in tier.modules.values():
            for net in tile.physical.nets:
                if net.bit not in tile.tracks:
                    continue
                times=tuple(iter_net_delays(tile,net))
                if max(d.ticks for d in times)<3:
                    continue
                arm=tile.escapes[net.source.pos]
                p=arm.endpoint
                lead=arm.wall_lead_z if arm.wall_lead_z is not None else arm.escape_z
                if lead!=p.z:
                    paths.append((by_bit.get(net.bit,"internal"),tile,net,times,p.offset(dz=-2 if lead>p.z else 0)))
        drivers,outputs,links,blocks={},{},{},[]
        for label in ("event_ack_data","controller_latched","key_code","queued_count","clk","internal"):
            usable=sorted((r for r in paths if r[0]==label),key=lambda r:(len(r[2].sinks),r[2].bit))
            if label in ("event_ack_data","clk","internal"):
                assert usable
            for _,tile,net,times,driver in usable[:3]:
                i=len(drivers)
                drivers[f"in{i}"]=driver
                sample=replace(tile,physical=replace(tile.physical,nets=(net,)))
                blocks.extend(replace(b,block=tile.overrides.get(b.pos,b.block)) for b in sample.iter_routes())
                for j,path in enumerate(times):
                    outputs[f"{i}/{j}"]=path.sink.pos
                    links[f"{i}/{j}"]=(i,path.ticks)
        assert not {b.pos for b in blocks}.intersection(p.offset(dz=1) for p in drivers.values())
        shift=tuple(5-min(getattr(b.pos,k) for b in blocks) for k in "xyz")
        def move(bank):
            return {k:p.offset(*shift) for k,p in bank.items()}
        delay=max(t for _,t in links.values())+10
        mask=(1<<len(drivers))-1
        pattern=[mask,mask//3,(mask//3)^mask,0]
        tests=[dict(drive={k:bool(bits>>i&1) for i,k in enumerate(drivers)},ticks=delay) for bits in pattern]
        translated=(replace(b,pos=b.pos.offset(*shift)) for b in blocks)
        result=run_case(translated,move(drivers),move(outputs),tests,initial_ticks=delay,capture_trace=True)
        for k,(i,t) in links.items():
            expected=([False]*(t-1)+[bool(bits>>i&1) for bits in pattern for _ in range(delay)])
            assert result["traces"][k]==expected[:len(pattern)*delay]
        assert not result["has_pending_ticks_after_scenario"]
