"""Chronological FIFO oracle behind its declared one-raw-epoch capture bank."""
from pathlib import Path
import random
import shutil
import subprocess

import pytest

from shamaos.native_input_lifecycle import InputQueue as Queue, PRIORITY, universal

ROOT = Path(__file__).resolve().parents[1]


def write_cases(path, depth):
    rand = random.Random(0x4817 + depth)
    with path.open("w") as out:
        queue = Queue(depth, out)
        # Empty tail is not an eviction candidate. Files must never displace
        # the higher-priority Editor arriving with it, even at depth one.
        queue.edge(reset=True)
        for i in range(depth - 1):
            queue.type_key(i)
        queue.edge(controller=0x300)
        assert [r & 255 for r in queue.records if universal(r)] == ([0x18] if depth == 1 else [0x18, 0x19])
        assert queue.overflow
        queue.edge()  # Observe that complete captured transaction before reset.

        # Occupied ordinary/universal records in different positions, with
        # an optional exact ACK before each possible subset of urgent edges.
        for pattern in ("ordinary", "alternating", "universal"):
            for mask in range(16):
                for ack_position in (None, 0, depth // 2, depth - 1):
                    queue.edge(reset=True)
                    for i in range(depth):
                        if pattern == "universal" or (pattern == "alternating" and i % 2):
                            queue.press(6 + i % 4)
                        else:
                            queue.type_key(i)
                    assert len(queue.records) == depth and not queue.overflow
                    payload = queue.records[ack_position] if ack_position is not None else 0
                    queue.edge(controller=(mask << 6) | 0x30, rows=1, cols=2,
                               ack=ack_position is not None, payload=payload)
                    queue.edge(ack=True, payload=payload)
                    queue.edge(ack=True, payload=0x3ffffef)  # Changed data on held ACK.
                    queue.edge()

        # Reuse every physical slot repeatedly through fill, eviction, drain
        # and refill. Capacity-sized occupancies must not wrap the count.
        queue.edge(reset=True)
        for round_number in range(4):
            for i in range(depth):
                queue.type_key(i + round_number)
            queue.edge(controller=0x3ff, rows=1, cols=1)
            assert len(queue.records) == depth
            while queue.records:
                payload = queue.records[-1]
                queue.edge(ack=True, payload=payload)
                queue.edge()
        # Exercise overlapping edges, stale payloads, Shift, invalid chords,
        # acknowledgement reprioritization and reset on occupied states.
        history = []
        for _ in range(4000):
            if queue.records:
                history.append(rand.choice(queue.records))
                history = history[-16:]
            payload = rand.choice([*history, 0x3ffffef])
            rows, cols = rand.choice([(0, 0), (3, 3), (128, 128),
                                      (1 << rand.randrange(8), 1 << rand.randrange(8))])
            queue.edge(reset=rand.randrange(127) == 0, rows=rows, cols=cols,
                       controller=rand.randrange(1024), ack=bool(rand.randrange(2)), payload=payload)
        queue.edge()  # The final wire transaction must also reach the FIFO.
    return queue.edges


@pytest.mark.parametrize("depth", (1, 2, 3, 4, 16))
def test_full_fifo_keeps_admitted_universals_and_compacts_surviving_records(tmp_path, depth):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus Verilog required for physical input FIFO RTL transactions")
    vectors, binary = tmp_path / "vectors.hex", tmp_path / "fifo"
    edges = write_cases(vectors, depth)
    subprocess.run(["iverilog", "-g2012", "-I", str(ROOT / "rtl"), "-s", "input_eviction_tb", f"-Pinput_eviction_tb.DEPTH={depth}",
                    "-o", str(binary), str(ROOT / "rtl/shama_input.sv"), str(ROOT / "tests/rtl/input_eviction_tb.sv")],
                   check=True, capture_output=True, text=True, timeout=30)
    result = subprocess.run(["vvp", str(binary), f"+VECTORS={vectors}"], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"FIFO TRANSACTIONS PASS depth={depth} edges={edges}" in result.stdout


def test_native_input_uses_the_source_mapped_chronological_queue():
    """A native oracle must share the existing capture/ACK queue contract."""
    import importlib.util
    assert importlib.util.find_spec("shamaos.native_input_lifecycle") is not None
    from shamaos.native_input_lifecycle import InputQueue
    queue = InputQueue(16)
    assert queue.edge(reset=True) == 0
    assert queue.edge(rows=1, cols=1) == 0
    # A is admitted one physical capture after its raw matrix inputs.
    assert queue.edge() == (0x4101 << 37) | (1 << 28) | (0x4101 << 1) | 1
    assert queue.state["fifo[0]"] == 0x4101
    assert queue.state["fifo[15]"] == 0
    assert queue.state["capture_epoch"] == 0
    assert queue.state["prev_rows"] == queue.state["prev_cols"] == 1
    assert queue.state["count_storage"] == 3


def test_native_input_directed_vectors_cover_full_capacity_and_all_arrivals():
    from shamaos.native_input_lifecycle import input_lifecycle_vectors
    vectors = input_lifecycle_vectors()
    assert any(vector.label == "eleven-simultaneous" and vector.controller == 0x3ff
               and vector.rows == vector.cols == 1 for vector in vectors)
    assert any(vector.observed >> 28 & 255 == 16 for vector in vectors)
    assert {"urgent-eviction", "ordinary-overflow", "held-ack-changed-payload",
            "repeated-ack", "malformed-ack", "stale-ack", "matrix-chord",
            "shift-held", "reset-occupied", "controller-snapshot"} <= {v.label for v in vectors}
    # The scenario ends with both the logical and captured epochs empty.
    assert vectors[-1].observed == 0
    assert all(value == 0 for value in vectors[-1].state.values())


def _input_binding_fixture():
    """Synthetic coordinates exercise binding rejection, never native acceptance."""
    from shamaos.native_input_lifecycle import INPUT_WIDTHS, OUTPUT_WIDTHS, STATE_WIDTHS, _bind_input_module
    module = {"ports": {}, "cells": {}, "netnames": {}}
    bit, point = 2, 0
    ports = {"input": {}, "output": {}}
    for direction, widths in (("input", INPUT_WIDTHS), ("output", OUTPUT_WIDTHS)):
        for name, width in widths.items():
            module["ports"][name] = {"direction": direction, "bits": list(range(bit, bit + width))}
            bit += width
            ports[direction][name] = [{"x": 20000 + 4 * (point + i), "y": 1, "z": 8} for i in range(width)]
            point += width
    pins = []
    clock = module["ports"]["clk"]["bits"]
    for name, width in STATE_WIDTHS.items():
        module["netnames"][name] = {"bits": list(range(bit, bit + width))}
        for _ in range(width):
            index = len(pins)
            cell = f"register_{index}"
            module["cells"][cell] = {"type": "DFF", "connections": {"D": [bit + 10000], "C": clock, "Q": [bit]}}
            pins.append({"name": cell, "D": {"x": index * 4, "y": 1, "z": 0},
                         "C": {"x": index * 4 + 1, "y": 1, "z": 0},
                         "Q": {"x": index * 4 + 2, "y": 1, "z": 0},
                         "trace_names": {pin: f"register_{index}_{pin}" for pin in "DCQ"}})
            bit += 1
    binding = _bind_input_module(module, pins, ports["input"], ports["output"])
    return binding, module, pins, ports


def test_native_input_scenario_only_toggles_original_saved_actuators():
    from shamaos.native_input_lifecycle import build_input_scenario, input_lifecycle_vectors
    binding, _, _, _ = _input_binding_fixture()
    scenario = build_input_scenario(binding, public_probe_offset_rt=57, lead_in_rt=140, tail_rt=2100)
    assert scenario["inputs"] == {}
    assert len(scenario["outputs"]) == 1545 + 92 + 55
    assert all("drive" not in step for step in scenario["steps"])
    actuators = {tuple(point) for point in binding["actuators"].values()}
    assert len(actuators) == 55
    assert all(tuple(point) in actuators for step in scenario["steps"] for point in step.get("use_blocks", ()))
    assert [step["ticks"] for step in scenario["steps"][1:-1]] == [35] * (2 * len(input_lifecycle_vectors()))
    assert all(scenario["outputs"][label] == point for label, point in binding["contacts"].items())


@pytest.mark.parametrize("damage", ("missing-state", "duplicate-state", "missing-register", "wrong-clock", "aliased-pin", "extra-port"))
def test_native_input_binding_rejects_incomplete_or_substituted_physical_observations(damage):
    from shamaos.native_input_lifecycle import _bind_input_module
    _, module, pins, ports = _input_binding_fixture()
    if damage == "missing-state":
        del module["netnames"]["fifo[15]"]
    elif damage == "duplicate-state":
        module["netnames"]["fifo[15]"]["bits"][0] = module["netnames"]["fifo[0]"]["bits"][0]
    elif damage == "missing-register":
        pins.pop()
    elif damage == "wrong-clock":
        module["cells"][pins[0]["name"]]["connections"]["C"] = [99999]
    elif damage == "aliased-pin":
        pins[0]["D"] = pins[0]["Q"]
    else:
        ports["input"]["internal_seed"] = [{"x": 1, "y": 1, "z": 1}]
    with pytest.raises(ValueError):
        _bind_input_module(module, pins, ports["input"], ports["output"])


def _small_input_samples(binding, *, damage=None, receiving_delay=0):
    """Hand-derived reset/A/release captures, not a native engine recording."""
    from types import SimpleNamespace
    from shamaos.native_input_lifecycle import InputEpoch, STATE_WIDTHS
    states = [{name: 0 for name in STATE_WIDTHS} for _ in range(3)]
    states[1]["capture_epoch"] = 0x101
    states[2].update({"fifo[0]": 0x4101, "prev_rows": 1, "prev_cols": 1, "count_storage": 3})
    word = (0x4101 << 37) | (1 << 28) | (0x4101 << 1) | 1
    epochs = (InputEpoch("reset", True, 0, 0, 0, False, 0, 0, states[0]),
              InputEpoch("A", False, 1, 1, 0, False, 0, 0, states[1]),
              InputEpoch("release", False, 0, 0, 0, False, 0, word, states[2]))
    contacts = tuple((name, tuple(point)) for name, point in binding["contacts"].items())
    indices = {name: index for index, (name, _) in enumerate(contacts)}
    d_values = [{label: bool(state[name] & (1 << bit)) for name, labels in binding["state"].items()
                 for bit, label in enumerate(labels)} for state in states]
    # Bad FIFO bit is still captured with valid D/C/Q timing. Only the
    # chronological semantic comparison can reject that false payload.
    if damage == "fifo":
        d_values[2][binding["state"]["fifo[15]"][0]] = True
    public = {"event_valid": 1, "event_code": 1, "key_code": 65, "controller_latched": 0,
              "input_overflow": 0, "queued_count": 1, "keyboard_shift": 0}

    def rows():
        for sequence in range(310):
            tick = sequence + 1
            if damage == "missing-row" and tick == 50:
                continue
            values = {}
            physical_tick = tick - receiving_delay
            for reg in binding["registers"]:
                capture_index = min(2, max(0, (physical_tick - 23) // 70))
                values[reg["D"]] = d_values[capture_index][reg["Q"]]
                values[reg["C"]] = 35 <= physical_tick < 210 and (physical_tick - 35) % 70 < 35
                completed = min(2, (physical_tick - 42) // 70)
                values[reg["Q"]] = completed >= 0 and d_values[completed][reg["Q"]]
            if physical_tick >= 182:
                for name, labels in binding["port_labels"].items():
                    if name in public:
                        values.update({label: bool(public[name] & (1 << bit)) for bit, label in enumerate(labels)})
            if damage == "public" and tick == 232:
                values[binding["port_labels"]["key_code"][0]] = False
            if damage == "extra-q" and tick == 55:
                values[binding["registers"][0]["Q"]] = True
            if damage == "hold" and tick == 176:
                values[binding["registers"][0]["D"]] = not values[binding["registers"][0]["D"]]
            if damage == "setup" and tick == 170:
                values[binding["registers"][0]["D"]] = not values[binding["registers"][0]["D"]]
            if damage == "clock-skew" and tick == 35:
                values[binding["registers"][0]["C"]] = False
            if damage == "clock-phase" and tick == 70:
                for reg in binding["registers"]:
                    values[reg["C"]] = True
            if damage == "extra-capture" and 245 <= tick < 280:
                for reg in binding["registers"]:
                    values[reg["C"]] = True
            bits = bytearray((len(contacts) + 7) // 8)
            for name, value in values.items():
                if value:
                    index = indices[name]
                    bits[index // 8] |= 1 << (index % 8)
            yield SimpleNamespace(sequence=sequence, tick=tick, bits=bytes(bits))
    return epochs, contacts, _with_saved_input_facades(binding, rows())


def test_native_input_online_oracle_checks_all_states_and_public_bits():
    from shamaos.native_input_lifecycle import _check_input_samples
    binding, _, _, _ = _input_binding_fixture()
    epochs, contacts, rows = _small_input_samples(binding)
    result = _check_input_samples(binding, epochs, contacts, rows, sample_count=310,
                                  **_small_probe_settings(binding))
    assert result["captures_per_register"] == 3
    assert result["state_bit_checks"] == 1545
    assert result["public_bit_checks"] == 111
    assert result["native_acceptance"] is False


@pytest.mark.parametrize("damage", ("fifo", "public", "extra-q", "hold", "setup", "clock-skew", "clock-phase", "extra-capture", "missing-row"))
def test_native_input_online_oracle_rejects_corrupt_or_incomplete_samples(damage):
    from shamaos.native_input_lifecycle import _check_input_samples
    binding, _, _, _ = _input_binding_fixture()
    epochs, contacts, rows = _small_input_samples(binding, damage=damage)
    with pytest.raises(ValueError):
        _check_input_samples(binding, epochs, contacts, rows, sample_count=310,
                             **_small_probe_settings(binding))


def test_native_input_directed_epochs_match_all_source_registers(tmp_path):
    """Independently execute RTL for every state bit used by the native oracle."""
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus Verilog required for complete source input-state comparison")
    from shamaos.native_input_lifecycle import STATE_WIDTHS, input_lifecycle_vectors
    assignments, first = [], 0
    for name, width in STATE_WIDTHS.items():
        assignments.append(f"assign state[{first}+:{width}]=dut.{name};")
        first += width
    assert first == 515
    bench = tmp_path / "input_state.sv"
    bench.write_text("""module input_native_state_tb;
logic clk=0,rst,event_ack;
logic [7:0] kb_rows,kb_cols;
logic [9:0] controller;
logic [25:0] event_ack_data;
wire event_valid,input_overflow,keyboard_shift;
wire [7:0] event_code,key_code,queued_count;
wire [9:0] controller_latched;
shama_input dut(.*);
wire [514:0] state;
wire [36:0] public_bits={keyboard_shift,queued_count,input_overflow,controller_latched,key_code,event_code,event_valid};
""" + "\n".join(assignments) + """
reg [53:0] pins;
reg [514:0] expected_state;
reg [36:0] expected_public;
integer stream,columns,edges=0;
initial begin
stream=$fopen("native-input-vectors.hex","r");
while(!$feof(stream)) begin
columns=$fscanf(stream,"%h %h %h\\n",pins,expected_state,expected_public);
if(columns!=3) $fatal(1,"incomplete state vector");
{rst,kb_rows,kb_cols,controller,event_ack,event_ack_data}=pins;
#1;clk=1;#1;
if(state!==expected_state || public_bits!==expected_public)
  $fatal(1,"native input oracle/source mismatch edge=%0d",edges);
clk=0;#1;edges++;
end
$display("NATIVE INPUT ALL515 SOURCE STATES PASS edges=%0d",edges);
$finish;
end
endmodule
""")
    vectors = input_lifecycle_vectors()
    with (tmp_path / "native-input-vectors.hex").open("w") as stream:
        for vector in vectors:
            pins = (int(vector.reset) << 53 | vector.rows << 45 | vector.cols << 37 |
                    vector.controller << 27 | int(vector.ack) << 26 | vector.payload)
            state, first = 0, 0
            for name, width in STATE_WIDTHS.items():
                state |= vector.state[name] << first
                first += width
            stream.write(f"{pins:x} {state:x} {vector.observed & ((1 << 37)-1):x}\n")
    subprocess.run(["iverilog", "-g2012", "-I", str(ROOT / "rtl"), "-s", "input_native_state_tb",
                    "-o", "input-state", str(ROOT / "rtl/shama_input.sv"), str(bench)],
                   cwd=tmp_path, check=True, capture_output=True, text=True, timeout=30)
    result = subprocess.run(["vvp", "input-state"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"NATIVE INPUT ALL515 SOURCE STATES PASS edges={len(vectors)}" in result.stdout


def test_native_input_header_is_derived_from_independent_contract_pins():
    from shamaos.native_input_lifecycle import _expected_trace_header, build_input_scenario, input_lifecycle_vectors
    binding, _, _, _ = _input_binding_fixture()
    scenario = build_input_scenario(binding, public_probe_offset_rt=57)
    pins = {"runner_source_sha256": "1" * 64, "runner_source_kind": "named-sparse-harness-v1",
            "engine_revision": "2" * 40, "engine_registry": "pinned registry",
            "engine_registry_patch_sha256": "3" * 64, "owned_compiler_patch_sha256": "4" * 64,
            "owned_sparse_runtime_source_sha256": "5" * 64, "requested_backend": "compiled", "backend": "compiled_direct"}
    header = _expected_trace_header(binding, scenario, source={"native_world": "/actual/world"},
                                    stream_sha256="6" * 64, scenario_sha256="7" * 64, runtime_pins=pins)
    assert header["sample_count"] == 140 + 70 * len(input_lifecycle_vectors()) + 2100
    assert header["runner_source_sha256"] == "1" * 64
    assert header["imported_stream_sha256"] == "6" * 64
    assert header["scenario_sha256"] == "7" * 64
    assert [row["name"] for row in header["contacts"]] == sorted(binding["contacts"])
    assert all(row["pos"] == binding["contacts"][row["name"]] for row in header["contacts"])
    assert header["native_to_runtime_translation_y"] == 64


def test_native_input_production_loader_rejects_synthetic_source_before_map_read(tmp_path):
    from shamaos.native_input_lifecycle import load_input_binding
    source = tmp_path / "shama_input.sv"
    source.write_text("// a fixture cannot claim to be the production FIFO\n")
    with pytest.raises(ValueError, match="source"):
        load_input_binding(source, tmp_path / "must-not-read-map.json", tmp_path / "placement-result.json")


@pytest.mark.parametrize("complete", (False, True))
def test_native_input_reader_must_finish_verified_before_returning(complete):
    from shamaos.native_input_lifecycle import _consume_verified_input_trace
    binding, _, _, _ = _input_binding_fixture()
    epochs, contacts, rows = _small_input_samples(binding)

    class Reader:
        header = {"initial_ticks": 0, "sample_count": 310}
        verified = False

        def __iter__(self):
            yield from rows
            self.verified = complete

    reader = Reader()
    reader.contacts = contacts
    if complete:
        result = _consume_verified_input_trace(reader, binding, epochs, Reader.header, **_small_probe_settings(binding))
        assert result["trace_verified"] is True
        assert result["native_acceptance"] is False
    else:
        with pytest.raises(ValueError, match="footer"):
            _consume_verified_input_trace(reader, binding, epochs, Reader.header, **_small_probe_settings(binding))


def test_native_input_legacy_sample_support_never_claims_native_acceptance():
    from shamaos.native_input_lifecycle import check_legacy_input_samples
    binding, _, _, _ = _input_binding_fixture()
    epochs, contacts, rows = _small_input_samples(binding)
    traces = {name: [] for name, _ in contacts}
    for row in rows:
        for index, (name, _) in enumerate(contacts):
            traces[name].append(bool(row.bits[index // 8] & (1 << (index % 8))))
    result = check_legacy_input_samples(binding, epochs, {"traces": traces}, **_small_probe_settings(binding))
    assert result["native_acceptance"] is False
    assert result["trace_verified"] is False
    traces[next(iter(traces))][0] = 0
    with pytest.raises(ValueError, match="Boolean"):
        check_legacy_input_samples(binding, epochs, {"traces": traces}, **_small_probe_settings(binding))


@pytest.mark.parametrize("expected_pending", (0, 1))
def test_native_input_consumes_actual_trace_reader_without_materializing_arrays(tmp_path, expected_pending):
    import hashlib
    import json
    from shamaos.mchprs_trace import ENGINE_REVISION, OWNED_PATCH, TERRAIN_PATCH, TraceReader
    from shamaos.native_input_lifecycle import _consume_verified_input_trace, _expected_trace_header, build_input_scenario
    binding, _, _, _ = _input_binding_fixture()
    epochs, contacts, rows = _small_input_samples(binding)
    pins = {"runner_source_sha256": "1" * 64, "runner_source_kind": "named-sparse-harness-v1",
            "engine_revision": ENGINE_REVISION, "engine_registry": "pinned registry plus explicit native bedrock/dirt/grass states",
            "engine_registry_patch_sha256": TERRAIN_PATCH, "owned_compiler_patch_sha256": OWNED_PATCH,
            "owned_sparse_runtime_source_sha256": "5" * 64, "requested_backend": "compiled", "backend": "compiled_direct"}
    header = _expected_trace_header(binding, build_input_scenario(binding, public_probe_offset_rt=57), source={"native_world": "/synthetic/unit-fixture"},
                                    stream_sha256="6" * 64, scenario_sha256="7" * 64, runtime_pins=pins)
    # This intentionally synthetic, three-edge fixture only exercises the
    # adapter. It cannot enter the production file/placement review API.
    header["sample_count"] = 310
    header["contacts"] = [{"name": name, "pos": list(point)} for name, point in contacts]
    footer = {"kind": "complete", "samples": 310, "contacts": len(contacts), "observations": 310 * len(contacts),
              "ticks": 310, "backend": "compiled_direct", "pending_ticks_after_scenario": 0,
              "has_pending_ticks_after_scenario": False, "scheduled_ticks_total": 0, "peak_pending_ticks": 0,
              "snapshot_requested": False, "compiler": {"compile_seconds": 0.1, "publication_seconds": 0.1,
                  "finalized_for_snapshot": False, "domain_chunks": 1, "domain_native_sections": 24,
                  "domain_nonempty_sections": 1, "background": "complete native inert terrain retained in World",
                  "optimize": False, "io_only": False, "update": False}}
    path = tmp_path / "synthetic-input-trace.jsonl"
    with path.open("w") as stream:
        stream.write(json.dumps(header) + "\n")
        for row in rows:
            stream.write(json.dumps({"kind": "sample", "sequence": row.sequence, "tick": row.tick, "bits": row.bits.hex()}) + "\n")
        stream.write(json.dumps(footer) + "\n")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with TraceReader(path, expected_sha256=digest, expected_bytes=path.stat().st_size, expected_header=header) as reader:
        if expected_pending:
            with pytest.raises(ValueError, match="footer"):
                _consume_verified_input_trace(reader, binding, epochs, header, **_small_probe_settings(binding),
                                               expected_footer={"pending_ticks_after_scenario": expected_pending})
        else:
            result = _consume_verified_input_trace(reader, binding, epochs, header, **_small_probe_settings(binding),
                                                    expected_footer={"pending_ticks_after_scenario": 0})
            assert result["trace_verified"] is True
            assert result["native_acceptance"] is False


def test_native_input_file_reviewer_refuses_a_preparation_label_as_native_evidence(tmp_path):
    import json
    from shamaos.native_input_lifecycle import review_input_lifecycle
    contract = tmp_path / "forged-contract.json"
    contract.write_text(json.dumps({"schema": "shama-full-input-native-lifecycle-v2",
        "native_execution_verified": True, "status": "passed", "registers": 515}))
    with pytest.raises(ValueError, match="contract"):
        review_input_lifecycle(contract, tmp_path / "nonexistent-native-result.json")


def _small_saved_input_steps(binding):
    names = binding["port_labels"]
    point = lambda name, bit=0: binding["actuators"][names[name][bit]]
    return [{"ticks": 34, "use_blocks": [point("rst")]},
            {"ticks": 35, "use_blocks": [point("clk")]},
            {"ticks": 35, "use_blocks": [point("clk"), point("rst"), point("kb_rows"), point("kb_cols")]},
            {"ticks": 35, "use_blocks": [point("clk")]},
            {"ticks": 35, "use_blocks": [point("clk"), point("kb_rows"), point("kb_cols")]},
            {"ticks": 35, "use_blocks": [point("clk")]},
            {"ticks": 101, "use_blocks": [point("clk")]}]


def _small_probe_settings(binding):
    return {"nominal_first_rise_rt": 35, "public_probe_offset_rt": 57,
            "actuator_steps": _small_saved_input_steps(binding)}


def _with_saved_input_facades(binding, rows, *, alternating=False, delay=0):
    """Small independent actuator/facade transcript for transfer regressions."""
    from types import SimpleNamespace
    labels = list(binding["contacts"])
    indices = {label: i for i, label in enumerate(labels)}
    by_point = {tuple(point): label for label, point in binding["actuators"].items()}
    edges, end = {label: [] for label in binding["actuators"]}, 0
    for step in _small_saved_input_steps(binding):
        for point in step["use_blocks"]:
            edges[by_point[tuple(point)]].append(end + 1)
        end += step["ticks"]
    for row in rows:
        packed = bytearray(row.bits)
        for label, times in edges.items():
            actor = label.replace("input_port_", "input_actuator_", 1)
            levels = {actor: sum(t <= row.tick for t in times) % 2,
                      label: int(row.tick % 2 == 1) if alternating else sum(t + delay <= row.tick for t in times) % 2}
            for name, value in levels.items():
                index = indices[name]
                packed[index // 8] &= ~(1 << (index % 8))
                packed[index // 8] |= int(value) << (index % 8)
        yield SimpleNamespace(sequence=row.sequence, tick=row.tick, bits=bytes(packed))


def test_native_input_rejects_review_alternating_facade_counterexample():
    from shamaos.native_input_lifecycle import _check_input_samples
    binding, _, _, _ = _input_binding_fixture()
    epochs, contacts, rows = _small_input_samples(binding)
    forged = _with_saved_input_facades(binding, rows, alternating=True)
    with pytest.raises(ValueError, match="facade"):
        _check_input_samples(binding, epochs, contacts, forged, sample_count=310,
                             **_small_probe_settings(binding))


@pytest.mark.parametrize("damage", ("header-only", "header-garbage", "missing-section", "wrong-comparator", "bad-footer"))
def test_native_input_world_binding_rejects_incomplete_or_substituted_export(tmp_path, damage):
    import json
    from shamaos.hardware.memory import comparator
    from shamaos.mchprs_import import export_world
    from shamaos.model import Placement, Vec3
    from shamaos.native_input_lifecycle import _verify_world_source
    from shamaos.worldio import NativeWorldWriter
    world = tmp_path / "tiny-synthetic-world"
    with NativeWorldWriter(world, surface_y=-61, spawn_platform=False) as writer:
        writer.set_block(Placement(Vec3(0, -59, 0), comparator("east", powered=True), "test-only"))
    stream = tmp_path / "world.jsonl"
    export_world(world, stream)
    records = [json.loads(line) for line in stream.read_text().splitlines()]
    if damage == "header-only":
        records = records[:1]
    elif damage == "header-garbage":
        records = records[:1] + [{"kind": "invalid-export-record"}]
    elif damage == "missing-section":
        del records[1]
    elif damage == "wrong-comparator":
        record = next(row for row in records if row["kind"] == "comparator")
        record["output_strength"] ^= 1
    else:
        records[-1]["nonair"] += 1
    stream.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in records))
    with pytest.raises(ValueError, match="export"):
        _verify_world_source(stream, world)


def test_native_input_facade_phase_is_measured_and_complete_without_assumed_delay():
    from shamaos.native_input_lifecycle import _check_input_samples
    binding, _, _, _ = _input_binding_fixture()
    epochs, contacts, rows = _small_input_samples(binding, receiving_delay=5)
    delayed = _with_saved_input_facades(binding, rows, delay=3)
    result = _check_input_samples(binding, epochs, contacts, delayed, sample_count=310, **_small_probe_settings(binding))
    assert result["facade_channels_checked"] == 55
    assert result["facade_dynamic_channels"] == 4
    assert {phase for phase in result["facade_phase_rt"].values() if phase is not None} == {3}
    assert result["clock_facade_to_C_phase_rt"] == 2
    assert result["public_transport_qualified"] is False


@pytest.mark.parametrize("damage", ("constant-high", "missing-edge", "glitch", "noncausal-clock"))
def test_native_input_facade_transfer_rejects_level_edge_and_causality_corruption(damage):
    from types import SimpleNamespace
    from shamaos.native_input_lifecycle import _check_input_samples
    binding, _, _, _ = _input_binding_fixture()
    epochs, contacts, rows = _small_input_samples(binding)
    labels = {name: index for index, (name, _) in enumerate(contacts)}

    def damaged():
        for row in rows:
            packed = bytearray(row.bits)
            label = None
            if damage == "constant-high" and row.tick == 80:
                label = binding["port_labels"]["event_ack_data"][25]
            elif damage == "missing-edge" and 70 <= row.tick < 140:
                label = binding["port_labels"]["kb_rows"][0]
            elif damage == "glitch" and row.tick == 110:
                label = binding["port_labels"]["kb_cols"][0]
            elif damage == "noncausal-clock" and row.tick == 34:
                label = binding["port_labels"]["clk"][0]
            if label:
                bit = labels[label]
                packed[bit // 8] ^= 1 << (bit % 8)
            yield SimpleNamespace(sequence=row.sequence, tick=row.tick, bits=bytes(packed))
    with pytest.raises(ValueError, match="facade"):
        _check_input_samples(binding, epochs, contacts, damaged(), sample_count=310, **_small_probe_settings(binding))


def test_native_input_public_probe_is_explicit_and_separate_from_strict_dff_gates():
    from shamaos.native_input_lifecycle import GATES, _actuator_timeline, build_input_scenario
    binding, _, _, _ = _input_binding_fixture()
    with pytest.raises(TypeError):
        build_input_scenario(binding)
    with pytest.raises(ValueError, match="unqualified"):
        build_input_scenario(binding, public_probe_offset_rt=70)
    scenario = build_input_scenario(binding, public_probe_offset_rt=23)
    assert GATES == {"setup_rt": 12, "hold_rt": 12, "half_period_rt": 35, "period_rt": 70, "clock_to_Q_rt": 7}
    probe = scenario["shama_input_lifecycle"]["public_probe"]
    assert probe["offset_after_actual_C_rt"] == 23
    assert probe["measured_or_calibrated_facade_latency"] is False
    assert probe["public_transport_qualified"] is False
    edges, _ = _actuator_timeline(binding, scenario["steps"], sum(step["ticks"] for step in scenario["steps"]))
    assert len(edges) == 55 and all(len(times) >= 2 for times in edges.values())


def test_native_input_complete_export_inventory_binds_actual_import_counts(tmp_path):
    from shamaos.hardware.memory import comparator
    from shamaos.mchprs_import import export_world
    from shamaos.model import Placement, Vec3
    from shamaos.native_input_lifecycle import _check_import_inventory, _verify_world_source
    from shamaos.worldio import NativeWorldWriter
    world, stream = tmp_path / "tiny-synthetic-world", tmp_path / "world.jsonl"
    with NativeWorldWriter(world, surface_y=-61, spawn_platform=False) as writer:
        writer.set_block(Placement(Vec3(0, -59, 0), comparator("east", powered=True), "test-only"))
    export_world(world, stream)
    verified = _verify_world_source(stream, world)
    assert verified["chunks"] == 1 and verified["sections"] == 24 and verified["comparators"] == 1
    report = {"loaded_chunks": 1, "chunks_after_drives": 1, "uniform_sections": verified["uniform_sections"],
              "decoded_nonair_blocks": verified["nonair"], "initialized_nonair_blocks": verified["nonair"],
              "comparator_entities": 1}
    _check_import_inventory(report, verified)
    for field in report:
        with pytest.raises(ValueError, match="import counts"):
            _check_import_inventory(report | {field: report[field] + 1}, verified)


@pytest.mark.parametrize("changed", ("world", "stream"))
def test_native_input_complete_export_checks_source_end_and_cleans_temporary_export(tmp_path, monkeypatch, changed):
    from shamaos import mchprs_import
    from shamaos.hardware.memory import comparator
    from shamaos.model import Placement, Vec3
    from shamaos.native_input_lifecycle import _verify_world_source
    from shamaos.worldio import NativeWorldWriter
    world, stream = tmp_path / "tiny-synthetic-world", tmp_path / "world.jsonl"
    with NativeWorldWriter(world, surface_y=-61, spawn_platform=False) as writer:
        writer.set_block(Placement(Vec3(0, -59, 0), comparator("east", powered=True), "test-only"))
    original_export = mchprs_import.export_world
    original_export(world, stream)
    stream_bytes, temporary = stream.read_bytes(), []

    def changed_after_export(saved_world, destination, **kwargs):
        result = original_export(saved_world, destination, **kwargs)
        temporary.append(destination.parent)
        if changed == "world":
            level = world / "level.dat"
            level.write_bytes(level.read_bytes())  # Same bytes cannot conceal changed source identity.
        else:
            replacement = tmp_path / "replacement-stream"
            replacement.write_bytes(stream_bytes)
            replacement.replace(stream)
        return result
    monkeypatch.setattr(mchprs_import, "export_world", changed_after_export)
    with pytest.raises(ValueError, match="source changed"):
        _verify_world_source(stream, world)
    assert stream.read_bytes() == stream_bytes
    assert temporary and all(not directory.exists() for directory in temporary)
