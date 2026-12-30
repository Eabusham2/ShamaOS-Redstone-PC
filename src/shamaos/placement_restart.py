"""Restart a trusted local bounded placement from complete saved subtrees.

The map and plan are rechecked before reading geometry. Only the final full
partition audit establishes structural completion. No world is written.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, replace
from functools import partial
import argparse
import json
import os
from pathlib import Path
import pickle
import shutil
import tempfile
from uuid import uuid4

from . import bounded_checkpoint as checkpoint
from .bounded_system import BoundedPartition
from .hardware import bounded_facade as facade, partition_placement as placement
from .hardware.deferred_translation import finish_parent, trial_children
from .hardware.local_router import shorten_data_branches
from .hardware.local_router import ClockCapacityError
from .hardware.partition_planner import Endpoint, Graph, Signal, audit_plan, build_plan


class _PlanReader(pickle.Unpickler):
    def find_class(self, module, name):
        for cls in (Graph, Signal, Endpoint):
            if (module, name) == (cls.__module__, cls.__name__):
                return cls
        raise ValueError(f"unexpected class in graph and plan: {module}.{name}")


def _read(path, digest, reader):
    with checkpoint.checked_stream(path, digest) as stream:
        result = reader(stream).load()
        if stream.read(1):
            raise ValueError("trailing checkpoint data")
    return result


def load_plan(mapped, mapped_sha256, top, bundle, bundle_sha256):
    """Use the actual map as the authority, even for a relocated plan."""
    cached, plan = _read(bundle, bundle_sha256, _PlanReader)
    if type(cached) is not Graph or type(plan) is not dict:
        raise ValueError("expected a complete graph and plan bundle")
    del cached
    with checkpoint.checked_stream(mapped, mapped_sha256):
        graph = Graph.read(mapped, top)
    if graph.source["container_sha256"] != mapped_sha256:
        raise ValueError("map changed during graph construction")
    source = {**plan["source"], "path": graph.source["path"]}
    if source != graph.source:
        raise ValueError("plan and mapped source disagree")
    audit_plan(graph, plan)
    return graph, plan


def _check_space(directory, reserve, extra=0):
    if shutil.disk_usage(directory).free < reserve + extra:
        raise OSError("placement disk reserve reached")


def _publish(path, writer, reserve):
    """Flush data before publishing an immutable checkpoint or atomic index."""
    _check_space(path.parent, reserve)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".writing-", delete=False) as out:
        temporary = Path(out.name)
        try:
            class Sink:
                def write(self, data):
                    _check_space(path.parent, reserve, len(data))
                    return out.write(data)

            writer(Sink())
            out.flush()
            os.fsync(out.fileno())
            out.close()
            os.replace(temporary, path)
            if os.name != "nt":
                fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        finally:
            out.close()
            temporary.unlink(missing_ok=True)


def _save_json(path, value, reserve):
    data = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
    _publish(path, lambda stream: stream.write(data), reserve)


@contextmanager
def _writer_lock(directory):
    """Do not let another process replace the same in-progress frontier."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "writer.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _component_plan(graph, *, port_budget, dense_groups, localize=False):
    """Use the routed VRAM policy in both the generator and the controller check."""
    from .system_build import MEMORY_ADAPTERS

    return build_plan(graph, cell_budget=64, boundary_budget=128, domain_budget=128,
                      arity=4, shared_prefix_budget=4096, prefix_banks=None,
                      ports_at_root=True, facade=True, port_budget=port_budget,
                      dense_groups=dense_groups, inline_ports=dense_groups, localize=localize,
                      direct_bus=dense_groups and graph.source["top"] == MEMORY_ADAPTERS["u_vram"])


def locality_changes_map(mapped, top, *, port_budget):
    """Compare the actual assignments before allocating a second placement."""
    graph = Graph.read(mapped, top)
    if graph.cell_count <= 64:
        return False
    def assignment(localize):
        plan = _component_plan(graph, port_budget=port_budget, dense_groups=True, localize=localize)
        return plan["entity_leaf"]
    return assignment(False) != assignment(True)


