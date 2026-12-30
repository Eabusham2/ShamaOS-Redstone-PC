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
from shamaos import placement_restart as restart, system_build as system
from shamaos.cli import _planning_geometry
from shamaos.component_build import place_component
from shamaos.component_metrics import component_metrics
from shamaos.hardware.clock_control import place_clock_control
from shamaos.hardware.register_partition import place_register_bank
from shamaos.hardware.stack_bank import place_stack_bank
from shamaos.machine_timing import component_timing_problem, period_for
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint
from shamaos.register_links import register_qualification
from shamaos.shell_partition import partition_shell, SHELL_LOGIC_INSTANCE
from shamaos.workloads import read_workloads


ROOT = Path(__file__).resolve().parents[1]
RESERVE = 8 << 30
SCHEDULES = ("reference","balanced","registers")


def recipe(name, *, dense=False):
    """Use the same small set of prewired candidates for both schedules."""
    if not dense and name in ("u_cpu","u_gpu","u_input_capture","u_display_bridge",SHELL_LOGIC_INSTANCE):
        return dict(port_budget=120 if name in ("u_cpu","u_gpu") else 80, stacked_logic=True,
                    dense_logic=True, low_profile=True, native_layout=True,
                    localize=True, stacked_rows=True)
    return dict(machine._variants(name))["dense"]


