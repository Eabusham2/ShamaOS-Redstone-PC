"""Move each port group toward the logic it serves.

The optional array layout also reconnects internal logic groups above
shared wiring planes. Each variant undergoes the ordinary geometry,
directed signal inventory, matching and timing checks.
"""
from __future__ import annotations

from pathlib import Path

from . import bounded_checkpoint as cp, placement_restart as restart
from .bounded_system import BoundedPartition
from .geometry_archive import ChunkedWriter
from .hardware import bounded_facade as facade, io_compaction as io
from .hardware.deferred_translation import finish_parent, trial_children
from .hardware.local_router import ClockCapacityError
from .hardware.partition_placement import PlacementError
from .hardware.register_timing import analyze_register_timing
from .machine_timing import component_timing_problem, period_for
from .model import Vec3


def centered_root(ctx, root, ceiling, *, clearance=64, apron=64):
    """Use the nearest nonoverlapping intervals for the full terminal vectors."""
    cid = ctx.plan["root_cluster"]
    if (type(clearance) is not int or type(apron) is not int or min(clearance,apron)<12
            or root.cluster_id != cid or not ctx.compact_routes or not ctx.low_profile):
        raise ValueError("expected a compact root with clear contact lanes")
    if (not root.children or sorted(x.cluster_id for x in root.children)
            != sorted(ctx.clusters[cid]["children"])):
        raise PlacementError("requires all the original root children")
    children = trial_children(ctx,cid,root.children)
    ports = []
    logic = []
    for child in children:
        keys = io._port_group(ctx,child.cluster_id)
        if keys is None:
            if child.exposed_ports:
                raise PlacementError("cannot separate inline logic from its contacts")
            logic.append(child)
        elif keys and keys == child.ports.keys() == child.exposed_ports.keys():
            ports.append(child.cluster_id)
        else:
            raise PlacementError("incomplete or unexpected processor port group")
    if not ports or len(logic)!=1:
        raise PlacementError("the elevated strip requires one logic group")
    core = logic[0]
    top = ceiling-ctx.route_height(cid)
    if core.bounds.size.y>top-ctx.minimum_y+1:
        raise PlacementError("processor leaves no space for the connector planes")
    nets = io._contacts(ctx,cid,children)
    widths = {c.cluster_id:c.bounds.size.x for c in children}
    span, order, left = io._front_offsets(core.cluster_id,tuple(ports),widths,nets,gap=4)
    previous = io._span(nets,{c.cluster_id:c.bounds.min.x for c in children})
    if span>=previous:
        raise PlacementError("existing contacts are already closer")
    depth = max(c.bounds.size.z for c in children if c is not core)
    front = core.bounds.size.z-1+clearance+depth
    moves = []
    for child in children:
        box = child.bounds
        y,z = (ctx.minimum_y - box.min.y, -box.min.z) if child is core else (top-box.max.y, front-box.max.z)
        if box.min.y+y<ctx.minimum_y:
            raise PlacementError("connector strip drops below the logic floor")
        moves.append(child.translated(Vec3(left[child.cluster_id]-box.min.x,y,z)))
    packing = dict(horizontal_layout="centered-ports", io_row_clearance=clearance, io_group_order=list(order),
                   row_terminal_x_span=previous, io_terminal_x_span=span, export_apron=apron,
                   export_apron_attempts=[], original_io_egress_ports=len(root.exposed_ports))
    candidate = facade._connect_attempt(ctx,cid,tuple(moves),ceiling,packing,apron,dense="levels")
    if candidate.bounds.max.z != front + apron:
        raise PlacementError("centered ports are buried inside their landing row")
    clocks = facade._match_subtree(ctx,candidate)
    io._check_inventories(ctx,candidate,clocks)
    return candidate


