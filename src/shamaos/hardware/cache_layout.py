"""Clock reservations for complete, byte-addressed cache validation fixtures.

Only the cache partition selects this policy. It retains every mapped entity,
uses real additional clock-routing space and still requires the ordinary
physical conservation, collision and clock-matching checks. Complete native
cache execution and whole-system acceptance remain independent gates.
"""
from __future__ import annotations

from contextlib import contextmanager
from threading import RLock

from . import partition_placement
from .bounded_facade import place_with_egress
from .local_router import ClockCapacityError
from .partition_planner import audit_plan, build_plan


_RESERVATION_LOCK = RLock()


def cache_policy(graph):
    if graph.source["top"] != "shama_cache_adapter":
        return None
    pins = {(entity["port_name"], entity["port_index"]): entity["direction"]
            for entity in graph.entities if entity["kind"] == "port"}
    banks = [key for key in pins if key[0] == "bank_select"]
    guarded = any(entity.get("cell_type") == "WRITE_GUARD" for entity in graph.entities)
    # Keep the archived one-bank arrangements. The two-bank fixture must
    # have a real guarded driver and the full host byte address interface.
    if len(banks) == 2:
        if not guarded or ("req_addr",31) not in pins:
            return None
    elif len(banks) != 1:
        return None
    widths = {"clk": ("input", 1), "rst": ("input", 1), "req_valid": ("input", 1),
              "req_we": ("input", 1), "req_addr": ("input", 32), "req_wdata": ("input", 32),
              "req_wstrb": ("input", 4), "selected_word": ("input", 32),
              "req_ready": ("output", 1), "req_rdata": ("output", 32), "bank_select": ("output", len(banks)),
              "row_address": ("output", 10), "read_enable": ("output", 1),
              "write_commit": ("output", 1), "write_data": ("output", 32)}
    expected = {(name, bit): direction for name, (direction, width) in widths.items() for bit in range(width)}
    if pins != expected:
        count = "one" if len(banks) == 1 else "two"
        raise ValueError(f"compact cache policy requires the complete {count}-bank controller interface")
    if len(banks) == 2:
        # Domain identities depend on the real cut. Reserve the first
        # complete run, then extend only a domain the matcher identifies.
        return {"name": "two-bank-cache-front-io-guarded-v1",
                "ports_at_root": True, "front_io_row": True, "local_data_tracks": True,
                "native_cells_per_leaf": 64, "boundary_terminals_per_leaf": 128,
                "routing_terminals_per_domain": 256, "children_per_cluster": 4,
                "clock_padding_blocks": 160, "clock_domain_padding_blocks": {},
                "native_runtime_verified": False}
    # Each graph has its own measured reservation. The guarded graph needs
    # 176 blocks at domain 6: the 160-block baseline left a private clock
    # branch short of 36 redstone ticks. Keep the real matcher authoritative.
    return {"name": "one-bank-cache-front-io-guarded-v3" if guarded else "one-bank-cache-root-io-v1",
            "ports_at_root": True, "front_io_row": guarded, "local_data_tracks": guarded,
            "native_cells_per_leaf": 64, "boundary_terminals_per_leaf": 128,
            "routing_terminals_per_domain": 256, "children_per_cluster": 4,
            "clock_padding_blocks": 160 if guarded else 128,
            "clock_domain_padding_blocks": {6: 176} if guarded else {6: 160},
            "native_runtime_verified": False}


