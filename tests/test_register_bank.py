"""Bounded physical checks of both CPU register-bank boundaries."""
import random

import pytest

from shamaos.hardware.memory import repeater
from shamaos.hardware.register_bank import RegisterBank, register_bank_report
from shamaos.model import Vec3
from shamaos.worldio import canonical_block_state
from test_mchprs_runtime import run_case


ORIGIN = Vec3(40, 10, 32)
PHASE = 176
MASK = 0xFFFFFFFF


def _bus(name, value, width=32):
    return {f"{name}:{bit}": bool(value >> bit & 1) for bit in range(width)}


def _pins(bank):
    access = bank.access_faces() if bank.centered_clock else {}
    inputs = {f"{name}:{i}": p if access.get(p) == ("south",) else p.offset(dz=-2)
              for name, pins in bank.input_ports.items() for i, p in enumerate(pins)}
    outputs = {f"{name}:{i}": p for name, pins in bank.output_ports.items() for i, p in enumerate(pins)}
    return inputs, outputs


def _debug(words):
    return {f"debug_registers:{32*r+i}": bool(word >> i & 1)
            for r, word in enumerate(words) for i in range(32)}


def _reads(words, addresses, wb=0, bypass_data=0):
    drive = _bus("bypass_data", bypass_data)
    expected = {}
    for name, address in zip("abd", addresses, strict=True):
        forward = wb != 0 and address == wb
        mask = 1 << (address-1) if address and not forward else 0
        drive |= _bus(f"select_{name}", mask, 15) | _bus(f"bypass_{name}", int(forward), 1)
        expected |= _bus(f"read_{name}", bypass_data if forward else words[address])
    return drive, expected


def _write(bank, old, *, destination=0, data=0, shift=False, a=0, e=0,
           trap=False, trap_data=0, clear=False, hold=False):
    # Independent ISA/RTL next-state oracle. The physical local-write bank
    # receives three kinds of one-hot control and only the four data buses.
    new = old.copy()
    if clear:
        new = [0] * 16
    elif not hold:
        if destination:
            new[destination] = data
        if shift:
            new[1:9] = [a, *old[1:4], e, *old[5:8]]
        if trap:
            new[15] = trap_data
    if not bank.local_writes:
        pins = {pin: v for r in range(1, 16) for pin, v in _bus(f"incoming[{r}]", new[r]).items()}
        return new, pins

    fixed = (0xFF if shift and not hold else 0) | ((1 << 14) if trap and not hold else 0)
    take = (1 << (destination-1) if destination and not hold else 0) & ~fixed
    keep = 0x7FFF & ~(take | fixed)
    if clear:
        take = keep = fixed = 0
    drive = _bus("write_data", data) | _bus("round_a", a) | _bus("round_e", e) | _bus("trap_data", trap_data)
    drive.update({"round_write:0": bool(fixed & 1), "trap_write:0": bool(fixed & (1 << 14))})
    drive |= _bus("keep", keep, 15) | _bus("from_bus", take, 15)
    return new, drive


@pytest.mark.parametrize("local", (False, True))
def test_all_480_clock_taps_align_and_detect_a_single_changed_delay(local):
    bank = RegisterBank(ORIGIN, local_writes=local)
    placements = list(bank.iter_placements())
    states = {p.pos: p.block for p in placements}
    assert len(states) == len(placements)
    assert all(canonical_block_state(block) == block for block in set(states.values()))
    inputs, outputs = _pins(bank)
    drivers = [p.offset(dz=1) for p in inputs.values()]
    assert len(drivers) == len(set(drivers)) and set(drivers).isdisjoint(states)
    assert len(outputs) == len(set(outputs.values())) == 608
    assert all(p in states for p in outputs.values())
    receipt = bank.clock_receipt(states)
    assert receipt["clock_skew_ticks"] == 0 and receipt["storage_bits"] == 480
    assert receipt["master_lock_ticks"] == (97 if local else 92)
    changed = bank.clock.offset(dx=1)
    assert states[changed] == repeater("east", delay=4)
    states[changed] = repeater("east", delay=3)
    with pytest.raises(ValueError, match="arrive together"):
        bank.clock_receipt(states)


