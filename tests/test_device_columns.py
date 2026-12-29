"""Follow facing contacts, upper crossings and programmed device branches."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from shamaos.hardware.bus_timing import match_bus_routes
from shamaos.hardware.device_columns import _join, _reach, device_columns, facing_device_routes
from shamaos.hardware.device_rows import tighten_device_rows
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.partition_placement import _literal_states
from shamaos.model import Box, Vec3
from test_fabric_routes import _check_emission, _literal_ticks
from test_wall_routes import _check_isolation


def _cable():
    level,front = 279,-848
    reach = _reach(level)
    lights = Box(Vec3(-188,-60,150),Vec3(195,302,200))
    logic = Box(Vec3(-1200,-60,-1800),Vec3(1200,289,front))
    nets, access, bounds = [],{},{}
    def wire(name, x, target, face, box=None):
        pin = Vec3(x-reach,level,front)
        access[pin] = ("south",)
        bounds[pin] = logic
        access[target] = (face,)
        if box:
            bounds[target] = box
        nets.append(ExternalNet(name,pin,(target,)))
    for i in range(6):
        terminal = Vec3(-171+3*i,212,200)
        wire(f"display_row_data[{i}]",terminal.x-_reach(terminal.y),terminal,"south",lights)
        wire(f"display_row_select[{i}]",240+3*i,Vec3(175-2*i,297-2*i,200),"south",lights)
        wire(f"lamp_left[{i}]",-402+3*i,Vec3(4*i,97,-232),"wall-south")
        wire(f"lamp_right[{i}]",380+3*i,Vec3(48+4*i,97,-232),"wall-south")
        wire(f"ram_write_data[{i}]",-498+3*i,Vec3(530+4*i,227,-164),"south")
    pins = {n.source for n in nets}
    contract = RoutingInterfaces(access,(),bounds,(logic,lights),-60)
    return tuple(nets),contract,pins


def test_facing_columns_and_matched_repeater_delays_in_both_wall_directions():
    nets,contract,pins = _cable()
    plan = facing_device_routes(nets,contract,pins,folded=frozenset())
    assert len(plan.direct) == 24 and len(plan.nets) == 30
    assert plan.report()["direct_device_columns"] == 24
    xs = []
    for n in nets:
        a,b = (plan.escapes[p] for p in (n.source,n.sinks[0]))
        xs.append(a.branch_x)
        if n.source in plan.direct:
            assert a.branch_x == b.branch_x and (a.branch_direction,b.branch_direction) == (1,-1)
        else:
            xs.append(b.branch_x)
    assert len(set(xs)) == 36
    offsets = {n.source:(i*113)%300 for i,n in enumerate(nets)}
    matched = match_bus_routes(plan,offsets,obstacle_bounds=contract.obstacle_bounds)
    assert matched.extra_ticks and set(matched.bus_timing)=={"display_row_data","display_row_select","ram_write_data"}
    packed = tighten_device_rows(matched,contract)
    assert tuple(packed.iter_delays()) == tuple(matched.iter_delays())
    for routes in (matched,packed):
        _check_isolation(routes,())
        _check_emission(routes)
        states = _literal_states(routes.iter_placements())
        for row in routes.iter_delays():
            ticks = _literal_ticks(states,row.source,row.sink)
            family = row.name.partition("[")[0]
            if family in routes.bus_timing:
                assert ticks + offsets[row.source] == routes.bus_timing[family]["matched_ticks"]


def test_direct_device_rejects_a_missing_pin_wrong_join_or_exhausted_time_budget():
    nets,contract,pins = _cable()
    with pytest.raises(ValueError,match="every|each"):
        facing_device_routes(nets[:-1],contract,pins,folded=frozenset())
    plan = facing_device_routes(nets,contract,pins,folded=frozenset())
    target = nets[0].sinks[0]
    escapes = {**plan.escapes,target:replace(plan.escapes[target],branch_x=2)}
    with pytest.raises(ValueError,match="invalid facing"):
        _join(nets,escapes,plan.direct,contract)
    with pytest.raises(ValueError,match="lacks room"):
        match_bus_routes(plan,{nets[0].source:100_000})


def test_column_table_is_bijective_and_moves_every_vector_as_declared():
    from shamaos.compact_placement import packed_front
    from shamaos.hardware.debug import debug_ports
    from shamaos.layout import debug_origin, default_origins
    from test_transverse_storage import _compact

    _,g = _compact()
    origins = default_origins(g)
    fields = debug_ports(debug_origin(g, origins.input),display_signals=True,capture_signal=True)
    counts = {k:len(v) for k,v in fields.items()}
    counts.update(display_row_data=320,display_row_select=180,clock_hold=1)
    for bank,size in (("cache",2),("ram",32),("flash",64),("vram",8)):
        for suffix,n in (("bank_select",size),("read_enable",1),("row_address",10),
                         ("write_commit",1),("write_data",32)):
            counts[f"{bank}_{suffix}"] = n
    inputs = {}
    offset = 0
    controls = dict(clk=1,reset_button=1,power_switch=1,step_button=1,pause_switch=1,turbo_switch=1,
                    controller=10,kb_rows=8,kb_cols=8,display_row_ready=1)
    for k,n in dict(controls,**{f"{name}_selected_word":32 for name in ("ram","cache","flash","vram")}).items():
        inputs[k] = tuple(Vec3(4*(offset+i),50,-100) for i in range(n))
        offset += n
    outputs = {}
    start = 4000
    for name,n in sorted(counts.items()):
        outputs[name] = tuple(Vec3(start+i*4,50,-100) for i in range(n))
        start += 4*n
    slots = device_columns(g,inputs,outputs)
    assert len(slots) == len(set(slots.values())) == 1948
    from shamaos.hardware.device_columns import _control_columns
    control_x = set(_control_columns(origins.input).values())
    assert all(min(control_x) <= slots[p] <= max(control_x) for k in controls for p in inputs[k])
    assert all(min(abs(x-slots[p]) for x in control_x)>=3 for p in slots)
    assert max(slots[p] for p in inputs["ram_selected_word"]) < min(slots[p] for p in outputs["display_row_data"])
    from shamaos.layout import memory_specs, vram_spec
    west = max(s.bounds(getattr(origins,n)).min.x for n,s in
               zip(("cache","ram","flash","vram"), (*memory_specs(g),vram_spec(g)), strict=True))
    assert 6 <= min(slots.values())-west < 9
    def lane(name):
        return [slots[p] for p in outputs[name]]
    order = ["ram_bank_select", "vram_bank_select", "vram_write_data", "flash_bank_select",
             "ram_write_data", "flash_write_data", "cache_bank_select", "cache_write_data"]
    xs = [x for key in order for x in lane(key)]
    assert xs == sorted(xs)
    assert min(lane("ram_write_data")) > max(lane("display_row_select"))
    for row_y in {p.y for points in fields.values() for p in points}:
        row = sorted((p.x,slots[q]) for name,points in fields.items()
                     for p,q in zip(points,outputs[name],strict=True) if p.y == row_y)
        assert [x for _,x in row] == sorted(x for _,x in row)
    physical = SimpleNamespace(input_ports=inputs,output_ports=outputs,nets=())
    aligned = packed_front(physical,device_slots=slots)
    assert len({aligned[p]-slots[p] for p in slots})==1
    assert sorted(aligned.values())[-1]-min(aligned.values()) < 4*(len(slots)-1)
    with pytest.raises(ValueError,match="every physical pin"):
        packed_front(physical,device_slots={})
    with pytest.raises(ValueError,match="overlap"):
        packed_front(physical,device_slots=dict.fromkeys(slots,0))
