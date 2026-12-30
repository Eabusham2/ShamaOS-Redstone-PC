"""Keep size, speed and no-world evidence in their proper scopes."""
from hashlib import sha256
import json
from pathlib import Path

from shamaos.machine_build import _sources, _digest
from shamaos.hardware.logic import template_for
from tools.measure_logic_area import DATAPATHS
from tools.check_registered_datapath import examples

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT/"docs/evidence"


def read(key):
    return json.loads((DATA/(key+".json")).read_bytes())


def test_shelf_comparison_has_identical_registers_and_safe_local_timing():
    from copy import deepcopy
    import pytest
    from tools.compare_ports import validate, compare
    from shamaos.generator import source_provenance

    result = read("port-shelves")
    validate(result)
    for name, count in (("u_cpu", 2012), ("u_gpu", 1607)):
        assert result["before"][name]["registers"] == result["after"][name]["clock_receivers"] == count
    assert result["support"]["u_registers"]["registers"] == 15*32
    def item(key):
        return dict(schedule="registers", complete_connection=False, world_generated=False,
                    native_runtime_verified=False, parts=result[key], source=source)
    source = source_provenance()
    assert compare(item("before"),item("after"),item("support")) == result
    source["files_sha256"].pop("rtl/shama_cpu.sv")
    with pytest.raises(ValueError, match="source"):
        compare(item("before"),item("after"),item("support"))
    for field, value in (("clock_receivers",0), ("local_minimum_ticks",99999),
                         ("hold_margin_ticks",-1), ("connected",True), ("blocks",1)):
        altered = deepcopy(result)
        altered["after"]["u_cpu"][field] = value
        with pytest.raises(ValueError):
            validate(altered)


def test_all_thirteen_datapaths_have_a_paired_mask_and_minimum_clock():
    records = read("native-layouts")
    assert not records["full_machine_placed"] and not records["runtime_verified"]
    assert records["local_engine_checked"]
    layouts = {name:set(item["samples"]) for name,item in records["examples"].items()}
    assert all(group in ({"dense","local"},{"dense","local","localized"}) for group in layouts.values())
    assert records["circuit_checks"] == sum(map(len,layouts.values())) >= 26
    assert records["vector_checks"] == sum(len(list(examples(n)))*len(g) for n,g in layouts.items()) >= 544
    assert records["examples"].keys() == DATAPATHS.keys()
    floor = 2*template_for("DFF").minimum_clock_half_period
    for name,item in records["examples"].items():
        assert item["rtl_sha256"] == sha256(f"module {name} {DATAPATHS[name]}\nendmodule\n".encode()).hexdigest()
        assert len(bytes.fromhex(item["map_sha256"])) == 32
        stimuli = list(examples(name))
        digest = sha256(json.dumps(stimuli,sort_keys=True).encode()).hexdigest()
        for trial in item["samples"].values():
            observed = trial["electrical_probe"]
            assert observed["vectors_sha256"]==digest and observed["vectors"]==len(stimuli)
            assert observed["backend"]=="interpreted" and observed["settled"]
            assert observed["revision"]=="f9e10d2572116bf5dcb9a36a305f28e40641a61a"
            assert observed["ticks"]==observed["phase_ticks"]*(observed["steps"]+2)
            assert observed["phase_ticks"]>=trial["minimum_period_ticks"]
            assert trial["registers"]==item["registers"]
            assert trial["minimum_period_ticks"]==max(floor,trial["data_path_ticks"])
            assert trial["minimum_hold_margin_ticks"]>=0
            rows = trial["chunk_rows"]
            assert len(rows)==trial["z"] and all(len(r)==trial["x"] for r in rows)
            bits = "".join(rows)
            assert bits.count(".")==trial["unused_chunks"]
            assert bits.count("W")==trial["wire_and_port_only_chunks"]
            assert bits.count("G")==trial["gate_and_register_chunks"]
            assert trial["occupied_chunks"]+bits.count(".")==len(bits)
            assert trial["unique_blocks"]==trial["wire_and_port_blocks"]+trial["gate_and_register_blocks"]
        choice = item["samples"][item["selected"]]
        assert "rejected" not in choice
        for key in ("x","z","occupied_chunks","minimum_period_ticks","wire_and_port_blocks","unique_blocks"):
            assert choice[key] <= item["samples"]["dense"][key]
    for group,totals in records["totals"].items():
        for field,cost in totals.items():
            assert cost==sum(i["samples"][i["selected"] if group=="selected" else "dense"][field]
                             for i in records["examples"].values())
    assert records["totals"]["dense"]["registers"] == records["totals"]["selected"]["registers"] == 766
    assert records["totals"]["selected"]["wire_and_port_blocks"] < records["totals"]["dense"]["wire_and_port_blocks"]


def test_report_keeps_every_stimulus_and_rejects_a_mixed_engine_run():
    from copy import deepcopy
    import pytest
    from tools.compare_native_layouts import summarize
    record = read("native-layouts")
    assert summarize(record["examples"],record["yosys"],engine=True)==record
    for key,value in (("revision","invalid"),("settled",False),("vectors_sha256","wrong")):
        copy = deepcopy(record["examples"])
        copy["add16"]["samples"]["dense"]["electrical_probe"][key] = value
        with pytest.raises(ValueError):
            summarize(copy,record["yosys"],engine=True)


