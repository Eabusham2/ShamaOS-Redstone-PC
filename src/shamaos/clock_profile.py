"""Select physical divider taps from actual layout timing, then rewire and recheck.

Memory, graphics and the CPU exchange synchronous multi-bit transactions.
Their local trees therefore share a matched launch epoch. Only input capture,
with a real asynchronous mailbox, can run on a separate faster clock.
"""
from __future__ import annotations

from .hardware.route_timing import delay_reader
from .hardware.speed_selector import lead_delays
from .input_schedule import InputSchedule, RAW

# Conservative selector and receipt reserves, in redstone ticks. The original
# counter's latest publication was 14,532. The entire pinned controller wrapper
# contains 9,819 ticks of diodes. The STEP fixture used 2,100-tick highs.
# These guard values do not qualify the new placement in an engine.
PUBLICATION_RESERVE = 14_532
WRAPPER_RESERVE = 9_819
STEP_HIGH = 2_100


def local_clock_limits(parts):
    """Extract immutable timing floors before choosing a shell tap.

    The panel sampler uses the raw clock. The capture producer is selected
    separately. The FIFO, CPU, GPU, adapters, bridge and optional connecting
    logic use matched branches of the core clock and exchange words every
    eligible edge. Private banks are checked later with their owner's paths.
    """
    from .system_build import PARTITION_SPECS
    from .shell_partition import SHELL_LOGIC_INSTANCE

    required = {name for name, _ in PARTITION_SPECS} - {"u_clock_control", "u_input"}
    if not required.issubset(parts):
        raise ValueError("incomplete local clock inventory")
    if "u_registers" in parts:
        required.add("u_registers")
    if SHELL_LOGIC_INSTANCE in parts:
        required.add(SHELL_LOGIC_INSTANCE)
    bounds = {}
    for name in sorted(required):
        report = parts[name].register_timing()
        if (not report or report.get("complete") is not True or report.get("hold_ok") is False
                or report.get("unsupported_cells") or report.get("generated_clock_domains")):
            raise ValueError(f"unresolved local clock or hold on {name}")
        if name == SHELL_LOGIC_INSTANCE and report.get("registers")==0:
            continue
        limit = report.get("minimum_clock_period_ticks")
        if (not report.get("registers") or type(limit) is not int or limit < 1
                or report.get("clock_period_ok") is not True):
            raise ValueError(f"missing local period for {name}")
        setup = report.get("minimum_period_ticks")
        if setup is not None and (type(setup) is not int or setup<0 or report.get("hold_ok") is not True):
            raise ValueError(f"missing local setup or hold report on {name}")
        bounds[name] = max(limit, setup or 0)
    return bounds


def _admitted_delay(controller):
    from .hardware.plate_clock import PlateClock
    if type(controller) is PlateClock:
        from .hardware.clock_binding import ADMITTED_TICKS
        # The stacked emitter requires both the phase proof and its
        # matching immutable block inventory. Other controllers retain
        # their own full-corridor allowance.
        controller.audit()
        return ADMITTED_TICKS
    return WRAPPER_RESERVE+lead_delays()[1]


def _selector_floor(controller):
    """Bound the pre-route trials using only the actual counter template.

    A matched publication shifts both the clock source and all timestamp
    bits by the same duration. Keep the receiver and STEP allowances.
    External differences are measured again on the assembled clock tree.
    """
    from .hardware.counter_publication import publication
    proof = publication(controller)
    inhibit,_ = lead_delays()
    if proof is None:
        return 2*(PUBLICATION_RESERVE+inhibit+12)
    if (proof["registers"]!=64 or type(proof["skew_ticks"]) is not int
            or proof["skew_ticks"]<0):
        raise ValueError("incomplete physical time counter publication")
    return 2*(proof["skew_ticks"]+max(inhibit,_admitted_delay(controller)+STEP_HIGH)+12)


