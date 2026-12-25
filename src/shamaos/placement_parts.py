"""Place independent complete subtrees from a checked partition plan.

Only place_saved_plan can accept a complete component. These small jobs
preserve original IDs, cut links and height reservations for that final pass.
"""
from __future__ import annotations

from collections import defaultdict
from functools import partial
from pathlib import Path
import json
import pickle

from . import bounded_checkpoint as checkpoint, placement_restart as restart
from .hardware import bounded_facade as facade
from .hardware.local_router import shorten_data_branches


def _groups(plan, limit, retained):
    clusters = {c["id"]: c for c in plan["clusters"]}
    routed = {d["cluster_id"] for d in plan["routing_domains"]}
    for row in plan["clusters"]:
        if row["port_ids"]:
            ancestor = row["parent"]
            while ancestor is not None:
                routed.add(ancestor)
                ancestor = clusters[ancestor]["parent"]
    counts, ceilings, protected = {}, {}, set()
    for key in retained:
        if key not in clusters:
            raise ValueError("unknown retained root")
        parent = clusters[key]["parent"]
        while parent is not None:
            if parent in retained:
                raise ValueError("overlapping retained roots")
            protected.add(parent)
            parent = clusters[parent]["parent"]

    def measure(key, ceiling):
        ceilings[key] = ceiling
        below = ceiling - (18 if key in routed else 0)
        counts[key] = sum(measure(c, below) for c in clusters[key]["children"]) or 1
        return counts[key]

    root = plan["root_cluster"]
    measure(root, 285)
    groups = {}
    owners = {}

    def assign(key, group=None):
        if key in retained:
            return
        if group is None and key not in protected and counts[key] <= limit:
            group = key
            groups[group] = {"ceiling": ceilings[key], "leaves": counts[key], "ids": []}
        if group is not None:
            groups[group]["ids"].append(key)
            owners[key] = group
        for child in clusters[key]["children"]:
            assign(child, group)

    assign(root)
    saved = sum(counts[key] for key in retained)
    if saved + sum(g["leaves"] for g in groups.values()) != counts[root]:
        raise ValueError("subtree split lost a leaf")
    return groups, owners, saved


def _project(plan, limit, retained):
    groups, owners, saved = _groups(plan, limit, retained)
    clusters = {c["id"]: c for c in plan["clusters"]}
    entities = {e["id"]: e for e in plan["entities"]}
    leaves = plan["entity_leaf"]
    signals, constants, domains = defaultdict(list), defaultdict(list), defaultdict(list)
    clocks, clock_ports = set(), set()
    # One traversal of each original list retains deterministic planner order.
    for signal in plan["signals"]:
        source = signal["source"]["entity"]
        touched = {owners.get(leaves[source])}
        touched.update(owners.get(leaves[sink["entity"]]) for sink in signal["sinks"])
        if any(sink["pin"] == "C" for sink in signal["sinks"]):
            clocks.add(signal["bit"])
            clock_ports.update(end["entity"] for end in (signal["source"], *signal["sinks"])
                               if entities[end["entity"]]["kind"] == "port")
        for key in touched:
            if key is not None:
                signals[key].append(signal)
    for constant in plan["constants"]:
        key = owners.get(leaves[constant["endpoint"]["entity"]])
        if key is not None:
            constants[key].append(constant)
    for domain in plan["routing_domains"]:
        key = owners.get(domain["cluster_id"])
        if key is not None:
            domains[key].append(domain)
    allocation = plan.get("prefix_allocation")
    parents = {p["cluster_id"]: p for p in allocation["parents"]} if allocation else {}
    for key, group in groups.items():
        ids = set(group["ids"])
        local = {i for c in ids for field in ("cell_ids", "port_ids") for i in clusters[c][field]}
        referenced = local.copy()
        records = []
        for signal in signals.pop(key, ()):
            referenced.add(signal["source"]["entity"])
            # An outside driver remains the true source. The crossing wire
            # carries its name and direction at the boundary of this subtree.
            # Global directed_links and domain_segments describe every other
            # job on high-fanout nets too. They remain in the audited bundle.
            # The worker reads its own domains and the crossing contacts below.
            records.append(dict(bit=signal["bit"], source=signal["source"],
                sinks=[end for end in signal["sinks"] if end["entity"] in local],
                boundary_links=[link for link in signal["boundary_links"]
                                if link["source"]["cluster"] in ids or link["sink"]["cluster"] in ids]))
        ancestry = ids.copy()
        for i in referenced:
            if entities[i]["kind"] == "port":
                ancestor = leaves[i]
                while ancestor is not None:
                    ancestry.add(ancestor)
                    ancestor = clusters[ancestor]["parent"]
        part = dict(root_cluster=plan["root_cluster"], budgets=plan["budgets"],
                    entities=[entities[i] for i in sorted(referenced)],
                    clusters=[clusters[i] for i in sorted(ancestry)],
                    entity_leaf={i: leaves[i] for i in sorted(referenced)},
                    signals=records, constants=constants.pop(key, []),
                    routing_domains=domains.pop(key, []))
        if allocation:
            part["prefix_allocation"] = dict(allocation,
                parents=[parents[i] for i in sorted(ids) if i in parents])
        yield key, saved, dict(plan=part, cluster=key, leaves=group["leaves"], ceiling=group["ceiling"],
                               clock_bits=clocks, clock_ports=clock_ports)