def test_fold_receipts_do_not_assume_a_smaller_gate_means_less_wire():
    for which in ("processor-folds-reference","processor-folds"):
        record = read(which)
        assert record["balanced"] == (which=="processor-folds")
        for name,pair in record["processors"].items():
            a,b,proof = (pair[k] for k in ("wide","compounds","receipt"))
            assert a["registers"]==b["registers"]
            assert b["max_gate_ticks"]<=a["max_gate_ticks"]
            assert b["max_data_fanout"]<=a["max_data_fanout"]
            assert 0<proof["compound_removed_cells"]==a["folded_cells"]-b["folded_cells"]
            assert proof["cells_before"]-proof["removed_cells"]==proof["cells_after"]
            assert proof["compound_assignments"]>=2*proof["compound_folds"]
        assert any(p["wide"]["unique_blocks"]<p["compounds"]["unique_blocks"] for p in record["probes"].values())
        for pair in record["probes"].values():
            assert pair["wide"]["registers"]==pair["compounds"]["registers"]
            assert pair["compounds"]["minimum_hold_margin_ticks"]>=0
            assert pair["compounds"]["minimum_period_ticks"]<=pair["wide"]["minimum_period_ticks"]


def test_storage_full_capacity_and_timing_scope():
    m = read("storage-options")
    assert m["source_digest"] == read("interface-maps")["source_digest"] == _digest(_sources(ROOT))
    assert not m["world_placed"] and not m["registers"]["connected"] and not m["serial"]["selected"]
    for profile,cost in m["fixed_profiles"].items():
        assert cost["primary_bytes"]==424*1024
        assert {k:v["bytes"] for k,v in cost["devices"].items() if "bytes" in v}=={
            "cache":8192,"ram":131072,"flash":262144,"vram":32768}
        if profile!="reference":
            assert cost["combined"]["occupied_horizontal_chunks"] < m["fixed_profiles"]["reference"]["combined"]["occupied_horizontal_chunks"]
    for key,bank in m["registers"]["matched_variants"].items():
        assert bank["prefixes"]["count"] == bank["inputs"]+bank["outputs"]
        assert bank["word_bits"]==32 and bank["writable_words"]==15
        assert bank["matched_clock_model"]["checked_lanes"]==1056
    for table in m["rom"]["tables"].values():
        for variant in table.values():
            assert variant["native"]["stable_at_end"]
    rounds = m["rom"]["tables"]["round_constants"]
    assert not m["rom"]["selected"] and rounds["binary"]["native"]["worst_ticks"]<rounds["strength"]["native"]["worst_ticks"]
    assert m["serial"]["serial_ticks_per_miss"]==3584


def test_routed_arithmetic_candidates_include_their_tradeoffs():
    rows = read("sha-lanes")
    assert rows["source_sha256"]==sha256((ROOT/"rtl/sha256_compress.sv").read_bytes()).hexdigest()
    for item in ("carry_group","selector"):
        a,b = rows[item]["reference"],rows[item]["alternative"]
        assert a["registers"]==b["registers"] and min(a["minimum_hold_margin_ticks"],b["minimum_hold_margin_ticks"])>=0
        assert (a["occupied_chunks"]>b["occupied_chunks"]) == (item=="carry_group")
        assert (a["minimum_period_ticks"]>b["minimum_period_ticks"]) == (item=="carry_group")
    pla = read("pla")["architecture"]
    assert pla["grouped"]["all_controls"]["folded_cells"] < pla["distributed"]["all_controls"]["folded_cells"]
    assert pla["grouped"]["registered_fetch"]["occupied_chunks"] > pla["distributed"]["registered_fetch"]["occupied_chunks"]
    assert "100000 clocks" in read("byte-slices")["pin_comparison"]


def test_extra_word_tracking_and_control_matrix_work_on_the_same_programs():
    trial = read("journal-trial")
    assert not trial["selected"]
    assert trial["defines"]==["SHAMA_CPU_PLA","SHAMA_GPU_WORD_JOURNAL"]
    for key,directory in (("editor","compact-rtl"),("apps","flash-apps")):
        base = read(directory+"/session")
        run = trial[key]
        assert run["firmware_sha256"]==base["firmware_sha256"]
        assert run["rtl_source_digest"]==base["rtl_source_digest"]
        assert run["architecture"]=="journal" and not run["physical_runtime_verified"]
        assert [(r["name"],r["rows_sha256"]) for r in run["frames"]]==[
            (r["name"],r["rows_sha256"]) for r in base["frames"]]
        assert all(n==0 for n in trial["differing_pixels"][key].values())
        # Selective copy now matches the journal on the six-app trace.
        # Preserve the actual paired gain rather than assuming both sessions win.
        delta = base["frames"][-1]["core_edges"] - run["frames"][-1]["core_edges"]
        assert delta == {"editor":288,"apps":0}[key]
    assert trial["editor"]["program_checked"] and trial["editor"]["save_reopen_checked"]
    assert trial["apps"]["apps_checked"]
    assert trial["periodic"]["miner"]==read("app-cycles")["miner"]
