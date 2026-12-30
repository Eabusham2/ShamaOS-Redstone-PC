"""Collapse private gate trees in already mapped processor data paths.

Every original boundary pin is retained, including repeated inputs. Only
hidden nets with one load can disappear. Check the delay at each individual
pin before merging. The regular routed setup and hold checks still apply.
"""
from __future__ import annotations

from functools import cache
from itertools import permutations

from .compact_aig import _finish, _graph, _inputs
from .hardware.logic import REDUCTION_INPUTS, REDUCTION_LAYOUTS, reduction_kind, template_for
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
    """Re-read the actual pins and prove the replacement before deleting cells."""
    expected = template_for(kind).pins.keys()
    if (links.keys() != expected or any(len(pin) != 1 for pin in links.values())
            or links["Y"] != cells[root]["connections"]["Y"]):
        raise ValueError("data fold changed its output or pin interface")
    pins = [links[pin][0] for pin in sorted(expected-{"Y"})]
    remaining = list(pins)
    columns = dict(zip(dict.fromkeys(pins), _INPUT_COLUMNS))
    pending = set(drop)
    if len(pending) != len(drop):
        raise ValueError("duplicate private gate in data fold")

    def original(node, ticks):
        ticks += _GATE[kinds[node]]
        values = []
        for bit in _inputs(cells[node]):
            child = drivers.get(bit)
            if child in pending:
                pending.remove(child)
                values.append(original(child, ticks))
            else:
                if bit not in remaining or ticks < _GATE[kind]:
                    raise ValueError("data fold changed a load or lengthened a pin path")
                remaining.remove(bit)
                values.append(columns[bit])
        return _evaluate(kinds[node], values)

    before = original(root, 0)
    after = _evaluate(kind, [columns[bit] for bit in pins])
    rows = 1 << len(columns)
    if pending or remaining or (before ^ after) & ((1 << rows)-1):
        raise ValueError("data fold changed the truth table or private boundary")
    return rows


def compact_data(module: dict, *, wide=False, compounds=False) -> tuple[dict, dict[str, int]]:
    """Apply reductions, then optionally match additional private gate trees.

    The original module stays immutable. The additional pass also preserves
    distinct repeated uses of a boundary net and the original root output.
    """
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
    module, counts = _finish(module, cells, removed, counts)
    if compounds:
        return _compact_compounds(module, counts, limit)
    return module, counts


# Use the physical pin order, including the independent S pin on a mux.
# Never consume a buffer, write guard, clock combiner or storage cell.
_FUNCTIONS = {
    **_ORIGINAL,
    "XOR": lambda a, b: a ^ b, "XNOR": lambda a, b: ~(a ^ b),
    "MUX": lambda a, b, s: (a & ~s) | (b & s),
    "NMUX": lambda a, b, s: ~((a & ~s) | (b & s)),
    "AO21": lambda a, b, c: (a & b) | c,
    "AO22": lambda a, b, c, d: (a & b) | (c & d),
    "AOI3": lambda a, b, c: ~((a & b) | c),
    "AOI4": lambda a, b, c, d: ~((a & b) | (c & d)),
    "OAI3": lambda a, b, c: ~((a | b) & c),
    "OAI4": lambda a, b, c, d: ~((a | b) & (c | d)),
    "CARRY_JOIN": lambda a, b, c: (a & ~b) | c,
}


_MATCHABLE = _FUNCTIONS.keys() | REDUCTION_LAYOUTS.keys()


def _evaluate(kind, values):
    """Evaluate packed truth columns. Python's leading sign bits are ignored."""
    if kind in _FUNCTIONS:
        return _FUNCTIONS[kind](*values)
    size, negative, invert = REDUCTION_LAYOUTS[kind]
    if len(values) != size:
        raise ValueError("wrong reduction input count")
    bus = 0
    for i, value in enumerate(values):
        bus |= ~value if i < negative else value
    return ~bus if invert else bus


@cache
def _compound_index():
    """Match every legal input ordering once, using four independent slots."""
    tables = {}
    for kind in _FUNCTIONS:
        ports = tuple(sorted(template_for(kind).pins.keys() - {"Y"}))
        if not 2 <= len(ports) <= 4:
            continue
        mask = (1 << (1 << len(ports))) - 1
        for order in permutations(range(len(ports))):
            vector = _evaluate(kind, [_INPUT_COLUMNS[i] for i in order]) & mask
            # Equivalent permutations of one template need only one entry.
            tables.setdefault((len(ports), vector), (kind, tuple(zip(ports, order))))
    return tables