def first_local_schedule(capture, fifo, limits, *, delivery=0, feedback=0, raw_period_ticks=RAW,
                         controller=None):
    """Try the first period which can fit every measured local circuit.

    Do not use the far-end phase, STEP or external storage margins as
    fixed estimates. Those require a real connection for the chosen tap.
    """
    from .input_schedule import choose_schedule

    sampler = choose_schedule(capture, fifo, feedback=feedback, delivery=delivery,
                              raw_period_ticks=raw_period_ticks)
    needs = dict(limits)
    needs.update(u_input=fifo["minimum_period_ticks"],
                 u_input_capture=capture["minimum_period_ticks"]["queue_clk"])
    needs["capture reserve"] = 4*sampler.capture
    needs["input delivery"] = delivery
    if controller is not None and getattr(controller,"raw_period_ticks",RAW)!=raw_period_ticks:
        raise ValueError("controller rate differs from the clock search")
    needs["selector guard"] = _selector_floor(controller)
    if any(type(n) is not int or n < 0 for n in needs.values()):
        raise ValueError("invalid local clock requirement")
    earliest = {}
    for name, ticks in needs.items():
        for bit in range(sampler.capture_bit+2,18):
            if InputSchedule(sampler.capture_bit, bit, raw_period_ticks).queue >= ticks:
                earliest[name] = bit
                break
        else:
            raise ValueError(f"{name} cannot settle at any supported tap")
    chosen = InputSchedule(sampler.capture_bit, max(earliest.values()), raw_period_ticks)
    return chosen, dict(local_ticks=needs, earliest_taps=earliest, requested=chosen.report(),
                        critical=max(needs,key=needs.get), native_runtime_verified=False)


class MailboxWindow(ValueError):
    """An already wired panel requires a longer producer interval."""
    def __init__(self, minimum):
        if type(minimum) is not int or minimum < 1:
            raise ValueError("invalid observed mailbox interval")
        super().__init__(f"input feedback needs {minimum} ticks")
        self.minimum = minimum


def connect_local_clock(bridge, fifo, parts, connect, *, seed=None):
    """Bind real receiver periods first. Widen only when routes require it."""
    from .hardware.partition_placement import PlacementError

    if seed is not None and not isinstance(seed,InputSchedule):
        raise ValueError("an initial clock choice requires two real counter taps")
    raw = getattr(parts.get("u_clock_control"),"raw_period_ticks",RAW)
    if seed is not None and seed.raw_period_ticks!=raw:
        raise ValueError("clock seed does not match the physical oscillator")
    fixed = local_clock_limits(parts)
    feedback = delivery = 0
    tried = set()
    history = []
    while True:
        requested, report = first_local_schedule(bridge,fifo,fixed,delivery=delivery,feedback=feedback,
                                                 raw_period_ticks=raw,controller=parts.get("u_clock_control"))
        # A previous physical measurement can avoid spending an entire
        # route on a known capture miss. It never lowers a measured floor.
        # Rebind and check the candidate, including final faster tap trials.
        if seed is not None:
            report["seed"] = seed.report()
            requested = InputSchedule(max(requested.capture_bit,seed.capture_bit),
                                      max(requested.core_bit,seed.core_bit),raw)
        for k in dict.fromkeys((requested.core_bit,17)):
            schedule = InputSchedule(requested.capture_bit,k,raw)
            if schedule in tried:
                raise ValueError("local clock search made no progress")
            tried.add(schedule)
            try:
                logic, minimum, bound = connect(schedule)
            except MailboxWindow as error:
                if error.minimum <= schedule.capture:
                    raise ValueError("new capture limit would not change the clock") from error
                # Changing only the CPU tap cannot repair a capture miss.
                # Rebind the earliest producer edge before any expensive
                # projection of this inadmissible geometry.
                feedback = max(feedback, error.minimum)
                history.append(dict(core_bit=k, capture_bit=schedule.capture_bit,
                                    feedback_minimum_ticks=feedback, rejected=str(error)))
                break
            except PlacementError as error:
                if k == 17:
                    raise
                # The fast local tap may not survive connection. One ceiling
                # pass can establish a rigid placement. Intermediate taps then
                # reuse that placement rather than repeating the entire search.
                history.append(dict(core_bit=k,capture_bit=schedule.capture_bit,
                                    rejected=str(error)[:300]))
                continue
            if type(minimum) is not int or type(bound) is not int or min(minimum,bound)<=0:
                raise ValueError("missing mailbox timing after connecting local clocks")
            feedback,delivery = max(feedback,bound),max(delivery,minimum)
            history.append(dict(core_bit=k, capture_bit=schedule.capture_bit,
                                delivery_minimum_ticks=minimum,feedback_minimum_ticks=bound))
            if bound<=schedule.capture and minimum<=schedule.queue:
                report.update(initial=schedule.report(), connection_trials=history)
                return schedule,logic,minimum,bound,report
            break


