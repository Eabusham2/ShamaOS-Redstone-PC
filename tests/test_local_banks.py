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
from shamaos.hardware.local_banks import ALL_STORES, FIELDS, NAMES, PROCESSOR, adapter_ports, connect_at_adapter
from shamaos.local_devices import JoinedRoutes, local_offsets
from shamaos.model import Box, Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from test_board_bands import _sizes
from test_fabric_routes import _check_emission
from test_wall_routes import _check_isolation


@pytest.mark.parametrize("label",tuple(bands._ONBOARD|bands._PROCESSOR_BANDS))
def test_complete_socket_placement(label):
    parts = _sizes(True)
    for name,shape in dict(cpu=(13569,346,1811),gpu=(10725,346,1515),clock_control=(3920,342,2170),
            input_capture=(2909,302,658),input=(3872,346,1081),shell_logic=(3206,260,358),
            display_bridge=(1500,287,288)).items():
        parts["u_"+name].bounds.size = Vec3(*shape)
    internal = label in bands._PROCESSOR_BANDS
    storage = internal and bands._PROCESSOR_BANDS[label].storage
    video = internal and bands._PROCESSOR_BANDS[label].queue is not None
    queues = tuple(f"u_gpu_queue_{i}" for i in range(4))
    if video:
        parts["u_cpu"].bounds.size = Vec3(13398,346,1771)
        parts["u_gpu"].bounds.size = Vec3(10642,346,1503)
        parts["u_input"].bounds.size = Vec3(3794,346,858)
        parts["u_input_capture"].bounds.size = Vec3(2842,302,504)
        parts["u_display_bridge"].bounds.size = Vec3(1500,287,268)
        parts["u_shell_logic"].bounds.size = Vec3(3206,260,325)
        if bands._PROCESSOR_BANDS[label].storage_span:
            parts["u_cpu"].bounds.size = Vec3(13398,346,1671)
            parts["u_gpu"].bounds.size = Vec3(10642,346,1379)
            parts["u_input"].bounds.size = Vec3(3794,346,836)
            parts["u_input_capture"].bounds.size = Vec3(2703,302,504)
            parts["u_clock_control"].bounds.size = Vec3(3920,342,1817)
            parts["u_clock_control"].return_clock = True
            if bands._PROCESSOR_BANDS[label].latch_y is not None:
                parts["u_panel_pulse"].bounds.size = Vec3(8,54,8)
        for k in queues:
            parts[k].bounds.size = Vec3(1565,89,209)
    if internal or bands._ONBOARD[label].side:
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
    overlaps = {frozenset((a,b)) for a,b in combinations(boxes,2) if boxes[a].intersects(boxes[b])}
    if internal:
        # The two physical stack shapes are checked in test_clock_bay.
        neighbors = ("u_clock_control","u_call_stack","u_data_stack")
        pairs = {frozenset(pair) for pair in combinations(neighbors,2)}
        if video:
            pairs.update(frozenset(pair) for pair in combinations(queues,2))
        assert overlaps==pairs
    else:
        assert not overlaps
    gpu,cpu = boxes["u_gpu"],boxes["u_cpu"]
    for bank in ("u_cache","u_vram"):
        assert gpu.max.z<boxes[bank].min.z<boxes[bank].max.z<cpu.min.z
        edge = gpu.max.x if internal and bank=="u_vram" else cpu.max.x
        assert gpu.min.x<boxes[bank].min.x<boxes[bank].max.x<edge
    assert boxes["u_cache"].max.x < boxes["u_vram"].min.x
    for i in (0,2):
        lo,hi = (boxes[f"u_gpu_queue_{n}"] for n in (i,i+1))
        if video:
            assert lo.min.x==hi.min.x
            assert hi.min.z-lo.min.z==16 and hi.min.y-lo.min.y==bands._PROCESSOR_BANDS[label].queue[3]
        else:
            qz = gpu.max.z+(bands._PROCESSOR_BANDS[label].queue_offset if internal else 0)
            assert lo.min.x==hi.min.x and lo.max.z==hi.max.z==qz
            assert lo.max.y+3==hi.min.y
    assert bands.initial_clearance(label)>=16
    expected = "graphics-row" if video else "processor-storage" if storage else "processor-ram" if internal else "local-banks"
    if video and bands._PROCESSOR_BANDS[label].direct:
        expected = "direct-rows"
    if video and bands._PROCESSOR_BANDS[label].paired_controllers:
        expected = "parallel-rows"
    if video and bands._PROCESSOR_BANDS[label].central_control:
        expected = "central-rows"
        assert boxes["u_registers"].max.x<boxes["u_shell_logic"].min.x
        assert boxes["u_shell_logic"].max.x<boxes["u_display_bridge"].min.x
        assert cpu.max.x<boxes["u_panel_sample"].min.x<boxes["u_input_capture"].min.x
        if (level:=bands._PROCESSOR_BANDS[label].latch_y) is not None:
            assert boxes["u_panel_pulse"].min.y==level
            assert boxes["u_panel_pulse"].size==Vec3(8,54,8)
    assert bands.wiring_options(label,0)["height_buses"]==expected
    if internal:
        from shamaos.layout import with_memory_outlets,default_origins,memory_specs,vram_spec
        from test_storage_outlets import _base
        g = with_memory_outlets(_base(),cache=(-1656,cpu.min.z-230 if video else -2110),
            vram=(-1640,gpu.max.z+6 if video else -2350),processor_ram=True,processor_flash=storage,
            graphics_socket=video)
        locations = default_origins(g)
        cache,ram,flash = memory_specs(g)
        for name,store in (("cache",cache),("ram",ram),("vram",vram_spec(g))):
            body = store.bounds(getattr(locations,name))
            assert gpu.max.z<body.min.z<body.max.z<cpu.min.z
            assert not any(body.intersects(v) for v in boxes.values())
        assert cpu.min.z-ram.bounds(locations.ram).max.z<=36
        if video:
            assert cpu.min.z-cache.bounds(locations.cache).max.z==6
            assert cpu.min.z-ram.bounds(locations.ram).max.z==6
            frame = vram_spec(g).bounds(locations.vram)
            assert frame.min.z-gpu.max.z==6
            assert frame.max.z<flash.bounds(locations.flash).min.z
            if span:=bands._PROCESSOR_BANDS[label].storage_span:
                assert cpu.min.z-gpu.max.z==span
                assert boxes["u_gpu_queue_0"].min.z==frame.min.z
                assert boxes["u_gpu_queue_0"].min.y==frame.max.y+6
                assert boxes["u_input_capture"].min.z>ram.bounds(locations.ram).max.z
        if storage:
            a = flash.bounds(locations.flash)
            assert gpu.max.z<a.min.z<a.max.z<ram.bounds(locations.ram).min.z
            assert not any(a.intersects(v) for v in boxes.values())
            assert boxes["u_ram"].max.x<boxes["u_cache"].min.x
            if bands._PROCESSOR_BANDS[label].program[0]<boxes["u_vram"].max.x:
                assert boxes["u_vram"].max.z<boxes["u_flash"].min.z
                assert 0<boxes["u_vram"].min.z-gpu.max.z<=30
            else:
                assert boxes["u_vram"].max.x<boxes["u_flash"].min.x
        else:
            assert boxes["u_cache"].max.x<boxes["u_ram"].min.x<boxes["u_vram"].min.x
        assert max(v.max.z for v in boxes.values())+bands.initial_clearance(label)==bands._PROCESSOR_BANDS[label].front


