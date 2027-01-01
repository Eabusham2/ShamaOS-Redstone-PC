"""Remove redundant repeaters inside straight, already isolated motherboard runs.

Three ten-block intervals become two fifteen-block intervals. Both boundary
repeaters stay in place. This leaves at most fourteen intervening dust blocks,
without borrowing any strength from a corner, stair or neighboring span.
The meter, STEP, phase, acknowledgment and private storage wires stay fixed.
"""
from __future__ import annotations

from dataclasses import replace

from .local_router import _trunk_gaps
from .memory import DUST, repeater
from ..model import Vec3


def _groups(count):
    # The first and last regular repeater bound complete thirty-block runs.
    return max(0,(count-1)//3)


def _branch(arm,track,lower,source):
    step = arm.branch_direction
    a = arm.escape_z + 6*step
    b = track - (5 if lower else 4)*step
    # _wire_z starts at the driver and retains its refresh at each end.
    # Exclude the two turns, including any non-periodic final repeater.
    count = (abs(b-a)-1)//10
    return (a,step,_groups(count)) if source else (b,-step,_groups(count))


def savings(arms,track,lower):
    """Return repeater savings on each branch and cumulative savings at each tap."""
    branches = [_branch(e,track,lower,i==0)[2] for i,e in enumerate(arms)]
    taps = tuple(Vec3(e.branch_x,0,0) for e in arms)
    through = {taps[0].x:0}
    removed = 0
    for previous,x,_,_,count,_ in _trunk_gaps(taps[0],taps[1:]):
        removed += _groups(count)
        through[x] = through[previous]+_groups(count)
    return branches,through,removed+sum(branches)


def _set(edits,start,step,groups,forward,reverse):
    diode = repeater(forward if step>0 else reverse)
    for j in range(groups):
        head = start+step*j*30
        for i,old,new in ((10,diode,DUST),(15,DUST,diode),(20,diode,DUST)):
            at = head+step*i
            if at in edits:
                raise ValueError("crossed repeater intervals")
            edits[at] = old,new


def _apply(blocks,edits,level,axis):
    if not edits:
        yield from blocks
        return
    for op in blocks:
        if op.pos.y==level and edits:
            change = edits.pop(getattr(op.pos,axis),None)
            if change is not None:
                if op.block != change[0]:
                    raise ValueError("unexpected block on a straight data wire")
                op = replace(op,block=change[1])
        yield op
    if edits:
        raise ValueError("missing repeater span on a data wire")


def branch(blocks,arm,track,lower,source,level):
    start,step,count = _branch(arm,track,lower,source)
    edits = {}
    _set(edits,start+step*10,step,count,"south","north")
    return _apply(blocks,edits,level,"z")


def trunk(blocks,source,sinks):
    edits = {}
    for _,_,step,first,count,_ in _trunk_gaps(source,sinks):
        _set(edits,first,step,_groups(count),"east","west")
    return _apply(blocks,edits,source.y,"x")


def _candidates(wiring):
    """Match every eligible bit to the original directed contacts."""
    from .shell_clock import fixed_wires
    fixed = fixed_wires(wiring)
    permitted = {"u_cpu","u_registers","u_shell_logic","u_gpu","u_cache","u_vram","u_ram","u_flash"}
    plan = wiring.routes
    for i,(net,wire,z) in enumerate(zip(wiring.tile.physical.nets,plan.nets,plan.track_zs,strict=True)):
        if (wire.source!=net.source.pos or wire.sinks!=tuple(t.pos for t in net.sinks)
                or wire.name!=f"shell-bit-{net.bit}" or z!=wiring.tile.track_z(net.bit)):
            raise ValueError("shell data run changed identity")
        if i in fixed or wire.wired_or or net.bit not in wiring.tile.tracks:
            continue
        ends = (net.source,*net.sinks)
        if any(not (p.name.startswith("macro:") and
                    p.name.removeprefix("macro:").lstrip("\\").split("[")[0] in permitted
                    or p.name.startswith("port:debug_")) for p in ends):
            continue
        arms = [plan.escapes[t.pos] for t in ends]
        _,_,count = savings(arms,z,wire.name in plan.lowered)
        if count:
            yield net.bit,count


def validate(wiring):
    if not getattr(wiring.routes,"long_lines",()) and not getattr(wiring.tile,"long_bits",()):
        return
    bits = frozenset(n for n,_ in _candidates(wiring))
    if (not bits or bits!=getattr(wiring.tile,"long_bits",()) or wiring.routes.direct
            or wiring.routes.long_lines!=frozenset(f"shell-bit-{n}" for n in bits)):
        raise ValueError("unmatched long repeater runs")


def accelerate(wiring):
    """Program the connected shell only after its geometry and clocks are fixed."""
    from .register_leads import RegisterShellTile
    from .shell_clock import _routed_resources
    from .route_timing import delay_reader
    tile,plan = wiring.tile,wiring.routes
    if plan.direct or plan.long_lines or plan.extra_ticks or plan.bus_timing or tile.row_offsets:
        return wiring
    selected = dict(_candidates(wiring))
    if not selected:
        return wiring
    # Preserve the register prefix emitter across translation, including all
    # overrides on the original matched clock and handshake nets.
    tile = RegisterShellTile(**{**vars(tile),"long_bits":frozenset(selected)})
    plan = replace(plan,long_lines=frozenset(f"shell-bit-{k}" for k in selected))
    before,after = delay_reader(wiring.tile),delay_reader(tile)
    changed = ticks = 0
    for net in tile.physical.nets:
        if net.bit not in selected:
            continue
        for a,b in zip(before(net),after(net),strict=True):
            if (a.source,a.sink)!=(b.source,b.sink) or a.ticks<b.ticks:
                raise ValueError("data run lengthened a path")
            changed += a.ticks>b.ticks
            ticks += a.ticks-b.ticks
    info = {**wiring.resources,**_routed_resources(tile,plan)}
    for field in ("emitted_route_placements","exact_chunk_count"):
        if info[field]!=wiring.resources[field]:
            raise ValueError("repeater change moved a wire")
    if info["maximum_single_net_repeater_ticks"]>wiring.resources["maximum_single_net_repeater_ticks"]:
        return wiring
    info["data_runs"] = dict(nets=len(selected),shorter_paths=changed,
                             repeaters_removed=sum(selected.values()),summed_path_ticks_saved=ticks)
    candidate = replace(wiring,routes=plan,tile=tile,resources=info)
    validate(candidate)
    return candidate


def fit_data_runs(logic, *, allow_setup_repair=False):
    """Choose only after computing setup and hold across component boundaries."""
    from ..machine_timing import qualify_interconnect
    shell = logic.shell
    if shell.source.get("height_buses") not in ("parallel-rows","central-rows"):
        return logic
    candidate = accelerate(shell.wiring)
    if candidate is shell.wiring:
        return logic
    if allow_setup_repair:
        # This is an intermediate wire grid. A setup miss may disappear
        # when the final repeater positions are programmed. Only permit
        # changes to inter-component setup, with every original hold valid.
        from ..machine_timing import interconnect_timing,_handoffs
        result,_ = interconnect_timing(logic)
        original = _handoffs(result)
        misses = {f"shell-bit-{r['clock_bit']}" for r in original
                  if r["setup_ok"] is False and r["hold_ok"] and type(r["period_ticks"]) is int}
        if (not misses or set(result["static_violations"])!=misses
                or any(r["hold_ok"] is not True for r in original)):
            return logic
    else:
        original = qualify_interconnect(logic)
    summary = dict(candidate.resources["data_runs"])
    source = dict(shell.source,data_runs=summary)
    trial = replace(logic,shell=replace(shell,source=source,wiring=candidate))
    try:
        checked = qualify_interconnect(trial)
    except ValueError:
        # Earlier data can fail a hold window. The original placement
        # and programmed clock are still usable in that case.
        return logic
    for group in (original,checked):
        intervals = [r["minimum_period_ticks"] for r in group]
        if not intervals or any(r["minimum_hold_margin_ticks"]<0 for r in group):
            return logic
    if (len(original)!=len(checked) or
            any(a["clock_bit"]!=b["clock_bit"] or b["minimum_period_ticks"]>a["minimum_period_ticks"]
                for a,b in zip(original,checked,strict=True))):
        return logic
    summary.update(before_ticks=max(r["minimum_period_ticks"] for r in original),
                   after_ticks=max(r["minimum_period_ticks"] for r in checked),
                   minimum_hold_margin_ticks=min(r["minimum_hold_margin_ticks"] for r in checked))
    return trial
