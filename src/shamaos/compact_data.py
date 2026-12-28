"""Collapse private AND/OR trees in already mapped processor data paths.

Every original boundary pin is retained, including repeated inputs. Only
hidden nets with one load can disappear. Check the delay at each individual
pin before merging. The regular routed setup and hold checks still apply.
"""
from __future__ import annotations

from .compact_aig import _finish, _graph, _inputs
from .hardware.logic import REDUCTION_INPUTS, REDUCTION_LAYOUTS, reduction_kind
from .hardware.register_timing import _GATE


# Each entry is (invert output, invert A, invert B) around an OR bus.
_POLARITY = {
    "OR": (False, False, False), "NOR": (True, False, False),
    "AND": (True, True, True), "NAND": (False, True, True),
    "ANDNOT": (True, True, False), "ORNOT": (False, False, True),
}


# Pack up to 256 truth-table rows into one integer. A constant
# may stand for either input here, which is stronger than testing its
# one tied level. Repeated boundary bits must retain all their loads.
_INPUT_COLUMNS = tuple(sum(1 << row for row in range(1 << len(REDUCTION_INPUTS)) if row & (1 << i))
                       for i in range(len(REDUCTION_INPUTS)))
_ORIGINAL = {
    "OR": lambda a, b: a | b, "NOR": lambda a, b: ~(a | b),
    "AND": lambda a, b: a & b, "NAND": lambda a, b: ~(a & b),
    "ANDNOT": lambda a, b: a & ~b, "ORNOT": lambda a, b: a | ~b,
    "NOT": lambda a: ~a,
}


def _verify_fold(root, drop, kind, links, cells, kinds, drivers):
    """Check the actual rewired pins independently of the matching rules."""
    size, negative, invert = REDUCTION_LAYOUTS[kind]
    pins = [links[p][0] for p in REDUCTION_INPUTS[:size]]
    columns = dict(zip(dict.fromkeys(pins), _INPUT_COLUMNS))
    remaining = list(pins)
    private = set(drop)

    def original(name, ticks):
        op = kinds[name]
        ticks += _GATE[op]
        args = []
        for bit in _inputs(cells[name]):
            source = drivers.get(bit)
            if source in private:
                private.remove(source)
                args.append(original(source, ticks))
            else:
                if bit not in remaining or ticks < _GATE[kind]:
                    raise ValueError("data reduction changed a load or lengthened a pin path")
                remaining.remove(bit)
                args.append(columns[bit])
        return _ORIGINAL[op](*args)

    prior = original(root, 0)
    bus = 0
    for i, bit in enumerate(pins):
        bus |= ~columns[bit] if i < negative else columns[bit]
    if invert:
        bus = ~bus
    if (remaining or private or links["Y"] != cells[root]["connections"]["Y"]
            or (prior ^ bus) & ((1 << (1 << len(columns))) - 1)):
        raise ValueError("data reduction does not reproduce the original truth table and boundary")
    return 1 << len(columns)


def compact_data(module: dict, *, wide=False) -> tuple[dict, dict[str, int]]:
    order, kinds, drivers, frozen = _graph(module, data=True)
    cells = module["cells"].copy()
    removed = set()
    limit = len(REDUCTION_INPUTS) if wide else 4
    counts = dict(cells_before=len(cells), verified_assignments=0)
    counts.update({f"reductions_{size}":0 for size in range(3,limit+1)})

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
                if len(x) + len(y) <= limit:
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
        links = {p: [v[0]] for p, v in zip(REDUCTION_INPUTS[:len(pins)], ordered, strict=True)}
        links["Y"] = cells[name]["connections"]["Y"]
        counts["verified_assignments"] += _verify_fold(name, drop, kind, links, cells, kinds, drivers)
        cells[name] = dict(cells[name], type=kind, connections=links,
                           port_directions={p: "output" if p == "Y" else "input" for p in links})
        counts[f"reductions_{len(pins)}"] += 1
        for inner in drop:
            removed.add(cells.pop(inner)["connections"]["Y"][0])
            del kinds[inner]
    return _finish(module, cells, removed, counts)
