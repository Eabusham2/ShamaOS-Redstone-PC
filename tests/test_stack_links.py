"""Only use source and small interface fixtures, never a generated save."""
from copy import deepcopy

import pytest

from shamaos import system_build as system
from shamaos.stack_links import verify_stack_links
from shamaos.shell_placement import _owner_order, _span


def cpu_links():
    bit = 2
    def wires(n):
        nonlocal bit
        bit += n
        return list(range(bit-n, bit))
    cpu = {"stack_write_data": wires(32)}
    cells = {"u_cpu": {"type": "shama_cpu", "connections": cpu}}
    for kind in ("call", "data"):
        cpu[kind+"_row_address"] = wires(8)
        cpu[kind+"_write_commit"] = wires(1)
        cpu[kind+"_selected_word"] = wires(32)
        cells[f"u_{kind}_stack"] = {"type": "shama_stack_bank", "connections": {
            "write_data": list(cpu["stack_write_data"]),
            **{pin: list(cpu[kind+"_"+pin]) for pin in ("row_address", "write_commit", "selected_word")}}}
    return {"cells": cells, "ports": {}}


def test_private_memory_has_separate_pointers_strobes_and_data_returns():
    info = verify_stack_links(cpu_links())
    assert info["private_signals"] == 114
    assert info["stored_bits"] == 2 * 256 * 32 and info["application_ram_bytes_used"] == 0


@pytest.mark.parametrize("fault", ["direction", "swap", "alias", "extra", "public", "strobe", "absent"])
def test_incorrect_banks_are_rejected(fault):
    module = deepcopy(cpu_links())
    cells = module["cells"]
    c = cells["u_call_stack"]["connections"]
    if fault == "direction":
        cells["u_call_stack"]["port_directions"] = {"write_data":"output"}
    if fault == "swap":
        c["selected_word"].reverse()
    if fault == "alias":
        c["row_address"][3] = c["row_address"][2]
        cells["u_cpu"]["connections"]["call_row_address"] = c["row_address"]
    if fault == "extra":
        cells["rogue"] = {"connections":{"A":c["write_commit"]}}
    if fault == "public":
        module["ports"]["leak"] = {"bits": c["write_data"]}
    if fault == "strobe":
        c["write_commit"] = cells["u_data_stack"]["connections"]["write_commit"]
    if fault == "absent":
        del cells["u_data_stack"]
    with pytest.raises(ValueError):
        verify_stack_links(module)


def test_compact_cpu_scope_does_not_leak_into_other_partitions(tmp_path, monkeypatch):
    root = system._repo_root()
    calls = []
    monkeypatch.setattr(system, "synthesize_json", lambda files, **kw: calls.append([p.name for p in files]))
    system.synthesize_partition(root, "shama_cpu", tmp_path/"compact.json", private_stacks=True)
    system.synthesize_partition(root, "shama_cpu", tmp_path/"ordinary.json")
    assert "shama_cpu.sv" not in calls[0] and "shama_soc.sv" not in calls[0]
    assert "shama_private_stacks.svh" in calls[0]
    assert "shama_flash_flat.svh" in calls[1]
    assert not set(calls[1]).intersection(f"{name}.sv" for name in system.RETIRED_OS_MODULES)


def _stores():
    module = cpu_links()
    cells = module["cells"]
    ids = iter(range(1000, 5000))
    for owner, prefix, top in (("u_gpu", "queue", "shama_gpu"),):
        lanes = system.PRIVATE_BANKS[owner]
        ports = {prefix+"_"+field:[next(ids) for _ in range(width)] for field, width in
                 (("row_address", 8), ("write_commit", 1), ("selected_word", 32*len(lanes)),
                  ("write_data", 32*len(lanes)))}
        cells[owner] = {"type":top, "connections":ports}
        for index, lane in enumerate(lanes):
            cells[lane] = {"type":"shama_stack_bank", "connections":{
                port.removeprefix(prefix+"_"): bits[32*index:32*index+32] if len(bits)>8 else bits
                for port, bits in ports.items()}}
    return module


