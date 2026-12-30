"""Route the four dense adapters in memory and check their external bank paths.

The shell is a solid keepout. Its unplaced internal links contribute zero ticks.
No world, CPU or GPU placement. Never use these periods to set the PC clock.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from shamaos import machine_build, memory_timing, placement_restart, system_build
from shamaos.bounded_system import BoundedPartition
from shamaos.cli import _use_compact_geometry
from shamaos.generator import geometry_from_config, load_config
from shamaos.hardware.partition_planner import Graph, audit_plan
from shamaos.hardware.register_timing import analyze_register_timing
from shamaos.hardware.route_timing import iter_route_delays
from shamaos.machine_timing import RAW_PERIOD, component_timing_problem, period_for
from shamaos.physical_resources import regular_fabric_resources
from shamaos.size_floor import planning_digest

if __package__:
    from .check_compact_rtl import ROOT, read_hierarchy
    from .device_floorplan import routed_fixture
    from .estimate_chunks import controller_projection
    from .measure_density import _tag_metrics
    from .measure_logic_area import _CellFootprint
else:
    from check_compact_rtl import ROOT, read_hierarchy
    from device_floorplan import routed_fixture
    from estimate_chunks import controller_projection
    from measure_density import _tag_metrics
    from measure_logic_area import _CellFootprint


def measure_adapter(name, mapped):
    """Use the same dense leaf policy, joiner and clock checks as the generator."""
    top = system_build.MEMORY_ADAPTERS[name]
    graph = Graph.read(mapped, top)
    opts = dict(machine_build._variants(name))["dense"]
    plan = placement_restart._component_plan(graph, port_budget=opts["port_budget"],
                                              dense_groups=opts["dense_logic"])
    audit_plan(graph, plan)
    ctx = placement_restart._routing_context(
        plan, -61, 287, low_profile=opts["low_profile"], dense_logic=opts["dense_logic"],
        compact_io=True, compact_wiring=True, clock_only_padding=True, group_port_nets=True)

    def visit(index, ceiling):
        group = ctx.clusters[index]["children"]
        if not group:
            return placement_restart._leaf(ctx, index, ceiling)
        children = tuple(visit(child, ceiling - ctx.route_height(index)) for child in group)
        return placement_restart._join(ctx, index, children, ceiling, shorter_row=True,
                                       stacked_logic=opts["stacked_logic"])

    tree = visit(plan["root_cluster"], 287)
    controller = BoundedPartition(graph, plan, tree, -61, 287)
    controller.audit()
    timing = analyze_register_timing(plan, tree, period_ticks=period_for(name))
    problem = component_timing_problem(name, timing)
    if problem:
        raise ValueError(f"{name} failed static timing: {problem}")
    clock, loads = controller.input_clock_loads()["clk", 0]
    wires = tuple(iter_route_delays(plan, tree))
    if loads != timing["registers"] or len(wires) != plan["summary"]["original_sink_uses"]:
        raise ValueError(f"{name} lost a clock load or signal path")
    mask = _CellFootprint()
    controller.add_footprint(mask)
    area = mask.report()
    gates = controller.native_cell_counts()["literal_unique_cell_blocks"]
    if gates != len(mask.positions):
        raise ValueError(f"{name} cell geometry changed during projection")
    x, z, count = area["chunk_width"], area["chunk_depth"], area["occupied_horizontal_chunks"]
    data = [path.ticks for path in wires if not path.is_clock]
    bounds = controller.bounds
    return dict(
        metrics=_tag_metrics(json.loads(mapped.read_bytes())["modules"][top]),
        original_endpoints_sha256=plan["summary"]["original_signal_endpoints_sha256"],
        links=plan["summary"]["signal_tree_links"], grid=mask.key_rows(area),
        shape=dict(x=x, z=z, occupied=count, empty=x*z-count, wire_only=count-len(mask.cells),
                   gate_blocks=gates, wire_blocks=tree.unique_blocks-gates, blocks=tree.unique_blocks,
                   min_y=bounds.min.y, max_y=bounds.max.y, registers=loads, paths=len(wires),
                   min_hold=timing["minimum_hold_margin_ticks"],
                   min_period=timing["minimum_clock_period_ticks"], longest_wire=max(data),
                   total_data_ticks=sum(data), clock_ticks=clock),
    ), timing


def phased_paths(routes, logic, geometry, reports):
    """Use the matched repeater paths in both directions. Keep the full bank reserve."""
    ports = logic.input_ports | logic.output_ports
    offsets = {pin: 0 for vector in ports.values() for pin in vector}
    # Expand the phase equations once. Find the shortest period that covers
    # both local register paths and every controller-to-bank transaction.
    banks = memory_timing._memory_paths(routes, geometry, ports, offsets, reports,
                                         period_for("u_ram"))
    for bank, row in banks.items():
        def margins(period):
            return memory_timing._phase_margins(row["paths"], period, row["local_reserve_ticks"])
        if not row["phase_ok"]:
            raise ValueError(f"{bank} has an unsafe bank phase")
        low, high = reports["u_"+bank]["minimum_clock_period_ticks"], row["period_ticks"]
        while low < high:
            mid = (low + high) // 2
            if min(margins(mid).values()) < 0:
                low = mid + 1
            else:
                high = mid
        period = next(RAW_PERIOD << n for n in range(1, 19) if RAW_PERIOD << n >= low)
        row.update(minimum_fixture_ticks=low, period_ticks=period, margins_ticks=margins(period))
        if min(row["margins_ticks"].values()) < 0:
            raise ValueError(f"{bank} failed the selected fixture period")
    return banks


def _adapter(job):
    name,top,folder,balanced = job
    mapped = Path(folder)/(name+".json")
    system_build.synthesize_partition(ROOT,top,mapped,private_stores=True,balanced=balanced)
    record,timing = measure_adapter(name,mapped)
    return name,record,timing


def _memory_option(job):
    branches,ports,device,timing = job
    config = load_config(ROOT/"configs/default.toml")
    _use_compact_geometry(config)
    config["memory"].update(staggered=bool(branches),decoder_branches=branches or 1)
    geometry = geometry_from_config(config)
    footprints = {}
    regular_fabric_resources(geometry,footprints=footprints)
    width,depth = device["keepout_chunks"]
    routes,logic,sample = routed_fixture(geometry,ports,footprints,contact_y=device["contact_y"],
                                        width=width,depth=depth)
    if sample["connections"]!=device["connections"]:
        raise ValueError("storage candidate changed an interface contact")
    rows = phased_paths(routes,logic,geometry,timing)
    return branches,dict(geometry=planning_digest(ROOT,geometry), device_fixture=sample, bank_phases=rows)


def _jobs(worker, jobs, count):
    if count==1:
        yield from map(worker,jobs)
        return
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(max_workers=count) as pool:
        yield from pool.map(worker,jobs)


def measure(estimate, *, memory_options=False,jobs=1):
    config = load_config(ROOT / "configs/default.toml")
    _use_compact_geometry(config)
    config["memory"].update(estimate.get("storage_profile", {}))
    geometry = geometry_from_config(config)
    digest = planning_digest(ROOT, geometry)
    if estimate["planning_digest"] != digest:
        raise ValueError("refresh the source estimate before measuring the controller routes")
    balanced = estimate["hierarchy"].get("architecture")=="balanced"
    hierarchy, modules = read_hierarchy(optimize=True, balanced=balanced,
        register_bank=estimate["hierarchy"].get("register_file")=="shared_write")
    if hierarchy["source_digest"] != estimate["hierarchy"]["source_digest"]:
        raise ValueError("controller and estimate RTL sources differ")
    device = estimate["device_fixture"]
    width, depth = device["keepout_chunks"]
    footprints = {}
    regular_fabric_resources(geometry, footprints=footprints)
    routes, logic, fixture = routed_fixture(geometry, modules["shama_soc"]["ports"], footprints,
                                            contact_y=device["contact_y"], width=width, depth=depth)
    if fixture != device or fixture["connections"]["unwired_shell_bits"]:
        raise ValueError("the live device routes differ from the source estimate")
    results, timing = {}, {}
    with TemporaryDirectory(prefix="shama-adapters-") as folder:
        tasks = [(name,top,folder,balanced) for name,top in system_build.MEMORY_ADAPTERS.items()]
        for name,record,times in _jobs(_adapter,tasks,jobs):
            timing[name] = times
            results[name.removeprefix("u_")] = record
            print(name, record["shape"], file=sys.stderr, flush=True)
    banks = phased_paths(routes, logic, geometry, timing)
    trials = {}
    if memory_options:
        # The four mapped adapters, contact height, processor keepout and
        # pin sequence remain fixed while the storage cells and decoders vary.
        current = geometry.memory_decoder_branches if geometry.memory_staggered else 0
        def label(branches):
            return "staggered-"+str(branches) if branches else "reference"
        trials[label(current)] = dict(geometry=digest,device_fixture=fixture,bank_phases=banks)
        tasks = [(k,modules["shama_soc"]["ports"],device,timing) for k in (0,1,16,32) if k!=current]
        for k,trial in _jobs(_memory_option,tasks,jobs):
            trials[label(k)] = trial
            print(label(k),trial["device_fixture"]["selected"],file=sys.stderr,flush=True)
    projected = controller_projection(estimate, modules, geometry, results)
    if planning_digest(ROOT, geometry) != digest:
        raise ValueError("source changed while measuring controller placement")
    return dict(scope="Isolated dense controllers with programmed device wires and zero shell delays.",
                planning_digest=digest, source_digest=hierarchy["source_digest"],
                tool_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                storage_trials=trials,
                yosys=hierarchy["yosys"], controllers=results, bank_phases=banks, device_fixture=fixture,
                memory_links=hierarchy["memory_links"], complete_placement=False, native_timing_verified=False,
                projected_with_measured_controllers=projected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--estimate", type=Path, default=ROOT / "docs/evidence/flash-chunk-estimate.json")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--memory-options",action="store_true",help="time all four equal-capacity storage layouts")
    parser.add_argument("--jobs",type=int,choices=(1,2,3,4),default=1,help="concurrent isolated measurement tasks")
    args = parser.parse_args()
    output = measure(json.loads(args.estimate.read_bytes()),memory_options=args.memory_options,jobs=args.jobs)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8")
