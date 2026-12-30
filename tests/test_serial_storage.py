"""A serial candidate must expose both its bit movement and its missing costs."""
import random

import pytest

from shamaos.hardware.serial_storage import (
    LINE_BITS, PHASE_TICKS, SerialCacheTraffic, SerialLine, line_phases,
    serial_cache_bank, serial_storage_report,
)
from shamaos.model import Vec3
from shamaos.worldio import canonical_block_state
from test_mchprs_runtime import run_case, west_driver


def test_actual_ring_full_rotation_overwrite_retention_and_interrupted_position():
    original = bytes.fromhex("31a56cd800ff017c")
    line = SerialLine(Vec3(24, 8, 12), original)
    replacement = 0x3C88A124518729EF
    outputs = {f"P{i}": p for i, p in enumerate(line.storage)}
    outputs["serial_out"] = line.serial_out
    inputs = {name: west_driver(line.inputs[name]) for name in ("sample", "advance")}
    inputs.update(set=line.inputs["set"].offset(dz=-2), clear=line.inputs["clear"])
    value = int.from_bytes(original, "little")
    def state():
        return {f"P{i}": bool(value >> i & 1) for i in range(LINE_BITS)} | {"serial_out": bool(value & 1)}
    steps = [dict(ticks=PHASE_TICKS, expect=state(), continuous=True)]
    for i in range(3 * LINE_BITS):
        write = LINE_BITS <= i < 2 * LINE_BITS
        bit = (replacement >> (i % LINE_BITS) & 1) if write else value & 1
        for drive in line_phases(bit if write else None):
            if drive["advance"]:
                value = (value >> 1) | (bit << 63)
            steps.append(dict(ticks=PHASE_TICKS, drive=drive, expect=state(), continuous=not drive["advance"]))
        if i == 0:
            assert value != int.from_bytes(original, "little")
            steps.append(dict(ticks=80, expect=state(), continuous=True))
        if i == LINE_BITS - 1:
            assert value == int.from_bytes(original, "little")
    assert value == replacement
    blocks = list(line.iter_placements())
    assert len(blocks) == len({p.pos for p in blocks}) == 1404
    assert all(canonical_block_state(p.block) == p.block for p in blocks)
    native = run_case(blocks, inputs, outputs, steps, initial_ticks=64)
    assert not native["has_pending_ticks_after_scenario"]


def test_masked_writes_eviction_and_every_32_bit_word_in_serial_traffic_model():
    rng = random.Random(7342198)
    image = bytearray(rng.randbytes(4096))
    store = SerialCacheTraffic(bytes(image))
    for index in range(128):
        address, value, mask = 4*rng.randrange(1024), rng.getrandbits(32), index % 16
        for i in range(4):
            if mask >> i & 1:
                image[address+i] = (value >> (8*i)) & 255
        result = store.access(address, write=value, byte_mask=mask)
        assert result == int.from_bytes(image[address:address+4], "little")
    for address in range(0, len(image), 4):
        assert store.access(address) == int.from_bytes(image[address:address+4], "little")
    assert store.image() == image
    for address in (-4, 1, 4096, True):
        with pytest.raises(ValueError):
            store.access(address)
    for bit in (-1, 2, False):
        with pytest.raises(ValueError):
            line_phases(bit)


def test_charge_real_payload_and_misses_without_claiming_a_connected_cache():
    bank = serial_cache_bank()
    description = serial_storage_report()
    assert description["line_size"] == [147, 2, 9]
    assert bank.fabric.total_bytes == description["payload_cache_bytes"] == 64
    assert len({p.pos for p in bank.iter_placements()}) == description["cache_payload_blocks"]
    assert description["known_payload_blocks"] == 512 * 1404 + bank.literal_blocks
    assert len(bank.input_ports["write_data"]) == len(bank.output_ports["selected_word"]) == 32
    assert description["serial_ticks_per_miss"] == 4 * PHASE_TICKS * LINE_BITS
    traces = description["traffic"]
    assert traces["resident"]["misses"] == 8
    assert traces["sequential"]["misses"] == 16
    assert traces["thrashing"]["misses"] == 32
    assert traces["write_through"]["line_transfers"] == 32
    assert not description["immediate_parallel_miss"] and not description["selected"]
