"""Private CPU and GPU memory port conservation and timing checks."""
from collections import defaultdict

from .hardware.logic import template_for
from .hardware.route_timing import delay_reader
from .hardware.stack_bank import STACK_PHASE_TICKS, StackBank
from .hardware.command_banks import QueueBank


def _links(owner, lane):
    if owner == "u_cpu":
        group = ("call", "data")[lane]
        return (("row_address", f"{group}_row_address", 8, "input", 0),
                ("write_data", "stack_write_data", 32, "input", 0),
                ("write_commit", f"{group}_write_commit", 1, "input", 0),
                ("selected_word", f"{group}_selected_word", 32, "output", 0))
    if owner != "u_gpu":
        raise ValueError(f"no private stores for {owner}")
    group = "queue"
    return (("row_address", f"{group}_row_address", 8, "input", 0),
            ("write_data", f"{group}_write_data", 32, "input", lane*32),
            ("write_commit", f"{group}_write_commit", 1, "input", 0),
            ("selected_word", f"{group}_selected_word", 32, "output", lane*32))


def verify_stack_links(module, *, full=False):
    """Verify every lane, including intentional shared address, data and strobe taps."""
    from .system_build import PRIVATE_BANKS
    cells = {name.lstrip("\\"): cell for name, cell in module["cells"].items()}
    cpu = cells.get("u_cpu", {})
    if len(cells) != len(module["cells"]) or cpu.get("type") != "shama_cpu":
        raise ValueError("private stack banks require a unique CPU")
    required = defaultdict(set)
    signals = {}
    groups = PRIVATE_BANKS if full else {"u_cpu": PRIVATE_BANKS["u_cpu"]}
    expected_types = {"u_cpu":"shama_cpu", "u_gpu":"shama_gpu"}
    allowed = {name for banks in groups.values() for name in banks}
    if {name for name, cell in cells.items() if cell.get("type") == "shama_stack_bank"} != allowed:
        raise ValueError("private stack bank set differs from its owners")
    for owner, lane, key in ((owner, i, key) for owner, banks in groups.items()
                              for i, key in enumerate(banks)):
        source = cells.get(owner, {})
        if source.get("type") != expected_types[owner]:
            raise ValueError("incompatible private memory owner")
        cell = cells.get(key, {})
        if (cell.get("type") != "shama_stack_bank" or cell.get("parameters")
                or set(cell.get("connections", ())) != {p for p, *_ in _links(owner, lane)}):
            raise ValueError(f"missing or incompatible {key} bank")
        for pin, port, width, direction, start in _links(owner, lane):
            wires = cell["connections"][pin]
            opposite = "output" if direction == "input" else "input"
            bus = source["connections"].get(port, [])
            expected = width * (len(groups[owner]) if width == 32 and owner != "u_cpu" else 1)
            if (len(bus) != expected or len(wires) != width or wires != bus[start:start+width]
                    or cell.get("port_directions", {}).get(pin, direction) != direction
                    or source.get("port_directions", {}).get(port, opposite) != opposite):
                raise ValueError(f"incorrect {owner} wiring at {key}.{pin}")
            for i, bit in enumerate(wires):
                driver = owner, port, start + i
                if type(bit) is not int or bit < 0 or signals.setdefault(bit, driver) != driver:
                    raise ValueError("aliased or undriven stack bit")
                required[bit].update((driver, (key, pin, i)))
    actual = defaultdict(set)
    for name, cell in cells.items():
        for pin, wires in cell["connections"].items():
            for i, bit in enumerate(wires):
                if bit in required:
                    actual[bit].add((name, pin, i))
    if (actual != required or any(b in required for port in module["ports"].values() for b in port["bits"])):
        raise ValueError("private stack storage leaked onto another connection")
    return {"banks": len(allowed), "words_per_bank": 256, "bits_per_word": 32,
            "stored_bits": len(allowed)*8192, "private_signals": len(signals), "application_ram_bytes_used": 0}


def stack_timing(logic, timing_report, *, period, owner="u_cpu"):
    """Check physical command, data, address and read-return paths per bank.

    A push loads row and payload together. A full core cycle precedes the
    registered write pulse. The earliest following operation can consume a
    stored word one complete cycle after write release. Local decoder and
    storage settling are conservative design budgets, not engine timings.
    """
    parts = dict(logic.partitions)
    from .system_build import PRIVATE_BANKS
    client = parts[owner]
    tile = logic.shell.wiring.tile
    delays = delay_reader(tile)
    address = {net.source.pos: net for net in tile.physical.nets}
    launches = {(row["port"], row["index"]): row for row in timing_report["register_to_output"]}
    captures = {(row["port"], row["index"]): row for row in timing_report["input_to_register"]}
    ports = client.input_ports | client.output_ports
    result = {}
    for lane, kind in enumerate(PRIVATE_BANKS[owner]):
        bank = parts[kind]
        pins = bank.input_ports | bank.output_ports
        rows = {}
        for pin, port, width, direction, start_index in _links(owner, lane):
            driving = direction == "input"
            timing = launches if driving else captures
            paths = []
            for i in range(width):
                a, b = ports[port][start_index+i], pins[pin][i]
                start, end = (a, b) if driving else (b, a)
                net = address.get(start)
                if net is None:
                    raise ValueError(f"unrouted {kind} stack {pin}[{i}]")
                wire, = [row for row in delays(net) if row.sink.pos == end]
                stage = timing.get((port, start_index+i))
                if not stage or stage["clock"] != {"port":"clk", "index":0}:
                    raise ValueError(f"missing register timing for {owner}.{port}[{start_index+i}]")
                paths.append((wire.ticks + stage["min_ticks"], wire.ticks + stage["max_ticks"]))
            rows[pin] = dict(paths=width, earliest=min(lo for lo, _ in paths),
                             latest=max(hi for _, hi in paths))
        commit = rows["write_commit"]
        first = min(rows[name]["earliest"] for name in ("row_address", "write_data"))
        last = max(rows[name]["latest"] for name in ("row_address", "write_data"))
        reserve = STACK_PHASE_TICKS
        local_paths = {}
        if isinstance(bank, (StackBank,QueueBank)):
            from .memory_timing import _local_paths
            local_paths = dict(_local_paths(bank.fabric))
            if local_paths["combined_reserve_ticks"] > reserve:
                raise ValueError(f"{kind} stack internal paths exceed their local timing reserve")
        read = rows["selected_word"]["latest"] + template_for("DFF").setup_ticks
        margins = dict(setup=period + commit["earliest"] - last - reserve,
                       hold=period + first - commit["latest"] - reserve,
                       write=period + commit["earliest"] - commit["latest"] - reserve,
                       read=period - max(commit["latest"], last) - read - reserve)
        if min(margins.values()) < 0:
            raise ValueError(f"{kind} stack paths exceed the programmed core cycle: {margins}")
        result[kind] = dict(pins=rows, margins_ticks=margins, local_reserve_ticks=reserve,
                            local_paths=local_paths,
                            nominal_period_ticks=period, runtime_verified=False)
    return result
