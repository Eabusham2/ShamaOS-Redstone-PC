"""Leave a measured Q-to-D delay budget on each processor net."""
from __future__ import annotations

from . import register_timing as timing
from .partition_placement import PlacementError


def _level(head, tail, minimum):
    """Assign a gate its arrival floor, proportionally to its path position."""
    return (minimum*head + (head+tail)//2)//(head+tail)


def deadlines(graph, plan, root):
    """Reserve a lower bound on wire delay for the entire original data DAG.

    For a path with old minimum data delay T, each Q starts at zero, each D
    needs T ticks, and a gate receives a floor between them. If an arc's
    wire plus gate delay covers the rise in floors, summing over any path
    still gives at least T. Check this inequality on the original graph
    as well. A shared signal takes the largest requirement of its fanout.
    """
    kinds = bytearray()
    for entity in plan["entities"]:
        if entity["kind"] == "port":
            kinds.append(timing._INPUT if entity["direction"] == "input" else timing._OUTPUT)
        else:
            name = timing.normalize_cell_type(entity["cell_type"])
            kinds.append(timing._REG if name == "DFF" else timing._KIND[name])
    paths = timing._DataGraph(plan, root, kinds)
    if not paths.order_gates() or len(paths.groups) != 1:
        raise PlacementError("processor bus requires one acyclic clock domain")
    if len({paths.ticks[2*i+1] for i in paths.registers}) != 1:
        raise PlacementError("processor bus requires a matched register clock")
    heads = paths.forward(paths.registers)
    tails = paths.backward()
    minimum = min(tails.low[i] for i in paths.registers if tails.high[i] >= 0)
    if minimum < 1:
        raise PlacementError("processor lacks a positive hold budget")

    def floor(i):
        if kinds[i] == timing._REG or tails.high[i] < 0 or heads.high[i] < 0:
            return 0
        return _level(heads.low[i], tails.low[i], minimum)

    required = {}
    for dst in (*paths.registers, *paths.order):
        capture = kinds[dst] == timing._REG
        earliest = minimum if capture else floor(dst)
        delay = 0 if capture else timing._DELAY[kinds[dst]]
        if earliest <= delay:
            continue
        for slot in ((2*dst,) if capture else paths.gate_slots(dst)):
            src = paths.source[slot]
            if src < 0 or heads.high[src] < 0:
                continue
            wire = earliest-delay-floor(src)
            if wire <= 0:
                continue
            if wire > paths.ticks[slot]-delay:
                raise PlacementError("processor arc cannot meet the original hold budget")
            required[src] = max(wire, required.get(src, 0))
    return {b:required[s.source.entity] for b,s in graph.signals.items() if s.source.entity in required}