def prepare_plan(mapped, mapped_sha256, top, directory, *, reserve_bytes=8 << 30, port_budget=None,
                 dense_groups=False, localize=False):
    """Save a separate complete plan with the production facade budgets."""
    if type(dense_groups) is not bool:
        raise ValueError("dense_groups must be a boolean")
    directory = Path(directory).resolve()
    bundle = directory / "graph-plan.pickle"
    metadata = directory / "plan.json"
    with checkpoint.serial_lease(), _writer_lock(directory):
        if bundle.exists() or metadata.exists():
            raise FileExistsError("plan destination already exists")
        _check_space(directory, reserve_bytes)
        with checkpoint.checked_stream(mapped, mapped_sha256):
            graph = Graph.read(mapped, top)
        if graph.source["container_sha256"] != mapped_sha256:
            raise ValueError("map changed during graph construction")
        plan = _component_plan(graph, port_budget=port_budget, dense_groups=dense_groups, localize=localize)
        audit_plan(graph, plan)
        _publish(bundle, lambda out: pickle.dump((graph, plan), out, protocol=5), reserve_bytes)
        checkpoint.verify_files(checkpoint.BOOT_SOURCES)
        checkpoint.verify_files({str(mapped): mapped_sha256})
        record = {"map_sha256": mapped_sha256, "plan_sha256": checkpoint.sha(bundle),
                  "top": top, "summary": plan["summary"], "budgets": plan["budgets"],
                  "emitter_pins": checkpoint.emitter_source_pins(), "port_budget": port_budget,
                  "dense_groups": dense_groups, "localize": localize}
        _save_json(metadata, record, reserve_bytes)
        return record


def _verify_subtree(context, node, cid, limit):
    """Reconstruct the planned subtree and replay clocks on fresh inventories."""
    if type(node) is not facade.EgressCluster or node.cluster_id != cid:
        raise ValueError("retained root identity mismatch")
    cells, ports, ids, counts = {}, set(), set(), Counter()
    stack = [node]
    while stack:
        item = stack.pop()
        key = item.cluster_id
        if key in ids or key not in context.clusters:
            raise ValueError("duplicate or unknown retained cluster")
        ids.add(key)
        planned = context.clusters[key]
        if sorted(c.cluster_id for c in item.children) != sorted(planned["children"]):
            raise ValueError("retained child inventory mismatch")
        stack.extend(item.children)
        keys = ({("domain", d["id"]) for d in context.domains[key]}
                if planned["children"] else {("leaf", key)})
        if set(item.modules) != keys:
            raise ValueError("retained module inventory mismatch")
        ports.update(planned["port_ids"])
        for entity in planned["cell_ids"]:
            spec = context.entities[entity]
            cells[spec["name"]] = spec["cell_type"]
        for bit, sinks in context.clock_sinks_by_leaf.get(key, {}).items():
            counts[bit] += len(sinks)
    if set(node.ports) != ports or set(node.exposed_ports) != ports:
        raise ValueError("retained port inventory mismatch")
    terminals = {end["terminal_id"] for key in ids for link in context.links_by_cluster[key]
                 for end in (link["source"], link["sink"]) if end["cluster"] in ids}
    if set(node.terminals) != terminals:
        raise ValueError("retained terminal inventory mismatch")
    if not context.minimum_y <= node.bounds.min.y <= node.bounds.max.y <= limit:
        raise ValueError("retained subtree lacks reserved routing height")
    modules = node.all_modules()
    for tile in modules.values():
        physical = tile.physical
        if tile.lower_bits:
            from .hardware.leaf_trunks import verify_lower_rows
            verify_lower_rows(tile)
            if tile.lower_bits.intersection(context.clock_signals):
                raise ValueError("a retained data plane carries a clock")
        if (physical.cell_types.keys() != physical.cell_origins.keys()
                or len(set(physical.cell_origins.values())) != len(physical.cell_origins)):
            raise ValueError("retained cell origins mismatch")
        for name, kind in physical.cell_types.items():
            if cells.pop(name, None) != kind:
                raise ValueError("unexpected or repeated native cell")
    if cells:
        raise ValueError("missing retained native cells")
    fresh = {key: replace(tile, overrides={}, clock_delays={}, _balanced_positions={})
             for key, tile in modules.items()}
    report = placement._balance_partition_clock_modules(
        context.plan, fresh, subtree=True, entities=context.entities)
    if {bit: entry["clock_leaves"] for bit, entry in report.items()} != dict(counts):
        raise ValueError("retained clock leaf inventory mismatch")
    for key, tile in modules.items():
        other = fresh[key]
        if (tile.overrides != other.overrides or tile.clock_delays != other.clock_delays
                or tile._balanced_positions != other._balanced_positions):
            raise ValueError("retained clock matching differs from fresh replay")
    if any(tile.overrides or tile.clock_delays or tile._balanced_positions
           for tile in node.all_facade_modules().values()):
        raise ValueError("unexpected clock overrides in retained facade")


