"""Planning estimates must stay separate from placed machine geometry."""
import pytest

from tools import estimate_chunks as model


def test_making_the_fifo_smaller_cannot_scale_unrelated_hardware():
    modules = model.system.PARTITION_SPECS + model.system.INPUT_HELPERS
    weights = {key:10000 for key,_ in modules if key!="u_clock_control"}
    weights.update(u_shell_logic=1900, u_input=model.REFERENCE_FIFO_WEIGHT)
    names = [key for key,_ in modules] + ["u_shell_logic", "u_panel_pulse", None]
    names += [bank for banks in model.system.PRIVATE_BANKS.values() for bank in banks]
    before = model._sizes(names, weights, 1921, 1, 1, (266,278,110))
    after = model._sizes(names, dict(weights,u_input=8000), 1921, 1, 1, (266,278,110))
    assert after.pop("u_input").occupied < before.pop("u_input").occupied
    assert after == before


def test_only_live_abstract_arrays_need_memory_allowances():
    rom = {"$auto$proc_rom.cc:150:do_switch$1": {"size":64,"width":32}}
    indexed = dict(rom, w={"size":16,"width":32})
    assert model._memory_cost({}) == 0
    assert model._memory_cost({"memories":rom}) == 1.3*2048
    assert model._memory_cost({"memories":indexed}) == 1.3*2048 + 19*512


def test_higher_and_lower_routes_use_the_same_coordinate_scale():
    sizes = {None:model.Estimate(2,4,0), "cpu":model.Estimate(12,4,30),
             "cache":model.Estimate(8,3,8)}
    nets = [("cpu", "cache", None)]*4
    placement = {"cpu":(0,-48), "cache":(6,0), None:(0,0)}
    before, after = {}, {}
    model._project(sizes, placement, nets, metrics=before)
    combined, wire, extra = model._project(sizes, placement, nets, interior=True, metrics=after)
    assert after["wire_steps"] < before["wire_steps"] and after["interior_trunks"] == 4
    assert 0 < extra <= wire.occupied < combined.occupied
    assert combined.occupied == 38 + extra
    assert after["component_envelopes"] == 12*4 + 8*3
    assert after["unused_inside_envelopes"] == (
        after["component_envelopes"] - combined.occupied + after["wires_outside_envelopes"])


def test_shared_signals_and_opaque_banks_count_once(monkeypatch):
    monkeypatch.setattr(model.system, "PARTITION_SPECS", (("u_cpu","cpu"), ("u_input","input")))
    monkeypatch.setattr(model.system, "INPUT_HELPERS", ())
    monkeypatch.setattr(model.system, "PRIVATE_BANKS", {"u_cpu": ("u_call_stack",)})

    def child(kind, bits):
        return {"type":kind, "connections":{"A":bits, "Y":[1,2]}}

    modules = {
        "shama_soc": {
            "ports":{"external":{"bits":[3,4,"1"]}},
            "cells":{"u_cpu":child("cpu",[3,4,5]), "u_input":child("input",[3,5]),
                     "u_call_stack":child("bank",[4]), "local":child("$not",[5])},
        },
        "cpu":{"cells":{"bit":child("$xor",[10,11])}},
        "input":{"cells":{"state":child("$dff",[11,12])}},
        "bank":{"cells":{}},
    }
    names, weights, nets = model._graph(modules)
    assert "u_call_stack" in names and "u_call_stack" not in weights
    assert nets.count(("u_cpu", "u_input", None)) == 1
    assert nets.count(("u_cpu", "u_call_stack", None)) == 1
    assert nets.count(("u_cpu", "u_input", "u_shell_logic")) == 1
    assert len(weights) == 3
    assert weights["u_cpu"] > weights["u_input"] > 0


def test_projected_overlap_does_not_double_count_two_tiers_and_a_bus():
    sizes = {None:model.Estimate(2,4,0), "cpu":model.Estimate(10,2,10),
             "stack":model.Estimate(10,2,20)}
    net = [("cpu","stack",None)]
    details = {}
    total, wire, extra = model._project(sizes, {k:(0,0) for k in sizes}, net, metrics=details)
    # One full 20-chunk rectangle plus the trunk's exposed endpoint.
    assert total.occupied == 21 and wire.occupied == 2 and extra == 1
    assert details["component_envelopes"] == 20 and details["unused_inside_envelopes"] == 0
    assert details["wires_outside_envelopes"] == 1
    assert "assumed_height_blocks" not in total.report()
    separate, _, outside = model._project(sizes, {"cpu":(-4,0), "stack":(7,-2), None:(0,0)}, net)
    assert separate.occupied == 30 + outside > total.occupied


