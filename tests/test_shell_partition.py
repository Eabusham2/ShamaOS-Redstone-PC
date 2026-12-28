"""Mapped shell fixtures only. No synthesis, placement or timing assumptions."""
from hashlib import sha256
import json
from itertools import count

import pytest

from shamaos.hardware.partition_planner import Graph
from shamaos.shell_partition import (
    SHELL_LOGIC_INSTANCE, SHELL_LOGIC_TOP, audit_shell_partition, partition_shell,
)


def _cell(kind, **pins):
    return {"type": kind, "connections": {pin: [bit] for pin, bit in pins.items()}}


def _mapped():
    # Use the flash supervisor contract even in this five-gate example.
    # These shared write lanes do not cross the extracted logic boundary.
    address = list(range(50, 82))
    data, strobes = list(range(82, 114)), list(range(114, 118))
    inputs = dict(clk=[10], data=[21], shutdown_request=[40], external_hold=[41],
                  flash_notice=[42], mem_ready=[43], gpu_capacity_fault=[45])
    outputs = dict(result=[13], mem_valid=[44], mem_we=[46], event_ack=[47], supervisor=[48],
                   mem_addr=address, mem_wdata=data, mem_wstrb=strobes, event_ack_data=list(range(118, 144)))
    cells = {
        "u_clock_control": dict(_cell("ctrl", clk=2, core_clk=10, step_issue_ticket=11,
                                       step_delivered_ticket=14, shutdown_ready=41),
            parameters={"CORE_DIV_BIT": "10001"},
            port_directions={"clk": "input", "core_clk": "output", "step_issue_ticket": "output",
                             "step_delivered_ticket": "input", "shutdown_ready": "input"}),
        "shutdown": _cell("DFF", C=10, D=40, Q=41),
        "u_cpu": dict(type="shama_cpu", connections={**inputs, **outputs},
                      port_directions={**dict.fromkeys(inputs, "input"), **dict.fromkeys(outputs, "output")}),
        "u_gpu": dict(type="shama_gpu",
            connections=dict(capacity_fault=[45], mmio_addr=address[:12], mmio_we=[46],
                             mmio_wdata=data, mmio_wstrb=strobes),
            port_directions=dict(capacity_fault="output", mmio_addr="input", mmio_we="input",
                                 mmio_wdata="input", mmio_wstrb="input")),
        **{f"u_{name}": dict(type=f"shama_{name}_adapter",
                             connections=dict(req_wdata=data, req_wstrb=strobes),
                             port_directions=dict(req_wdata="input", req_wstrb="input"))
           for name in ("cache", "ram", "flash")},
        "bus_owner_receipt": _cell("DFF_CLOCK_RECEIPT", C=10, D=21, Q=15, Y=12),
        "tag": _cell("DFF", C=12, D=11, Q=14),
        "clock_buf": _cell("BUF", A=2, Y=32),
        "clock_inv": _cell("$_NOT_", A=32, Y=33),
        "enable": _cell("$_DFFE_PP_", C=33, D=21, E=3, Q=34),
        "special": _cell("CLOCK_OR", A=2, B=3, Y=35),
        "and": dict(_cell("$_AND_", A=3, B=13, Y=20), attributes={"src": "fixture:4"}),
        "nor": _cell("NOR", A=20, B=20, Y=21),
        "nand": _cell("NAND", A=21, B=1, Y=22),
        "tie": _cell("NOT", A="0", Y=23),
        "unused": _cell("AND", A=23, B="1", Y=24),
    }
    top = {"ports": {"clk": {"bits": [2], "direction": "input"},
                     "d": {"bits": [3, 1], "direction": "input"},
                     "signals": {"bits": [40, 42, 43], "direction": "input"},
                     "shutdown_ready": {"bits": [41], "direction": "output"},
                     "out": {"bits": [21, 22, 21, 34, "0"], "direction": "output"}},
           "cells": cells, "netnames": {"bus_owner": {"bits": [15, "0", "0"]},
             "bus_owner_next": {"bits": [21, "0", "0"]}, "core_clk_received": {"bits": [12]},
             "step_delivered_ticket": {"bits": [14], "attributes": {"init": "0"}}}}
    ids = count(2)
    cpu = {"cells": {}, "attributes": {"blackbox": "1"},
           "ports": {key: {"bits": [next(ids) for _ in cells["u_cpu"]["connections"][key]], "direction": d}
                     for key, d in cells["u_cpu"]["port_directions"].items()}}
    return {"creator": "fixture", "modules": {"shama_soc": top, "shama_cpu": cpu}}


