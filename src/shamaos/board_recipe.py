"""One reproducible physical assembly, shared by measurements and generation.

A published comparison can seed the balanced generator. It contains no
geometry, magic clocks or pass flags that can authorize writing a world.
All parts are rebuilt or audited, wiring is regenerated from the shell,
and the complete system must match the measured dimensions and timing.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import asdict, replace
import gc
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import bounded_checkpoint as cp, machine_build as machine
from . import generator, placement_restart as restart, system_build as system
from .component_build import place_component
from .hardware.clock import RAW_PERIOD, PROFILE_42, PROFILE_56, PROFILE_58, oscillator_half_period
from .hardware.clock_control import place_clock_control
from .hardware.local_router import ClockCapacityError
from .hardware.partition_placement import PlacementError
from .hardware.register_partition import place_register_bank
from .hardware.stack_bank import place_stack_bank
from .machine_timing import component_timing_problem, period_for
from .model import Vec3
from .optimization import Cost
from .register_links import register_qualification
from .shell_partition import partition_shell, SHELL_LOGIC_INSTANCE


SCHEDULES = ("reference","balanced","registers")


def recipe(name, *, dense=False):
    """Specify layout settings for a complete source-bound candidate."""
    if not dense and name in ("u_cpu","u_gpu","u_input_capture","u_display_bridge",SHELL_LOGIC_INSTANCE):
        return dict(port_budget=120 if name in ("u_cpu","u_gpu") else 80, stacked_logic=True,
                    dense_logic=True, low_profile=True, native_layout=True,
                    localize=True, stacked_rows=True)
    return dict(machine._variants(name))["dense"]


def map_board(root, directory, mode, yosys, reserve, progress):
    if mode not in SCHEDULES:
        raise ValueError("unknown physical processor schedule")
    with restart._writer_lock(directory/"mapping"):
        artifacts, original = machine.map_machine(root,directory,yosys,
            reserve_bytes=reserve,progress=progress,balanced=mode!="reference",register_bank=mode=="registers")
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
    key = machine._digest({Path(p).relative_to(cp.PACKAGE).as_posix():v for p,v in cp.BOOT_SOURCES.items()})
    return maps,shell,original,extra,extraction,key


def map_for(maps,name,mode):
    top,path = maps[name]
    if path is None or top=="shama_clock_control":
        raise ValueError(f"{name} is a fixed template")
    if top in machine._PROCESSOR_MAPS and mode!="reference":
        path = path.with_suffix(".compounds.json")
    return top,path


def open_part(name, top, path, geometry, mode, pins, scratch, stack, *, center, reserve,
              fold=False, middle=False, narrow_clock=False, tall_clock=False, pin_array=False, dense=False,
              library=None, export=None, processor_rows=False, interior_rows=False, raw_period_ticks=RAW_PERIOD,return_clock=False,
              raised_clock=False, plate_clock=False, capture_matrix=False):
    settings = dict(surface_y=geometry.surface_y, maximum_y=machine.PARTITION_ROOF)
    if top=="shama_input_capture" and capture_matrix:
        if type(capture_matrix) is not bool or mode=="reference" or export is not None:
            raise ValueError("the capture matrix needs the compact input map and its native generator")
        from .hardware.capture_matrix import place_capture_matrix
        return place_capture_matrix(path,origin=Vec3(0,geometry.surface_y+1,0),**settings)
    if top=="shama_register_bank":
        return place_register_bank(**settings)
    if top=="shama_stack_bank":
        return place_stack_bank(**settings,staggered=geometry.memory_staggered,
                                decoder_branches=geometry.memory_decoder_branches)
    if top=="shama_clock_control":
        if type(plate_clock) is not bool:
            raise ValueError("invalid plate clock option")
        if plate_clock:
            if raw_period_ticks not in (PROFILE_42,PROFILE_56) or narrow_clock or tall_clock or return_clock or raised_clock or mode=="reference":
                raise ValueError("the stacked binary controller needs its 42- or 56-tick oscillator")
            from .hardware.plate_clock import place_plate_clock
            return place_plate_clock(path,system.clock_control_artifacts(path),raw_period_ticks=raw_period_ticks,
                origin=Vec3(0,geometry.surface_y+1,0),**settings)
        return place_clock_control(path,system.clock_control_artifacts(path),folded=True,
            compact_clock=mode!="reference",narrow_clock=narrow_clock,tall_clock=tall_clock,
            raw_period_ticks=raw_period_ticks,return_clock=return_clock,raised_clock=raised_clock,
            origin=Vec3(0,geometry.surface_y+1,0),**settings)
    options = dict(dense=dense,center=center,fold=fold,middle=middle,pin_array=pin_array,
                   processor_rows=processor_rows,interior_rows=interior_rows)
    part = None
    if library is not None and name in library.entries and geometry.surface_y == -61:
        if export is not None:
            raise ValueError("chip export requires a fresh source placement")
        if top in machine._PROCESSOR_MAPS and mode!="reference":
            path = path.with_suffix(".compounds.json")
        part = library.restore(name,top,path,cache=Path(scratch)/name,reserve=reserve,
                               surface=geometry.surface_y,roof=machine.PARTITION_ROOF,**options)
    if part is None:
        record = pins(name)
        if center or fold:
            from .port_shelf import recenter
            record = recenter(record,name,Path(scratch)/(name+"-ports.pickle"),reserve_bytes=reserve,
                              fold=fold,middle=middle,pin_array=pin_array,processor_rows=processor_rows,interior_rows=interior_rows)
            from .hardware.io_rows import LAYOUTS
            if interior_rows or (middle and name in LAYOUTS):
                from .processor_refresh import refresh
                record = refresh(record,name,Path(scratch)/(name+"-contacts.pickle"),reserve_bytes=reserve)
                if name=="u_input":
                    try:
                        record = refresh(record,name,Path(scratch)/(name+"-fifo.pickle"),
                                         reserve_bytes=reserve,tiered=True)
                    except PlacementError:
                        # Preserve the verified fixed-pin FIFO on unmatched maps.
                        pass
                if interior_rows:
                    # Start from the same verified contacts as the shipped
                    # library. A new compiler cut may lack the two facing
                    # rows needed for the additional channel compaction.
                    try:
                        record = refresh(record,name,Path(scratch)/(name+"-channels.pickle"),
                                         reserve_bytes=reserve,fold_channels=True)
                        if name in ("u_cpu","u_gpu"):
                            # This changes real pins. Qualify both routed
                            # processors with the same motherboard replay.
                            record = refresh(record,name,Path(scratch)/(name+"-tiers.pickle"),
                                             reserve_bytes=reserve,tiered=True)
                            record = refresh(record,name,Path(scratch)/(name+"-buses.pickle"),
                                             reserve_bytes=reserve,planar=True)
                    except PlacementError:
                        # Retain the previous audited placement. A replay
                        # still has to match the selected board's receipt.
                        pass
        part = cp.seal_placement(**record,cache=Path(scratch)/name,
                                 reuse_geometry=True,period_ticks=period_for(name))
    stack.callback(part.close)
    if problem := component_timing_problem(name,part.register_timing()):
        raise PlacementError(f"{name} fails static timing: {problem}")
    if export is not None:
        export(name,record,part,options)
    return part


def connect_board(config, root, parts, assembly, shell, original, extra, extraction,
                  *, reserve, progress, layouts, seed=None):
    geometry = generator.geometry_from_config(config)
    def connect(**args):
        if args["logic_backend"]!="bounded" or args["root"]!=root or args.get("bounded_options"):
            raise ValueError("expected a bounded assembly in this checkout")
        return machine.wire_assignment(parts,shell,owner=connect,surface=geometry.surface_y,
            paired=geometry,assembly=assembly,buffered=True,
            profile="compare",base_origin=args["base_origin"],original_shell=original,
            extra_child=extra,extracted=extraction,reserve_bytes=reserve,progress=progress,layouts=layouts,
            clock_seed=seed)
    return generator._route_candidate(config,assembly,connect)


def _cost(item, samples):
    b,clock = item["board"],item["clock"]
    mode = item["schedule"]
    if mode not in SCHEDULES:
        raise ValueError("unrecognized schedule")
    cycles = samples["cycles"]["reference" if mode=="reference" else "balanced"]
    period = clock["turbo_period_ticks"]
    if (clock["normal_period_ticks"]!=2*period or period<clock["minimum_period_ticks"]
            or not clock["statically_eligible"] or item["firmware"]!=samples["firmware_sha256"]
            or item["rtl"]!=samples["source_digest"] or
            item["workload_ticks"]!={k:period*v for k,v in cycles.items()}):
        raise ValueError("timing or application samples changed")
    return Cost(b["occupied"],b["x"],b["z"],tuple(sorted(item["workload_ticks"].items())),
                item["partition_blocks"],item["wire_placements"],clock["minimum_period_ticks"])


def choose_record(data,samples,source):
    """Repeat the size/speed comparison instead of trusting a saved index."""
    rows = data["designs"]
    if (data["schema"]!=1 or data["in_game_verified"] is not False or len(rows)<2
            or rows[0]["schedule"]!="reference" or any(r["sources"]!=source for r in rows)):
        raise ValueError("a matching full comparison is required")
    base = _cost(rows[0],samples)
    original = rows[0]["clock"]
    ranks = {}
    for i,row in enumerate(rows):
        score = _cost(row,samples)
        if (score.regressions(base) or any(row["clock"][key]>original[key]
                for key in ("capture_period_ticks","turbo_period_ticks"))):
            continue
        ranks[i] = score.rank(base)
    best = min(ranks,key=ranks.get)
    if best!=data["selected"]:
        raise ValueError("comparison ranking changed")
    return rows[best]


def measured_board(geometry, profile):
    """Display an unchanged routed measurement without running a placement."""
    from .workloads import read_workloads
    root = system._repo_root()
    path = root/"docs/evidence/connected-comparison.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_bytes())
        current = machine._digest(generator.source_provenance()["files_sha256"])
        best = choose_record(data,read_workloads(root),current)
        row = data["designs"][0] if profile=="reference" else best
        if (machine._digest(row["hardware"])!=machine._digest(asdict(geometry))
                or row["schedule"]=="registers" and not register_qualification(root)["eligible"]):
            return None
        board = row["board"]
        split = row["split"]
        if (board["occupied"]+board["empty"]!=board["x"]*board["z"]
                or split["component_union"]+split["only_wires"]!=board["occupied"]
                or split["shared"]+split["only_wires"]!=split["wire_union"]
                or any(p["occupied"]+p["empty"]!=p["x"]*p["z"] for p in row["layers"].values())):
            raise ValueError("inconsistent wired board")
        return row
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        return None


def load_choice(config,root):
    """Only seed an unmodified default machine, never a user-pinned geometry."""
    from .workloads import read_workloads
    g = config["generator"]
    if (g.get("profile")!="balanced" or g.get("bounded_logic") or g.get("logic_backend")!="bounded"
            or config["memory"].keys() & {"staggered","decoder_branches","bit_pitch","bank_bit_pitch",
                                          "outlets","stacked_outlets","processor_ram","processor_flash","graphics_socket",
                                          "register_panel","column_decoder"}):
        return None
    path = root/"docs/evidence/connected-comparison.json"
    if not path.is_file():
        return None
    try:
        provenance = machine._digest(generator.source_provenance()["files_sha256"])
        row = choose_record(json.loads(path.read_bytes()),read_workloads(root),provenance)
        mode = row["schedule"]
        if mode=="registers" and not register_qualification(root)["eligible"]:
            return None
        bounds = row["hardware"]
        storage = dict(staggered=bounds["memory_staggered"],
                       decoder_branches=bounds["memory_decoder_branches"])
        if "memory_outlets" in bounds:
            storage["outlets"] = bounds["memory_outlets"]
            storage["stacked_outlets"] = bounds.get("stacked_outlets",False)
            storage["processor_ram"] = bounds.get("processor_ram",False)
            storage["processor_flash"] = bounds.get("processor_flash",False)
            storage["graphics_socket"] = bounds.get("graphics_socket",False)
            storage["register_panel"] = bounds.get("register_panel",False)
            storage["column_decoder"] = bounds.get("column_decoder",False)
        if type(storage["staggered"]) is not bool or storage["decoder_branches"] not in (1,16,32):
            return None
        selected = dict(config,memory=dict(config["memory"],**storage))
        geometry = generator.geometry_from_config(selected)
        from .hardware.array_fold import valid_folds
        from .input_schedule import InputSchedule
        folded = set(row.get("fold",[]))
        inner = set(row.get("middle",[]))
        narrow = row.get("narrow_clock",False)
        tall = row.get("tall_clock",False)
        period = row["clock"].get("raw_period_ticks",RAW_PERIOD)
        oscillator_half_period(period)
        matrix = row.get("capture_matrix",False)
        if type(matrix) is not bool or matrix and mode=="reference":
            return None
        plate = row.get("plate_clock",False)
        folded_return = row.get('return_clock',False)
        if type(plate) is not bool or plate and (period not in (PROFILE_42,PROFILE_56) or narrow or tall or folded_return or mode=="reference"):
            return None
        if (type(folded_return) is not bool or folded_return and period not in (PROFILE_58,PROFILE_56)
                or period==PROFILE_42 and not plate
                or period==PROFILE_56 and not (folded_return or plate)):
            return None
        raised = row.get("raised_clock",False)
        if type(raised) is not bool or raised and (not folded_return or period!=PROFILE_56):
            return None
        if period!=RAW_PERIOD and not (tall or plate):
            return None
        if "seed" in row and InputSchedule(**row["seed"]).raw_period_ticks!=period:
            return None
        if (geometry.surface_y!=-61 or machine._digest(asdict(geometry))!=machine._digest(bounds)
                or not row["layout_filter"] or set(row["center"])-{"u_cpu","u_gpu"}
                or not valid_folds(folded,inner,row.get("pin_arrays",()),row.get("processor_rows",()),
                                   row.get("interior_rows",()))
                or folded.intersection(row["center"]+row["dense"])
                or type(narrow) is not bool or type(tall) is not bool or narrow and tall
                or (narrow or tall) and mode=="reference"
                or set(row["dense"]).intersection(row["center"])):
            return None
        return selected,storage,row
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        return None


def reproduce(config,directory,reserve,progress,stack,build_dir):
    """Rebuild a measured winner under the machine factory's existing lock."""
    from .clock_profile import _require_profile
    from .input_schedule import InputSchedule
    root = system._repo_root()
    choice = load_choice(config,root)
    if not choice:
        return None
    selected,storage,row = choice
    from .circuit_library import CircuitLibrary
    library = CircuitLibrary.open(row["rtl"],optional=True)
    mode = row["schedule"]
    geometry = generator.geometry_from_config(selected)
    with ExitStack() as audit:
        maps,shell,original,extra,extraction,key = map_board(root,directory,mode,
            config["generator"].get("yosys","yosys"),reserve,progress)
        temp = Path(audit.enter_context(TemporaryDirectory(dir=directory,prefix=".replay-")))
        def pins(name):
            top,path = map_for(maps,name,mode)
            options = recipe(name,dense=name in row["dense"])
            location = directory/"parts"/key/cp.sha(path)/name/machine._digest(options)
            return place_component(path,top,location,packed_geometry=True,
                progress=lambda stage,**info:progress(stage,name=name,**info),
                reserve_bytes=reserve,surface_y=geometry.surface_y,maximum_y=machine.PARTITION_ROOF,**options)
        parts = {}
        try:
            for name,(top,path) in maps.items():
                progress("placing",name=name)
                part = open_part(name,top,path,geometry,mode,pins,temp,audit,
                                 center=name in row["center"],fold=name in row.get("fold",()),
                                 middle=name in row.get("middle",()),narrow_clock=row.get("narrow_clock",False),
                                 tall_clock=row.get("tall_clock",False),pin_array=name in row.get("pin_arrays",()),
                                 processor_rows=name in row.get("processor_rows",()),reserve=reserve,
                                 interior_rows=name in row.get("interior_rows",()),
                                 raw_period_ticks=row["clock"].get("raw_period_ticks",RAW_PERIOD),
                                 return_clock=row.get("return_clock",False),raised_clock=row.get("raised_clock",False),
                                 plate_clock=row.get("plate_clock",False),capture_matrix=row.get("capture_matrix",False),
                                 dense=name in row["dense"],library=library)
                size = part.bounds.size
                parts[name] = part
                progress("placed",name=name,width=size.x,height=size.y,depth=size.z)
                gc.collect()
            output = directory/"assembly"/machine._digest([key,mode,row["layout_filter"],row["center"],
                                       row.get("fold",[]),row.get("middle",[]),row.get("narrow_clock",False),
                                       row.get("tall_clock",False),row.get("pin_arrays",[]),row.get("processor_rows",[]),
                                       row.get("interior_rows",[]),
                                       row["clock"].get("raw_period_ticks",RAW_PERIOD),row.get("return_clock",False),
                                       row.get("raised_clock",False),row.get("plate_clock",False),row.get("capture_matrix",False),row.get("seed")])
            output.mkdir(exist_ok=True,parents=True)
            # Retiming can shorten data trunks on the already placed board.
            # Seed the original search and rerun it with its frozen geometry.
            taps = row.get("seed",row["clock"])
            result = connect_board(selected,root,parts,output,shell,original,extra,extraction,
                                   reserve=reserve,progress=progress,layouts=row["layout_filter"],
                                   seed=InputSchedule.from_report(taps))
        except (PlacementError,ClockCapacityError,system.DeviceRoutingError) as error:
            progress("layout-rejected",name="board",layout=row["layout"],reason=str(error))
            return None
        fitted,prepared,fp,timing = result
        if not timing or timing["static_violations"] or not prepared.metadata.get("device_connections"):
            return None
        c = timing["clock_profile"]
        _require_profile(timing,InputSchedule.from_report(c))
        total = fp["computer"]
        b = row["board"]
        if (total["occupied_horizontal_chunks"]!=b["occupied"] or
                total["chunk_width"]!=b["x"] or total["chunk_depth"]!=b["z"] or
                c["raw_period_ticks"]!=row["clock"].get("raw_period_ticks",RAW_PERIOD)
                or any(c[k]!=row["clock"][k] for k in ("turbo_period_ticks","capture_period_ticks",
                                                     "minimum_period_ticks","normal_period_ticks")) or
                prepared.logic.shell.source["layout"]!=row["layout"] or
                machine._digest(asdict(generator.geometry_from_config(fitted)))!=machine._digest(row["hardware"])):
            progress("layout-rejected",name="board",layout=row["layout"],reason="replayed measurement changed")
            return None
        for _,part in prepared.logic.partitions:
            part.audit()
        cp.verify_files(cp.BOOT_SOURCES)
        arch = "reference" if mode=="reference" else "balanced"
        policy = dict(profile="balanced",basis="reconnected measured board",sources=row["sources"],
                      schedule=mode,layout=row["layout"],runtime_verified=False)
        generator.write_manifest(build_dir/"layout-comparison.json",policy)
        metadata = dict(prepared.metadata,optimization=policy,storage_selection=storage,architecture=arch)
        stack.enter_context(audit.pop_all())
        return fitted, replace(prepared,metadata=metadata),dict(fp,optimization=policy),dict(timing,architecture=arch)
