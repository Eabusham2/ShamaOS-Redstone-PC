"""Match sampled keys through their actual holding circuits and shell routes."""
from __future__ import annotations

from dataclasses import dataclass
from ..input_schedule import InputSchedule, RAW
from ..native_input_lifecycle import GATES
from .input_latch_bank import SET_TICKS, CLEAR_TICKS, LOOP_TICKS
from .route_timing import delay_reader


@dataclass(frozen=True)
class FeedbackPaths:
    samples: tuple
    receipts: tuple


def _schedule(tile, parts):
    taps = parts["u_clock_control"].output_ports["time_counter"]
    inputs = parts["u_input_capture"].input_ports
    drivers = {sink.pos: n.source.pos for n in tile.physical.nets for sink in n.sinks}
    a = taps.index(drivers[inputs["clk"][0]])
    core, = parts["u_clock_control"].output_ports["core_clk"]
    island = parts["u_clock_control"].input_ports
    if "fast_tap" in island:
        k = taps.index(drivers[island["fast_tap"][0]])
        if drivers[island["phase_tap"][0]] != taps[k+1]:
            raise ValueError("the controller needs two adjacent clock publications")
    else:
        k = 17  # Standalone raw panel fixtures have no speed selector.
    schedule = InputSchedule(a,k,getattr(parts["u_clock_control"],"raw_period_ticks",RAW))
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
    latched = "feedback" in pulse.input_ports
    if latched:
        returns = _port_paths(capture,"register_to_output")
    else:
        lead, hold = pulse.leading_ticks, pulse.hold_ticks
    launch = _port_paths(sampler, "register_to_output")
    receive = _port_paths(capture, "input_to_register")
    by_source = {n.source.pos:n for n in tile.physical.nets}
    result, receipts = [], []
    def feedback(net, receiver, key, index):
        row = returns[key,index]
        reply = by_source[capture.output_ports[key][index]]
        if (row["clock"] != {"port":"clk","index":0} or len(reply.sinks)!=1
                or reply.sinks[0].pos != pulse.input_ports[key][index]):
            raise ValueError("wrong input latch receipt clock or connection")
        receipts.append((net.bit,reply.bit,row["min_ticks"]+CLEAR_TICKS+receiver["min_ticks"],
                         row["max_ticks"]+CLEAR_TICKS+receiver["max_ticks"]))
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
            delay = SET_TICKS if latched else lead["held",bit]
            extension = 0 if latched else hold["held",bit] - delay
            result.append((a.bit, b.bit, before["max_ticks"] + delay + after["max_ticks"], extension))
            if latched:
                feedback(b,after,"feedback",bit)
    if latched:
        reset = by_source[pulse.output_ports["held_reset"][0]]
        if len(reset.sinks)!=1 or reset.sinks[0].pos!=capture.input_ports["rst"][0]:
            raise ValueError("input latch reset lost its receiver")
        feedback(reset,receive["rst",0],"feedback_reset",0)
        return FeedbackPaths(tuple(result),tuple(receipts))
    return tuple(result)


def _arrivals(tile, nets, lanes):
    read = delay_reader(tile)
    for first, second, fixed, extension in lanes:
        a, = read(nets[first])
        b, = read(nets[second])
        yield a.ticks + b.ticks + fixed, extension


def check_panel(tile, lanes, schedule):
    nets = {n.bit:n for n in tile.physical.nets}
    samples = lanes.samples if isinstance(lanes,FeedbackPaths) else lanes
    arrivals = tuple(_arrivals(tile, nets, samples))
    if len(arrivals) != 26 or len(set(arrivals)) != 1:
        raise ValueError("panel sample arrival or release skew")
    common, extension = arrivals[0]
    if isinstance(lanes,FeedbackPaths):
        if len(lanes.receipts)!=27 or len({r[1] for r in lanes.receipts})!=27:
            raise ValueError("incomplete input latch feedback")
        read = delay_reader(tile)
        delays = []
        for bit,ack,low,high in lanes.receipts:
            data, = read(nets[bit])
            reply, = read(nets[ack])
            elapsed = data.ticks + reply.ticks
            delays.append((low+elapsed,high+elapsed))
        hold = min(t[0] for t in delays) - GATES["hold_rt"]
        # A row and its column may have been captured one raw edge apart.
        # Their first common sample precedes the second edge's return.
        overlap = schedule.capture - schedule.raw_period_ticks - GATES["setup_rt"] - GATES["hold_rt"]
        if hold < 0 or overlap < 0 or schedule.raw_period_ticks <= LOOP_TICKS:
            raise ValueError("input latch lacks capture or feedback hold margin")
        minimum = max(t[1] for t in delays) + GATES["setup_rt"]
        return dict(schedule.report(),lines=26,sample_to_capture_ticks=common,
                    feedback_lines=27,reset_acknowledgment_edges=3,acquisition_edges=2,
                    feedback_minimum_ticks=minimum, feedback_hold_margin_ticks=hold,
                    feedback_setup_margin_ticks=schedule.capture-minimum,overlap_margin_ticks=overlap)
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
    samples = lanes.samples if isinstance(lanes,FeedbackPaths) else lanes
    nets = {n.bit:n for n in tile.physical.nets}
    while True:
        arrivals = list(_arrivals(tile, nets, samples))
        target = max(t for t, _ in arrivals)
        pending = []
        for (first, second, _, _), (tick, _) in zip(samples, arrivals, strict=True):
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