def _stack_logic(context, cid, children, limit):
    """Try the actual vertical capacity before widening a logic-only parent."""
    if (any(child.exposed_ports for child in children)
            or context.prefix_options(cid).get("prefix_banks", 1) > 1):
        return None
    height = limit - context.route_height(cid)
    heights = sorted(child.bounds.size.y for child in children)
    if len(heights) < 2 or heights[0] + heights[1] + 4 > height - context.minimum_y + 1:
        return None
    try:
        packed, packing = placement._pack_children(children, minimum_y=context.minimum_y,
            maximum_y=height, horizontal_layout="compact", horizontal_gap=16,
            vertical_gap=4, align_south=True, row_gap=192)
        if packing["vertical_tiers"] > 1:
            node = facade._connect_parent(context, cid, packed, limit, dict(packing))
            facade._match_subtree(context, node)
            node.packing["stacked_logic"] = True
            return node
    except (placement.PlacementError, ClockCapacityError):
        # This candidate owns its translated children. The original children
        # are still available with their previous matching for normal retries.
        pass
    return None


def _join(context, cid, children, limit, *, shorter_row, stacked_logic):
    from .hardware.logic_compaction import fold_group

    if getattr(context, "stacked_rows", False):
        from .hardware.tiered_layout import dense_parent
        node = dense_parent(context,cid,children,limit)
        if node is not None:
            return node
    connect = partial(_connect_rows, context, cid, limit, shorter_row=shorter_row, stacked_logic=stacked_logic)
    return fold_group(context, children, connect)


def _connect_rows(context, cid, limit, children, *, shorter_row, stacked_logic):
    ready = trial_children(context, cid, children)
    def standard(ctx, key, group, ceiling):
        if stacked_logic:
            candidate = _stack_logic(ctx, key, group, ceiling)
            if candidate is not None:
                return candidate
        if shorter_row:
            return placement._parent_with_shorter_south_row(ctx, key, group, ceiling, fallback=facade._parent)
        return facade._parent(ctx, key, group, ceiling)
    if getattr(context, "compact_io", False) and cid == context.plan["root_cluster"]:
        from .hardware.io_compaction import try_compact_io
        parent = standard
        if getattr(context, "dense_logic", False) and getattr(context, "compact_wiring", False):
            from .hardware.logic_compaction import try_compact_logic
            # A port can now be a pin on a logic leaf. Compact mixed roots
            # with the same contact audit if a separate port row cannot win.
            if any(c.exposed_ports and c.terminals for c in ready):
                parent = partial(try_compact_logic, fallback=standard)
        node = try_compact_io(context, cid, ready, limit, fallback=parent)
    elif getattr(context, "compact_wiring", False):
        from .hardware.logic_compaction import try_compact_logic
        node = try_compact_logic(context, cid, ready, limit, fallback=standard)
    else:
        node = standard(context, cid, ready, limit)
    return finish_parent(node)


def _leaf(context, cid, limit):
    if getattr(context, "stacked_rows", False):
        from .hardware.tiered_layout import dense_row
        row = dense_row(context,cid,limit)
        if row is not None:
            return row
    leaf = placement._leaf(context, cid, finalize_tracks=context.finalize_tracks)
    from .hardware.logic_compaction import fold_root_leaf
    node = fold_root_leaf(context, facade.EgressCluster(**vars(leaf), exposed_ports=dict(leaf.ports)))
    if node.bounds.max.y > limit:
        raise placement.PlacementError("insufficient reserved leaf height")
    return node