def test_compact_store_protocol_preserves_all_six_parallel_banks():
    report = verify_stack_links(_stores(), full=True)
    assert report["stored_bits"] == 49152 and report["banks"] == 6
    assert report["private_signals"] == 114+265
    for name in ("u_gpu_queue_0", "u_gpu_queue_3"):
        for field in ("write_data", "row_address", "selected_word", "write_commit"):
            m = _stores()
            m["cells"][name]["connections"][field] = [555]*len(m["cells"][name]["connections"][field])
            with pytest.raises(ValueError):
                verify_stack_links(m, full=True)


def test_grouped_order_preserves_actual_internal_spans():
    names = [k for k, _ in system.PARTITION_SPECS]
    for banks in system.PRIVATE_BANKS.values():
        names.extend(banks)
    names += ["u_panel_sample", "u_panel_pulse", "u_input_capture", "u_shell_logic", None]
    widths = [100 + 7*i for i in range(len(names))]
    connections = [(("u_gpu", "u_gpu_queue_2"), ("u_flash", "u_gpu_queue_0", "u_gpu_queue_1")),
                   (("u_cpu", "u_flash"), ("u_panel_pulse", "u_input", "u_panel_sample")),
                   (("u_cpu", "u_call_stack", "u_data_stack"), ("u_cpu", None, "u_gpu"))]
    nets = [tuple((names.index(pin), 3, 17) for pin in net) for pair in connections for net in pair]
    result, order = _owner_order(names, widths, nets, 16)
    assert sorted(order) == list(range(len(names)))
    right, x = [0]*len(names), 127
    for i in order:
        right[i] = x
        x -= widths[i]+16
    assert _span(nets, right) == result
    for owner, banks in system.PRIVATE_BANKS.items():
        indices = [order.index(names.index(pin)) for pin in (owner, *banks)]
        assert max(indices) - min(indices) == len(banks)


@pytest.mark.parametrize("owner", tuple(system.PRIVATE_BANKS))
def test_read_and_write_margins_cover_every_private_lane(owner):
    from types import SimpleNamespace as NS
    from shamaos.hardware.interfaces import RoutingInterfaces
    from shamaos.hardware.shell_clock import wire_shell
    from shamaos.model import Vec3
    from shamaos.stack_links import _links, stack_timing
    from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet

    banks = system.PRIVATE_BANKS[owner]
    fields = {name: NS(input_ports={}, output_ports={}) for name in (owner, *banks)}
    timing = {"input_to_register": [], "register_to_output": []}
    ports = fields[owner]
    netlists = {}
    for lane, name in enumerate(banks):
        bank = fields[name]
        for pin, port, width, direction, first in _links(owner, lane):
            drive = direction == "input"
            root = (ports.output_ports if drive else ports.input_ports).setdefault(port, [])
            contacts = (bank.input_ports if drive else bank.output_ports).setdefault(pin, [])
            for i in range(width):
                j = i + first
                if j >= len(root):
                    root.append(Vec3(len(netlists)*72,-59,0))
                    label = "register_to_output" if drive else "input_to_register"
                    timing[label].append(dict(port=port, index=j, min_ticks=9, max_ticks=10+j,
                                               clock={"port":"clk","index":0}))
                contacts.append(root[j].offset(dx=12*(lane+1), dz=40))
                a = Endpoint(f"macro:{owner}[{j}]", port, root[j], drive)
                b = Endpoint(f"macro:{name}[{i}]", pin, contacts[i], not drive)
                driver, sink = (a,b) if drive else (b,a)
                netlists.setdefault(driver, []).append(sink)
    nets = tuple(RoutedNet(i, a, tuple(bs), 0) for i, (a, bs) in enumerate(netlists.items()))
    physical = PhysicalNetlist("stores", Vec3(0,-60,0), {}, {}, {}, {}, nets, (),
                               routing_branch_y=-34, routing_trunk_y=-30, minimum_build_y=-60)
    access = {e.pos:("south",) for n in nets for e in (n.source,*n.sinks)}
    wires = wire_shell(physical, RoutingInterfaces(access, (), {}, (), -60), fields, maximum_y=319)
    logic = NS(partitions=fields, shell=NS(wiring=wires))
    report = stack_timing(logic, timing, period=2000, owner=owner)
    assert tuple(report) == banks
    for row in report.values():
        assert sum(pin["paths"] for pin in row["pins"].values()) == 73
        assert min(row["margins_ticks"].values()) > 0
    with pytest.raises(ValueError, match="programmed core cycle"):
        stack_timing(logic, timing, period=20, owner=owner)
