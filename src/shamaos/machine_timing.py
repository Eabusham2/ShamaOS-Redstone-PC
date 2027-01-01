"""Static register and directed inter-component timing for a wired machine."""
from __future__ import annotations

from collections import Counter
import re

from .hardware.clock import CLOCK_HALF_PERIOD
from .hardware.logic import template_for
from .hardware.register_timing import analyze_register_timing
from .hardware.route_timing import delay_reader


RAW_PERIOD = 2 * CLOCK_HALF_PERIOD
# Maximum placement budget. The final routed profile sets the actual period.
CORE_PERIOD = RAW_PERIOD * (1 << 18)


def period_for(name):
    return RAW_PERIOD if name in ("u_input_capture", "u_panel_sample") else CORE_PERIOD


def component_timing_problem(name, report):
    """Reject unsafe local layouts before scoring their footprint.

    Capture has two clocks. Its initial raw-period report is provisional
    until the producer tap is chosen. Check the actual admissible range
    and the crossing analysis here, then recheck the chosen tap after routing.
    """
    if not report or report.get("unsupported_cells") or report.get("generated_clock_domains"):
        return "missing or unsupported register timing"
    if name == "u_input_capture":
        from .input_schedule import InputSchedule
        detail = report.get("mailboxes")
        if not detail or not detail["controls_ok"] or not detail["hold_ok"]:
            return "unsafe mailbox crossing"
        maximum = InputSchedule(15)
        required = detail["minimum_period_ticks"]
        if required["clk"] > maximum.capture or required["queue_clk"] > maximum.queue:
            return "no available input clock meets the mailbox period"
        return None
    if report.get("complete") is not True:
        return report.get("reason", "incomplete register timing")
    if report["registers"] and report["clock_period_ok"] is not True:
        return "unsafe or unresolved clock period"
    for key in ("setup_ok", "hold_ok"):
        if report[key] is False or any(d["synchronous_captures"] and d[key] is not True for d in report["domains"]):
            return f"unsafe or unresolved {key.removesuffix('_ok')} timing"
    if name == "u_input" and "input_fifo" in report:
        fifo = report["input_fifo"]
        if not fifo["hold_ok"] or fifo["minimum_period_ticks"] > CORE_PERIOD:
            return "unsafe input queue timing"
    return None


def _apply_input_periods(reports, schedule):
    """Apply the strict input apertures to the clocks actually wired in the shell."""
    fifo, bridge = reports["u_input"], reports["u_input_capture"]
    for report, detail, periods in (
            (fifo, fifo["input_fifo"], {"clk": schedule.queue}),
            (bridge, bridge["mailboxes"], {"clk":schedule.capture, "queue_clk":schedule.queue})):
        needed = detail["minimum_period_ticks"]
        required = needed if isinstance(needed, dict) else {"clk":needed}
        if set(periods) != set(required) or set(periods) != {d["clock"]["port"] for d in report["domains"]}:
            raise ValueError("timing analysis lost an input clock domain")
        for domain in report["domains"]:
            name = domain["clock"]["port"]
            hold = (detail["domains"][name]["minimum_hold_margin_ticks"]
                    if "domains" in detail else detail["minimum_hold_margin_ticks"])
            domain.update(period_ticks=periods[name], minimum_period_ticks=required[name],
                          setup_ok=periods[name] >= required[name], minimum_hold_margin_ticks=hold, hold_ok=hold >= 0)
        ok = all(periods[name] >= required[name] for name in periods)
        report.update(period_ticks=schedule.queue if report is fifo else None,
                      assigned_periods=periods, setup_ticks=12, hold_ticks=12,
                      minimum_hold_margin_ticks=detail["minimum_hold_margin_ticks"],
                      minimum_period_ticks=max(required.values()), minimum_clock_period_ticks=max(required.values()),
                      setup_ok=ok, hold_ok=detail["hold_ok"], clock_period_ok=ok,
                      status="analyzed" if report["complete"] and ok and detail["hold_ok"] else "incomplete")
        if not ok or not detail["hold_ok"]:
            raise ValueError("assigned input clock fails setup or hold")


