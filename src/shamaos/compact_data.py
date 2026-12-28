"""Collapse private AND/OR trees in already mapped processor data paths.

Every original boundary pin is retained, including repeated inputs. Only
hidden nets with one load can disappear. Check the delay at each individual
pin before merging. The regular routed setup and hold checks still apply.
"""
from __future__ import annotations

from .compact_aig import _finish, _graph, _inputs
from .hardware.logic import reduction_kind
from .hardware.register_timing import _GATE


# Each entry is (invert output, invert A, invert B) around an OR bus.
_POLARITY = {
    "OR": (False, False, False), "NOR": (True, False, False),
    "AND": (True, True, True), "NAND": (False, True, True),
    "ANDNOT": (True, True, False), "ORNOT": (False, False, True),
}


def compact_data(module: dict) -> tuple[dict, dict[str, int]]:
    order, kinds, drivers, frozen = _graph(module, data=True)
    cells = module["cells"].copy()
    removed = set()
    counts = dict(cells_before=len(cells), reductions_3=0, reductions_4=0)

    def choices(bit, invert, delay, depth):
        # Stop at this boundary, or absorb a private driver with the
        # matching sign. Limit the search even on a long inverter chain.
        yield (), ((bit, invert, delay),)
        name = drivers.get(bit)
        kind = kinds.get(name)
        if depth == 0:
            return
        if kind == "NOT":
            src, = _inputs(cells[name])
            for drop, pins in choices(src, not invert, delay + _GATE[kind], depth-1):
                yield (name, *drop), pins
        elif kind in _POLARITY and _POLARITY[kind][0] == invert:
            for drop, pins in branches(name, delay, depth-1):
                yield (name, *drop), pins

    def branches(name, delay, depth):
        a, b = _inputs(cells[name])
        kind = kinds[name]
        _, ia, ib = _POLARITY[kind]
        ticks = delay + _GATE[kind]
        for left, x in choices(a, ia, ticks, depth):
            for right, y in choices(b, ib, ticks, depth):
                if len(x) + len(y) <= 4:
                    yield left + right, x + y

    for name in reversed(order):
        if name in frozen or kinds.get(name) not in _POLARITY:
            continue
        invert = _POLARITY[kinds[name]][0]
        best = None
        for drop, pins in branches(name, 0, 3):
            if len(pins) < 3:
                continue
            negative = sum(inv for _, inv, _ in pins)
            kind = reduction_kind(len(pins), negative, invert)
            ticks = _GATE[kind]
            if any(ticks > old for _, _, old in pins):
                continue
            rank = (len(drop), -ticks, -len(pins))
            if best is None or rank > best[0]:
                best = rank, drop, pins, kind
        if best is None:
            continue
        _, drop, pins, kind = best
        # Physical input inverters are on the first lanes of the bus.
        ordered = sorted(pins, key=lambda term: not term[1])
        links = {p: [v[0]] for p, v in zip("ABCD"[:len(pins)], ordered, strict=True)}
        links["Y"] = cells[name]["connections"]["Y"]
        cells[name] = dict(cells[name], type=kind, connections=links,
                           port_directions={p: "output" if p == "Y" else "input" for p in links})
        counts[f"reductions_{len(pins)}"] += 1
        for inner in drop:
            removed.add(cells.pop(inner)["connections"]["Y"][0])
            del kinds[inner]
    return _finish(module, cells, removed, counts)
