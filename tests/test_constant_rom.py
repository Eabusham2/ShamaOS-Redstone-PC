"""Native comparator levels, binary reconstruction and real fixed-table costs."""
import os
from pathlib import Path

import pytest

from shamaos.font5x7 import glyph_rows, verilog_source
from shamaos.hardware.constant_rom import (
    ConstantROM, constant_rom_report, font_rom, probe_constant_rom, round_rom,
)
from shamaos.model import Vec3
from shamaos.worldio import canonical_block_state


ORIGIN = Vec3(96, 8, 16)


def runner():
    path = os.environ.get("SHAMA_MCHPRS_RUNNER")
    if not path or not Path(path).is_file():
        pytest.skip("literal ROM exercises require the MCHPRS runner")
    return path


@pytest.mark.parametrize("analog", (False, True))
@pytest.mark.parametrize("stacked", (False, True))
def test_literal_paths_and_profile_include_all_converters_and_supports(analog, stacked):
    rom = ConstantROM(ORIGIN, (0, 1, 7, 8, 15, 0xF0, 0xFF, 0x10, 0x80), 8, 4, analog, stacked)
    blocks = list(rom.iter_placements())
    states = {p.pos: p.block for p in blocks}
    cost = rom.profile()
    assert len(states) == len(blocks) == cost["nonair_blocks"]
    assert len({(p.x // 16, p.z // 16) for p in states}) == cost["occupied_chunks"]
    for axis, key in zip("xyz", ("width", "height", "depth"), strict=True):
        coords = [getattr(p, axis) for p in states]
        assert max(coords) - min(coords) + 1 == cost[key + "_blocks"]
    assert all(canonical_block_state(block) == block for block in set(states.values()))
    comparators = [s for s in states.values() if s.name == "minecraft:comparator"]
    assert bool(comparators) == analog
    # The production writer only initializes binary levels. The calibrated
    # dust paths must recover all intermediate strengths when powered.
    assert all(dict(s.properties)["powered"] == "false" for s in comparators)
    assert len(set(rom.address + rom.outputs)) == 12
    assert all(p in states for p in rom.address + rom.outputs)


@pytest.mark.parametrize("stacked", (False, True))
def test_actual_strengths_zero_through_fifteen_up_and_down_and_missing_addresses(stacked):
    rom = ConstantROM(ORIGIN, tuple(v | ((15-v) << 4) for v in range(16)), 8, 5, True, stacked)
    addresses = (*range(16), *reversed(range(16)), 16, 31, 0, 15)
    report = probe_constant_rom(rom, runner(), addresses)
    assert report["addresses_tested"] == 18 and report["stable_at_end"]


def test_real_tables_match_rtl_contracts_and_zero_out_of_range_rows():
    assert Path("rtl/shama_font5x7.sv").read_text() == verilog_source()
    glyphs = font_rom(ORIGIN)
    for ch in range(256):
        for row in range(8):
            addr = ch*8 + row
            value = glyphs.words[addr] if addr < len(glyphs.words) else 0
            assert value == (glyph_rows(ch)[row] if row < 7 else 0)
    constants = round_rom(ORIGIN)
    assert len(constants.address) == 6 and len(constants.outputs) == 32
    assert constants.words[0] == 0x428A2F98 and constants.words[-1] == 0xC67178F2
    report = constant_rom_report()
    assert not report["connected"] and not report["selected"] and not report["native_tested"]
    for row in report["tables"].values():
        direct, analog = row["binary"], row["strength"]
        assert analog["binary_outputs"] == direct["binary_outputs"]
        assert analog["nonair_blocks"] < direct["nonair_blocks"]
        assert analog["occupied_chunks"] > direct["occupied_chunks"]
        assert analog["local_setup_reserve_ticks"] > direct["local_setup_reserve_ticks"]


def test_native_constant_tables_reject_slower_analog_returns():
    trials = constant_rom_report(runner=runner())
    for table, requested in (("font5x7", 15), ("round_constants", 64)):
        row = trials["tables"][table]
        for cost in row.values():
            assert cost["native"]["addresses_tested"] == requested
            assert cost["native"]["worst_ticks"] < cost["local_setup_reserve_ticks"]
        assert row["strength"]["native"]["worst_ticks"] > row["binary"]["native"]["worst_ticks"]


@pytest.mark.parametrize("words,width,bits", [((), 1, 1), ((2,), 1, 1), ((-1,), 2, 1),
                                            ((1, 2, 3), 4, 1), ((True,), 4, 1)])
def test_invalid_constant_tables_fail_without_truncation(words, width, bits):
    with pytest.raises(ValueError):
        ConstantROM(ORIGIN, words, width, bits)