@contextmanager
def reserve_clock_space(clock_bits, baseline_blocks, domain_padding):
    """Move complete clock-bearing track groups before their geometry is checked.

    The serial bounded builder owns this scoped reservation. Other algorithms
    keep their original callbacks after success or failure. Every targeted
    domain must be encountered and must carry a real requested clock.
    """
    if (type(baseline_blocks) is not int or not 0 <= baseline_blocks <= 512 or baseline_blocks % 4
            or not isinstance(domain_padding, dict)):
        raise ValueError("clock reservation requires bounded exact multiples of four blocks")
    requested = dict(domain_padding)
    for identity, blocks in requested.items():
        if (type(identity) is not int or identity < 0 or type(blocks) is not int
                or not baseline_blocks <= blocks <= 4096 or blocks % 4):
            raise ValueError("targeted clock reservation requires exact bounded domain identities and padding")
    values = tuple(clock_bits)
    if any(type(bit) is not int for bit in values):
        raise ValueError("clock identities must be exact integer signal bits")
    clocks = frozenset(values)
    with _RESERVATION_LOCK:
        original = {name: getattr(partition_placement, name) for name in ("compact_tile", "plan_bounded_domains")}
        seen, applications = set(), {}

        def has_clock(tile):
            return any(net.bit in clocks for net in tile.physical.nets)

        def extend(tile, blocks):
            if tile.overrides or tile.clock_delays or tile._balanced_positions:
                raise ValueError("clock space must be reserved before repeater matching")
            tile.track_base_z -= blocks
            return tile

        def compact(*args, **kwargs):
            tile = original["compact_tile"](*args, **kwargs)
            return extend(tile, baseline_blocks) if baseline_blocks and has_clock(tile) else tile

        def domains(*args, **kwargs):
            tiles = original["plan_bounded_domains"](*args, **kwargs)
            selected = {}
            for tile in tiles:
                for identity, blocks in requested.items():
                    if tile.physical.top == f"domain-{identity}":
                        if not has_clock(tile):
                            raise ValueError(f"targeted domain {identity} contains no requested clock")
                        selected[identity] = blocks
            if any(has_clock(tile) for tile in tiles):
                blocks = max((baseline_blocks, *selected.values()))
                if blocks:
                    for tile in tiles:
                        extend(tile, blocks)
                names = tuple(tile.physical.top for tile in tiles)
                applications[names] = {"sibling_modules": list(names), "absolute_padding_blocks": blocks,
                                       "targeted_domains": sorted(selected)}
            seen.update(selected)
            return tiles

        try:
            partition_placement.compact_tile = compact
            partition_placement.plan_bounded_domains = domains
            yield applications
            if seen != set(requested):
                raise ValueError(f"complete placement did not encounter targeted clock domains: {sorted(set(requested) - seen)}")
        finally:
            for name, callback in original.items():
                setattr(partition_placement, name, callback)


def place_compact_cache(graph, *, surface_y=-61, maximum_y=285):
    policy = cache_policy(graph)
    if policy is None:
        raise ValueError("the measured compact-cache policy applies only to complete byte-addressed cache adapters")
    plan = build_plan(graph, cell_budget=policy["native_cells_per_leaf"],
        boundary_budget=policy["boundary_terminals_per_leaf"], domain_budget=policy["routing_terminals_per_domain"],
        arity=policy["children_per_cluster"], ports_at_root=True)
    audit_plan(graph, plan)
    clocks = {record["bit"] for record in plan["signals"] if record["clock_leaf_uses"]}
    domains = {record["id"]: record for record in plan["routing_domains"]}
    for identity in policy["clock_domain_padding_blocks"]:
        if identity not in domains or not any(segment["net"] in clocks for segment in domains[identity]["segments"]):
            raise ValueError("compact-cache clock reservation is not a real clock-bearing domain of this complete graph")
    padding = dict(policy["clock_domain_padding_blocks"])
    shortfalls, retries = {}, []
    while True:
        with reserve_clock_space(clocks, policy["clock_padding_blocks"], padding) as applications:
            placed = place_with_egress(graph, plan, surface_y=surface_y, maximum_y=maximum_y,
                                       balance_clocks=False, front_io_row=policy["front_io_row"],
                                       local_data_tracks=policy["local_data_tracks"])
        try:
            partition_placement.balance_partition_clocks(plan, placed)
            break
        except ClockCapacityError as error:
            # Equivalent native maps can cut into different real domains.
            # Keep the measured first attempt, then reserve additional actual
            # wire only for the clock-bearing domain the matcher identified.
            identity = next((identity for identity, domain in domains.items()
                if error.tile == f"domain-{identity}" and any(
                    segment["net"] == error.bit for segment in domain["segments"])), None)
            if identity is None or error.bit not in clocks or error.remaining_delay <= 0:
                raise
            key = (identity, error.bit, error.sink.name, error.sink.pin)
            previous = shortfalls.get(key)
            if previous is not None and error.remaining_delay >= previous:
                raise
            current = next((group["absolute_padding_blocks"] for group in applications.values()
                if error.tile in group["sibling_modules"]), None)
            if current is None:
                raise
            extra = 32 * max(1, (error.remaining_delay + 95) // 96)
            if current + extra > 4096:
                raise
            shortfalls[key] = error.remaining_delay
            padding[identity] = current + extra
            retries.append({"domain": identity, "clock_bit": error.bit,
                "sink": error.sink.name, "missing_delay_ticks": error.remaining_delay,
                "clock_padding_blocks": padding[identity]})
            # Rebuild through the complete literal/isolation/height gates.
            placed = None
    placed.packing["cache_layout_policy"] = dict(policy,
        clock_domain_padding_blocks=padding, clock_reservation_groups=list(applications.values()))
    if retries:
        placed.packing["cache_layout_policy"]["clock_capacity_retries"] = retries
    return plan, placed
