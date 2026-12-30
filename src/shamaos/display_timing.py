"""Follow the real register, shell, harness, vertical tower and lock paths."""
from __future__ import annotations

from .hardware.display import LampPanelSpec, panel_ports
from .layout import default_origins


def verify_display_links(module):
    """Check the private scanout link and return the external panel pin count."""
    cells = {k.lstrip("\\"): v for k,v in module["cells"].items()}
    bridge = cells["u_display_bridge"]
    ports = bridge["connections"]
    gpu = cells.get("u_gpu", {})
    source = gpu.get("connections", {})
    control = cells["u_clock_control"]["connections"]
    if (bridge["type"].lstrip("\\") != "shama_display_bridge"
            or gpu.get("type", "").lstrip("\\") != "shama_gpu"
            or any(pins.get("clk") != control["core_clk"] or pins.get("rst") != control["rst"]
                   for pins in (source, ports))):
        raise ValueError("GPU and display bridge require the physical core clock and reset")
    if "disp_index" in source or "pixel_index" in ports:
        raise ValueError("guarded scanout requires direct row and column addresses")
    occupied = {bit for binding in module["ports"].values() for bit in binding["bits"]}
    occupied.update(control["core_clk"] + control["rst"])
    for pin, width in (("valid", 1), ("row", 8), ("column", 4), ("data", 32),
                       ("ready", 1), ("drained", 1)):
        tx, rx = "disp_" + pin, "pixel_" + pin
        bits = source.get(tx, ())
        directions = ("input", "output") if pin in ("ready", "drained") else ("output", "input")
        if (len(bits) != width or bits != ports.get(rx) or len(set(bits)) != width
                or any(type(i) is not int or i < 0 for i in bits) or occupied.intersection(bits)
                or gpu.get("port_directions", {}).get(tx, directions[0]) != directions[0]
                or bridge.get("port_directions", {}).get(rx, directions[1]) != directions[1]):
            raise ValueError(f"invalid private scanout wiring at {pin}")
        occupied.update(bits)
    seen = set()
    for pin, width in (("row_select",180), ("row_index",8), ("row_commit",1),
                       ("row_ready",1), ("row_data",320)):
        binding = module["ports"]["display_"+pin]
        bits = ports[pin]
        direction = "input" if pin == "row_ready" else "output"
        if (binding["bits"] != bits or binding["direction"] != direction or len(bits) != width
                or len(set(bits)) != width or any(type(i) is not int for i in bits)
                or seen.intersection(bits)):
            raise ValueError(f"invalid guarded display wiring at {pin}")
        seen.update(bits)
    return len(seen)


def _tails(width, height, row, col):
    # The tower starts five blocks below the bottom row. Alternate blocks
    # are torches, then one north repeater drives each storage repeater.
    up = height-1-row
    data = up + 3 + 1
    # One lock inverter, westbound row refreshers strictly between the
    # tap and its source, five north repeaters and the side lock repeater.
    driver = 3*(width-1) + 4 + 2*up
    lock = 1 + (driver-1)//9 - (3*col+2)//9 + 5 + 1
    return data, lock


def _margins(columns, rows, period):
    # Use a four-tick reserve on either side of the storage repeater.
    # Both ends of the commit window use the actual fastest/slowest cones.
    reserve = 4
    worst = {}
    def update(key, margin, row, col):
        if key not in worst or margin < worst[key]["margin_ticks"]:
            worst[key] = dict(margin_ticks=margin, row=row, column=col)
    for row, (opens, closes) in enumerate(rows):
        update("decode_settle", period+opens-closes-reserve, row, None)
        for col, (first,last) in enumerate(columns):
            data, lock = _tails(len(columns),len(rows),row,col)
            # Last beat at E0, unlock E1, relock E2, next word E3 at earliest.
            update("data_setup", period+opens+lock-last-data-reserve, row,col)
            update("data_hold", period+first+data-closes-lock-reserve, row,col)
    return dict(pixels=len(columns)*len(rows), worst=worst, reserve_ticks=reserve,
                period_ticks=period, phase_ok=all(v["margin_ticks"] >= 0 for v in worst.values()),
                runtime_verified=False)


def display_timing(prepared, geometry, exterior, *, period):
    """Require one correctly oriented, core-driven line for every column and row."""
    panel = LampPanelSpec(geometry.display_width, geometry.display_height,
                          geometry.pixel_pitch_x, geometry.pixel_pitch_y, geometry.display_orientation)
    if panel.orientation != "upright" or (panel.pixel_pitch_x,panel.pixel_pitch_y) != (3,2):
        raise ValueError("timed display requires the upright three-by-two pixel geometry")
    contacts = panel_ports(default_origins(geometry).display, panel)
    ports = prepared.logic.output_ports
    clocks = prepared.logic.shell.wiring.timing["domains"]
    core, = (d for d in clocks if d["pin"] == "core_clk")
    phase = core["arrivals"]["u_display_bridge.clk[0]"]
    pending = {}
    results = {}
    for short, points in (("row_data",contacts.data_in), ("row_select", contacts.row_select)):
        pin = "display_"+short
        results[short] = [None]*len(points)
        for index, (start, end) in enumerate(zip(ports[pin], points, strict=True)):
            arrivals = exterior[start]
            if set(arrivals) != {(core["bit"],False)}:
                raise ValueError(f"ambiguous display launch clock at {pin}[{index}]")
            low, high, first, last = arrivals[core["bit"],False]
            if first != ("u_display_bridge",short,index) or first != last or high < low or low < phase:
                raise ValueError("display route changed register group or bit order")
            pending[f"{pin}[{index}]"] = start, end, short, index, low-phase, high-phase
    for wire in prepared.fabric_routes.iter_delays():
        if not wire.name.startswith(("display_row_data[","display_row_select[")):
            continue
        record = pending.pop(wire.name, None)
        if not record or (wire.source,wire.sink) != record[:2]:
            raise ValueError(f"incorrect screen tap on {wire.name}")
        _, _, short, index, low, high = record
        results[short][index] = wire.ticks+low, wire.ticks+high
    if pending:
        raise ValueError(f"missing {len(pending)} display lines")
    return _margins(results["row_data"], results["row_select"], period)
