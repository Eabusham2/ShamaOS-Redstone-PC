"""Inventory each wired bus once, retaining all of its directed receiver paths."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from shamaos.hardware.fabric_routes import _wire_length
from shamaos.hardware.route_timing import delay_reader


def owner(endpoint):
    name = endpoint.name
    if name.startswith("macro:"):
        match = re.fullmatch(r"macro:\\?(.+)\[(\d+)\]",name)
        if not match:
            raise ValueError("unresolved outer circuit endpoint")
        return match[1]
    if name.startswith("port:"):
        key = name.removeprefix("port:").split("[")[0]
        return "port."+key.split("_")[0]
    return "bus.registers"


def link_lengths(wiring):
    """Return physical distances including approaches, climbs, turns and fanout.

    The X trunk is charged only once even when several receiver branches
    touch it. This counts horizontal steps, including stair treads, without
    confusing support blocks or shared tap placements with extra length.
    """
    tile,plan = wiring.tile,wiring.routes
    if plan.direct or plan.bus_timing:
        raise ValueError("expected the motherboard rather than a device bus")
    read = delay_reader(tile)
    groups = defaultdict(Counter)
    worst = defaultdict(int)
    for net,physical,z in zip(plan.nets,tile.physical.nets,plan.track_zs,strict=True):
        if (physical.source.pos!=net.source or tuple(p.pos for p in physical.sinks)!=net.sinks
                or tile.track_z(physical.bit)!=z):
            raise ValueError("net list differs from programmed wiring")
        group = tuple(sorted({owner(p) for p in (physical.source,*physical.sinks)}))
        cost = groups[group]
        taps = (net.source,*net.sinks)
        cost.update(nets=1,receivers=len(net.sinks))
        xs = []
        for p in taps:
            path = plan.escapes[p]
            x = p.x if path.escape_x is None else path.escape_x
            lead = p.z if path.wall_lead_z is None else path.wall_lead_z
            cost["approach_x"] += abs(p.x-x)+abs(path.branch_x-x)
            cost["approach_z"] += abs(p.z-lead)+abs(lead-path.escape_z)
            cost["branch"] += abs(path.escape_z-z)
            xs.append(path.branch_x)
            if path.wall_lead_z is not None:
                cost["stacked_leads"] += 1
        if len(set(xs))==1:
            cost["joined_columns"] += 1
        cost["trunk"] += max(xs)-min(xs)
        for path in read(physical):
            worst[group] = max(worst[group],path.ticks)
    rows = []
    for group,cost in sorted(groups.items()):
        length = sum(cost[k] for k in ("branch","trunk","approach_x","approach_z"))
        rows.append(dict(circuits=list(group),**cost,steps=length,longest_ticks=worst[group]))
    overall = sum(r["steps"] for r in rows)
    if overall!=_wire_length(plan) or sum(r["nets"] for r in rows)!=len(plan.nets):
        raise ValueError("missing route in motherboard length audit")
    return dict(steps=overall,nets=len(plan.nets),receivers=sum(r["receivers"] for r in rows),
                joined_columns=sum(r.get("joined_columns",0) for r in rows),
                stacked_leads=sum(r.get("stacked_leads",0) for r in rows),
                groups=sorted(rows,key=lambda r:-r["steps"]))


def device_lengths(routes):
    """Count all legs once, including return lines and folded memory stairs."""
    decks = (("outside",routes.exterior),("embedded",routes.local)) if hasattr(routes,"local") else (
        ("outside",routes),)
    groups = defaultdict(Counter)
    seen = set()
    total = 0
    for deck,plan in decks:
        total += _wire_length(plan)
        for net,z in zip(plan.nets,plan.track_zs,strict=True):
            if net.name in seen:
                raise ValueError("a device signal appears on multiple routes")
            seen.add(net.name)
            kind = net.name.split("_")[0]
            if kind not in {"cache","ram","flash","vram","display","debug"}:
                kind = "controls"
            row = groups[deck,kind]
            row.update(nets=1,receivers=len(net.sinks),direct=int(net.source in plan.direct))
            xs = []
            for p in (net.source,*net.sinks):
                arm = plan.escapes[p]
                x = p.x if arm.escape_x is None else arm.escape_x
                lead = p.z if arm.wall_lead_z is None else arm.wall_lead_z
                row["approach"] += abs(p.x-x)+abs(x-arm.branch_x)+abs(p.z-lead)+abs(lead-arm.escape_z)
                row["branch"] += abs(arm.escape_z-z)
                xs.append(arm.branch_x)
            row["trunk"] += max(xs)-min(xs)
    rows = [dict(deck=deck,group=kind,steps=c["approach"]+c["branch"]+c["trunk"],**c)
            for (deck,kind),c in sorted(groups.items())]
    if (sum(r["steps"] for r in rows)!=total or len(seen)!=len(routes.nets)
            or seen!={n.name for n in routes.nets}):
        raise ValueError("incomplete device wiring inventory")
    return dict(steps=total,nets=len(routes.nets),receivers=sum(r["receivers"] for r in rows),
                direct=sum(r["direct"] for r in rows),groups=rows)
