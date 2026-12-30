"""Exhaustive gate truth, pin timing, ownership and small wired comparisons."""
from collections import Counter
from copy import deepcopy
from itertools import product

import pytest

from shamaos import compact_data
from shamaos.hardware.logic import REDUCTION_LAYOUTS, normalize_cell_type, template_for
from shamaos.hardware.register_timing import _GATE
from test_compact_aig import loads, module
from tools.measure_processor_folds import check_boundary, route_example


# Truth table row index A + 2*B + 4*C + 8*D (S replaces C on a mux).
# Keep the expected tables separate from the production matching equations.
TABLES = {
    "NOT": 0x1, "AND": 0x8, "NAND": 0x7, "OR": 0xe, "NOR": 0x1,
    "ANDNOT": 0x2, "ORNOT": 0xb, "XOR": 0x6, "XNOR": 0x9,
    "AO21": 0xf8, "AOI3": 0x07, "OAI3": 0x1f, "CARRY_JOIN": 0xf2,
    "AO22": 0xf888, "AOI4": 0x0777, "OAI4": 0x111f,
    "MUX": 0xca, "NMUX": 0x35,
}


def _gate(kind, out, *args):
    names = sorted(template_for(kind).pins.keys()-{"Y"})
    pins = {key: [bit] for key, bit in zip(names, args, strict=True)}
    pins["Y"] = [out]
    return dict(type=kind, hide_name=1, connections=pins,
                port_directions={k: "output" if k == "Y" else "input" for k in pins})


def _result(m, data):
    signals = dict(zip(m["ports"]["args"]["bits"], data, strict=True))
    signals.update({"0": 0, "1": 1})
    drivers = {cell["connections"]["Y"][0]: cell for cell in m["cells"].values()}
    delays = []

    def walk(bit, delay):
        if bit in signals:
            delays.append((bit, delay))
            return int(signals[bit])
        cell = drivers[bit]
        pins = cell["connections"]
        kind = normalize_cell_type(cell["type"])
        values = [walk(pins[p][0], delay+_GATE[kind]) for p in sorted(pins) if p != "Y"]
        if kind in REDUCTION_LAYOUTS:
            _, negative, invert = REDUCTION_LAYOUTS[kind]
            return int(any(v != (i < negative) for i, v in enumerate(values)) != invert)
        row = sum(v << i for i, v in enumerate(values))
        return (TABLES[kind] >> row) & 1

    return walk(12, 0), sorted(delays, key=lambda item: (repr(item[0]), item[1]))


def _compare(source, *, wide=True):
    saved = deepcopy(source)
    old, prior = compact_data.compact_data(source, wide=wide)
    new, stats = compact_data.compact_data(source, wide=wide, compounds=True)
    assert source == saved
    check_boundary(old, new)
    assert new["attributes"] == source["attributes"]
    assert stats["removed_cells"] == len(source["cells"])-len(new["cells"])
    assert stats["removed_netnames"] == len(source["netnames"])-len(new["netnames"])
    assert stats["compound_removed_cells"] == len(old["cells"])-len(new["cells"])
    assert stats["verified_assignments"] == prior["verified_assignments"]+stats["compound_assignments"]
    for values in product((0, 1), repeat=len(source["ports"]["args"]["bits"])):
        a, before = _result(source, values)
        b, after = _result(new, values)
        assert a == b
        assert all(i == j and t <= s for (i, s), (j, t) in zip(before, after, strict=True))
    return new, stats


@pytest.mark.parametrize("target,network", [
    ("CARRY_JOIN", [("ORNOT", 10, 3, 2), ("ORNOT", 12, 4, 10)]),
    ("AO22", [("AND", 10, 2, 3), ("AND", 11, 4, 5), ("OR", 12, 10, 11)]),
    ("AO21", [("AOI3", 10, 2, 3, 4), ("NOT", 12, 10)]),
    ("AOI3", [("AO21", 10, 4, 2, 3), ("NOT", 12, 10)]),
    ("AOI4", [("AND", 10, 4, 5), ("AOI3", 12, 2, 3, 10)]),
    ("OAI4", [("OR", 10, 4, 5), ("OAI3", 12, 2, 3, 10)]),
    ("MUX", [("NOT", 10, 4), ("MUX", 12, 2, 3, 10)]),
    ("NMUX", [("MUX", 10, 2, 3, 4), ("NOT", 12, 10)]),
    ("XOR", [("NOT", 10, 3), ("XNOR", 12, 2, 10)]),
    ("XNOR", [("XOR", 10, 2, 3), ("NOT", 12, 10)]),
    ("ANDNOT", [("ORNOT", 10, 3, 2), ("NOT", 12, 10)]),
])
def test_private_products_and_signs(target, network):
    source = module(*(_gate(*args) for args in network))
    new, stats = _compare(source)
    result, = new["cells"].values()
    assert result["type"] == target
    assert stats["compound_folds"] == 1 and stats["compound_"+target.lower()] == 1
    if target == "CARRY_JOIN":
        assert result["connections"] == {"A": [2], "B": [3], "C": [4], "Y": [12]}


