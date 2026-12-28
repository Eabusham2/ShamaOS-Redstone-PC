"""Check that the actual STEP circuit retains its measured geometry and clock feedback."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.bounded_system import STEP_NATIVE_GEOMETRY_SHA256, StepPartition, prepare_from_artifacts
from shamaos.model import Vec3
from shamaos.synthesis import synthesize_json
from shamaos.system_build import (clock_control_artifacts, place_flat_partition,
                                 synthesize_partition, synthesize_soc_shell)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def mappings(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys is required for physical STEP mapping")
    out = tmp_path_factory.mktemp("step-maps")
    control = out / "partition-u_clock_control-shama_clock_control.json"
    synthesize_partition(ROOT, "shama_clock_control", control)
    step = clock_control_artifacts(control)["u_step"]
    shell = out / "shell.json"
    synthesize_soc_shell(ROOT, shell)
    return (step, json.loads(shell.read_bytes())["modules"]["shama_soc"],
            json.loads(control.read_bytes())["modules"]["shama_clock_control"])


def test_step_receives_actual_startup_edge_and_divider(mappings):
    _, shell, control = mappings
    start = control["cells"]["u_startup"]["connections"]
    step = control["cells"]["u_step"]["connections"]
    island = shell["cells"]["u_clock_control"]["connections"]
    assert set(step) == {"step_button", "divider_high", "core_clk_issued", "pause_switch", "power_switch", "rst", "core_gate", "issue_ticket", "delivered_ticket"}
    for pin in ("divider_high", "core_gate", "power_switch"):
        assert step[pin] == start[pin]
    selector = control["cells"]["speed"]
    assert selector["type"] == "CLOCK_PROFILE"
    assert selector["connections"] == {
        "A": control["ports"]["fast_tap"]["bits"],
        "B": control["ports"]["phase_tap"]["bits"],
        "S": control["ports"]["turbo_switch"]["bits"],
        "Y": step["divider_high"],
    }
    assert island["fast_tap"] == island["time_counter"][17:18]
    assert island["phase_tap"] == island["time_counter"][18:19]
    assert island["turbo_switch"] == shell["ports"]["turbo_switch"]["bits"]
    assert step["core_clk_issued"] == start["core_clk"] == control["ports"]["core_clk"]["bits"]
    assert step["issue_ticket"] == control["ports"]["step_issue_ticket"]["bits"]
    assert step["delivered_ticket"] == control["ports"]["step_delivered_ticket"]["bits"]
    receipt = shell["cells"]["bus_owner_receipt"]
    assert receipt["type"] == "DFF_CLOCK_RECEIPT"
    assert receipt["connections"]["C"] == island["core_clk"] == shell["cells"]["u_cpu"]["connections"]["clk"]
    assert receipt["connections"]["Y"] == shell["netnames"]["core_clk_received"]["bits"] != island["core_clk"]
    assert receipt["connections"]["Q"] == shell["netnames"]["bus_owner"]["bits"][:1]
    assert receipt["connections"]["D"] == shell["netnames"]["bus_owner_next"]["bits"][:1]
    tag, = (cell for cell in shell["cells"].values()
            if cell["type"] == "DFF" and cell["connections"].get("Q") == island["step_delivered_ticket"])
    assert tag["connections"] == {"C": receipt["connections"]["Y"],
                                  "D": island["step_issue_ticket"], "Q": island["step_delivered_ticket"]}
    assert shell["netnames"]["step_delivered_ticket"]["attributes"]["init"] == "0"
    assert "core_clk_received" not in island
    assert sum(len(port["bits"]) for port in control["ports"].values()) == 78
    hold = control["cells"]["reset_hold_join"]["connections"]
    request = control["cells"]["reset_request_join"]["connections"]
    qualifier = control["cells"]["reset_qualifier"]["connections"]
    counter_qualifier = control["cells"]["counter_reset_qualifier"]["connections"]
    assert step["rst"] == hold["Y"] == control["ports"]["rst"]["bits"]
    assert hold["A"] == request["Y"]
    assert request["A"] == start["rst"]
    assert request["B"] == qualifier["B"] == control["ports"]["reset_button"]["bits"]
    assert qualifier["Q"] == start["reset_button"]
    assert counter_qualifier["B"] == step["rst"]
    assert counter_qualifier["Q"] == control["cells"]["u_raw_counter"]["connections"]["rst"]
    assert "u_services" not in shell["cells"]
    assert shell["cells"]["u_cpu"]["connections"]["time_counter"] == ["0"] * 17 + ["1"] + island["time_counter"][18:]
    for pin in ("power_switch", "pause_switch", "step_button"):
        assert step[pin] == control["ports"][pin]["bits"]
        assert island[pin] == shell["ports"][pin]["bits"]


@pytest.mark.parametrize("fault", ["source-loopback", "wrong-data", "wrong-owner", "separate-cpu-clock",
                                   "wrong-ticket-data", "returned-source-alias", "missing-tag", "duplicate-tag",
                                   "tag-init-high", "tag-init-alias", "owner-native-parameters",
                                   "tag-native-parameters"])
def test_strict_shell_rejects_disconnected_core_clock_receipt(mappings, tmp_path, fault):
    from copy import deepcopy
    from shamaos.bounded_system import _strict_shell

    shell = deepcopy(mappings[1])
    pins = shell["cells"]["bus_owner_receipt"]["connections"]
    control = shell["cells"]["u_clock_control"]["connections"]
    tag_name, = (name for name, cell in shell["cells"].items()
                 if cell["type"] == "DFF" and cell["connections"].get("Q") == control["step_delivered_ticket"])
    tag = shell["cells"][tag_name]
    if fault == "source-loopback":
        tag["connections"]["C"] = control["core_clk"]
    elif fault == "wrong-data":
        pins["D"] = ["0"]
    elif fault == "wrong-owner":
        pins["Q"] = shell["netnames"]["bus_owner"]["bits"][1:2]
    elif fault == "separate-cpu-clock":
        shell["cells"]["u_cpu"]["connections"]["clk"] = shell["ports"]["clk"]["bits"]
    elif fault == "wrong-ticket-data":
        tag["connections"]["D"] = pins["D"]
    elif fault == "returned-source-alias":
        control["step_delivered_ticket"] = control["step_issue_ticket"]
    elif fault == "missing-tag":
        del shell["cells"][tag_name]
    elif fault == "duplicate-tag":
        shell["cells"]["duplicate_tag"] = deepcopy(tag)
    elif fault == "tag-init-high":
        shell["netnames"]["step_delivered_ticket"]["attributes"]["init"] = "1"
    elif fault == "owner-native-parameters":
        shell["cells"]["bus_owner_receipt"]["parameters"] = {"unsupported": "1"}
    elif fault == "tag-native-parameters":
        tag["parameters"] = {"unsupported": "1"}
    else:
        shell["netnames"]["bad_tag_initialization"] = {"bits": control["step_delivered_ticket"], "attributes": {"init": "1"}}
    mapped = tmp_path / "shell.json"
    mapped.write_text(json.dumps({"modules": {"shama_soc": shell}}))
    with pytest.raises(ValueError, match="actual bus-owner|STEP"):
        _strict_shell(mapped, "shama_soc", {"u_clock_control": None})


@pytest.mark.parametrize("fault", ["issued-source-alias", "wrong-source-clock", "wrong-return", "divider-retap",
                                    "selector-swap", "turbo-bypass"])
def test_clock_control_rejects_changed_ticket_and_clock_identities(mappings, fault):
    from copy import deepcopy
    from shamaos.hardware.clock_control import _binding

    control = deepcopy(mappings[2])
    step = control["cells"]["u_step"]["connections"]
    if fault == "issued-source-alias":
        step["issue_ticket"] = step["core_gate"]
    elif fault == "wrong-source-clock":
        step["core_clk_issued"] = control["ports"]["clk"]["bits"]
    elif fault == "wrong-return":
        step["delivered_ticket"] = step["issue_ticket"]
    elif fault == "selector-swap":
        speed = control["cells"]["speed"]["connections"]
        speed["A"], speed["B"] = speed["B"], speed["A"]
    elif fault == "turbo-bypass":
        control["cells"]["speed"]["connections"]["S"] = ["1"]
    else:
        step["divider_high"] = control["ports"]["time_counter"]["bits"][9:10]
    with pytest.raises(ValueError, match="clock-control"):
        _binding(control)


@pytest.mark.parametrize("backend", ["flat", "bounded"])
def test_step_placement_retains_measured_wiring(mappings, backend, tmp_path):
    mapped, _, control = mappings
    if backend == "flat":
        part = place_flat_partition(mapped, top="shama_step_control",
                                    origin=Vec3(-3900, -60, 4570), minimum_build_y=-60)
    else:
        # Preserve the real shell's macro identity and every physical pin in
        # this single-partition placement. Other system routes remain separate.
        macro = control["cells"]["u_step"]
        ports = {k: {"direction": v, "bits": macro["connections"][k]}
                 for k, v in macro["port_directions"].items()}
        cut = tmp_path / "step-cut.json"
        cut.write_text(json.dumps({"modules": {"shama_soc": {"ports": ports, "cells": {"u_step": macro}}}}))
        logic = prepare_from_artifacts([("u_step", "shama_step_control", mapped)], cut)
        part = dict(logic.partitions)["u_step"]
    assert isinstance(part, StepPartition)
    assert part.graph.cell_count == 25
    assert part.native_geometry_fingerprint() == STEP_NATIVE_GEOMETRY_SHA256
    assert not part.manifest()["external_clock_return_verified"]
    assert not part.manifest()["external_tag_transport_verified"]


def test_step_receipt_with_actual_startup_rtl(tmp_path):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Icarus Verilog is required for STEP protocol timing")
    binary = tmp_path / "step.vvp"
    subprocess.run(["iverilog", "-g2012", "-I", str(ROOT / "rtl"), "-s", "tb_step_receipt",
                    "-o", str(binary), str(ROOT / "rtl/shama_startup_control.sv"),
                    str(ROOT / "rtl/shama_soc.sv"), str(ROOT / "tests/rtl/tb_step_receipt.sv")], check=True)
    result = subprocess.run(["vvp", str(binary)], capture_output=True, text=True, timeout=15, check=True)
    assert "STEP receipt PASS" in result.stdout


def test_complete_controller_factory_accepts_the_qualified_ticket_layout(mappings):
    from shamaos.hardware.clock_control import place_clock_control

    mapped = mappings[0].with_name("partition-u_clock_control-shama_clock_control.json")
    controller = place_clock_control(mapped, clock_control_artifacts(mapped),
                                     surface_y=-61, maximum_y=285)
    assert set(controller.input_ports) == {"clk", "power_switch", "reset_button", "pause_switch",
                                          "step_button", "shutdown_ready", "step_delivered_ticket",
                                          "turbo_switch", "fast_tap", "phase_tap"}
    assert set(controller.output_ports) == {"clock_hold", "core_clk", "rst", "step_issue_ticket", "time_counter"}
    assert len(controller.output_ports["time_counter"]) == 64
    assert sum(len(pins) for pins in (controller.input_ports | controller.output_ports).values()) == 78
    assert dict(controller.children)["u_step"].graph.cell_count == 25
    assert not controller.manifest()["complete_machine_release_eligible"]


@pytest.mark.parametrize("role", ["request_ticket", "issued_ticket"])
@pytest.mark.parametrize("fault", ["alias-high", "alias-unknown", "native-parameters"])
def test_source_step_rejects_conflicting_storage_initialization_and_parameters(mappings, role, fault):
    from shamaos.bounded_system import _step_registers

    mapped = json.loads(mappings[0].read_bytes())["modules"]["shama_step_control"]
    bits = mapped["netnames"][role]["bits"]
    if fault == "native-parameters":
        register, = (cell for cell in mapped["cells"].values()
                     if cell["type"] == "DFF" and cell["connections"]["Q"] == bits)
        register["parameters"] = {"unsupported": "1"}
    else:
        mapped["netnames"]["conflicting_storage_alias"] = {
            "bits": bits, "attributes": {"init": "1" if fault == "alias-high" else "x"}}
    with pytest.raises(ValueError, match="native"):
        _step_registers(mapped)


def _ticket_transport_samples():
    def signal(changes):
        values = [False] * 220
        for tick, value in changes:
            values[tick:] = [value] * (220 - tick)
        return values

    return {
        "source_clock": signal(((20, True), (40, False), (70, True), (90, False),
                                (120, True), (140, False), (170, True), (190, False))),
        "source_data": signal(((10, True), (60, False), (110, True), (160, False))),
        "source_q": signal(((27, True), (77, False), (127, True), (177, False))),
        "remote_clock": signal(((35, True), (55, False), (85, True), (105, False),
                                (135, True), (155, False), (185, True), (205, False))),
        "remote_data": signal(((25, True), (75, False), (125, True), (175, False))),
        "remote_q": signal(((42, True), (92, False), (142, True), (192, False))),
    }


def test_ticket_transport_qualifies_complete_pre_edge_waveforms():
    from experiments.step_control_timing.check_receipt import qualify_ticket_transport

    assert qualify_ticket_transport(**_ticket_transport_samples()) == {
        "delay_rt": 15, "clock_edges": 8, "data_edges": 4, "issued_edges": 4,
        "tickets": [True, False, True, False],
    }


def test_ticket_transport_preserves_a_two_tick_data_pulse_between_clocks():
    from experiments.step_control_timing.check_receipt import qualify_ticket_transport

    samples = _ticket_transport_samples()
    samples["source_data"][200:202] = [True, True]
    samples["remote_data"][215:217] = [True, True]
    assert qualify_ticket_transport(**samples) == {
        "delay_rt": 15, "clock_edges": 8, "data_edges": 6, "issued_edges": 4,
        "tickets": [True, False, True, False],
    }


@pytest.mark.parametrize("fault", ["empty", "lost-clock-edge", "clock-polarity", "data-skew",
                                   "filtered-short-data-pulse", "source-Q", "remote-Q",
                                   "published-Q-instead-of-D", "truncated-trace"])
def test_ticket_transport_rejects_vacuous_or_wrong_edge_identity(fault):
    from experiments.step_control_timing.check_receipt import qualify_ticket_transport

    samples = _ticket_transport_samples()
    if fault == "empty":
        samples = {name: [False] * 220 for name in samples}
    elif fault == "lost-clock-edge":
        samples["remote_clock"][205:] = [True] * 15
    elif fault == "clock-polarity":
        samples["remote_clock"] = [not value for value in samples["remote_clock"]]
    elif fault == "data-skew":
        samples["remote_data"] = [False] + samples["remote_data"][:-1]
    elif fault == "filtered-short-data-pulse":
        samples["source_data"][200:202] = [True, True]
    elif fault == "source-Q":
        samples["source_q"][27] = False
    elif fault == "remote-Q":
        samples["remote_q"][42] = False
    elif fault == "published-Q-instead-of-D":
        samples["remote_data"] = [False] * 15 + samples["source_q"][:-15]
    else:
        samples["remote_data"].pop()
    with pytest.raises(ValueError, match="ticket transport"):
        qualify_ticket_transport(**samples)


def test_native_control_scenario_uses_the_current_ticket_interface():
    from experiments.step_control_timing.check_receipt import make_scenario

    names = ("clk", "divider_test_boundary", "owner_data", "pause_switch", "power_switch",
             "reset_button", "shutdown_ready", "step_button")
    inputs = {name: [index, 0, 0] for index, name in enumerate(names)}
    signals = ("core_clk", "rst", "clock_hold", "u_step.request_ticket_Q",
               "u_step.issued_ticket_Q", "u_step.delivered_ticket", "tag_Q", "owner_Q")
    outputs = {name: [index, 1, 0] for index, name in enumerate(signals)}
    scenario = make_scenario(inputs, outputs)
    assert sum(step["ticks"] for step in scenario["steps"]) == 200000
    assert all(set(step.get("drive", {})) <= set(inputs) for step in scenario["steps"])
    assert set(scenario["steps"][-1]["expect"]) <= set(outputs)
    assert scenario["steps"][-1]["expect"]["u_step.delivered_ticket"] is False


def _reopen_reference():
    names = ("clk", "divider_test_boundary", "owner_data", "pause_switch", "power_switch",
             "reset_button", "shutdown_ready", "step_button")
    return {
        "inputs": {name: [index, 0, 0] for index, name in enumerate(names)},
        "outputs": {"core_clk": [20, 0, 0], "request": [21, 0, 0]},
        "initial_ticks": 0,
        "steps": [
            {"ticks": 2, "drive": {"power_switch": True, "pause_switch": True, "owner_data": True}},
            {"ticks": 1, "drive": {"step_button": True}},
            {"ticks": 6, "drive": {"step_button": False}},
            {"ticks": 4, "drive": {"divider_test_boundary": True}},
            {"ticks": 2, "drive": {"divider_test_boundary": False}},
            {"ticks": 1, "drive": {"step_button": True}},
            {"ticks": 1, "drive": {"step_button": False}},
            {"ticks": 1, "drive": {"divider_test_boundary": True}},
            {"ticks": 4, "drive": {"divider_test_boundary": False}},
        ],
    }


def test_reopen_scenario_preserves_saved_static_drives_and_event_times():
    from copy import deepcopy
    from experiments.step_control_timing.check_receipt import make_reopen_scenario

    original = _reopen_reference()
    preserved = deepcopy(original)
    scenario = make_reopen_scenario(original, start_tick=5, end_tick=20,
                                    traced_signals=["core_clk", "request"],
                                    initial_expected={"core_clk": False, "request": True},
                                    final_expected={"core_clk": False, "request": True})
    assert set(scenario["inputs"]) == {"step_button", "divider_test_boundary"}
    assert [step["ticks"] for step in scenario["steps"]] == [4, 4, 2, 1, 1, 1, 2]
    assert [step["drive"] for step in scenario["steps"]] == [
        {}, {"divider_test_boundary": True}, {"divider_test_boundary": False},
        {"step_button": True}, {"step_button": False},
        {"divider_test_boundary": True}, {"divider_test_boundary": False},
    ]
    assert scenario["steps"][0]["continuous"] is True
    assert scenario["steps"][0]["expect"] == {"core_clk": False, "request": True}
    assert scenario["steps"][-1]["expect"] == {"core_clk": False, "request": True}
    assert original == preserved


@pytest.mark.parametrize("fault", ["ack-input", "held-saved-button", "reset-in-window",
                                   "invalid-interval", "unfinished-phase", "unknown-contact"])
def test_reopen_scenario_rejects_changed_or_forged_saved_state(fault):
    from experiments.step_control_timing.check_receipt import make_reopen_scenario

    original = _reopen_reference()
    end_tick = 20
    initial = {"core_clk": False, "request": True}
    if fault == "ack-input":
        original["inputs"]["delivered_ticket"] = [30, 0, 0]
    elif fault == "held-saved-button":
        original["steps"][2]["drive"]["step_button"] = True
    elif fault == "reset-in-window":
        original["steps"][3]["drive"]["reset_button"] = True
    elif fault == "invalid-interval":
        end_tick = 40
    elif fault == "unfinished-phase":
        end_tick = 18
    else:
        initial["unknown"] = False
    with pytest.raises(ValueError, match="reopen"):
        make_reopen_scenario(original, start_tick=5, end_tick=end_tick,
                             traced_signals=["core_clk", "request"],
                             initial_expected=initial,
                             final_expected={"core_clk": False, "request": True})


def test_route_cut_changes_one_saved_wire_and_preserves_comparator_strength(tmp_path):
    import nbtlib
    from experiments.step_control_timing.check_receipt import cut_saved_route
    from shamaos.hardware.memory import DUST, SUPPORT
    from shamaos.model import BlockState, Placement
    from shamaos.worldio import AIR, NativeWorldReader, NativeWorldWriter, _Region

    source = tmp_path / "source"
    wire, other = Vec3(4, -56, 0), Vec3(40, -56, 0)
    comparator = BlockState.of("minecraft:comparator", facing="east", mode="compare", powered="true")
    with NativeWorldWriter(source, surface_y=-61, spawn_platform=False) as writer:
        writer.set_block(Placement(Vec3(0, -56, 0), comparator, "retained-comparator"))
        for point in (wire, other):
            writer.set_block(Placement(point.offset(dy=-1), SUPPORT, "support"))
            writer.set_block(Placement(point, DUST, "wire"))
        writer.validate()
    region = _Region(source / "region/r.0.0.mca")
    root = region.read(0)
    root["block_entities"][0]["OutputSignal"] = nbtlib.Int(7)
    region.write(0, root)
    region.compact()
    report = cut_saved_route(source, tmp_path / "cut", wire, expected_name="minecraft:redstone_wire")
    assert report["removed_position"] == [4, -56, 0]
    assert report["source_unchanged"] and report["other_chunk_records_unchanged"]
    assert NativeWorldReader(source).get_block(wire) == DUST
    fresh = NativeWorldReader(tmp_path / "cut")
    assert fresh.get_block(wire) == AIR and fresh.get_block(other) == DUST
    assert fresh.get_block(wire.offset(dy=-1)) == SUPPORT
    saved = _Region(tmp_path / "cut/region/r.0.0.mca").read(0)
    assert int(saved["block_entities"][0]["OutputSignal"]) == 7


@pytest.mark.parametrize("fault", ["wrong-block", "existing-destination"])
def test_route_cut_rejects_unsupported_or_existing_targets(tmp_path, fault):
    from experiments.step_control_timing.check_receipt import cut_saved_route
    from shamaos.hardware.memory import SUPPORT
    from shamaos.model import Placement
    from shamaos.worldio import NativeWorldWriter

    source, destination = tmp_path / "source", tmp_path / "cut"
    point = Vec3(0, -56, 0)
    with NativeWorldWriter(source, surface_y=-61, spawn_platform=False) as writer:
        writer.set_block(Placement(point, SUPPORT, "support"))
    if fault == "existing-destination":
        destination.mkdir()
    with pytest.raises(ValueError, match="route cut"):
        cut_saved_route(source, destination, point, expected_name="minecraft:redstone_wire")


@pytest.mark.parametrize("delivered", [True, False], ids=["connected", "open-clock-branch"])
def test_saved_mapped_arbiter_returns_only_delivered_clock_edges(mappings, tmp_path, delivered):
    from shamaos.bounded_system import BoundedShell, _sha
    from shamaos.hardware.interfaces import RoutingInterfaces
    from shamaos.hardware.logic import template_for
    from shamaos.hardware.netlist_cut import mapped_cell_cut
    from shamaos.hardware.partition_placement import _literal_states
    from shamaos.mchprs_import import export_world
    from shamaos.model import Placement
    from shamaos.synthesis import build_physical_netlist
    from shamaos.worldio import NativeWorldReader, NativeWorldWriter
    from test_mchprs_runtime import west_driver
    from test_mchprs_sparse_runtime import _run_sparse, _runner

    runner = _runner("SHAMA_MCHPRS_TERRAIN_RUNNER")
    _, module, _ = mappings
    cell = "bus_owner_receipt"
    cut = mapped_cell_cut(module, [cell], name="arbiter_register")
    bits = {pin: value[0] for pin, value in module["cells"][cell]["connections"].items()}
    control = module["cells"]["u_clock_control"]["connections"]
    tag_name, = (name for name, item in module["cells"].items()
                 if item["type"] == "DFF" and item["connections"].get("Q") == control["step_delivered_ticket"])
    assert {"cell": tag_name, "pin": "C", "index": 0} in (
        cut["cut_boundary"]["outgoing"][str(bits["Y"])]["outside_consumers"])
    path = tmp_path / "arbiter-cut.json"
    path.write_text(json.dumps(cut))
    physical = build_physical_netlist(path, top="arbiter_register", origin=Vec3(0, -56, 0),
        routing_branch_y=-20, routing_trunk_y=-16, minimum_build_y=-60)
    access = {p: ("north",) for ports in (physical.input_ports, physical.output_ports)
              for pins in ports.values() for p in pins}
    routing = RoutingInterfaces(access, tuple(physical._iter_local_placements("arbiter")), {}, (), -60)
    shell = BoundedShell(physical, routing, {"path": str(path), "sha256": _sha(path)}, 319, -160)
    origin = physical.cell_origins[cell]
    pins = {pin: origin.offset(pos.x, pos.y, pos.z)
            for pin, pos in template_for(physical.cell_types[cell]).pins.items()}
    states = _literal_states(shell.iter_placements())
    # Remove the last delivery repeater, leaving the source and return wires intact.
    last_clock_repeater = pins["C"].offset(dz=1)
    assert states[last_clock_repeater].name == "minecraft:repeater"
    if not delivered:
        del states[last_clock_repeater]
    world = tmp_path / "world"
    with NativeWorldWriter(world, surface_y=-61, spawn_platform=False) as writer:
        for position, state in states.items():
            writer.set_block(Placement(position, state, "arbiter"))
        assert writer.validate()["status"] == "passed"
    reader = NativeWorldReader(world)
    assert all(reader.get_block(pos) == state for pos, state in states.items())
    stream = tmp_path / "world.jsonl"
    export_world(world, stream)

    inputs = {pin: physical.input_ports[f"i{bits[pin]}"][0] for pin in ("C", "D")}
    outputs = {**pins, "source": inputs["C"], "returned": physical.output_ports[f"o{bits['Y']}"][0]}
    def coords(point):
        return [point.x, point.y, point.z]
    steps = []
    for data in (True, False, True, False):
        steps.extend([{"drive": {"C": False, "D": data}, "ticks": 256},
                      {"drive": {"C": True}, "ticks": 256,
                       "expect": {"returned": delivered, "Q": delivered and data}},
                      {"drive": {"C": False}, "ticks": 256}])
    scenario = {"inputs": {name: coords(west_driver(pin)) for name, pin in inputs.items()},
                "outputs": {name: coords(pin) for name, pin in outputs.items()},
                "initial_ticks": 128, "steps": steps, "capture_trace": True}
    traces = _run_sparse(runner, stream, scenario, tmp_path)["traces"]
    def transitions(name):
        trace = traces[name]
        return [i for i in range(1, len(trace)) if trace[i - 1] != trace[i]]
    assert len(transitions("source")) == 8
    if not delivered:
        assert all(not any(traces[name]) for name in ("C", "Q", "Y", "returned"))
        return
    edges = transitions("C")
    assert len(edges) == 8
    assert transitions("Y") == [i + 1 for i in edges]
    returns = transitions("returned")
    assert len(returns) == len(edges) and returns[0] > edges[0] + 1
    assert returns == [i + returns[0] - edges[0] for i in edges]
    assert transitions("Q") == [i + 7 for i in edges[::2]]