def _compound_cuts(name, cells, kinds, drivers, limit):
    """Enumerate small private trees, stopping at each possible boundary.

    A repeated input gets a separate slot even where both occurrences have
    the same signal ID. Bound the search to four levels and at most
    four pins in normal mode or eight in wide mode.
    """
    def children(node, ticks, depth):
        ticks += _GATE[kinds[node]]
        return tuple((b, ticks, depth+1) for b in _inputs(cells[node]))

    def expand(todo, pins, dropped):
        if not todo:
            if dropped:
                yield dropped, pins
            return
        bit, ticks, depth = todo[0]
        if bit in ("x", "z"):
            return
        rest = todo[1:]
        yield from expand(rest, pins+((bit, ticks),), dropped)
        child = drivers.get(bit)
        if depth >= 4 or kinds.get(child) not in _MATCHABLE:
            return
        expanded = children(child, ticks, depth) + rest
        if len(pins)+len(expanded) <= limit:
            yield from expand(expanded, pins, dropped+(child,))

    initial = children(name, 0, 0)
    if len(initial) <= limit:
        yield from expand(initial, (), ())


def _compound_signature(name, dropped, cells, kinds, drivers):
    """Match the unconstrained inputs in the left-to-right traversal order."""
    columns = iter(_INPUT_COLUMNS)

    def visit(node):
        return _evaluate(kinds[node], [
            visit(child) if (child := drivers.get(bit)) in dropped else next(columns)
            for bit in _inputs(cells[node])])

    return visit(name)


def _compact_compounds(module, counts, limit):
    # Rebuild ownership after the preceding wide reductions. Only a
    # private one-load driver can disappear. Walk from outputs back to
    # inputs so every candidate is still in its original mapped form.
    order, kinds, drivers, frozen = _graph(module, data=True)
    cells = module["cells"].copy()
    removed = set()
    tables = _compound_index()
    counts.update(compound_folds=0, compound_assignments=0)
    for name in reversed(order):
        if name in frozen or kinds.get(name) not in _MATCHABLE:
            continue
        best = None
        for drop, pins in _compound_cuts(name, cells, kinds, drivers, limit):
            if len(pins) < 2:
                continue
            mask = (1 << (1 << len(pins))) - 1
            truth = _compound_signature(name, drop, cells, kinds, drivers) & mask
            target = tables.get((len(pins), truth))
            if target is not None:
                kind, slots = target
            else:
                # A signed OR bus has exactly one zero row. Its inverse
                # has exactly one one row. That exceptional assignment
                # identifies the negative pins without an 8! search.
                if len(pins) < 3 or truth.bit_count() not in (1, mask.bit_count()-1):
                    continue
                invert = truth.bit_count() == 1
                row = (truth if invert else (mask ^ truth)).bit_length()-1
                kind = reduction_kind(len(pins), row.bit_count(), invert)
                order_by_sign = sorted(range(len(pins)), key=lambda i: not (row & (1 << i)))
                slots = tuple(zip(REDUCTION_INPUTS[:len(pins)], order_by_sign, strict=True))
            if any(_GATE[kind] > ticks for _, ticks in pins):
                continue
            rank = (len(drop), -_GATE[kind])
            if best is None or rank > best[0]:
                best = rank, kind, slots, drop, pins
        if best is None:
            continue
        _, kind, slots, drop, pins = best
        links = {pin: [pins[index][0]] for pin, index in slots}
        links["Y"] = cells[name]["connections"]["Y"]
        rows = _verify_fold(name, drop, kind, links, cells, kinds, drivers)
        cells[name] = dict(cells[name], type=kind, connections=links,
                           port_directions={p: "output" if p == "Y" else "input" for p in links})
        counts["compound_folds"] += 1
        counts["compound_assignments"] += rows
        counts["verified_assignments"] += rows
        key = "compound_"+kind.lower()
        counts[key] = counts.get(key, 0)+1
        for child in drop:
            removed.add(cells.pop(child)["connections"]["Y"][0])
            del kinds[child]
    counts["compound_removed_cells"] = len(removed)
    earlier_cells, earlier_nets = counts["removed_cells"], counts["removed_netnames"]
    result, counts = _finish(module, cells, removed, counts)
    counts["removed_cells"] += earlier_cells
    counts["removed_netnames"] += earlier_nets
    return result, counts