def test_local_comparison_preserves_qualified_boundaries():
    result = register_bank_report()
    assert not result["selected"] and not result["connected"]
    direct, shared = (result["variants"][name] for name in ("incoming", "shared_write"))
    for key, old in result["variants"].items():
        matched = result["matched_variants"][key]
        assert old["width_blocks"] - matched["width_blocks"] == 10
        assert old["literal_blocks"] > matched["literal_blocks"]
        assert matched["occupied_chunks"] <= old["occupied_chunks"]
        assert matched["longest_select_ticks"] == old["longest_select_ticks"]
        assert matched["clock"]["master_lock_ticks"] + 40 == old["clock"]["master_lock_ticks"]
        model = matched["matched_clock_model"]
        assert model["checked_lanes"] == 1056 and model["setup_ok"] and model["hold_ok"]
    assert direct["literal_blocks"] == 85098 and shared["literal_blocks"] == 164438
    assert direct["inputs"] == 561 and shared["inputs"] == 241
    assert shared["outputs"] == direct["outputs"] == 608
    assert direct["local_round_shifts"] == 0 and shared["local_round_shifts"] == 6
    for variant in (direct, shared):
        assert variant["read_ports"] == 3 and variant["writable_words"] == 15
        assert variant["height_blocks"] == 258
        assert not variant["complete_clock_timing_verified"]
        assert variant["isolated_template_blocks"]["cells"]["DFF"] == 480
        assert sum(variant["groups"].values()) == variant["literal_blocks"]
    for bad in (0, 33, True):
        with pytest.raises(ValueError):
            RegisterBank(ORIGIN, bits=bad)
    with pytest.raises(ValueError, match="envelope"):
        RegisterBank(Vec3(40, 80, 32))


@pytest.mark.parametrize("local", (False, True))
def test_native_three_concurrent_reads_round_shifts_trap_bypass_and_clear(local):
    bank = RegisterBank(ORIGIN, local_writes=local)
    inputs, outputs = _pins(bank)
    words = [0] * 16
    rng = random.Random(51934)
    steps = [dict(ticks=PHASE, expect=_debug(words), continuous=True)]

    def access(*addresses, wb=0, data=0):
        drive, expected = _reads(words, addresses, wb=wb, bypass_data=data)
        steps.append(dict(ticks=PHASE, drive=drive, expect=_debug(words) | expected))

    def update(**settings):
        nonlocal words
        next_words, drive = _write(bank, words, **settings)
        read_drive, _ = _reads(words, (1, 8, 15))
        _, expected = _reads(next_words, (1, 8, 15))
        steps.append(dict(ticks=PHASE, drive=drive | read_drive, expect=_debug(words), continuous=True))
        words = next_words
        expected |= _debug(words)
        steps.append(dict(ticks=PHASE, drive={"clk:0": True}, expect=expected))
        # Mutate all four incoming source buses, or the direct D inputs,
        # while high. Neither the high level nor the falling edge may write.
        _, other = _write(bank, words, clear=True, data=MASK, a=MASK, e=MASK, trap_data=MASK)
        steps.append(dict(ticks=PHASE, drive=other, expect=expected, continuous=True))
        steps.append(dict(ticks=PHASE, drive={"clk:0": False}, expect=expected, continuous=True))

    for r in range(1, 16):
        update(destination=r, data=rng.getrandbits(32))
    for r in range(16):
        access(r, (r+3) % 16, 15-r)
    access(7, 7, 7)
    access(0, 0, 0, wb=0, data=MASK)
    access(1, 2, 1, wb=1, data=0x55AA55AA)
    access(2, 15, 4, wb=15, data=0xAA55AA55)
    access(6, 6, 6, wb=6, data=0x019AAF00)
    update(destination=0, data=MASK)
    update(destination=3, data=MASK, shift=True, a=0x84210421, e=0x71923054)
    update(destination=11, data=0x17A80001, shift=True, a=0xC4451AE3, e=0x84CA650E)
    update(shift=True, a=MASK, e=0)
    update(destination=15, data=MASK, trap=True, trap_data=0x00000072)
    update(trap=True, trap_data=0x88ABCDEF)
    update(hold=True, destination=4, shift=True, trap=True)
    update(clear=True, hold=True, destination=8, data=MASK, shift=True, a=MASK, trap=True, trap_data=MASK)
    access(0, 1, 15)
    result = run_case(bank.iter_placements(), inputs, outputs, steps, initial_ticks=PHASE)
    assert not result["has_pending_ticks_after_scenario"]


