"""Wire physical input processing to actual spare counter taps."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path

from .hardware.clock import RAW_PERIOD as RAW, oscillator_half_period
from .native_input_lifecycle import GATES



@dataclass(frozen=True)
class InputSchedule:
    capture_bit: int
    core_bit: int = 17
    raw_period_ticks: int = RAW

    def __post_init__(self):
        oscillator_half_period(self.raw_period_ticks)
        # Leave at least four producer samples in the fastest core cycle.
        if (type(self.core_bit) is not int or not 2 <= self.core_bit <= 17 or
                type(self.capture_bit) is not int or not 0 <= self.capture_bit <= self.core_bit-2):
            raise ValueError("unsafe input counter taps")

    @property
    def capture(self):
        return self.raw_period_ticks << (self.capture_bit + 1)

    @property
    def queue(self):
        return self.raw_period_ticks << (self.core_bit + 1)

    @classmethod
    def from_report(cls, record):
        """An older tap-only receipt refers to the original oscillator."""
        return cls(record["capture_bit"],record["core_bit"],record.get("raw_period_ticks",RAW))

    def report(self):
        return {**asdict(self), "capture_period_ticks":self.capture,
                "normal_period_ticks":2*self.queue, "turbo_period_ticks":self.queue,
                "queue_clock":"core_clk", "queue_period_ticks":self.queue, "transition_slots":32, "event_slots":16,
                "electrical_timing_verified":False}


def choose_schedule(capture, fifo, *, delivery=0, feedback=0, raw_period_ticks=RAW):
    """Choose the first registered producer tap that leaves both receivers safe."""
    if fifo["acknowledgment_clock"] != "core_clk":
        raise ValueError("input ACK must be registered by the CPU on the consumer clock")
    if not capture["controls_ok"]:
        raise ValueError("invalid mailbox synchronizer or read/write authority")
    if not capture["hold_ok"] or not fifo["hold_ok"]:
        raise ValueError("negative input hold margin cannot be repaired by a slower clock")
    fast = max(capture["minimum_period_ticks"]["clk"],feedback)
    slow = max(capture["minimum_period_ticks"]["queue_clk"], fifo["minimum_period_ticks"], delivery)
    if min(fast, slow) < 1:
        raise ValueError("missing physical clock period bound")
    for i in range(16):
        schedule = InputSchedule(i,raw_period_ticks=raw_period_ticks)
        if schedule.capture >= fast and schedule.queue >= slow:
            return schedule
    raise ValueError(f"no safe input schedule for capture={fast}, queue={slow}")


def _verify_core_controls(cells, public, controller):
    """Tie each core consumer to the real controller, including power and STEP."""
    from .system_build import PARTITION_SPECS

    controls = ("clk", "power_switch", "reset_button", "pause_switch", "step_button", "turbo_switch",
                "clock_hold", "shutdown_ready")
    seen = set(controller["time_counter"])
    for pin in (*controls, "core_clk", "rst"):
        bits = controller.get(pin, ())
        if len(bits) != 1 or type(bits[0]) is not int or bits[0] in seen:
            raise ValueError(f"disconnected or aliased controller signal {pin}")
        seen.add(bits[0])
        if pin in controls:
            port = public.get(pin, {})
            direction = "output" if pin in ("clock_hold", "shutdown_ready") else "input"
            if port.get("direction") != direction or port.get("bits") != bits:
                raise ValueError(f"wrong controller contact at {pin}")
    if cells["u_cpu"]["connections"].get("external_hold") != controller["shutdown_ready"]:
        raise ValueError("CPU shutdown acknowledgment is disconnected")
    for name, _ in PARTITION_SPECS:
        if name == "u_clock_control":
            continue
        pins = cells.get(name, {}).get("connections", {})
        # Input reset crosses the capture queue and is checked separately.
        if (pins.get("clk") != controller["core_clk"]
                or (name != "u_input" and pins.get("rst") != controller["rst"])):
            raise ValueError(f"wrong core clock or reset on {name}")


def verify_panel_links(module, *, raw_period_ticks=RAW):
    """Reject disconnected, truncated or aliased control and clock buses."""
    cells = {key.lstrip("\\"): value for key, value in module["cells"].items()}
    if len(cells) != len(module["cells"]):
        raise ValueError("ambiguous input component identity")
    required = {"u_panel_sample":"shama_panel_sample", "u_panel_pulse":"shama_input_latch_bank",
                "u_input_capture":"shama_input_capture", "u_input":"shama_input",
                "u_clock_control":"shama_clock_control"}
    for name, kind in required.items():
        if cells.get(name, {}).get("type", "").lstrip("\\") != kind:
            raise ValueError(f"missing input component {name}")
    raw, bank, bridge, fifo, controller = [cells[k]["connections"] for k in required]
    public = module["ports"]
    timer = controller["time_counter"]
    if len(timer) != 64 or len(set(timer)) != 64 or not all(type(i) is int for i in timer):
        raise ValueError("input requires the complete original counter")
    _verify_core_controls(cells, public, controller)
    if (raw["clk"] != public["clk"]["bits"] or raw["clk"] != controller["clk"]
            or bank["rst"] != controller["rst"] or bridge["rst"] != bank["held_reset"]
            or fifo["rst"] != bridge["queue_reset"] or fifo["clk"] != bridge["queue_clk"]
            or bridge["input_busy"] != public["input_capture_busy"]["bits"]):
        raise ValueError("input clock, busy or reset handshake changed")
    vectors = [raw["sample"], bank["held"], bank["held_reset"], bridge["queue_reset"]]
    if (list(map(len, vectors)) != [26,26,1,1] or bank["sample"] != raw["sample"]):
        raise ValueError("incomplete 26-bit raw sample")
    for key,width in (("feedback",26),("feedback_reset",1)):
        if len(bank[key]) != width or bank[key] != bridge[key]:
            raise ValueError(f"incorrect latch release bus at {key}")
        vectors.append(bank[key])
    for pin, out, start, end in (("kb_rows","rows_out",0,8), ("kb_cols","cols_out",8,16),
                                 ("controller","controller_out",16,26)):
        if (raw[pin] != public[pin]["bits"] or len(raw[pin]) != end - start
                or bridge[pin] != bank["held"][start:end] or fifo[pin] != bridge[out]
                or len(fifo[pin]) != end - start):
            raise ValueError(f"input lane order changed at {pin}")
        vectors += [raw[pin], bridge[out]]
    for line in (raw["clk"], bank["rst"], bridge["input_busy"]):
        if len(line) != 1:
            raise ValueError("input control must be scalar")
        vectors.append(line)
    wires = [bit for vector in vectors for bit in vector]
    if (len(wires) != len(set(wires)) or set(wires).intersection(timer)
            or any(type(b) is not int for b in wires)):
        raise ValueError("input lanes are aliased or disconnected")
    if len(bridge["clk"]) != 1 or len(fifo["clk"]) != 1:
        raise ValueError("input clock pin must be scalar")
    cpu = cells["u_cpu"]["connections"]
    event_wires = set()
    for field, width in (("event_ack",1), ("event_ack_data",26), ("event_valid",1),
                         ("key_code",8), ("event_code",8), ("controller_latched",10),
                         ("keyboard_shift",1), ("queued_count",8)):
        peer = "input_queued_count" if field == "queued_count" else field
        bits = fifo[field]
        if (bits != cpu.get(peer) or len(bits) != width or len(set(bits)) != width
                or any(type(i) is not int for i in bits) or event_wires.intersection(bits)):
            raise ValueError(f"wrong event handoff at {field}")
        event_wires.update(bits)
    if cpu.get("input_overflow") != public["input_overflow"]["bits"]:
        raise ValueError("CPU cannot observe both input overflow sources")
    if any(len(controller.get(name,()))!=1 for name in ("fast_tap","phase_tap")):
        raise ValueError("missing clock profile contact")
    schedule = InputSchedule(timer.index(bridge["clk"][0]), timer.index(controller["fast_tap"][0]),
                             raw_period_ticks)
    k = schedule.core_bit
    if (controller["phase_tap"] != [timer[k+1]] or
            cpu.get("time_counter") != ["0"]*k + ["1"] + timer[k+1:]):
        raise ValueError("wrong divider phase or unstable low timer bits")
    allowed = {("u_input_capture","clk"), ("u_clock_control","time_counter")}
    selected = {timer[schedule.capture_bit]}
    if (any(selected.intersection(port["bits"]) for port in public.values()) or
            any(selected.intersection(bits) for name, cell in cells.items()
                for pin, bits in cell["connections"].items() if (name, pin) not in allowed)):
        raise ValueError("selected input clocks have undeclared sinks")
    # These internal signals are point-to-point. A hidden extra driver,
    # swapped pair or live debug tap changes the actual transport.
    private = event_wires | {bit for pin in ("sample", "held", "held_reset","feedback","feedback_reset") for bit in bank[pin]}
    private.update(bit for pin in ("rows_out", "cols_out", "controller_out", "queue_reset")
                   for bit in bridge[pin])
    from collections import Counter
    uses = Counter(bit for cell in cells.values() for bits in cell["connections"].values()
                   for bit in bits if bit in private)
    if (any(n != 2 for n in uses.values()) or set(uses) != private or
            any(private.intersection(port["bits"]) for port in public.values())):
        raise ValueError("private input link has an unexpected connection")
    return schedule


def bind_panel_clocks(original, target, schedule):
    """Retap the producer, phase-held selector and timestamp as a unit."""
    from .placement_restart import _save_json
    source = Path(original)
    target = Path(target)
    if source.resolve() == target.resolve():
        raise ValueError("keep the mapped reference shell separate")
    data = json.loads(source.read_bytes())
    module = data["modules"]["shama_soc"]
    if verify_panel_links(module) != InputSchedule(0):
        raise ValueError("unexpected initial input divider wiring")
    cells = {key.lstrip("\\"): cell["connections"] for key, cell in module["cells"].items()}
    timer = cells["u_clock_control"]["time_counter"]
    cells["u_input_capture"]["clk"] = [timer[schedule.capture_bit]]
    k = schedule.core_bit
    cells["u_clock_control"]["fast_tap"] = [timer[k]]
    cells["u_clock_control"]["phase_tap"] = [timer[k+1]]
    # At a rising edge of tap k, the low k+1 bits are exactly 1 << k.
    # Upper bits only change on its falling edge. Use the same physical
    # midpoint on both modes, including the first edge after a pause.
    stamp = ["0"]*k + ["1"] + timer[k+1:]
    cells["u_cpu"]["time_counter"] = stamp
    if "core_time" in module.get("netnames", {}):
        module["netnames"]["core_time"]["bits"] = stamp.copy()
    if verify_panel_links(module,raw_period_ticks=schedule.raw_period_ticks) != schedule:
        raise ValueError("input divider wiring disagrees with selected physical taps")
    target.parent.mkdir(parents=True, exist_ok=True)
    _save_json(target, data, 0)
    if json.loads(target.read_bytes()) != data:
        raise ValueError("retimed shell did not retain the mapped connections")
    return target


def delivery_period(logic):
    """From presented.Q across actual shell wires to the 26 queue capture D pins."""
    from .hardware.route_timing import delay_reader
    from .hardware.shell_clock import _port_paths
    parts = dict(logic.partitions)
    sender, queue = parts["u_input_capture"], parts["u_input"]
    starts, ends = sender.output_ports, queue.input_ports
    launches = _port_paths(sender, "register_to_output")
    captures = _port_paths(queue, "input_to_register")
    tile = logic.shell.wiring.tile
    nets = {n.source.pos:n for n in tile.physical.nets}
    read = delay_reader(tile)
    delays = []
    for out, pin, width in (("rows_out","kb_rows",8), ("cols_out","kb_cols",8),
                             ("controller_out","controller",10)):
        for i in range(width):
            a, b = launches[out,i], captures[pin,i]
            if a["clock"] != {"port":"queue_clk", "index":0} or b["clock"] != {"port":"clk", "index":0}:
                raise ValueError("queue transfer lost its shared receive clock")
            net = nets[starts[out][i]]
            path, = read(net)
            if path.sink.pos != ends[pin][i]:
                raise ValueError("queue transfer changed physical bit ordering")
            low = a["min_ticks"] + path.ticks + b["min_ticks"]
            if low < GATES["hold_rt"]:
                raise ValueError("insufficient hold time at queue capture")
            delays.append(a["max_ticks"] + path.ticks + b["max_ticks"] + GATES["setup_rt"])
    return max(delays)
