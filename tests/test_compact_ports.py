"""Bind just the real port declarations and outer assignments. No component mapping."""
from dataclasses import replace
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

from shamaos import system_build as system
from shamaos.input_schedule import InputSchedule, bind_panel_clocks, verify_panel_links
from shamaos.stack_links import verify_stack_links
from shamaos.memory_timing import verify_memory_links
from shamaos.display_timing import verify_display_links

ROOT = Path(__file__).resolve().parents[1]


def _ports(tmp_path):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys or not shutil.which("iverilog"):
        pytest.skip("interface elaboration requires Icarus and Yosys")
    sources = system._flash_os_sources([ROOT / path for path in system.SOC_RTL_FILES], ROOT)
    text = subprocess.check_output(
        ["iverilog", "-g2012", "-DSYNTHESIS", "-I", "rtl", "-E", "-o", "-", *sources],
        cwd=ROOT, text=True)
    text = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)
    declarations = {name: rest for name, rest in re.findall(r"\bmodule\s+(\w+)\b(.*?)\bendmodule\b", text, re.S)}
    names = [top for _, top in (*system.PARTITION_SPECS, *system.INPUT_HELPERS)]
    names.extend(("shama_stack_bank", "shama_input_latch_bank", "DFF_CLOCK_RECEIPT",
                  "AO22", "BUF", "WRITE_GUARD"))
    source = tmp_path / "ports.sv"
    with source.open("w") as stream:
        for name in names:
            header = declarations[name].split(";", 1)[0]
            print(f"(* blackbox *) module {name}{header}; endmodule", file=stream)
        print("module shama_soc" + declarations["shama_soc"] + "endmodule", file=stream)
    # Only the wiring between the opaque ports is elaborated, with no
    # technology mapping, cell placement, checkpoints or world data.
    cmd = "read_verilog -sv ports.sv; hierarchy -check -top shama_soc; proc; opt_clean; write_json ports.json"
    subprocess.run([yosys, "-q", "-p", cmd], cwd=tmp_path, check=True, timeout=20)
    return tmp_path / "ports.json"


def test_hierarchy_check_refuses_an_interface_only_circuit_and_simulation_divider(tmp_path):
    from tools.check_compact_rtl import verify_hierarchy

    modules = json.loads(_ports(tmp_path).read_bytes())["modules"]
    # These declarations are sufficient for port-order tests. None of
    # them can stand in for the actual CPU in the full hierarchy check.
    with pytest.raises(ValueError, match="missing implementation for u_cpu"):
        verify_hierarchy(modules)
    modules["shama_soc"]["parameter_default_values"]["CORE_DIV_BIT"] = "0" * 32
    with pytest.raises(ValueError, match="physical divider"):
        verify_hierarchy(modules)


def test_compact_source_wiring(tmp_path):
    initial = _ports(tmp_path)
    module = json.loads(initial.read_bytes())["modules"]["shama_soc"]
    assert verify_stack_links(module, full=True)["private_signals"] == 379
    assert verify_panel_links(module) == InputSchedule(0)
    system.verify_flash_bus(module)
    expected = {"u_cache": 11, "u_ram": 15, "u_flash": 16, "u_vram": 13}
    assert expected == system.WORD_LINK_WIDTHS
    for name, width in expected.items():
        row = module["cells"][name]["connections"]["req_addr"]
        assert len(row) == width
        row[0], row[1] = row[1], row[0]
        with pytest.raises(ValueError, match="compact word address"):
            system.verify_flash_bus(module)
        row[0], row[1] = row[1], row[0]
    assert verify_memory_links(module) == 410
    selected = InputSchedule(8)
    rebound = bind_panel_clocks(initial, tmp_path/"bound.json", selected)
    actual = json.loads(rebound.read_bytes())["modules"]["shama_soc"]
    assert verify_stack_links(actual, full=True)["private_signals"] == 379
    assert verify_panel_links(actual) == selected
    assert verify_memory_links(actual) == 410
    assert verify_display_links(actual) == 510
    changed = {(name, pin) for name, cell in actual["cells"].items()
               for pin, bits in cell["connections"].items() if bits != module["cells"][name]["connections"][pin]}
    assert changed == {("u_input_capture", "clk")}
    # Faults are introduced one at a time into the original, elaborated pins.
    from copy import deepcopy
    for fault in ("clock", "extra", "short", "swap", "reset", "detached", "alias", "public", "ack", "event",
                  "release", "ram-clock", "gpu-reset", "buttons", "shutdown", "counter-alias"):
        broken = deepcopy(actual)
        nets = {k: cell["connections"] for k, cell in broken["cells"].items()}
        bridge = nets["u_input_capture"]
        if fault == "clock":
            nets["u_input"]["clk"] = bridge["clk"]
        elif fault == "ram-clock":
            nets["u_ram"]["clk"] = nets["u_clock_control"]["clk"]
        elif fault == "gpu-reset":
            nets["u_gpu"]["rst"] = bridge["queue_reset"]
        elif fault == "buttons":
            ctrl = nets["u_clock_control"]
            ctrl["reset_button"], ctrl["step_button"] = ctrl["step_button"], ctrl["reset_button"]
        elif fault == "shutdown":
            nets["u_cpu"]["external_hold"] = ["1"]
        elif fault == "counter-alias":
            nets["u_clock_control"]["time_counter"][10] = nets["u_cpu"]["clk"][0]
        elif fault == "extra":
            nets["u_cpu"]["stray"] = bridge["clk"]
        elif fault == "short":
            nets["u_panel_sample"]["sample"].pop()
        elif fault == "swap":
            nets["u_input"]["kb_cols"].reverse()
        elif fault == "reset":
            bridge["rst"] = nets["u_clock_control"]["rst"]
        elif fault == "detached":
            bridge["input_busy"] = ["0"]
        elif fault == "alias":
            nets["u_cpu"]["tap"] = bridge["controller_out"]
        elif fault == "ack":
            nets["u_input"]["event_ack_data"].reverse()
        elif fault == "event":
            nets["u_cpu"]["event_code"] = nets["u_input"]["key_code"]
        elif fault == "release":
            nets["u_panel_pulse"]["feedback"].reverse()
        else:
            broken["ports"]["tap"] = dict(direction="output", bits=bridge["clk"])
        with pytest.raises(ValueError):
            verify_panel_links(broken)