def _port(end):
    macro = re.fullmatch(r"macro:\\?(.+)\[(\d+)\]", end.name)
    if macro:
        return macro[1], end.pin, int(macro[2])
    return None


def _stage_bounds(row, clocks, owner):
    clock = row.get("clock")
    if clock is None or row.get("mixed_clocks") or row.get("generated_clock"):
        return None
    label = f"{owner}.{clock['port']}[{clock['index']}]"
    if label not in clocks:
        return None
    return clocks[label], row["min_ticks"], row["max_ticks"]


def _check_clock_coverage(wiring, reports):
    """Require a routed clock for every reported domain and vice versa.

    The clock island, pulse latches and private banks have separate timing
    models. Only the audited mailbox is allowed two asynchronous input clocks.
    """
    from .system_build import PRIVATE_BANKS
    from .shell_partition import SHELL_LOGIC_INSTANCE

    special = {"u_clock_control", "u_panel_pulse"}
    special.update(bank for group in PRIVATE_BANKS.values() for bank in group)
    schedule = wiring.panel_schedule
    loads = {load.owner: load for load in wiring.loads.values()}
    arrivals = {}
    for net in wiring.timing["domains"]:
        for label, ticks in net["arrivals"].items():
            if label in arrivals or label not in loads or ticks != net["ticks"]:
                raise ValueError(f"inconsistent routed clock arrival for {label}")
            arrivals[label] = net["source"].replace("\\", ""), net["pin"]
    if loads.keys() != arrivals.keys() or len(loads) != len(wiring.loads):
        raise ValueError("shell clock load inventory differs from the routed arrivals")

    matched = set()
    for name, report in reports.items():
        if name in special:
            continue
        bridge = schedule is not None and name == "u_input_capture"
        if (report.get("unsupported_cells") or report.get("generated_clock_domains")
                or (not bridge and report.get("complete") is not True)):
            reason = report.get("reason", "missing register analysis")
            raise ValueError(f"incomplete timing for {name}: {reason}")
        if bridge:
            detail = report["mailboxes"]
            if detail["controls_ok"] is not True or detail["hold_ok"] is not True:
                raise ValueError(f"unqualified crossing in {name}")
        domains = report["domains"]
        if sum(d["registers"] for d in domains) != report["registers"]:
            raise ValueError(f"timing omitted registers in {name}")
        if domains and type(report.get("clock_period_ok")) is not bool:
            raise ValueError(f"missing clock period verdict for {name}")
        if schedule and name != SHELL_LOGIC_INSTANCE and not domains:
            raise ValueError(f"missing clock domain for {name}")
        for domain in domains:
            clock = domain["clock"]
            if not clock or domain["generated_clock"]:
                raise ValueError(f"unresolved clock for {name}")
            pin = clock["port"]
            label = f"{name}.{pin}[{clock['index']}]"
            load = loads.get(label)
            if (not load or label in matched or load.registers != domain["registers"]
                    or load.ticks != domain["min_clock_ticks"] or load.ticks != domain["max_clock_ticks"]):
                raise ValueError(f"unmatched clock receivers on {label}")
            if domain["synchronous_captures"] and any(
                    type(domain.get(key)) is not bool for key in ("setup_ok", "hold_ok")):
                raise ValueError(f"unresolved synchronous timing on {label}")
            if schedule:
                expected = ("macro:u_clock_control[0]", "core_clk")
                if name == "u_panel_sample":
                    expected = ("port:clk[0]", "clk")
                elif bridge and pin == "clk":
                    expected = (f"macro:u_clock_control[{schedule.capture_bit}]", "time_counter")
                if arrivals[label] != expected:
                    raise ValueError(f"wrong physical clock source on {label}")
            matched.add(label)

    # The outer flip-flops and the controller's raw input are timed by
    # check_clock_arrivals, outside the mapped partition reports.
    extra = loads.keys() - matched - wiring.tile.physical.cell_types.keys() - {"u_clock_control.clk[0]"}
    if extra:
        raise ValueError(f"clock receiver without register timing: {min(extra)}")


