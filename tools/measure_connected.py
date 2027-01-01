"""Measure full production circuits and their connections without a Minecraft save.

Use the same mapping, checkpoint, route and timing functions as the generator.
Warm individual components in separate invocations to bound peak memory.
Only the connected pass can produce a whole-computer measurement.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
import gc
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from shamaos import bounded_checkpoint as cp, generator, machine_build as machine
from shamaos import placement_restart as restart
from shamaos.board_recipe import SCHEDULES, map_board, recipe, map_for, open_part, connect_board
from shamaos.cli import _planning_geometry
from shamaos.component_build import place_component
from shamaos.component_metrics import component_metrics
from shamaos.hardware.clock import RAW_PERIOD, FAST_PERIOD, PROFILE_58, PROFILE_56, PROFILE_42
from shamaos.placement_footprint import ChunkFootprint
from shamaos.register_links import register_qualification
from shamaos.workloads import read_workloads


ROOT = Path(__file__).resolve().parents[1]
RESERVE = 8 << 30


def report(stage, **fields):
    if stage in ("mapping","placing","connecting","retiming","placed","selected","dependencies","clock-candidate"):
        print(stage,fields,flush=True)


@dataclass
class Study:
    directory: Path
    mode: str
    config: dict
    maps: dict
    shell: Path
    original: Path
    extra: Path
    extraction: dict
    key: str
    imports: dict = field(default_factory=dict)
    receipts: dict = field(default_factory=dict)
    library: object | None = None
    exporter: object | None = None

    def load_receipts(self, paths):
        """Accept only complete component inputs from this measurement directory.

        A receipt locates a plan and its geometry, never a sealed partition.
        The reader reconstructs the current mapped graph and replays the full
        placement, clock and timing audits before routing any connections.
        """
        for path in paths:
            info = json.loads(Path(path).read_bytes())
            if (info.get("version") != 1 or not isinstance(info.get("parts"), dict)
                    or info.get("digest") != machine._digest(info["parts"])):
                raise ValueError("invalid measurement receipt")
            for name, row in info["parts"].items():
                if name not in self.maps or self.maps[name][1] is None:
                    raise ValueError("receipt for an unknown mapped circuit")
                if name in self.imports and self.imports[name] != row:
                    # The CPU and GPU studies can also include different
                    # bus-logic maps. Only one may match the current shell.
                    top, mapped = self.map_for(name)
                    digest = cp.sha(mapped)
                    matches = [r for r in (row,self.imports[name]) if r["top"]==top and r["map"]==digest]
                    if len(matches)==2:
                        # Identical plans and geometry may live under two
                        # producer directories. The selected paths are still
                        # pinned again before either archive is opened.
                        identity = lambda item: {k:v for k,v in item.items()
                                                 if k not in ("producer","artifact","graph_plan")}
                        if identity(matches[0])==identity(matches[1]):
                            matches = matches[:1]
                    if len(matches)!=1:
                        raise ValueError("conflicting component receipts for "+name)
                    row, = matches
                self.imports[name] = row

    def save_receipts(self, path):
        if not self.receipts:
            raise ValueError("no mapped circuits to export")
        data = dict(version=1, parts=self.receipts, digest=machine._digest(self.receipts))
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        restart._save_json(Path(path), data, RESERVE)

    def _restore(self, name, top, path, options):
        row = self.imports[name]
        if (row["top"] != top or row["options"] != options
                or row["map"] != cp.sha(path)
                or row["emitter"] != cp.emitter_source_pins()
                or row["surface_y"] != -61 or row["maximum_y"] != machine.PARTITION_ROOF):
            raise ValueError("incompatible map, recipe or emitter for "+name)
        directory = self.directory/"parts"/row["producer"]/row["map"]/name/machine._digest(options)
        if (directory.resolve() != directory or not directory.is_relative_to(self.directory/"parts")
                or len(row["producer"]) != 64 or any(c not in "0123456789abcdef" for c in row["producer"])):
            raise ValueError("invalid producer directory")
        def checked(key, base):
            p = self.directory/row[key]
            if p.parent != directory/base or p.resolve() != p or not p.is_file():
                raise ValueError("moved component geometry or plan")
            return p
        artifact = checked("artifact", "placement")
        graph_plan = checked("graph_plan", "plan")
        cp.verify_files({str(artifact):row["sha256"], str(graph_plan):row["plan_sha256"]})
        self.receipts[name] = row
        return dict(artifact=artifact, expected_sha256=row["sha256"], mapped=path,
                    mapped_sha256=row["map"], graph_plan=graph_plan, graph_plan_sha256=row["plan_sha256"],
                    top=top, surface_y=-61, maximum_y=machine.PARTITION_ROOF,
                    emitter_source_sha256=row["emitter"])

    @classmethod
    def setup(cls,directory,mode,*,yosys="yosys",branches=None):
        if mode not in SCHEDULES:
            raise ValueError("unknown measurement schedule")
        directory = Path(directory).resolve()
        directory.mkdir(parents=True,exist_ok=True)
        config = generator.load_config(ROOT/"configs/default.toml")
        arch = "reference" if mode=="reference" else "balanced"
        config["generator"].update(logic_backend="bounded",profile=arch,yosys=yosys,route_only=True)
        if branches is not None:
            config["memory"].update(staggered=bool(branches),decoder_branches=branches or 1)
        _planning_geometry(config,arch)
        return cls(directory,mode,config,*map_board(ROOT,directory,mode,yosys,RESERVE,report))

    def map_for(self,name):
        return map_for(self.maps,name,self.mode)

    def pins(self,name,*,dense=False):
        top,path = self.map_for(name)
        options = recipe(name,dense=dense)
        if name in self.imports:
            return self._restore(name, top, path, options)
        location = self.directory/"parts"/self.key/cp.sha(path)/name/machine._digest(options)
        report("placing",name=name,options=options)
        def progress(stage,**info):
            if stage=="checkpoint":
                print(name,"saved",info["saved"],"of",info["total"],flush=True)
        pins = place_component(path,top,location,progress=progress,packed_geometry=True,
                               reserve_bytes=RESERVE,surface_y=-61,maximum_y=machine.PARTITION_ROOF,**options)
        self.receipts[name] = dict(
            producer=self.key, top=top, options=options, map=pins["mapped_sha256"],
            surface_y=pins["surface_y"], maximum_y=pins["maximum_y"],
            emitter=pins["emitter_source_sha256"],
            artifact=pins["artifact"].relative_to(self.directory).as_posix(),
            sha256=pins["expected_sha256"], plan_sha256=pins["graph_plan_sha256"],
            graph_plan=pins["graph_plan"].relative_to(self.directory).as_posix())
        return pins

    def open(self,name,scratch,stack,*,dense=False,center=False,fold=False,middle=False,narrow_clock=False,tall_clock=False,
             pin_array=False,processor_rows=False,interior_rows=False,raw_period_ticks=RAW_PERIOD,return_clock=False,raised_clock=False,plate_clock=False,capture_matrix=False):
        top,path = self.maps[name]
        geometry = generator.geometry_from_config(self.config)
        return open_part(name,top,path,geometry,self.mode,lambda n:self.pins(n,dense=dense),
                         scratch,stack,center=center,fold=fold,middle=middle,
                         narrow_clock=narrow_clock,tall_clock=tall_clock,pin_array=pin_array,
                         processor_rows=processor_rows,interior_rows=interior_rows,reserve=RESERVE,
                         raw_period_ticks=raw_period_ticks,return_clock=return_clock,raised_clock=raised_clock,plate_clock=plate_clock,capture_matrix=capture_matrix,
                         dense=dense,library=self.library,export=self.exporter)

    def measure_one(self,name,*,dense=False,center=False,fold=False,middle=False,narrow_clock=False,tall_clock=False,
                    pin_array=False,processor_rows=False,interior_rows=False,raw_period_ticks=RAW_PERIOD,return_clock=False,raised_clock=False,plate_clock=False,capture_matrix=False):
        """Run the fresh single-component audit even when a placement cache exists."""
        with TemporaryDirectory(dir=self.directory) as temp, ExitStack() as stack:
            part = self.open(name,temp,stack,dense=dense,center=center,fold=fold,
                             middle=middle,narrow_clock=narrow_clock,tall_clock=tall_clock,pin_array=pin_array,
                             processor_rows=processor_rows,interior_rows=interior_rows,raw_period_ticks=raw_period_ticks,return_clock=return_clock,raised_clock=raised_clock,plate_clock=plate_clock,capture_matrix=capture_matrix)
            mask = ChunkFootprint()
            part.add_footprint(mask)
            native = part.native_cell_counts()
            timing = part.register_timing() if hasattr(part,"register_timing") else {}
            blocks = part.circuit_blocks if hasattr(part,"circuit_blocks") else part.manifest()["literal_blocks"]
            used = mask.report()
            data = dict(schedule=self.mode,part=name,top=part.top,
                        blocks=blocks,native_blocks=native["literal_unique_cell_blocks"],
                        wire_and_port_blocks=blocks-native["literal_unique_cell_blocks"],
                        bounds=asdict(part.bounds), size=asdict(part.bounds.size),footprint=used,
                        registers=timing.get("registers"), local_minimum_ticks=timing.get("minimum_clock_period_ticks"),
                        hold_margin_ticks=timing.get("minimum_hold_margin_ticks"),
                        empty=used["chunk_width"]*used["chunk_depth"]-used["occupied_horizontal_chunks"],
                        connected=False, in_game_verified=False)
            for k in ("input_fifo","mailboxes"):
                if k in timing:
                    data["local_minimum_ticks"] = timing[k]["minimum_period_ticks"]
                    data["hold_margin_ticks"] = timing[k]["minimum_hold_margin_ticks"]
            if name=="u_clock_control" and narrow_clock:
                data["narrow_clock"] = True
            if name=="u_clock_control" and plate_clock:
                data.update(plate_clock=True,raw_period_ticks=raw_period_ticks)
            if name=="u_clock_control" and tall_clock:
                data["tall_clock"] = True
                data["raw_period_ticks"] = raw_period_ticks
                data["return_clock"] = return_clock
                data["raised_clock"] = raised_clock
            if name=="u_input_capture" and capture_matrix:
                data["capture_matrix"] = True
                data["clock_receivers"] = sum(n for _,n in part.input_clock_loads().values())
                if data["clock_receivers"]!=data["registers"]:
                    raise ValueError("unmatched capture clock")
            elif self.maps[name][1] is not None and name!="u_clock_control":
                data["recipe"] = recipe(name,dense=dense)
                data["centered_ports"] = center or fold
                if fold:
                    data["folded_array"] = True
                if middle:
                    data["aligned_subgroups"] = True
                if pin_array:
                    data["pin_array"] = True
                if processor_rows:
                    data["processor_rows"] = True
                if interior_rows:
                    data["interior_rows"] = True
                data["clock_receivers"] = sum(count for _,count in part.input_clock_loads().values())
                if data["clock_receivers"]!=data["registers"]:
                    raise ValueError("missing register clock contact")
            print("measured",name,data,flush=True)
            return data

    def route(self,layouts=None,*,dense=(),center=(),fold=(),middle=(),narrow_clock=False,tall_clock=False,
              overlay=False,seed=None,pin_arrays=(),processor_rows=(),interior_rows=(),
              probe_buses=None,raw_period_ticks=RAW_PERIOD,return_clock=False,raised_clock=False,plate_clock=False,capture_matrix=False):
        """Connect all processors, interfaces, power controls and fixed devices."""
        # Isolated geometry can be measured in parallel with the application
        # runs. It cannot enter a board comparison without the paired traces.
        if self.mode=="registers" and not register_qualification(ROOT)["eligible"]:
            raise ValueError("register file lacks paired application evidence")
        geometry = generator.geometry_from_config(self.config)
        samples = read_workloads(ROOT)
        sources = generator.source_provenance()
        assembly = self.directory/"connect"/self.mode/machine._digest(
            [asdict(geometry),layouts,sorted(dense),sorted(center),sorted(fold),sorted(middle),narrow_clock,tall_clock,
             sorted(pin_arrays),sorted(processor_rows),sorted(interior_rows),raw_period_ticks,return_clock,raised_clock,plate_clock,capture_matrix,asdict(seed) if seed else None])
        assembly.mkdir(parents=True,exist_ok=True)
        with restart._writer_lock(assembly), TemporaryDirectory(dir=assembly) as temp, ExitStack() as stack:
            parts = {}
            for name in self.maps:
                part = self.open(name,temp,stack,dense=name in dense,center=name in center,fold=name in fold,
                                 middle=name in middle,narrow_clock=narrow_clock,tall_clock=tall_clock,
                                 pin_array=name in pin_arrays,processor_rows=name in processor_rows,
                                 interior_rows=name in interior_rows,
                                 raw_period_ticks=raw_period_ticks,return_clock=return_clock,raised_clock=raised_clock,plate_clock=plate_clock,capture_matrix=capture_matrix)
                report("placed", name=name, size=asdict(part.bounds.size))
                parts[name] = part
                gc.collect()
            config,prepared,fp,timing = connect_board(
                self.config,ROOT,parts,assembly,self.shell,self.original,self.extra,self.extraction,
                reserve=RESERVE,progress=report,layouts=layouts,seed=seed)
            if not fp or not timing or timing["static_violations"] or not timing["clock_profile"]["statically_eligible"]:
                reason = (timing or {}).get("static_violations",["incomplete report"])
                raise ValueError(f"physical design failed routed timing qualification {reason}")
            if not prepared.metadata["device_connections"]:
                raise ValueError("missing device contact verification")
            schedule = "reference" if self.mode=="reference" else "balanced"
            period = timing["clock_profile"]["turbo_period_ticks"]
            report_data = dict(schedule=self.mode,source=sources,
                footprint=fp, timing=timing, metrics=component_metrics(config,prepared,fp,timing),
                devices=prepared.metadata["device_connections"], input_schedule=prepared.logic.shell.source["input_schedule"],
                hardware=asdict(generator.geometry_from_config(config)), layout=prepared.logic.shell.source["layout"],
                workload_ticks={k:v*period for k,v in samples["cycles"][schedule].items()},
                layout_filter=layouts,dense=sorted(dense),center=sorted(center),fold=sorted(fold),
                middle=sorted(middle),narrow_clock=narrow_clock,tall_clock=tall_clock,return_clock=return_clock,raised_clock=raised_clock,plate_clock=plate_clock,capture_matrix=capture_matrix,
                pin_arrays=sorted(pin_arrays),processor_rows=sorted(processor_rows),interior_rows=sorted(interior_rows),
                seed=asdict(seed) if seed else None,complete_connection=True,
                world_generated=False, native_runtime_verified=False)
            if overlay:
                if __package__:
                    from .connected_masks import project
                    from .connected_links import link_lengths, device_lengths
                else:
                    from connected_masks import project
                    from connected_links import link_lengths, device_lengths
                report_data["overlay"] = project(prepared,generator.geometry_from_config(config),fp)
                report_data["links"] = link_lengths(prepared.logic.shell.wiring)
                report_data["device_links"] = device_lengths(prepared.fabric_routes)
            if probe_buses:
                from tools.check_local_buses import measure
                if prepared.logic.shell.local_banks is None:
                    raise ValueError("embedded wire probes need a board with local memory")
                report_data["bus_probe"] = measure(prepared,probe_buses.resolve())
            for name,child in prepared.logic.partitions:
                child.audit()
            cp.verify_files(cp.BOOT_SOURCES)
            if sources["files_sha256"] != generator.source_provenance()["files_sha256"]:
                raise ValueError("generation sources changed during connection")
            return report_data

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work",type=Path,required=True,help="local map and checkpoint cache")
    parser.add_argument("--schedule",choices=SCHEDULES,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--yosys",default="yosys")
    parser.add_argument("--reuse",type=Path,action="append",default=[],help="recheck inputs from an earlier --export")
    parser.add_argument("--export",type=Path,help="record local paths and pins for future full re-audits")
    direct = parser.add_mutually_exclusive_group()
    direct.add_argument("--prewired",type=Path,help="reopen a matching, prewired circuit library")
    direct.add_argument("--export-chips",type=Path,help="export the audited tiles of the selected circuits")
    parser.add_argument("--branches",type=int,choices=(0,1,16,32),help="0 selects the original aligned storage")
    parser.add_argument("--outlets",nargs=4,type=int,metavar=("CACHE_X","CACHE_Z","VRAM_X","VRAM_Z"),
                        help="place the two low stacks at separate minimum X/Z offsets from the machine origin")
    tiers = parser.add_mutually_exclusive_group()
    tiers.add_argument("--stacked-outlets",action="store_true",
                        help="put VRAM above the executable cache, leaving independent decoder lanes")
    tiers.add_argument("--processor-ram",action="store_true",
                       help="mount all 32 RAM banks above cache and VRAM between the processors")
    tiers.add_argument("--processor-storage",action="store_true",
                       help="mount all 106 banks between the processors with RAM nearest the CPU")
    tiers.add_argument("--graphics-socket",action="store_true",
                       help="bring VRAM to the GPU face and stack the four command banks across its width")
    parser.add_argument("--capture-matrix",action="store_true",
                        help="repeat the original input ring over low capture layers")
    parser.add_argument("--column-decoder",action="store_true",
                        help="share memory row mismatch lines across stacked layers")
    parser.add_argument("--register-panel",action="store_true",
                        help="place all 512 register lamps directly on their physical outputs")
    parser.add_argument("--dense",nargs="+",default=(),help="use ordinary dense routing for named logic")
    parser.add_argument("--center",choices=("u_cpu","u_gpu"),nargs="+",default=(),
                        help="reconnect selected processors with elevated front contacts")
    from shamaos.hardware.array_fold import FOLDABLE, REFITTABLE, valid_folds
    parser.add_argument("--fold",choices=sorted(FOLDABLE),nargs="+",default=(),
                        help="repack groups and share both data planes before lifting the port strip")
    parser.add_argument("--middle",choices=sorted(REFITTABLE),nargs="+",default=(),
                        help="refit the interior rows and contacts of folded circuits")
    counter = parser.add_mutually_exclusive_group()
    counter.add_argument("--narrow-clock",action="store_true",help="fold counter digits into three tiers")
    counter.add_argument("--tall-clock",action="store_true",help="stack the counter above the STEP controls")
    counter.add_argument("--plate-clock",action="store_true",help="use the stacked binary timer and three control shelves")
    parser.add_argument("--return-clock",action="store_true",help="fold the 58- or 56-tick controller below its upper counter")
    parser.add_argument("--raised-clock",action="store_true",help="fold both outer counter rows into the high slots")
    parser.add_argument("--raw-period",type=int,choices=(RAW_PERIOD,FAST_PERIOD,PROFILE_58,PROFILE_56,PROFILE_42),default=RAW_PERIOD,
                        help="oscillator period in redstone ticks, including the matching controller")
    parser.add_argument("--pin-arrays",choices=("u_cpu","u_gpu"),nargs="+",default=(),
                        help="align processor pins directly with the matched internal landing rows")
    parser.add_argument("--processor-rows",choices=("u_cpu","u_gpu"),nargs="+",default=(),
                        help="refit internal processor rows while preserving aligned external pins")
    parser.add_argument("--interior-rows",choices=("u_cpu","u_gpu"),nargs="+",default=(),
                        help="close inner approach gaps and realign the processor stair connections")
    parser.add_argument("--layout",action="append",help="restrict the connected comparison to a specific floorplan")
    parser.add_argument("--overlay",action="store_true",help="replay and keep checked per-component chunk masks")
    parser.add_argument("--probe-buses",type=Path,metavar="SPARSE_RUNNER",
                        help="test the embedded memory wires and crossing inclines in the sparse interpreter")
    parser.add_argument("--clock-seed",nargs=2,type=int,metavar=("CAPTURE","CORE"),
                        help="start at a measured tap pair and perform the full timing search")
    stage = parser.add_mutually_exclusive_group(required=True)
    stage.add_argument("--parts",nargs="+",help="measure selected individual circuits")
    stage.add_argument("--route",action="store_true",help="wire and check the entire design without a save")
    args = parser.parse_args()
    if not set(args.processor_rows)<=set(args.pin_arrays):
        parser.error("--processor-rows requires --pin-arrays on the same processors")
    if not set(args.interior_rows)<=set(args.processor_rows):
        parser.error("--interior-rows requires --processor-rows on the same processors")
    if not valid_folds(args.fold,args.middle,args.pin_arrays,args.processor_rows,args.interior_rows):
        parser.error("pin arrays require --middle and --fold on the same processors. The bridge needs both")
    if args.return_clock and (not args.tall_clock or args.raw_period not in (PROFILE_58,PROFILE_56)):
        parser.error("the clock return needs --tall-clock with --raw-period 58 or 56")
    if args.plate_clock and args.raw_period not in (PROFILE_42,PROFILE_56):
        parser.error("--plate-clock requires --raw-period 42 or 56")
    if args.raw_period==PROFILE_42 and not args.plate_clock:
        parser.error("42 ticks requires --plate-clock")
    if args.raw_period==PROFILE_56 and not (args.return_clock or args.plate_clock):
        parser.error("--raw-period 56 requires --plate-clock or both --return-clock and --tall-clock")
    if args.raised_clock and (not args.return_clock or args.raw_period!=PROFILE_56):
        parser.error("--raised-clock requires --raw-period 56 --return-clock --tall-clock")
    if args.raw_period!=RAW_PERIOD and not (args.tall_clock or args.plate_clock):
        parser.error("the shorter oscillator requires --tall-clock")
    if args.capture_matrix and (args.schedule=="reference" or args.export_chips):
        parser.error("the capture matrix needs a compact schedule without chip export")
    if args.column_decoder and not (args.graphics_socket or args.processor_storage):
        parser.error("--column-decoder requires processor storage")
    if (args.narrow_clock or args.tall_clock or args.plate_clock) and args.schedule=="reference":
        parser.error("the reference layout keeps its original counter")
    if args.register_panel and (not args.graphics_socket or args.schedule!="registers"):
        parser.error("--register-panel requires the registers schedule and --graphics-socket")
    study=Study.setup(args.work,args.schedule,yosys=args.yosys,branches=args.branches)
    if (args.stacked_outlets or args.processor_ram or args.processor_storage or args.graphics_socket) and args.outlets is None:
        parser.error("stacked storage requires --outlets")
    if args.outlets is not None:
        study.config["memory"]["outlets"] = (tuple(args.outlets[:2]),tuple(args.outlets[2:]))
        study.config["memory"]["stacked_outlets"] = args.stacked_outlets
        study.config["memory"]["processor_ram"] = args.processor_ram or args.processor_storage or args.graphics_socket
        study.config["memory"]["processor_flash"] = args.processor_storage or args.graphics_socket
        study.config["memory"]["graphics_socket"] = args.graphics_socket
        study.config["memory"]["register_panel"] = args.register_panel
        study.config["memory"]["column_decoder"] = args.column_decoder
        generator.geometry_from_config(study.config)
    study.load_receipts(args.reuse)
    from shamaos.circuit_library import CircuitLibrary,export_chip,publish_index
    source = machine._digest(machine._sources(ROOT))
    if args.prewired:
        if args.export:
            parser.error("portable chips do not provide a legacy checkpoint receipt")
        study.library = CircuitLibrary.open(source,args.prewired)
    if args.export_chips:
        entries = {}
        def collect(name,record,part,options):
            entries[name] = export_chip(args.export_chips,source,name,record,
                                         options=options,reserve=RESERVE,sealed=part)
        study.exporter = collect
    if set(args.center).intersection(args.dense) or set(args.fold).intersection((*args.center,*args.dense)):
        parser.error("choose a single routing recipe per component")
    if set([*(args.parts or ()), *args.dense])-study.maps.keys():
        parser.error("choose among "+", ".join(study.maps))
    if args.parts:
        if args.overlay or args.probe_buses:
            parser.error("--overlay and --probe-buses require --route")
        records = {}
        for part in args.parts:
            records[part] = study.measure_one(part,dense=part in args.dense,center=part in args.center,
                                              fold=part in args.fold,middle=part in args.middle,
                                              narrow_clock=args.narrow_clock,tall_clock=args.tall_clock,
                                              pin_array=part in args.pin_arrays,processor_rows=part in args.processor_rows,
                                              interior_rows=part in args.interior_rows,
                                              raw_period_ticks=args.raw_period,return_clock=args.return_clock,raised_clock=args.raised_clock,plate_clock=args.plate_clock,capture_matrix=args.capture_matrix)
            gc.collect()
        result = dict(schedule=study.mode, source=generator.source_provenance(), parts=records,
                      complete_connection=False, world_generated=False, native_runtime_verified=False)
    else:
        from shamaos.input_schedule import InputSchedule
        seed = InputSchedule(*args.clock_seed,args.raw_period) if args.clock_seed else None
        result = study.route(layouts=args.layout,dense=args.dense,center=args.center,fold=args.fold,
                             middle=args.middle,narrow_clock=args.narrow_clock,tall_clock=args.tall_clock,overlay=args.overlay,seed=seed,
                             pin_arrays=args.pin_arrays,processor_rows=args.processor_rows,interior_rows=args.interior_rows,
                             probe_buses=args.probe_buses,
                             raw_period_ticks=args.raw_period,return_clock=args.return_clock,raised_clock=args.raised_clock,plate_clock=args.plate_clock,capture_matrix=args.capture_matrix)
    if args.export:
        study.save_receipts(args.export)
    if args.export_chips:
        publish_index(args.export_chips,source,entries,reserve=RESERVE)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    restart._save_json(args.output,result,RESERVE)


if __name__ == "__main__":
    main()
