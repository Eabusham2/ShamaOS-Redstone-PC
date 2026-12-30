"""The faster CPU schedule has to win after complete device routing."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from shamaos import generator, machine_build
from shamaos.hardware.partition_placement import PlacementError
from shamaos import workloads
from test_balanced_layout import _connected

ROOT = Path(__file__).resolve().parents[1]


def samples():
    from shamaos.os_image import APP_IDS
    result = {}
    for i,name in enumerate(("reference","balanced")):
        header = dict(firmware_sha256="abc",rtl_source_digest="xyz",architecture=name,display=[320,180],
                      apps_checked=True,program_checked=True,save_reopen_checked=True,physical_runtime_verified=False)
        data = {key:dict(header,frames=[dict(name=n,app_id=APP_IDS[workloads._FRAME_APPS.get(n,n)],
            core_edges=(1+j)*(10-i),
            lit_pixels=12,rows_sha256="a"*64) for j,n in enumerate(steps)])
                for key,steps in workloads._SESSIONS.items()}
        data["periodic"] = dict(header,key_samples=[dict(letter=k, core_cycles=10-i) for k in "ABC"],
            miner={k:dict(attempts=2+i,interval_cycles=40-i,refresh_cycles=5) for k in ("native","software")})
        result[name] = data
    return result


def matched(data=None):
    return workloads.paired_samples(data or samples(),rtl="xyz",firmware="abc")


def test_complete_identical_work_and_real_clock_rates_are_required():
    runs = matched()
    assert runs["common_attempts"] == {"native":6, "software":6}
    assert runs["cycles"]["balanced"]["miner_native"] == 78
    assert runs["cycles"]["reference"]["miner_native"] == 120
    for key, value in (("program_checked",False),("firmware_sha256","xyz"),("rtl_source_digest","old"),
                       ("physical_runtime_verified",True),("architecture","reference"),("display",[320,179])):
        raw = samples()
        raw["balanced"]["editor"][key] = value
        with pytest.raises(ValueError):
            matched(raw)
    raw = samples()
    raw["balanced"]["apps"]["frames"][3]["rows_sha256"] = "b"*64
    with pytest.raises(ValueError,match="visible"):
        matched(raw)
    raw = samples()
    raw["balanced"]["periodic"]["miner"]["native"]["attempts"] = 0
    with pytest.raises(ValueError,match="integral"):
        matched(raw)


def comparison(*, sample=True, original=None, **settings):
    def first():
        return _connected("old",**(original or {}))

    _,prepared,footprint,timing = workloads.compare_architectures(
        [("reference",first),("balanced",lambda:_connected("new",**settings))], matched() if sample else None)
    policy = footprint["optimization"]
    assert json.loads(json.dumps(prepared.metadata["optimization"])) == policy
    record = policy["architectures"]
    assert record["selected"] == timing["architecture"] == prepared.metadata["architecture"]
    assert not record["full_machine_runtime_verified"]
    return record


def test_both_architectures_use_qualified_period_on_equal_work():
    record = comparison(used=71, ticks=350)
    assert record["selected"] == "balanced"
    assert record["trials"]["balanced"]["ticks"]["editor_input"] == 350*27
    assert record["trials"]["reference"]["ticks"]["miner_software"] == 400*120
    for kw in (dict(used=81),dict(width=13),dict(depth=11),dict(capture=30),dict(ticks=450),
               dict(fails=True),dict(sample=False)):
        result = comparison(**kw)
        assert result["selected"] == "reference"
        assert result["trials"]["balanced"]["rejected"]
    assert comparison(original=dict(fails=True))["selected"] == "balanced"
    with pytest.raises(PlacementError,match="timing-safe"):
        comparison(original=dict(fails=True),fails=True)
    with pytest.raises(ValueError,match="interval"):
        comparison(ticks=100)


def test_generator_preserves_timed_original_when_new_assignment_is_unroutable(tmp_path, monkeypatch):
    active = SimpleNamespace(original_schedule=object())
    calls = []
    def connect(config,build_dir,factory):
        calls.append(factory)
        if factory is active:
            raise PlacementError("no isolated route to the panel")
        return _connected("old")
    monkeypatch.setattr(workloads,"read_workloads",lambda *_:matched())
    monkeypatch.setattr(generator,"_connect_schedule",connect)
    result = generator._connect_devices({},tmp_path,active)
    assert calls == [active.original_schedule,active]
    assert result[3]["architecture"] == "reference"
    report = json.loads((tmp_path/"layout-comparison.json").read_text())["architectures"]
    assert report["trials"]["balanced"]["rejected"].endswith("panel")
    assert not list(tmp_path.rglob("level.dat"))


def test_two_schedules_share_only_the_checkpoint_lock(tmp_path):
    for mode in ("compare","balanced","reference"):
        with machine_build.machine_factory(tmp_path/"parts",profile=mode,reserve_bytes=0) as engine:
            assert engine.profile == mode
            if mode=="reference":
                assert not hasattr(engine,"original_schedule")
            else:
                assert engine.original_schedule.profile == "reference"
                assert engine.reference is not engine.original_schedule.reference
                assert engine.candidates is not engine.original_schedule.candidates
                assert engine.alternates is not engine.original_schedule.alternates
    assert not list(tmp_path.rglob(".indexes-*"))


def test_change_in_one_architectural_workload_cannot_be_hidden_by_larger_totals():
    sample = matched()
    adverse = deepcopy(sample)
    adverse["cycles"]["balanced"]["assemble_run_exit"] += 4
    trials = [("reference",lambda:_connected("old")),("balanced",lambda:_connected("new",used=42))]
    assert workloads.compare_architectures(trials,sample)[3]["architecture"] == "balanced"
    assert workloads.compare_architectures(trials,adverse)[3]["architecture"] == "reference"


def test_current_processor_workloads_have_equal_jobs_and_only_live_pixels_change(tmp_path):
    from hashlib import sha256
    from tools.update_rtl_evidence import verify_pair, monitor_values, screen_data
    from tools.check_rtl_pixels import verify_session
    from shamaos.os_image import build_default_os_image

    archive = ROOT/"docs/evidence"
    workloads_report, issue = workloads.available_workloads(ROOT)
    assert issue is None and workloads_report["firmware_sha256"] == sha256(build_default_os_image().image).hexdigest()
    old, fast = (workloads_report["cycles"][mode] for mode in workloads.ARCHITECTURES)
    assert len(old) == len(fast) == 7 and all(fast[key] < edges for key,edges in old.items())
    assert workloads_report["common_attempts"] == {"native":25312,"software":4}
    record = json.loads((archive/"processor-reference.json").read_bytes())
    for name,folder in (("editor","compact-rtl"),("apps","flash-apps")):
        directory = tmp_path/name
        directory.mkdir()
        reference = record[name]
        (directory/"session.json").write_text(json.dumps(reference))
        (directory/"checks.txt").write_text("\n".join(record["traces"][name])+"\n")
        for row in reference["frames"]:
            key = row["name"]
            source = archive/("reference-frames" if key in ("miner","monitor") else folder)/(key+".hex")
            (directory/source.name).write_bytes(source.read_bytes())
        verify_session(directory)
        assert verify_pair(directory,archive/folder) == record["differing_pixels"][name]
    assert record["monitor"] == monitor_values(screen_data(tmp_path/"apps/monitor.hex"))


def test_hardware_source_list_includes_all_clock_templates_and_new_cell_emitters():
    pins = generator.source_provenance()["files_sha256"]
    for item in ("register_pair.py","layered_trunks.py","data/compact_counter.blocks.xz",
                 "data/compact_clock_control.blocks.xz"):
        assert "src/shamaos/hardware/"+item in pins
    assert "rtl/shama_input_cells.svh" in pins and "rtl/shama_balanced_machine.svh" in pins
    assert "docs/evidence/processor-reference.json" in pins


def test_ordinary_and_fused_mapping_are_independent_reusable_outputs(tmp_path,monkeypatch):
    from test_compound_data import _gate,module
    from test_machine_build import CHILD
    from shamaos import system_build, stack_links, memory_timing, display_timing, input_schedule

    mini = (("u_cpu","shama_cpu"),("u_gpu","shama_gpu"))
    monkeypatch.setattr(system_build,"PARTITION_SPECS",mini)
    monkeypatch.setattr(system_build,"INPUT_HELPERS",())
    for mod,name in ((stack_links,"verify_stack_links"),(memory_timing,"verify_memory_links"),
                     (input_schedule,"verify_panel_links"),(display_timing,"verify_display_links")):
        monkeypatch.setattr(mod,name,lambda *args,**kwargs:None)
    tool = dict(path=str(CHILD),version="mini",sha256=machine_build.cp.sha(CHILD))
    monkeypatch.setattr(machine_build,"_tool",lambda *a:tool)
    calls = []
    def body(root,top,path,*,balanced=False,**kwargs):
        calls.append((top,balanced))
        data = module(_gate("AND",10,2,3),_gate("AND",11,4,5),_gate("OR",12,10,11))
        path.write_text(json.dumps({"modules":{top:data}}))
    monkeypatch.setattr(system_build,"synthesize_partition",body)
    monkeypatch.setattr(system_build,"synthesize_soc_shell",lambda root,path,**kw:body(root,"shama_soc",path,**kw))
    def load():
        return machine_build.map_machine(ROOT,tmp_path,"mock",balanced=True,reserve_bytes=0,
                                         progress=lambda *a,**kw:None)
    maps,shell = load()
    assert load()==(maps,shell)
    assert calls==[("shama_cpu",True),("shama_gpu",True),("shama_soc",True)]
    for name,top,path in maps:
        if path is None:
            continue
        extra = path.with_suffix(".compounds.json")
        receipts = [json.loads(p.with_suffix(".folds.json").read_bytes()) for p in (path,extra)]
        assert receipts[0]["original_sha256"] == receipts[1]["original_sha256"]
        assert receipts[1]["compound_folds"] == 1
        assert len(json.loads(path.read_bytes())["modules"][top]["cells"])==3
        assert len(json.loads(extra.read_bytes())["modules"][top]["cells"])==1
    extra.write_text("corrupt")
    with pytest.raises(ValueError,match="pinned"):
        load()
