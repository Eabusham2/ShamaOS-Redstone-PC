"""A published result is only a hint. Fresh inputs and timing remain mandatory."""
from copy import deepcopy
import json

import pytest

from shamaos import board_recipe as recipe
from shamaos import generator, machine_build as machine
from shamaos.cli import _planning_geometry


def example():
    samples = dict(firmware_sha256="firmware",source_digest="cpu",
                   cycles={"reference":{"a":100,"b":120},"balanced":{"a":88,"b":100}})
    def row(name,period,width,height,used):
        mode = "reference" if name=="reference" else "balanced"
        return dict(schedule=name,firmware="firmware",rtl="cpu",sources="files",
                    board=dict(x=width,z=height,occupied=used),partition_blocks=400,wire_placements=50,
                    layout_filter=["tight-bus"],center=[],dense=[],layout="tight-bus",
                    clock=dict(turbo_period_ticks=period,normal_period_ticks=2*period,
                               minimum_period_ticks=period-10,statically_eligible=True,capture_period_ticks=10),
                    workload_ticks={k:n*period for k,n in samples["cycles"][mode].items()})
    return dict(schema=1,in_game_verified=False,selected=1,
                designs=[row("reference",200,100,60,5000),row("balanced",100,95,50,4100),
                         row("registers",180,88,50,3660)]),samples


def test_selection_replays_both_dimensions_and_complete_timing():
    report,samples = example()
    assert recipe.choose_record(report,samples,"files")["schedule"]=="balanced"
    with pytest.raises(ValueError,match="matching"):
        recipe.choose_record(report,samples,"older")
    for path,k,v in (("clock","capture_period_ticks",11),("board","x",101),("board","z",61),
                     ("clock","normal_period_ticks",199),("clock","minimum_period_ticks",101),
                     ("board","occupied",5001),("clock","statically_eligible",False),
                     ("workload_ticks","a",1)):
        broken = deepcopy(report)
        broken["designs"][1][path][k] = v
        with pytest.raises(ValueError):
            recipe.choose_record(broken,samples,"files")
    report["selected"]=2
    with pytest.raises(ValueError,match="ranking"):
        recipe.choose_record(report,samples,"files")


def test_seed_is_ignored_on_user_geometry_or_changed_source(tmp_path,monkeypatch):
    from shamaos import workloads
    report,samples = example()
    config = generator.load_config(recipe.system._repo_root()/"configs/default.toml")
    config["generator"].update(logic_backend="bounded",profile="balanced")
    _planning_geometry(config)
    actual = recipe.asdict(generator.geometry_from_config(config))
    config["memory"].pop("staggered",None)
    config["memory"].pop("decoder_branches",None)
    folder = tmp_path/"docs/evidence"
    folder.mkdir(parents=True)
    source = {"cpu":"current"}
    monkeypatch.setattr(generator,"source_provenance",lambda:dict(files_sha256=source))
    monkeypatch.setattr(workloads,"read_workloads",lambda root:samples)
    assert recipe.load_choice(config,tmp_path) is None
    for item in report["designs"]:
        item.update(sources=machine._digest(source),hardware=actual)
    file = folder/"connected-comparison.json"
    file.write_text(json.dumps(report))
    fitted,storage,hint = recipe.load_choice(config,tmp_path)
    assert hint["schedule"]=="balanced" and fitted["memory"]["staggered"]==storage["staggered"]
    assert "staggered" not in config["memory"]
    assert recipe.load_choice(dict(config,memory=dict(config["memory"],staggered=False)),tmp_path) is None
    assert recipe.load_choice(dict(config,generator=dict(config["generator"],profile="compare")),tmp_path) is None
    source["cpu"]="changed"
    assert recipe.load_choice(config,tmp_path) is None


