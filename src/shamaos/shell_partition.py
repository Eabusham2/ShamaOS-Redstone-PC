"""Group ordinary mapped gates and core-clocked counter banks behind an exact interface.

No logic is synthesized or retimed here. The ordinary bounded placement and
system timing/geometry audits still apply to the returned pair of maps.
"""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from .hardware.logic import normalize_cell_type, template_for


SHELL_LOGIC_INSTANCE = "u_shell_logic"
SHELL_LOGIC_TOP = "shama_shell_logic"
_GATES = {"AND", "NAND", "NOR", "NOT", "BUF", "AO21", "AO22", "WRITE_GUARD"}
_ONE = "0" * 31 + "1"


def _unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"repeated mapped JSON field {name!r}")
        result[name] = value
    return result


def _read(path):
    data = Path(path).read_bytes()
    return json.loads(data, object_pairs_hook=_unique), sha256(data).hexdigest()


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _bindings(raw, top, instances):
    """Supply declared macro port shapes to the existing native STEP checks."""
    names = tuple(name.lstrip("\\") for name in instances)
    if not all(names) or len(set(names)) != len(names):
        raise ValueError("external shell instance identities must be unique")
    cells = raw["modules"][top]["cells"]
    indexed = {name.lstrip("\\"): cell for name, cell in cells.items()}
    if len(indexed) != len(cells):
        raise ValueError("ambiguous escaped shell cell name")
    bindings = {}
    for name in names:
        if name not in indexed:
            raise ValueError(f"missing shell instance {name!r}")
        cell = indexed[name]
        kind = cell["type"].lstrip("\\")
        pins = cell["connections"]
        directions = cell.get("port_directions", {})
        declaration = raw["modules"].get(kind)
        if declaration is None:
            if set(directions) != set(pins):
                raise ValueError("shell macro has no declared port directions")
            ports = {key: {"direction": directions[key], "bits": bits} for key, bits in pins.items()}
        else:
            ports = declaration["ports"]
            if declaration.get("cells"):
                raise ValueError("an external shell instance must be a black box")
        if (set(ports) != set(pins) or directions.keys() - pins.keys()
                or any(p["direction"] not in ("input", "output") for p in ports.values())):
            raise ValueError("shell macro pin inventory or direction mismatch")
        bindings[name] = SimpleNamespace(top=kind,
            input_ports={k: p["bits"] for k, p in ports.items() if p["direction"] == "input"},
            output_ports={k: p["bits"] for k, p in ports.items() if p["direction"] == "output"})
    return bindings


def meter_bits(module):
    """Locate the registered usage words, excluding startup, CDC and STEP."""
    words = ("debug_ram_used","debug_cache_used","debug_flash_used","debug_lifecycle",
             *(f"live[{n}]" for n in range(4)), *(f"monitor_bank[{n}].snapshot.saved" for n in range(3)))
    result = set()
    for key in words:
        signal = module.get("netnames", {}).get(key)
        if signal is None:
            continue
        bits = signal["bits"]
        if len(bits)!=32 or any(type(b) is not int for b in bits) or len(result.union(bits))!=len(result)+32:
            raise ValueError(f"malformed or aliased activity word {key}")
        result.update(bits)
    return result


