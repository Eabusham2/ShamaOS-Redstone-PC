"""Walk all physical counter contacts, including carry and reset transitions."""
from __future__ import annotations

from hashlib import sha256
import json

from ..model import Vec3
from .clock import PROFILE_42,PROFILE_56
from .counter_publication import _DIRECTIONS, _Y, _key, _walk
from .logic import REDSTONE_BLOCK, template_for
from .memory import DUST, SUPPORT
from .register_timing import _GATE, _Q


def _connections():
    """Expected pin topology, independent of the generated wire placement."""
    graph = {
        "gate/clk":["gate/valid.C","gate/ticket.C"],
        "gate/rst":["gate/valid.D"],
        "gate/request_ticket":["gate/ticket.D"],
        "gate/valid.Q":["0/delay.D","0/apply.B","gate/cleared_valid"],
        "gate/ticket.Q":["gate/cleared_ticket"],
        "constant":["0/next.B","0/both.B"],
    }
    for i in range(64):
        here,there = f"{i}/",f"{i+1}/"
        graph["gate/clk"].extend(here+k+".C" for k in ("q","emit","delay"))
        graph[here+"q.Q"] = [here+"next.A",here+"both.A",here+"value"]
        graph[here+"next.Y"] = [here+"apply.A"]
        graph[here+"apply.Y"] = [here+"q.D"]
        graph[here+"both.Y"] = [here+"emit.D"]
        graph[here+"emit.Q"] = [there+"next.B",there+"both.B"] if i<63 else []
        graph[here+"delay.Q"] = [there+"apply.B",there+"delay.D"] if i<63 else []
    return graph


def _interface(tile):
    from .binary_counter import counter_ports
    inputs,outputs = counter_ports(Vec3(0,0,0))
    for name,points in (inputs|outputs).items():
        for i,p in enumerate(points):
            key = f"{i}/value" if name=="value" else "gate/"+name
            if tile.probes[key]!=(p.x,p.y,p.z) or tile.blocks[(p.x,p.y,p.z)]!=DUST:
                raise ValueError(f"timer moved contact {key}")
    if tile.blocks.get((40,12,64))!=REDSTONE_BLOCK:
        raise ValueError("missing initial carry")


def _routes(tile,cell_blocks):
    _interface(tile)
    expected = _connections()
    points = {**tile.probes,"constant":(39,12,64)}
    pins = {name:_key(*p) for name,p in points.items()}
    inverse = {v:k for k,v in pins.items()}
    if len(inverse)!=len(pins) or len(pins)!=1228 or len(expected)!=390:
        raise ValueError("missing or aliased binary counter pin")
    codes = {SUPPORT:0,DUST:1}
    blocks = {_key(*p):codes.setdefault(b,len(codes)) for p,b in tile.blocks.items()}
    table = []
    for state in codes:
        props = dict(state.properties)
        if state.name=="minecraft:repeater":
            table.append((_DIRECTIONS[props["facing"]],int(props["delay"])))
        else:
            table.append((0,0) if state.name==DUST.name else None)
    seen,receivers = set(),set()
    longest = 0
    delays = {}
    for name,required in expected.items():
        sinks,conductors,dust = _walk((blocks,table,0),pins[name],inverse)
        actual = {inverse[p]:ticks for p,ticks in sinks.items()}
        if actual.keys()!=set(required):
            raise ValueError(f"wrong receiver or missing path on {name}")
        if not seen.isdisjoint(conductors) or not receivers.isdisjoint(actual):
            raise ValueError(f"shared conductor or receiver on {name}")
        seen.update(conductors)
        receivers.update(actual)
        longest = max(longest,dust)
        delays[name] = actual
    if receivers!=set(pins)-set(expected) or longest>14:
        raise ValueError("unaccounted bit contact or signal-strength violation")
    covered = {_key(*p) for p in cell_blocks}|seen|{p-_Y for p in seen}|{_key(40,12,64)}
    if covered!=blocks.keys():
        raise ValueError("untraced timer block or absent support")
    return delays,len(seen),longest