def restore_compact_routes(logic, *, layered=False):
    """A tap change replaces the shell. Refit data and clock wires on it.

    The old tap's wire coordinates cannot be reused. The added timer
    endpoints may already occupy them. Recheck the repeater delays on
    the new shell and keep all physical child placements fixed.
    """
    from dataclasses import replace
    from .hardware.shell_clock import shorten_data_trunks
    from .hardware.short_clock import reclaim_clock_rows
    from .machine_timing import qualify_interconnect

    shell = logic.shell
    initial = shell.wiring
    suffixes = [("routed", initial)]
    for method in ("interior","bundled"):
        option = shorten_data_trunks(initial, shell.routing, maximum_y=shell.maximum_y,
                                     bundle=method=="bundled")
        if option is not initial:
            suffixes.append((method,option))
    for label, wiring in tuple(suffixes):
        compact = reclaim_clock_rows(wiring, shell.routing)
        if compact is not wiring:
            suffixes.append((label+"-clock", compact))

    def size(wiring):
        r = wiring.resources
        return (r["exact_chunk_count"],r["emitted_route_placements"],r["maximum_single_net_repeater_ticks"])

    if layered:
        from .hardware.layered_trunks import stack_data_trunks
        label, candidate = min(suffixes, key=lambda item:size(item[1]))
        stacked = stack_data_trunks(candidate,shell.routing)
        if stacked is not candidate:
            suffixes.append((label+"-layered",stacked))
        if shell.source.get("height_buses"):
            from .hardware.shell_reflow import retune_shell
            fixed = {"u_"+n for n in shell.local_banks.names} if getattr(shell,"local_banks",None) else ()
            arranged = retune_shell(candidate,shell.routing,maximum_y=shell.maximum_y,
                                    preserve_macros=fixed)
            if arranged is not candidate:
                suffixes.append((label+"-reflow",arranged))
            if getattr(shell,"local_banks",None):
                from .hardware.through_rows import through_rows
                key,paired = min(suffixes,key=lambda item:size(item[1]))
                across = through_rows(paired,shell.routing,preserve_macros=fixed)
                if across is not paired:
                    suffixes.append((key+"-through",across))

    baseline = size(initial)
    rejected = []
    for label,wiring in sorted(suffixes, key=lambda pair:size(pair[1])):
        if wiring is initial:
            break
        if any(x>y for x,y in zip(size(wiring),baseline,strict=True)):
            continue
        source = dict(shell.source)
        trial = replace(logic,shell=replace(shell,source=source,wiring=wiring))
        try:
            qualify_interconnect(trial)
        except ValueError as error:
            # A shorter divider interval can require the final diode
            # program on an otherwise valid grid. Recheck the entire
            # repaired assembly before the candidate enters selection.
            from .hardware.data_runs import fit_data_runs
            repaired = fit_data_runs(trial,allow_setup_repair=True)
            if repaired is trial:
                rejected.append(dict(method=label,reason=str(error)[:300]))
                continue
            qualify_interconnect(repaired)
            trial = repaired
            wiring,source = trial.shell.wiring,trial.shell.source
        source["clock_wire_refit"] = dict(selected=label, rejected=rejected,
            prior_chunks=baseline[0], wire_chunks=size(wiring)[0],
            prior_placements=baseline[1], wire_placements=size(wiring)[1])
        return trial
    shell.source["clock_wire_refit"] = dict(selected="routed",rejected=rejected,
                                           wire_chunks=baseline[0],wire_placements=baseline[1])
    return logic


def selector_paths(logic, reports):
    """Follow both tap wires and every variable timestamp bit to its receiver."""
    from .hardware.counter_publication import publication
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
    control, _ = lead_delays()
    admitted = _admitted_delay(gate)
    # The phase and upper timestamp bits change on a falling fast edge.
    # Both must settle with margin before the next possible rising edge.
    # A matched publication delays both the data launch and its clock
    # launch by the same amount. Do not subtract that common delay from
    # the actual STEP path, reset acknowledgment or selector lead.
    word = publication(gate)
    publication_skew = PUBLICATION_RESERVE if word is None else word["skew_ticks"]
    guard = publication_skew + abs(phase-fast) + control + 12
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
                   fast+clock+admitted+STEP_HIGH-measured[cpu[i]]-row["min_ticks"])
    ticket = wires.timing["step"]
    if ticket["source_to_tag_c_ticks"] != ticket["source_to_tag_d_ticks"]:
        raise ValueError("STEP ticket not phase matched")
    return dict(fast_wire_ticks=fast, phase_wire_ticks=phase, timer_bits=63-bit,
                admitted_delay_bound_ticks=admitted,
                publication=word, publication_skew_bound_ticks=publication_skew,
                phase_half_ticks=guard, timer_half_ticks=publication_skew+skew+12,
                step_half_ticks=STEP_HIGH+ticket["source_to_tag_c_ticks"]+ticket["tag_q_return_wire_ticks"],
                native_runtime_verified=False)


def retime_reports(reports, schedule):
    """Re-evaluate immutable per-component delays at the fastest selected tap."""
    for name, original in tuple(reports.items()):
        if name in ("u_input","u_input_capture") or not original.get("registers"):
            continue
        period = schedule.raw_period_ticks if name=="u_panel_sample" else schedule.queue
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


