"""Local cache and graphics sockets must still serve the original mapped pins."""
from dataclasses import replace
from itertools import combinations
from types import SimpleNamespace as NS

import pytest

from shamaos import board_bands as bands
from shamaos.bounded_system import BoundedShell, BoundedSystemLogic
from shamaos.hardware.bus_timing import match_bus_routes
from shamaos.hardware.external_router import ExternalNet
from shamaos.hardware.fabric_routes import plan_fabric_routes
from shamaos.hardware.local_banks import FIELDS, adapter_ports, connect_at_adapter
from shamaos.local_devices import JoinedRoutes, local_offsets
from shamaos.model import Box, Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_board_bands import _sizes
from test_fabric_routes import _check_emission
from test_wall_routes import _check_isolation


@pytest.mark.parametrize("label",tuple(bands._ONBOARD))
def test_complete_socket_placement(label):
    parts = _sizes(True)
    for name,shape in dict(cpu=(13569,346,1811),gpu=(10725,346,1515),clock_control=(3920,342,2170),
            input_capture=(2909,302,658),input=(3872,346,1081),shell_logic=(3206,260,358),
            display_bridge=(1500,287,288)).items():
        parts["u_"+name].bounds.size = Vec3(*shape)
    if bands._ONBOARD[label].side:
        for k in ("u_input","u_input_capture"):
            s = parts[k].bounds.size
            parts[k].bounds.size = Vec3(s.z,s.y,s.x)
    placed = bands._positions(parts,-60,elevated=label)
    assert placed.keys()==parts.keys()
    boxes = {}
    for key,p in placed.items():
        s = parts[key].bounds.size
        boxes[key] = Box(p,p.offset(s.x-1,s.y-1,s.z-1))
        assert -60<=p.y<=boxes[key].max.y<=287
    assert not any(a.intersects(b) for a,b in combinations(boxes.values(),2))
    gpu,cpu = boxes["u_gpu"],boxes["u_cpu"]
    for bank in ("u_cache","u_vram"):
        assert gpu.max.z<boxes[bank].min.z<boxes[bank].max.z<cpu.min.z
        assert gpu.min.x<boxes[bank].min.x<boxes[bank].max.x<cpu.max.x
    assert boxes["u_cache"].max.x < boxes["u_vram"].min.x
    for i in (0,2):
        lo,hi = (boxes[f"u_gpu_queue_{n}"] for n in (i,i+1))
        assert lo.min.x==hi.min.x and lo.max.z==hi.max.z==gpu.max.z
        assert lo.max.y+3==hi.min.y
    assert bands.initial_clearance(label)>=16
    assert bands.wiring_options(label,0)["height_buses"]=="local-banks"


def _socket():
    parts = {}
    for base,owner,banks in ((0,"u_cache",2),(500,"u_vram",8)):
        groups = {}
        for j,(field,n) in enumerate(zip(FIELDS,(banks,10,1,1,32,32),strict=True)):
            groups[field] = tuple(Vec3(base+3*i,6*j,-100) for i in range(n))
        parts[owner] = NS(input_ports={"selected_word":groups.pop("selected_word")},output_ports=groups)
    nets = []
    inputs,outputs = {},{}
    for public,inner in zip((inputs,outputs),adapter_ports(parts),strict=True):
        source = public is inputs
        for key,contacts in inner.items():
            device,field = key.split("_",1)
            public[key] = tuple(p.offset(dz=270) for p in contacts)
            for j,p in enumerate(contacts):
                a = Endpoint(f"port:{key}[{j}]",key,public[key][j],source)
                b = Endpoint(f"macro:u_{device}[{j}]",field,p,not source)
                s,d = (a,b) if source else (b,a)
                nets.append(RoutedNet(len(nets),s,(d,),len(nets)))
    outputs["clock_hold"] = (Vec3(2200,0,170),)
    nets.append(RoutedNet(666,Endpoint("macro:u_cpu[0]","hold",Vec3(80,100,0),True),
                          (Endpoint("port:clock_hold[0]","clock_hold",outputs["clock_hold"][0],False),),0))
    return PhysicalNetlist("shama_soc",Vec3(0,0,0),{},{},inputs,outputs,tuple(nets),()),parts


