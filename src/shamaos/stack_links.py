"""Private hardware stack port conservation and timing checks."""
from collections import defaultdict

from .hardware.logic import template_for
from .hardware.route_timing import iter_net_delays
from .hardware.stack_bank import STACK_PHASE_TICKS


def _links(kind):
    return (("row_address", f"{kind}_row_address", 8, "input"),
            ("write_data", "stack_write_data", 32, "input"),
            ("write_commit", f"{kind}_write_commit", 1, "input"),
            ("selected_word", f"{kind}_selected_word", 32, "output"))


def verify_stack_links(module):
    """Allow only the intentional shared 32-bit write fanout, no other taps."""
    cells = {name.lstrip("\\"): cell for name, cell in module["cells"].items()}
    cpu = cells.get("u_cpu", {})
    if len(cells) != len(module["cells"]) or cpu.get("type") != "shama_cpu":
        raise ValueError("private stack banks require a unique CPU")
    required = defaultdict(set)
    signals = {}
    for kind in ("call", "data"):
        key = f"u_{kind}_stack"
        cell = cells.get(key, {})
        if (cell.get("type") != "shama_stack_bank" or cell.get("parameters")
                or set(cell.get("connections", ())) != {p for p, *_ in _links(kind)}):
            raise ValueError(f"missing or incompatible {kind} stack bank")
        for pin, cpu_pin, width, direction in _links(kind):
            wires = cell["connections"][pin]
            opposite = "output" if direction == "input" else "input"
            if (len(wires) != width or wires != cpu["connections"].get(cpu_pin)
                    or cell.get("port_directions", {}).get(pin, direction) != direction
                    or cpu.get("port_directions", {}).get(cpu_pin, opposite) != opposite):
                raise ValueError(f"incorrect CPU {kind} stack wiring at {pin}")
            for i, bit in enumerate(wires):
                if type(bit) is not int or bit < 0 or signals.setdefault(bit, (cpu_pin, i)) != (cpu_pin, i):
                    raise ValueError("aliased or undriven stack bit")
                required[bit].update((("u_cpu", cpu_pin, i), (key, pin, i)))
    actual = defaultdict(set)
    for name, cell in cells.items():
        for pin, wires in cell["connections"].items():
            for i, bit in enumerate(wires):
                if bit in required:
                    actual[bit].add((name, pin, i))
    if (actual != required or any(b in required for port in module["ports"].values() for b in port["bits"])):
        raise ValueError("private stack storage leaked onto another connection")
    return {"banks": 2, "words_per_bank": 256, "bits_per_word": 32,
            "stored_bits": 16384, "private_signals": len(signals), "application_ram_bytes_used": 0}


def stack_timing(logic, cpu_timing, *, period):
    """Check physical command, data, address and read-return paths per bank.

    A push loads row and payload together. A full core cycle precedes the
    registered write pulse. The earliest following operation can consume a
    stored word one complete cycle after write release. Local decoder and
    storage settling are conservative design budgets, not engine timings.
    """
    parts = dict(logic.partitions)
    cpu = parts["u_cpu"]
    tile = logic.shell.wiring.tile
    address = {net.source.pos: net for net in tile.physical.nets}
    launches = {(row["port"], row["index"]): row for row in cpu_timing["register_to_output"]}
    captures = {(row["port"], row["index"]): row for row in cpu_timing["input_to_register"]}
    ports = cpu.input_ports | cpu.output_ports
    result = {}
    for kind in ("call", "data"):
        bank = parts[f"u_{kind}_stack"]
        pins = bank.input_ports | bank.output_ports
        rows = {}
        for pin, cpu_pin, width, direction in _links(kind):
            driving = direction == "input"
            timing = launches if driving else captures
            paths = []
            for i in range(width):
                a, b = ports[cpu_pin][i], pins[pin][i]
                start, end = (a, b) if driving else (b, a)
                net = address.get(start)
                if net is None:
                    raise ValueError(f"unrouted {kind} stack {pin}[{i}]")
                wire, = [row for row in iter_net_delays(tile, net) if row.sink.pos == end]
                stage = timing.get((cpu_pin, i))
                if not stage or stage["clock"] != {"port":"clk", "index":0}:
                    raise ValueError(f"missing CPU register timing for {cpu_pin}[{i}]")
                paths.append((wire.ticks + stage["min_ticks"], wire.ticks + stage["max_ticks"]))
            rows[pin] = dict(paths=width, earliest=min(lo for lo, _ in paths),
                             latest=max(hi for _, hi in paths))
        commit = rows["write_commit"]
        first = min(rows[name]["earliest"] for name in ("row_address", "write_data"))
        last = max(rows[name]["latest"] for name in ("row_address", "write_data"))
        reserve = STACK_PHASE_TICKS
        read = rows["selected_word"]["latest"] + template_for("DFF").setup_ticks
        margins = dict(setup=period + commit["earliest"] - last - reserve,
                       hold=period + first - commit["latest"] - reserve,
                       write=period + commit["earliest"] - commit["latest"] - reserve,
                       read=period - max(commit["latest"], last) - read - reserve)
        if min(margins.values()) < 0:
            raise ValueError(f"{kind} stack paths exceed the programmed core cycle: {margins}")
        result[kind] = dict(pins=rows, margins_ticks=margins, local_reserve_ticks=reserve,
                            nominal_period_ticks=period, runtime_verified=False)
    return result
