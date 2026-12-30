"""In-memory probes for branch isolation, retained data and matched transitions."""
from functools import lru_cache
from itertools import chain
import json
import os
from pathlib import Path
import subprocess

import pytest

from shamaos.hardware.binary_row_decoder import (
    binary_row_address_ports, binary_row_collision_bounds, iter_binary_row_decoder,
)
from shamaos.hardware.memory import MemoryBankSpec, StaggeredMemoryBankSpec
from shamaos.hardware.memory_backbone import (
    StackedMemoryFabricSpec, StackedMemoryTileSpec, decoder_offset, fabric_tile_ports,
    iter_memory_backbone, iter_stacked_memory_tile, stacked_tile_ports,
)
from shamaos.hardware.memory_frame import cell_position
from shamaos.model import Vec3
from shamaos.physical_resources import binary_row_resources
from test_mchprs_runtime import coordinates, run_case, west_driver


def _bits(name, width, value):
    return {f"{name}{i}": bool(value >> i & 1) for i in range(width)}


def _decoded(words, branches, tail=None):
    origin = Vec3(152, 8, 16)
    bank = StaggeredMemoryBankSpec(words=words, decoder_branches=branches)
    tile = StackedMemoryTileSpec(bank, 1, 12, tail)
    x = origin.x + decoder_offset(bank)
    rails = binary_row_address_ports(origin, tile, decoder_x=x)
    inputs = {f"A{i}": p.offset(dz=-2) for i, p in enumerate(rails)}
    pins = stacked_tile_ports(origin, tile).row_select
    outputs = {f"R{i}": p for i, p in enumerate(pins)}
    return origin, tile, x, inputs, outputs


@pytest.mark.parametrize("branches,words,tail", [(16, 64, 61), (32, 128, 117)])
def test_branch_gates_hold_inactive_local_rails_low_even_at_zero_address(branches, words, tail):
    origin, tile, x, inputs, outputs = _decoded(words, branches, tail)
    span = words // branches
    low = (span - 1).bit_length()
    for first in range(0, tail, span):
        for i in range(low + 1):
            outputs[f"L{first}:{i}"] = Vec3(x + 8, origin.y + 12*i, origin.z + 3 + first*6)
    steps = []
    for address in range(words):
        expected = {f"R{i}": i == address for i in range(tail)}
        quiet = {}
        for first in range(0, tail, span):
            active = first <= address < first + span
            local = _bits(f"L{first}:", low, address if active else 0)
            expected.update(local)
            expected[f"L{first}:{low}"] = not active
            if not active:
                quiet.update(local)
        # Within a group a change to the low address must not even pulse
        # the inactive groups' local rails. High-bit handoffs need settling.
        if address % span:
            steps.append(dict(drive=_bits("A", len(inputs), address), ticks=96, expect=quiet, continuous=True))
        steps.append(dict(drive=_bits("A", len(inputs), address), ticks=128, expect=expected))
    result = run_case(iter_binary_row_decoder(origin, tile, decoder_x=x), inputs, outputs, steps,
                      initial_ticks=128)
    assert not result["has_pending_ticks_after_scenario"]


