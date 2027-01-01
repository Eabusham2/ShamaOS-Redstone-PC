"""Optional ordering of already placed components before mapped shell routing.

The score sums the X spans of actual inter-component nets. Stair escapes,
repeaters, routing detours and timing require separate verification.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Mapping

from .model import Box, Vec3
from .placement_footprint import ChunkFootprint, component_projections
from .synthesis import PhysicalNetlist


@dataclass(frozen=True)
class ShellPlacement:
    partitions: dict
    shell_origin: Vec3
    order: tuple[str | None, ...]  # East to west. None denotes the native shell.
    baseline_span: int
    span: int

    @property
    def improved(self):
        return self.span < self.baseline_span


def _connections(provisional, names, right, widths, ports):
    """Reduce each physical bit to the two extreme pins on each owner."""
    indices = {name: i for i, name in enumerate(names)}
    pins = {}
    for name, vectors in ports.items():
        for source, buses in zip((False, True), vectors, strict=True):
            for pin, points in buses.items():
                for index, point in enumerate(points):
                    if point in pins:
                        raise ValueError("shell partition contacts overlap")
                    pins[point] = name, f"{name}[{index}]", pin, source
    nets = []
    for net in provisional.nets:
        extremes = {}
        for end in (net.source, *net.sinks):
            if end.name.startswith("macro:"):
                record = pins.get(end.pos)
                alias = end.name.removeprefix("macro:").lstrip("\\")
                if record is None or record[1:] != (alias, end.pin, end.is_source):
                    raise ValueError("provisional shell differs from the complete partition port vectors")
                i = indices[record[0]]
                distance = right[i] - end.pos.x
            else:
                i = indices[None]
                distance = widths[i] - (end.pos.x - provisional.origin.x)
            if not 0 <= distance <= widths[i]:
                raise ValueError("shell terminal lies outside its owner")
            lo, hi = extremes.get(i, (distance, distance))
            extremes[i] = min(lo, distance), max(hi, distance)
        if len(extremes) > 1:
            nets.append(tuple((i, lo, hi) for i, (lo, hi) in extremes.items()))
    return nets


def _span(nets, right):
    return sum(max(right[i] - lo for i, lo, _ in net) - min(right[i] - hi for i, _, hi in net)
               for net in nets)


def _minimum_order(nets, widths, gap):
    """Exact variable-width row ordering, one state per subset of owners."""
    # Only the first and last owner of a net determine its span. Nets
    # touching the same set of owners can share these terminal sums.
    groups = [{} for _ in widths]
    for net in nets:
        mask = sum(1 << i for i, _, _ in net)
        for i, lo, hi in net:
            others = mask ^ (1 << i)
            count, first, last = groups[i].get(others, (0, 0, 0))
            groups[i][others] = count + 1, first + lo, last + hi

    best = [None] * (1 << len(widths))
    best[0] = (0, ())
    for prefix in range(len(best) - 1):
        score, order = best[prefix]
        # Distance west from the fixed right edge depends only on membership.
        offset = sum(widths[i] + gap for i in order)
        for i, incident in enumerate(groups):
            if prefix & (1 << i):
                continue
            value = score
            for others, (count, first, last) in incident.items():
                seen = prefix & others
                if not seen:
                    value -= count * offset + first
                elif seen == others:
                    value += count * offset + last
            next_set = prefix | (1 << i)
            trial = value, order + (i,)
            if best[next_set] is None or trial < best[next_set]:
                best[next_set] = trial
    return best[-1]


def _owner_order(names, widths, nets, gap):
    """Order private memories with their owners while retaining every endpoint.

    Distances are measured west from the east edge of each group. Distinct
    bits in one group still contribute their full span. Only groups that
    communicate through the shell need a subset state.
    """
    if len(names) <= 16:
        return _minimum_order(nets, widths, gap)
    from .system_build import PRIVATE_BANKS
    groups = {name: owner for owner, blocks in PRIVATE_BANKS.items()
              if owner in names for name in blocks}
    if "u_cpu" in names:
        groups["u_registers"] = "u_cpu"
    for helper in ("u_panel_sample", "u_panel_pulse", "u_input_capture"):
        if "u_input" in names:
            groups[helper] = "u_input"
    runs = {}
    for i, name in enumerate(names):
        runs.setdefault(groups.get(name, name), []).append(i)
    if len(runs) > 16:
        return None
    lengths, members = [], {}
    for gi, group in enumerate(runs.values()):
        distance = 0
        for i in group:
            members[i] = (gi, distance)
            distance += widths[i] + gap
        lengths.append(distance-gap)
    external, internal = [], 0
    for net in nets:
        clipped = {}
        for i, lo, hi in net:
            group, start = members[i]
            a, b = start + lo, start + hi
            first, last = clipped.get(group, (a, b))
            clipped[group] = min(first, a), max(last, b)
        if len(clipped) == 1:
            first, last = next(iter(clipped.values()))
            internal += last - first
        else:
            external.append(tuple((i, a, b) for i, (a, b) in clipped.items()))
    score, order = _minimum_order(external, lengths, gap)
    grouped = tuple(runs.values())
    return score + internal, tuple(j for i in order for j in grouped[i])


def _translate(part, ports, dx):
    if not dx:
        return part
    moved = part.translated(Vec3(dx, 0, 0))
    box = part.bounds
    if (type(moved) is not type(part) or moved.top != part.top
            or moved.bounds != Box(box.min.offset(dx), box.max.offset(dx))
            or moved.surface_y != part.surface_y or moved.maximum_y != part.maximum_y):
        raise ValueError("shell translation changed a component or its envelope")
    for before, after in zip(ports, (moved.input_ports, moved.output_ports), strict=True):
        if {name: tuple(p.offset(dx) for p in pins) for name, pins in before.items()} != after:
            raise ValueError("shell translation changed the partition port vectors")
    return moved


def plan_shell_placement(partitions: Mapping, *, provisional: PhysicalNetlist,
                         shell_origin: Vec3, component_gap: int = 128) -> ShellPlacement:
    """Try a shorter row using the fixed layout and its provisional shell.

    The provisional netlist already binds the fixed partition pins. Its
    native gates and top ports are relative to provisional.origin. Translate
    only the winning components, preserving all Y/Z coordinates and access
    faces. The caller must bind and audit the returned layout before routing.
    """
    if type(component_gap) is not int or component_gap < 16:
        raise ValueError("shell component gap must be an integer of at least 16 blocks")
    parts = dict(partitions)
    if not parts or any(not isinstance(name, str) or not name or name.startswith("\\") for name in parts):
        raise ValueError("canonical complete shell partition names are required")
    surfaces = {part.surface_y for part in parts.values()}
    if len(surfaces) != 1 or not -64 <= next(iter(surfaces)) < shell_origin.y <= 319:
        raise ValueError("the shell must share one protected grass surface")
    edges = {}
    for name, part in parts.items():
        box = part.bounds
        if (box.max.z != shell_origin.z
                or not part.surface_y < box.min.y <= box.max.y <= part.maximum_y <= 319):
            raise ValueError("shell components must share a front and remain above grass")
        edges[name] = box.min.x, box.max.x
    # The native shell moves as one interval, including its exterior strip.
    native_max = max(provisional.manifest()["max_x"], max(
        (p.x for vector in provisional.input_ports.values() for p in vector), default=provisional.origin.x))
    edges[None] = shell_origin.x, shell_origin.x + native_max - provisional.origin.x
    names = tuple(sorted(edges, key=lambda name: -edges[name][1]))
    if any(edges[a][0] - edges[b][1] < component_gap for a, b in zip(names, names[1:])):
        raise ValueError("fixed shell layout violates component separation")
    right = [edges[name][1] for name in names]
    widths = [edges[name][1] - edges[name][0] for name in names]
    ports = {name: (part.input_ports, part.output_ports) for name, part in parts.items()}
    nets = _connections(provisional, names, right, widths, ports)
    original = _span(nets, right)
    baseline = ShellPlacement(parts, shell_origin, names, original, original)
    if not original:
        return baseline
    choice = _owner_order(names, widths, nets, component_gap)
    if choice is None:
        return baseline
    score, order = choice
    if score >= original:
        return baseline
    targets = [0] * len(names)
    cursor = right[0]
    for i in order:
        targets[i] = cursor
        cursor -= widths[i] + component_gap
    if _span(nets, targets) != score:
        raise ValueError("shell ordering disagrees with the terminal span replay")
    offsets = {name: targets[i] - right[i] for i, name in enumerate(names)}
    moved = {name: _translate(part, ports[name], offsets[name]) for name, part in parts.items()}
    return ShellPlacement(moved, shell_origin.offset(offsets[None]),
                          tuple(names[i] for i in order), original, score)


def _tiers(names, parts, edge, direction, minimum_y, roof, *, stagger_banks=False):
    """Minimize the row length over legal adjacent stacks on one side of the shell."""
    # Each solution includes the current occupied edge. Rounding to an existing
    # X chunk phase is monotone, so a shorter prefix always dominates.
    best = [(direction * edge, [])] + [None] * len(names)
    from .hardware.stack_bank import StackBank
    for start, _ in enumerate(names):
        used, prefix = best[start]
        height = minimum_y
        group = []
        end = used
        first_bank = None
        last_position = None
        for i in range(start, len(names)):
            name = names[i]
            part = parts[name]
            # The clock controller's counter has side-facing and recessed
            # pins. It needs its own clear column, even when it is short.
            if group and part.top == "shama_clock_control":
                break
            box = part.bounds
            near = box.min.x if direction > 0 else -box.max.x
            # Leave four clear blocks. Preserve each component's chunk phase
            # so both layout projections can use its one exact inventory.
            required = used+5
            floor = height
            if stagger_banks and type(part) is StackBank:
                if first_bank is None:
                    first_bank = len(group)
                    bank_floor = height
                else:
                    # Each plane needs 12 blocks for the storage and four
                    # for separation. Step the next decoder east so the
                    # lower one can pass its neighbor's storage on the west.
                    required = last_position+16
                    if direction>0:
                        floor = bank_floor + 16*(len(group)-first_bank)
                    else:
                        floor = bank_floor
                        for j in range(first_bank,len(group)):
                            item,offset = group[j]
                            group[j] = item,offset.offset(dy=16)
                high = bank_floor + 16*(len(group)-first_bank) + box.size.y
            else:
                first_bank = None
                high = height + box.size.y
            if high-1 > min(roof,part.maximum_y):
                break
            dx = ((required - near + 15) // 16) * 16
            last_position = near+dx
            end = max(end, near + dx + box.size.x - 1)
            group.append((name, Vec3(direction * dx, floor - box.min.y, 0)))
            height = high+2
            if best[i+1] is None or end < best[i+1][0]:
                best[i+1] = end, prefix + group
            if part.top == "shama_clock_control":
                break
    return best[-1][1]


def layer_components(parts, *, shell_origin, native_width, minimum_y, roof, stagger_banks=False):
    """Stack complete components while keeping their south faces accessible."""
    left, right = shell_origin.x, shell_origin.x + native_width
    west, east = [], []
    for name, part in parts.items():
        if (part.bounds.min.y != minimum_y or part.bounds.max.y > min(part.maximum_y, roof)
                or part.bounds.max.z != shell_origin.z):
            raise ValueError("components must start on a common grounded row")
        if part.bounds.max.x < left:
            west.append(name)
        elif part.bounds.min.x > right:
            east.append(name)
        else:
            raise ValueError("component overlaps native shell")
    west.sort(key=lambda n: -parts[n].bounds.max.x)
    east.sort(key=lambda n: parts[n].bounds.min.x)
    shifts = dict(_tiers(west, parts, left, -1, minimum_y, roof,stagger_banks=stagger_banks) +
                  _tiers(east, parts, right, 1, minimum_y, roof,stagger_banks=stagger_banks))
    if all(delta == Vec3(0, 0, 0) for delta in shifts.values()):
        return None
    result = {}
    for name, part in parts.items():
        delta = shifts[name]
        moved = part.translated(delta) if delta != Vec3(0, 0, 0) else part
        if (moved.bounds != Box(part.bounds.min.offset(delta.x, delta.y),
                                 part.bounds.max.offset(delta.x, delta.y))
                or moved.surface_y != part.surface_y or moved.top != part.top):
            raise ValueError("stacking changed a component's physical envelope")
        for before, after in ((part.input_ports, moved.input_ports), (part.output_ports, moved.output_ports)):
            if {k: tuple(p.offset(delta.x, delta.y) for p in v) for k, v in before.items()} != after:
                raise ValueError("stacking moved a bus independently of its component")
        result[name] = moved
    return result


def compare_layouts(baseline, *alternatives, previous_count=None, qualify=None, cross_rows=False,
                    refine_wiring=None, moved_layouts=(), layered=False):
    """Compare actual occupied XZ columns and routed operations after clock matching."""
    circuits = (baseline,*alternatives)
    if moved_layouts and (qualify is None or refine_wiring is None):
        raise ValueError("a moved layout needs wire comparison and timing validation")
    if len(circuits) == 1 and not moved_layouts and qualify is not None:
        transport = getattr(baseline.shell.wiring, "panel_report", None)
        schedule = getattr(baseline.shell.wiring, "panel_schedule", None)
        if transport and schedule and transport.get("feedback_minimum_ticks",0)>schedule.capture:
            from .clock_profile import MailboxWindow
            raise MailboxWindow(transport["feedback_minimum_ticks"])

    # Read each component archive once, including the sub-chunk phases
    # of any rigid moves that will be checked against the routed winner.
    variants = [dict(logic.partitions) for logic in (*circuits,*moved_layouts)]
    projected = [ChunkFootprint() for _ in variants]
    if any(parts.keys() != variants[0].keys() for parts in variants):
        raise ValueError("layout comparison lost a complete component")
    for name, _ in baseline.partitions:
        masks = component_projections([parts[name] for parts in variants])
        for union, (mask, dx, dz) in zip(projected, masks, strict=True):
            union.merge(mask, dx=dx, dz=dz)
    moved_masks = projected[len(circuits):]
    del projected[len(circuits):]
    measures = []
    def score(footprint, logic):
        wiring = logic.shell.wiring
        if cross_rows or refine_wiring is not None:
            # Reuse the expensive component projection for the final wire
            # trial. Each route must be counted against the bare bodies.
            bare = footprint
            footprint = ChunkFootprint()
            footprint.regions.update(bare.regions)
        footprint.add_tile(wiring.tile)
        report = footprint.report()
        measures.append(dict(layout=logic.shell.source.get("layout"), chunks=report["occupied_horizontal_chunks"],
                             width=report["chunk_width"], depth=report["chunk_depth"],
                             wire_chunks=wiring.resources["exact_chunk_count"],
                             track_pitch=wiring.routes.track_spacing,
                             branch_y=wiring.tile.branch_y, trunk_y=wiring.tile.trunk_y,
                             gate_y=logic.shell.physical.origin.y,
                             maximum_wire_ticks=wiring.resources["maximum_single_net_repeater_ticks"],
                             wire_placements=wiring.resources["emitted_route_placements"]))
        return (report["occupied_horizontal_chunks"], wiring.resources["emitted_route_placements"],
                report["chunk_width"] * report["chunk_depth"])
    scores = [score(fp,logic) for fp,logic in zip(projected,circuits,strict=True)]
    limit = previous_count or len(circuits)
    _, original = min((value,i) for i,value in enumerate(scores[:limit]) if value[1] <= scores[0][1])
    # First try only improvements over the prior winner. Run the full
    # signal timing pass in preference order and stop at the first pass.
    allowed = [i for i in range(limit,len(scores))
               if all(x <= y for x,y in zip(scores[i], scores[original], strict=True))]
    priority = sorted([original, *allowed], key=scores.__getitem__)
    # If even the previous winner fails timing, a larger working circuit
    # is preferable to a small one that cannot transfer data.
    priority.extend(sorted(set(range(len(scores))) - set(priority), key=scores.__getitem__))
    def periods(i):
        row = measures[i]
        if "timing_rejection" in row:
            return None
        if "checked_handoffs" not in row:
            try:
                domains = qualify(circuits[i])
            except ValueError as exc:
                row["timing_rejection"] = str(exc)[:400]
                return None
            row["checked_handoffs"] = [
                {k:d[k] for k in ("clock_bit","period_ticks","setup_ok","minimum_period_ticks","minimum_hold_margin_ticks")}
                for d in domains]
        required = {}
        for d in row["checked_handoffs"]:
            bit = d["clock_bit"]
            if d["minimum_hold_margin_ticks"] < 0:
                row["timing_rejection"] = f"insufficient hold margin on clock {bit}"
                return None
            required[bit] = max(d["minimum_period_ticks"], required.get(bit,0))
        return required

    for selected in priority:
        if qualify is None:
            break
        trial = periods(selected)
        if trial is None:
            continue
        # A shorter total wire length can still lengthen the critical
        # path. Preserve the fastest sustainable rate of every clock.
        reference = periods(original)
        if reference is not None and selected != original:
            if trial.keys() != reference.keys() or any(trial[b] > reference[b] for b in trial):
                measures[selected]["timing_rejection"] = "changed domain or longer critical register path"
                continue
        break
    else:
        from .hardware.partition_placement import PlacementError
        reasons = [(m["layout"],m["timing_rejection"]) for m in measures]
        raise PlacementError(f"no connected layout meets the interface timing: {reasons}")
    base_index = selected
    if cross_rows and qualify is not None:
        from .hardware.shell_clock import shorten_data_trunks
        from .hardware.short_clock import reclaim_clock_rows
        bare = projected[selected]
        for operation in ("interior", "clock"):
            logic = circuits[selected]
            shell = logic.shell
            if operation == "interior":
                wiring = shorten_data_trunks(shell.wiring, shell.routing, maximum_y=shell.maximum_y)
            else:
                wiring = reclaim_clock_rows(shell.wiring, shell.routing)
            if wiring is shell.wiring:
                continue
            source = dict(shell.source, layout=shell.source["layout"]+"-"+operation)
            candidate = replace(logic, shell=replace(shell, source=source, wiring=wiring))
            trial_index = len(circuits)
            circuits = (*circuits, candidate)
            values = score(bare, candidate)
            scores.append(values)
            for key in ("interior_trunks", "shortened_clock_trunks"):
                if key in wiring.resources:
                    measures[-1][key] = wiring.resources[key]
            if all(x <= y for x,y in zip(values, scores[selected], strict=True)):
                reference = periods(selected)
                trial = periods(trial_index)
                if trial is not None and reference is not None:
                    if trial.keys() == reference.keys() and all(trial[b] <= reference[b] for b in trial):
                        selected = trial_index
                    else:
                        measures[-1]["timing_rejection"] = "changed domain or longer critical register path"
    if refine_wiring is not None and qualify is not None:
        # The incumbent already includes any accepted clock and data moves.
        # Arm each alternative independently, including clock matching, then
        # compare the wire union as well as the union with all the bodies.
        reference = selected
        winning_mask = projected[base_index]
        def cost(index):
            row = measures[index]
            return (row["wire_chunks"], row["wire_placements"], row["chunks"],
                    row["width"] * row["depth"])
        def rank(index):
            # Compare proportional gains in wiring footprint, physical
            # length and overall area. No dimension of cost may regress
            # against the previously timed, fully routed reference.
            wires, steps, occupied, area = cost(index)
            return max(1,wires)*max(1,steps)*area, occupied, wires, steps, area

        def consider(logic, bare, *, incumbent=None):
            nonlocal circuits, selected, winning_mask
            j = len(circuits)
            circuits = (*circuits, logic)
            scores.append(score(bare, logic))
            for key in ("interior_trunks", "bundled_rows", "shortened_clock_trunks","lower_data_trunks"):
                if key in logic.shell.wiring.resources:
                    measures[j][key] = logic.shell.wiring.resources[key]
            if incumbent is not None and any(measures[j][k]>measures[incumbent][k]
                    for k in ("chunks","width","depth","wire_chunks","wire_placements","maximum_wire_ticks")):
                return
            if (rank(j) >= rank(selected) or
                    any(a > b for a,b in zip(cost(j), cost(reference), strict=True))):
                return
            trial, limits = periods(j), periods(reference if incumbent is None else incumbent)
            if trial is None or limits is None:
                return
            if trial.keys() != limits.keys() or any(trial[b] > limits[b] for b in trial):
                measures[j]["timing_rejection"] = "changed domain or longer critical register path"
                return
            selected = j
            winning_mask = bare

        def refinements():
            for trial in refine_wiring(circuits[base_index]):
                parts = dict(trial.partitions)
                if parts.keys() != variants[base_index].keys():
                    raise ValueError("in-place wiring lost a component")
                for name,p in parts.items():
                    old = variants[base_index][name]
                    if p is old:
                        continue
                    if (type(p) is not type(old) or p.top != old.top or p.bounds.size != old.bounds.size
                            or (p.bounds.min.x,p.bounds.min.z) != (old.bounds.min.x,old.bounds.min.z)
                            or getattr(old,"_proof",None) is not getattr(p,"_proof",None)):
                        raise ValueError("tier change needs a new horizontal projection")
                yield trial, projected[base_index]
            yield from zip(moved_layouts, moved_masks, strict=True)

        for trial, bare in refinements():
            consider(trial, bare)
            if cross_rows:
                shell = trial.shell
                options = []
                for phase in ("interior","bundled"):
                    wiring = shorten_data_trunks(shell.wiring, shell.routing, maximum_y=shell.maximum_y,
                                                 bundle=phase == "bundled")
                    if wiring is shell.wiring:
                        continue
                    source = dict(shell.source, layout=shell.source["layout"]+"-"+phase)
                    moved = replace(trial, shell=replace(shell, source=source, wiring=wiring))
                    consider(moved, bare)
                    options.append(moved)
                for moved in options or [trial]:
                    shell = moved.shell
                    wiring = reclaim_clock_rows(shell.wiring, shell.routing)
                    if wiring is not shell.wiring:
                        source = dict(shell.source, layout=shell.source["layout"]+"-clock")
                        consider(replace(moved, shell=replace(shell, source=source, wiring=wiring)), bare)
        if layered and cross_rows:
            from .hardware.layered_trunks import stack_data_trunks
            from .hardware.shell_reflow import retune_shell
            # Hold the chosen placement and its programmed clocks fixed.
            # Only a new wire projection on this exact body may replace it.
            circuit = circuits[selected]
            shell = circuit.shell
            wiring = stack_data_trunks(shell.wiring, shell.routing)
            if wiring is not shell.wiring:
                source = dict(shell.source,layout=shell.source["layout"]+"-layered")
                consider(replace(circuit,shell=replace(shell,source=source,wiring=wiring)),
                         winning_mask,incumbent=selected)
            if shell.source.get("height_buses"):
                fixed = {"u_"+n for n in shell.local_banks.names} if getattr(shell,"local_banks",None) else ()
                wiring = retune_shell(shell.wiring,shell.routing,maximum_y=shell.maximum_y,
                                      preserve_macros=fixed)
                if wiring is not shell.wiring:
                    source = dict(shell.source,layout=shell.source["layout"]+"-reflow")
                    consider(replace(circuit,shell=replace(shell,source=source,wiring=wiring)),
                             winning_mask,incumbent=selected)
                if getattr(shell,"local_banks",None):
                    from .hardware.through_rows import through_rows
                    routed = circuits[selected]
                    winner = routed.shell
                    across = through_rows(winner.wiring,winner.routing,preserve_macros=fixed)
                    if across is not winner.wiring:
                        source = dict(winner.source,layout=winner.source["layout"]+"-through")
                        consider(replace(routed,shell=replace(winner,source=source,wiring=across)),
                                 winning_mask,incumbent=selected)
    if previous_count is not None:
        circuits[selected].shell.source["layout_comparison"] = dict(
            prior=measures[original]["layout"], selected=measures[selected]["layout"], trials=measures,
            scope="logic with routed shell before the final device alignment")
        if refine_wiring is not None and qualify is not None:
            circuits[selected].shell.source["layout_comparison"]["wiring_reference"] = measures[reference]["layout"]
    return circuits[selected]


def use_clock_front(parts, *, shell_origin, native_width):
    """Close one X gap using only the measured vacant corner of the clock.

    Translate a whole side of the row together. The shell, the relative
    positions on that side, all phases inside the clock, and each component's
    chunk alignment stay fixed. Every connection is rerouted afterwards.
    """
    clock = parts.get("u_clock_control")
    if clock is None or len(clock.collision_boxes)!=2:
        return None
    edge, back = clock.collision_boxes
    left, right = clock.bounds.min.x,clock.bounds.max.x
    shell_right = shell_origin.x+native_width
    if not (shell_right<left or shell_origin.x>right):
        raise ValueError("native shell overlaps the clock")
    east = {}
    for name,part in parts.items():
        if part is clock:
            continue
        if part.bounds.max.x<left:
            continue
        if part.bounds.min.x<=right:
            raise ValueError("clock must initially have a clear column")
        east[name]=part
    if not east:
        return None
    # The entire shift ends at the first ineligible front, with four
    # empty blocks remaining alongside it. A short stack can span the
    # slot's east edge, because the next column moves with the stack.
    distance = min(p.bounds.min.x-(edge.max.x if p.bounds.min.z>back.max.z else right)-5
                   for p in east.values())
    move_clock = shell_origin.x>right
    if move_clock:
        distance = min(distance,shell_origin.x-right-5)
    delta = (distance//16)*16
    if delta<=0:
        return None
    result = {}
    for name,part in parts.items():
        if (name in east) != move_clock:
            part = _translate(part,(part.input_ports,part.output_ports),delta if move_clock else -delta)
        result[name] = part
    moved = result["u_clock_control"]
    if any(part.bounds.intersects(box) for name,part in result.items() if name!="u_clock_control"
           for box in moved.collision_boxes):
        raise ValueError("clock-front fold obstructs a protected terminal")
    return result