@pytest.mark.parametrize("local", (False, True))
@pytest.mark.parametrize("centered", (False, True))
def test_native_clock_edges_are_simultaneous_at_all_bits(local, centered):
    bank = RegisterBank(ORIGIN, local_writes=local, centered_clock=centered)
    receipt = bank.profile()
    inputs, outputs = _pins(bank)
    for r in range(1, 16):
        for bit in range(32):
            cell = bank.origin.offset(bank.pitch*r, 8*bit, 0)
            outputs[f"master:{r}:{bit}"] = cell.offset(dx=1)
            outputs[f"slave:{r}:{bit}"] = cell.offset(1, 0, 4)
            outputs[f"q:{r}:{bit}"] = cell.offset(dz=4)
    setup = {key: True for key in inputs if key.startswith(("incoming", "from_bus", "write_data"))}
    setup |= _reads([0]*16, (1, 8, 15))[0]
    # Electrically exercise every data lane together. Multirow from_bus
    # here is a clock stress pattern, not a legal scalar instruction.
    steps = [dict(ticks=PHASE, drive=setup), dict(ticks=PHASE, drive={"clk:0": True}),
             dict(ticks=PHASE, drive={"clk:0": False}), dict(ticks=PHASE, drive=_reads([0]*16, (0, 0, 0))[0])]
    result = run_case(bank.iter_placements(), inputs, outputs, steps, initial_ticks=PHASE, capture_trace=True)
    assert not result["has_pending_ticks_after_scenario"]
    clock = receipt["clock"]
    for pin, trace in result["traces"].items():
        edges = [i + 1 - PHASE for i in range(1, len(trace)) if trace[i] != trace[i-1]]
        kind, index, *_ = pin.split(":")
        if kind == "debug_registers":
            assert edges == ([clock["debug_update_ticks"]] if int(index) >= 32 else [])
        elif kind == "q":
            assert edges == [clock["slave_update_ticks"]]
        elif kind in ("master", "slave"):
            transition = clock["master_lock_ticks" if kind == "master" else "slave_unlock_ticks"]
            assert edges == [transition, transition + PHASE]
        else:
            assert len(edges) == 2
            assert 0 < edges[0] < PHASE
            assert 0 < edges[1] - 2*PHASE <= receipt["longest_select_ticks"]


@pytest.mark.parametrize("local", (False, True))
def test_an_uncompensated_root_clock_cannot_use_the_single_dff_hold_window(local):
    """Counterexample to replacing an ordinary DFF clock pin without retiming."""
    bank = RegisterBank(ORIGIN, local_writes=local)
    inputs, outputs = _pins(bank)
    old = [0] * 16
    _, before = _write(bank, old, destination=2, data=0)
    changed, after = _write(bank, old, destination=2, data=MASK)
    # A two-tick hold meets the individual cell contract. It is too early
    # to launch new data when only this macro's clock has the long riser.
    steps = [
        dict(ticks=PHASE, drive=before, expect=_debug(old), continuous=True),
        dict(ticks=2, drive={"clk:0": True}, expect=_debug(old), continuous=True),
        dict(ticks=PHASE, drive=after, expect=_debug(changed)),
        dict(ticks=PHASE, drive={"clk:0": False}, expect=_debug(changed), continuous=True),
    ]
    run_case(bank.iter_placements(), inputs, outputs, steps, initial_ticks=PHASE)
