"""Select physical divider taps from actual layout timing, then rewire and recheck.

Memory, graphics and the CPU exchange synchronous multi-bit transactions.
Their local trees therefore share a matched launch epoch. Only input capture,
with a real asynchronous mailbox, can run on a separate faster clock.
"""
from __future__ import annotations

from .hardware.route_timing import delay_reader
from .hardware.speed_selector import lead_delays
from .input_schedule import InputSchedule

# Conservative selector and receipt reserves, in redstone ticks. The original
# counter's latest publication was 14,532. The entire pinned controller wrapper
# contains 9,819 ticks of diodes. The STEP fixture used 2,100-tick highs.
# These guard values do not qualify the new placement in an engine.
PUBLICATION_RESERVE = 14_532
WRAPPER_RESERVE = 9_819
STEP_HIGH = 2_100


def selector_paths(logic, reports):
    """Follow both tap wires and every variable timestamp bit to its receiver."""
    parts = dict(logic.partitions)
    gate = parts["u_clock_control"]
    wires = logic.shell.wiring
    taps = gate.output_ports["time_counter"]
    schedule = wires.panel_schedule
    bit = schedule.core_bit
    selector = gate.input_ports
    cpu = parts["u_cpu"].input_ports["time_counter"]
    expect = {selector["fast_tap"][0]: bit, selector["phase_tap"][0]: bit+1,
              **{cpu[i]: i for i in range(bit+1,64)}}
    if len(expect) != 65-bit:
        raise ValueError("counter selection aliases a timestamp receiver")
    measured = {}
    read = delay_reader(wires.tile)
    for net in wires.tile.physical.nets:
        if net.source.pos not in taps:
            continue
        for path in read(net):
            point = path.sink.pos
            if point not in expect:
                continue
            if point in measured or net.source.pos != taps[expect[point]]:
                raise ValueError("clock selector or timestamp ordered incorrectly")
            measured[point] = path.ticks
    if set(measured) != set(expect):
        raise ValueError("missing physical clock tap or timestamp connection")
    fast = measured[selector["fast_tap"][0]]
    phase = measured[selector["phase_tap"][0]]
    control, pulse = lead_delays()
    # The phase and upper timestamp bits change on a falling fast edge.
    # Both must settle with margin before the next possible rising edge.
    guard = PUBLICATION_RESERVE + abs(phase-fast) + control + 12
    core, = (d for d in wires.timing["domains"] if d["pin"]=="core_clk")
    clock = core["arrivals"]["u_cpu.clk[0]"]
    arrivals = {r["index"]:r for r in reports["u_cpu"]["input_to_register"]
                if r["port"]=="time_counter"}
    skew = 0
    for i in range(bit+1,64):
        row = arrivals.get(i)
        if (not row or row.get("generated_clock") or row.get("mixed_clocks") or
                row.get("clock")!={"port":"clk","index":0}):
            raise ValueError("unresolved CPU timer capture")
        # Both the preceding setup and following hold matter. Bound both
        # extremes of the additional delay inside the startup/STEP island.
        skew = max(skew, measured[cpu[i]]+row["max_ticks"]-fast-clock,
                   fast+clock+WRAPPER_RESERVE+pulse+STEP_HIGH-measured[cpu[i]]-row["min_ticks"])
    ticket = wires.timing["step"]
    if ticket["source_to_tag_c_ticks"] != ticket["source_to_tag_d_ticks"]:
        raise ValueError("STEP ticket not phase matched")
    return dict(fast_wire_ticks=fast, phase_wire_ticks=phase, timer_bits=63-bit,
                phase_half_ticks=guard, timer_half_ticks=PUBLICATION_RESERVE+skew+12,
                step_half_ticks=STEP_HIGH+ticket["source_to_tag_c_ticks"]+ticket["tag_q_return_wire_ticks"],
                native_runtime_verified=False)


def retime_reports(reports, schedule):
    """Re-evaluate immutable per-component delays at the fastest selected tap."""
    for name, original in tuple(reports.items()):
        if name in ("u_input","u_input_capture","u_panel_sample") or not original.get("registers"):
            continue
        period = schedule.queue
        # Reports may be shared across rigid shifts and candidate rates.
        row = dict(original)
        domains = [dict(domain) for domain in original["domains"]]
        row.update(domains=domains, period_ticks=period)
        for domain in domains:
            if domain.get("synchronous_captures"):
                domain["setup_ok"] = period >= domain["minimum_period_ticks"]
            domain["period_ticks"] = period
        if row["minimum_period_ticks"] is not None:
            row["setup_ok"] = period >= row["minimum_period_ticks"]
        limit = row.get("minimum_clock_period_ticks")
        if limit is None:
            raise ValueError(f"unqualified clock interval for {name}")
        row["clock_period_ok"] = period >= limit
        if not row["clock_period_ok"] or False in (row["setup_ok"],row["hold_ok"]):
            row["status"] = "violation"
        reports[name] = row