def test_all_three_size_profiles_keep_all_generated_hardware():
    names = [name for name,_ in model.system.PARTITION_SPECS + model.system.INPUT_HELPERS]
    weights = {key: 10_000 for key in names if key != "u_clock_control"}
    weights["u_shell_logic"] = 2_000
    names += [n for group in model.system.PRIVATE_BANKS.values() for n in group]
    names += ["u_shell_logic", "u_panel_pulse", None]
    assert len(names) == len(set(names)) == 20
    for scale in (0.65, 1.0, 1.4):
        values = model._sizes(names, weights, 1948, scale, 1, (266,278,110))
        assert values[None].x == 487
        assert all(0 < values[k].occupied <= values[k].x*values[k].z for k in names if k)
        assert list(values.values()).count(model.PRIVATE_STORE) == 6
        assert values["u_panel_pulse"] == model.PULSE_BANK


def test_recorded_space_breakdown_and_offline_component_table_match():
    import base64
    import csv
    import json
    from pathlib import Path
    import re

    evidence = Path(__file__).resolve().parents[1] / "docs/evidence"
    report = json.loads((evidence/"flash-chunk-estimate.json").read_bytes())
    assert not report["measured_complete_machine"] and not report["native_timing_verified"]
    for sample in report["scenarios"].values():
        space, total = sample["space"], sample["whole_pc"]
        empty = sum(value for k,value in space.items() if k.startswith("unused_"))
        assert all(v >= 0 for v in space.values())
        assert space["bounding_rectangle"] == total["x"]*total["z"] == total["occupied"] + empty
        assert sum(value for k,value in space.items() if k!="bounding_rectangle") == space["bounding_rectangle"]
    csv_file = evidence/"chunk-sizes.csv"
    board = (evidence/"chunk-map.html").read_text()
    embedded, = re.findall(r'data:text/csv;base64,([^"]+)', board)
    assert base64.b64decode(embedded, validate=True) == csv_file.read_bytes()
    core = report["scenarios"]["central"]
    with csv_file.open(encoding="utf-8-sig") as source:
        entries = list(csv.DictReader(source))
    table = {row["Key"]:row for row in entries}
    assert len(table) == len(entries)
    expected = {**core["modules"], **report["fixed_devices"],
                "internal_routes":core["internal_routes"], "external_routes":report["external_routes"],
                "logic_with_routes":core["logic_with_routes"], "whole_pc":core["whole_pc"]}
    assert table.keys() == expected.keys()
    for key, dimensions in expected.items():
        row = table[key]
        assert tuple(int(row[label]) for label in ("X chunks","Z chunks","Occupied chunks")) == (
            dimensions["x"],dimensions["z"],dimensions["occupied"])


def test_saved_table_uses_config_and_planner_digest_and_never_claims_measurement(tmp_path,monkeypatch):
    from shamaos import size_floor,system_build
    import json
    key = "matching geometry and code"
    point = dict(x=8,z=3,occupied=12)
    example = dict(scope="example",planning_digest=key,measured_complete_machine=False,
        native_timing_verified=False,external_routes=point,scenarios={"central":dict(
            layout="test",modules={"u_cpu":point},internal_routes=point,whole_pc=point,space={})})
    monkeypatch.setattr(size_floor,"planning_digest",lambda root,g:g)
    monkeypatch.setattr(system_build,"_repo_root",lambda:tmp_path)
    f = tmp_path/"docs/evidence/flash-chunk-estimate.json"
    f.parent.mkdir(parents=True)
    assert size_floor.current_estimate(key) is None
    f.write_text(json.dumps(example))
    data = size_floor.current_estimate(key)
    assert data["components"]["whole_pc"] == point
    assert data["components"]["u_cpu"] == point
    assert size_floor.current_estimate("edited placement") is None
    for field in ("native_timing_verified","measured_complete_machine"):
        f.write_text(json.dumps({**example,field:True}))
        assert size_floor.current_estimate(key) is None


