"""Try parent wiring without copying the interior of each child on every attempt.

For a rigid translation, only the enclosing boxes and contacts used by the
new wires change the parent routing problem. Child clock delays are relative
to their own terminals. The matcher follows terminal names across boundaries.
Accepted geometry is materialized before any audit, checkpoint or emission.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from . import partition_placement as base
from ..model import Box, Vec3


_ZERO = Vec3(0, 0, 0)


class _Trial:
    def __init__(self, node, contacts, delta=_ZERO):
        self.node = node
        self.contacts = contacts
        self.delta = delta
        self.cluster_id = node.cluster_id
        self.unique_blocks = node.unique_blocks
        move = lambda p: p.offset(delta.x, delta.y, delta.z)
        self.bounds = Box(move(node.bounds.min), move(node.bounds.max))
        self.terminals = {name: move(node.terminals[name]) for name in contacts}
        self.exposed_ports = {key: move(p) for key, p in node.exposed_ports.items()}
        self.ports = {key: move(p) for key, p in node.ports.items()}
        # These inventories do not participate in routing. Rejoin them
        # once the parent's actual new wires and clock reservations pass.
        self.shared_contacts = {}
        self.facade_contacts = {}
        self.matched = {}

    @property
    def children(self):
        return self.node.children

    @property
    def modules(self):
        return self.node.modules

    def translated(self, delta):
        return _Trial(self.node, self.contacts, self.delta.offset(delta.x, delta.y, delta.z))

    def all_modules(self):
        # Match on private dictionaries in the child's native coordinates.
        # balance_net replaces each per-bit record and position set wholesale.
        self.matched = {key: replace(tile, overrides=dict(tile.overrides),
                            clock_delays=dict(tile.clock_delays),
                            _balanced_positions=dict(tile._balanced_positions))
                        for key, tile in self.node.all_modules().items()}
        return self.matched


def trial_children(context, cid, children):
    """Select exactly the terminal names referenced by this parent."""
    contacts = defaultdict(dict)
    for link in context.links_by_cluster[cid]:
        for end in (link["source"], link["sink"]):
            if end["cluster"] != cid:
                contacts[end["cluster"]][end["terminal_id"]] = None
    return tuple(_Trial(child, contacts[child.cluster_id]) for child in children)


def _move_owned(node, delta, matched, parent=None):
    """Consume the worker's private subtree a tile at a time after selection."""
    move = lambda p: p.offset(delta.x, delta.y, delta.z)
    for key, tile in node.modules.items():
        selected = matched.pop(key, tile)
        node.modules[key] = base.translate_tile(selected, delta) if delta != _ZERO else selected
    if delta != _ZERO:
        for key, tile in node.facade_modules.items():
            node.facade_modules[key] = base.translate_tile(tile, delta)
        node.bounds = Box(move(node.bounds.min), move(node.bounds.max))
        node.exposed_ports = {key: move(p) for key, p in node.exposed_ports.items()}
    # Every ancestor already lists every descendant contact. Reuse the
    # immutable coordinates instead of building a copy per nesting level.
    for name in ("terminals", "ports", "shared_contacts", "facade_contacts"):
        table = getattr(node, name)
        inherited = getattr(parent, name) if parent is not None else None
        record = name.endswith("contacts")
        for key, value in table.items():
            if inherited is None:
                if delta != _ZERO:
                    table[key] = dict(value, position=move(value["position"])) if record else move(value)
            else:
                other = inherited[key]
                if record:
                    same = (value if delta == _ZERO else dict(value, position=move(value["position"]))) == other
                else:
                    same = (value if delta == _ZERO else move(value)) == other
                if not same:
                    raise base.PlacementError("child contact differs from its ancestor inventory")
                table[key] = other
    for child in node.children:
        _move_owned(child, delta, matched, node)


def finish_parent(node):
    """Commit the winning offsets. No trial object is retained or serialized."""
    for trial in node.children:
        if not isinstance(trial, _Trial):
            raise TypeError("deferred placement requires private child trials")
        _move_owned(trial.node, trial.delta, trial.matched)
        if trial.matched or trial.node.bounds != trial.bounds or trial.node.exposed_ports != trial.exposed_ports:
            raise base.PlacementError("materialized child differs from the checked placement")
        if any(trial.node.terminals[k] != p for k, p in trial.terminals.items()):
            raise base.PlacementError("materialized terminal differs from the checked placement")
    node.children = tuple(trial.node for trial in node.children)
    for name in ("terminals", "ports", "shared_contacts", "facade_contacts"):
        merged = {}
        for child in node.children:
            merged.update(getattr(child, name))
        merged.update(getattr(node, name))
        setattr(node, name, merged)
    return node
