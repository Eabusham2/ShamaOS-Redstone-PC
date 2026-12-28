"""CPU signal alignment and the video queue behind the counter shelf."""
from dataclasses import dataclass, replace

from shamaos.compact_placement import _video_candidates, handoff_trials
from shamaos.hardware.interfaces import RoutingInterfaces
from shamaos.hardware.partition_placement import _literal_states
from shamaos.hardware.route_timing import iter_net_delays
from shamaos.hardware.shell_clock import shorten_data_trunks, wire_shell
from shamaos.model import Box, Vec3
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from shamaos.system_build import PRIVATE_BANKS
from test_fabric_routes import _check_emission, _literal_ticks
from test_wall_routes import _check_isolation


BANKS = PRIVATE_BANKS["u_gpu"]


def _pose():
    boxes = {"u_cpu": (-400, 399, -410, -180), "u_gpu": (-260, -45, -960, -800),
             "u_display_bridge": (100, 300, -146, -28), "u_vram": (-192, 191, -480, -440),
             "u_clock_control": (-256, 255, -700, -420)}
    links = []
    for i in range(4):
        links.append((("u_cpu", 4*i), (None, 50+4*i)))
        links.append((("u_gpu", -240+4*i), ("u_display_bridge", 150+4*i)))
    for i, name in enumerate(BANKS):
        x = 88+24*i
        boxes[name] = (x, x+15, -560, -500)
        bus = ((name, x+8), ("u_gpu", -200+4*i))
        links.append(bus if i%2 else bus[::-1])
    return boxes, links


def test_shift_reuses_the_bank_phase_and_only_open_gpu_clearance():
    boxes, links = _pose()
    proposals = dict(handoff_trials(boxes, links, 21))
    assert proposals.keys() == {"dock", "handoff"}
    assert proposals == dict(handoff_trials(dict(reversed(list(boxes.items()))), reversed(links), 21))
    for shift in proposals.values():
        assert not set(shift).intersection({"u_clock_control", "u_cpu", "u_vram"})
        assert all(delta.y == 0 and delta.x%16 == delta.z%16 == 0 for delta in shift.values())
        assert len({shift[n] for n in BANKS}) == 1
        for n in BANKS:
            a, b, north, _ = boxes[n]
            assert boxes["u_vram"][0] <= a+shift[n].x <= b+shift[n].x <= boxes["u_vram"][1]
            gap = north+shift[n].z-boxes["u_gpu"][3]-1
            assert 21 <= gap < 21+16
    assert not dict(handoff_trials(boxes, links[:-1], 21))
    assert not dict(handoff_trials(boxes, links, 240))
    assert not dict(handoff_trials(boxes, links, 11))
    blocked = dict(boxes, foreign=(80, 102, -740, -570))
    assert not dict(handoff_trials(blocked, links, 21))


@dataclass
class _Body:
    bounds: Box
    input_ports: dict
    output_ports: dict
    collision_boxes: tuple = ()
    top: str = "contact"
    surface_y: int = -61
    maximum_y: int = 319

    def translated(self, delta):
        def shift(p):
            return p.offset(delta.x, delta.y, delta.z)
        def ports(bank):
            return {key: tuple(map(shift, pins)) for key, pins in bank.items()}
        return replace(self, bounds=Box(shift(self.bounds.min), shift(self.bounds.max)),
                       input_ports=ports(self.input_ports), output_ports=ports(self.output_ports))


def _fixture():
    boxes, links = _pose()
    parts = {k: _Body(Box(Vec3(a, 1, c), Vec3(b, 12, d)), {}, {})
             for k, (a,b,c,d) in boxes.items()}
    # The original banks stand over the low portion of the counter.
    parts["u_clock_control"].collision_boxes = (Box(Vec3(-256,-40,-700), Vec3(255,-12,-420)),)
    nets = []
    for i, link in enumerate(links):
        def end(spec, driver):
            key, x = spec
            if key is None:
                return Endpoint("port:external", "data", Vec3(x, 2, 0), driver)
            pos = Vec3(x, 2, boxes[key][3])
            ports = parts[key].output_ports if driver else parts[key].input_ports
            pins = ports.get("data", ())
            ports["data"] = (*pins, pos)
            return Endpoint(f"macro:{key}[{len(pins)}]", "data", pos, driver)
        nets.append(RoutedNet(i+1, end(link[0], True), (end(link[1], False),), i))
    physical = PhysicalNetlist("demo", Vec3(0,-60,0), {}, {}, {}, {}, tuple(nets), (),
                               routing_branch_y=36, routing_trunk_y=40, minimum_build_y=-60, track_pitch=3)
    return parts, physical


def test_exact_reset_obstruction_blocks_the_trial():
    parts, physical = _fixture()
    clock = parts["u_clock_control"]
    clock.collision_boxes += (Box(Vec3(-256,-10,-790), Vec3(256,12,-600)),)
    moves = dict(_video_candidates(parts, physical, physical.origin))
    assert "dock" not in moves and "handoff" not in moves


