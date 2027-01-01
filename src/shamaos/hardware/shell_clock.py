"""Match real shell branches including the routes inside each bounded child."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .local_router import ClockCapacityError, LocalTile
from .logic import template_for
from .memory import repeater
from .route_timing import delay_reader, iter_net_delays
from ..model import Vec3
from ..worldio import validate_position


@dataclass(frozen=True)
class ClockLoad:
    ticks: int
    registers: int
    owner: str


def clock_loads(physical, partitions):
    """Bind child bit indices to actual exterior pins, never to a bus name alone."""
    loads = {}
    for name, child in partitions.items():
        if not hasattr(child, "input_clock_loads"):
            # The named clock island includes the raw counter and generates
            # the core clock. Match its input contact without counting its
            # internal generated domains as directly driven register loads.
            if getattr(child, "top", None) == "shama_clock_control":
                pin, = child.input_ports["clk"]
                if pin in loads:
                    raise ValueError("raw clock-control input overlaps another load")
                loads[pin] = ClockLoad(0, 0, f"{name}.clk[0]")
            continue
        ports = child.input_ports
        for (pin, index), (ticks, count) in child.input_clock_loads().items():
            if pin not in ports or not 0 <= index < len(ports[pin]) or count < 1 or ticks < 0:
                raise ValueError("invalid bounded clock input")
            point = ports[pin][index]
            if point in loads:
                raise ValueError("two clock loads alias the same shell contact")
            loads[point] = ClockLoad(ticks, count, f"{name}.{pin}[{index}]")
    for name, kind in physical.cell_types.items():
        cell = physical.cell_template(name)
        if cell.edge_triggered:
            offset = cell.pins["C"]
            point = physical.cell_origins[name].offset(offset.x, offset.y, offset.z)
            if point in loads:
                raise ValueError("a shell register aliases another clock load")
            loads[point] = ClockLoad(0, 1, name)
    return loads


def _move_track(tile, net, missing):
    # An additional block on a private branch contributes at least three
    # programmable ticks. Keep every data row and all unrelated clocks fixed.
    def span(other):
        xs = [tile.escapes[end.pos].branch_x for end in (other.source, *other.sinks)]
        return min(xs), max(xs)

    left, right = span(net)
    capacity = 3*tile.row_pitch
    track = tile.tracks[net.bit] - max(1, (missing + capacity-1) // capacity)
    blocked = set()
    for other in tile.physical.nets:
        if other.bit == net.bit or other.bit not in tile.tracks or tile.tracks[other.bit] > track:
            continue
        lo, hi = span(other)
        if left <= hi + 3 and lo <= right + 3:
            blocked.add(tile.tracks[other.bit])
    while track in blocked:
        track -= 1
    z = tile.track_base_z + tile.row_pitch * track
    validate_position(Vec3(left, tile.trunk_y, z))
    validate_position(Vec3(right, tile.trunk_y, z))
    if track < 0:
        tile.track_base_z = z
        tile.tracks = {key: value - track for key, value in tile.tracks.items()}
        track = 0
    tile.tracks[net.bit] = track


def _clock_domains(tile, loads):
    unbound = set(loads)
    domains = {}
    for net in tile.physical.nets:
        tails = {}
        for sink in net.sinks:
            if sink.pos in loads:
                if sink.pos not in unbound:
                    raise ValueError("clock contact driven more than once")
                unbound.remove(sink.pos)
                tails[sink.pos] = loads[sink.pos].ticks
        if tails:
            domains[net.bit] = (net, tails)
    if unbound:
        raise ValueError(f"{len(unbound)} unconnected clock contacts")
    return domains


def _pad_sink(tile, net, sink, extra):
    """Lengthen a single private path without changing its source or fanout."""
    if not extra:
        return
    trunk, _, capacity = tile._clock_endpoint(net, sink)
    if capacity < extra:
        raise ClockCapacityError(tile.physical.top, net.bit, sink, extra - capacity)
    _, path = tile._iter_endpoint_route(net, sink)
    for point, current, room in tile._clock_branch(sink, trunk, path):
        if not room:
            continue
        if point in tile.overrides:
            raise ValueError("ticket branch shares a programmed wire")
        add = min(extra, room)
        tile.overrides[point] = repeater("south", delay=current + add)
        tile._balanced_positions.setdefault(net.bit, set()).add(point)
        extra -= add
        if not extra:
            return
    raise ValueError("ticket branch capacity differs from physical positions")


def _one(routes, role):
    matches = list(routes)
    if len(matches) != 1:
        raise ValueError(f"expected a unique physical {role} wire")
    return matches[0]


def _step_paths(tile):
    """Identify the real issue, owner clock tap and returned ticket by pin."""
    nets = tile.physical.nets
    def macro(end, pin):
        return (end.name.removeprefix("macro:").lstrip("\\") == "u_clock_control[0]"
                and end.name.startswith("macro:") and end.pin == pin)
    core = _one((n for n in nets if macro(n.source, "core_clk")), "core clock")
    owner = _one((end for end in core.sinks if end.pin == "C" and
                  tile.physical.cell_types.get(end.name) == "DFF_CLOCK_RECEIPT"), "owner C")
    received = _one((n for n in nets if n.source.name == owner.name and n.source.pin == "Y"), "receipt Y")
    tag_c = _one(received.sinks, "ticket C")
    issue = _one((n for n in nets if macro(n.source, "step_issue_ticket")), "source ticket")
    tag_d = _one(issue.sinks, "ticket D")
    if (tag_d.name != tag_c.name or tag_c.pin != "C" or tag_d.pin != "D"
            or not template_for(tile.physical.cell_types[tag_c.name]).edge_triggered):
        raise ValueError("issued ticket is not sampled at the actual owner receipt")
    returned = _one((n for n in nets if n.source.name == tag_c.name and n.source.pin == "Q"), "ticket Q")
    if not any(macro(end, "step_delivered_ticket") for end in returned.sinks):
        raise ValueError("ticket Q is not connected to the STEP controller")
    return core, owner, received, tag_c, issue, tag_d, returned


def _step_delays(tile, paths):
    core, owner, received, _, issue, _, returned = paths
    read = delay_reader(tile)
    forward = _one((row for row in read(core) if row.sink == owner), "owner branch")
    clock = _one(read(received), "owner Y to tag C")
    data = _one(read(issue), "source D to tag D")
    back = _one(read(returned), "tag Q return")
    # The frozen STEP island exports the clock before it reaches issued.C,
    # and exports the ticket after issued.D. Reconstruct the relative phase
    # from the two measured equal-latency reference paths (see tests).
    # The receipt primitive contributes its own one-tick C -> Y repeater.
    c = forward.ticks + 1 + clock.ticks - 609
    d = data.ticks + 146
    return c, d, back.ticks


def _port_paths(part, label):
    if hasattr(part, "register_timing"):
        timing = part.register_timing()
    elif hasattr(part, "placed"):
        from .register_timing import analyze_register_timing
        timing = analyze_register_timing(part.plan, part.placed)
    else:
        timing = None
    return {(row["port"], row["index"]): row for row in (timing or {}).get(label, ())}


def _ack_links(tile, partitions):
    """Bind every payload bit to its own physical CPU and queue contacts."""
    if "u_input" not in partitions or "u_cpu" not in partitions:
        return ()
    cpu, queue = partitions["u_cpu"], partitions["u_input"]
    launch = _port_paths(cpu, "register_to_output")
    capture = _port_paths(queue, "input_to_register")
    sources, receivers = cpu.output_ports, queue.input_ports
    by_driver = {net.source.pos: net for net in tile.physical.nets}
    paths = []
    for pin, width in (("event_ack", 1), ("event_ack_data", 26)):
        if len(sources.get(pin, ())) != width or len(receivers.get(pin, ())) != width:
            raise ValueError("incomplete input acknowledgment bundle")
        for i in range(width):
            net = by_driver.get(sources[pin][i])
            if (net is None or len(net.sinks) != 1 or net.sinks[0].pos != receivers[pin][i]
                    or net.source.pin != pin or net.sinks[0].pin != pin):
                raise ValueError("input acknowledgment crosses an unrelated physical bit")
            a, b = launch.get((pin, i)), capture.get((pin, i))
            if not a or not b or any(row.get("clock") != {"port": "clk", "index": 0} for row in (a, b)):
                raise ValueError(f"unresolved register path for {pin}[{i}]")
            paths.append((net.bit, a["min_ticks"] + b["min_ticks"], a["max_ticks"] + b["max_ticks"]))
    return tuple(paths)


def _ack_arrivals(tile, paths, period=None):
    from ..native_input_lifecycle import GATES
    nets = {net.bit: net for net in tile.physical.nets}
    bounds = []
    read = delay_reader(tile)
    for bit, low, high in paths:
        wire, = read(nets[bit])
        bounds.append((wire.ticks+low, wire.ticks+high))
    if period is not None:
        # Same-clock ACK and payload have one complete register period.
        # A whole-period skew on ACK would acknowledge the next payload.
        first, last = min(lo for lo, _ in bounds), max(hi for _,hi in bounds)
        setup, hold = period-last-GATES["setup_rt"], first-GATES["hold_rt"]
        if min(setup, hold) < 0:
            raise ValueError("synchronous input acknowledgment fails setup or hold")
        return dict(payload_bits=len(bounds)-1, clock="core_clk", earliest_ticks=first,
                    latest_ticks=last, setup_margin_ticks=setup, hold_margin_ticks=hold, runtime_verified=False)
    # The legacy raw-clock capture requires a full epoch of advance notice.
    guard = GATES["period_rt"] + GATES["setup_rt"] + GATES["hold_rt"]
    latest = max(high for _, high in bounds[1:])
    return dict(payload_bits=len(bounds)-1, latest_payload_ticks=latest,
                earliest_ack_ticks=bounds[0][0], minimum_lead_ticks=guard,
                lead_ticks=bounds[0][0]-latest, runtime_verified=False)


def _match_ack(tile, paths, period=None):
    if not paths:
        return None
    net = next(net for net in tile.physical.nets if net.bit == paths[0][0])
    previous = None
    while True:
        report = _ack_arrivals(tile, paths, period)
        if period is not None:
            return report
        missing = report["minimum_lead_ticks"] - report["lead_ticks"]
        if missing <= 0:
            return report
        if previous is not None and missing >= previous:
            raise ValueError("failed to create physical input acknowledgment guard")
        try:
            _pad_sink(tile, net, net.sinks[0], missing)
            previous = missing
        except ClockCapacityError as failure:
            _move_track(tile, net, failure.remaining_delay)


def check_clock_arrivals(tile, loads, *, step=False):
    """Read back programmed routes and reject any remaining skew at real loads."""
    reports = []
    read = delay_reader(tile)
    for net, tails in _clock_domains(tile, loads).values():
        arrivals = {row.sink.pos: row.ticks + tails[row.sink.pos]
                    for row in read(net) if row.sink.pos in tails}
        if arrivals.keys() != tails.keys() or len(set(arrivals.values())) != 1:
            raise ValueError(f"unmatched clock arrivals on shell signal {net.bit}")
        reports.append(dict(bit=net.bit, source=net.source.name, pin=net.source.pin,
                            registers=sum(loads[point].registers for point in tails),
                            arrivals={loads[p].owner: t for p, t in arrivals.items()},
                            ticks=next(iter(arrivals.values()))))
    result = dict(domains=reports, registers=sum(d["registers"] for d in reports),
                  programmed_blocks=len(tile.overrides), runtime_verified=False)
    if step:
        c, d, back = _step_delays(tile, _step_paths(tile))
        if c != d or c < 0:
            raise ValueError("STEP ticket C and D transports differ")
        result["step"] = dict(source_to_tag_c_ticks=c, source_to_tag_d_ticks=d,
                              tag_q_return_wire_ticks=back, electrical_timing_verified=False)
    return result


def match_shell_clocks(original, loads, *, step=False, shared=False):
    """Program real repeater positions, growing only tracks that lack capacity."""
    if original.overrides or original.clock_delays or original._balanced_positions:
        raise ValueError("shell clock matching needs the original unprogrammed routes")
    if any(e.branch_direction != -1 for e in original.escapes.values()):
        # Only data contacts on an exclusive facing pair can point back
        # toward the front. No clock or STEP lead may change direction.
        from . import column_pairs
        from .external_router import ExternalNet
        nets = original.physical.nets
        wires = [ExternalNet(str(n.bit),n.source.pos,tuple(s.pos for s in n.sinks)) for n in nets]
        pairs = column_pairs.inventory(wires,original.escapes)
        column_pairs.check([original.track_z(n.bit) for n in nets],pairs)
        protected = set(_clock_domains(original,loads))
        if step:
            core, _, received, _, issue, _, returned = _step_paths(original)
            protected.update(n.bit for n in (core,received,issue,returned))
        for i, net in enumerate(nets):
            if (i not in pairs or net.bit in protected) and any(
                    original.escapes[e.pos].branch_direction != -1 for e in (net.source,*net.sinks)):
                raise ValueError("clock matching requires northbound branches")
    tile = replace(original, tracks=dict(original.tracks), overrides={}, clock_delays={},
                   _balanced_positions={})
    domains = _clock_domains(tile, loads)
    for net, tails in domains.values():
        previous = {}
        while True:
            try:
                tile.balance_net(net.bit, tails)
                break
            except ClockCapacityError as failure:
                missing = failure.remaining_delay
                if shared:
                    from .short_clock import match_short_branches
                    compact, missing = match_short_branches(tile, net, tails, missing)
                    if compact is not None:
                        tile = compact
                        break
                if failure.sink in previous and previous[failure.sink] <= failure.remaining_delay:
                    raise
                previous[failure.sink] = failure.remaining_delay
                _move_track(tile, net, missing)
    if step:
        paths = _step_paths(tile)
        _, _, received, tag_c, issue, tag_d, _ = paths
        while True:
            c, d, _ = _step_delays(tile, paths)
            net, sink = (received, tag_c) if c < d else (issue, tag_d)
            try:
                _pad_sink(tile, net, sink, abs(c-d))
                break
            except ClockCapacityError as failure:
                _move_track(tile, net, failure.remaining_delay)
        if received.bit in tile.clock_delays:
            row = _one(iter_net_delays(tile, received), "tag clock")
            tile.clock_delays[received.bit]["balanced_repeater_delay"] = row.ticks
    return tile, check_clock_arrivals(tile, loads, step=step)


@dataclass(frozen=True)
class ShellWiring:
    routes: object
    tile: LocalTile
    loads: dict
    timing: dict
    resources: dict
    ack_paths: tuple = ()
    acknowledgment: dict | None = None
    panel_lanes: tuple = ()
    panel_schedule: object | None = None
    panel_report: dict | None = None

    def iter_placements(self, component):
        # Check the exact settings again immediately before emitting wire.
        from .data_runs import validate
        validate(self)
        if check_clock_arrivals(self.tile, self.loads, step="step" in self.timing) != self.timing:
            raise ValueError("shell clock settings changed after matching")
        period = self.panel_schedule.queue if self.panel_schedule else None
        if self.ack_paths and _ack_arrivals(self.tile, self.ack_paths, period) != self.acknowledgment:
            raise ValueError("input acknowledgment timing changed after matching")
        if self.panel_lanes:
            from .panel_timing import check_panel
            if check_panel(self.tile, self.panel_lanes, self.panel_schedule) != self.panel_report:
                raise ValueError("panel transport changed after matching")
        actual = tuple(self.tile.track_z(n.bit) for n in self.tile.physical.nets)
        if (self.tile.row_pitch != self.routes.track_spacing or actual != self.routes.track_zs
                or self.tile.escapes != self.routes.escapes
                or {f"shell-bit-{bit}" for bit in self.tile.lower_bits} != self.routes.lowered):
            raise ValueError("shell routes changed after matching")
        pending = set(self.tile.overrides)
        for placement in replace(self.routes, component=component).iter_placements():
            state = self.tile.overrides.get(placement.pos)
            if state is not None:
                if placement.pos not in pending or placement.block.name not in (
                        "minecraft:redstone_wire", "minecraft:repeater"):
                    raise ValueError("clock programming overlaps another physical wire or support")
                pending.remove(placement.pos)
                placement = replace(placement, block=state)
            yield placement
        if pending:
            raise ValueError("missing shell repeater positions")


def wire_shell(physical, routing, partitions, *, maximum_y, compact_links=False, from_east=False,
               clock_first=False, column_center=None, column_pitch=3, height_buses=False, local_banks=None):
    """Use one shared layout for timing, resource accounting and physical emission."""
    from .external_router import ExternalNet
    from .fabric_routes import plan_fabric_routes
    nets = tuple(ExternalNet(f"shell-bit-{net.bit}", net.source.pos,
                             tuple(p.pos for p in net.sinks)) for net in physical.nets)
    shell_columns = compact_links and "u_shell_logic" in partitions and physical.narrow_registers
    clock_pins = ()
    approach = None
    if clock_first:
        from .shell_columns import processor_approach
        clock = partitions["u_clock_control"]
        clock_pins = tuple(p for bank in (clock.input_ports,clock.output_ports)
                           for pins in bank.values() for p in pins)
        approach = processor_approach(partitions,physical.origin,layered=height_buses,nets=nets)
    if local_banks is not None:
        if not shell_columns or approach is None or local_banks.keepout not in routing.obstacle_bounds:
            raise ValueError("local memory requires its full reserved chamber")
        from .column_pairs import contacts
        from .side_ports import SidePorts
        from .capture_matrix import CaptureMatrix
        faces = tuple(sorted((p.bounds for p in partitions.values()
                              if isinstance(p,SidePorts) or (type(p) is CaptureMatrix and p.turns)),
                             key=lambda box:box.min.x))
        approach = replace(approach,banks=local_banks,pairs=contacts(nets),side_faces=faces)
    routes = plan_fabric_routes(nets, branch_y=physical.routing_branch_y,
        trunk_y=physical.routing_trunk_y, track_spacing=4, minimum_y=physical.minimum_build_y, short_landings=True,
        maximum_y=maximum_y, access=routing.access, obstacles=routing.obstacles,
        endpoint_bounds=routing.endpoint_bounds, obstacle_bounds=routing.obstacle_bounds,
        register_bank=partitions.get("u_registers"), shell_columns=shell_columns,
        clock_pins=clock_pins, column_center=column_center, column_pitch=column_pitch,approach=approach)
    def program(plan):
        if physical.track_pitch == 3:
            from .compact_links import close_shell_tracks
            plan = close_shell_tracks(plan, routing, from_east=from_east)
        return _program_shell(physical, partitions, plan)

    if compact_links:
        from .compact_links import shorter_links
        candidate = shorter_links(routes, routing, maximum_y=maximum_y,
                                  fixed_prefixes=shell_columns or "u_registers" in partitions)
        if candidate is not routes:
            try:
                return program(candidate)
            except ValueError:
                # A shorter branch may lack room for the delay repeaters.
                # Retry the original unprogrammed geometry on the same pins.
                pass
    return program(routes)


def _check_step_source(controller):
    from .clock_control import (TEMPLATE, TEMPLATE_SHA, FOLDED_SHA, FOLDED_TEMPLATE,
                                COMPACT_SHA, check_step_corridors, check_compact_step)

    from .plate_clock import plate_digest, PlateClock
    if type(controller) is PlateClock:
        # Auditing the shelves reconstructs all 148 transfer times from
        # emitted conductors, including both physical STEP offsets.
        controller.audit()
        report = controller.manifest()
        if (report["layout_sha256"] != plate_digest(controller.raw_period_ticks) or
                report["step_receipt"] != dict(issued_clock_offset=609,issue_data_offset=146)):
            raise ValueError("changed STEP phase on the binary clock")
        return
    layout = controller.manifest()["layout_sha256"]
    if getattr(controller, "raised_clock", False):
        from .clock import PROFILE_56
        from .clock_control import RAISED_SHA,RETURN_TEMPLATE
        from .clock_raised import check_raised_step
        if (not controller.folded or not controller.compact_clock or controller.narrow_clock
                or not controller.tall_clock or not controller.return_clock
                or controller.raw_period_ticks!=PROFILE_56 or layout!=RAISED_SHA):
            raise ValueError("STEP phase requires the pinned raised controller")
        layout = check_raised_step(RETURN_TEMPLATE.read_bytes(),controller.layout)
    elif getattr(controller, "return_clock", False):
        from .clock import PROFILE_56, PROFILE_58
        from .clock_control import RETURN_SHA, TALL_TEMPLATE
        from .clock_return import check_return_step
        if (not controller.folded or not controller.compact_clock or controller.narrow_clock
                or not controller.tall_clock or controller.raw_period_ticks not in (PROFILE_58,PROFILE_56) or layout!=RETURN_SHA):
            raise ValueError("STEP phase requires the pinned return controller")
        layout = check_return_step(TALL_TEMPLATE.read_bytes(),controller.layout)
    elif getattr(controller, "tall_clock", False):
        from .clock_control import TALL_SHA, COMPACT_TEMPLATE
        from .clock_height import check_tall_step
        if not controller.folded or not controller.compact_clock or controller.narrow_clock or layout!=TALL_SHA:
            raise ValueError("STEP phase requires the pinned tall controller")
        layout = check_tall_step(COMPACT_TEMPLATE.read_bytes(),controller.layout)
    elif getattr(controller, "compact_clock", False):
        if not getattr(controller, "folded", False) or layout != COMPACT_SHA:
            raise ValueError("STEP phase requires the pinned compact controller")
        layout = check_compact_step(FOLDED_TEMPLATE.read_bytes(),controller.layout)
    elif getattr(controller, "folded", False):
        if layout != FOLDED_SHA:
            raise ValueError("STEP phase requires the pinned folded controller")
        layout = check_step_corridors(TEMPLATE.read_bytes(), controller.layout)
    if (TEMPLATE_SHA != "900b82062f7d9675fd7f42891372c386205007c3289f258a610a7bbef7831149"
            or layout != TEMPLATE_SHA):
        raise ValueError("STEP phase requires the source-bound clock island")


def _program_shell(physical, partitions, routes):
    from .fabric_routes import _bounds
    base = min(routes.track_zs, default=0)
    pitch = routes.track_spacing
    if (pitch not in (3,4) or pitch != physical.track_pitch or
            any((z-base) % pitch for z in routes.track_zs)):
        raise ValueError("shell tracks disagree with the physical routing grid")
    indices = {n.bit: (z - base)//pitch for n, z in zip(physical.nets, routes.track_zs, strict=True)}
    if len(indices) != len(routes.nets):
        raise ValueError("duplicate shell bit")
    from .register_leads import RegisterEscape, RegisterShellTile
    cls = RegisterShellTile if any(isinstance(e, RegisterEscape) for e in routes.escapes.values()) else LocalTile
    original = cls(physical, dict(routes.escapes), indices, base, routes.branch_y, routes.trunk_y)
    loads = clock_loads(physical, partitions)
    step = physical.top == "shama_soc" and "u_clock_control" in partitions
    if step:
        _check_step_source(partitions["u_clock_control"])
    tile, timing = match_shell_clocks(original, loads, step=step, shared=physical.track_pitch == 3)
    lanes, schedule, panel = (), None, None
    if "u_panel_pulse" in partitions:
        from .panel_timing import match_panel
        lanes, schedule, panel = match_panel(tile, partitions)
    paths = _ack_links(tile, partitions)
    ack = _match_ack(tile, paths, schedule.queue if schedule else None)
    timing["programmed_blocks"] = len(tile.overrides)
    tracks = tuple(tile.track_z(n.bit) for n in physical.nets)
    routes = replace(routes, track_zs=tracks, bounds=_bounds(routes.escapes, tracks,
                                                            routes.branch_y, routes.trunk_y))
    report = _routed_resources(tile, routes)
    return ShellWiring(routes, tile, loads, timing, report, paths, ack, lanes, schedule, panel)


def _routed_resources(tile, routes):
    report = routes.report()
    read = delay_reader(tile)
    # The geometric route count is unchanged by a repeater overlay. Report
    # the actual slowest wire including any extra programmed delay.
    for net in tile.physical.nets:
        if not tile._balanced_positions.get(net.bit):
            continue
        for row in read(net):
            if row.ticks > report["maximum_single_net_repeater_ticks"]:
                report["maximum_single_net_repeater_ticks"] = row.ticks
                report["maximum_single_net_delay_lower_bound_redstone_ticks"] = row.ticks
                report["delay_lower_bound_net"] = f"shell-bit-{net.bit}"
    return report


def fixed_wires(wiring):
    """Identify the actual clock, STEP, reset, input transport and matched buses."""
    tile = wiring.tile
    fixed_bits = set(tile.clock_delays) | set(tile._balanced_positions)
    fixed_bits.update(row["bit"] for row in wiring.timing["domains"])
    fixed_bits.update(bit for bit, _, _ in wiring.ack_paths)
    special = ("u_clock_control", "u_input_capture", "u_panel_pulse", "u_panel_sample")
    fixed = set()
    for i, net in enumerate(tile.physical.nets):
        if net.bit in fixed_bits or any(
                end.pin in ("clk", "rst", "reset_button", "shutdown_ready", "power_switch", "step_button", "turbo_switch", "fast_tap", "phase_tap")
                or end.name.removeprefix("macro:").lstrip("\\").split("[")[0] in special
                or tile.physical.cell_types.get(end.name) == "DFF_CLOCK_RECEIPT"
                for end in (net.source, *net.sinks)):
            fixed.add(i)
    return fixed


def shorten_data_trunks(wiring, routing, *, maximum_y, bundle=False):
    """Leave the actual clock, STEP, reset, input transport and matched buses fixed."""
    from .cross_row import interior_routes
    from .panel_timing import check_panel
    from .route_timing import delay_reader

    if wiring.routes.lowered:
        return wiring
    fixed = fixed_wires(wiring)
    tile = wiring.tile
    before = delay_reader(tile)
    # A shorter geometric path can still acquire a slower repeater
    # pattern. Freeze those nets and try the other corridors once more.
    for _ in range(2):
        routes = interior_routes(wiring.routes, routing, fixed, maximum_y=maximum_y, bundle=bundle)
        if routes is wiring.routes:
            return wiring
        tracks = {n.bit: (z-tile.track_base_z)//tile.row_pitch
                  for n,z in zip(tile.physical.nets,routes.track_zs,strict=True)}
        trial = replace(tile, tracks=tracks, escapes=routes.escapes)
        after = delay_reader(trial)
        changed, slower = 0, set()
        for i,net in enumerate(tile.physical.nets):
            if tracks[net.bit] == tile.tracks[net.bit]:
                continue
            changed += 1
            for old, new in zip(before(net), after(net), strict=True):
                if (old.source, old.sink) != (new.source, new.sink):
                    raise ValueError("direct route changed a signal endpoint")
                if new.ticks > old.ticks:
                    slower.add(i)
        if not slower:
            break
        fixed.update(slower)
    else:
        return wiring
    if check_clock_arrivals(trial, wiring.loads, step="step" in wiring.timing) != wiring.timing:
        return wiring
    period = wiring.panel_schedule.queue if wiring.panel_schedule else None
    if wiring.ack_paths and _ack_arrivals(trial, wiring.ack_paths, period) != wiring.acknowledgment:
        return wiring
    if wiring.panel_lanes and check_panel(trial, wiring.panel_lanes, wiring.panel_schedule) != wiring.panel_report:
        return wiring
    report = _routed_resources(trial, routes)
    if report["emitted_route_placements"] >= wiring.resources["emitted_route_placements"]:
        return wiring
    report["interior_trunks"] = changed
    if bundle:
        report["bundled_rows"] = True
    return replace(wiring, routes=routes, tile=trial, resources=report)