def test_recorded_device_handoff_and_routing_savings_have_distinct_scopes():
    from pathlib import Path
    import json

    estimate = json.loads((Path(__file__).resolve().parents[1]/"docs/evidence/flash-chunk-estimate.json").read_bytes())
    demo = estimate["device_fixture"]
    assert demo["full_logic_present"] is False and demo["native_timing_verified"] is False
    assert demo["connections"]["unwired_shell_bits"] == 0
    assert demo["connections"]["external_nets"] == demo["connections"]["shell_bits"] == 1948
    assert demo["connections"]["device_contacts"] == demo["receiver_paths"] == 2177
    assert demo["connections"]["device_contacts"] + 1948 == demo["endpoints"] == 4125
    assert demo["maximum_wire_ticks"] <= 595
    assert demo["direct_columns"] == 1504 and demo["matched_groups"] == 23
    assert demo["approach_blocks"] == 16 and demo["folded_memory_stairs"] > 0
    assert demo["selected"]["steps"] < demo["reference"]["steps"]
    assert demo["selected"]["extra"] < demo["reference"]["extra"]
    assert all(demo["selected"][k]==v for k,v in estimate["external_routes"].items())
    for profile in estimate["scenarios"].values():
        w = profile["layout_trials"]
        ref,chosen = w[profile["wiring_reference"]],w[profile["layout"]]
        assert chosen["x"]*chosen["z"] <= ref["x"]*ref["z"]
        assert chosen["occupied"] <= ref["occupied"]
        assert chosen["wire_steps"] <= ref["wire_steps"]
        assert chosen["wire_chunks"] <= ref["wire_chunks"]
        assert profile["internal_routes"]["occupied"] == chosen["wire_chunks"]


def test_map_overlay_counts_and_prior_dimensions_follow_the_two_estimates():
    """Independently decode the offline overlay, one bit per horizontal chunk."""
    import base64
    import csv
    import json
    from pathlib import Path
    import re
    import struct
    import zlib

    folder = Path(__file__).resolve().parents[1] / "docs/evidence"
    comparison = json.loads((folder/"optimization-comparison.json").read_bytes())
    current = json.loads((folder/"flash-chunk-estimate.json").read_bytes())
    assert comparison["current"]["planning_digest"] == current["planning_digest"]
    with (folder/"chunk-sizes.csv").open(encoding="utf-8-sig") as file:
        sizes = {item["Key"]: item for item in csv.DictReader(file)}
    doc = (folder/"chunk-map.html").read_text()
    masks = re.findall(r'<image [^>]*href="data:image/png;base64,([^"]+)"', doc)
    for name, text in zip(("current", "previous"), masks, strict=True):
        row = comparison[name]
        total = row["whole_pc"]
        if name == "previous":
            for key, target in (("whole_pc", total), ("internal_routes", row["inter_module"])):
                assert [int(sizes[key][k]) for k in ("Previous X", "Previous Z", "Previous occupied")] == [
                    target["x"], target["z"], target["occupied"]]
        raw = base64.b64decode(text, validate=True)
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"
        width, depth, bits, indexed = struct.unpack_from(">IIBB", raw, 16)
        assert (width, depth, bits, indexed) == (total["x"], total["z"], 1, 3)
        pos, data = 8, bytearray()
        while pos < len(raw):
            size, tag = struct.unpack_from(">I4s", raw, pos)
            if tag == b"IDAT":
                data.extend(raw[pos+8:pos+8+size])
            pos += size+12
        pixels = zlib.decompress(data)
        stride = (width+7)//8 + 1
        assert len(pixels) == depth*stride and not any(pixels[::stride])
        assert sum(byte.bit_count() for byte in pixels) == row["inter_module"]["occupied"]