def test_balanced_replay_is_scoped_and_does_not_block_a_fresh_search(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from shamaos import workloads
    plan = {"shell":"approved"}
    builds = []
    def replay(config,folder):
        builds.append(("replay",folder))
        return plan
    original = object()
    factory = SimpleNamespace(original_schedule=original,reproduce=replay)
    monkeypatch.setattr(workloads,"available_workloads",lambda root:({"cycles":{}},None))
    assert generator._connect_devices({},tmp_path,factory) is plan
    assert builds==[("replay",tmp_path)]
    monkeypatch.setattr(generator,"_connect_schedule",lambda cfg,d,unit: builds.append(("search",unit)))
    monkeypatch.setattr(workloads,"compare_architectures",
                        lambda trials,*a,**kw: (None,None,{"optimization":[build() for _,build in trials]},None))
    factory.reproduce=lambda *args:None
    generator._connect_devices({},tmp_path,factory)
    assert builds[-2:]==[("search",original),("search",factory)]
    factory.reproduce=replay
    monkeypatch.setattr(workloads,"available_workloads",lambda root:(None,"missing workloads"))
    generator._connect_devices({},tmp_path,factory)
    assert builds.count(("replay",tmp_path))==1


def test_cli_prefers_connected_counts_when_a_matching_board_is_available(tmp_path, monkeypatch, capsys):
    from shamaos import cli
    from shamaos import size_floor
    data,_ = example()
    item = data["designs"][1]
    item.update(layers={"u_cpu":dict(name="CPU + SHA", x=31,z=8,occupied=150,empty=98)})
    item["board"]["empty"]=item["board"]["x"]*item["board"]["z"]-item["board"]["occupied"]
    monkeypatch.setattr(recipe,"measured_board",lambda g,profile:item)
    monkeypatch.setattr(size_floor,"current_estimate",lambda g,profile:dict(scope="rough forecast"))
    target = tmp_path/"current.json"
    assert cli.main(["plan","--chunks","--manifest",str(target)])==0
    output = capsys.readouterr().out
    assert "Connected circuit measurements" in output and "CPU + SHA" in output
    assert "Whole PC" in output and "4,100" in output and "Turbo 100" in output
    assert "Estimated horizontal" not in output
    saved = json.loads(target.read_text())
    assert saved["connected_measurement"]==item and "planning_estimate" in saved
    assert not list(tmp_path.rglob("level.dat"))


def test_portable_chunk_raster_tracks_negative_coordinates():
    from base64 import b64decode
    from struct import unpack
    from zlib import decompress
    from tools.connected_report import layer_png
    from shamaos.placement_footprint import ChunkFootprint
    mask = ChunkFootprint()
    expected = {(-34,-13),(-33,-12),(33,17),(32,17),(1,1)}
    for x,z in expected:
        mask.point(16*x+4,16*z)
    output = b64decode(layer_png(mask))
    w,h = unpack(">II",output[16:24])
    assert (w,h)==(68,31)
    off = output.index(b"IDAT")
    size, = unpack(">I",output[off-4:off])
    raw = decompress(output[off+4:off+4+size])
    assert len(raw)==10*h
    assert {(x-34,z-13) for z in range(h) for x in range(w)
            if raw[10*z+1+x//8] & (128 >> (x%8))}==expected


def test_empty_positions_never_charge_interlocking_bounds_twice():
    from tools.connected_report import empty_chunks, bounds
    from shamaos.placement_footprint import ChunkFootprint
    layers = {}
    total = ChunkFootprint()
    for name,pins in {"u_cpu":[(-2,0),(0,2)],"u_gpu":[(-2,2),(0,0)],
                      "shell":[(-2,1),(2,2)]}.items():
        mask = layers[name] = ChunkFootprint()
        for x,z in pins:
            mask.point(x*16,z*16)
        total.merge(mask)
    assert empty_chunks(layers,bounds(total.report()))==dict(inside_component_bounds=4,elsewhere=5)
    with pytest.raises(ValueError,match="space"):
        empty_chunks(layers,dict(bounds(total.report()),empty=13))


@pytest.mark.parametrize("profile",["reference","balanced"])
def test_memory_preview_places_every_physical_bank_at_its_own_height(profile):
    from collections import Counter
    from tools.connected_report import storage_columns
    config = generator.load_config(recipe.system._repo_root()/"configs/default.toml")
    _planning_geometry(config,profile)
    hardware = recipe.asdict(generator.geometry_from_config(config))
    columns = storage_columns(hardware)
    assert [[v["kib"] for v in group] for group in columns]==[[120],[120],[16,104],[8,24,32]]
    capacities = Counter()
    banks = set()
    for column in columns:
        for part in column:
            key = part["key"]
            capacities[key] += part["kib"]
            assert part["first_cell"]==part["bottom"]+3
            assert part["last_cell"]==part["top"]-3
            assert part["last_cell"]-part["first_cell"]==12*(part["banks"]-1)
            for i in range(part["banks"]):
                banks.add((key,part["first_bank"]+i))
    assert len(banks)==106 and capacities=={"cache":8,"flash":256,"ram":128,"vram":32}
    assert [(v["key"],v["first_cell"],v["last_cell"]) for v in columns[-1]]==[
        ("cache",-53,-41),("ram",-1,59),("vram",75,159)]