def split_plan(*, mapped, mapped_sha256, top, bundle, bundle_sha256, directory,
               max_leaves=64, retained=(), reserve_bytes=8 << 30, progress=None):
    """Publish per-group inputs from the full fresh graph, skipping known roots."""
    if type(max_leaves) is not int or max_leaves < 1:
        raise ValueError("group size must be a positive integer")
    directory = Path(directory).resolve()
    index = directory / "parts.json"
    with checkpoint.serial_lease(), restart._writer_lock(directory):
        if index.exists():
            raise FileExistsError("placement jobs already published")
        restart._check_space(directory, reserve_bytes)
        graph, plan = restart.load_plan(mapped, mapped_sha256, top, bundle, bundle_sha256)
        del graph
        if progress:
            progress("plan", summary=plan["summary"])
        retained = set(retained)
        report = dict(top=top, map_sha256=mapped_sha256, plan_sha256=bundle_sha256,
                      retained=sorted(retained), total=plan["summary"]["leaf_clusters"],
                      emitter_pins=checkpoint.emitter_source_pins(), jobs={})
        for cid, saved, request in _project(plan, max_leaves, retained):
            path = directory / f"input-{cid}.pickle"
            restart._publish(path, lambda stream: pickle.dump(request, stream, protocol=5), reserve_bytes)
            report["jobs"][str(cid)] = dict(path=str(path), sha256=checkpoint.sha(path),
                                           leaves=request["leaves"], ceiling=request["ceiling"])
        if not report["jobs"]:
            raise ValueError("no missing subtrees")
        report["saved"] = saved
        checkpoint.verify_files(checkpoint.BOOT_SOURCES)
        checkpoint.verify_files({str(mapped): mapped_sha256, str(bundle): bundle_sha256})
        restart._save_json(index, report, reserve_bytes)
        return report