def _timing(plan,node,name):
    period = period_for(name)
    row = analyze_register_timing(plan,node,period_ticks=period)
    if name=="u_input":
        from .hardware.input_timing import analyze_input_timing,uses_core_ack
        row["input_fifo"] = analyze_input_timing(plan,node,core_ack=uses_core_ack(row["registers"]),
                                               period_ticks=period)
    elif name=="u_input_capture":
        from .hardware.capture_timing import analyze_capture_timing
        row["mailboxes"] = analyze_capture_timing(plan,node)
    if problem := component_timing_problem(name,row):
        raise PlacementError("invalid component timing for port compaction: "+problem)
    return row


def _preserves_timing(before,after):
    if (after["registers"]!=before["registers"]
            or after["minimum_clock_period_ticks"]>before["minimum_clock_period_ticks"]
            or after["minimum_hold_margin_ticks"]<before["minimum_hold_margin_ticks"]):
        return False
    for key in ("input_fifo","mailboxes"):
        if key not in before:
            continue
        low,high = before[key],after[key]
        if high["minimum_hold_margin_ticks"]<low["minimum_hold_margin_ticks"]:
            return False
        a,b = low["minimum_period_ticks"],high["minimum_period_ticks"]
        if key=="mailboxes":
            if a.keys()!=b.keys() or any(b[k]>a[k] for k in a):
                return False
        elif b>a:
            return False
    return True


def pin_array_root(ctx, graph, middle, ceiling, name):
    """Fit an independently routed pin array to an already matched processor."""
    from .hardware.pin_array import connect
    before = BoundedPartition(graph, ctx.plan, middle, ctx.minimum_y-1, ceiling)
    before.audit()
    prior = io._measure(middle)
    timing = _timing(ctx.plan, middle, name)
    clocks = before.input_clock_loads()
    candidate = connect(ctx, middle, ceiling, name)
    after = BoundedPartition(graph, ctx.plan, candidate, ctx.minimum_y-1, ceiling)
    after.audit()
    cost = io._measure(candidate)
    if (cost[0] > prior[0] or cost[1] >= prior[1] or cost[2] > prior[2] or
            any(getattr(candidate.bounds.size, a) > getattr(middle.bounds.size, a) for a in "xyz")):
        raise PlacementError("pin array increased the processor footprint")
    updated = _timing(ctx.plan, candidate, name)
    arrivals = after.input_clock_loads()
    if (not _preserves_timing(timing, updated) or clocks.keys() != arrivals.keys() or
            any(arrivals[k][1] != counts or arrivals[k][0] > delay for k, (delay, counts) in clocks.items())):
        raise PlacementError("pin array changed clock loads or worsened timing")
    candidate.packing.update(middle_occupied_chunks=prior[0], middle_blocks=prior[1])
    return candidate, cost, updated


def _preserves_projections(before, after):
    """Compare maximum path times for every original bit, including aliases."""
    for key in ("input_to_register", "register_to_output", "input_to_output"):
        old, new = ({(r["port"], r["index"]):r["max_ticks"] for r in report[key]}
                    for report in (before, after))
        if old.keys() != new.keys() or any(new[k] > v for k,v in old.items()):
            return False
    return before["constant_outputs"] == after["constant_outputs"]


def processor_row_root(ctx, graph, aligned, ceiling, name):
    """Consume a private matched pin array after measuring its original routes."""
    part = BoundedPartition(graph, ctx.plan, aligned, ctx.minimum_y-1, ceiling)
    part.audit()
    return _checked_rows(ctx, graph, aligned, ceiling, name, io._measure(aligned),
                         _timing(ctx.plan, aligned, name))


def interior_row_root(ctx, graph, processor, ceiling, name):
    """Consume a private processor-row tree after auditing its actual interface."""
    part = BoundedPartition(graph, ctx.plan, processor, ctx.minimum_y-1, ceiling)
    part.audit()
    return _checked_rows(ctx, graph, processor, ceiling, name, io._measure(processor),
                         _timing(ctx.plan, processor, name), interior=True)


