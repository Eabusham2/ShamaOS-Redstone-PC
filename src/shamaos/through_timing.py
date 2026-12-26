"""Static timing across routed combinational paths that leave one partition.

Each compressed internal join still has both inputs and separate wire weights.
In particular the shortest port path in one module is never attached to an
unrelated outgoing path in the following module.
"""
from __future__ import annotations

from collections import defaultdict, deque

from .hardware.logic import normalize_cell_type, template_for
from .hardware.register_timing import _GATE
from .hardware.route_timing import delay_reader


def _network(links, owner, report):
    network = report.get("transfer_graph")
    if network is None:
        if report.get("input_to_output"):
            raise ValueError(f"missing routed transfer graph in {owner}")
        return 0
    keys = [(owner, name, idx) for name, idx in network["inputs"]]
    if len(set(keys)) != len(keys):
        raise ValueError("repeated transfer source")
    for i, (a, ta, b, tb) in enumerate(network["joins"]):
        target = owner, None, i
        if not (0 <= a < len(keys) and 0 <= b < len(keys)):
            raise ValueError("invalid combinational join")
        links(keys[a], target, ta, True)
        links(keys[b], target, tb, True)
        keys.append(target)
    outputs = {(r["port"], r["index"]) for r in report["input_to_output"]}
    for name, idx, driver, ticks in network["outputs"]:
        if not 0 <= driver < len(keys) or (name,idx) not in outputs:
            raise ValueError("invalid transfer output")
        outputs.remove((name,idx))
        links(keys[driver], (owner, name, idx), ticks, True)
    if outputs:
        raise ValueError("unrouted transfer output")
    return len(network["outputs"])


def through_shell(wiring, reports, launches, captures, pin):
    """Compute clock-specific bounds and external output timing in topological order."""
    tile = wiring.tile
    edges, indegree = defaultdict(list), {}
    def link(a, b, ticks, internal):
        if type(ticks) is not int or ticks < 0:
            raise ValueError("invalid combinational timing edge")
        edges[a].append((b,ticks,internal))
        indegree.setdefault(a,0)
        indegree[b] = indegree.get(b,0) + 1

    ports = sum(_network(link, owner, report) for owner, report in reports.items())
    for name, kind in tile.physical.cell_types.items():
        kind = normalize_cell_type(kind)
        if template_for(kind).edge_triggered:
            continue
        if kind not in _GATE:
            raise ValueError(f"unmodeled combinational shell cell {kind}")
        for key in template_for(kind).pins:
            if key != "Y":
                link((name,key), (name,"Y"), _GATE[kind], True)

    read = delay_reader(tile)
    external = {}
    for net in tile.physical.nets:
        a = pin(net.source)
        for row in read(net):
            b = pin(row.sink)
            link(a, b, row.ticks, False)
            if row.sink.name.startswith("port:"):
                if row.sink.pos in external:
                    raise ValueError("repeated exterior timing receiver")
                external[row.sink.pos] = b

    arrivals = defaultdict(dict)
    for node, stage in launches.items():
        if stage is not None:
            (bit, phase), low, high = stage
            arrivals[node][bit, False] = (phase+low, phase+high, node, node)

    # Keep the raw bit identity. Matching only a pin name such as clk could
    # accidentally treat the raw sampler and a core register as synchronous.
    pending = deque(node for node, n in indegree.items() if not n)
    visited = 0
    while pending:
        node = pending.popleft()
        visited += 1
        for successor, ticks, internal in edges[node]:
            for (bit, crossed), (low, high, first, last) in arrivals[node].items():
                key = bit, crossed or internal
                low, high = low + ticks, high + ticks
                previous = arrivals[successor].get(key)
                if previous is not None:
                    if previous[0] <= low:
                        low, first = previous[0], previous[2]
                    if previous[1] >= high:
                        high, last = previous[1], previous[3]
                arrivals[successor][key] = low, high, first, last
            indegree[successor] -= 1
            if not indegree[successor]:
                pending.append(successor)
    if visited != len(indegree):
        pending_nodes = [key for key, degree in indegree.items() if degree]
        raise ValueError(f"combinational loop in assembled shell near {pending_nodes[:5]}")

    dff = template_for("DFF")
    domains = {}
    crossings = 0
    for node, stage in captures.items():
        if stage is None:
            continue
        (target, phase), early, late = stage
        for (bit, crossed), (low, high, first, last) in arrivals[node].items():
            if not crossed:
                continue  # separately checked as a direct register handoff
            if target != bit:
                crossings += 1
                continue
            strict = node[0] in ("u_input","u_input_capture","u_panel_sample")
            setup = high + late - phase + (12 if strict else dff.setup_ticks)
            hold = low + early - phase - (12 if strict else dff.hold_ticks)
            row = domains.setdefault(bit, dict(clock_bit=bit, receiving_pins=0, minimum_period_ticks=0,
                                                minimum_hold_margin_ticks=None))
            row["receiving_pins"] += 1
            if setup > row["minimum_period_ticks"]:
                row.update(minimum_period_ticks=setup, critical_setup=dict(launch=list(last),capture=list(node)))
            if row["minimum_hold_margin_ticks"] is None or hold < row["minimum_hold_margin_ticks"]:
                row.update(minimum_hold_margin_ticks=hold, critical_hold=dict(launch=list(first),capture=list(node)))
    summary = dict(domains=list(domains.values()), combinational_outputs=ports, crossing_receivers=crossings,
                   nodes=visited, edges=sum(map(len,edges.values())))
    return summary, {point:arrivals[node] for point,node in external.items()}