def test_paired_dense_measurements_use_the_declared_examples_and_register_counts():
    from hashlib import sha256
    import json
    from pathlib import Path
    from tools.measure_logic_area import EXAMPLES

    folder = Path(__file__).resolve().parents[1] / "docs/evidence"
    fixtures = json.loads((folder/"logic-layout.json").read_bytes())
    comparison = json.loads((folder/"logic-comparison.json").read_bytes())
    summary = comparison["same_map_examples"]
    assert not fixtures["full_machine_measured"] and not fixtures["in_game_verified"]
    assert fixtures["examples"].keys() == EXAMPLES.keys()
    assert len(EXAMPLES) == summary["circuits"]
    for path in comparison["isolated_maps"]["paths"].values():
        if "merged_gates" in path:
            counts = path["merged_gates"]
            assert counts["cells_before"] == path["revised_rtl"]["cells"]
            assert counts["cells_after"] == path["after_reductions"]["cells"]
            assert 0 < counts["verified_assignments"] <= (
                8*counts["reductions_3"] + 16*counts["reductions_4"])
    for name, pair in fixtures["examples"].items():
        body = f"module {name} {EXAMPLES[name]}\nendmodule\n".encode()
        assert sha256(body).hexdigest() == pair["rtl_sha256"]
        a, b = pair["before"], pair["after"]
        assert a["registers"] == b["registers"] == pair["kinds"]["DFF"]
        assert b["minimum_period_ticks"] <= a["minimum_period_ticks"] <= fixtures["period_ticks"]
        assert b["minimum_hold_margin_ticks"] >= 0 and a["minimum_hold_margin_ticks"] >= 0
        assert b["occupied_chunks"] < a["occupied_chunks"]
    for label in ("before", "after"):
        for key in ("occupied_chunks", "unique_blocks", "registers"):
            assert summary[label][key] == sum(x[label][key] for x in fixtures["examples"].values())


def test_folded_bay_width_and_active_counter_contacts_agree_with_the_estimate():
    from pathlib import Path
    import json
    from shamaos.hardware import clock_control, raw_counter
    from shamaos.size_floor import _stored_clock

    source = Path(__file__).resolve().parents[1] / "docs/evidence"
    report = json.loads((source/"flash-chunk-estimate.json").read_bytes())
    prior = json.loads((source/"speed-comparison.json").read_bytes())
    processor = json.loads((source/"processor-comparison.json").read_bytes())
    memory = json.loads((source/"memory-comparison.json").read_bytes())
    proof = json.loads((source/"optimization-comparison.json").read_bytes())
    central = report["scenarios"]["central"]
    clock = central["modules"]["u_clock_control"]
    cells = _stored_clock(clock_control.COMPACT_TEMPLATE.read_bytes(),raw_counter.COMPACT_TEMPLATE.read_bytes())
    assert (clock["x"],clock["z"]) == (cells["maximum_chunk_width"],cells["maximum_chunk_depth"])
    assert clock["occupied"] == cells["least_stored_chunks"] + 1189
    assert memory["clock_templates"]["folded_sha256"] == raw_counter.FOLDED_SHA
    assert memory["clock_templates"]["folded_controller_sha256"] == clock_control.FOLDED_SHA
    assert proof["clock_templates"]["compact_sha256"] == raw_counter.COMPACT_SHA
    assert proof["clock_templates"]["compact_controller_sha256"] == clock_control.COMPACT_SHA
    assert not proof["in_game_verified"] and not proof["full_placement"]
    assert proof["current"]["whole_pc"] == central["whole_pc"]
    assert proof["current"]["space"] == central["space"]
    assert proof["devices"]["after"] == report["device_fixture"]
    assert proof["current"]["hierarchy"] == report["hierarchy"]["source_digest"]
    assert proof["current"]["wire_steps"] == central["layout_trials"][central["layout"]]["wire_steps"]
    assert proof["current"]["inter_module"]["occupied"] == central["internal_routes"]["occupied"]
    historical = json.loads((source/"packing-comparison.json").read_bytes())
    earlier = json.loads((source/"datapath-comparison.json").read_bytes())
    assert historical["current"]["whole_pc"] == earlier["previous"]["whole_pc"]
    assert earlier["current"] == prior["previous"]
    assert prior["current"] == processor["previous"]
    assert processor["current"] == memory["previous"]
    assert processor["devices"]["after"] == memory["devices"]["before"]
    assert memory["current"] == proof["previous"]
    assert memory["devices"]["after"] == proof["devices"]["before"]
    assert prior["clock_templates"]["before"] == earlier["clock_templates"]["after"]
    assert processor["clock_templates"]["before"] == prior["clock_templates"]["after"]
    assert memory["clock_templates"]["before"] == processor["clock_templates"]["after"]
    assert proof["clock_templates"]["before"] == memory["clock_templates"]["after"]
    assert proof["clock_templates"]["minimum_saving"] == 357
    assert proof["clock_templates"]["maximum_saving"] == 546
    for field, value in cells.items():
        if field != "counts":
            assert proof["clock_templates"]["after"][field] == value
    for n in (4,8,16):
        sample = historical["registered_lane_examples"]
        prev, now = sample[f"lane{n}_0"],sample[f"lane{n}_1"]
        assert prev["registers"] == now["registers"] == n
        assert now["minimum_period_ticks"] <= prev["minimum_period_ticks"]
        assert now["minimum_hold_margin_ticks"] > 0
        assert now["occupied_chunks"] < prev["occupied_chunks"]