def _across_shell(wiring, reports, *, transfers=False):
    clocks = {}
    for domain in wiring.timing["domains"]:
        for pin, ticks in domain["arrivals"].items():
            if pin in clocks:
                raise ValueError("duplicate physical shell clock receiver")
            clocks[pin] = domain["bit"], ticks
    launches, captures = {}, {}
    for owner, report in reports.items():
        for label, collection in (("register_to_output", launches), ("input_to_register", captures)):
            for row in report.get(label, ()):
                key = owner, row["port"], row["index"]
                if key in collection:
                    raise ValueError("repeated register timing port")
                collection[key] = _stage_bounds(row, clocks, owner)
    tile = wiring.tile
    for name in tile.physical.cell_types:
        if name in clocks:
            launches[name, "Q"] = (clocks[name], 7, 7)
            captures[name, "D"] = (clocks[name], 0, 0)

    domains = {}
    pending = Counter()
    dff = template_for("DFF")
    read = delay_reader(tile)
    for net in tile.physical.nets:
        driver = _port(net.source) or (net.source.name, net.source.pin)
        start = launches.get(driver)
        if start is None:
            pending["non_register_or_unresolved_launch"] += len(net.sinks)
            continue
        for wire in read(net):
            receiver = _port(wire.sink) or (wire.sink.name, wire.sink.pin)
            end = captures.get(receiver)
            if end is None:
                pending["non_register_or_unresolved_capture"] += 1
                continue
            (bit, launch), first, last = start
            (capture_bit, capture), earliest, latest = end
            if capture_bit != bit:
                pending["asynchronous_clock_crossing"] += 1
                continue
            input_path = receiver[0] in ("u_input", "u_input_capture", "u_panel_sample")
            setup = last + wire.ticks + latest + launch - capture + (12 if input_path else dff.setup_ticks)
            hold = first + wire.ticks + earliest + launch - capture - (12 if input_path else dff.hold_ticks)
            group = domains.setdefault(bit, dict(clock_bit=bit, direct_paths=0, minimum_period_ticks=0,
                                                 minimum_hold_margin_ticks=None))
            group["direct_paths"] += 1
            witness = dict(launch=list(driver), capture=list(receiver), shell_ticks=wire.ticks)
            if setup > group["minimum_period_ticks"]:
                group.update(minimum_period_ticks=setup, critical_setup=witness)
            if group["minimum_hold_margin_ticks"] is None or hold < group["minimum_hold_margin_ticks"]:
                group.update(minimum_hold_margin_ticks=hold, critical_hold=witness)
    direct = {"domains": list(domains.values()), "other_sink_uses": dict(pending)}
    if not transfers:
        return direct
    from .through_timing import through_shell
    through, exterior = through_shell(wiring, reports, launches, captures,
                                      lambda end: _port(end) or (end.name,end.pin))
    return direct, through, exterior