def test_direct_taps_have_no_phantom_serial_wire_delay():
    board,parts = _socket()
    compact = connect_at_adapter(board,parts)
    assert len(board.nets)==163 and compact.nets==(board.nets[-1],)
    assert not compact.input_ports and compact.output_ports.keys()=={"clock_hold"}
    pins = [p for table in adapter_ports(parts) for row in table.values() for p in row]
    local = NS(routes=NS(nets=tuple(NS(source=p) for p in pins)))
    shell = BoundedShell(compact,None,{},319,None,local_banks=local)
    logic = BoundedSystemLogic(shell,tuple(parts.items()))
    assert logic.input_ports.keys()==board.input_ports.keys()
    assert logic.output_ports.keys()==board.output_ports.keys()
    assert logic.input_ports["vram_selected_word"]==parts["u_vram"].input_ports["selected_word"]
    assert logic.output_ports["cache_write_data"]==parts["u_cache"].output_ports["write_data"]
    assert len(pins)==162 and local_offsets(logic)==dict.fromkeys(pins,0)
    local.routes.nets = local.routes.nets[:-1]
    with pytest.raises(ValueError,match="coincide"):
        local_offsets(logic)


@pytest.mark.parametrize("defect",("fanout","inverted","swapped","missing","constant","short","duplicate"))
def test_extended_contact_cannot_be_removed_when_the_binding_changes(defect):
    board,parts = _socket()
    a,b,*rest = board.nets
    if defect=="fanout":
        a = replace(a,sinks=a.sinks+b.sinks)
    elif defect=="inverted":
        a = replace(a,source=replace(a.source,is_source=False))
    elif defect=="swapped":
        a,b = replace(a,sinks=b.sinks),replace(b,sinks=a.sinks)
    elif defect=="missing":
        rest.pop()
        rest.pop()
    elif defect=="constant":
        board = replace(board,north_constant_high=(a.source.pos,))
    elif defect=="short":
        parts["u_cache"].output_ports["write_data"] = ()
    elif defect=="duplicate":
        contacts = parts["u_cache"].output_ports
        contacts["read_enable"] = contacts["write_commit"]
    with pytest.raises(ValueError,match="local"):
        connect_at_adapter(replace(board,nets=(a,b,*rest)),parts)


def test_interleaved_manifest_order_uses_actual_lower_and_upper_circuit_delays():
    from tools.connected_links import device_lengths
    from shamaos.hardware.fabric_routes import _wire_length
    def deck(z,level,name):
        wires = tuple(ExternalNet(f"{name}[{i}]",Vec3(9*i,0,z),(Vec3(140-12*i,0,z+74),),
                                  wired_or=name.endswith("word")) for i in range(3))
        ends = [pin for net in wires for pin in (net.source,*net.sinks)]
        plan = plan_fabric_routes(wires,branch_y=level,trunk_y=level+4,
                                  access=dict.fromkeys(ends,("south",)),obstacles=())
        return match_bus_routes(plan,dict.fromkeys(ends,0))
    upper = deck(500,48,"ram_write_data")
    lower = deck(-500,24,"vram_selected_word")
    nets = tuple(n for pair in zip(upper.nets,lower.nets,strict=True) for n in pair)
    both = JoinedRoutes(nets,upper,lower)
    assert both.bus_timing==upper.bus_timing|lower.bus_timing
    _check_isolation(both,())
    _check_emission(both)
    lengths = device_lengths(both)
    assert lengths["steps"]==_wire_length(upper)+_wire_length(lower)
    assert lengths["nets"]==lengths["receivers"]==6
    assert [d["deck"] for d in lengths["groups"]]==["embedded","outside"]
    assert [d["group"] for d in lengths["groups"]]==["vram","ram"]
    assert device_lengths(upper)["steps"]==_wire_length(upper)
    assert both.report()["local_memory"]==lower.report()
    for bad in (nets[:-1],(*nets,nets[0]),(replace(nets[0],wired_or=True),*nets[1:])):
        with pytest.raises(ValueError,match="lost a contact"):
            JoinedRoutes(bad,upper,lower)


def test_wire_probe_rejects_crossed_or_mistimed_samples():
    from tools.check_local_buses import verify
    signals = {"video":(None,None,2),"cache":(None,None,1)}
    steps = [dict(ticks=3,drive=dict(video=True,cache=False)),
             dict(ticks=3,drive=dict(video=False,cache=True))]
    traces = dict(video=[False,True,True,True,False,False],cache=[False]*3+[True]*3)
    assert verify(traces,signals,steps)==6
    with pytest.raises(ValueError,match="missing"):
        verify({"video":traces["video"]},signals,steps)
    with pytest.raises(ValueError,match="incorrect"):
        verify(dict(video=traces["cache"],cache=traces["video"]),signals,steps)
    with pytest.raises(ValueError,match="incorrect"):
        verify(dict(traces,cache=traces["cache"][:-1]),signals,steps)