def place_saved_plan(*, mapped, mapped_sha256, top, bundle, bundle_sha256, directory,
                     checkpoint_leaves=128, reserve_bytes=8 << 30, progress=None,
                     resume_sha256=None, seeds=None, shorter_row=False, stacked_logic=False,
                     clock_only_padding=False, group_port_nets=False, compact_wiring=False,
                     compact_io=False, surface_y=-61, maximum_y=285, packed_geometry=False,
                     low_profile=False, dense_logic=False, native_layout=False, stacked_rows=False):
    """Place one full trusted map. Retain siblings on disk until their parent needs them.

    A caller importing prior producer data must authenticate its source,
    map, plan and per-root records independently. Resuming an existing run
    requires the previous frontier digest, never a caller-supplied pass label.
    """
    if (type(checkpoint_leaves) is not int or checkpoint_leaves < 1
            or type(reserve_bytes) is not int or reserve_bytes < 0
            or type(surface_y) is not int or type(maximum_y) is not int
            or not -64 <= surface_y < maximum_y <= 319
            or any(type(flag) is not bool for flag in (shorter_row, stacked_logic, clock_only_padding,
                                                        group_port_nets, compact_wiring, compact_io,
                                                        packed_geometry, low_profile, dense_logic, native_layout, stacked_rows))
            or (native_layout and not dense_logic) or (stacked_rows and not native_layout)):
        raise ValueError("invalid checkpoint policy")
    directory = Path(directory).resolve()
    with checkpoint.serial_lease(), _writer_lock(directory):
        return _place(mapped, mapped_sha256, top, bundle, bundle_sha256, directory,
                      checkpoint_leaves, reserve_bytes, progress, resume_sha256, seeds, shorter_row,
                      stacked_logic, clock_only_padding, group_port_nets, compact_wiring, compact_io,
                      surface_y, maximum_y, packed_geometry, low_profile or dense_logic, dense_logic, native_layout, stacked_rows)


def _routing_context(plan, surface_y, maximum_y, *, low_profile, dense_logic, compact_io,
                     compact_wiring, clock_only_padding, group_port_nets):
    """Share the same routing and clock policy with the in-memory controller check."""
    context = facade._Context(plan, surface_y, maximum_y)
    context.compact_routes = True
    context.low_profile = low_profile
    context.dense_leaves = dense_logic
    context.dense_logic = dense_logic
    context.compact_io = compact_io
    context.compact_wiring = compact_wiring
    context.clock_only_padding = clock_only_padding
    context.group_port_nets = group_port_nets
    from .hardware.track_compaction import compact_data_branches
    context.finalize_tracks = partial(compact_data_branches if compact_wiring else shorten_data_branches,
        clock_bits=set(context.clock_signals), clock_port_entities=context.clock_port_entities,
        **({"short_landings":True} if compact_wiring and low_profile else {}))
    return context


