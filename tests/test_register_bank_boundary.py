"""Timing projections and native launch/capture tests. No save is created."""
from dataclasses import replace

import pytest

from shamaos.hardware.memory import repeater
from shamaos.hardware.register_bank import RegisterBank
from shamaos.hardware.register_bank_boundary import RegisterLaunchFixture, plan_register_prefixes
from shamaos.hardware.register_bank_timing import TimingWindow, check_register_boundary, matched_windows
from shamaos.hardware.logic import template_for
from shamaos.hardware.shell_clock import wire_shell
from shamaos.synthesis import Endpoint, PhysicalNetlist, RoutedNet
from shamaos.machine_timing import _check_clock_coverage, component_timing_problem
from shamaos.model import Vec3
from shamaos.through_timing import _network
from test_mchprs_runtime import run_case
from test_register_bank import _bus, _debug, _reads, _write


def _bank(local):
    return RegisterBank(Vec3(32, 10, 32), local_writes=local, centered_clock=True)


def _drivers(bank, contacts):
    access = bank.access_faces()
    return {f"{key}:{i}": p if key == "launch_data" or access[p] == ("south",) else p.offset(dz=-2)
            for key, pins in contacts.items() for i, p in enumerate(pins)}


def _probes(contacts):
    return {f"{key}:{i}": p for key, pins in contacts.items() for i, p in enumerate(pins)}


@pytest.mark.parametrize("local", (False, True))
def test_shell_counts_every_register_at_the_correct_edge_and_keeps_bypass_paths(local):
    bank = _bank(local)
    phase = 56 if local else 51
    assert bank.input_clock_loads() == {("clk", 0): (phase, 480)}
    timing = bank.register_timing(period_ticks=176)
    assert component_timing_problem("u_regs", timing) is None
    source = Endpoint("port:clk[0]", "clk", Vec3(-400, 21, -48), True)
    adjacent = Vec3(-180, 19, 12)
    c = template_for("DFF").pins["C"]
    driver = Endpoint("peer", "C", adjacent.offset(c.x, c.y, c.z), False)
    receiver = Endpoint("macro:u_regs[0]", "clk", bank.clock, False)
    net = RoutedNet(2, source, (driver, receiver), 0)
    physical = PhysicalNetlist("probe", Vec3(-400, 4, -48), {"peer": adjacent}, {"peer": "DFF"}, {}, {},
                               (net,), (), routing_branch_y=277, routing_trunk_y=281, minimum_build_y=4)
    route = bank.routing_interfaces()
    route = replace(route, access=route.access | {source.pos: ("north",), driver.pos: ("south",)},
                    obstacles=route.obstacles + tuple(physical._iter_local_placements("peer")))
    wiring = wire_shell(physical, route, {"u_regs": bank}, maximum_y=319)
    assert wiring.timing["registers"] == 481
    assert wiring.loads[bank.clock].ticks == phase
    assert len(set(wiring.timing["domains"][0]["arrivals"].values())) == 1
    assert sum(1 for _ in wiring.iter_placements("clock-probe")) > 0
    _check_clock_coverage(wiring, {"u_regs": timing})
    with pytest.raises(ValueError, match="unmatched"):
        _check_clock_coverage(wiring, {"u_regs": replace(bank, centered_clock=False).register_timing()})
    assert len(timing["constant_outputs"]) == 32
    assert len(timing["input_to_register"]) == (160 if local else 480)
    assert len(timing["register_to_output"]) == 576
    assert len(timing["input_to_output"]) == 96
    assert timing["minimum_clock_period_ticks"] == 24
    assert bank.register_timing(period_ticks=23)["status"] == "violation"
    if local:
        assert (timing["min_data_ticks"], timing["max_data_ticks"]) == (5, 7)
        assert timing["minimum_hold_margin_ticks"] == 7
        assert timing["domains"][0]["synchronous_captures"] == 480
    # Use the actual shell consumer to verify that no bypass bit reaches
    # another bit, and that a select for B cannot become an A/D path.
    origins = {}
    def link(a, b, ticks, internal):
        assert internal and ticks >= 0
        origins.setdefault(b, set()).update(origins.get(a, {a}))
    assert _network(link, "u_regs", timing) == 96
    for port in "abd":
        for i in range(32):
            assert origins["u_regs", f"read_{port}", i] == {
                ("u_regs", "bypass_data", i), ("u_regs", f"bypass_{port}", 0),
                *(("u_regs", f"select_{port}", row) for row in range(15)),
            }


@pytest.mark.parametrize("local", (False, True))
def test_boundary_computes_exact_setup_and_hold_over_all_paths(local):
    bank = _bank(local)
    starts, ends = matched_windows(bank)
    minimum = 154 if local else 151
    def check(period=minimum):
        return check_register_boundary(bank, period_ticks=period, launches=starts, captures=ends)
    result = check()
    assert result["setup_ok"] and result["hold_ok"] and result["minimum_period_ticks"] == minimum
    assert result["paths"] == (6048 if local else 4032)
    assert len(result["lanes"]) == len({row["sink"] for row in result["lanes"]}) == 1056
    assert sum(item["kind"] == "storage" for item in result["lanes"]) == 480
    assert all(item["missing_hold_ticks"] == 0 for item in result["lanes"])
    assert result["minimum_hold_margin_ticks"] == (6 if local else 5)
    assert not check(minimum-1)["setup_ok"]
    # A fast source referenced to the root instead of the matched C
    # arrives too early. Stretching the period cannot repair this hold.
    key = ("write_data" if local else "incoming[2]", 17)
    saved = starts[key]
    starts[key] = TimingWindow(0, 2, 2)
    early = check(10_000)
    assert not early["hold_ok"] and early["setup_ok"]
    assert early["critical_hold"]["missing_hold_ticks"] == (53 if local else 51)
    assert early["critical_hold"]["earliest_source"].endswith("[17]")
    starts[key] = saved
    # Independently skew one real output contact.
    ends["read_b", 7] = TimingWindow(1_000, 0, 4)
    assert not check(2_000)["hold_ok"]
    del ends["read_b", 7]
    with pytest.raises(ValueError, match="all active"):
        check()
    with pytest.raises(ValueError):
        TimingWindow(1, 10, 5)