def report(stage, **fields):
    if stage in ("mapping","placing","connecting","retiming","placed","selected"):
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
                    raise ValueError("conflicting component receipts for "+name)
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
        with restart._writer_lock(directory/"mapping"):
            artifacts, original = machine.map_machine(ROOT,directory,yosys,
                reserve_bytes=RESERVE,progress=report,balanced=mode!="reference",register_bank=mode=="registers")
            folder = original.parent/"measurement"
            folder.mkdir(exist_ok=True)
            shell = folder/"shell.json"
            extra = folder/"logic.json"
            names = [n for n,_,_ in artifacts]+["u_panel_pulse"]
            extraction = partition_shell(original,"shama_soc",names,shell,extra)
            if extraction is None:
                raise ValueError("the production shell must include its connecting logic")
            artifacts.append((extraction["instance"],extraction["top"],extra))
        maps = {n:(top,p) for n,top,p in artifacts}
        # Keep planners source-bound while reusing identical controller maps.
        key = machine._digest({Path(p).relative_to(cp.PACKAGE).as_posix():v for p,v in cp.BOOT_SOURCES.items()})
        return cls(directory,mode,config,maps,shell,original,extra,extraction,key)

    def pins(self,name,*,dense=False):
        top,path = self.maps[name]
        if path is None or top=="shama_clock_control":
            raise ValueError(f"{name} is a fixed template")
        if top in machine._PROCESSOR_MAPS and self.mode!="reference":
            path = path.with_suffix(".compounds.json")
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

    def open(self,name,scratch,stack,*,dense=False):
        top,path = self.maps[name]
        geometry = generator.geometry_from_config(self.config)
        settings = dict(surface_y=geometry.surface_y,maximum_y=machine.PARTITION_ROOF)
        if top=="shama_register_bank":
            return place_register_bank(**settings)
        if top=="shama_stack_bank":
            return place_stack_bank(**settings,staggered=geometry.memory_staggered,
                                    decoder_branches=geometry.memory_decoder_branches)
        if top=="shama_clock_control":
            return place_clock_control(path,system.clock_control_artifacts(path),folded=True,
                compact_clock=self.mode!="reference",origin=Vec3(0,geometry.surface_y+1,0),**settings)
        pins = self.pins(name,dense=dense)
        part = cp.seal_placement(**pins,cache=Path(scratch)/name,
                                  reuse_geometry=True,period_ticks=period_for(name))
        stack.callback(part.close)
        error = component_timing_problem(name,part.register_timing())
        if error:
            raise ValueError(f"{name} fails static timing: {error}")
        return part

    def measure_one(self,name,*,dense=False):
        """Run the fresh single-component audit even when a placement cache exists."""
        with TemporaryDirectory(dir=self.directory) as temp, ExitStack() as stack:
            part = self.open(name,temp,stack,dense=dense)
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
            if self.maps[name][1] is not None and name!="u_clock_control":
                data["recipe"] = recipe(name,dense=dense)
                data["clock_receivers"] = sum(count for _,count in part.input_clock_loads().values())
                if data["clock_receivers"]!=data["registers"]:
                    raise ValueError("missing register clock contact")
            print("measured",name,data,flush=True)
            return data

    def route(self,layouts=None,*,dense=(),overlay=False):
        """Connect all processors, interfaces, power controls and fixed devices."""
        # Isolated geometry can be measured in parallel with the application
        # runs. It cannot enter a board comparison without the paired traces.
        if self.mode=="registers" and not register_qualification(ROOT)["eligible"]:
            raise ValueError("register file lacks paired application evidence")
        geometry = generator.geometry_from_config(self.config)
        assembly = self.directory/"connect"/self.mode/machine._digest([asdict(geometry),layouts,sorted(dense)])
        assembly.mkdir(parents=True,exist_ok=True)
        with restart._writer_lock(assembly), TemporaryDirectory(dir=assembly) as temp, ExitStack() as stack:
            parts = {}
            for name in self.maps:
                part = self.open(name,temp,stack,dense=name in dense)
                report("placed", name=name, size=asdict(part.bounds.size))
                parts[name] = part
                gc.collect()
            def connect(**args):
                if args["logic_backend"]!="bounded" or args["root"]!=ROOT:
                    raise ValueError("expected a bounded comparison in this checkout")
                return machine.wire_assignment(parts,self.shell,owner=connect,surface=geometry.surface_y,
                    paired=geometry,assembly=assembly,buffered=True,
                    profile="compare",base_origin=args["base_origin"],original_shell=self.original,
                    extra_child=self.extra,extracted=self.extraction,reserve_bytes=RESERVE,
                    progress=report,layouts=layouts)

            config,prepared,fp,timing = generator._route_candidate(self.config,assembly,connect)
            if not fp or not timing or timing["static_violations"] or not timing["clock_profile"]["statically_eligible"]:
                raise ValueError("physical design failed routed timing qualification")
            if not prepared.metadata["device_connections"]:
                raise ValueError("missing device contact verification")
            samples = read_workloads(ROOT)
            schedule = "reference" if self.mode=="reference" else "balanced"
            period = timing["clock_profile"]["turbo_period_ticks"]
            report_data = dict(schedule=self.mode, source=generator.source_provenance(),
                footprint=fp, timing=timing, metrics=component_metrics(config,prepared,fp,timing),
                devices=prepared.metadata["device_connections"], input_schedule=prepared.logic.shell.source["input_schedule"],
                hardware=asdict(geometry), layout=prepared.logic.shell.source["layout"],
                workload_ticks={k:v*period for k,v in samples["cycles"][schedule].items()},
                layout_filter=layouts,dense=sorted(dense),complete_connection=True,
                world_generated=False, native_runtime_verified=False)
            if overlay:
                if __package__:
                    from .connected_masks import project
                else:
                    from connected_masks import project
                report_data["overlay"] = project(prepared,generator.geometry_from_config(config),fp)
            for name,child in prepared.logic.partitions:
                child.audit()
            cp.verify_files(cp.BOOT_SOURCES)
            return report_data

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work",type=Path,required=True,help="local map and checkpoint cache")
    parser.add_argument("--schedule",choices=SCHEDULES,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--yosys",default="yosys")
    parser.add_argument("--reuse",type=Path,action="append",default=[],help="recheck inputs from an earlier --export")
    parser.add_argument("--export",type=Path,help="record local paths and pins for future full re-audits")
    parser.add_argument("--branches",type=int,choices=(0,1,16,32),help="0 selects the original aligned storage")
    parser.add_argument("--dense",nargs="+",default=(),help="use ordinary dense routing for named logic")
    parser.add_argument("--layout",action="append",help="restrict the connected comparison to a specific floorplan")
    parser.add_argument("--overlay",action="store_true",help="replay and keep checked per-component chunk masks")
    stage = parser.add_mutually_exclusive_group(required=True)
    stage.add_argument("--parts",nargs="+",help="measure selected individual circuits")
    stage.add_argument("--route",action="store_true",help="wire and check the entire design without a save")
    args = parser.parse_args()
    study=Study.setup(args.work,args.schedule,yosys=args.yosys,branches=args.branches)
    study.load_receipts(args.reuse)
    if set([*(args.parts or ()), *args.dense])-study.maps.keys():
        parser.error("choose among "+", ".join(study.maps))
    if args.parts:
        if args.overlay:
            parser.error("--overlay requires --route")
        records = {}
        for part in args.parts:
            records[part] = study.measure_one(part,dense=part in args.dense)
            gc.collect()
        result = dict(schedule=study.mode, source=generator.source_provenance(), parts=records,
                      complete_connection=False, world_generated=False, native_runtime_verified=False)
    else:
        result = study.route(layouts=args.layout,dense=args.dense,overlay=args.overlay)
    if args.export:
        study.save_receipts(args.export)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    restart._save_json(args.output,result,RESERVE)


if __name__ == "__main__":
    main()
