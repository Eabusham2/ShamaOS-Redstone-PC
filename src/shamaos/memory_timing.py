"""Directed controller-to-bank timing for the four staged memory adapters."""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache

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


@lru_cache(maxsize=64)
def _local_paths(fabric):
    """Count serial repeaters from the actual pitches, in redstone ticks.

    A conservative phase covers an entire outgoing and return traversal,
    even when they cannot both be longest on the same row. The constant
    allowance includes local input towers, qualification, row-mask buses,
    read/lock devices and output taps. It is a reserve, not a clock claim.
    """
    from .hardware.memory import StaggeredMemoryBankSpec

    bank = fabric.bank
    staggered = isinstance(bank, StaggeredMemoryBankSpec)
    branches = bank.decoder_branches if staggered else 1
    bits = max(1, (bank.words - 1).bit_length())
    low = bits - (branches.bit_length() - 1)
    last = (bank.words - 1) * bank.word_pitch + 3
    end = bank.words * bank.word_pitch + 4
    address = len(range(2, last, 15)) if staggered else len(range(0, last, 12))
    trunk = len(range(8, end + 1, 15)) if staggered else len(range(10, end + 1, 12))
    enable = (bank.depth + 16) // (14 if staggered else 10)
    if getattr(fabric,"column_decoder",False):
        from .hardware.column_memory import rail_ticks
        address,trunk,enable = rail_ticks(bank)
    # Two diodes per full turn. Charge both complete spirals and all
    # branch input stages even though a low bit bypasses the high spiral.
    turns = 2 * (bits - 1)
    branch_rail = branch_gates = 0
    if branches > 1:
        turns += 2 * low
        branch_rail = len(range(10, (2**low - 1) * bank.word_pitch + 1, 15))
        branch_gates = 6
    climb = fabric.layer_pitch * (min(fabric.layers, fabric.bank_count) - 1) // 2
    row = address + turns + branch_rail + branch_gates
    allowance = 128
    reserve = max(row, trunk, enable) + climb + trunk + climb + allowance
    return dict(address_repeaters=address, branch_rail_repeaters=branch_rail,
                branch_gate_reserve=branch_gates, decoder_helix_repeaters=turns,
                enable_repeaters=enable, data_repeaters=trunk, return_repeaters=trunk,
                max_tower_torches_each_way=climb, local_gate_reserve=allowance,
                combined_reserve_ticks=reserve)


def memory_candidate_report(*, words=1024, banks=1):
    """Compare equal-capacity local tiles with no world, RTL or external wires."""
    from .generator import _bank_chunk_footprint
    from .hardware.memory import MemoryBankSpec, StaggeredMemoryBankSpec
    from .hardware.memory_backbone import StackedMemoryFabricSpec, decoder_offset
    from .hardware.memory_streaming import _one_row_placements, _trunk_placements
    from .model import Vec3
    from .physical_resources import _control_placement_count, binary_row_resources, tile_control_chunks

    if type(words) is not int or words not in (64, 128, 256, 512, 1024):
        raise ValueError("comparison requires 64 through 1024 power-of-two rows")
    if type(banks) is not int or not 1 <= banks <= 30:
        raise ValueError("comparison requires 1 through 30 banks")
    origin = Vec3(0, -56, 0)
    candidates = {}
    for label, bank in [("reference", MemoryBankSpec(words=words)),
                        *((f"staggered-{n}", StaggeredMemoryBankSpec(words=words, decoder_branches=n))
                          for n in (1, 16, 32))]:
        fabric = StackedMemoryFabricSpec(bank.bytes * banks, bank, layers=banks, binary_rows=True,
                                         banks_per_row=1, decoder_x_offset=decoder_offset(bank))
        tile = fabric.tile_spec(0)
        bounds = fabric.bounds(origin)
        storage = banks * (_trunk_placements(bank) + words * (_one_row_placements(bank) + 4))
        control = _control_placement_count(tile)
        decoder, chunks = binary_row_resources(origin, tile, decoder_x=fabric.decoder_x_offset)
        occupied = _bank_chunk_footprint(bank, 0, 0) | tile_control_chunks(origin, tile) | chunks
        candidates[label] = dict(storage_placements=storage, selector_return_placements=control,
                                 decoder_placements=decoder, total_placements=storage + control + decoder,
                                 occupied_horizontal_chunks=len(occupied), width_blocks=bounds.size.x,
                                 depth_blocks=bounds.size.z, height_blocks=bounds.size.y,
                                 paths=dict(_local_paths(fabric)))
    return dict(words=words, banks=banks, physical_bytes=banks * words * 4, candidates=candidates,
                runtime_verified=False, scope="local tile at aligned X/Z with selectors, returns and decoder")


def _length_reserve(fabric):
    # Charge four ticks per block on BOTH directions of a complete bank
    # traversal. Include a full stack climb on each leg, the decoder column
    # and room for the row gate, storage and isolated return. This is a
    # deliberately conservative design reserve, not a measured bank delay.
    depth, width = fabric.bank.depth, fabric.bank.width
    stack = fabric.layer_pitch * (min(fabric.layers, fabric.bank_count) - 1)
    return 8 * (depth + width + stack + abs(fabric.decoder_x_offset) + 256)


def _delay_elements(placements):
    """Count delay devices including duplicate joins, never silently skip a state."""
    total = 0
    for item in placements:
        kind = item.block.name
        if kind == "minecraft:repeater":
            delay = int(dict(item.block.properties)["delay"])
            if not 1 <= delay <= 4:
                raise ValueError("invalid repeater in bank timing path")
            total += delay
        elif kind in ("minecraft:redstone_torch", "minecraft:redstone_wall_torch", "minecraft:comparator"):
            total += 1
        elif kind not in ("minecraft:stone", "minecraft:target", "minecraft:redstone_wire"):
            raise ValueError("unknown device in bank timing path: " + kind)
    return total


