"""Pin-level and logical checks for isolated multi-input data reductions."""
from itertools import product

import pytest

from shamaos.hardware.logic import reduction_kind, template_for
from shamaos.hardware.register_timing import _GATE
from shamaos.model import Vec3
from test_logic_cells import BoundedRedstone


@pytest.mark.parametrize("size,negative,invert", [
    (size, neg, inv) for size in (3, 4) for neg in range(size+1) for inv in (False, True)
])
def test_reduction_pins_all_transitions_and_no_backfeed(size, negative, invert):
    name = reduction_kind(size, negative, invert)
    template = template_for(name)
    pins = [template.pins[k] for k in "ABCD"[:size]]
    out = template.pins["Y"]
    point = out.x, out.y, out.z
    delay = _GATE[name]
    model = BoundedRedstone(template.emitter(Vec3(0, 0, 0), name))
    vectors = tuple(product((0, 1), repeat=size))

    def expected(bits):
        return any(value != (i < negative) for i, value in enumerate(bits)) != invert

    for before, after in product(vectors, repeat=2):
        for pin, value in zip(pins, before, strict=True):
            model.set_pin(pin, value)
        model.advance(8)
        for pin, value in zip(pins, after, strict=True):
            model.set_pin(pin, value)
        trace = model.advance(delay+3)
        assert [bool(t[point]) for t in trace] == [expected(before)]*(delay-1) + [expected(after)]*4
        for pin, value in zip(pins, after, strict=True):
            assert all(bool(t[pin.x, pin.y, pin.z]) == value for t in trace)


def test_all_binary_trees_keep_boolean_function_pin_loads_and_per_input_delays():
    from copy import deepcopy
    from shamaos.compact_data import compact_data
    from shamaos.hardware.logic import normalize_cell_type
    from test_compact_aig import gate, module, loads

    # Independent truth tables with each of the four inputs represented
    # by a 16-bit vector of its value under every possible assignment.
    ops = {"OR": lambda a,b: a|b, "AND": lambda a,b: a&b,
           "NOR": lambda a,b: ~(a|b), "NAND": lambda a,b: ~(a&b),
           "ANDNOT": lambda a,b: a&~b, "ORNOT": lambda a,b: a|~b}
    shapes = {reduction_kind(n, k, inv): (k, inv) for n in (3, 4)
              for k in range(n+1) for inv in (True, False)}

    def evaluate(m):
        drivers = {c["connections"]["Y"][0]: c for c in m["cells"].values()}

        def visit(bit):
            if bit not in drivers:
                return (0xaaaa, 0xcccc, 0xf0f0, 0xff00)[bit-2], {bit: 0}
            c = drivers[bit]
            kind = normalize_cell_type(c["type"])
            pins = c["connections"]
            args, delays = zip(*(visit(pins[k][0]) for k in "ABCD" if k in pins))
            if kind == "NOT":
                val = ~args[0]
            elif kind in ops:
                val = ops[kind](*args)
            else:
                n, inv = shapes[kind]
                val = 0
                for i, arg in enumerate(args):
                    val |= ~arg if i < n else arg
                if inv:
                    val = ~val
            return val & 0xffff, {k: t+_GATE[kind] for d in delays for k,t in d.items()}

        return visit(12)

    folded = set()
    for a, b, out in product(ops, repeat=3):
        left = gate(a, 7, 2, 3)
        for tree in [
            [left, gate(b, 9, 4, 5), gate(out, 12, 7, 9)],
            [left, gate(b, 9, 7, 4), gate(out, 12, 5, 9)],
            [left, gate("NOT", 8, 7), gate(b, 9, 4, 5), gate(out, 12, 8, 9)],
            [left, gate("NOT", 8, 4), gate(out, 12, 7, 8)],
        ]:
            m = module(*tree)
            original = deepcopy(m)
            after, stats = compact_data(m)
            assert original == m
            old, paths = evaluate(m)
            new, moved = evaluate(after)
            assert old == new and paths.keys() == moved.keys()
            assert all(t <= paths[k] for k,t in moved.items())
            assert all(loads(m)[k] == n for k,n in loads(after).items())
            assert len(after["cells"]) + stats["removed_cells"] == len(tree)
            assert len(after["netnames"]) == len(after["cells"])
            folded.update(c["type"] for c in after["cells"].values() if c["type"] in shapes)
    assert len(folded) >= 12