@pytest.fixture
def paths(tmp_path):
    source = tmp_path / "original.json"
    source.write_text(json.dumps(_mapped()))
    names = ("u_clock_control", "u_cpu", "u_gpu", "u_cache", "u_ram", "u_flash")
    return source, "shama_soc", names, tmp_path / "shell.json", tmp_path / "logic.json"


def test_native_receipt_clock_cone_and_macros_remain_bound_to_the_identical_pins(paths):
    source, top, instances, shell, child = paths
    before = source.read_bytes()
    assert partition_shell(*paths) is None
    assert not shell.exists() and not child.exists()
    report = partition_shell(*paths, minimum_cells=5)
    assert (report["cells"], report["input_bits"], report["output_bits"]) == (5, 3, 2)
    assert report == audit_shell_partition(*paths)
    assert report["flattened_connections_verified"] and not report["runtime_verified"]
    for name, path in (("source", source), ("shell", shell), ("child", child)):
        assert report[f"{name}_sha256"] == sha256(path.read_bytes()).hexdigest()
    assert partition_shell(source, top, iter(reversed(instances)), shell, child, minimum_cells=1) == report
    assert source.read_bytes() == before

    original = json.loads(before)["modules"][top]
    modules = json.loads(shell.read_bytes())["modules"]
    residual = modules[top]
    extracted = json.loads(child.read_bytes())["modules"][SHELL_LOGIC_TOP]
    assert residual["netnames"] == original["netnames"]
    assert residual["ports"] == original["ports"]
    assert set(extracted["cells"]) == {"and", "nor", "nand", "tie", "unused"}
    for name, cell in original["cells"].items():
        assert (extracted if name in extracted["cells"] else residual)["cells"][name] == cell
    assert modules[SHELL_LOGIC_TOP]["ports"] == extracted["ports"]
    assert not modules[SHELL_LOGIC_TOP]["cells"]
    macro = residual["cells"][SHELL_LOGIC_INSTANCE]
    assert macro["connections"] == {"shell_in": [1, 3, 13], "shell_out": [21, 22]}
    assert macro["port_directions"] == {"shell_in": "input", "shell_out": "output"}
    graph = Graph.read(child, SHELL_LOGIC_TOP)
    assert graph.cell_count == 5 and len(graph.entities) == 10
    assert len(graph.signals[20].sinks) == len(graph.signals[21].sinks) == 2
    assert sorted(value for value, _ in graph.constants) == ["0", "1"]


@pytest.mark.parametrize("fault", ["shutdown", "write-lane", "address",
                                   "owner", "tag", "tag-init", "direction", "duplicate-driver",
                                   "undriven", "alias", "macro", "reserved", "gate-shape"])