@pytest.mark.parametrize("command_defaults", (True, False))
def test_every_declared_compact_pin_has_a_device(tmp_path, command_defaults):
    from shamaos.cli import _use_compact_geometry
    from types import SimpleNamespace
    from shamaos.generator import load_config
    from shamaos.model import Vec3
    ports = json.loads(_ports(tmp_path).read_bytes())["modules"]["shama_soc"]["ports"]
    positions = iter(range(-40000, -10000, 4))

    def vector(direction):
        return {key: tuple(Vec3(next(positions), -59, -30000) for _ in pin["bits"])
                for key, pin in ports.items() if pin["direction"] == direction}

    labels = SimpleNamespace(input_ports=vector("input"), output_ports=vector("output"),
                             manifest=lambda: {}, shell=None)
    config = load_config(ROOT/"configs/default.toml")
    if command_defaults:
        _use_compact_geometry(config)
    assert bool(config["generator"].get("compact_regular_layout")) == command_defaults
    prepared = system.prepare_system(config, build_dir=tmp_path, logic_factory=lambda **kw: labels)
    assert system.check_device_connections(prepared) == dict(shell_bits=1948, device_contacts=2177,
                                                            external_nets=1948, unwired_shell_bits=0)
    flags = prepared.metadata["debug_panel"]
    busy, = flags["input_capture_busy"]
    assert busy["x"] == flags["debug_flags"][0]["x"] + 4*17
    assert flags["debug_sha_busy"][0]["x"] == flags["debug_flags"][0]["x"] + 4*18
    assert sum(map(len, flags.values())) == 1004

    # These corruptions preserve the inventory, driver directions and fanout.
    # Both the shell end and the hardware end must retain their bit identity.
    keyed = {n.name: n for n in prepared.nets}
    for field, left, right in (
        ("sinks", "reset", "manual_step"),
        ("source", "controller[0]", "controller[1]"),
        ("sinks", "kb_rows[0]", "kb_cols[0]"),
        ("source", "display_row_data[0]", "display_row_data[319]"),
        ("sinks", "display_row_select[0]", "display_row_select[179]"),
        ("sinks", "ram_bank_select[0]", "ram_bank_select[1]"),
        ("sinks", "flash_selected_word[0]", "flash_selected_word[1]"),
        ("source", "cache_selected_word[0]", "cache_selected_word[1]"),
        ("name", "ram_write_commit", "ram_read_enable"),
    ):
        a, b = keyed[left], keyed[right]
        altered = dict(keyed)
        altered[left] = replace(a, **{field: getattr(b, field)})
        altered[right] = replace(b, **{field: getattr(a, field)})
        with pytest.raises(ValueError, match="external device binding"):
            system.check_device_connections(replace(prepared, nets=tuple(altered.values())))
    with pytest.raises(ValueError, match="preplanned device wiring"):
        stale = SimpleNamespace(nets=tuple(altered.values()))
        system.check_device_connections(replace(prepared, fabric_routes=stale))