def _checked_rows(ctx, graph, aligned, ceiling, name, prior, timing, *, interior=False):
    """Compare against the audited aligned candidate, including port projections."""
    if interior:
        from .hardware.interior_rows import connect
    else:
        from .hardware.processor_array import connect
    part = BoundedPartition(graph, ctx.plan, aligned, ctx.minimum_y-1, ceiling)
    clocks = part.input_clock_loads()
    size = aligned.bounds.size
    candidate = connect(ctx, aligned, ceiling, name)
    result = BoundedPartition(graph, ctx.plan, candidate, ctx.minimum_y-1, ceiling)
    result.audit()
    cost = io._measure(candidate)
    if (cost[0] > prior[0] or cost[1] >= prior[1] or cost[2] > prior[2] or
            any(getattr(candidate.bounds.size, a) > getattr(size, a) for a in "xyz")):
        raise PlacementError("processor rows increased the array footprint")
    updated = _timing(ctx.plan, candidate, name)
    arrivals = result.input_clock_loads()
    if (not _preserves_timing(timing, updated) or not _preserves_projections(timing, updated)
            or clocks.keys() != arrivals.keys() or any(arrivals[k][1] != count or arrivals[k][0] > delay
                                                     for k, (delay, count) in clocks.items())):
        raise PlacementError("processor rows lost load or timing margin")
    if interior:
        candidate.packing.update(processor_occupied_chunks=prior[0], processor_blocks=prior[1])
    else:
        candidate.packing.update(pin_array_occupied_chunks=prior[0], pin_array_blocks=prior[1])
    return candidate, cost, updated


def _compact(pins, name, *, fold=False, middle=False, pin_array=False,
             processor_rows=False, interior_rows=False):
    graph, plan = restart.load_plan(pins["mapped"],pins["mapped_sha256"],pins["top"],
                                    pins["graph_plan"],pins["graph_plan_sha256"])
    artifact = Path(pins["artifact"])
    before = restart._read(artifact,pins["expected_sha256"],cp.geometry_reader(artifact.stat().st_size,artifact))
    floor, roof = pins["surface_y"], pins["maximum_y"]
    # The original source and the rebuilt map must agree even on a cache hit.
    original = BoundedPartition(graph,plan,before,floor,roof)
    original.audit()
    old = _timing(plan,before,name)
    prior_size = before.bounds.size
    # Record the entire original geometry before consuming private children.
    # Their old clock overrides and their origin can change during a fold.
    prior = io._measure(before)
    ctx = restart._routing_context(plan,floor,roof,low_profile=True,dense_logic=True,compact_io=True,
                                  compact_wiring=True,clock_only_padding=True,group_port_nets=True)
    ctx.native_layout = ctx.stacked_rows = True
    display = name == "u_display_bridge" and fold and middle
    connector = name == "u_shell_logic" and fold and middle
    if connector:
        from .hardware.logic_stack import logic_stack,rematch,check_logic_timing
        trial = logic_stack(ctx,before,roof)
    elif display:
        from .hardware.bridge_stack import bridge_stack
        trial = bridge_stack(ctx,before,roof)
    elif fold:
        from .hardware.array_fold import MIDDLE_PATTERNS, PATTERNS, fold_array
        pattern = (MIDDLE_PATTERNS if middle else PATTERNS)[name]
        # Keep the capture port strip under the FIFO's incoming wires.
        # The two circuits need separate clock contacts on the same side.
        limit = min(roof,floor+304) if name=="u_input_capture" else roof
        if middle and name in ("u_input","u_input_capture"):
            from .hardware.control_stacks import fold_controls
            packed = fold_controls(ctx,before,limit,pattern)
        else:
            packed = fold_array(ctx,before,roof,pattern,middle=middle,
                                align_top=middle and name=="u_cpu")
        trial = centered_root(ctx,packed,limit,clearance=pattern.front,apron=pattern.apron)
    else:
        trial = centered_root(ctx,before,roof)
    # An individual folded circuit can trade width for depth. Both complete
    # board dimensions are checked separately when comparing connected boards.
    if middle:
        from .hardware.middle_wires import fold_frame, shorten_groups
        # Recheck the definitive coordinates after materializing all child
        # offsets. The clock tree is matched and protected at this point.
        trial = finish_parent(trial)
        del original,before
        if not (display or connector):
            del packed
        trial = fold_frame(ctx,trial)
        if connector:
            trial = rematch(ctx,trial)
        trial = shorten_groups(ctx,trial)
    if pin_array:
        trial, after, verified = pin_array_root(ctx, graph, trial, roof, name)
        if processor_rows:
            trial, after, verified = _checked_rows(ctx, graph, trial, roof, name, after, verified)
            if interior_rows:
                trial, after, verified = _checked_rows(ctx, graph, trial, roof, name, after, verified,
                                                       interior=True)
    else:
        after = io._measure(trial)
    if after[1]>=prior[1] or after[0]>prior[0] or after[2]>prior[2] or (
            not fold and any(getattr(trial.bounds.size,k)>getattr(prior_size,k) for k in ("x","z"))):
        raise PlacementError("the connector or array layout increased circuit cost")
    trial.packing.update(previous_occupied_chunks=prior[0], previous_blocks=prior[1])
    result = trial if middle else finish_parent(trial)
    if display or connector:
        BoundedPartition(graph,plan,result,floor,roof).audit()
        if connector and (result.bounds.max.y>200 or result.bounds.size.y>261):
            raise PlacementError("connecting logic reaches the processor output leads")
        if display and (result.bounds.size.y>300 or result.bounds.max.y>239):
            raise PlacementError("display bridge leaves the low routing shelf")
    timing = verified if pin_array else _timing(plan,result,name)
    if not _preserves_timing(old,timing):
        raise PlacementError("elevating the port groups worsened register timing")
    if connector:
        check_logic_timing(old,timing)
    if display:
        from .hardware.bridge_stack import check_bridge_timing
        check_bridge_timing(timing)
    return result


