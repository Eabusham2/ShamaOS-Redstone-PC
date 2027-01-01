"""Audit an upright clock controller against the previous narrow controller.

Both the raw publication tree and the real STEP and selector wiring are
measured from pinned blocks. This command reads a mapped controller without
building logic, generating a world or starting a simulator.
"""
from __future__ import annotations

import argparse
import gc
from hashlib import sha256
import json
from pathlib import Path

from shamaos.hardware import clock_control as clock, counter_publication as pub
from shamaos.hardware import raw_counter as raw
from shamaos.hardware.clock_height import counter_boxes
from shamaos.hardware.memory import DUST, SUPPORT
from shamaos.hardware.shell_clock import _check_step_source
from shamaos.size_floor import clock_size
from shamaos.system_build import clock_control_artifacts

if __package__:
    from .check_counter_levels import paths
    from .check_tall_controller import _blocks
else:
    from check_counter_levels import paths
    from check_tall_controller import _blocks


def controller_arrivals(control):
    """Walk from each declared controller source to its ordered receiver taps."""
    _check_step_source(control)
    palette, blocks = _blocks(control)
    states = [p["name"] for p in palette]
    table = []
    for state in palette:
        if state["name"]=="minecraft:repeater":
            props = state["properties"]
            table.append((pub._DIRECTIONS[props["facing"]],int(props["delay"])))
        else:
            table.append((0,0) if state["name"]==DUST.name else None)
    network = {pub._key(*p):k for p,k in blocks.items()},table,states.index(SUPPORT.name)
    ticks = {}
    for label,route in control.manifest()["wrapper_external_routes"].items():
        start = pub._key(*route["source"])
        sinks = [pub._key(*p) for p in route["sinks"]]
        deliveries,_,_ = pub._walk(network,start,set(sinks))
        if len(deliveries)!=len(sinks) or deliveries.keys()!=set(sinks):
            raise ValueError(f"missing or duplicate clock receiver on {label}")
        ticks[label] = [deliveries[p] for p in sinks]
    return ticks


def _inside(p,box):
    return (box.min.x<=p.x<=box.max.x and box.min.y<=p.y<=box.max.y
            and box.min.z<=p.z<=box.max.z)


def literal(control):
    """Check every block, upper obstacle volume and native cell location."""
    counter = dict(control.children)["u_raw_counter"]
    boxes = counter_boxes(counter)
    coverage = {}
    low = control.bounds.min
    high = control.bounds.max
    if not _inside(counter.bounds.min,control.bounds) or not _inside(counter.bounds.max,control.bounds):
        raise ValueError("counter leaves the complete clock envelope")
    native,_,_ = control._native_cell_inventory()
    count = 0
    def add(p):
        if not (low.x<=p.x<=high.x and low.y<=p.y<=high.y and low.z<=p.z<=high.z):
            raise ValueError(f"clock leaves its envelope at {p}")
        mask = 1 << (p.x-low.x)
        old = coverage.get((p.y,p.z),0)
        if old & mask:
            raise ValueError(f"duplicate clock position {p}")
        coverage[p.y,p.z] = old | mask
        native.discard(p)

    # Each compressed raw record is unique by construction. Read the
    # ordinary emitted stream, including rotation and translation.
    for op in counter.iter_placements():
        if not any(_inside(op.pos,b) for b in boxes):
            raise ValueError(f"uncovered clock block {op.pos}")
        add(op.pos)
        count += 1
    if count!=counter.literal_blocks:
        raise ValueError("wrong counter occupancy")
    for name,child in control.children:
        if child is counter:
            continue
        states = {}
        for op in child.iter_placements(component="clock"):
            if states.setdefault(op.pos,op.block)!=op.block:
                raise ValueError(f"conflicting {name} controller blocks")
        if len(states)!=control.metadata["child_blocks"][name]:
            raise ValueError("controller child changed its inventory")
        for p in states:
            add(p)
            count += 1
    for op in control._additional_placements("clock"):
        add(op.pos)
        count += 1
    if native or count!=control.manifest()["literal_blocks"]:
        raise ValueError("controller lost native cell blocks or changed count")
    return count


def compare(mapped):
    maps = clock_control_artifacts(mapped)
    before = clock.place_clock_control(mapped,maps,narrow_clock=True)
    after = clock.place_clock_control(mapped,maps,tall_clock=True)
    if before.native_cell_counts()!=after.native_cell_counts():
        raise ValueError("different mapped clock cells")
    external = controller_arrivals(after)
    if controller_arrivals(before)!=external or len(external)!=14:
        raise ValueError("changed STEP, selector or release delay")
    blocks = literal(after)
    old_rows = clock_size(compact_clock=True,narrow_clock=True)
    new_rows = clock_size(tall_clock=True)
    saved = [a-b for col1,col2 in zip(old_rows.pop("counts"),new_rows.pop("counts"),strict=True)
             for a,b in zip(col1,col2,strict=True)]
    if len(saved)!=256 or min(saved)<=0 or blocks>=before.manifest()["literal_blocks"]:
        raise ValueError("clock did not improve all placements")
    gc.collect()
    old,original = paths(before)
    gc.collect()
    delays,current = paths(after)
    if old!=delays:
        raise ValueError("the upright layout changed a counter driver, load or arrival tick")
    gc.collect()
    publication = pub.publication(after)
    return dict(before=original,after=current,clock=publication,old_stored=old_rows,new_stored=new_rows,
                matched_phases=256,minimum_saved=min(saved),maximum_saved=max(saved),
                old_literal=before.manifest()["literal_blocks"],new_literal=blocks,
                driver_arrivals_sha256=sha256(json.dumps(old,sort_keys=True,separators=(",",":")).encode()).hexdigest(),
                routes=external,wrapper_sha256=clock.TALL_SHA,counter_sha256=raw.TALL_SHA,
                world_generated=False,complete_machine_runtime_verified=False)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapped",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    result = compare(args.mapped)
    args.report.parent.mkdir(exist_ok=True,parents=True)
    args.report.write_text(json.dumps(result,indent=2,sort_keys=True)+"\n")