def faster_candidates(timing, *, controller=None):
    """Internal paths cannot be improved by moving only the clock contacts."""
    if timing.get("static_violations") or not timing.get("clock_profile"):
        return
    profile = timing["clock_profile"]
    # All primary domains are bound again after the change. Use the fastest
    # possible tap allowed by immutable local paths and the capture ratio.
    fixed = max([profile["local_minimum_ticks"]["capture reserve"],
                 _selector_floor(controller),
                 *(v for name,v in profile["local_minimum_ticks"].items() if name.startswith("u_"))])
    for bit in range(profile["capture_bit"]+2,profile["core_bit"]):
        schedule=InputSchedule(profile["capture_bit"],bit,profile.get("raw_period_ticks",RAW))
        if schedule.queue >= fixed:
            yield schedule

def _require_profile(report, schedule):
    """Both the first choice and any replacement need the full timing receipt."""
    row = report.get("clock_profile", {})
    minimum = row.get("minimum_period_ticks")
    if (report.get("static_violations") != [] or
            any(row.get(k) != v for k,v in schedule.report().items())
            or report.get("nominal_core_period_ticks") != schedule.queue
            or report.get("nominal_raw_period_ticks",RAW)!=schedule.raw_period_ticks
            or report.get("panel_transport",{}).get("raw_period_ticks",RAW)!=schedule.raw_period_ticks
            or row.get("statically_eligible") is not True
            or type(minimum) is not int or not 0 < minimum <= schedule.queue
            or row.get("turbo_margin_ticks") != schedule.queue-minimum
            or row.get("normal_margin_ticks") != 2*schedule.queue-minimum
            or row.get("high_ticks") != schedule.queue//2
            or (bounds := row.get("local_minimum_ticks")) != limits(report)
            or minimum != max(bounds.values()) or bounds.get(row.get("critical")) != minimum):
        raise ValueError("physical clock report refers to an unsafe or different tap")


def select_routed_profile(original, reconnect):
    """Return a fully checked tap. Never emit an unsafe fast first attempt."""
    from .worldio import WorldWriteError

    _, footprint, timing = original
    if not timing:
        return original
    speed = timing.get("clock_profile")
    plan = timing.get("local_clock_plan")
    if not speed and not plan:
        return original
    rejected = timing.get("static_violations", [])
    recovery = bool(rejected)
    if recovery:
        # Only the locally seeded route may need a slower exterior
        # connection. Without its exact binding a retap is ineligible.
        if not plan:
            return original
        binding = plan["initial"]
        current = InputSchedule.from_report(binding)
        if timing["nominal_core_period_ticks"] != current.queue:
            raise ValueError("clock plan does not describe the failed connection")
        candidates = (InputSchedule(current.capture_bit,k,current.raw_period_ticks)
                      for k in range(current.core_bit+1,18))
        trials = [dict(core_bit=current.core_bit,rejected=", ".join(rejected))]
    else:
        if not speed or speed.get("statically_eligible") is not True:
            raise ValueError("a routed clock needs an eligible timing profile")
        current = InputSchedule.from_report(speed)
        _require_profile(timing, current)
        logic = getattr(original[0],"logic",None)
        controller = dict(getattr(logic,"partitions",())).get("u_clock_control")
        candidates = faster_candidates(timing,controller=controller)
        trials = []

    before = footprint["computer"]
    for schedule in candidates:
        try:
            option = reconnect(schedule)
            _, measured, report = option
            if not report or report.get("static_violations") != []:
                raise ValueError("static timing failure: " + str((report or {}).get("static_violations")))
            profile = report.get("clock_profile",{})
            _require_profile(report, schedule)
            after = measured["computer"]
            # Keep a working reference compact. If the original failed
            # timing it cannot be used to veto a safe route on size alone.
            if not recovery and any(after[k] > before[k] for k in
                    ("occupied_horizontal_chunks","chunk_width","chunk_depth")):
                raise ValueError("retimed layout increases the occupied count or a footprint dimension")
        except (ValueError, WorldWriteError) as error:
            trials.append({"core_bit":schedule.core_bit,"rejected":str(error)[:300]})
            continue
        trials.append({"core_bit":schedule.core_bit,"selected":True})
        profile.update(trials=trials, previous_turbo_ticks=current.queue)
        return option
    if recovery:
        # The generator's existing static-violation gate blocks emission.
        timing["clock_search_failures"] = trials
    else:
        speed.update(trials=trials+[{"core_bit":current.core_bit,"selected":True}])
    return original
