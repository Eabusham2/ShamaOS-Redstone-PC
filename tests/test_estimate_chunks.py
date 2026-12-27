"""Planning estimates must stay separate from placed machine geometry."""
from tools import estimate_chunks as model


def test_making_the_fifo_smaller_cannot_scale_unrelated_hardware():
    modules = model.system.PARTITION_SPECS + model.system.INPUT_HELPERS
    weights = {key:10000 for key,_ in modules if key!="u_clock_control"}
    weights.update(u_shell_logic=1900, u_input=model.REFERENCE_FIFO_WEIGHT)
    names = [key for key,_ in modules] + ["u_shell_logic", "u_panel_pulse", None]
    names += [bank for banks in model.system.PRIVATE_BANKS.values() for bank in banks]
    before = model._sizes(names, weights, 1919, 1, 1, (266,278,110))
    after = model._sizes(names, dict(weights,u_input=8000), 1919, 1, 1, (266,278,110))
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
    total, wire, extra = model._project(sizes, {k:(0,0) for k in sizes}, net)
    # One full 20-chunk rectangle plus the trunk's exposed endpoint.
    assert total.occupied == 21 and wire.occupied == 2 and extra == 1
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
        values = model._sizes(names, weights, 1919, scale, 1, (266,278,110))
        assert values[None].x == 480
        assert all(0 < values[k].occupied <= values[k].x*values[k].z for k in names if k)
        assert list(values.values()).count(model.PRIVATE_STORE) == 6
        assert values["u_panel_pulse"] == model.PULSE_BANK
