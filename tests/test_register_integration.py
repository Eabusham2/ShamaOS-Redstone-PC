"""Full-width register boundary, gate inventory, clock checks and candidate selection."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from shamaos import generator, machine_build, register_links, system_build
from shamaos.hardware.register_partition import place_register_bank
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from test_balanced_layout import _connected


def _bus():
    b = place_register_bank()
    cpu = {"type":"shama_cpu","connections":{},"port_directions":{}}
    bank = {"type":b.top,"connections":{},"port_directions":{}}
    pos = 2
    ports, names = {}, {}
    pins = cpu["connections"]
    for key, vector in {**b.input_ports, **b.output_ports}.items():
        bits = list(range(pos, pos+len(vector)))
        pos += len(vector)
        bank["connections"][key] = bits
        bank["port_directions"][key] = "input" if key in b.input_ports else "output"
        if key == "debug_registers":
            ports[key] = {"bits":bits.copy(),"direction":"output"}
            pins.update(rf_operands=bits[32:352],rf_r15=bits[480:])
            cpu["port_directions"].update(rf_operands="input",rf_r15="input")
        elif key == "clk":
            pins["clk"] = bits.copy()
        else:
            pins["rf_"+key] = bits.copy()
            names["rf_"+key] = {"bits":bits.copy()}
            cpu["port_directions"]["rf_"+key] = "output" if key in b.input_ports else "input"
    return dict(ports=ports,netnames=names,cells=dict(u_cpu=cpu,u_registers=bank,
                u_clock_control=dict(type="shama_clock_control",connections=dict(core_clk=[2]))))


def test_cpu_register_shell_contacts_are_protected():
    source = _bus()
    report = register_links.verify_register_links(source)
    assert report["contacts"] == 849 and report["storage_bits"] == 480
    for key, vector in source["cells"]["u_registers"]["connections"].items():
        current = deepcopy(source)
        pins = current["cells"]["u_registers"]["connections"]
        pins[key][0] = vector[-1] if len(vector)>1 else -1
        with pytest.raises(ValueError):
            register_links.verify_register_links(current)
    for key in ("rf_operands", "rf_r15", "rf_read_d", "rf_keep"):
        current = deepcopy(source)
        current["cells"]["u_cpu"]["connections"][key].reverse()
        with pytest.raises(ValueError, match="miswired"):
            register_links.verify_register_links(current)
    source["cells"]["tap"] = dict(type="BUF",connections={"A":source["netnames"]["rf_keep"]["bits"][:1]})
    with pytest.raises(ValueError, match="unexpected tap"):
        register_links.verify_register_links(source)


def test_register_file_translation_replays_storage_pins_and_clock():
    part = place_register_bank()
    offset = Vec3(-252, 30, 113)
    moved = part.translated(offset)
    assert part.bounds.min == Vec3(0,-60,0)
    assert moved.south_landing == part.south_landing+offset.z
    assert moved.bounds.min == Vec3(-252,-30,113)
    assert moved.input_clock_loads() == part.input_clock_loads() == {("clk",0):(56,480)}
    assert moved.register_timing()["domains"][0]["minimum_hold_margin_ticks"] == 7
    assert moved.manifest()["literal_blocks"] == moved.circuit_blocks == 163864
    measured, projected = ChunkFootprint(), ChunkFootprint()
    literal = 0
    for p in moved.iter_placements(component="u_registers"):
        measured.point(p.pos.x,p.pos.z)
        literal += 1
    assert moved.circuit_blocks == literal
    moved.add_footprint(projected)
    assert projected.regions == measured.regions
    assert 0 < moved.native_cell_counts()["literal_unique_cell_blocks"] < literal
    with pytest.raises(ValueError):
        replace(moved, bits=31)
    with pytest.raises(ValueError):
        part.translated(Vec3(0,-1,0))


@pytest.mark.parametrize("cost,qualified,expected", [
    (dict(used=64), True, "shared_write"), (dict(used=64,ticks=401), True, "ordinary"),
    (dict(used=64,fails=True), True, "ordinary"), (dict(used=85), True, "ordinary"),
    (dict(used=64), False, "ordinary")])
def test_only_a_better_connected_register_layout_can_win(tmp_path,monkeypatch,cost,qualified,expected):
    engine = SimpleNamespace(profile="compare",register_layout=SimpleNamespace(profile="compare"))
    attempts = []
    def route(config, root, factory):
        label = "ordinary" if factory is engine else "shared_write"
        attempts.append(label)
        factory.assignment_report = dict(winner=label)
        return _connected(label, **({} if factory is engine else cost))
    monkeypatch.setattr(register_links, "register_qualification", lambda _root:dict(eligible=qualified))
    monkeypatch.setattr(generator, "_connect_assignments", route)
    _, prepared, result, _ = generator._connect_schedule({}, tmp_path, engine)
    assert attempts == (["ordinary","shared_write"] if qualified else ["ordinary"])
    assert result["optimization"] == prepared.metadata["optimization"]
    assert result["optimization"]["winner"] == result["optimization"]["register_file"]["selected"] == expected


def test_stale_register_application_evidence_keeps_regular_file(tmp_path):
    root = tmp_path/"docs/evidence"
    root.mkdir(parents=True)
    assert not register_links.register_qualification(tmp_path)["eligible"]
    records = {}
    for key, folder, n in (("editor","compact-rtl",9),("apps","flash-apps",8)):
        (root/folder).mkdir()
        (root/folder/"session.json").write_text(json.dumps(dict(architecture="balanced",frames=[{}]*n,
                                                   rtl_source_digest="old")))
        records[key] = dict(architecture="registers",frames=[{}]*n)
    (root/"register-file.json").write_text(json.dumps(records))
    assert not register_links.register_qualification(tmp_path)["eligible"]


def test_register_unit_is_scoped_to_the_balanced_cpu():
    root = Path(__file__).resolve().parents[1]
    sources = [root / f for f in system_build.SOC_RTL_FILES]
    with pytest.raises(ValueError,match="forwarding"):
        system_build._flash_os_sources(sources, root, register_bank=True)
    optimized = system_build._flash_os_sources(sources, root, balanced=True)
    stacked = system_build._flash_os_sources(sources, root, balanced=True, register_bank=True)
    assert set(stacked)-set(optimized) == {root/"rtl/shama_register_machine.svh"}
    assert "rtl/shama_register_machine.svh" in machine_build._sources(root)