def limits(timing):
    """Collect actual local periods and phase margins from the entire machine."""
    from .memory_timing import _phase_margins
    panel = timing["panel_transport"]
    regions = {"capture reserve": 4*panel["capture_period_ticks"]}
    for name, record in timing["components"].items():
        if name=="u_panel_sample" or not record.get("registers"):
            continue
        if name=="u_input_capture":
            minimum = record["mailboxes"]["minimum_period_ticks"]["queue_clk"]
        else:
            minimum = record["minimum_clock_period_ticks"]
        if type(minimum) is not int or minimum < 1:
            raise ValueError("missing local clock bound")
        regions[name] = minimum
    for key in ("direct_register_handoffs","combinational_handoffs"):
        domains = timing[key]["domains"]
        core, = (d for d in timing["shell_clocks"]["domains"] if d["pin"]=="core_clk")
        regions[key] = max((d["minimum_period_ticks"] for d in domains if d["clock_bit"]==core["bit"]),default=0)
    for name,entry in timing["private_memory"].items():
        regions[name] = entry["nominal_period_ticks"] - min(entry["margins_ticks"].values())
    for name,bank in timing["memory_transactions"].items():
        lo,hi = 0, bank["period_ticks"]
        def fits(n):
            return min(_phase_margins(bank["paths"], n, bank["local_reserve_ticks"]).values()) >= 0
        if not fits(hi):
            raise ValueError("a failing memory phase cannot qualify a faster clock")
        while hi-lo>1:
            mid = (hi+lo)//2
            if fits(mid):
                hi=mid
            else:
                lo=mid
        regions[name+" transactions"] = hi
    screen = timing["display_latches"]
    regions["panel latches"] = screen["period_ticks"]-min(v["margin_ticks"] for v in screen["worst"].values())
    ack = timing["input_acknowledgment"]
    regions["input acknowledgment"] = timing["nominal_core_period_ticks"] - ack["setup_margin_ticks"]
    regions["input delivery"] = timing["delivery_minimum_ticks"]
    for key in ("phase_half_ticks","timer_half_ticks","step_half_ticks"):
        regions[key] = 2*timing["selector_paths"][key]
    return regions


def identify(schedule, bounds):
    """Both settings must fit. Normal skips alternate complete high pulses."""
    critical = max(bounds, key=bounds.get)
    minimum = bounds[critical]
    return {**schedule.report(), "local_minimum_ticks":bounds, "critical":critical,
            "minimum_period_ticks":minimum, "turbo_margin_ticks":schedule.queue-minimum,
            "normal_margin_ticks":2*schedule.queue-minimum, "high_ticks":schedule.queue//2,
            "clock_tree":"phase-matched core branches with independent mailbox capture",
            "statically_eligible":schedule.queue>=minimum,
            "native_runtime_verified":False}


def faster_candidates(timing):
    """Internal paths cannot be improved by moving only the clock contacts."""
    if timing.get("static_violations") or not timing.get("clock_profile"):
        return
    profile = timing["clock_profile"]
    # All primary domains are bound again after the change. Use the fastest
    # possible tap allowed by immutable local paths and the capture ratio.
    fixed = max([profile["local_minimum_ticks"]["capture reserve"],
                 2*(PUBLICATION_RESERVE+12),
                 *(v for name,v in profile["local_minimum_ticks"].items() if name.startswith("u_"))])
    for bit in range(profile["capture_bit"]+2,profile["core_bit"]):
        schedule=InputSchedule(profile["capture_bit"],bit)
        if schedule.queue >= fixed:
            yield schedule

def select_routed_profile(original, reconnect):
    """Return the fastest verified candidate or retain the original routing.

    Never publish a candidate based on a divided estimate alone. Every
    attempt must have a rebuilt bus, fully matched branches, freshly checked
    storage phases, and its own committed footprint and timing record.
    """
    from .worldio import WorldWriteError
    _, footprint, timing = original
    if not timing or not timing.get("clock_profile") or timing.get("static_violations"):
        return original
    speed = timing["clock_profile"]
    trials = []
    before = footprint["computer"]
    for schedule in faster_candidates(timing):
        try:
            option = reconnect(schedule)
            _, measured, report = option
            if not report or report.get("static_violations"):
                raise ValueError("static timing failure: " + str((report or {}).get("static_violations")))
            profile = report["clock_profile"]
            if (profile["core_bit"] != schedule.core_bit or profile["capture_bit"] != schedule.capture_bit
                    or profile["turbo_period_ticks"] != schedule.queue
                    or not profile["statically_eligible"] or profile["turbo_margin_ticks"] < 0):
                raise ValueError("physical clock report refers to an unsafe or different tap")
            # A few additional high timer wires must not undo compaction.
            after = measured["computer"]
            if any(100*after[k] > 101*before[k] for k in
                   ("occupied_horizontal_chunks","chunk_width","chunk_depth")):
                raise ValueError("retimed layout increases a footprint dimension by over one percent")
        except (ValueError, WorldWriteError) as error:
            trials.append({"core_bit":schedule.core_bit,"rejected":str(error)[:300]})
            continue
        trials.append({"core_bit":schedule.core_bit,"selected":True})
        profile.update(trials=trials, previous_turbo_ticks=speed["turbo_period_ticks"])
        return option
    speed.update(trials=trials+[{"core_bit":speed["core_bit"],"selected":True}])
    return original
