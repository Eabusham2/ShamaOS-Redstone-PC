"""Connected placement policy. Small circuits only, never create a world."""
from contextlib import ExitStack
from dataclasses import replace
from fractions import Fraction
from types import SimpleNamespace
import json

import pytest

from shamaos import cli, generator, machine_build as machine
from shamaos.hardware.partition_placement import PlacementError
from shamaos.optimization import Cost, beam, compare_routes
from shamaos.system_build import PreparedSystem
from test_machine_build import CHILD, _logic, _tiny, _tiny_devices


def test_compare_complete_work_not_just_the_best_cycle():
    base = Cost(100, 20, 10, (("boot", 80), ("display", 40)))
    smaller = Cost(80, 18, 10, base.ticks)
    quicker = Cost(100, 20, 10, (("boot", 40), ("display", 40)))
    assert smaller.relative(base) == Fraction(37, 40)
    assert quicker.relative(base) == Fraction(7, 8)
    assert quicker.rank(base) < smaller.rank(base)
    assert replace(smaller, ticks=(("boot", 30), ("display", 41))).regressions(base) == ["display"]
    with pytest.raises(ValueError, match="same complete"):
        replace(base, ticks=(("boot", 100),)).rank(base)
    for wrong in ({"ticks": ()}, {"occupied": 201}, {"depth": False}, {"ticks": (("boot", 0),)},
                  {"ticks": (("boot", 1), ("boot", 2))}):
        with pytest.raises(ValueError, match="inconsistent"):
            replace(base, **wrong)


def test_beam_is_bounded_deterministic_and_keeps_legacy():
    groups = {f"p{x}": {str(i): dict(chunk_width=5, chunk_depth=5,
               occupied_horizontal_chunks=24-i, circuit_blocks=100-i, local_ticks=14-i)
               for i in range(4)} for x in range(10)}
    first = beam(groups)
    assert len(set(first)) == len(first) == 8
    assert first == beam(dict(reversed(list(groups.items()))))
    assert set(dict(first[0]).values()) == {"0"}
    assert set(dict(first[1]).values()) == {"3"}
    with pytest.raises(ValueError, match="four"):
        beam({"bad": {}})


def _connected(label, used=80, width=12, depth=10, ticks=400, capture=24, fails=False):
    logic = SimpleNamespace(shell=SimpleNamespace(source={"layout": label},
        wiring=SimpleNamespace(resources={"emitted_route_placements": 210})), partitions=())
    metadata = {"external_wiring": {"emitted_route_placements": 123}}
    prepared = PreparedSystem(logic, (), None, None, metadata, None)
    footprint = {"computer": {"occupied_horizontal_chunks": used, "chunk_width": width,
                              "chunk_depth": depth}}
    timing = {"static_violations": ["unsafe"] if fails else [], "nominal_core_period_ticks": ticks,
              "clock_profile": {"minimum_period_ticks": 130, "turbo_period_ticks": ticks,
                                "normal_period_ticks": 2*ticks, "capture_period_ticks": capture,
                                "statically_eligible": True}}
    return {"generator": {}}, prepared, footprint, timing


def test_connected_size_and_timing_selection_rejects_false_wins():
    def unroutable():
        raise PlacementError("no free stair")
    cases = [("legacy", {}), ("unsafe", dict(fails=True)), ("larger", dict(width=13, used=60)),
             ("smaller", dict(used=71)), ("slow", dict(ticks=401, used=50)),
             ("winner", dict(ticks=300, used=79)), ("late", dict(ticks=200, capture=26))]
    trials = [({"p": name}, lambda n=name, kw=args: _connected(n, **kw)) for name,args in cases]
    trials.append(({"p": "blocked"}, unroutable))
    _, prepared, footprint, timing = compare_routes({"p": "legacy"}, trials,
                                                   profile="compare", choices={})
    result = footprint["optimization"]
    assert result["selected"] == 5 and prepared.logic.shell.source["layout"] == "winner"
    assert timing["nominal_core_period_ticks"] == 300
    assert result["trials"][0]["shell_and_device_wire_placements"] == 333
    assert [i for i,x in enumerate(result["trials"]) if "rejected" in x] == [1, 2, 4, 6, 7]
    assert prepared.metadata["optimization"] == json.loads(json.dumps(result))
    with pytest.raises(PlacementError, match="no safe"):
        compare_routes({}, trials[1:2], profile="compare", choices={})
    with pytest.raises(ValueError, match="wrong pin"):
        compare_routes({}, [({}, lambda: (_ for _ in ()).throw(ValueError("wrong pin")))],
                       profile="balanced", choices={})


