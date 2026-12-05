"""File-chain-bound continuation of a verified occupied physical input save.

No engine, caller state seed, PID claim or complete-machine acceptance is
created here. A checked native replay epoch remains process-unqualified.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import os
import tempfile

from . import native_input_lifecycle as life


def _retain_opening(openings, path, identity):
    """The first opening owns an aliased path; later roles cannot replace it."""
    if path in openings and openings[path] != identity:
        raise ValueError("replay opening identity changed for an aliased path")
    openings.setdefault(path, identity)


def _opened_file(path, *, expected=None, limit=None):
    path = Path(path).resolve(strict=True)
    identity = life._signature(path)
    record = life._file_record(path, sha256=None if expected is None else expected["sha256"],
        size=None if expected is None else expected["bytes"], limit=limit)
    if life._signature(path) != identity:
        raise ValueError("replay file identity changed while opening")
    return record, identity


def _write_canonical_new(path, raw, *, limit):
    """Expected bytes precede publication; the opening FD owns the identity."""
    path = Path(path).resolve()
    if len(raw) > limit:
        raise ValueError("replay output exceeds its bounded size")
    expected = {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    with path.open("xb") as stream:
        opened = os.fstat(stream.fileno())
        if stream.write(raw) != len(raw):
            raise OSError("incomplete replay output write")
        stream.flush()
        os.fsync(stream.fileno())
        info = os.fstat(stream.fileno())
        descriptor_identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino) or info.st_size != len(raw):
            raise ValueError("replay output opening identity changed")
        # Windows 3.12 can expose change time through fstat and creation time
        # through stat. Compare the shared fields across APIs, then retain and
        # recheck each API's complete snapshot, including its own ctime.
        identity = life._signature(path)
        if path.is_symlink() or identity[:-1] != descriptor_identity[:-1]:
            raise ValueError("replay output was replaced during publication")
        info = os.fstat(stream.fileno())
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != descriptor_identity:
            raise ValueError("replay output descriptor identity changed during publication")
    if path.is_symlink() or life._signature(path) != identity:
        raise ValueError("replay output was replaced during publication")
    return expected, identity


def _replay_vectors(state, saved_raw):
    """Reference-only continuation; production derives both arguments from files."""
    model, vectors = life.InputQueue.from_physical_state(state), []

    def edge(label, **changes):
        raw = dict(reset=False, rows=0, cols=0, controller=0, ack=False, payload=0) | changes
        observed = model.edge(**raw)
        vectors.append(life.InputEpoch(label, **raw, observed=observed, state=dict(model.state)))

    held = {"reset": bool(saved_raw["rst"]), "rows": saved_raw["kb_rows"], "cols": saved_raw["kb_cols"],
            "controller": saved_raw["controller"], "ack": bool(saved_raw["event_ack"]), "payload": saved_raw["event_ack_data"]}
    if held["reset"]:
        raise ValueError("occupied continuation cannot begin with asserted saved reset")
    edge("saved-pipeline-first", **held)
    edge("saved-held-ack", **held)
    edge("saved-held-changed-payload", **(held | {"payload": 0x3ffffef, "ack": True}))
    edge("ack-release")
    payload = model.records[0] if model.records else 0x4101
    edge("exact-preserved-ack", ack=True, payload=payload)
    edge("held-preserved-ack", ack=True, payload=payload)
    edge("release")
    edge("urgent-eleven", controller=0x3ff, rows=1, cols=1)
    edge("release")
    while model.records:
        payload = model.records[-1]
        edge("drain-survivor", ack=True, payload=payload)
        edge("release")
    edge("stale-preserved-ack", ack=True, payload=payload)
    edge("release")
    for diagonal in range(8):
        edge("matrix-or-shift", rows=1 << diagonal, cols=1 << diagonal)
        edge("release")
    edge("malformed-ack", ack=True, payload=0x3ffffef)
    edge("release")
    edge("controller-all", controller=0x3ff)
    edge("release")
    edge("urgent-payload-ack", ack=True, payload=(0x3ff << 16) | 0x18)
    edge("release")
    edge("late-reset", reset=True)
    for _ in range(3):
        edge("final-empty")
    return tuple(vectors)


def _saved_levels(binding, terminal):
    return {label: terminal[label.replace("input_port_", "input_actuator_", 1)] for label in binding["actuators"]}


def _raw_levels(binding, levels):
    return {port: sum(int(levels[label]) << bit for bit, label in enumerate(binding["port_labels"][port]))
            for port in life.INPUT_WIDTHS if port != "clk"}


def _same_export_body(left, right):
    """Save paths/region serialization may differ; level and full body cannot."""
    with Path(left).open("rb") as first, Path(right).open("rb") as second:
        headers = []
        for stream in (first, second):
            line = stream.readline(2 * 1024**2 + 1)
            if len(line) > 2 * 1024**2 or not line.endswith(b"\n"):
                raise ValueError("replay export header is incomplete or oversized")
            header = json.loads(line)
            headers.append({"schema": header["schema"], "surface_y": header["surface_y"],
                **{key: header["source"][key] for key in ("level_dat_sha256", "data_version", "saved_native_pending_ticks")}})
        if not life._exact_json(*headers):
            raise ValueError("reopened level/source configuration differs from the verified snapshot")
        while True:
            a, b = first.read(1 << 20), second.read(1 << 20)
            if a != b:
                raise ValueError("reopened save/export differs from the verified snapshot contents")
            if not a:
                break


def _chain(predecessor_contract, predecessor_result, restore_receipt):
    """Recompute the predecessor and restore, never authorize a receipt label."""
    pins, identities = {}, {}
    for name, path in (("contract", predecessor_contract), ("result", predecessor_result), ("restore", restore_receipt)):
        pins[name], identity = _opened_file(path, limit=8 * 1024**2)
        _retain_opening(identities, pins[name]["path"], identity)
    contract, receipt = life._read_json(pins["contract"]), life._read_json(pins["restore"], limit=8 * 1024**2)
    required_files = {"source", "mapped", "oracle", "placement_result", "placement", "register_pins", "world_stream", "scenario"}
    if (contract.get("schema") != "shama-full-input-native-lifecycle-v3" or contract.get("terminal_mode") != "occupied"
            or contract.get("input_source_sha256") != life.INPUT_SOURCE_SHA256 or contract.get("mapped_input_sha256") != life.INPUT_MAP_SHA256
            or contract.get("strict_gates") != life.GATES or contract.get("native_execution_verified") is not False
            or not isinstance(contract.get("files"), dict) or set(contract["files"]) != required_files
            or receipt.get("status") != "input-native-save-reopened-unqualified"
            or receipt.get("predecessor_native_epoch_verified") is not True
            or not life._exact_json(receipt.get("predecessor_contract"), pins["contract"])
            or not life._exact_json(receipt.get("predecessor_result"), pins["result"])
            or any(receipt.get(key) is not False for key in
                ("native_persistence_verified", "qualified_input_component", "whole_machine_verified", "native_acceptance"))):
        raise ValueError("replay requires the complete occupied predecessor and verified restore file chain")
    report = life._read_json(pins["result"])
    try:
        records = pins | {"world_stream": receipt["reopened_stream"]} | {
            "source:" + key: value for key, value in contract["files"].items()}
        records["snapshot"] = {key: report["snapshot"][key] for key in ("path", "sha256", "bytes")}
        records["trace"] = {key: report["trace_jsonl"][key] for key in ("path", "sha256", "bytes")}
        for pin in records.values():
            identity = life._signature(Path(pin["path"]))
            _retain_opening(identities, pin["path"], identity)
    except (KeyError, TypeError) as error:
        raise ValueError("replay predecessor/restore file chain is incomplete") from error
    predecessor = life.review_input_lifecycle(predecessor_contract, predecessor_result)
    world = Path(receipt["reopened_world"]).resolve(strict=True)
    world_pin, stamps = life._world_inventory_pin(world)
    if world_pin != receipt["reopened_world_inventory"]:
        raise ValueError("reopened save changed from the verified restore inventory")
    binding, _ = life.load_input_binding(contract["files"]["source"]["path"], contract["files"]["mapped"]["path"],
                                         contract["files"]["placement_result"]["path"])
    scenario = life._read_json(contract["files"]["scenario"], limit=8 * 1024**2)
    header = life._expected_trace_header(binding, scenario, source=contract["source"],
        stream_sha256=contract["files"]["world_stream"]["sha256"], scenario_sha256=contract["files"]["scenario"]["sha256"], runtime_pins=contract["runtime_pins"])
    terminal = life._input_snapshot_trace_terminal(binding, report, header)
    stream_pin = receipt["reopened_stream"]
    life._file_record(stream_pin["path"], sha256=stream_pin["sha256"], size=stream_pin["bytes"])
    verified_export = life._verify_world_source(stream_pin["path"], world)
    if not life._exact_json(verified_export, receipt["reopened_export"]):
        raise ValueError("replay's actual save/export differs from its restore receipt")
    with tempfile.TemporaryDirectory(prefix="shama-input-replay-chain-") as directory:
        fresh = life._restore_input_snapshot(binding, contract, report, header,
            destination=Path(directory) / "reference-world", world_stream_path=Path(directory) / "reference.jsonl")
        if (not life._exact_json(fresh["restore"], receipt["restore"])
                or fresh["snapshot"] != receipt["snapshot"] or predecessor["trace_sha256"] != receipt["predecessor_trace_sha256"]):
            raise ValueError("restore receipt does not describe the independently revalidated predecessor snapshot")
        _same_export_body(fresh["reopened_stream"]["path"], stream_pin["path"])
        extra = {"snapshot": fresh["snapshot"], "trace": fresh["predecessor_trace"]}
        if not life._exact_json(extra, {key: records[key] for key in extra}):
            raise ValueError("predecessor snapshot/trace pins changed during revalidation")
        if not life._exact_json(fresh["source_world_inventory"], receipt["source_world_inventory"]):
            raise ValueError("restore receipt original-world inventory differs from verified authority")
        original_world = fresh["_publication_guard"]["source_world"]
        original_pin = fresh["source_world_inventory"]
        original_stamps = fresh["_publication_guard"]["source_stamps"]
    state = life._saved_input_contact_states(contract["world_path"], world, binding, terminal)
    if not life._exact_json(state, receipt["restored_semantic_state"]) or state["count_storage"] == 0:
        raise ValueError("replay requires exact verified nonempty physical state")
    model = life.InputQueue.from_physical_state(state)
    if not model.state["count_storage"] or terminal[binding["port_labels"]["clk"][0]]:
        raise ValueError("replay requires a saved occupied low-clock boundary")
    levels = _saved_levels(binding, terminal)
    context = {"pins": pins, "binding": binding, "world": str(world), "world_pin": world_pin, "stamps": stamps,
            "original_world": original_world, "original_pin": original_pin, "original_stamps": original_stamps,
            "stream": stream_pin, "export": verified_export, "state": state, "terminal": terminal, "levels": levels,
            "records": records, "identities": identities}
    _check_chain(context)
    return context


def _guard_files(context, records=None, identities=None):
    combined = dict(context["records"])
    openings = dict(context["identities"])
    for name, pin in (records or {}).items():
        if name in combined and not life._exact_json(combined[name], pin):
            raise ValueError("conflicting replay file pins")
        combined[name] = pin
    for path, identity in (identities or {}).items():
        _retain_opening(openings, path, identity)
    return combined, openings


def _final_chain_pass(context, *, records=None, identities=None):
    """Close BOTH world inventories and ALL identities after substantive work."""
    combined, openings = _guard_files(context, records, identities)
    for path, stamps in ((context["original_world"], context["original_stamps"]), (context["world"], context["stamps"])):
        if life._world_identity_stamps(path) != stamps:
            raise ValueError("replay world inventory/identity changed during later verification")
    for pin in combined.values():
        if life._signature(Path(pin["path"])) != openings[pin["path"]]:
            raise ValueError("replay file identity changed during later verification")


def _check_chain(context, *, records=None, identities=None):
    combined, _ = _guard_files(context, records, identities)
    life._check_world_inventory_pin(context["original_world"], context["original_pin"], context["original_stamps"])
    life._check_world_inventory_pin(context["world"], context["world_pin"], context["stamps"])
    for pin in combined.values():
        life._file_record(pin["path"], sha256=pin["sha256"], size=pin["bytes"])
    _final_chain_pass(context, records=records, identities=identities)


def _scenario(context, *, runtime_pins, public_probe_offset_rt, lead_in_rt, tail_rt):
    life._validate_runtime_pins(runtime_pins, runtime_pins["requested_backend"])
    vectors = _replay_vectors(context["state"], _raw_levels(context["binding"], context["levels"]))
    scenario = life._build_input_scene(context["binding"], vectors, public_probe_offset_rt=public_probe_offset_rt,
        lead_in_rt=lead_in_rt, tail_rt=tail_rt, backend=runtime_pins["requested_backend"], terminal_mode="replay",
        initial_levels=context["levels"], initial_contacts=context["terminal"])
    scenario["shama_input_lifecycle"].update(schema="shama-input-replay-stimulus-v1",
        saved_state_sha256=life._json_sha(context["state"]), process_independence_verified=False)
    return scenario, vectors


def prepare_input_replay(predecessor_contract, predecessor_result, restore_receipt, *, runtime_pins,
                          scenario_path, contract_path, public_probe_offset_rt, lead_in_rt=140, tail_rt=2100):
    """Prepare continuation only from independently revalidated file evidence."""
    if any(os.path.lexists(path) for path in (scenario_path, contract_path)):
        raise FileExistsError("replay scenario and contract must be new")
    oracle, oracle_identity = _opened_file(__file__, limit=256 * 1024)
    context = _chain(predecessor_contract, predecessor_result, restore_receipt)
    destinations = [Path(path).resolve() for path in (scenario_path, contract_path)]
    if len(set(destinations)) != 2 or any(path.is_relative_to(Path(world).resolve())
            for path in destinations for world in (context["original_world"], context["world"])):
        raise ValueError("replay outputs must be distinct and outside both immutable native worlds")
    owned, openings = {"replay:source": oracle}, {}
    _retain_opening(openings, oracle["path"], oracle_identity)
    scenario, vectors = _scenario(context, runtime_pins=runtime_pins, public_probe_offset_rt=public_probe_offset_rt,
                                   lead_in_rt=lead_in_rt, tail_rt=tail_rt)
    _check_chain(context, records=owned, identities=openings)
    scenario_pin, scenario_identity = _write_canonical_new(destinations[0], life._canonical(scenario)+b"\n", limit=8*1024**2)
    owned["replay:scenario"] = scenario_pin
    _retain_opening(openings, scenario_pin["path"], scenario_identity)
    contract = {"schema": "shama-input-replay-contract-v1", "predecessor": context["pins"],
        "scenario": scenario_pin, "replay_source": oracle,
        "runtime_pins": runtime_pins, "public_probe_offset_rt": public_probe_offset_rt,
        "lead_in_rt": lead_in_rt, "tail_rt": tail_rt, "initial_state": context["state"],
        "initial_contacts_sha256": life._json_sha(context["terminal"]), "world_stream": context["stream"],
        "strict_gates": dict(life.GATES), "process_independence_verified": False}
    contract_pin, contract_identity = _write_canonical_new(destinations[1], life._canonical(contract)+b"\n", limit=8*1024**2)
    owned["replay:contract"] = contract_pin
    _retain_opening(openings, contract_pin["path"], contract_identity)
    _check_chain(context, records=owned, identities=openings)
    _final_chain_pass(context, records=owned, identities=openings)
    return {"status": "prepared-input-replay-not-executed", "epochs": len(vectors),
            "contract": contract_pin, "scenario": scenario_pin, "world_stream": context["stream"],
            "native_persistence_verified": False, "process_independence_verified": False,
            "qualified_input_component": False, "whole_machine_verified": False, "release_qualified": False}


def review_input_replay(contract_path, result_path):
    """Check reopened state and native epochs; no process independence is inferred."""
    from .mchprs_trace import TraceReader
    pin, identity = _opened_file(contract_path, limit=8 * 1024**2)
    owned, openings = {"replay:contract": pin}, {}
    _retain_opening(openings, pin["path"], identity)
    contract = life._read_json(pin, limit=8 * 1024**2)
    if (contract.get("schema") != "shama-input-replay-contract-v1" or contract.get("strict_gates") != life.GATES
            or contract.get("process_independence_verified") is not False):
        raise ValueError("unsupported or incomplete replay evidence contract")
    result_pin, identity = _opened_file(result_path, limit=4 * 1024**2)
    owned["replay:result"] = result_pin
    _retain_opening(openings, result_pin["path"], identity)
    opening_report = life._read_json(result_pin)
    try:
        descriptors = {"replay:scenario": contract["scenario"], "replay:source": contract["replay_source"],
            "replay:trace": {key: opening_report["trace_jsonl"][key] for key in ("path", "sha256", "bytes")}}
        for name, descriptor in descriptors.items():
            record, identity = _opened_file(descriptor["path"], expected=descriptor)
            if not life._exact_json(record, descriptor):
                raise ValueError("replay file path/pin changed from its declared authority")
            owned[name] = record
            _retain_opening(openings, record["path"], identity)
    except (KeyError, TypeError) as error:
        raise ValueError("replay contract/result lacks complete owned file pins") from error
    prior = contract["predecessor"]
    context = _chain(prior["contract"]["path"], prior["result"]["path"], prior["restore"]["path"])
    if (not life._exact_json(prior, context["pins"]) or not life._exact_json(contract["initial_state"], context["state"])
            or contract["initial_contacts_sha256"] != life._json_sha(context["terminal"])
            or contract["world_stream"] != context["stream"]):
        raise ValueError("replay saved state or predecessor file chain was substituted")
    if contract["replay_source"] != life._file_record(__file__, limit=256 * 1024):
        raise ValueError("replay checker source differs from preparation")
    scenario, vectors = _scenario(context, runtime_pins=contract["runtime_pins"], public_probe_offset_rt=contract["public_probe_offset_rt"],
                                   lead_in_rt=contract["lead_in_rt"], tail_rt=contract["tail_rt"])
    actual_scenario = life._read_json(contract["scenario"], limit=8 * 1024**2)
    if not life._exact_json(scenario, actual_scenario):
        raise ValueError("replay stimulus/initial conditions changed")
    header = life._expected_trace_header(context["binding"], scenario, source=context["export"]["source"],
        stream_sha256=context["stream"]["sha256"], scenario_sha256=contract["scenario"]["sha256"], runtime_pins=contract["runtime_pins"])
    checked_result_pin, report = life._read_input_native_result(result_path, scenario=scenario, binding=context["binding"], header=header,
        runtime_pins=contract["runtime_pins"], verified_export=context["export"])
    if checked_result_pin != result_pin:
        raise ValueError("replay result changed from its opening content")
    trace = report["trace_jsonl"]
    with TraceReader(trace["path"], expected_sha256=trace["sha256"], expected_bytes=trace["bytes"], expected_header=header) as reader:
        checked = life._consume_verified_input_trace(reader, context["binding"], vectors, header,
            nominal_first_rise_rt=contract["lead_in_rt"]+36, actuator_steps=scenario["steps"],
            public_probe_offset_rt=contract["public_probe_offset_rt"], initial_contacts=context["terminal"],
            initial_state=context["state"], initial_levels=context["levels"], initial_hold_rt=contract["lead_in_rt"],
            expected_footer={key: report[key] for key in ("pending_ticks_after_scenario", "has_pending_ticks_after_scenario",
                "scheduled_ticks_total", "peak_pending_ticks", "compiler", "backend")})
        if checked["facade_dynamic_channels"] != 55:
            raise ValueError("complete replay must exercise all 55 original facade waveforms")
    receipt = checked | {"status": "input-replay-epoch-passed-process-unqualified", "native_replay_epoch_verified": True,
        "process_independence_verified": False, "native_persistence_verified": False,
        "qualified_input_component": False, "whole_machine_verified": False, "release_qualified": False,
        "contract_sha256": pin["sha256"], "result_sha256": result_pin["sha256"], "trace_sha256": trace["sha256"],
        "initial_state_sha256": life._json_sha(context["state"])}
    _check_chain(context, records=owned, identities=openings)
    _final_chain_pass(context, records=owned, identities=openings)
    return receipt
