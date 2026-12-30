"""Use the real device terminal vectors without generating banks or placing the CPU."""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from shamaos import memory_timing as mt
from shamaos.generator import geometry_from_config, load_config
from shamaos.hardware.bus_timing import _family
from shamaos.hardware.fabric_routes import FabricDelay
from shamaos.layout import default_origins, memory_specs, vram_spec
from shamaos.model import Vec3
from shamaos.system_build import memory_fabric_nets


def _case(monkeypatch):
    config = load_config("configs/default.toml")
    config["generator"]["compact_regular_layout"] = True
    g = geometry_from_config(config)
    origins = default_origins(g)
    ports, offsets, reports, rows, buses = {}, {}, {}, [], {}
    for name, fabric in zip(("cache", "ram", "flash", "vram"), (*memory_specs(g), vram_spec(g)), strict=True):
        timing = reports["u_"+name] = dict(register_to_output=[], input_to_register=[], constant_outputs=[])
        for field, width in dict(mt._FIELDS, bank_select=fabric.bank_count).items():
            vector = []
            for i in range(width):
                p = Vec3(len(offsets)*5,-59,-2500)
                vector.append(p)
                offsets[p] = 10 + i
                if width == 1 and field == "bank_select":
                    timing["constant_outputs"].append(dict(port=field, index=0, value="1"))
                    continue
                stage = "input_to_register" if field == "selected_word" else "register_to_output"
                timing[stage].append(dict(port=field,index=i,clock=dict(port="clk",index=0),
                                          min_ticks=6,max_ticks=35+i))
            ports[f"{name}_{field}"] = tuple(vector)
        for net in memory_fabric_nets(name, getattr(origins,name), fabric, inputs=ports, outputs=ports):
            buses[_family(net.name)] = {"matched_ticks":180}
            for point in net.sinks:
                a,b = (point,net.source) if net.wired_or else (net.source,point)
                rows.append(FabricDelay(net.name,a,b,180-offsets[net.source]))
    logic = NS(input_ports=ports,output_ports={},partitions=[],shell=NS(wiring=NS(tile=None)))
    routes = NS(iter_delays=lambda:iter(rows),bus_timing=buses)
    monkeypatch.setattr(mt, "shell_offsets", lambda tile, parts: offsets)
    return NS(logic=logic,fabric_routes=routes),g,reports,rows


def test_independent_bank_taps_and_reversed_readbacks(monkeypatch):
    prepared,g,reports,rows = _case(monkeypatch)
    result = mt.memory_timing(prepared,g,reports,period=500_000)
    assert all(r["phase_ok"] for r in result.values())
    cache, ram, flash = memory_specs(g)
    # Each group shares its 76 control, address and data pins. Bank
    # selects are distinct, including both banks of executable cache.
    assert len(rows) == 106 + 76*sum(f.group_count for f in (cache, ram, flash, vram_spec(g)))
    assert result["flash"]["device_contacts"] == 64 + 76*flash.group_count
    assert result["flash"]["paths"]["selected_word"]["paths"] == 32*flash.group_count
    assert result["flash"]["paths"]["bank_select"]["paths"] == 64
    assert result["ram"]["paths"]["row_address"]["paths"] == 10*ram.group_count
    assert result["cache"]["paths"]["bank_select"]["paths"] == 2
    assert result["vram"]["paths"]["write_data"]["latest"] == 246
    assert result["vram"]["paths"]["selected_word"]["earliest"] == 186
    for row in result.values():
        assert row["ready_edge"] == {"read":3, "full_write":4, "masked_write":6}
        assert row["commit_edges"] == {"full_write":[2,3], "masked_write":[4,5]}
        margins = row["margins_ticks"]
        assert margins["full_write_data_setup"] == margins["write_setup"] + row["period_ticks"]
    reports["u_ram"]["register_to_output"][-1]["max_ticks"] = 1_000_000
    second = mt.memory_timing(prepared,g,reports,period=500_000)
    assert not second["ram"]["phase_ok"]
    assert second["ram"]["margins_ticks"]["select_before_read"] < 0
    assert second["cache"] == result["cache"]