def test_protected_control_paths_shared_nets_and_fast_taps_remain_intact():
    from shamaos.compact_data import compact_data
    from test_compact_aig import gate, module

    def pair():
        return module(gate("AND", 10, 2, 3), gate("AND", 12, 10, 4))

    assert compact_data(pair())[1]["removed_cells"] == 1
    # An OR with a direct positive input takes two ticks. One negative
    # lane would make the other input wait three on a shared bus.
    m = module(gate("NAND", 10, 2, 3), gate("OR", 12, 10, 4))
    assert compact_data(m)[0] == m
    for change in ("port", "alias", "cell", "guard", "control", "mux", "fanout", "clock"):
        m = pair()
        if change == "port":
            m["ports"]["result"]["bits"].append(10)
        if change == "alias":
            m["netnames"]["$bit10"]["hide_name"] = 0
        if change == "cell":
            m["cells"]["$g10"]["attributes"]["keep"] = "1"
        if change == "guard":
            m["netnames"]["$bit10"]["attributes"]["init"] = "0"
        if change == "control":
            m["netnames"]["rst"] = dict(bits=[3], hide_name=1)
        if change == "mux":
            g = gate("MUX", 15, 2, 5)
            g["connections"]["S"] = [12]
            g["port_directions"]["S"] = "input"
            m["cells"]["$mux"] = g
            m["netnames"]["startup"] = dict(bits=[15], hide_name=1)
        if change == "fanout":
            m["cells"]["$other"] = gate("OR", 13, 10, 5)
        if change == "clock":
            m["cells"]["$ff"] = dict(type="DFF", connections={"D":[2], "C":[12], "Q":[16]})
        assert compact_data(m)[0] == m, change


@pytest.mark.parametrize("top", ["shama_cpu", "shama_gpu"])
def test_processor_map_receipt_and_graph_preserve_the_four_inputs(top, tmp_path):
    import json
    from shamaos.bounded_checkpoint import sha
    from shamaos.hardware.partition_planner import Graph
    from shamaos.machine_build import _compact_gates
    from test_compact_aig import gate, module

    source = module(gate("AND", 8, 2, 3), gate("AND", 9, 4, 5), gate("AND", 12, 8, 9))
    path = tmp_path / "mapped.json"
    path.write_text(json.dumps({"modules": {top: source}}))
    old = sha(path)
    counts = _compact_gates(top, path, data=True)
    assert counts["removed_cells"] == 2 and counts["reductions_4"] == 1
    assert counts["verified_assignments"] == 16
    receipt = json.loads(path.with_suffix(".folds.json").read_bytes())
    assert receipt["original_sha256"] == old and receipt["compact_sha256"] == sha(path) != old
    assert Graph.read(path, top).cell_count == 1
    merged, = json.loads(path.read_bytes())["modules"][top]["cells"].values()
    assert merged["type"] == "AND4"
    assert merged["connections"] == {"A":[2], "B":[3], "C":[4], "D":[5], "Y":[12]}
    for unrelated in ("shama_clock_control", "shama_input_capture", "shama_soc"):
        with pytest.raises(ValueError, match="only to the compact CPU"):
            _compact_gates(unrelated, path, data=True)


def test_reduction_through_dense_route_uses_less_space_and_keeps_registers(tmp_path):
    import shutil
    from shamaos.machine_build import _compact_gates
    from tools.measure_density import measure, synthesize_json

    if not shutil.which("yosys"):
        pytest.skip("Yosys required for isolated reduction mapping")
    src = tmp_path / "example.sv"
    src.write_text("""module shama_gpu(input clk, input [7:0] data, output reg q);
        reg [7:0] x;
        always @(posedge clk) begin x<=data; q<=&x; end
    endmodule
    """)
    path = tmp_path / "sample.json"
    synthesize_json([src], top="shama_gpu", output_json=path, mapping_mode="abc-data")
    # This nine-register scratch circuit fits in a temporary test directory.
    before = measure(path, "shama_gpu", tmp_path/"before", "dense", reserve_bytes=256 << 20)
    assert _compact_gates("shama_gpu", path, data=True)["removed_cells"] > 0
    after = measure(path, "shama_gpu", tmp_path/"after", "dense", reserve_bytes=256 << 20)
    assert before["registers"] == after["registers"] == 9
    assert after["minimum_hold_margin_ticks"] > 0
    assert after["minimum_period_ticks"] <= before["minimum_period_ticks"]
    assert after["occupied_chunks"] <= before["occupied_chunks"]


def test_generator_verifies_each_fold_before_writing_and_retains_shared_inputs(tmp_path, monkeypatch):
    import json
    from shamaos import compact_data
    from shamaos.machine_build import _compact_gates
    from test_compact_aig import gate, module, loads

    shared = module(gate("AND", 10, 2, 3), gate("AND", 12, 10, 3))
    merged, counts = compact_data.compact_data(shared)
    assert counts["verified_assignments"] == 4
    assert loads(merged)[3] == loads(shared)[3] == 2

    path = tmp_path / "sample.json"
    source = json.dumps({"modules": {"shama_cpu": shared}})
    path.write_text(source)
    # Inject a matching bug. A smaller cell count and identical boundary
    # loads cannot justify publishing the wrong gate.
    monkeypatch.setattr(compact_data, "reduction_kind", lambda *a: "OR3")
    with pytest.raises(ValueError, match="truth table"):
        _compact_gates("shama_cpu", path, data=True)
    assert path.read_text() == source and not path.with_suffix(".folds.json").exists()