@lru_cache(maxsize=16)
def _bank_series(bank, decoder_x, *, column_decoder=False):
    """Bound the actual repeating topology of a 1,024-row production bank.

    The two alternating row layouts differ. Charge *both* complete rows,
    every bit tap and every local control gate in series, even though the
    paths fork. Full-length address, enable, branch, input and output buses
    are charged additionally. Each direction can cross only one layer
    tower. Short last banks and custom pitch fall back to the length bound.
    """
    from dataclasses import replace
    from .hardware.memory import StaggeredMemoryBankSpec, _bank_trunk
    from .hardware.memory_backbone import StackedMemoryTileSpec, _wire_z, iter_stacked_memory_tile
    from .hardware.binary_row_decoder import iter_binary_row_decoder
    from .model import Vec3

    origin = Vec3(0,0,0)
    if column_decoder:
        from .hardware.column_memory import ColumnTile, rail_ticks
        tile = ColumnTile(replace(bank,words=2),decoder_x_offset=decoder_x)
    else:
        tile = StackedMemoryTileSpec(replace(bank,words=2),banks=1,layer_pitch=12)
    local = _delay_elements(iter_stacked_memory_tile(origin,tile=tile))
    bits = (bank.words - 1).bit_length()
    decoder = _delay_elements(iter_binary_row_decoder(origin,tile,decoder_x=decoder_x,address_bits=bits))
    # The first pair uses few address inversions. Add a wall torch at
    # every mismatch tap of both rows and the branch head for all addresses.
    inversion = 3*bits
    staggered = isinstance(bank,StaggeredMemoryBankSpec)
    # Include the eight-block input stub and all terminal bridges. The
    # current address rails are refreshed every 12 or 15 blocks.
    stride = 15 if staggered else 12
    address = (bank.depth+8+stride-1)//stride
    branch = 0
    if staggered and bank.decoder_branches > 1:
        branch = (bank.depth//bank.decoder_branches + 15)//15
    # Layer zero already includes the gate, tower taps and terminal
    # diodes. The only parts whose lengths grow with depth are these
    # regular serial spines. Both data directions use the same pattern.
    data = _delay_elements(_bank_trunk(origin, bank, origin, "data"))
    enable = _delay_elements(_wire_z(0,3,-16,bank.depth,facing="south",
                                    component="enable",stride=14 if staggered else 10))
    if column_decoder:
        address,data,enable = rail_ticks(bank)
    return dict(both_rows_all_bits=local, decoder_pair=decoder, extra_inverters=inversion,
                address_spine=address, branch_spine=branch, write_data=data,
                read_return=data, read_enable=enable, write_commit=enable)


def bank_window(fabric):
    """Derive a conservative static bound only for the audited geometry."""
    from .hardware.memory import MemoryBankSpec, StaggeredMemoryBankSpec
    from .hardware.memory_backbone import StackedMemoryFabricSpec, decoder_offset

    old = _length_reserve(fabric)
    bank = fabric.bank
    from .hardware.column_memory import ColumnFabric
    column_decoder = type(fabric) is ColumnFabric
    if (type(fabric) not in (StackedMemoryFabricSpec,ColumnFabric) or not fabric.binary_rows
            or type(bank) not in (MemoryBankSpec,StaggeredMemoryBankSpec)
            or bank.words!=1024 or bank.word_bits!=32
            or (type(bank) is MemoryBankSpec and bank!=MemoryBankSpec())
            or fabric.total_bytes%bank.bytes or fabric.layer_pitch!=12
            # The packed tile offsets stagger cache and RAM decoders.
            # _bank_series emits both bridges at their actual lengths.
            or (not column_decoder and decoder_offset(bank)-fabric.decoder_x_offset not in (0,16,32,64))):
        return dict(method="length", reserve_ticks=old, length_ticks=old)
    stages = dict(_bank_series(bank,fabric.decoder_x_offset,column_decoder=column_decoder))
    climb = (min(fabric.layers,fabric.bank_count)-1)*fabric.layer_pitch//2
    stages.update(input_tower=climb,return_tower=climb)
    ticks = sum(stages.values())
    if ticks < _local_paths(fabric)["combined_reserve_ticks"] or ticks > old:
        raise ValueError("bank timing estimate disagrees with the serial path inventory")
    return dict(method="serial-elements", reserve_ticks=ticks, length_ticks=old, stages=stages)


def _bank_budget(fabric):
    return bank_window(fabric)["reserve_ticks"]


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
    if getattr(logic.shell,"local_banks",None) is not None:
        from .local_devices import local_offsets
        local = local_offsets(logic)
        if local.keys() & offsets.keys():
            raise ValueError("a memory wire has two shell connections")
        offsets.update(local)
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
        window = bank_window(fabric)
        budget = window["reserve_ticks"]
        paths_local = _local_paths(fabric)
        if paths_local["combined_reserve_ticks"] > budget:
            raise ValueError(f"{name} memory paths exceed the local timing reserve")
        margins = _phase_margins(group, period, budget)
        results[name] = dict(banks=fabric.bank_count, tile_groups=fabric.group_count,
                             device_contacts=len(paths[name]), paths=group, margins_ticks=margins,
                             ready_edge=dict(read=3, full_write=4, masked_write=6),
                             commit_edges=dict(full_write=[2, 3], masked_write=[4, 5]),
                             local_reserve_ticks=budget, local_paths=dict(paths_local), window=window,
                             period_ticks=period, runtime_verified=False,
                             phase_ok=min(margins.values()) >= 0)
    return results