def _place(mapped, mapped_sha256, top, bundle, bundle_sha256, directory,
           checkpoint_leaves, reserve_bytes, progress, resume_sha256, seeds, shorter_row,
           stacked_logic, clock_only_padding, group_port_nets, compact_wiring, compact_io,
           surface_y, maximum_y, packed_geometry, low_profile, dense_logic, native_layout=False, stacked_rows=False):
    index = directory / "frontier.json"
    if (directory / "complete.json").exists():
        raise FileExistsError("complete result already exists")
    identity = {"schema": "shama-placement-frontier-v1", "top": top,
                "map_sha256": mapped_sha256, "plan_sha256": bundle_sha256,
                "emitter_pins": checkpoint.emitter_source_pins(),
                "surface_y": surface_y, "maximum_y": maximum_y, "shorter_row": shorter_row}
    if stacked_logic:
        identity["stacked_logic"] = True
    if clock_only_padding:
        identity["clock_only_padding"] = True
    if group_port_nets:
        identity["group_port_nets"] = True
    if compact_wiring:
        identity["compact_wiring"] = True
    if compact_io:
        identity["compact_io"] = True
    if packed_geometry:
        identity["packed_geometry"] = True
    if low_profile:
        identity["low_profile"] = True
    if dense_logic:
        identity["dense_logic"] = True
    if native_layout:
        identity["native_layout"] = True
    if stacked_rows:
        identity["stacked_rows"] = True
    _check_space(directory, reserve_bytes)
    if resume_sha256 is not None:
        if seeds is not None:
            raise ValueError("cannot combine a resume frontier with new seeds")
        with checkpoint.checked_stream(index, resume_sha256) as stream:
            previous = json.load(stream)
        if previous["identity"] != identity:
            raise ValueError("frontier source, plan, map or policy changed")
        seeds = previous["roots"]
    elif index.exists():
        raise ValueError("existing frontier requires an explicit resume digest")
    roots = {}
    for key, record in (seeds or {}).items():
        cid = int(key)
        if str(cid) != key or type(record["bytes"]) is not int or record["bytes"] < 1:
            raise ValueError("invalid root record")
        path = Path(record["path"])
        if not path.is_absolute() or path.stat().st_size != record["bytes"]:
            raise ValueError("seed path or byte count changed")
        if checkpoint.sha(path) != record["sha256"]:
            raise ValueError(f"pinned component file/source changed: {path}")
        roots[cid] = dict(record)

    def event(stage, **fields):
        if progress:
            progress(stage, **fields)

    graph, plan = load_plan(mapped, mapped_sha256, top, bundle, bundle_sha256)
    context = _routing_context(plan, surface_y, maximum_y, low_profile=low_profile,
        dense_logic=dense_logic, compact_io=compact_io, compact_wiring=compact_wiring,
        clock_only_padding=clock_only_padding, group_port_nets=group_port_nets)
    context.native_layout = native_layout
    context.stacked_rows = stacked_rows
    clusters = context.clusters
    root = plan["root_cluster"]
    counts, limits = {}, {}

    def measure(cid, limit):
        limits[cid] = limit
        below = limit - context.route_height(cid)
        counts[cid] = sum(measure(child, below) for child in clusters[cid]["children"]) or 1
        return counts[cid]

    measure(root, maximum_y)
    for cid in roots:
        if cid not in counts:
            raise ValueError("frontier names an unplanned cluster")
        parent = clusters[cid]["parent"]
        while parent is not None:
            if parent in roots:
                raise ValueError("frontier overlaps an ancestor")
            parent = clusters[parent]["parent"]
    event("plan", summary=plan["summary"], retained_roots=sorted(roots))

    def save(node):
        cid = node.cluster_id
        # Each immutable file gets a fresh name. Interruption can leave an
        # orphan, but can never invalidate the previously published index.
        path = directory / f"cluster-{cid}-{uuid4().hex}.pickle"
        from .geometry_archive import ChunkedWriter
        writer = ChunkedWriter if packed_geometry else checkpoint.GeometryWriter
        _publish(path, lambda out: writer(out, protocol=5).dump(node), reserve_bytes)
        record = {"path": str(path), "bytes": path.stat().st_size, "sha256": checkpoint.sha(path)}
        for saved in list(roots):
            ancestor = clusters[saved]["parent"]
            while ancestor is not None and ancestor != cid:
                ancestor = clusters[ancestor]["parent"]
            if ancestor == cid:
                del roots[saved]
        roots[cid] = record
        frontier = {"identity": identity, "roots": roots,
                    "saved_leaf_groups": sum(counts[key] for key in roots),
                    "total_leaf_groups": counts[root]}
        checkpoint.verify_files(checkpoint.BOOT_SOURCES)
        _save_json(index, frontier, reserve_bytes)
        event("checkpoint", cluster=cid, blocks=node.unique_blocks,
              saved=frontier["saved_leaf_groups"], total=counts[root],
              frontier_sha256=checkpoint.sha(index), **record)

    def restore(cid):
        record = roots[cid]
        reader = checkpoint.geometry_reader(record["bytes"], record["path"])
        node = _read(record["path"], record["sha256"], reader)
        _verify_subtree(context, node, cid, limits[cid])
        event("restored", cluster=cid, leaves=counts[cid], blocks=node.unique_blocks)
        return node

    def visit(cid):
        _check_space(directory, reserve_bytes)
        if cid in roots:
            return None
        children = clusters[cid]["children"]
        if children:
            # A checkpointed child returns no tree. Build all missing
            # siblings before reloading the large ones in their plan order.
            pending = [visit(child) for child in children]
            ready = tuple(node if node is not None else restore(child)
                          for child, node in zip(children, pending, strict=True))
            if counts[cid] >= checkpoint_leaves:
                event("connecting", cluster=cid, leaves=counts[cid])
            node = _join(context, cid, ready, limits[cid], shorter_row=shorter_row,
                         stacked_logic=stacked_logic)
            del pending, ready
        else:
            node = _leaf(context, cid, limits[cid])
        event("placed", cluster=cid, leaves=counts[cid], blocks=node.unique_blocks)
        if cid == root or counts[cid] >= checkpoint_leaves:
            save(node)
            if cid != root:
                return None
        return node

    placed = visit(root)
    if placed is None:
        placed = restore(root)
    if set(roots) != {root}:
        raise ValueError("unconsumed frontier roots")
    part = BoundedPartition(graph, plan, placed, surface_y, maximum_y)
    part.audit()
    checkpoint.verify_files(checkpoint.BOOT_SOURCES)
    checkpoint.verify_files({str(mapped): mapped_sha256, str(bundle): bundle_sha256,
                             roots[root]["path"]: roots[root]["sha256"]})
    report = {"identity": identity, "placement": roots[root], "plan_summary": plan["summary"],
              "bounds": asdict(part.bounds), "recursive_unique_blocks": placed.unique_blocks,
              "manifest": part.manifest(), "native_timing_verified": False,
              "whole_machine_verified": False}
    _save_json(directory / "complete.json", report, reserve_bytes)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("plan", "place"))
    parser.add_argument("mapped", type=Path)
    parser.add_argument("directory", type=Path, help="Persistent local directory for one component")
    parser.add_argument("--top", required=True)
    parser.add_argument("--map-sha256", required=True)
    parser.add_argument("--plan-sha256", help="Required for place, from the trusted plan run")
    parser.add_argument("--resume-sha256", help="Digest of the last saved frontier.json")
    parser.add_argument("--shorter-row", action="store_true", help="Try a checked south row first")
    parser.add_argument("--port-budget", type=int, help="Maximum bits per I/O-only leaf during planning")
    parser.add_argument("--stacked-logic", action="store_true", help="Try vertical logic packing first")
    parser.add_argument("--clock-only-padding", action="store_true", help="Avoid stretching unrelated data wires")
    parser.add_argument("--group-port-nets", action="store_true", help="Place related I/O-only contacts together")
    parser.add_argument("--compact-wiring", action="store_true", help="Reuse data tracks without moving clocks")
    parser.add_argument("--compact-io", action="store_true", help="Compare pin-aligned I/O and ordinary layouts")
    parser.add_argument("--low-profile", action="store_true", help="Use raised contacts and twelve-block routing levels")
    parser.add_argument("--dense-logic", action="store_true",
                        help="Group by connected signals in plan and use compact leaves and parent routes in place")
    args = parser.parse_args(argv)
    if args.operation == "plan":
        if (args.plan_sha256 or args.resume_sha256 or args.shorter_row or args.stacked_logic
                or args.clock_only_padding or args.group_port_nets or args.compact_wiring or args.compact_io
                or args.low_profile):
            parser.error("plan does not take placement options")
        report = prepare_plan(args.mapped, args.map_sha256, args.top, args.directory, port_budget=args.port_budget,
                              dense_groups=args.dense_logic)
    else:
        if args.port_budget is not None:
            parser.error("the plan already fixes the I/O grouping")
        if not args.plan_sha256:
            parser.error("place requires --plan-sha256")

        def log(stage, **fields):
            if stage != "placed" or fields["cluster"] % 50 == 0:
                print(json.dumps({"stage": stage, **fields}), flush=True)

        report = place_saved_plan(mapped=args.mapped, mapped_sha256=args.map_sha256, top=args.top,
            bundle=args.directory / "graph-plan.pickle", bundle_sha256=args.plan_sha256,
            directory=args.directory / "placement", progress=log,
            resume_sha256=args.resume_sha256, shorter_row=args.shorter_row,
            stacked_logic=args.stacked_logic, clock_only_padding=args.clock_only_padding,
            group_port_nets=args.group_port_nets, compact_io=args.compact_io,
            compact_wiring=args.compact_wiring, low_profile=args.low_profile,
            dense_logic=args.dense_logic)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
