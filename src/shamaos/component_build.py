"""Resumable placement of one mapped controller, ready for seal_placement.

Keep component.json under the builder's control. It is the local receipt for
the immutable plan and the last published frontier. Geometry and manifests
are inputs to the subsequent fresh seal, never evidence of runtime behavior.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import uuid4

from . import bounded_checkpoint as checkpoint, placement_restart as restart


def _json_digest(record):
    # Match restart._save_json so pins come from the producer's return value.
    return sha256((json.dumps(record, sort_keys=True, indent=2) + "\n").encode()).hexdigest()


def _checked_json(path, digest):
    with checkpoint.checked_stream(path, digest) as stream:
        return json.load(stream)


def _set_aside(path):
    """A worker can stop after publishing its file but before the receipt."""
    if path.exists():
        path.rename(path.with_name(f".interrupted-{path.name}-{uuid4().hex}"))


def _frontier(path, digest, identity):
    # Save the exact JSON bytes. Integer cluster keys sorted numerically by
    # the producer would sort lexically if parsed and re-encoded as strings.
    with checkpoint.checked_stream(path, digest) as stream:
        snapshot = stream.read().decode("utf-8")
    frontier = json.loads(snapshot)
    if (type(frontier) is not dict or frontier.get("identity") != identity
            or type(frontier.get("roots")) is not dict or not frontier["roots"]):
        raise ValueError("invalid component frontier identity or roots")
    for cid, root in frontier["roots"].items():
        if (not re.fullmatch(r"0|[1-9][0-9]*", cid) or type(root) is not dict
                or type(root.get("path")) is not str or type(root.get("bytes")) is not int
                or root["bytes"] < 1 or type(root.get("sha256")) is not str
                or not re.fullmatch("[0-9a-f]{64}", root["sha256"])):
            raise ValueError("invalid component frontier record")
        artifact = Path(root["path"])
        if (artifact.parent != path.parent or artifact.resolve() != artifact
                or not re.fullmatch(f"cluster-{cid}-[0-9a-f]{{32}}\\.pickle", artifact.name)
                or not artifact.is_file() or artifact.stat().st_size != root["bytes"]):
            raise ValueError("component artifact path or byte count changed")
    return frontier["roots"], snapshot


def place_component(mapped: Path, top: str, directory: Path, *, progress=None, reserve_bytes=8 << 30,
                    surface_y=-61, maximum_y=285, port_budget=None, stacked_logic=False,
                    compact_wiring=True, compact_io=True, packed_geometry=False,
                    group_port_nets=True, shorter_row=True, clock_only_padding=True, low_profile=False,
                    dense_logic=False, native_layout=False, localize=False, stacked_rows=False):
    """Return the pinned keyword arguments for seal_placement, excluding cache.

    Repeating this call with the same source, map and policy resumes an
    interrupted placement or verifies the completed files. Never import a
    bare frontier, infer a passing result from a file name, or unpickle a
    checkpoint here. The restart driver uses its restricted readers.
    """
    if (type(top) is not str or not top or type(reserve_bytes) is not int or reserve_bytes < 0
            or type(surface_y) is not int or type(maximum_y) is not int
            or not -64 <= surface_y < maximum_y <= 319
            or (port_budget is not None and (type(port_budget) is not int or not 1 <= port_budget <= 128))
            or any(type(flag) is not bool for flag in (stacked_logic, compact_wiring, compact_io,
                packed_geometry, group_port_nets, shorter_row, clock_only_padding, low_profile,
                dense_logic, native_layout, localize, stacked_rows)) or (native_layout and not dense_logic)
            or ((localize or stacked_rows) and not native_layout)):
        raise ValueError("invalid component placement policy")
    low_profile = low_profile or dense_logic
    mapped, directory = Path(mapped).resolve(), Path(directory).resolve()
    receipt = directory / "component.json"
    plan, work = directory / "plan", directory / "placement"
    bundle, metadata = plan / "graph-plan.pickle", plan / "plan.json"
    index, complete = work / "frontier.json", work / "complete.json"
    options = dict(surface_y=surface_y, maximum_y=maximum_y, shorter_row=shorter_row, stacked_logic=stacked_logic,
                   group_port_nets=group_port_nets, clock_only_padding=clock_only_padding, compact_wiring=compact_wiring,
                   compact_io=compact_io, packed_geometry=packed_geometry, low_profile=low_profile,
                   dense_logic=dense_logic, native_layout=native_layout, stacked_rows=stacked_rows)
    with restart._writer_lock(directory):
        if any(path.is_symlink() for path in (receipt, plan, work, bundle, metadata, index, complete)):
            raise ValueError("component build files must remain in their working directory")
        checkpoint.verify_loaded_sources()
        checkpoint.verify_files(checkpoint.BOOT_SOURCES)
        sources = {Path(p).relative_to(checkpoint.PACKAGE).as_posix(): v
                   for p, v in checkpoint.BOOT_SOURCES.items()}
        mapped_digest = checkpoint.sha(mapped)
        producer = checkpoint.emitter_source_pins()
        identity = dict(schema="shama-component-v1", top=top, map_sha256=mapped_digest,
                        source_sha256=_json_digest(sources), emitter_pins=producer,
                        port_budget=port_budget, options=options, localize=localize)
        state = dict(identity=identity, plan_sha256=None, metadata_sha256=None,
                     frontier_sha256=None, frontier=None, complete_sha256=None)
        if receipt.exists():
            saved = json.loads(receipt.read_bytes())
            if (type(saved) is not dict or saved.keys() != state.keys()
                    or _json_digest(saved["identity"]) != _json_digest(identity)):
                raise ValueError("component source, map or policy changed")
            state = saved
        else:
            if plan.exists() or work.exists():
                raise ValueError("existing component data requires a trusted receipt")
            restart._save_json(receipt, state, reserve_bytes)

        if state["plan_sha256"] is None:
            if any(state[key] is not None for key in ("metadata_sha256", "frontier_sha256",
                                                       "frontier", "complete_sha256")):
                raise ValueError("component receipt has no plan for its saved data")
            _set_aside(plan)
            record = restart.prepare_plan(mapped, mapped_digest, top, plan,
                                          reserve_bytes=reserve_bytes, port_budget=port_budget,
                                          dense_groups=dense_logic, localize=localize)
            state.update(plan_sha256=record["plan_sha256"], metadata_sha256=_json_digest(record))
            checkpoint.verify_files({metadata: state["metadata_sha256"]})
            restart._save_json(receipt, state, reserve_bytes)
        else:
            checkpoint.verify_files({metadata: state["metadata_sha256"], bundle: state["plan_sha256"]})

        frontier_identity = dict(schema="shama-placement-frontier-v1", top=top, map_sha256=mapped_digest,
                                 plan_sha256=state["plan_sha256"], emitter_pins=producer,
                                 **{k: v for k, v in options.items() if v is not False or k == "shorter_row"})
        if state["frontier_sha256"] is not None:
            # A later checkpoint can replace the index just before a crash.
            # Recover the previously committed index without trusting any
            # new path, digest or completion claim from that interrupted run.
            if state["complete_sha256"] is None and (
                    not index.is_file() or checkpoint.sha(index) != state["frontier_sha256"]):
                snapshot = state["frontier"]
                if type(snapshot) is not str or sha256(snapshot.encode()).hexdigest() != state["frontier_sha256"]:
                    raise ValueError("invalid saved component frontier")
                _set_aside(index)
                restart._publish(index, lambda stream: stream.write(snapshot.encode()), reserve_bytes)
            _frontier(index, state["frontier_sha256"], frontier_identity)
        elif state["complete_sha256"] is not None:
            raise ValueError("completed component has no pinned frontier")
        else:
            _set_aside(index)

        def event(stage, **fields):
            if stage == "checkpoint":
                digest = fields["frontier_sha256"]
                roots, snapshot = _frontier(index, digest, frontier_identity)
                root = roots.get(str(fields["cluster"]))
                if root != {k: fields[k] for k in ("path", "bytes", "sha256")}:
                    raise ValueError("frontier does not contain the published component checkpoint")
                state.update(frontier_sha256=digest, frontier=snapshot)
                # Commit before notifying the caller, including a stop request.
                restart._save_json(receipt, state, reserve_bytes)
            if progress is not None:
                progress(stage, **fields)

        resuming_complete = state["complete_sha256"] is not None
        if not resuming_complete:
            _set_aside(complete)
            report = restart.place_saved_plan(mapped=mapped, mapped_sha256=mapped_digest, top=top,
                bundle=bundle, bundle_sha256=state["plan_sha256"], directory=work, progress=event,
                reserve_bytes=reserve_bytes, resume_sha256=state["frontier_sha256"], **options)
        else:
            report = _checked_json(complete, state["complete_sha256"])
        roots, _ = _frontier(index, state["frontier_sha256"], frontier_identity)
        if (type(report) is not dict or report.get("identity") != frontier_identity or len(roots) != 1
                or report.get("placement") != next(iter(roots.values()))):
            raise ValueError("complete component does not match the final pinned root")
        placement = report["placement"]
        artifact = Path(placement["path"])
        if resuming_complete:
            checkpoint.verify_files({artifact: placement["sha256"]})
        else:
            # place_saved_plan already rechecked the map, bundle, producer
            # sources and root immediately before writing this report.
            state["complete_sha256"] = _json_digest(report)
            checkpoint.verify_files({complete: state["complete_sha256"]})
            restart._save_json(receipt, state, reserve_bytes)
        return dict(artifact=artifact, expected_sha256=placement["sha256"], mapped=mapped,
                    mapped_sha256=mapped_digest, graph_plan=bundle, graph_plan_sha256=state["plan_sha256"],
                    top=top, surface_y=surface_y, maximum_y=maximum_y, emitter_source_sha256=producer)