def _cut(path, raw, top, instances):
    from .bounded_system import _strict_shell

    module = raw["modules"][top]
    cells = module["cells"]
    if (any(name.lstrip("\\") == SHELL_LOGIC_TOP for name in raw["modules"])
            or any(name.lstrip("\\") == SHELL_LOGIC_INSTANCE or c["type"].lstrip("\\") == SHELL_LOGIC_TOP
                   for name, c in cells.items())):
        raise ValueError("reserved shell logic name is already in use")
    macros = _bindings(raw, top, instances)
    # Run the production clock-receipt and native pin checks before rewriting.
    # Work from the original records, never from the checker's lowered copy.
    try:
        _strict_shell(path, top, macros)
    except KeyError as error:
        raise ValueError("unknown native cell or missing macro binding in mapped shell") from error
    local_words = meter_bits(module)
    core = cells.get("u_clock_control",{}).get("connections",{}).get("core_clk",[])
    drivers, sinks = {}, defaultdict(set)
    candidates, clock_inputs = set(), set()

    def connect(owner, bits, drives):
        if not isinstance(bits, list) or not bits:
            raise ValueError("empty mapped shell connection")
        for bit in bits:
            if not drives and bit in ("0", "1"):
                continue
            if type(bit) is not int or bit < 0:
                raise ValueError("invalid signal identity in mapped shell")
            if drives:
                if bit in drivers:
                    raise ValueError(f"multiple mapped shell drivers for bit {bit}")
                drivers[bit] = owner
            else:
                sinks[bit].add(owner)

    for port in module.get("ports", {}).values():
        connect(None, port["bits"], port["direction"] == "input")
    for name, cell in cells.items():
        key = name.lstrip("\\")
        macro = macros.get(key)
        kind = normalize_cell_type(cell["type"])
        if macro is None:
            # _strict_shell has already validated the supported Yosys DFF
            # families after lowering. Preserve their original raw pins too.
            if kind.startswith("$_") and "DFF" in kind:
                required = {"C", "D", "Q"}
                if kind.startswith("$_SDFF"):
                    required.add("R")
                if "E" in kind:
                    required.add("E")
                if (set(cell["connections"]) != required
                        or any(d != ("output" if p == "Q" else "input")
                               for p, d in cell.get("port_directions", {}).items())):
                    raise ValueError("invalid raw sequential cell interface")
            else:
                required = template_for(kind).pins.keys()
            if set(cell.get("port_directions", {})) - required:
                raise ValueError("mapped shell primitive has an invented pin direction")
            local_register = (kind == "DFF" and len(core)==1 and cell["connections"]["C"]==core and
                              len(cell["connections"]["Q"])==1 and cell["connections"]["Q"][0] in local_words)
            if kind in _GATES or local_register:
                if cell.get("parameters"):
                    raise ValueError("cannot extract a parameterized shell gate")
                candidates.add(name)
        for pin, bits in cell["connections"].items():
            drives = pin in macro.output_ports if macro is not None else pin in ("Y", "Q")
            connect(name, bits, drives)
            # Leave the complete driver cones of gated clocks, STEP and
            # special guard primitives local, even when they use plain gates.
            if not drives and (pin.lower() in {"clk", "clock", "core_clk"}
                    or (pin=="C" and (macro is not None or "DFF" in kind))
                    or key in {"u_clock_control", "u_step"}
                    or (macro is None and kind.startswith("CLOCK_"))):
                clock_inputs.update(bits)
    if sinks.keys() - drivers.keys():
        raise ValueError("mapped shell contains an undriven consumer")
    while clock_inputs:
        name = drivers.get(clock_inputs.pop())
        if name in candidates:
            candidates.remove(name)
            for pin, bits in cells[name]["connections"].items():
                if pin not in ("Y", "Q"):
                    clock_inputs.update(bits)

    # A bit can feed many pins on both sides. Cross the boundary once and
    # preserve every fanout inside each map. Literal ties stay on their pins.
    inputs, outputs = [], []
    for bit, consumers in sinks.items():
        if drivers[bit] in candidates:
            if not consumers <= candidates:
                outputs.append(bit)
        elif not candidates.isdisjoint(consumers):
            inputs.append(bit)
    ports = {name: {"direction": direction, "bits": sorted(bits)}
             for name, direction, bits in (("shell_in", "input", inputs), ("shell_out", "output", outputs))
             if bits}
    return candidates, ports


def _interface(ports):
    instance = {"hide_name": 0, "type": SHELL_LOGIC_TOP, "parameters": {}, "attributes": {},
                "port_directions": {name: port["direction"] for name, port in ports.items()},
                "connections": {name: port["bits"] for name, port in ports.items()}}
    names = {key: {"hide_name": 0, "bits": port["bits"], "attributes": {}} for key, port in ports.items()}
    blackbox = {"attributes": {"blackbox": _ONE}, "ports": ports, "cells": {}, "netnames": names}
    return instance, blackbox


def _child(ports, cells):
    _, interface = _interface(ports)
    return {"modules": {SHELL_LOGIC_TOP: dict(interface, attributes={"top": _ONE}, cells=cells)}}


