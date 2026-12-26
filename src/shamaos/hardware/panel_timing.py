"""Match all sampled keys through actual pulse circuits and both shell legs."""
from __future__ import annotations

from ..input_schedule import InputSchedule
from ..native_input_lifecycle import GATES
from .route_timing import delay_reader


def _schedule(tile, parts):
    taps = parts["u_clock_control"].output_ports["time_counter"]
    inputs = parts["u_input_capture"].input_ports
    drivers = {sink.pos: n.source.pos for n in tile.physical.nets for sink in n.sinks}
    a = taps.index(drivers[inputs["clk"][0]])
    core, = parts["u_clock_control"].output_ports["core_clk"]
    schedule = InputSchedule(a)
    if (drivers[parts["u_input"].input_ports["clk"][0]] != core
            or drivers[inputs["queue_clk"][0]] != core
            or schedule.capture != parts["u_panel_pulse"].period_ticks):
        raise ValueError("physical input clocks differ from the pulse bank")
    return schedule


def _lanes(tile, parts):
    from .shell_clock import _port_paths
    sampler, pulse, capture = (parts[key] for key in ("u_panel_sample","u_panel_pulse","u_input_capture"))
    starts = sampler.output_ports["sample"]
    inside = pulse.input_ports["sample"]
    outside = pulse.output_ports["held"]
    lead, hold = pulse.leading_ticks, pulse.hold_ticks
    launch = _port_paths(sampler, "register_to_output")
    receive = _port_paths(capture, "input_to_register")
    by_source = {n.source.pos:n for n in tile.physical.nets}
    result = []
    for pin, first, width in (("kb_rows",0,8), ("kb_cols",8,8), ("controller",16,10)):
        for i in range(width):
            bit = first+i
            a = by_source[starts[bit]]
            b = by_source[outside[bit]]
            receiver = capture.input_ports[pin][i]
            if (len(a.sinks) != 1 or a.sinks[0].pos != inside[bit]
                    or len(b.sinks) != 1 or b.sinks[0].pos != receiver):
                raise ValueError("mismatched sample/hold wiring")
            before, after = launch["sample",bit], receive[pin,i]
            if any(row["min_ticks"] != row["max_ticks"] or row["clock"] != {"port":"clk", "index":0}
                   for row in (before, after)):
                raise ValueError("ambiguous panel sample or capture timing")
            result.append((a.bit, b.bit, before["max_ticks"] + lead["held",bit] + after["max_ticks"],
                           hold["held",bit] - lead["held",bit]))
    return tuple(result)


def _arrivals(tile, nets, lanes):
    read = delay_reader(tile)
    for first, second, fixed, extension in lanes:
        a, = read(nets[first])
        b, = read(nets[second])
        yield a.ticks + b.ticks + fixed, extension


def check_panel(tile, lanes, schedule):
    nets = {n.bit:n for n in tile.physical.nets}
    arrivals = tuple(_arrivals(tile, nets, lanes))
    if len(arrivals) != 26 or len(set(arrivals)) != 1:
        raise ValueError("panel sample arrival or release skew")
    common, extension = arrivals[0]
    # A captured button is high for at least one full raw cycle. Allow
    # a full raw edge of skew between the two lines of the keyboard matrix.
    margin = extension - schedule.capture - GATES["setup_rt"] - GATES["hold_rt"]
    if margin < 0:
        raise ValueError("panel lines cannot overlap for a full acquisition interval")
    return dict(schedule.report(), lines=26, sample_to_capture_ticks=common,
                pulse_extension_ticks=extension, overlap_margin_ticks=margin)


def match_panel(tile, parts):
    from .shell_clock import _move_track, _pad_sink
    schedule = _schedule(tile, parts)
    lanes = _lanes(tile, parts)
    nets = {n.bit:n for n in tile.physical.nets}
    while True:
        arrivals = list(_arrivals(tile, nets, lanes))
        target = max(t for t, _ in arrivals)
        pending = []
        for (first, second, _, _), (tick, _) in zip(lanes, arrivals, strict=True):
            diff = target - tick
            a, b = nets[first], nets[second]
            room_a = tile._clock_endpoint(a, a.sinks[0])[2]
            room_b = tile._clock_endpoint(b, b.sinks[0])[2]
            if diff > room_a + room_b:
                _move_track(tile, a, diff - room_a - room_b)
                break
            pending.append((a, min(diff, room_a)))
            pending.append((b, max(0, diff-room_a)))
        else:
            for net, ticks in pending:
                _pad_sink(tile, net, net.sinks[0], ticks)
            return lanes, schedule, check_panel(tile, lanes, schedule)