@pytest.mark.parametrize("source_map,record,smaller", [
    ("internal-wiring.json", "datapath-comparison.json", 13),
    ("optimized-wiring.json", "speed-comparison.json", 10),
    ("processor-wiring.json", "processor-comparison.json", 13),
    ("memory-wiring.json", "memory-comparison.json", 5),
])
def test_occupied_gate_wiring_and_empty_cells_are_distinct_in_every_small_map(source_map,record,smaller):
    from collections import Counter
    from hashlib import sha256
    from pathlib import Path
    import json
    from tools.measure_logic_area import DATAPATHS

    source = Path(__file__).resolve().parents[1]/"docs/evidence"
    comparison = json.loads((source/record).read_bytes())
    measurements = json.loads((source/source_map).read_bytes())
    previous_map = {"memory-wiring.json":"processor-wiring.json",
                    "processor-wiring.json":"optimized-wiring.json"}.get(source_map,"internal-wiring.json")
    prior = json.loads((source/previous_map).read_bytes())["examples"]
    assert sum(row["after"]["occupied_chunks"] < row["before"]["occupied_chunks"]
               for row in measurements["examples"].values()) == smaller
    assert measurements["full_machine_measured"] is measurements["in_game_verified"] is False
    assert measurements["examples"].keys() == DATAPATHS.keys()
    totals = comparison["matched_layouts"]["counts"]
    for name,item in measurements["examples"].items():
        rtl = f"module {name} {DATAPATHS[name]}\nendmodule\n".encode()
        assert sha256(rtl).hexdigest() == item["rtl_sha256"]
        assert item["after"]["occupied_chunks"] <= item["before"]["occupied_chunks"]
        if source_map == "memory-wiring.json":
            assert item["after"]["wire_and_port_blocks"] <= item["before"]["wire_and_port_blocks"]
            assert item["after"]["unused_chunks"] <= item["before"]["unused_chunks"]
            assert item["after"]["x"] * item["after"]["z"] <= item["before"]["x"] * item["before"]["z"]
        if source_map == "processor-wiring.json":
            assert item["after"]["wire_and_port_blocks"] < item["before"]["wire_and_port_blocks"]
            assert item["after"]["unique_blocks"] < item["before"]["unique_blocks"]
        if source_map != "internal-wiring.json":
            assert item["before"] == prior[name]["after"]
            assert item["after"]["minimum_period_ticks"] <= item["before"]["minimum_period_ticks"]
        for key in ("before","after"):
            row = item[key]
            grid = row["chunk_rows"]
            assert len(grid) == row["z"] and all(len(line) == row["x"] for line in grid)
            symbols = Counter("".join(grid))
            assert set(symbols) <= {"G","W","."}
            assert symbols["G"] == row["gate_and_register_chunks"]
            assert symbols["W"] == row["wire_and_port_only_chunks"]
            assert symbols["."] == row["unused_chunks"]
            assert row["occupied_chunks"] == symbols["G"] + symbols["W"]
            assert row["unique_blocks"] == row["gate_and_register_blocks"] + row["wire_and_port_blocks"]
            assert row["registers"] == item["kinds"]["DFF"]
            assert row["minimum_hold_margin_ticks"] > 0
            assert row["minimum_period_ticks"] <= measurements["period_ticks"]
    for key,counts in totals.items():
        for field,value in counts.items():
            assert sum(m[key][field] for m in measurements["examples"].values()) == value
    for field in ("wire_and_port_only_chunks","unused_chunks","wire_and_port_blocks"):
        assert totals["after"][field] < totals["before"][field]