@pytest.mark.skipif(not shutil.which("iverilog"), reason="source elaboration needs Icarus")
@pytest.mark.parametrize("compact", (True, False))
def test_compact_headers_and_actual_modules_elaborate_as_one_unit(compact):
    sources = system._flash_os_sources([ROOT / path for path in system.SOC_RTL_FILES], ROOT, compact=compact)
    assert not {source.stem for source in sources} & system.RETIRED_OS_MODULES
    assert {source.name for source in sources}.isdisjoint({"sha256_fixed64.sv","bitcoin_dsha256.sv"})
    result = subprocess.run(["iverilog","-g2012","-tnull","-I","rtl","-s","shama_soc",*sources],
                            cwd=ROOT,capture_output=True,text=True,timeout=30)
    assert result.returncode == 0, result.stderr[-1800:]
    assert not re.search(r"warning: Port .* expects", result.stderr)


def test_clock_receipt_all_macro_bindings_and_exact_shell_cut(tmp_path):
    from shamaos.shell_partition import partition_shell,_bindings
    from shamaos.bounded_system import _strict_shell
    from shamaos.synthesis import synthesize_json

    _ports(tmp_path)
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    mapped = tmp_path/"interconnect.json"
    # The declaration file contains no processor, application, queue,
    # controller or memory implementation. Only the outer glue is mapped.
    synthesize_json([tmp_path/"ports.sv"], top="shama_soc", output_json=mapped, repo_root=ROOT, yosys=yosys)
    instances = [name for name,_ in (*system.PARTITION_SPECS,*system.INPUT_HELPERS)]
    instances += [bank for group in system.PRIVATE_BANKS.values() for bank in group]+["u_panel_pulse"]
    assert len(instances)==18
    raw = json.loads(mapped.read_bytes())
    _strict_shell(mapped,"shama_soc",_bindings(raw,"shama_soc",instances))
    pins,body = tmp_path/"pins.json",tmp_path/"body.json"
    record = partition_shell(mapped,"shama_soc",instances,pins,body)
    assert record["flattened_connections_verified"] and record["cells"]>0
    from shamaos.hardware.partition_planner import Graph
    from shamaos.shell_partition import meter_bits
    moved = json.loads(body.read_bytes())["modules"]["shama_shell_logic"]
    clock = raw["modules"]["shama_soc"]["cells"]["u_clock_control"]["connections"]["core_clk"]
    bank = [c for c in moved["cells"].values() if c["type"] == "DFF"]
    assert len(bank) == 352 and all(c["connections"]["C"] == clock for c in bank)
    assert {c["connections"]["Q"][0] for c in bank} == meter_bits(raw["modules"]["shama_soc"])
    assert Graph.read(body,"shama_shell_logic").cell_count == record["cells"]
    assert not any(c["type"]=="DFF_CLOCK_RECEIPT" for c in moved["cells"].values())
    assigned = InputSchedule(11)
    path = bind_panel_clocks(pins,tmp_path/"assigned.json",assigned)
    new = json.loads(path.read_bytes())
    bindings = _bindings(new,"shama_soc",instances+[record["instance"]])
    module = _strict_shell(path,"shama_soc",bindings)
    assert verify_panel_links(module) == assigned

    # Exercise the actual outer strip and its ties against the declared
    # interfaces. Macro contact locations below are synthetic, so this
    # test does not require a physical placement of the components.
    from itertools import count
    from shamaos.bounded_system import _front_ports
    from shamaos.compact_placement import packed_front
    from shamaos.model import Vec3
    from shamaos.synthesis import MacroInstance, build_physical_netlist
    positions = count(-24000,4)
    macros = {}
    for name, part in bindings.items():
        for bank in (part.input_ports,part.output_ports):
            for key, bits in bank.items():
                bank[key] = tuple(Vec3(next(positions), -30, -400) for _ in bits)
        macros[name] = MacroInstance(name,part.top,part)
    initial = build_physical_netlist(path, top="shama_soc", origin=Vec3(-4100,283,-180),
                                     macro_instances=macros, minimum_build_y=-60,
                                     routing_branch_y=301, routing_trunk_y=305)
    columns = packed_front(initial)
    new_shell = _front_ports(initial,-50,front_y=295,columns=columns)
    assert len(columns) == len(set(columns.values())) == 1948
    assert max(columns.values())-min(columns.values())+1 == (len(columns)-1)*4+1
    assert max(p.x for p in columns)-min(p.x for p in columns)+1 > (len(columns)-1)*4+1
    for before, after in ((initial.input_ports,new_shell.input_ports),
                          (initial.output_ports,new_shell.output_ports)):
        assert after == {name:tuple(Vec3(columns[p],295,-50) for p in pins) for name,pins in before.items()}
    for a,b in zip(initial.nets,new_shell.nets,strict=True):
        assert a.bit == b.bit
        for old, moved in zip((a.source,*a.sinks),(b.source,*b.sinks),strict=True):
            expected = Vec3(columns[old.pos],295,-50) if old.name.startswith("port:") else old.pos
            assert moved == replace(old,pos=expected)
    assert new_shell.north_constant_high == tuple(Vec3(columns[p],295,-50) for p in initial.north_constant_high)