def test_early_full_write_requires_enable_before_commit(monkeypatch):
    prepared,g,reports,_ = _case(monkeypatch)
    # At this skew the address is settled and the E3 return has ample time,
    # but E2 would assert commit before the E1 read enable reaches storage.
    stage = next(r for r in reports["u_ram"]["register_to_output"] if r["port"]=="read_enable")
    stage["max_ticks"] = 500100
    timing = mt.memory_timing(prepared,g,reports,period=500000)
    assert not timing["ram"]["phase_ok"] and timing["cache"]["phase_ok"]
    margins = timing["ram"]["margins_ticks"]
    assert margins["full_write_enable_setup"] < 0
    assert all(value > 0 for field,value in margins.items() if field!="full_write_enable_setup")


@pytest.mark.parametrize("fault", ["drop","reverse","swap","late","clock","low","early_write"])
def test_missing_reversed_mistimed_and_unknown_bank_signals(monkeypatch, fault):
    prepared,g,reports,rows = _case(monkeypatch)
    i = next(i for i,row in enumerate(rows) if row.name=="flash_selected_word[3]")
    if fault == "drop":
        del rows[i]
    elif fault == "reverse":
        rows[i] = replace(rows[i],source=rows[i].sink,sink=rows[i].source)
    elif fault == "swap":
        rows[i] = replace(rows[i],name="flash_selected_word[4]")
    elif fault == "late":
        rows[i] = replace(rows[i],ticks=rows[i].ticks+1)
    elif fault == "clock":
        reports["u_vram"]["input_to_register"][0]["clock"]["index"] = 1
    elif fault == "low":
        dev = reports["u_cache"]
        dev["register_to_output"] = [r for r in dev["register_to_output"]
                                     if (r["port"], r["index"]) != ("bank_select", 0)]
        dev["constant_outputs"].append(dict(port="bank_select", index=0, value="0"))
    elif fault == "early_write":
        stage = next(r for r in reports["u_flash"]["register_to_output"] if r["port"]=="write_data")
        stage["max_ticks"] = 1000000
        report = mt.memory_timing(prepared,g,reports,period=500000)
        assert report["flash"]["margins_ticks"]["write_setup"] < 0
        return
    with pytest.raises(ValueError):
        mt.memory_timing(prepared,g,reports,period=500000)


@pytest.mark.parametrize("branches", [0,1,16,32])
def test_all_native_storage_windows_include_both_parities_and_complete_spines(branches):
    from shamaos.cli import _use_compact_geometry
    from shamaos.hardware.memory_backbone import _wire_z
    from shamaos.hardware.memory import _bank_trunk
    cfg = load_config("configs/default.toml")
    _use_compact_geometry(cfg)
    if branches:
        cfg["memory"].update(staggered=True,decoder_branches=branches)
    g = geometry_from_config(cfg)
    origin = Vec3(0,0,0)
    for fabric in (*memory_specs(g),vram_spec(g)):
        bank = fabric.bank
        window = mt.bank_window(fabric)
        assert window["method"]=="serial-elements"
        stages = window["stages"]
        assert mt._local_paths(fabric)["combined_reserve_ticks"] < sum(stages.values())
        assert sum(stages.values()) == mt._bank_budget(fabric) < window["length_ticks"]//10
        assert stages["write_data"] == stages["read_return"] == mt._delay_elements(
            _bank_trunk(origin,bank,origin,"test"))
        assert stages["read_enable"] == stages["write_commit"] == mt._delay_elements(
            _wire_z(0,0,-16,bank.depth,facing="south",component="test",stride=14 if branches else 10))
        assert stages["input_tower"] == stages["return_tower"] == 6*(min(fabric.layers,fabric.bank_count)-1)
        assert stages["extra_inverters"] >= 3*10
        assert (stages["branch_spine"] > 0) == (branches > 1)
        # The ordinary and staggered emitters keep the ability to fall
        # back for a custom height, with no guessed faster clock.
        other = replace(fabric,layer_pitch=16)
        assert mt.bank_window(other)["method"]=="length"
        assert mt._bank_budget(other) == mt._length_reserve(other)


def test_unknown_cell_cannot_silently_speed_memory():
    from shamaos.model import Placement, BlockState
    from shamaos.hardware.memory import repeater
    origin = Vec3(0,0,0)
    assert mt._delay_elements([Placement(origin,repeater("west",delay=4),"test")]) == 4
    with pytest.raises(ValueError,match="unknown device"):
        mt._delay_elements([Placement(origin,BlockState.of("minecraft:observer"),"test")])
