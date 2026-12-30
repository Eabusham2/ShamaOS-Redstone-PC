"""Validate the isolated adapter report independently of any Minecraft save."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from shamaos import memory_timing
from shamaos.generator import load_config, geometry_from_config
from shamaos.cli import _planning_geometry
from shamaos.layout import memory_specs, vram_spec
from shamaos.size_floor import planning_digest


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT/"docs/evidence"


def load(name):
    return json.loads((EVIDENCE/name).read_bytes())


def test_isolated_controller_coordinates_keep_the_declared_topology():
    forecast = load("flash-chunk-estimate.json")
    details = load("controller-routes.json")
    original = load("controller-grouping.json")
    config = load_config(ROOT/"configs/default.toml")
    _planning_geometry(config)
    geometry = geometry_from_config(config)
    assert details["planning_digest"] == forecast["planning_digest"] == planning_digest(ROOT,geometry)
    assert details["source_digest"] == forecast["hierarchy"]["source_digest"]
    assert details["tool_sha256"] == sha256((ROOT/"tools/measure_controller_routes.py").read_bytes()).hexdigest()
    assert details["device_fixture"] == forecast["device_fixture"]
    assert not details["native_timing_verified"] and not details["complete_placement"]
    assert set(details["controllers"]) == set(original["controllers"]) == {"cache","ram","flash","vram"}
    counts = {key:Counter() for key in ("before","after")}
    for name, board in details["controllers"].items():
        old = original["controllers"][name]
        assert board["original_endpoints_sha256"] == old["original_endpoints_sha256"]
        assert board["metrics"] == old["metrics"]
        after, before = board["shape"], old["candidates"]["dense"]
        assert after["paths"] == before["paths"]
        for label, row, grid in (("before", before, old["grid"]), ("after", after, board["grid"])):
            assert row["registers"] == board["metrics"]["registers"]
            assert row["min_hold"] >= 0 and row["min_period"] > 0
            assert -60 <= row["min_y"] <= row["max_y"] <= 287
            assert len(grid) == row["z"] and all(len(line) == row["x"] for line in grid)
            symbols = Counter("".join(grid))
            assert symbols["G"] + symbols["W"] == row["occupied"]
            assert symbols["W"] == row["wire_only"]
            assert symbols["."] == row["empty"] == row["x"]*row["z"] - row["occupied"]
            assert row["gate_blocks"] + row["wire_blocks"] == row["blocks"]
            counts[label].update({key:row[key] for key in original["counts"][label]})
        assert all(after[key] <= before[key] for key in ("occupied","wire_blocks","empty","blocks"))
    assert counts == original["counts"]
    assert counts["after"]["paths"] == 2721
    assert counts["after"]["registers"] == 235


def test_programmed_device_delays_and_all_memory_phases_stay_in_budget():
    details = load("controller-routes.json")
    sample = details["device_fixture"]
    order = load("controller-grouping.json")["device_order"]
    previous = load("memory-comparison.json")["devices"]["after"]
    assert previous["selected"]["steps"] == order["after"]["steps"]
    assert previous["maximum_wire_ticks"] == order["after"]["maximum_ticks"]
    assert sample["maximum_wire_ticks"] == 577 < previous["maximum_wire_ticks"]
    for k in ("steps","occupied","extra","x","z"):
        assert sample["selected"][k] < previous["selected"][k]
    for field in ("steps","maximum_ticks","occupied","extra"):
        assert order["after"][field] < order["before"][field]
    assert order["after"]["direct"] == order["before"]["direct"] == sample["direct_columns"]
    config = load_config(ROOT/"configs/default.toml")
    _planning_geometry(config)
    geometry = geometry_from_config(config)
    fabrics = dict(zip(("cache","ram","flash","vram"),(*memory_specs(geometry),vram_spec(geometry)),strict=True))
    paths = details["bank_phases"]
    assert set(paths) == set(fabrics)
    assert details["memory_links"] == sum(76+s.bank_count for s in fabrics.values()) == 410
    assert sum(r["device_contacts"] for r in paths.values()) == 638
    for name, bank in paths.items():
        fabric = fabrics[name]
        assert bank["banks"] == fabric.bank_count
        assert bank["tile_groups"] == fabric.group_count
        assert bank["device_contacts"] == bank["banks"] + 76*bank["tile_groups"]
        assert bank["local_reserve_ticks"] == memory_timing._bank_budget(fabric)
        assert bank["phase_ok"] and not bank["runtime_verified"]
        assert bank["ready_edge"] == {"read":3,"full_write":4,"masked_write":6}
        for field, width in dict(bank_select=0, row_address=10, read_enable=1, write_data=32,
                                 write_commit=1, selected_word=32).items():
            row = bank["paths"][field]
            assert row["paths"] == (width*bank["tile_groups"] if width else bank["banks"])
            assert 0 < row["earliest"] <= row["latest"]
        def margins(period):
            return memory_timing._phase_margins(bank["paths"],period,bank["local_reserve_ticks"])
        assert bank["margins_ticks"] == margins(bank["period_ticks"])
        limit = bank["minimum_fixture_ticks"]
        assert max(details["controllers"][name]["shape"]["min_period"],1) <= limit <= bank["period_ticks"]
        assert min(margins(limit).values()) >= 0 > min(margins(limit-1).values())


def test_measured_controller_shapes_can_still_use_the_clock_shelf():
    details = load("controller-routes.json")
    projected = details["projected_with_measured_controllers"]
    central = load("flash-chunk-estimate.json")["scenarios"]["central"]
    previous = load("optimization-comparison.json")["controller_projection"]["before"]
    trial = projected["layout_trials"][projected["layout"]]
    assert set(projected["modules"]) == set(central["modules"])
    for key, shape in projected["modules"].items():
        bank = key.removeprefix("u_")
        if bank in details["controllers"]:
            routed = details["controllers"][bank]["shape"]
            assert all(shape[k] == routed[k] for k in ("x","z","occupied"))
            assert shape["assumed_height_blocks"] == routed["max_y"] - routed["min_y"] + 1
        else:
            assert shape == central["modules"][key]
    assert {"u_vram", *(f"u_gpu_queue_{i}" for i in range(4))} <= set(trial["raised"])
    assert trial["wire_steps"] < previous["wire_steps"]
    for k in ("x","z","occupied"):
        assert projected["whole_pc"][k] <= previous["whole_pc"][k]
    assert projected["space"]["bounding_rectangle"] == projected["whole_pc"]["x"]*projected["whole_pc"]["z"]
    assert sum(v for k,v in projected["space"].items() if k!="bounding_rectangle") == projected["space"]["bounding_rectangle"]


def test_cli_companion_estimate_requires_a_matching_static_fixture(tmp_path):
    from copy import deepcopy
    from shamaos.size_floor import _paired_controller_estimate

    model = load("flash-chunk-estimate.json")
    record = load("controller-routes.json")
    result = _paired_controller_estimate(ROOT,model)
    assert result and not result["measured_complete_machine"] and not result["native_timing_verified"]
    assert result["whole_pc"]==record["projected_with_measured_controllers"]["whole_pc"]
    folder = tmp_path/"docs/evidence"
    folder.mkdir(parents=True)
    (tmp_path/"tools").mkdir()
    script = Path("tools/measure_controller_routes.py")
    (tmp_path/script).write_bytes((ROOT/script).read_bytes())
    path = folder/"controller-routes.json"
    def trial(data):
        path.write_text(json.dumps(data))
        return _paired_controller_estimate(tmp_path,model)
    assert trial(record)==result
    for k in ("complete_placement","native_timing_verified"):
        assert trial({**record,k:True}) is None
    for k in ("planning_digest","source_digest","tool_sha256"):
        assert trial({**record,k:"0"*64}) is None
    for key in ("u_cpu","u_flash"):
        bad = deepcopy(record)
        bad["projected_with_measured_controllers"]["modules"][key]["x"]+=1
        assert trial(bad) is None
    broken = deepcopy(record)
    broken["projected_with_measured_controllers"]["whole_pc"]["occupied"]-=1
    assert trial(broken) is None


def test_equal_capacity_alternatives_reconnect_the_same_contact_inventory():
    from shamaos.cli import _use_compact_geometry
    reference = load("controller-routes.json")
    alternatives = reference["storage_trials"]
    assert set(alternatives)=={"reference","staggered-1","staggered-16","staggered-32"}
    assert alternatives["staggered-1"]["bank_phases"]==reference["bank_phases"]
    assert alternatives["staggered-1"]["device_fixture"]==reference["device_fixture"]
    for name,row in alternatives.items():
        config = load_config(ROOT/"configs/default.toml")
        _use_compact_geometry(config)
        branches = int(name.split("-")[1]) if name!="reference" else 0
        config["memory"].update(staggered=bool(branches),decoder_branches=branches or 1)
        assert row["geometry"]==planning_digest(ROOT,geometry_from_config(config))
        fixture = row["device_fixture"]
        assert fixture["connections"]==reference["device_fixture"]["connections"]
        assert fixture["keepout_chunks"]==reference["device_fixture"]["keepout_chunks"]
        assert not fixture["full_logic_present"] and not fixture["native_timing_verified"]
        assert fixture["matched_groups"]==23
        assert sum(bank["device_contacts"] for bank in row["bank_phases"].values())==638
        for bank in row["bank_phases"].values():
            assert bank["phase_ok"] and min(bank["margins_ticks"].values())>=0
            assert not bank["runtime_verified"]
    old,new = (alternatives[k]["device_fixture"] for k in ("reference","staggered-1"))
    assert new["selected"]["steps"]<old["selected"]["steps"]
    assert new["selected"]["occupied"]<old["selected"]["occupied"]
    assert new["maximum_wire_ticks"]<=old["maximum_wire_ticks"]