@pytest.mark.parametrize("branches", [16, 32])
def test_full_ten_bit_decoder_crosses_every_branch_including_last_row(branches):
    runner = os.environ.get("SHAMA_MCHPRS_RUNNER")
    if not runner or not Path(runner).is_file():
        pytest.skip("native decoder exercise requires the MCHPRS runner")
    origin, tile, x, inputs, outputs = _decoded(1024, branches)
    addresses = [0, *(a for base in range(0, 1024, 32) for a in (base + 31, base)),
                 0, 511, 512, 341, 682, 0]
    steps = [dict(drive=_bits("A", 10, address), ticks=640,
                  expect={f"R{i}": i == address for i in range(1024)}) for address in addresses]
    boxes = binary_row_collision_bounds(origin, tile, decoder_x=x)
    count, chunks = binary_row_resources(origin, tile, decoder_x=x)

    @lru_cache(maxsize=128)
    def suffix(block):
        return json.dumps(dict(name=block.name, properties=dict(block.properties)), separators=(",", ":"))[1:]

    # Stream directly to the native runner. Do not retain a second copy of
    # the full decoder, serialize a Minecraft save or emit any storage bank.
    emitted = 0
    actual = set()
    with subprocess.Popen([runner], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True) as proc:
        proc.stdin.write('{"blocks":[')
        for placement in iter_binary_row_decoder(origin, tile, decoder_x=x):
            p = placement.pos
            assert any(b.min.x <= p.x <= b.max.x and b.min.y <= p.y <= b.max.y and b.min.z <= p.z <= b.max.z
                       for b in boxes)
            actual.add((p.x//16, p.z//16))
            proc.stdin.write((',' if emitted else '') + '{"pos":' + str(coordinates(p)) + ',' +
                             suffix(placement.block))
            emitted += 1
        payload = dict(inputs={k: coordinates(p) for k, p in inputs.items()},
                       outputs={k: coordinates(p) for k, p in outputs.items()}, steps=steps, initial_ticks=640)
        proc.stdin.write('],' + json.dumps(payload)[1:])
        try:
            stdout, stderr = proc.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    assert proc.returncode == 0, stderr[-2000:]
    result = json.loads(stdout)
    assert result["status"] == "passed" and result["steps"] == 71
    assert not result["has_pending_ticks_after_scenario"]
    assert count == emitted and actual == chunks


def _fixture(bank, banks, tail_words=None):
    base = Vec3(192, 12, 32)
    total = bank.bytes * banks
    if tail_words is not None:
        total -= (bank.words - tail_words) * bank.word_bits // 8
    fabric = StackedMemoryFabricSpec(total, bank, banks_per_row=1, layers=banks,
                                     binary_rows=True, decoder_x_offset=decoder_offset(bank))
    p, = fabric_tile_ports(base, fabric)
    inputs = {f"A{i}": pt.offset(dz=-2) for i, pt in enumerate(p.row_address)}
    inputs.update({f"B{i}": pt.offset(dz=-2) for i, pt in enumerate(p.bank_select)})
    inputs.update({f"D{i}": pt.offset(dz=-2) for i, pt in enumerate(p.write_data)})
    inputs.update(R=p.read_enable.offset(dz=-2) if fabric.tile_spec(0).read_lead else west_driver(p.read_enable),
                  W=p.write_enable.offset(dz=-2))
    outputs = {f"Q{i}": pt for i, pt in enumerate(p.selected_word)}
    mask = (1 << bank.word_bits) - 1
    values = [[(k*0x1839A059 + 0x572EB655*(w + 1)) & mask for w in range(fabric.bank_spec(k).words)]
              for k in range(banks)]
    image = b"".join(v.to_bytes(bank.word_bits // 8, "little") for rows in values for v in rows)
    blocks = chain(iter_stacked_memory_tile(base, tile=fabric.tile_spec(0), include_backbone=False, initial=image),
                   iter_memory_backbone(base, fabric=fabric))
    return base, fabric, blocks, inputs, outputs, values


@pytest.mark.parametrize("branches,words,width", [(1, 8, 32), (16, 32, 8), (32, 64, 8)])
def test_binary_stacks_keep_the_unselected_layer_and_guard_short_tail(branches, words, width):
    bank = StaggeredMemoryBankSpec(words=words, word_bits=width, decoder_branches=branches)
    origin, fabric, blocks, inputs, outputs, values = _fixture(bank, 2, words - 3)
    for k, rows in enumerate(values):
        base = fabric.bank_origin(origin, k)
        for w in range(len(rows)):
            for i in range(width):
                outputs[f"S{k}:{w}:{i}"] = cell_position(base, bank, w, i, turned=False)

    def expect(value):
        stored = {f"S{k}:{w}:{i}": bool(v >> i & 1) for k, rows in enumerate(values)
                  for w, v in enumerate(rows) for i in range(width)}
        return stored | _bits("Q", width, value)

    steps = [dict(ticks=60, expect=expect(0), continuous=True)]
    for k in range(2):
        for w, value in [(0, 0), (len(values[k])-1, (1 << width) - 1),
                         (words//2, 0xA5C35498), (words - 1, 0x492AAAAAAAA)]:
            current = values[k][w] if w < len(values[k]) else 0
            change = _bits("A", (words - 1).bit_length(), w) | _bits("D", width, value)
            steps.extend([dict(ticks=160, drive=change, expect=expect(0), continuous=True),
                          dict(ticks=160, drive={f"B{k}": True, "R": True}, expect=expect(current))])
            if w < len(values[k]):
                values[k][w] = value
            result = value if w < len(values[k]) else 0
            # Keep read enabled across the full commit and hold interval.
            steps.extend([dict(ticks=160, drive={"W": True}, expect=expect(result)),
                          dict(ticks=160, drive={"W": False}, expect=expect(result), continuous=True),
                          dict(ticks=160, drive={f"B{k}": False, "R": False}, expect=expect(0))])
    result = run_case(blocks, inputs, outputs, steps, initial_ticks=160)
    assert not result["has_pending_ticks_after_scenario"]


def measure_word_transitions(bank):
    """Compare the last wrong-bit tick for identical requests, including clear."""
    _, _, blocks, inputs, outputs, values = _fixture(bank, 3)
    steps, kinds = [], []
    phase = 120
    for row in (0, bank.words // 2, bank.words - 1):
        # Launch the full binary address, bank and read changes together.
        for k in (0, 2, 1):
            select = _bits("A", (bank.words - 1).bit_length(), row) | {f"B{k}": True, "R": True}
            steps.append(dict(drive=select, ticks=phase, expect=_bits("Q", bank.word_bits, values[k][row])))
            steps.append(dict(drive={f"B{k}": False, "R": False}, ticks=phase, expect=_bits("Q", bank.word_bits, 0)))
            kinds.extend(("read", "clear"))
    result = run_case(blocks, inputs, outputs, steps, initial_ticks=phase, capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    times = {"read": [], "clear": []}
    for i, (step, kind) in enumerate(zip(steps, kinds, strict=True)):
        wrong = [j for pin, expected in step["expect"].items()
                 for j, actual in enumerate(result["traces"][pin][phase*i:phase*(i+1)]) if actual != expected]
        # Tick 1 is the first sample, tick 0 precedes the drive.
        times[kind].append(max(wrong, default=-1) + 2)
    return times


def test_matched_full_width_transitions_and_clear():
    baseline = measure_word_transitions(MemoryBankSpec(words=8))
    candidate = measure_word_transitions(StaggeredMemoryBankSpec(words=8))
    for key in ("read", "clear"):
        assert max(candidate[key]) <= max(baseline[key])
        assert sum(candidate[key]) <= sum(baseline[key])