def test_cpu_compares_real_child_geometries_and_keeps_files_alive(tmp_path):
    candidates = {}
    with ExitStack() as stack:
        c = machine._place_one("u_cpu", "pipeline", CHILD, tmp_path/"work", tmp_path/"cache",
                               stack, surface=-61, roof=287, reserve=0, progress=lambda *a, **kw: None,
                               alternatives=candidates)
        options = candidates["u_cpu"]
        assert options["dense"][0] is c
        assert 2 <= len(options) <= 4
        for part, info in options.values():
            assert info["local_ticks"] > 0 and info["height"] == part.bounds.size.y
            assert part.input_clock_loads()[("clk", 0)][1] == 2
    assert all(p._proof.index.connection is None for p, _ in options.values())


def test_real_child_alternatives_connect_and_reuse_without_remapping(tmp_path, monkeypatch):
    calls = _tiny(tmp_path, monkeypatch)
    from shamaos import physical_resources, system_build
    from shamaos.system_compaction import align_devices
    cfg = generator.load_config("configs/default.toml")
    cli._use_compact_geometry(cfg)
    def connect(cfg, *, logic_factory, **kwargs):
        logic = _logic(logic_factory, tmp_path)
        initial, _, panel = _tiny_devices(logic)
        points = {(p.pos.x//16, p.pos.z//16) for p in panel}
        monkeypatch.setattr(physical_resources, "regular_fabric_resources",
                            lambda g, *, footprints: footprints.update(controls=points))
        return align_devices(initial)
    monkeypatch.setattr(system_build, "prepare_system", connect)
    for i, profile in enumerate(("compare", "compare", "balanced")):
        with machine.machine_factory(tmp_path/"parts", reserve_bytes=0, profile=profile,
                                     progress=lambda *a, **k:None) as factory:
            _, plan, stats, timing = generator._connect_devices(cfg, tmp_path, factory)
            report = stats["optimization"]
            if profile == "compare":
                assert len(report["trials"]) >= 2
            else:
                assert len(report["trials"]) <= 2
                assert report["trials"][report["selected"]] == before["trials"][before["selected"]]
            assert report["trials"][0]["choices"] == {"u_pipeline":"dense"}
            assert plan.metadata["optimization"]["selected"] == report["selected"]
            assert not timing["static_violations"] and not report["runtime_verified"]
            assert not list(tmp_path.rglob("level.dat"))
            if i == 1:
                assert before == report
            before = report
    assert calls == ["pipeline", "shell"]
    record, = (tmp_path/"parts").rglob("shortlist-*.json")
    saved = json.loads(record.read_bytes())
    saved["items"][1]["u_pipeline"] = "stale"
    record.write_text(json.dumps(saved))
    with machine.machine_factory(tmp_path/"parts", reserve_bytes=0, profile="balanced") as factory:
        with pytest.raises(ValueError, match="shortlist"):
            _logic(factory, tmp_path)


def test_compare_is_always_non_emitting(monkeypatch, tmp_path):
    def collect(path, config, plan):
        assert config["generator"]["route_only"] is True
        return generator.GenerationResult(0, {"world_written": False}, {}, {"status":"not-run"})
    monkeypatch.setattr(cli,"write_available_placements",collect)
    monkeypatch.setattr(cli,"build_plan",lambda c:None)
    monkeypatch.setattr(cli,"manifest",lambda config,plan:{})
    args = ["generate", "--world", str(tmp_path/"world"), "--manifest", str(tmp_path/"manifest.json")]
    assert cli.main(args+["--profile","compare"]) == 0
    assert not (tmp_path/"world").exists()
    with pytest.raises(ValueError, match="compact generator"):
        cli.main(args+["--profile","balanced","--logic-backend","flat"])


def test_even_one_extra_chunk_blocks_a_faster_retap():
    from shamaos.clock_profile import select_routed_profile
    from test_clock_profile import example
    baseline = example(13)
    def reconnect(schedule):
        result = example(schedule.core_bit)
        result[1]["computer"]["occupied_horizontal_chunks"] += 1
        return result
    assert select_routed_profile(baseline, reconnect) is baseline
    assert any("occupied" in row.get("rejected", "")
               for row in baseline[2]["clock_profile"]["trials"])


def test_storage_compares_actual_contacts_and_honors_explicit_user_choices(tmp_path, monkeypatch):
    from shamaos.system_build import DeviceRoutingError

    config = generator.load_config("configs/default.toml")
    cli._use_compact_geometry(config)
    old = _connected("before")
    base = (config, old[1], dict(old[2], optimization={"selected":0,"trials":[{"choices":{"u_gpu":"dense"}}]}),old[3])
    attempts = []

    def with_storage(selection, g):
        assert selection == {"u_gpu":"dense"}
        assert g.memory_staggered and g.storage_bank.bit_pitch == 3
        return g.memory_decoder_branches

    def route(trial, build, branches):
        assert trial["memory"]["decoder_branches"] == branches
        attempts.append(branches)
        if branches == 32:
            raise DeviceRoutingError("no path to bank")
        _, prepared, footprint, timing = _connected(str(branches), used=70-branches, fails=branches==16)
        return trial, prepared, footprint, timing

    monkeypatch.setattr(generator, "_route_candidate", route)
    factory = SimpleNamespace(with_storage=with_storage, profile="compare")
    selected, prepared, fp, _ = generator._compare_storage(config, tmp_path, factory, base)
    assert attempts == [1, 16, 32]
    assert "staggered" not in config["memory"]
    assert selected["memory"]["decoder_branches"] == 1
    assert prepared.metadata["storage_selection"] == {"staggered":True, "decoder_branches":1}
    data = fp["optimization"]["storage"]
    assert data["selected"] == 1
    assert data["trials"][2]["rejected"].startswith("unsafe")
    assert "no path" in data["trials"][3]["rejected"]
    for setting in ({"staggered":False},{"bit_pitch":4},{"bank_bit_pitch":4},{"stack_layer_pitch":16}):
        trial = dict(config, memory={**config["memory"], **setting})
        assert generator._compare_storage(trial, tmp_path, factory, base) is base
    assert len(attempts)==3


def test_balanced_frontends_have_one_shared_definition_on_shell_and_cpu():
    from pathlib import Path
    from shamaos import system_build
    root = Path(__file__).resolve().parents[1]
    inputs = [root / path for path in system_build.SOC_RTL_FILES]
    optimized = system_build._flash_os_sources(inputs, root, balanced=True)
    initial = system_build._flash_os_sources(inputs, root)
    assert set(initial)-set(optimized) == {root/"rtl/shama_flash_machine.svh"}
    unit, = set(optimized)-set(initial)
    assert unit.name == "shama_balanced_machine.svh"
    for macro in ("SHAMA_CPU_BALANCED", "SHAMA_PACKED_GPU"):
        assert unit.read_text().count("`define " + macro) == 1
        assert unit.read_text().count("`undef " + macro) == 1
    with pytest.raises(ValueError,match="compact memory"):
        system_build._flash_os_sources(inputs,root,balanced=True,compact=False)
