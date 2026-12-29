"""Directed controller-to-bank timing for the four staged memory adapters."""
from __future__ import annotations

from collections import defaultdict

from .hardware.bus_timing import _family, shell_offsets
from .hardware.logic import template_for
from .hardware.memory_backbone import fabric_tile_ports
from .layout import default_origins, memory_specs, vram_spec
from .machine_spec import BANK_BYTES, CACHE_BANKS, FLASH_BANKS, RAM_BANKS, VRAM_BYTES

_BANKS = dict(cache=CACHE_BANKS, ram=RAM_BANKS, flash=FLASH_BANKS, vram=VRAM_BYTES // BANK_BYTES)
_FIELDS = dict(row_address=10, write_data=32, selected_word=32, read_enable=1, write_commit=1)


def verify_memory_links(module):
    """Require direct, correctly ordered connections with the common core clock."""
    cells = {k.lstrip("\\"): v for k, v in module["cells"].items()}
    controller = cells["u_clock_control"]["connections"]
    pins = module["ports"]
    seen = set()
    for name, banks in _BANKS.items():
        adapter = cells.get(f"u_{name}", {})
        if adapter.get("type", "").lstrip("\\") != f"shama_{name}_adapter":
            raise ValueError(f"missing {name} adapter")
        ports = adapter["connections"]
        if ports["clk"] != controller["core_clk"] or ports["rst"] != controller["rst"]:
            raise ValueError(f"wrong clock or reset on the {name} adapter")
        for field, width in dict(_FIELDS, bank_select=banks).items():
            pin = f"{name}_{field}"
            external = pins[pin]
            bits = ports[field]
            direction = "input" if field == "selected_word" else "output"
            if (len(bits) != width or bits != external["bits"] or external["direction"] != direction
                    or adapter.get("port_directions", {}).get(field, direction) != direction
                    or any(type(i) is not int or i < 0 for i in bits) or len(set(bits)) != width
                    or seen.intersection(bits)):
                raise ValueError(f"wrong direction, order, width or alias on {pin}")
            seen.update(bits)
    return len(seen)


def _bank_budget(fabric):
    # Charge four ticks per block on BOTH directions of a complete bank
    # traversal. Include a full stack climb on each leg, the decoder column
    # and room for the row gate, storage and isolated return. This is a
    # deliberately conservative design reserve, not a measured bank delay.
    depth, width = fabric.bank.depth, fabric.bank.width
    stack = fabric.layer_pitch * (min(fabric.layers, fabric.bank_count) - 1)
    return 8 * (depth + width + stack + abs(fabric.decoder_x_offset) + 256)


def _bound_paths(name, fabric, origin, ports, timing, routes, offsets):
    """Index timing by actual physical terminal, including the reversed read bus."""
    launch = {(r["port"], r["index"]):r for r in timing["register_to_output"]}
    receive = {(r["port"], r["index"]):r for r in timing["input_to_register"]}
    ties = {(r["port"], r["index"]):r["value"] for r in timing.get("constant_outputs", ())}
    leaves = fabric_tile_ports(origin, fabric)
    if len(leaves) != fabric.group_count or fabric.bank_count != _BANKS[name] or not fabric.binary_rows:
        raise ValueError(f"unexpected {name} memory bank geometry")
    visits = {}
    for i, group in enumerate(leaves):
        for field in ("bank_select", *_FIELDS):
            contacts = getattr(group, "write_enable" if field == "write_commit" else field)
            if field in ("write_commit", "read_enable"):
                contacts = (contacts,)
            for j, pin in enumerate(contacts):
                index = i*fabric.layers+j if field == "bank_select" else j
                label = f"{name}_{field}"
                if field not in ("read_enable", "write_commit"):
                    label += f"[{index}]"
                central = ports[f"{name}_{field}"][index]
                reverse = field == "selected_word"
                pair = (pin, central) if reverse else (central, pin)
                if pair in visits or central not in offsets:
                    raise ValueError(f"missing or duplicate {name} shell delivery at {label}")
                visits[pair] = label, central, field, index
    limits = defaultdict(list)
    for path in routes:
        link = visits.pop((path.source, path.sink), None)
        if link is None or link[0] != path.name:
            raise ValueError(f"unexpected physical memory link {path.name}")
        label, central, field, index = link
        key = (field, index)
        stage = (receive if field == "selected_word" else launch).get(key)
        if fabric.bank_count == 1 and key == ("bank_select",0) and ties.get(key) == "1":
            # This one-bank select is continuously asserted. There is no
            # clock edge on it and no launch register to invent.
            continue
        if (not stage or stage["clock"] != dict(port="clk", index=0)
                or stage.get("mixed_clocks") or stage.get("generated_clock")):
            raise ValueError(f"unresolved memory register path for {label}")
        wire = path.ticks + offsets[central]
        limits[field].append((stage["min_ticks"]+wire, stage["max_ticks"]+wire))
    if visits:
        raise ValueError(f"{len(visits)} unconnected {name} bank contacts")
    return {key: dict(paths=len(rows), earliest=min(r[0] for r in rows), latest=max(r[1] for r in rows))
            for key,rows in limits.items()}


def _phase_margins(paths, period, budget):
    """Clock offsets are relative to acceptance on E0. All clocks are matched."""
    row = paths["row_address"]
    bank = paths.get("bank_select", row)
    enable, data = paths["read_enable"], paths["write_data"]
    commit, feedback = paths["write_commit"], paths["selected_word"]
    address = max(row["latest"], bank["latest"])
    # E0 selects the word and latches all submitted bytes. E1 enables the
    # selected device. A full-word write can safely ignore the read return
    # only if address, enable and data are all stable before its earlier E2
    # commit. Reads and partial writes sample at E3. Partial stores have
    # one period from that merge to E4 commit. Both pulses last one period
    # and all outputs are held for another period after the falling edge.
    dff = template_for("DFF")
    return dict(
        select_before_read=period + enable["earliest"] - address - budget,
        read_setup=3*period - max(address, period + enable["latest"])
                   - feedback["latest"] - dff.setup_ticks - budget,
        read_hold=enable["earliest"] + feedback["earliest"] - dff.hold_ticks,
        full_write_address_setup=2*period + commit["earliest"] - address - budget,
        full_write_enable_setup=period + commit["earliest"] - enable["latest"] - budget,
        full_write_data_setup=2*period + commit["earliest"] - data["latest"] - budget,
        write_setup=period + commit["earliest"] - data["latest"] - budget,
        write_pulse=period + commit["earliest"] - commit["latest"] - budget,
        write_hold=period + min(bank["earliest"], row["earliest"], data["earliest"], enable["earliest"])
                   - commit["latest"] - budget)


def memory_timing(prepared, geometry, reports, *, period):
    """Read back the programmed branches and reject unsafe phase overlaps."""
    routes = prepared.fabric_routes
    logic = prepared.logic
    ports = logic.input_ports | logic.output_ports
    offsets = shell_offsets(logic.shell.wiring.tile, dict(logic.partitions))
    return _memory_paths(routes, geometry, ports, offsets, reports, period)


def _memory_paths(routes, geometry, ports, offsets, reports, period):
    """Match bank terminals and check every phase using the supplied shell delays."""
    origins = default_origins(geometry)
    paths = defaultdict(list)
    for path in routes.iter_delays():
        prefix = path.name.partition("_")[0]
        if prefix in _BANKS:
            family = _family(path.name)
            if (path.ticks + offsets.get(path.source,0) + offsets.get(path.sink,0)
                    != routes.bus_timing[family]["matched_ticks"]):
                raise ValueError(f"memory route changed after matching {path.name}")
            paths[prefix].append(path)
    results = {}
    for name, fabric in zip(_BANKS, (*memory_specs(geometry), vram_spec(geometry)), strict=True):
        group = _bound_paths(name, fabric, getattr(origins,name), ports, reports[f"u_{name}"],
                            paths[name], offsets)
        budget = _bank_budget(fabric)
        margins = _phase_margins(group, period, budget)
        results[name] = dict(banks=fabric.bank_count, tile_groups=fabric.group_count,
                             device_contacts=len(paths[name]), paths=group, margins_ticks=margins,
                             ready_edge=dict(read=3, full_write=4, masked_write=6),
                             commit_edges=dict(full_write=[2, 3], masked_write=[4, 5]),
                             local_reserve_ticks=budget, period_ticks=period, runtime_verified=False,
                             phase_ok=min(margins.values()) >= 0)
    return results
