"""Expose all connections on a real shell register array, including STEP."""
from dataclasses import replace
import json
from itertools import chain

from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.receipt_row import native_access, receipt_row
from shamaos.hardware.shell_clock import clock_loads, wire_shell
from shamaos.model import Vec3
from shamaos.synthesis import build_physical_netlist
from test_fabric_routes import _literal_ticks


def _meter_grid(tmp_path):
    cells = {}
    for i in range(14):
        pins = dict(C=[2], D=[3+i], Q=[17+i])
        if not i:
            pins["Y"] = [31]
        cells[f"meter{i:02d}"] = dict(type="DFF" if i else "DFF_CLOCK_RECEIPT", connections=pins)
    pins = dict(clock=dict(direction="input", bits=[2]),
                data=dict(direction="input", bits=list(range(3,17))),
                out=dict(direction="output", bits=list(range(17,32))))
    p = tmp_path/"meter.json"
    p.write_text(json.dumps(dict(modules=dict(shama_soc=dict(ports=pins, cells=cells)))))
    return build_physical_netlist(p, top="shama_soc", origin=Vec3(0,-60,0),
                                  routing_branch_y=-28, routing_trunk_y=-24, minimum_build_y=-60)


def test_all_fourteen_receipts_use_real_outer_pins_and_physical_clocks(tmp_path):
    original = _meter_grid(tmp_path)
    row = receipt_row(original)
    assert len({p.z for p in original.cell_origins.values()}) == 4
    assert {p.z for p in row.cell_origins.values()} == {0}
    assert row.input_ports == original.input_ports and row.output_ports == original.output_ports
    assert row.manifest()["max_x"] == original.manifest()["max_x"]
    assert row.cell_template("meter00").pins["Y"].x == 10
    assert row.cell_template("meter13").pins["C"].x == 4
    expected = clock_loads(row,{})
    assert len(expected) == 14
    loads = {v.owner:p for p,v in expected.items()}
    access = native_access(row)
    assert len(access) == 43 and set(access.values()) == {("south",)}
    for before, after in zip(original.nets,row.nets,strict=True):
        assert before.bit == after.bit
        for a,b in zip((before.source,*before.sinks),(after.source,*after.sinks),strict=True):
            assert (a.name,a.pin,a.is_source) == (b.name,b.pin,b.is_source)
            if a.name.startswith("port:"):
                assert a.pos == b.pos
                access[b.pos] = ("south",)
            else:
                assert b.pos in access
                if b.pin=="C":
                    assert loads[b.name]==b.pos
    local = tuple(row._iter_local_placements("local"))
    assert len(local)<sum(1 for _ in original._iter_local_placements("local"))
    wiring = wire_shell(row,RoutingInterfaces(access,local,{},(),-60),{},maximum_y=319)
    assert wiring.timing["registers"]==14
    states = _literal_states(chain(local,wiring.iter_placements("routes")))
    clk = next(net for net in row.nets if net.bit==2)
    assert len({_literal_ticks(states,clk.source.pos,p.pos) for p in clk.sinks}) == 1
    for net in row.nets:
        if net is not clk:
            assert _literal_ticks(states,net.source.pos,net.sinks[0].pos)>0


def test_clock_receipt_and_all_fourteen_payloads_in_the_redstone_engine(tmp_path):
    from test_mchprs_runtime import run_case

    row = receipt_row(_meter_grid(tmp_path))
    access = native_access(row)
    for bank in (row.input_ports, row.output_ports):
        for pins in bank.values():
            access.update(dict.fromkeys(pins,("south",)))
    local = tuple(row._iter_local_placements("registers"))
    board = wire_shell(row,RoutingInterfaces(access,local,{},(),-60),{},maximum_y=319)
    def position(p):
        return p.offset(64,80,256)
    blocks = [replace(block,pos=position(block.pos)) for block in chain(local,board.iter_placements("data"))]
    drivers = {f"d{i}":p for i,p in enumerate(row.input_ports["data"])}
    drivers["clock"] = row.input_ports["clock"][0]
    inputs = {k:position(p).offset(dz=-2) for k,p in drivers.items()}
    assert {p.offset(dz=1) for p in inputs.values()}.isdisjoint(b.pos for b in blocks)
    outputs = {f"q{i}":position(p) for i,p in enumerate(row.output_ports["out"])}
    def levels(tag,n):
        return {f"{tag}{i}":bool(n & (1<<i)) for i in range(14)}
    steps = []
    for n in (0,0x3fff,0x1555,0x2aaa,1,0x2000,0):
        steps.append(dict(ticks=120,drive=levels("d",n)))
        for clock in (True,False):
            steps.append(dict(ticks=120,drive=dict(clock=clock),expect=dict(levels("q",n),q14=clock)))
    results = run_case(blocks,inputs,outputs,steps,initial_ticks=300)
    assert not results["has_pending_ticks_after_scenario"]


def test_receipt_row_does_not_rewrite_unrelated_or_tied_arrays(tmp_path):
    original = _meter_grid(tmp_path)
    tied = replace(original,constant_high=(original.cell_origins["meter03"].offset(dy=1),))
    assert receipt_row(tied) is tied
    other = replace(original,top="custom")
    assert receipt_row(other) is other
    assert not native_access(original)
