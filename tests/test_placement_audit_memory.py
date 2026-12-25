"""The audit must count exact keyed connections without retaining all the pins."""
from copy import deepcopy
from dataclasses import replace
import json
from weakref import WeakValueDictionary

import pytest

from shamaos.hardware import partition_placement as placement
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.model import Vec3


@pytest.fixture(scope="module")
def clock_tree(tmp_path_factory):
    # Each register has two distinct uses of the same bit. The duplicate output
    # bits are separate original ports, and the constant leaves have no nets.
    path = tmp_path_factory.mktemp("audit") / "mapped.json"
    module = {"ports": {
        "clk": {"direction": "input", "bits": [2]},
        "q": {"direction": "output", "bits": [3, 3, 4, 4]},
        "fixed": {"direction": "output", "bits": ["0", "1"]},
    }, "cells": {f"dff{i}": {"type": "$_DFF_P_", "connections": {
        "C": [2], "D": [2], "Q": [3 + i]}} for i in range(12)}}
    path.write_text(json.dumps({"modules": {"pipeline": module}}))
    graph = Graph.read(path, "pipeline")
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=8, arity=4)
    return graph, plan, placement.place_partition(graph, plan, balance_clocks=False)


def test_clock_audit_holds_only_local_pins_and_makes_bounded_link_passes(clock_tree, monkeypatch):
    graph, plan, placed = clock_tree
    plan = deepcopy(plan)

    class Links(list):
        passes = 0

        def __iter__(self):
            self.passes += 1
            return super().__iter__()

    clock = next(record for record in plan["signals"] if record["bit"] == 2)
    links = clock["boundary_links"] = Links(clock["boundary_links"])
    live = WeakValueDictionary()
    peak = 0
    endpoint = placement.Endpoint

    def counted(*args, **kwargs):
        nonlocal peak
        result = endpoint(*args, **kwargs)
        live[id(result)] = result
        peak = max(peak, len(live))
        return result

    monkeypatch.setattr(placement, "Endpoint", counted)
    report = placement.audit_placement(graph, plan, placed)
    assert report == {"native_cells": 12, "original_port_bits": 7, "shared_contacts": len(placed.shared_contacts),
                      "native_sink_uses": 28, "clock_leaf_uses": 12, "constant_terminals": 2,
                      "status": "structural-contacts-passed", "runtime_verified": False}
    assert links.passes <= 4  # includes the independent audit_plan and topology digest
    assert peak <= 2 * plan["budgets"]["routing_terminals_per_domain"]


@pytest.mark.parametrize("fault", ["duplicate-pin", "source", "wrong-bit", "move-net", "idle-extra",
                                   "port-direction", "boundary-port", "terminal", "handoff", "north-tie"])
def test_matching_counts_cannot_mask_wrong_keys_or_pin_aliases(clock_tree, fault):
    graph, plan, original = clock_tree
    placed = deepcopy(original)
    modules = placed.all_modules()
    active = modules["leaf", plan["entity_leaf"][0]].physical
    idle = next(tile.physical for tile in modules.values() if tile.physical.north_constant_high)
    net = next(net for net in active.nets if net.bit == 2)
    if fault == "duplicate-pin":
        broken = replace(net, sinks=(net.sinks[0], net.sinks[0]))
        active.nets = tuple(broken if entry is net else entry for entry in active.nets)
    elif fault == "source":
        broken = replace(net, source=replace(net.source, is_source=False))
        active.nets = tuple(broken if entry is net else entry for entry in active.nets)
    elif fault == "wrong-bit":
        active.nets = tuple(replace(entry, bit=999) if entry is net else entry for entry in active.nets)
    elif fault in ("move-net", "idle-extra"):
        idle.nets = (net,)
        if fault == "move-net":
            active.nets = tuple(entry for entry in active.nets if entry is not net)
    elif fault == "port-direction":
        name, pins = idle.output_ports.popitem()
        idle.input_ports[name] = pins
    elif fault == "boundary-port":
        active.input_ports["wrong"] = active.input_ports.pop(net.source.pin)
    elif fault == "terminal":
        placed.terminals["wrong"] = placed.terminals.pop(net.source.pin)
    elif fault == "handoff":
        _, record = placed.shared_contacts.popitem()
        placed.shared_contacts["wrong"] = record
    else:
        idle.north_constant_high = ()
    with pytest.raises(placement.PlacementError):
        placement.audit_placement(graph, plan, placed)


def move_contact(placed, link, point):
    """Move all matching physical references so the contact checks still pass."""
    modules = placed.all_modules()
    contact = placed.shared_contacts[link["id"]]
    old = contact["position"]
    contact["position"] = point
    for end in (link["source"], link["sink"]):
        name = end["terminal_id"]
        placed.terminals[name] = point
        key = ("leaf", end["cluster"]) if end["domain"] is None else ("domain", end["domain"])
        tile = modules[key]
        escape = tile.escapes.pop(old)
        tile.escapes[point] = replace(escape, endpoint=point, escape_z=point.z + escape.escape_z - old.z)
        physical = tile.physical
        for ports in (physical.input_ports, physical.output_ports):
            if name in ports:
                ports[name] = (point,)

        def moved(pin):
            return replace(pin, pos=point) if pin.pin == name else pin

        physical.nets = tuple(replace(net, source=moved(net.source), sinks=tuple(map(moved, net.sinks)))
                              for net in physical.nets)


@pytest.mark.parametrize("delta", [(0, 0, 0), (0, 1, 0), (-1, -1, 0), (0, 1, 1), (1, 0, 1)])
def test_electrical_adjacency_is_global_and_order_independent(clock_tree, delta):
    graph, plan, original = clock_tree
    placed = deepcopy(original)
    # Use disjoint modules from unrelated bits. Local escape dictionaries cannot
    # detect the short, even when the contacts occupy exactly the same position.
    first = plan["signals"][0]["boundary_links"][0]
    second = plan["signals"][1]["boundary_links"][0]
    point = Vec3(-10000, 0, 10000)
    move_contact(placed, first, point)
    move_contact(placed, second, point.offset(*delta))
    placed.shared_contacts = dict(reversed(placed.shared_contacts.items()))
    if delta == (1, 0, 1):
        placement.audit_placement(graph, plan, placed)
    else:
        with pytest.raises(placement.PlacementError, match="electrical adjacency"):
            placement.audit_placement(graph, plan, placed)