def interconnect_timing(logic):
    """Time the connected components without requiring any external devices."""
    reports = {}
    for name, part in logic.partitions:
        if hasattr(part, "register_timing"):
            report = part.register_timing()
        elif hasattr(part, "placed"):
            report = analyze_register_timing(part.plan, part.placed, period_ticks=period_for(name),
                                             include_transfers=True)
        else:
            report = None
        if report is None:
            report = dict(status="specialized", complete=False, runtime_verified=False,
                          reason="specialized controller with internal clock sources")
        reports[name] = report
    wiring = logic.shell.wiring
    schedule = wiring.panel_schedule
    core_period = schedule.queue if schedule else CORE_PERIOD
    raw_period = schedule.raw_period_ticks if schedule else RAW_PERIOD
    if schedule:
        from .clock_profile import retime_reports
        retime_reports(reports, schedule)
        _apply_input_periods(reports, schedule)
    _check_clock_coverage(wiring, reports)
    handoffs, through, exterior = _across_shell(wiring, reports, transfers=True)
    for report in reports.values():
        report.pop("transfer_graph", None)
    stacks = {}
    if "u_call_stack" in reports or "u_data_stack" in reports:
        from .stack_links import stack_timing
        from .system_build import PRIVATE_BANKS
        for owner, pins in PRIVATE_BANKS.items():
            if any(pin in reports for pin in pins):
                stacks.update(stack_timing(logic, reports[owner], period=core_period, owner=owner))
    violations = [name for name, r in reports.items()
                  if any(r.get(k) is False for k in ("clock_period_ok", "setup_ok", "hold_ok"))]
    for group in (*handoffs["domains"], *through["domains"]):
        source = next(d for d in wiring.timing["domains"] if d["bit"] == group["clock_bit"])
        period = {"clk": raw_period, "core_clk": core_period}.get(source["pin"])
        if schedule and source["pin"] == "time_counter":
            period = {f"macro:u_clock_control[{schedule.capture_bit}]":schedule.capture}.get(
                          source["source"].replace("\\", ""))
        group["period_ticks"] = period
        group["setup_ok"] = period >= group["minimum_period_ticks"] if period is not None else None
        group["hold_ok"] = group["minimum_hold_margin_ticks"] >= 0
        if group["hold_ok"] is False or group["setup_ok"] is not True:
            violations.append(f"shell-bit-{group['clock_bit']}")
    return dict(components=reports, direct_register_handoffs=handoffs, private_memory=stacks,
                combinational_handoffs=through, static_violations=violations), exterior


def _handoffs(result):
    return [domain for key in ("direct_register_handoffs", "combinational_handoffs")
            for domain in result[key]["domains"]]


def external_clock_requirements(logic):
    """Compare minimum intervals on fixtures driven by an external clock."""
    result, _ = interconnect_timing(logic)
    return _handoffs(result)


def qualify_interconnect(logic):
    """Check the real clock domains before accepting a placement on size."""
    result, _ = interconnect_timing(logic)
    if result["static_violations"]:
        raise ValueError("unsafe component handoffs on " + ", ".join(result["static_violations"]))
    return _handoffs(result)


def power_paths(prepared):
    """Follow the switch to both the enable input and the startup receiver."""
    from .hardware.clock import clock_ports, oscillator_half_period, RAW_PERIOD, FAST_PERIOD, PROFILE_58, PROFILE_56, PROFILE_42
    from .hardware.route_timing import delay_reader
    logic = prepared.logic
    wiring = logic.shell.wiring
    oscillator = clock_ports(prepared.clock_origin)
    control = dict(logic.partitions)["u_clock_control"]
    pins = {"power":logic.input_ports["power_switch"][0],"clock":logic.input_ports["clk"][0]}
    targets = {control.input_ports["power_switch"][0]:"power",control.input_ports["clk"][0]:"clock"}
    harness = {}
    for path in prepared.fabric_routes.iter_delays():
        if path.name in pins:
            if (path.sink in harness or type(path.ticks) is not int or path.ticks<0):
                raise ValueError("ambiguous oscillator wiring")
            harness[path.sink] = path
    enable = harness.get(oscillator.enable)
    if (not enable or set(harness)!={*pins.values(),oscillator.enable} or enable.name!="power"
            or harness[pins["power"]].source!=enable.source
            or harness[pins["clock"]].source!=oscillator.clock):
        raise ValueError("wrong power or clock branch")
    read = delay_reader(wiring.tile)
    receivers = {}
    for net in wiring.tile.physical.nets:
        if not any(end.pos in targets for end in net.sinks):
            continue
        for wire in read(net):
            key = targets.get(wire.sink.pos)
            if key is None:
                continue
            if key in receivers or pins[key]!=wire.source.pos or harness[pins[key]].name!=key:
                raise ValueError("wrong startup contact")
            receivers[key] = harness[pins[key]].ticks + wire.ticks
    if receivers.keys()!=pins.keys():
        raise ValueError("missing startup receiver")
    # First rising edges observed at the output pins in the native
    # phase sweep, measured from the drive at the oscillator enable.
    raw = wiring.panel_schedule.raw_period_ticks
    oscillator_half_period(raw)
    startup = {RAW_PERIOD:157, FAST_PERIOD:151, PROFILE_58:145, PROFILE_56:143, PROFILE_42:129}[raw]
    lead = enable.ticks+startup+receivers["clock"]-receivers["power"]
    return dict(enable_wire_ticks=enable.ticks,oscillator_start_ticks=startup,
                power_wire_ticks=receivers["power"],clock_wire_ticks=receivers["clock"],
                power_lead_ticks=lead,complete_machine_runtime_verified=False)