def trace_counter(tile,cell_blocks,*,period=PROFILE_56):
    """Check both centered captures and the coherent, unregistered output tails."""
    from .binary_counter import PUBLICATION_TICKS,VALID_TICKS,TICKET_TICKS
    if type(period) is not int or period not in (PROFILE_42,PROFILE_56):
        raise ValueError("unsupported binary timer pulse interval")
    routes,sites,longest = _routes(tile,cell_blocks)
    c = routes["gate/clk"]
    reset_pair = c["gate/valid.C"],routes["gate/rst"]["gate/valid.D"]
    ticket_pair = c["gate/ticket.C"],routes["gate/request_ticket"]["gate/ticket.D"]
    if reset_pair!=(26,26) or ticket_pair!=(41,50):
        raise ValueError("changed reset or ticket sampling phase")
    valid = reset_pair[0]+_Q+routes["gate/valid.Q"]["gate/cleared_valid"]
    ticket = ticket_pair[0]+_Q+routes["gate/ticket.Q"]["gate/cleared_ticket"]
    if (ticket,valid)!=(TICKET_TICKS,VALID_TICKS):
        raise ValueError("incorrect delay on reset returns")

    captures = []
    def sample(source,target,path,*,local=False):
        # A local feedback signal is observed on the next raw edge.
        # An incoming transfer is captured by the delayed copy of the
        # very same edge, including the longer turn to the eastern stack.
        launch = c[source+".C"]
        capture = c[target+".C"] + (period if local else 0)
        setup = capture-launch-_Q-path
        hold = period-setup
        captures.append((setup,hold,source,target))

    arrivals,clocks,tails = [],[],[]
    for bit in range(64):
        row = f"{bit}/"
        q,carry,reset = (row+p for p in ("q","emit","delay"))
        tap = c[q+".C"]
        if tap!=c[carry+".C"] or tap!=c[reset+".C"] or tap!=82+56*bit+8*(bit>=32):
            raise ValueError("unmatched register clocks")
        feedback = routes[row+"apply.Y"][q+".D"]+_GATE["WRITE_GUARD"]
        parity = routes[row+"next.Y"][row+"apply.A"]+_GATE["XOR"]+feedback
        advance = routes[row+"both.Y"][carry+".D"]+_GATE["AND"]
        own = routes[q+".Q"]
        sample(q,q,own[row+"next.A"]+parity,local=True)
        sample(q,carry,own[row+"both.A"]+advance,local=True)
        if bit:
            src = f"{bit-1}/emit"
            entered = routes[src+".Q"]
            sample(src,q,entered[row+"next.B"]+parity)
            sample(src,carry,entered[row+"both.B"]+advance)
        src = f"{bit-1}/delay" if bit else "gate/valid"
        forwarded = routes[src+".Q"]
        sample(src,reset,forwarded[reset+".D"])
        sample(src,q,forwarded[row+"apply.B"]+feedback)
        tail = own[row+"value"]
        arrivals.append(tap+_Q+tail)
        clocks.append(tap)
        tails.append(tail)

    dff = template_for("DFF",packed=True,folded=True)
    setup = min(row[0] for row in captures)
    hold = min(row[1] for row in captures)
    if (setup<dff.setup_ticks or hold<dff.hold_ticks or period//2<dff.minimum_clock_half_period
            or len(captures)!=382 or set(arrivals)!={PUBLICATION_TICKS}):
        raise ValueError("binary timer does not meet the physical capture window")
    return dict(registers=64,source_to_clock_ticks=clocks,output_ticks=tails,register_ticks=_Q,
                latency_ticks=arrivals[0],skew_ticks=max(arrivals)-min(arrivals),
                traced_positions=sites,longest_dust_run=longest,drivers=len(routes),
                driven_contacts=sum(map(len,routes.values())),storage_registers=len(c),
                raw_period_ticks=period,minimum_setup=setup,minimum_hold=hold,
                internal_capture_paths=len(captures),valid_clock_data=reset_pair,ticket_clock_data=ticket_pair,
                cleared_valid_ticks=valid,cleared_ticket_ticks=ticket,
                arrival_digest=sha256(json.dumps(routes,sort_keys=True).encode()).hexdigest(),
                runtime_verified=False)
