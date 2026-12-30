"""Check the full compact source hierarchy before mapping any physical gates."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from shamaos import machine_build, system_build
from shamaos.display_timing import verify_display_links
from shamaos.input_schedule import InputSchedule, verify_panel_links
from shamaos.memory_timing import verify_memory_links
from shamaos.stack_links import verify_stack_links


ROOT = Path(__file__).resolve().parents[1]
DIVIDER = format(17, "032b")


def verify_hierarchy(modules, *, register_bank=False):
    soc = modules["shama_soc"]
    if soc.get("parameter_default_values", {}).get("CORE_DIV_BIT") != DIVIDER:
        raise ValueError("the source check requires the physical divider at bit 17")
    implementations = dict((*system_build.PARTITION_SPECS, *system_build.INPUT_HELPERS))
    macros = {name: "shama_stack_bank" for group in system_build.PRIVATE_BANKS.values() for name in group}
    macros["u_panel_pulse"] = "shama_input_latch_bank"
    if register_bank:
        macros["u_registers"] = "shama_register_bank"
    cells = dict(soc["cells"])
    for name, expected in (implementations | macros).items():
        cell = cells.get(name)
        if cell is None or cell["type"] not in modules:
            raise ValueError(f"missing hardware instance {name}")
        definition = modules[cell["type"]]
        # Yosys derives a parameter-specific name for the real clock island.
        # Verify the derived module and its effective divider before using
        # its ordinary HDL name for the same port checks as the generator.
        kind = definition.get("attributes", {}).get("hdlname", cell["type"]).lstrip("\\")
        if kind != expected:
            raise ValueError(f"{name} implements {kind}, expected {expected}")
        if name == "u_clock_control" and definition.get("parameter_default_values", {}).get("CORE_DIV_BIT") != DIVIDER:
            raise ValueError("the clock instance overrides the physical divider")
        blackbox = definition.get("attributes", {}).get("blackbox", "0").endswith("1")
        if name in implementations and (blackbox or not definition.get("cells")):
            raise ValueError(f"missing implementation for {name}")
        if name in macros and not blackbox:
            raise ValueError(f"unexpected behavioral implementation for physical macro {name}")
        cells[name] = dict(cell, type=kind)
    if {k for k in cells if k.startswith("u_")} != implementations.keys() | macros.keys():
        raise ValueError("unexpected compact component inventory")
    top = dict(soc, cells=cells)
    system_build.verify_flash_bus(top)
    if register_bank:
        from shamaos.register_links import verify_register_links
        verify_register_links(top)
    if verify_panel_links(top) != InputSchedule(0):
        raise ValueError("source must start with input timer tap 0")
    return {
        "rtl_instances": sorted(implementations),
        "physical_macro_interfaces": sorted(macros),
        "external_bits": sum(len(port["bits"]) for port in top["ports"].values()),
        "core_divider_bit": 17,
        "memory_links": verify_memory_links(top),
        "internal_word_address_bits": {
            name: len(cells[name]["connections"]["req_addr"]) for name in system_build.WORD_LINK_WIDTHS
        },
        "display_links": verify_display_links(top),
        "private_storage": verify_stack_links(top, full=True),
        "scope": "RTL hierarchy, drivers, control and bus bindings before physical placement",
        "physical_runtime_verified": False,
    }


def read_hierarchy(yosys="yosys", *, optimize=False, balanced=False, register_bank=False):
    """Read the connected source graph, without mapping gates or placing blocks."""
    tool = machine_build._tool(yosys)
    sources = system_build._flash_os_sources([ROOT / name for name in system_build.SOC_RTL_FILES],
                                              ROOT, balanced=balanced, register_bank=register_bank)
    before = machine_build._sources(ROOT)
    with tempfile.TemporaryDirectory(prefix="shamaos-source-") as directory:
        output = Path(directory) / "soc.json"
        command = "read_verilog -sv -defer -I rtl " + " ".join(p.relative_to(ROOT).as_posix() for p in sources)
        cleanup = "opt -fast" if optimize else "opt_clean"
        command += f'; hierarchy -check -top shama_soc; proc; {cleanup}; check -assert; write_json "{output.as_posix()}"'
        result = subprocess.run([tool["path"], "-Qq", "-p", command], cwd=ROOT, timeout=300,
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError((result.stdout + result.stderr)[-2400:])
        if machine_build._sources(ROOT) != before:
            raise ValueError("hardware sources changed during verification")
        modules = json.loads(output.read_bytes())["modules"]
        report = verify_hierarchy(modules,register_bank=register_bank)
    report.update(yosys=tool["version"], source_digest=machine_build._digest(before),
                  warnings=sorted(set(result.stderr.splitlines())))
    if balanced:
        report["architecture"] = "balanced"
    if register_bank:
        report["register_file"] = "shared_write"
    return report, modules


def check(yosys="yosys", *, balanced=False):
    return read_hierarchy(yosys, balanced=balanced)[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yosys", default="yosys")
    parser.add_argument("--balanced",action="store_true",help="check the optimized CPU/GPU integration")
    args = parser.parse_args()
    print(json.dumps(check(args.yosys, balanced=args.balanced), indent=2, sort_keys=True))
