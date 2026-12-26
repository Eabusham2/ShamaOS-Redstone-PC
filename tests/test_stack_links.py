"""Only use source and small interface fixtures, never a generated save."""
from copy import deepcopy

import pytest

from shamaos import system_build as system
from shamaos.stack_links import verify_stack_links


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
    assert "shama_cpu.sv" in calls[1] and "shama_soc.sv" in calls[1]
