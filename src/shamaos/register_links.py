"""Bit-for-bit CPU boundary for the optional stacked three-reader bank."""
from __future__ import annotations

from .hardware.register_bank import RegisterBank
from .model import Vec3

INSTANCE = "u_registers"
TOP = "shama_register_bank"


def verify_register_links(module):
    """Reject missing, aliased, permuted or unclocked register-file pins.

    The raw debug word is also the direct source for SHA and the R15
    context register. It must never come from a forwarded operand bus.
    """
    cells = {key.lstrip("\\"): value for key, value in module["cells"].items()}
    child = cells.get(INSTANCE, {})
    cpu = cells.get("u_cpu", {})
    q = module["ports"].get("debug_registers", {})
    if (len(cells) != len(module["cells"]) or child.get("type") != TOP or child.get("parameters")
            or cpu.get("type") != "shama_cpu" or q.get("direction") != "output"
            or sum(c["type"] == TOP for c in cells.values()) != 1):
        raise ValueError("incorrect physical register bank or CPU instance")
    bank = RegisterBank(Vec3(0, 0, 0), local_writes=True, centered_clock=True)
    incoming, outgoing = bank.input_ports, bank.output_ports
    wires = child["connections"]
    pins = cpu["connections"]
    if set(wires) != set(incoming) | set(outgoing) or "debug_registers" in pins:
        raise ValueError("CPU and physical register bank have inconsistent interfaces")
    observed = set()
    expected = {}
    for name, ports in {**incoming, **outgoing}.items():
        bits = wires[name]
        direction = "input" if name in incoming else "output"
        if (child.get("port_directions", {}).get(name) != direction or len(bits) != len(ports)
                or any(type(n) is not int or n < 0 for n in bits)
                or len(observed.union(bits)) != len(observed) + len(bits)):
            raise ValueError(f"invalid or aliased register bank pin {name}")
        observed.update(bits)
        if name == "clk":
            root = cells["u_clock_control"]["connections"]["core_clk"]
            if bits != root or bits != pins["clk"]:
                raise ValueError("CPU and register bank must share the selected core clock")
        elif name == "debug_registers":
            if bits != q["bits"]:
                raise ValueError("debug output detached from the register bank")
            expected.update(rf_operands=(bits[32:352], "input"), rf_r15=(bits[480:512], "input"))
        else:
            expected["rf_"+name] = (bits, "output" if name in incoming else "input")
    if set(expected) != {key for key in pins if key.startswith("rf_")}:
        raise ValueError("incomplete register link inventory")
    for key, (bits, direction) in expected.items():
        if pins[key] != bits or cpu["port_directions"].get(key) != direction:
            raise ValueError(f"miswired register bank at {key}")
        if key not in ("rf_operands", "rf_r15") and module["netnames"][key]["bits"] != bits:
            raise ValueError(f"register bank bus lost its lane order at {key}")
    # Apart from Q and the global clock, no external consumer is legal.
    # Compare the two complete endpoint inventories, including inactive pins.
    private = observed - set(wires["clk"])
    for name, cell in cells.items():
        if name not in ("u_cpu", INSTANCE) and any(
                not private.isdisjoint(bus) for bus in cell["connections"].values()):
            raise ValueError("unexpected tap on a private register signal")
    if any(not private.isdisjoint(port["bits"])
           for key, port in module["ports"].items() if key != "debug_registers"):
        raise ValueError("private register signal exposed on a public port")
    if any(not private.isdisjoint(bus) for name, bus in pins.items() if not name.startswith("rf_")):
        raise ValueError("aliased register signal on a CPU port")
    return dict(contacts=len(observed), storage_bits=480, read_ports=3, sha_bits=320,
                raw_debug_bits=512, scalar_forwarding=True, shared_clock=True)


def register_qualification(root):
    """Require the matching ordinary and stacked banks to retire identical app traces."""
    import json
    from .machine_build import _digest, _sources

    path = root / "docs/evidence"
    try:
        evidence = json.loads((path / "register-file.json").read_bytes())
        digest = _digest(_sources(root))
        for item, folder in (("editor", "compact-rtl"), ("apps", "flash-apps")):
            normal = json.loads((path / folder / "session.json").read_bytes())
            measured = evidence[item]
            if (normal["architecture"] != "balanced" or normal["rtl_source_digest"] != digest
                    or measured["architecture"] != "registers"
                    or normal != dict(measured, architecture="balanced")
                    or normal["physical_runtime_verified"] is not False
                    or len(normal["frames"]) != (9 if item == "editor" else 8)
                    or (item == "editor" and not (normal["program_checked"] and normal["save_reopen_checked"]))
                    or (item == "apps" and not normal["apps_checked"])):
                raise ValueError(f"incomplete or different register file workload {item}")
        return dict(eligible=True, sessions=2, matching_frames=17, rtl_source_digest=digest)
    except (ValueError, KeyError, TypeError, OSError) as error:
        return dict(eligible=False, reason=str(error)[:300])