@pytest.mark.parametrize("local", (False, True))
def test_native_neighbor_dff_launches_all_32_bits_after_the_matched_edge(local):
    bank = _bank(local)
    fixture = RegisterLaunchFixture(bank)
    blocks = list(fixture.iter_placements())
    states = {p.pos: p.block for p in blocks}
    assert len(states) == len(blocks)
    receipt = fixture.receipt(states)
    phase, _ = bank.input_clock_loads()["clk", 0]
    assert len(receipt) == 32 and all(r["source_clock_ticks"] == r["bank_clock_ticks"] == phase for r in receipt)
    assert {r["link_ticks"] for r in receipt} == {1 if local else 2}
    altered = bank.origin.offset(-5, -3, -8)
    states[altered] = repeater("north", delay=4)
    with pytest.raises(ValueError, match="launch timing"):
        fixture.receipt(states)
    inputs = _drivers(bank, fixture.input_ports)
    outputs = _probes(fixture.output_ports)
    steps = []
    words = [0]*16
    old = 0
    interval = 176
    for new in (0xFFFFFFFF, 0, 0x35AC07FE, 0xF00DAA71, 0):
        control = {"from_bus:1": True} if local else {}
        control |= _reads(words, (2, 2, 2))[0] | _bus("launch_data", new)
        steps.append(dict(ticks=interval, drive=control))
        words[2] = old
        expected = _debug(words) | _reads(words, (2, 2, 2))[1] | _bus("launched", new)
        steps.extend([dict(ticks=interval, drive={"clk:0": True}, expect=expected),
                      dict(ticks=interval, drive={"clk:0": False}, expect=expected, continuous=True)])
        old = new
    native = run_case(blocks, inputs, outputs, steps, initial_ticks=interval, capture_trace=True)
    assert not native["has_pending_ticks_after_scenario"]
    for i in range(32):
        c = native["traces"][f"launch_clock:{i}"]
        q = native["traces"][f"launched:{i}"]
        assert c.index(True) + 1 == interval + phase
        assert q.index(True) + 1 == interval + phase + 7


@pytest.mark.parametrize("local", (False, True))
def test_native_successive_matched_launches_at_176_tick_period(local):
    """Change every external vector at the neighboring CPU's Q epoch.

    The bank clock is a real centered redstone circuit. The driving CPU
    is represented by its seven-tick Q window at the same local C epoch.
    """
    bank = _bank(local)
    inputs = _drivers(bank, bank.input_ports)
    outputs = _probes(bank.output_ports)
    phase, _ = bank.input_clock_loads()["clk", 0]
    ops = [dict(destination=r, data=(r*0x9E3779B9) & 0xFFFFFFFF) for r in range(1, 16)]
    ops += [dict(shift=True, a=0x11223344, e=0xA0B0C0D0), dict(shift=True, a=1, e=0),
            dict(hold=True, destination=1, data=0xFFFFFFFF), dict(trap=True, trap_data=0x7E),
            dict(shift=True, destination=9, data=1234567), dict(clear=True), dict(hold=True)]
    words = [0]*16
    cycles = []
    for i, op in enumerate(ops):
        new, control = _write(bank, words, **op)
        index = (i % 16, 15-i % 16, (i + 4) % 16)
        reads, expected = _reads(words, index, wb=3 if i % 2 else 0, bypass_data=0x384512CD)
        cycles.append((control | reads, expected | _debug(words), _debug(new)))
        words = new
    steps = [dict(ticks=176, drive=cycles[0][0])]
    for i, (_, before, after) in enumerate(cycles):
        following = cycles[(i+1) % len(cycles)][0]
        steps.extend([
            dict(ticks=phase-8, drive={"clk:0": True}, expect=before),
            dict(ticks=15),
            dict(ticks=88-phase-7, drive=following, expect=after),
            dict(ticks=88, drive={"clk:0": False}, expect=after, continuous=True),
        ])
    steps.append(dict(ticks=176))
    result = run_case(bank.iter_placements(), inputs, outputs, steps, initial_ticks=176)
    assert not result["has_pending_ticks_after_scenario"]


@pytest.mark.parametrize("local", (False, True))
def test_all_contacts_have_disjoint_router_prefixes(local):
    bank = _bank(local)
    paths = plan_register_prefixes(bank, branch_y=bank.bounds.max.y+16)
    assert len(paths) == (849 if local else 1169)
    assert set(paths) == set(bank.access_faces())
    columns = sorted(path.branch_x for path in paths.values())
    assert min(b-a for a, b in zip(columns, columns[1:])) >= 3