def recenter(pins, name, destination, *, reserve_bytes=8<<30, fold=False, middle=False,
             pin_array=False, processor_rows=False, interior_rows=False):
    """Return new inputs for seal_placement. Never change the producer's files."""
    from .hardware.array_fold import valid_folds
    if type(interior_rows) is not bool or (interior_rows and processor_rows is not True):
        raise ValueError("interior rows require checked processor rows")
    if type(processor_rows) is not bool or (processor_rows and pin_array is not True):
        raise ValueError("processor rows require an aligned pin array")
    if type(pin_array) is not bool or (pin_array and (middle is not True or name not in ("u_cpu", "u_gpu"))):
        raise ValueError("pin arrays require a complete middle-stack placement")
    if (type(fold) is not bool or type(middle) is not bool or
            not valid_folds([name] if fold else [], [name] if middle else [])):
        raise ValueError("middle stacks require a folded processor, input controller, connecting logic or display bridge")
    if (not fold and name not in ("u_cpu","u_gpu")) or pins["top"]!="shama_"+name[2:]:
        raise ValueError("unrecognized circuit or routing recipe")
    target = Path(destination).resolve()
    if target.exists() or target in {Path(pins[k]).resolve() for k in ("mapped","graph_plan","artifact")}:
        raise ValueError("port compaction needs its own empty temporary destination")
    with cp.serial_lease():
        cp.verify_loaded_sources()
        cp.verify_producer(pins["emitter_source_sha256"])
        sources = {**cp.BOOT_SOURCES,str(pins["mapped"]):pins["mapped_sha256"],
                   str(pins["graph_plan"]):pins["graph_plan_sha256"],str(pins["artifact"]):pins["expected_sha256"]}
        cp.verify_files(sources)
        try:
            result = _compact(pins,name,fold=fold,middle=middle,pin_array=pin_array,
                              processor_rows=processor_rows, interior_rows=interior_rows)
        except ClockCapacityError as error:
            raise PlacementError("new clock contact has no safe matched path") from error
        restart._publish(target,lambda stream:ChunkedWriter(stream,protocol=5).dump(result),reserve_bytes)
        cp.verify_files(sources)
    return dict(pins,artifact=target,expected_sha256=cp.sha(target))