def test_shorter_video_and_queue_buses_match_all_directed_wire_delays():
    parts, template = _fixture()
    chosen = dict(_video_candidates(parts, template, template.origin))["handoff"]
    assert chosen["u_clock_control"] is parts["u_clock_control"]

    def route(pose):
        def move(end):
            if end.name.startswith("port:"):
                return end
            name, index = end.name.removeprefix("macro:").split("[")
            bank = pose[name].output_ports if end.is_source else pose[name].input_ports
            return replace(end, pos=bank[end.pin][int(index.rstrip("]"))])
        nets = tuple(replace(n, source=move(n.source), sinks=tuple(map(move, n.sinks))) for n in template.nets)
        board = replace(template, nets=nets)
        access = {e.pos:("south",) for n in nets for e in (n.source,*n.sinks)}
        routing = RoutingInterfaces(access, (), {}, (), -60)
        raw = wire_shell(board, routing, {}, maximum_y=319, compact_links=True)
        wiring = shorten_data_trunks(raw, routing, maximum_y=319)
        _check_isolation(wiring.routes, ())
        _check_emission(wiring.routes)
        states = _literal_states(wiring.iter_placements("handoff"))
        ticks = []
        for net in nets:
            path, = iter_net_delays(wiring.tile, net)
            assert _literal_ticks(states, net.source.pos, net.sinks[0].pos) == path.ticks
            ticks.append(path.ticks)
        return len({(p.x//16, p.z//16) for p in states}), len(states), ticks

    before, after = route(parts), route(chosen)
    assert after[0] < before[0] and after[1] < before[1]
    # Untouched CPU endpoints still compete for routing tracks. Test the
    # actual peak, and every moved private bank and display signal separately.
    assert max(after[2]) < max(before[2])
    for net, new, old in zip(template.nets, after[2], before[2], strict=True):
        if not net.source.name.startswith("macro:u_cpu["):
            assert new < old


def test_adapter_follows_queue_without_cutting_the_rail_or_the_shared_request():
    boxes, links = _pose()
    boxes["u_flash"] = (-344, -160, -140, -4)
    shared = (("u_cpu", 12), ("u_gpu", -208), ("u_flash", -200))
    bounds = (-240, 240)
    candidates = dict(handoff_trials(boxes, [*links, shared], 16, shelf=bounds, bank_gap=26))
    move = candidates["spine"]
    assert move["u_flash"] == move["u_display_bridge"]
    assert len({move[n] for n in BANKS}) == 1
    assert "u_cpu" not in move and "u_clock_control" not in move
    adapter = move["u_vram"]
    left, right, back, _ = boxes["u_vram"]
    assert adapter.z < 0
    for n in BANKS:
        assert 26 < back+adapter.z - (boxes[n][3]+move[n].z) <= 26+16
        assert bounds[0] < left+adapter.x <= boxes[n][0]+move[n].x
        assert bounds[1] > right+adapter.x >= boxes[n][1]+move[n].x
    assert "spine" not in dict(handoff_trials(boxes, links, 16, shelf=bounds))
    assert "spine" not in dict(handoff_trials(boxes, [*links, shared], 16, shelf=(-192,192)))
    assert "spine" not in dict(handoff_trials(boxes, [*links, shared], 16, shelf=bounds, bank_gap=10))


def test_paired_gpu_endpoints_and_alternate_tracks_keep_all_signals_and_phases():
    # The GPU and bridge have landed on opposite sides of the connector
    # strip. Keep a real two-sink request to the flash controller as well.
    boxes, raw = _pose()
    boxes["u_flash"] = (-344,-160,-140,-4)
    links = [tuple((name,x+80 if name=="u_display_bridge" else x) for name,x in link)
             for link in raw]
    links.append((("u_cpu",16),("u_gpu",-208),("u_flash",-200)))
    trials = dict(handoff_trials(boxes,links,16,shelf=(-400,399),bank_gap=26))
    assert trials == dict(handoff_trials(boxes,reversed(links),16,shelf=(-400,399),bank_gap=26))
    assert trials["spine"].keys()==trials["paired"].keys()
    assert all(trials["spine"][n]==v for n,v in trials["paired"].items() if n!="u_gpu")
    assert "paired" not in dict(handoff_trials(boxes,links,16,shelf=(-191,191)))

    def measure(shifts, *, east=False):
        def terminal(i, name, x, drive):
            p=Vec3(x,2,boxes[name][3] if name else 0)
            movement=shifts.get(name,Vec3(0,0,0))
            p=p.offset(movement.x,0,movement.z)
            return Endpoint(f"macro:{name}[{i}]" if name else f"port:external[{i}]", "data",p,drive)
        nets=tuple(RoutedNet(i+2,terminal(i,*link[0],True),
                      tuple(terminal(i,*p,False) for p in link[1:]),i) for i,link in enumerate(links))
        board=PhysicalNetlist("paired",Vec3(0,-60,0),{},{},{},{},nets,(),
            routing_branch_y=36,routing_trunk_y=40,minimum_build_y=-60,track_pitch=3)
        faces={end.pos:("south",) for n in nets for end in (n.source,*n.sinks)}
        routing=RoutingInterfaces(faces,(),{},(),-60)
        original=wire_shell(board,routing,{},maximum_y=319,compact_links=True,from_east=east)
        choices=[original]+[shorten_data_trunks(original,routing,maximum_y=319,bundle=b)
                            for b in (False,True)]
        wired=min(choices,key=lambda w:(w.resources["exact_chunk_count"],w.resources["emitted_route_placements"]))
        _check_emission(wired.routes)
        _check_isolation(wired.routes,())
        literal=_literal_states(wired.iter_placements("paired"))
        paths=[]
        for n in nets:
            for path in iter_net_delays(wired.tile,n):
                delay=_literal_ticks(literal,path.source.pos,path.sink.pos)
                assert delay==path.ticks
                paths.append(delay)
        assert len(paths)==14
        chunks=len({(p.x//16,p.z//16) for p in literal})
        assert chunks==wired.resources["exact_chunk_count"]
        return chunks,len(literal),max(paths),sum(paths)

    base=measure(trials["spine"])
    normal=measure(trials["paired"])
    other=measure(trials["paired"],east=True)
    assert all(a<=b for a,b in zip(other,normal,strict=True))
    assert all(a<b for a,b in zip(other,base,strict=True))