def _socket(names=NAMES):
    parts = {}
    chips = [(0,"u_cache",2),(500,"u_vram",8)]
    if names in (PROCESSOR,ALL_STORES):
        chips.append((1000,"u_ram",32))
    if names==ALL_STORES:
        chips.append((1500,"u_flash",64))
    for base,owner,banks in chips:
        groups = {}
        for j,(field,n) in enumerate(zip(FIELDS,(banks,10,1,1,32,32),strict=True)):
            groups[field] = tuple(Vec3(base+3*i,6*j,-100) for i in range(n))
        parts[owner] = NS(input_ports={"selected_word":groups.pop("selected_word")},output_ports=groups)
    nets = []
    inputs,outputs = {},{}
    for public,inner in zip((inputs,outputs),adapter_ports(parts,names),strict=True):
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


@pytest.mark.parametrize("names,count",[(NAMES,162),(PROCESSOR,270),(ALL_STORES,410)])
def test_direct_taps_have_no_phantom_serial_wire_delay(names,count):
    board,parts = _socket(names)
    compact = connect_at_adapter(board,parts,names)
    assert len(board.nets)==count+1 and compact.nets==(board.nets[-1],)
    assert not compact.input_ports and compact.output_ports.keys()=={"clock_hold"}
    pins = [p for table in adapter_ports(parts,names) for row in table.values() for p in row]
    local = NS(names=names,routes=NS(nets=tuple(NS(source=p) for p in pins)))
    shell = BoundedShell(compact,None,{},319,None,local_banks=local)
    logic = BoundedSystemLogic(shell,tuple(parts.items()))
    assert logic.input_ports.keys()==board.input_ports.keys()
    assert logic.output_ports.keys()==board.output_ports.keys()
    assert logic.input_ports["vram_selected_word"]==parts["u_vram"].input_ports["selected_word"]
    assert logic.output_ports["cache_write_data"]==parts["u_cache"].output_ports["write_data"]
    if names==ALL_STORES:
        assert logic.input_ports["flash_selected_word"]==parts["u_flash"].input_ports["selected_word"]
        assert len(logic.output_ports["flash_bank_select"])==64
    if names in (PROCESSOR, ALL_STORES):
        assert logic.input_ports["ram_selected_word"]==parts["u_ram"].input_ports["selected_word"]
        assert len(logic.output_ports["ram_bank_select"])==32
        assert logic.output_ports["ram_write_data"]==parts["u_ram"].output_ports["write_data"]
    assert len(pins)==count and local_offsets(logic)==dict.fromkeys(pins,0)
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


