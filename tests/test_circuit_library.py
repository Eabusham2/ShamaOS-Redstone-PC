"""Library metadata never authorizes a different map or placement schedule."""
from contextlib import ExitStack
from pathlib import Path
import json

import pytest

from shamaos import bounded_checkpoint as cp, direct_tiles, machine_build
from shamaos.board_recipe import open_part
from shamaos.circuit_library import CircuitLibrary, FOLDER, publish_index
from shamaos.layout import MachineGeometry
from shamaos.model import Vec3


def test_library_reads_the_actual_sampler_map_and_rejects_changes(tmp_path):
    source = machine_build._digest(machine_build._sources(Path(__file__).resolve().parents[1]))
    library = CircuitLibrary.open(source)
    name, top = "u_panel_sample","shama_panel_sample"
    path = tmp_path/"sample.json"
    with (FOLDER/(name+".chip")).open("rb") as stream:
        records = direct_tiles._Records(stream)
        direct_tiles._header(records)
        path.write_bytes(records.read(b"M"))
    options = dict(dense=False,center=False,fold=False,middle=False,pin_array=False)
    checks = dict(surface=-61,roof=287,reserve=0,cache=tmp_path/"unused")
    assert library.restore(name,top,path,**checks,**dict(options,dense=True)) is None
    assert CircuitLibrary.open("0"*64,optional=True) is None
    with pytest.raises(ValueError,match="different hardware"):
        CircuitLibrary.open("0"*64)
    g = MachineGeometry(Vec3(0,-56,0),131072,8192,262144,320,180)
    with ExitStack() as stack:
        part = open_part(name,top,path,g,"registers",lambda n:pytest.fail("searched for "+n),
                         tmp_path,stack,reserve=0,library=library,**options)
        part.audit()
        assert part.register_timing()["registers"]==26 and part.circuit_blocks==4518
        assert part._proof.geometry.suffix==".chip"
    module = json.loads(path.read_bytes())
    bits = module["modules"][top]["ports"]["clk"]["bits"]
    bits[0] += 11
    path.write_text(json.dumps(module))
    assert library.restore(name,top,path,**checks,**options) is None
    assert not checks["cache"].exists()


def test_every_published_precomputed_tile_is_pinned(tmp_path):
    index = json.loads((FOLDER/"index.json").read_bytes())
    assert set(index["circuits"])=={"u_cpu","u_gpu","u_input","u_input_capture","u_panel_sample",
        "u_shell_logic","u_display_bridge","u_vram","u_cache","u_ram","u_flash"}
    for name,entry in index["circuits"].items():
        path = FOLDER/(name+".chip")
        assert path.stat().st_size==entry["bytes"] and cp.sha(path)==entry["sha256"]
    with pytest.raises(ValueError,match="empty"):
        publish_index(tmp_path,index["source"],{},reserve=0)
    (tmp_path/"u_input.chip").write_bytes(b"tampered")
    with pytest.raises(ValueError,match="changed"):
        publish_index(tmp_path,index["source"],{"u_input":index["circuits"]["u_input"]},reserve=0)


@pytest.mark.parametrize("name",("u_cpu","u_gpu"))
def test_processor_rows_are_bound_to_the_lowered_design_and_recipe(tmp_path,name):
    from shamaos.circuit_library import _identity
    from shamaos.hardware.array_fold import valid_folds
    source = machine_build._digest(machine_build._sources(Path(__file__).resolve().parents[1]))
    library = CircuitLibrary.open(source)
    path = tmp_path/"mapped.json"
    with (FOLDER/(name+".chip")).open("rb") as stream:
        records = direct_tiles._Records(stream)
        header = direct_tiles._header(records)
        path.write_bytes(records.read(b"M"))
    assert valid_folds([name],[name],[name],[name])
    assert not valid_folds([name],[name],[],[name])
    options = dict(dense=False,center=False,fold=True,middle=True,pin_array=True)
    top = "shama_"+name[2:]
    expected = library.entries[name]["identity"]
    assert _identity(source,name,top,path,processor_rows=True,interior_rows=True,**options)[0]==expected
    assert _identity(source,name,top,path,processor_rows=True,**options)[0]!=expected
    with pytest.raises(ValueError,match="interior"):
        _identity(source,name,top,path,interior_rows=True,**options)
    assert _identity(source,name,top,path,**options)[0]!=expected
    assert header["inventory"]["minimum_ticks"] < (10544 if name=="u_cpu" else 9839)
    for invalid in (dict(fold=False),dict(middle=False),dict(dense=True),dict(pin_array=False)):
        with pytest.raises(ValueError,match="folded"):
            _identity(source,name,top,path,processor_rows=True,**(options|invalid))