def test_optimized_operators_and_routed_leaf_counts_match_published_sources():
    from collections import Counter
    from hashlib import sha256
    from pathlib import Path
    import json

    root = Path(__file__).resolve().parents[1]
    folder = root/"docs/evidence"
    def read(name):
        return json.loads((folder/name).read_bytes())
    proof = read("processor-comparison.json")
    cpu = read(proof["isolated_rtl"]["cpu"])
    gpu = read(proof["isolated_rtl"]["gpu"])
    assert gpu["baseline"] == cpu["base"] == proof["comparison_base"]
    expansion = read("memory-comparison.json")
    sources = expansion["processor_sources"]
    latest = read("optimization-comparison.json")
    assert latest["processor_sources"]["before"]==sources["after"]
    for name in ("shama_cpu.sv", "sha256_compress.sv", "shama_gpu.sv"):
        assert latest["processor_sources"]["after"][name] == sha256((root/"rtl"/name).read_bytes()).hexdigest()
        previous = gpu["after"]["source_sha256"] if name == "shama_gpu.sv" else cpu["sources"]["current"][name]
        assert sources["before"][name] == previous
    assert expansion["current"]["register_bits"]["u_cpu"] == expansion["previous"]["register_bits"]["u_cpu"]
    # Page select adds one enable and four index bits.
    assert expansion["current"]["register_bits"]["u_gpu"] == expansion["previous"]["register_bits"]["u_gpu"] + 5
    assert cpu["runtime_verified"] is cpu["physical_placement"] is gpu["pair_test"]["booted_world"] is False
    assert cpu["cycle_comparison"]["opcode_bytes"] == 256
    assert sum(test["edges"] for test in gpu["pair_test"]["cases"]) == 91075
    assert proof["firmware_sha256"] == expansion["prior_firmware_sha256"]
    assert expansion["firmware_sha256"] == read("app-cycles.json")["firmware_sha256"]
    assert latest["firmware_sha256"] == expansion["firmware_sha256"]
    assert latest["workload_samples"]["source_digest"]==read("app-cycles.json")["rtl_source_digest"]
    for when, label in (("current","after"), ("previous","before")):
        row = proof[when]
        assert row["register_bits"]["u_cpu"] == cpu["sources"][when]["register_bits"]
        assert row["register_bits"]["u_gpu"] == gpu[label]["registers"]
        assert row["operator_weight"]["u_cpu"] == pytest.approx(cpu["sources"][when]["weights_total"])
        assert row["operator_weight"]["u_gpu"] == pytest.approx(gpu[label]["weight"])
    assert len(cpu["isolated"]) == 10 and len(gpu["isolated_comparisons"]) == 9
    for circuit in cpu["isolated"].values():
        for field in ("cells","inputs","peak","ticks"):
            assert circuit["current"]["folded"][field] <= circuit["previous"]["folded"][field]
    for circuit in gpu["isolated_comparisons"].values():
        for field in ("cells","data_pin_loads","peak_fanout","longest_logic_ticks"):
            assert circuit["after"][field] <= circuit["before"][field]
    assert proof["matched_layouts"]["same_map_sha256"] == expansion["matched_layouts"]["same_map_sha256"]
    for comparison in (proof, expansion):
        _check_literal_wires(comparison["matched_layouts"], read)


def _check_literal_wires(results, read):
    from collections import Counter
    literal = read(results["literal_wires"])
    leaves = literal["leaves"]
    assert literal["verified_paths"] == sum(row["paths"] for row in leaves.values())
    assert literal["leaf_count"] == len(leaves)
    assert not literal["runtime_verified"] and not literal["physical_world_generated"]
    tally = Counter()
    for row in leaves.values():
        assert 0 < row["max_ticks"] <= row["total_ticks"] and row["blocks"] > 0
        tally.update(row["folded"])
    assert tally == literal["folded_cell_counts"]
    examples = read(results["source"])["examples"]
    assert examples.keys() == results["same_map_sha256"].keys()
    for name, item in examples.items():
        parts = [row for k,row in leaves.items() if k.startswith(name+"-leaf")]
        assert parts and sum(row["blocks"] for row in parts) <= item["after"]["unique_blocks"]
        assert sum(row["folded"].get("DFF",0) for row in parts) <= item["kinds"]["DFF"]