def test_driver_and_wired_or_fanout_check_each_split_ram_tap():
    from tools.check_local_buses import verify
    a,b,c,d,e,f = (Vec3(i,5,3) for i in range(6))
    signals = dict(address=(a,b,2), address2=(a,c,2), word=(d,f,3), word2=(e,f,3))
    steps = [dict(ticks=2,drive=dict(address=v==1,word=v==0,word2=v==2)) for v in range(4)]
    same = [0,0,0,1,1,0,0,0]
    both = [0,0,1,1,0,0,1,1]
    traces = dict(address=same,address2=same,word=both,word2=both)
    assert verify(traces,signals,steps)==8
    for field in traces:
        with pytest.raises(ValueError,match="incorrect"):
            verify(dict(traces,**{field:[0]*8}),signals,steps)


def test_flash_three_way_return_and_two_way_ram_return_share_the_probe():
    from tools.check_local_buses import _scenario,verify
    points = [Vec3(i*4,4,9) for i in range(7)]
    active = {(p.x,p.y,p.z):0 for p in points}
    signals = {str(i):(points[i],points[5 if i<2 else 6],3) for i in range(5)}
    steps = _scenario(signals,active,[{"name":"minecraft:redstone_wire"}])["steps"]
    separate = steps[-4:-1]
    assert [{k for k,v in step["drive"].items() if v} for step in separate]==[
        {"0","2"},{"1","3"},{"4"}]
    length = sum(item["ticks"] for item in steps)
    traces = {}
    for keys in (("0","1"),("2","3","4")):
        pulse = [False,False]
        for row in steps:
            pulse.extend([any(row["drive"][k] for k in keys)]*row["ticks"])
        for k in keys:
            traces[k] = pulse[:length]
    assert verify(traces,signals,steps)==length