def audit_shell_partition(mapped, top, instances, shell_path, child_path):
    """Flatten both serialized maps back onto the original global bit IDs."""
    from .bounded_system import _strict_shell

    instances = tuple(instances)
    source, source_sha = _read(mapped)
    moved, ports = _cut(mapped, source, top, instances)
    shell, shell_sha = _read(shell_path)
    child, child_sha = _read(child_path)
    original = source["modules"][top]
    module = shell["modules"][top]
    actual = child["modules"][SHELL_LOGIC_TOP]
    if (not moved or not ports or moved != actual["cells"].keys()
            or _encode(child) != _encode(_child(ports, actual["cells"]))):
        raise ValueError("extracted shell gate inventory or port vectors changed")
    instance, declaration = _interface(ports)
    binding = module["cells"].get(SHELL_LOGIC_INSTANCE)
    if (_encode(binding) != _encode(instance)
            or _encode(shell["modules"].get(SHELL_LOGIC_TOP)) != _encode(declaration)):
        raise ValueError("extracted shell black box changed direction, width or signal identity")
    _strict_shell(shell_path, top, _bindings(shell, top, (*instances, SHELL_LOGIC_INSTANCE)))

    # Check actual bus positions, then remove only the synthetic hierarchy.
    # Compare JSON encodings so booleans and floats cannot alias integer IDs.
    wires = {}
    for key, port in actual["ports"].items():
        for inside, outside in zip(port["bits"], binding["connections"][key], strict=True):
            if inside != outside or inside in wires:
                raise ValueError("shell boundary aliases or renumbers an original bit")
            wires[inside] = outside
    del shell["modules"][SHELL_LOGIC_TOP]
    del module["cells"][SHELL_LOGIC_INSTANCE]
    for name, cell in actual["cells"].items():
        if name in module["cells"]:
            raise ValueError("extracted shell duplicates a native cell")
        connections = {pin: [wires.get(bit, bit) if type(bit) is int else bit for bit in bits]
                       for pin, bits in cell["connections"].items()}
        module["cells"][name] = dict(cell, connections=connections)
    if _encode(shell) != _encode(source):
        raise ValueError("flattened shell differs from original cells, connections or metadata")
    return {"instance": SHELL_LOGIC_INSTANCE, "top": SHELL_LOGIC_TOP, "cells": len(moved),
            "retained_cells": len(original["cells"]) - len(moved),
            "input_bits": len(ports.get("shell_in", {}).get("bits", ())),
            "output_bits": len(ports.get("shell_out", {}).get("bits", ())),
            "source_sha256": source_sha, "shell_sha256": shell_sha, "child_sha256": child_sha,
            "flattened_connections_verified": True, "runtime_verified": False}


def partition_shell(mapped, top, instances, shell_path, child_path, *, minimum_cells=128):
    """Write an audited shell and ordinary bounded child, or return None with no writes."""
    if type(minimum_cells) is not int or minimum_cells < 1:
        raise ValueError("minimum_cells must be a positive integer")
    paths = tuple(Path(p) for p in (mapped, shell_path, child_path))
    if len({p.resolve() for p in paths}) != 3:
        raise ValueError("shell source and both output paths must be distinct")
    source, shell_path, child_path = paths
    instances = tuple(instances)
    raw, digest = _read(source)
    moved, ports = _cut(source, raw, top, instances)
    if len(moved) < minimum_cells or not ports:
        return None

    module = raw["modules"][top]
    child = _child(ports, {name: module["cells"].pop(name) for name in sorted(moved)})
    module["cells"][SHELL_LOGIC_INSTANCE], raw["modules"][SHELL_LOGIC_TOP] = _interface(ports)
    shell_path.parent.mkdir(parents=True, exist_ok=True)
    child_path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=shell_path.parent) as a, TemporaryDirectory(dir=child_path.parent) as b:
        tmp_shell, tmp_child = Path(a) / "shell.json", Path(b) / "child.json"
        tmp_shell.write_bytes(_encode(raw))
        tmp_child.write_bytes(_encode(child))
        report = audit_shell_partition(source, top, instances, tmp_shell, tmp_child)
        if report["source_sha256"] != digest:
            raise ValueError("source shell changed while extracting logic")
        tmp_child.replace(child_path)
        tmp_shell.replace(shell_path)
    return report
