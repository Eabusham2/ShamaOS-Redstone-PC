"""Verify isolated data reductions. No full component or world is mapped."""
from itertools import product
import pytest

from shamaos.compact_data import compact_data
from shamaos.hardware.logic import REDUCTION_INPUTS, REDUCTION_LAYOUTS, template_for
from shamaos.hardware.register_timing import _GATE
from shamaos.model import Vec3
from test_compact_aig import gate, module, loads
from test_logic_cells import BoundedRedstone


@pytest.mark.parametrize("packed",[False,True])
@pytest.mark.parametrize("name",sorted(REDUCTION_LAYOUTS))
def test_each_lane_and_its_longest_dust_run_drive_the_output(name, packed):
    size,negative,invert = REDUCTION_LAYOUTS[name]
    template = template_for(name,narrow=True,packed=packed)
    assert template.width == (2 if packed else 3)*size+1
    pins = [template.pins[k] for k in REDUCTION_INPUTS[:size]]
    if size > 4:
        assert template.pins["Y"].x == (size//2)*(2 if packed else 3)
    y = tuple(vars(template.pins["Y"]).values())
    delay = _GATE[name]
    model = BoundedRedstone(template.emitter(Vec3(0,0,0),name))
    idle = [i < negative for i in range(size)]
    vectors = [idle]
    for i in range(size):
        one = list(idle)
        one[i] = not one[i]
        # Isolate each input, then hand it to the next lane without
        # breaking the active level. Include the weakest endpoints.
        vectors.extend((one,idle,one))
    vectors.extend(([not v for v in idle],idle))
    def drive(values):
        for p,v in zip(pins,values,strict=True):
            model.set_pin(p,v)
    drive(vectors[0])
    model.advance(8)
    for before,after in zip(vectors,vectors[1:]):
        drive(after)
        trace = model.advance(delay+2)
        assert [bool(t[y]) for t in trace] == (
            [bool(before != idle) != invert]*(delay-1) + [bool(after != idle) != invert]*3)
        for p,value in zip(pins,after,strict=True):
            assert all(bool(t[p.x,p.y,p.z]) == value for t in trace)


def _tree(kind,count):
    leaves = list(range(2,2+count))
    layer = leaves
    index = 20
    ops = []
    while len(layer) > 1:
        following = []
        for j in range(0,len(layer)-1,2):
            ops.append(gate(kind,index,layer[j],layer[j+1]))
            following.append(index)
            index += 1
        if len(layer)%2:
            following.append(layer[-1])
        layer = following
    source = module(*ops,outputs=layer)
    source["ports"]["args"]["bits"] = leaves
    return source


@pytest.mark.parametrize("kind,count",tuple(product(("OR","AND"),range(5,9))))
def test_private_tree_folds_without_losing_one_input_or_load(kind,count):
    source = _tree(kind,count)
    regular,_ = compact_data(source)
    updated,counts = compact_data(source,wide=True)
    assert len(updated["cells"]) == 1 < len(regular["cells"])
    assert counts["verified_assignments"] == 1 << count
    assert counts["removed_cells"] == count-2
    assert counts[f"reductions_{count}"] == 1
    after, = updated["cells"].values()
    assert after["type"] == kind+str(count)
    for bit in source["ports"]["args"]["bits"]:
        assert loads(source)[bit] == loads(updated)[bit] == 1
    assert updated["ports"] == source["ports"]


def test_shared_and_control_paths_stay_outside_the_wider_bus():
    source = _tree("OR",8)
    source["ports"]["tap"] = {"direction":"output","bits":[20]}
    updated,counts = compact_data(source,wide=True)
    assert "$g20" in updated["cells"] and counts["reductions_8"] == 0
    source["ports"]["clk"] = source["ports"].pop("result")
    protected,detail = compact_data(source,wide=True)
    assert detail["removed_cells"] == 0 and protected == source