def test_direct_short_paths_are_not_lengthened_even_when_truth_matches():
    # C is a two-tick OR input. A CARRY_JOIN would take three ticks.
    source = module(_gate("ANDNOT", 10, 2, 3), _gate("OR", 12, 10, 4))
    assert _compare(source)[0] == source
    # The independent S input prevents an input-inverted mux replacement.
    source = module(_gate("NOT", 10, 3), _gate("MUX", 12, 2, 10, 4))
    assert _compare(source)[0] == source


def test_repeated_inputs_and_ties_retain_every_load():
    source = module(_gate("AND", 10, "1", 2), _gate("AND", 11, 2, "0"), _gate("OR", 12, 10, 11))
    new, stats = _compare(source)
    assert new["cells"]["$g12"]["type"] == "AO22"
    assert stats["compound_assignments"] == 8
    assert loads(new) == Counter({2: 2, "1": 1, "0": 1, 12: 1})


def test_wide_reduction_after_a_previously_mapped_bus():
    source = module(_gate("OR4", 10, 2, 3, 4, 5), _gate("OR4", 11, 6, 7, 8, 9),
                    _gate("OR", 12, 10, 11))
    source["ports"]["args"]["bits"] = list(range(2, 10))
    assert _compare(source, wide=False)[0] == source
    new, stats = _compare(source)
    assert new["cells"]["$g12"]["type"] == "OR8" and stats["compound_assignments"] == 256


@pytest.mark.parametrize("protection", ["port", "alias", "keep", "guard", "fanout", "clock", "startup", "rst"])
def test_control_and_nonprivate_boundaries_never_disappear(protection):
    m = module(_gate("ORNOT", 10, 3, 2), _gate("ORNOT", 12, 4, 10))
    if protection == "port":
        m["ports"]["result"]["bits"].append(10)
    elif protection == "alias":
        m["netnames"]["$bit10"]["hide_name"] = 0
    elif protection == "keep":
        m["cells"]["$g10"]["attributes"] = {"keep": "1"}
    elif protection == "guard":
        m["cells"]["$guard"] = _gate("WRITE_GUARD", 13, 12, 5)
    elif protection == "fanout":
        m["cells"]["$fanout"] = _gate("AND", 13, 10, 2)
    elif protection == "clock":
        m["cells"]["$ff"] = dict(type="DFF", connections=dict(C=[12], D=[3], Q=[13]))
    elif protection == "startup":
        m["netnames"]["startup"] = dict(hide_name=1, bits=[12])
    else:
        m["netnames"]["rst"] = dict(hide_name=1, bits=[2])
    after, stats = compact_data.compact_data(m, wide=True, compounds=True)
    assert after == m and stats["compound_folds"] == 0


def test_actual_carry_polarity_is_checked_after_matching(monkeypatch):
    source = module(_gate("ORNOT", 10, 3, 2), _gate("ORNOT", 12, 4, 10))
    tables = dict(compact_data._compound_index())
    # Deliberately reverse incoming and cancel after matching the tree.
    for key, (kind, slots) in tables.items():
        if kind == "CARRY_JOIN":
            a, b, c = slots
            tables[key] = (kind, ((a[0], b[1]), (b[0], a[1]), c))
    monkeypatch.setattr(compact_data, "_compound_index", lambda: tables)
    with pytest.raises(ValueError, match="truth table"):
        compact_data.compact_data(source, compounds=True)


@pytest.mark.parametrize("kind", ["CARRY_JOIN", "AO22", "NMUX"])
def test_registered_gate_probe_preserves_inputs_and_timing(tmp_path, kind):
    measurements = route_example(tmp_path, kind)
    before, after = measurements["wide"], measurements["compounds"]
    assert before["registers"] == after["registers"]
    assert after["cells"] < before["cells"]
    assert before["minimum_hold_margin_ticks"] > 0 and after["minimum_hold_margin_ticks"] > 0
    assert after["minimum_period_ticks"] <= before["minimum_period_ticks"]
    assert after["occupied_chunks"] <= before["occupied_chunks"]