def machine_timing(prepared, *, geometry=None):
    """Recheck the winner at its final offset with the actual device routes."""
    internal, exterior = interconnect_timing(prepared.logic)
    wiring = prepared.logic.shell.wiring
    violations = internal["static_violations"]
    adapters = {}
    screen = None
    core_period = wiring.panel_schedule.queue if wiring.panel_schedule else CORE_PERIOD
    if wiring.panel_schedule:
        from .memory_timing import memory_timing
        from .display_timing import display_timing
        if wiring.panel_report["feedback_setup_margin_ticks"] < 0:
            violations.append("input-latch-feedback")
        if geometry is None:
            raise ValueError("the compact machine requires its physical memory geometry")
        adapters = memory_timing(prepared, geometry, internal["components"], period=core_period)
        violations.extend(f"memory-{key}" for key,row in adapters.items() if not row["phase_ok"])
        screen = display_timing(prepared, geometry, exterior, period=core_period)
        if not screen["phase_ok"]:
            violations.append("display-latches")
    result = dict(**internal, memory_transactions=adapters, display_latches=screen,
                shell_clocks=wiring.timing, input_acknowledgment=wiring.acknowledgment,
                panel_transport=wiring.panel_report,
                device_buses=prepared.fabric_routes.bus_timing,
                nominal_raw_period_ticks=wiring.panel_schedule.raw_period_ticks if wiring.panel_schedule else RAW_PERIOD,
                nominal_core_period_ticks=core_period,
                complete_machine_timing_verified=False, runtime_verified=False,
                scope="Register paths, synchronous handoffs through routed gates, memory sequencing and device skew. "
                      "Asynchronous crossings, pulse integrity and native transactions require runtime qualification.")
    source = getattr(prepared.logic.shell, "source", {})
    if wiring.panel_schedule and wiring.panel_schedule.raw_period_ticks!=RAW_PERIOD:
        from .hardware.clock_control import check_clock_rate
        controller = dict(prepared.logic.partitions)["u_clock_control"]
        settings = check_clock_rate(controller,wiring.panel_schedule.raw_period_ticks)
        if prepared.metadata.get("oscillator")!=settings:
            raise ValueError("controller or oscillator differs from the routed clock")
        result["oscillator"] = settings
        result["power_paths"] = power_paths(prepared)
        if result["power_paths"]["power_lead_ticks"]<0:
            violations.append("late-startup-power")
    for key in ("local_clock_plan", "clock_wire_refit", "data_runs"):
        if key in source:
            result[key] = source[key]
    if wiring.panel_schedule and not violations:
        from .clock_profile import identify, limits, selector_paths
        from .input_schedule import delivery_period
        result["selector_paths"] = selector_paths(prepared.logic, internal["components"])
        result["delivery_minimum_ticks"] = delivery_period(prepared.logic)
        profile = identify(wiring.panel_schedule, limits(result))
        result["clock_profile"] = profile
        if not profile["statically_eligible"]:
            violations.append("unsafe-clock-profile")
    return result
