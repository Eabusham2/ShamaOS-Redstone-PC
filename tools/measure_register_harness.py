"""Route the shared register file and measure every pin on the production shell.

This isolates the register harness. Its far side is a strip of contacts
with the actual CPU pin identities, not the rest of the CPU logic.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from shamaos.bounded_system import prepare_bounded_logic
from shamaos.hardware.register_bank_timing import TimingWindow, check_register_boundary
from shamaos.hardware.register_partition import place_register_bank
from shamaos.hardware.route_timing import delay_reader
from shamaos.machine_build import _sources, _digest
from shamaos.machine_timing import interconnect_timing
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.register_links import verify_register_links
from shamaos.system_build import synthesize_partition, synthesize_soc_shell

ROOT = Path(__file__).resolve().parents[1]


def harness(directory, module, *, include_taps):
    record = verify_register_links(module)
    cell = module["cells"]["u_registers"]
    outputs = cell["connections"]["debug_registers"]
    # Preserve the fitted port widths, directions and lane order. In the
    # second fixture the 352 direct Q pins each have two actual destinations.
    ports = {k:dict(bits=b,direction=cell["port_directions"][k]) for k,b in cell["connections"].items()}
    if include_taps:
        for key in ("rf_operands","rf_r15"):
            ports[key] = dict(bits=module["cells"]["u_cpu"]["connections"][key],direction="output")
    probe = directory/"interface.json"
    probe.write_text(json.dumps(dict(modules=dict(probe=dict(ports=ports,cells=dict(u_registers=cell))))))
    bank = place_register_bank()
    logic = prepare_bounded_logic(probe,shell_top="probe",partitions=dict(u_registers=bank),
        shell_origin=Vec3(-1750,-60,0),branch_y=214,trunk_y=218,front_clearance=16,
        compact_routes=True,compact_links=True,close_tracks=True)
    timing, _ = interconnect_timing(logic)
    wiring = logic.shell.wiring
    if timing["static_violations"] or wiring.timing["registers"]!=480:
        raise ValueError("register fixture lost clock or data timing")
    # check_register_boundary measures every lane relative to the
    # bank's input clock pin. Remove the shared upstream clock delay
    # from both peer epochs. The data wires remain fully charged.
    phase, count = bank.input_clock_loads()["clk",0]
    arrival = wiring.timing["domains"][0]["ticks"]
    if count != 480 or arrival < phase:
        raise ValueError("invalid register-file clock arrival")
    by_in = {p:(k,i) for k,bits in bank.input_ports.items() for i,p in enumerate(bits)}
    by_out = {p:(k,i) for k,bits in bank.output_ports.items() for i,p in enumerate(bits)}
    read = delay_reader(wiring.tile)
    launches, captures = {}, {}
    routes = []
    for net in wiring.tile.physical.nets:
        for arc in read(net):
            a, b, delay = arc.source.pos, arc.sink.pos, arc.ticks
            if a in by_out:
                key = by_out[a]
                if net.bit not in outputs[:32]:
                    captures.setdefault(key,[]).append(delay)
            elif b in by_in:
                key = by_in[b]
                if key != ("clk",0):
                    if key in launches:
                        raise ValueError("multiple register input drivers")
                    launches[key] = TimingWindow(phase,7+delay,7+delay)
            else:
                raise ValueError("unrelated wire in register fixture")
            routes.append((net.bit,key,delay))
    if len(routes)!=record["contacts"] + (352 if include_taps else 0):
        raise ValueError("incomplete register file interface")
    targets = {k:TimingWindow(phase,min(values),max(values)) for k,values in captures.items()}
    # Find the static bound under an explicitly matched peer epoch. The
    # surrounding processor's combinational logic is absent here.
    check = check_register_boundary(bank,period_ticks=1,launches=launches,captures=targets)
    check = check_register_boundary(bank,period_ticks=check["minimum_period_ticks"],
                                    launches=launches,captures=targets)
    if not check["setup_ok"] or not check["hold_ok"]:
        raise ValueError("register file missed its measured port window")
    check["checked_lanes"] = len(check.pop("lanes"))
    body = ChunkFootprint()
    bank.add_footprint(body)
    field = ("track_spacing","tracks","route_x_bounds","route_z_bounds","emitted_route_placements",
             "maximum_single_net_repeater_ticks","exact_chunk_count")
    return dict(interface=record,physical_paths=len(routes), clock_source_to_c_ticks=arrival,
                path_sha256=sha256(json.dumps(sorted(routes)).encode()).hexdigest(),
                matched_peer=check, bank_bounds=asdict(bank.bounds),
                bank_blocks=bank.circuit_blocks,bank_footprint=body.report(),
                wires={key:wiring.resources[key] for key in field})


def measure():
    inputs = _digest(_sources(ROOT))
    with TemporaryDirectory() as tmp:
        directory = Path(tmp)
        shell, clock = directory/"shell.json", directory/"clock.json"
        synthesize_partition(ROOT,"shama_clock_control",clock)
        synthesize_soc_shell(ROOT,shell,clock_mapped=clock,private_stores=True,balanced=True,register_bank=True)
        module = json.loads(shell.read_bytes())["modules"]["shama_soc"]
        results = {label:harness(directory,module,include_taps=flag)
                   for label,flag in (("contacts",False),("with_sha_and_r15",True))}
    if inputs != _digest(_sources(ROOT)):
        raise ValueError("RTL changed during register measurement")
    return dict(source=inputs, complete_machine=False, runtime_verified=False,
                scope="Shared-write bank connected to a port strip. Matched peer timing excludes CPU logic.",
                **results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    result = measure()
    args.report.write_text(json.dumps(result,indent=2)+"\n")
    for name in ("contacts","with_sha_and_r15"):
        print(name, result[name]["wires"])