def place_job(index, digest, cid, directory, *, shorter_row=False, stacked_logic=False,
              clock_only_padding=False, group_port_nets=False, reserve_bytes=8 << 30, progress=None):
    """Build one assigned subtree and freshly replay its local clock contacts."""
    directory = Path(directory).resolve()
    options = dict(shorter_row=shorter_row, stacked_logic=stacked_logic,
                   clock_only_padding=clock_only_padding, group_port_nets=group_port_nets)
    if any(type(x) is not bool for x in options.values()):
        raise ValueError("placement switches must be boolean")
    with checkpoint.serial_lease(), restart._writer_lock(directory):
        target = directory / f"subtree-{cid}.pickle"
        receipt = directory / f"subtree-{cid}.json"
        if receipt.exists():
            raise FileExistsError("subtree already published")
        with checkpoint.checked_stream(index, digest) as stream:
            manifest = json.load(stream)
        checkpoint.verify_producer(manifest["emitter_pins"])
        record = manifest["jobs"][str(cid)]
        request = restart._read(record["path"], record["sha256"], restart._PlanReader)
        if (request["cluster"] != cid or request["leaves"] != record["leaves"]
                or request["ceiling"] != record["ceiling"]):
            raise ValueError("job identity changed")
        context = facade._Context(request["plan"], -61, 285)
        context.compact_routes = True
        context.group_port_nets = group_port_nets
        context.clock_only_padding = clock_only_padding
        context.finalize_tracks = partial(shorten_data_branches, clock_bits=request["clock_bits"],
                                          clock_port_entities=request["clock_ports"])
        count = 0

        def build(key, ceiling):
            nonlocal count
            restart._check_space(directory, reserve_bytes)
            children = context.clusters[key]["children"]
            if not children:
                count += 1
                return restart._leaf(context, key, ceiling)
            below = ceiling - context.route_height(key)
            ready = tuple(build(child, below) for child in children)
            return restart._join(context, key, ready, ceiling, shorter_row=shorter_row,
                                 stacked_logic=stacked_logic)

        node = build(cid, request["ceiling"])
        if count != request["leaves"]:
            raise ValueError("wrong number of leaves in placement job")
        restart._verify_subtree(context, node, cid, request["ceiling"])
        restart._publish(target, lambda out: checkpoint.GeometryWriter(out, protocol=5).dump(node),
                         reserve_bytes)
        report = dict(cluster=cid, leaves=count, blocks=node.unique_blocks, index_sha256=digest,
                      options=options, placement=dict(path=str(target), sha256=checkpoint.sha(target),
                                                     bytes=target.stat().st_size))
        checkpoint.verify_files(checkpoint.BOOT_SOURCES)
        checkpoint.verify_files({str(index): digest, record["path"]: record["sha256"]})
        restart._save_json(receipt, report, reserve_bytes)
        if progress:
            progress("subtree", receipt_sha256=checkpoint.sha(receipt), **report)
        return report


def join_jobs(index, digest, receipts, *, mapped, mapped_sha256, top, bundle, bundle_sha256,
              directory, retained=None, shorter_row=False, stacked_logic=False,
              clock_only_padding=False, group_port_nets=False, **kwargs):
    """Verify every worker receipt, then reconstruct and audit the original full hierarchy.

    Receipts maps a string cluster ID to (receipt path, pinned receipt digest).
    The caller must authenticate the separate retained roots and their producer.
    """
    with checkpoint.checked_stream(index, digest) as stream:
        manifest = json.load(stream)
    checkpoint.verify_producer(manifest["emitter_pins"])
    seeds = dict(retained or {})
    if (manifest["map_sha256"] != mapped_sha256 or manifest["plan_sha256"] != bundle_sha256
            or manifest["top"] != top or sorted(map(int, seeds)) != manifest["retained"]
            or set(receipts) != set(manifest["jobs"]) or seeds.keys() & receipts.keys()):
        raise ValueError("placement job coverage or mapped identity differs")
    options = dict(shorter_row=shorter_row, stacked_logic=stacked_logic,
                   clock_only_padding=clock_only_padding, group_port_nets=group_port_nets)
    count = manifest["saved"]
    for key, (path, pin) in receipts.items():
        with checkpoint.checked_stream(path, pin) as stream:
            result = json.load(stream)
        if (result["cluster"] != int(key) or result["index_sha256"] != digest
                or result["options"] != options or result["leaves"] != manifest["jobs"][key]["leaves"]):
            raise ValueError("subtree receipt does not match the placement request")
        count += result["leaves"]
        seeds[key] = result["placement"]
    if count != manifest["total"]:
        raise ValueError("placement did not account for every leaf")
    return restart.place_saved_plan(mapped=mapped, mapped_sha256=mapped_sha256, top=top,
        bundle=bundle, bundle_sha256=bundle_sha256, directory=directory, seeds=seeds, **options, **kwargs)