def test_invalid_source_is_rejected_before_writing_either_map(paths, fault):
    source, top, _, shell, child = paths
    raw = _mapped()
    module = raw["modules"][top]
    cells = module["cells"]
    if fault == "shutdown":
        cells["shutdown"]["connections"]["C"] = [2]
    elif fault == "write-lane":
        cells["u_ram"]["connections"]["req_wstrb"] = [117, 116, 115, 114]
    elif fault == "address":
        cells["u_gpu"]["connections"]["mmio_addr"] = list(range(51, 63))
    elif fault == "owner":
        cells["bus_owner_receipt"]["connections"]["C"] = [2]
    elif fault == "tag":
        cells["tag"]["connections"]["D"] = [2]
    elif fault == "tag-init":
        module["netnames"]["step_delivered_ticket"]["attributes"]["init"] = "1"
    elif fault == "direction":
        cells["and"]["port_directions"] = {"A": "output"}
    elif fault == "duplicate-driver":
        cells["unused"]["connections"]["Y"] = [20]
    elif fault == "undriven":
        cells["and"]["connections"]["A"] = [999]
    elif fault == "alias":
        cells["\\nor"] = cells["nor"]
    elif fault == "macro":
        cells["u_cpu"]["connections"]["data"] = [21, 22]
    elif fault == "reserved":
        cells[SHELL_LOGIC_INSTANCE] = cells.pop("and")
    else:
        cells["nor"]["connections"].pop("B")
    source.write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        partition_shell(*paths, minimum_cells=1)
    assert not child.exists() and not shell.exists()


@pytest.mark.parametrize("fault", ["pin", "bit-type", "drop-gate", "direction", "duplicate-bit",
                                   "child-order", "shell-order", "metadata", "tag", "macro-pin"])
def test_replay_rejects_changed_serialized_graphs(paths, fault):
    _, top, _, shell, child = paths
    partition_shell(*paths, minimum_cells=1)
    outside = json.loads(shell.read_bytes())
    inside = json.loads(child.read_bytes())
    residual = outside["modules"][top]
    binding = residual["cells"][SHELL_LOGIC_INSTANCE]
    extracted = inside["modules"][SHELL_LOGIC_TOP]
    if fault == "pin":
        extracted["cells"]["nor"]["connections"]["A"] = [1]
    elif fault == "bit-type":
        extracted["cells"]["nand"]["connections"]["B"] = [True]
    elif fault == "drop-gate":
        del extracted["cells"]["unused"]
    elif fault == "direction":
        binding["port_directions"]["shell_in"] = "output"
    elif fault == "duplicate-bit":
        extracted["ports"]["shell_out"]["bits"] = [21, 21]
    elif fault == "child-order":
        extracted["ports"]["shell_in"]["bits"].reverse()
    elif fault == "shell-order":
        binding["connections"]["shell_out"].reverse()
    elif fault == "metadata":
        outside["creator"] = "different"
    elif fault == "tag":
        residual["cells"]["tag"]["connections"]["C"] = [10]
    else:
        residual["cells"]["u_cpu"]["connections"]["data"] = [22]
    shell.write_text(json.dumps(outside))
    child.write_text(json.dumps(inside))
    with pytest.raises(ValueError):
        audit_shell_partition(*paths)


def test_source_protection_and_duplicate_input_validation(paths):
    source, top, names, shell, child = paths
    with pytest.raises(ValueError, match="distinct"):
        partition_shell(source, top, names, source, child)
    with pytest.raises(ValueError, match="unique"):
        partition_shell(source, top, (*names, names[0]), shell, child)
    with pytest.raises(ValueError, match="minimum"):
        partition_shell(*paths, minimum_cells=True)
    source.write_text('{"modules": {}, "modules": {}}')
    with pytest.raises(ValueError, match="repeated"):
        partition_shell(*paths)

def test_telemetry_bank_ownership_requires_distinct_full_words():
    from shamaos.shell_partition import meter_bits
    bits=list(range(32))
    assert meter_bits({"netnames":{"live[1]":{"bits":bits}}})==set(bits)
    for bad in (bits[:-1], [*bits[:-1],0], [True,*bits[1:]]):
        with pytest.raises(ValueError,match="activity word"):
            meter_bits({"netnames":{"live[2]":{"bits":bad}}})
    with pytest.raises(ValueError,match="aliased"):
        meter_bits({"netnames":{"live[2]":{"bits":bits},"debug_lifecycle":{"bits":bits}}})
