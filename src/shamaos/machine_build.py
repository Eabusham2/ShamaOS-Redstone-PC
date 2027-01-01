"""Build the compact machine from the checkout's real RTL, one component at a time."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import bounded_checkpoint as cp, placement_restart as restart, system_build as system
from .bounded_system import SHELL_BRANCH_CLEARANCE, prepare_bounded_logic, _strict_shell
from .component_build import place_component
from .hardware.clock_control import place_clock_control
from .hardware.local_router import ClockCapacityError
from .hardware.partition_placement import PlacementError
from .model import Vec3
from .placement_footprint import ChunkFootprint
from .shell_placement import compare_layouts, layer_components, plan_shell_placement
from .synthesis import MacroInstance, build_physical_netlist


# Keep four blocks between crossing planes and room for the stair/landing
# below each pair. The upper pair at 315/319 belongs to the device routes.
SHELL_BRANCH = 301
SHELL_TRUNK = 305
PARTITION_ROOF = SHELL_BRANCH - SHELL_BRANCH_CLEARANCE
GAP = 16


def _digest(record):
    return sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _tool(executable):
    if str(executable) == "yosys" and sys.prefix != sys.base_prefix:
        # Running .venv/bin/shamaos directly does not activate its PATH.
        # Prefer the matching project tool when the environment contains it.
        sibling = shutil.which("yosys", path=str(Path(sys.executable).parent))
        if sibling:
            executable = sibling
    path = shutil.which(str(executable))
    if not path:
        raise ValueError("Yosys is missing. Use --yosys with the path to Yosys 0.33.")
    path = str(Path(path).resolve())
    result = subprocess.run([path, "-V"], text=True, capture_output=True, check=True, timeout=15)
    version = result.stdout.strip()
    # The startup and STEP layouts are tied to the actual mapped gates.
    if version.split()[:2] != ["Yosys", "0.33"]:
        raise ValueError(f"The clock island uses Yosys 0.33. Found {version!r}. Select it with --yosys.")
    try:
        # Load only the installed library declarations. No project source
        # is read or mapped by this capability check.
        subprocess.run([path, "-Qq", "-p", "read_verilog -lib +/techmap.v"],
                       text=True, capture_output=True, check=True, timeout=15)
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Yosys cannot load its share/techmap.v from {path}: {exc.stderr}") from exc
    return dict(path=path, version=version, sha256=cp.sha(path))


def _sources(root):
    # Unit-test workloads are never design inputs. Pin the actual gate
    # library as well as both Yosys scripts and every design/header file.
    files = [p for p in (root / "rtl").rglob("*") if p.suffix in (".v", ".sv", ".svh", ".vh")
             and not p.name.startswith("tb_")]
    files.extend(root / "synth" / n for n in ("redstone.ys", "redstone_aig.ys", "redstone.lib"))
    # SOC_RTL_FILES and the extra preflight inputs use repository paths.
    # Windows backslashes would make every required RTL file look absent.
    return {p.relative_to(root).as_posix(): cp.sha(p) for p in sorted(files)}


def _check_rtl(root, executable, *, balanced=False):
    """Read the selected compilation units. No hierarchy, mapping or layout."""
    sources = system._flash_os_sources([root / name for name in system.SOC_RTL_FILES],root,
                                       balanced=balanced)
    # These paths come from the package's fixed source list. They are
    # relative to the checkout so a directory with spaces is unambiguous.
    files = " ".join(f'"{source.relative_to(root).as_posix()}"' for source in sources)
    checked = subprocess.run([executable,"-Qq","-p","read_verilog -sv -defer -I rtl "+files],
                             cwd=root,text=True,capture_output=True,timeout=30)
    if checked.returncode:
        raise ValueError("compact hardware source error: " + (checked.stderr or checked.stdout)[-1800:])
    return len(sources)


def _check_machine_options(config):
    """Reject options that contradict the physical modules before starting the mapper."""
    fixed = {
        "cpu": dict(word_bits=32,general_registers=16,instruction_bits=32,call_stack_depth=256,
                    data_stack_depth=256,native_sha=True),
        "memory": dict(bank_words=1024,bank_word_bits=32,row_decoder="binary"),
        "gpu": dict(command_queue_entries=256,independent_processor=True),
        "display": dict(double_buffer=True,pixel_pitch_x=3,pixel_pitch_y=2,font_width=6,font_height=8),
        "os": dict(boot_from_flash=True,load_to_ram=True,resident_kernel=True,confirm_destructive_actions=True),
        "generator": dict(physical_ram=True,physical_flash=True,physical_cache=True,physical_display=True,
                          physical_input=True,synthesize_logic=True),
    }
    for section, fields in fixed.items():
        settings = config.get(section,{})
        for name, expected in fields.items():
            actual = settings.get(name,expected)
            if type(actual) is not type(expected) or actual != expected:
                raise ValueError(f"compact hardware requires {section}.{name}={expected!r}")


def check_inputs(config, world_path):
    """Validate the launch environment without mapping RTL or placing any blocks."""
    from .generator import _capacity_claims, geometry_from_config, validate_manifest_capacity
    from .hardware.clock_control import TEMPLATE, TEMPLATE_SHA, FOLDED_TEMPLATE, FOLDED_SHA
    from .hardware import raw_counter
    from .os_image import APP_IDS, build_default_os_image, render_boot_parameters
    from .flash_os import OS_FILE, RESIDENT_BYTES, render_flash_parameters
    from .flashfs import ShamaFS
    from .worldio import WorldWriteError
    from .optimization import profile_for
    settings = config["generator"]
    destination = Path(world_path).resolve()
    cache = Path(settings["checkpoint_dir"]).resolve()
    work = Path(settings.get("build_dir", "build/physical")).resolve()
    if (destination == cache or destination in cache.parents or cache in destination.parents
            or destination == work or destination in work.parents):
        raise WorldWriteError("keep the component checkpoints and the Minecraft save in separate directories")
    if destination.exists():
        if not destination.is_dir():
            raise WorldWriteError("world destination must be a directory")
        if (destination / "level.dat").exists():
            marker = destination / "shamaos" / "world.json"
            if not marker.is_file() or json.loads(marker.read_text()).get("format") != "shamaos-native-anvil-v1":
                raise WorldWriteError("use an empty destination or a closed ShamaOS-generated save")
        elif any(destination.iterdir()):
            raise WorldWriteError("new native world destination must be empty")
    world = config["world"]
    if (world["minecraft_version"], world["data_version"], world["dimension"]) != (
            "1.20.4", 3700, "minecraft:overworld"):
        raise WorldWriteError("the generated PC requires the Java 1.20.4 overworld")
    geometry = geometry_from_config(config)
    claims = _capacity_claims(config)
    contract = validate_manifest_capacity(claims)
    if contract["errors"]:
        raise ValueError("invalid machine capacity: " + ", ".join(contract["errors"]))
    _check_machine_options(config)
    profile = profile_for(settings)
    balanced = profile != "reference"
    if geometry.display_orientation != "upright" or not geometry.memory_binary_rows:
        raise ValueError("the full machine requires the upright screen, physical inputs and synthesized logic")
    if settings.get("bounded_logic"):
        raise ValueError("custom bounded_logic settings require the standalone bounded backend")
    root = system._repo_root()
    inputs = _sources(root)
    required = set(system.SOC_RTL_FILES)
    if balanced:
        required.add("rtl/shama_balanced_machine.svh")
    required.update(f"rtl/{top}.sv" for _, top in system.INPUT_HELPERS)
    required.update(("rtl/shama_private_stacks.svh", "rtl/shama_compact_machine.svh", "rtl/shama_compact_memory.svh",
                     "rtl/shama_flash_machine.svh", "rtl/shama_flash_params.svh", "rtl/shama_flash_bus.svh",
                     "rtl/shama_flash_memory.svh",
                     "rtl/shama_compact_input.svh", "rtl/shama_compact_display.svh",
                     "rtl/shama_native_cells.svh", "rtl/shama_input_cells.svh","rtl/shama_boot_params.svh"))
    missing = required - inputs.keys()
    if missing:
        raise ValueError("incomplete source checkout, missing " + ", ".join(sorted(missing)))
    if cp.sha(TEMPLATE) != TEMPLATE_SHA:
        raise ValueError("the clock controller template has changed")
    if cp.sha(FOLDED_TEMPLATE) != FOLDED_SHA:
        raise ValueError("the compact clock controller template has changed")
    if cp.sha(raw_counter.TEMPLATE) != raw_counter.TEMPLATE_SHA:
        raise ValueError("the divider and input counter template has changed")
    if find_spec("kahip") is None:
        raise ValueError("install the project dependency kahip==3.30 before generating the machine")
    if cp.sha(raw_counter.FOLDED_TEMPLATE) != raw_counter.FOLDED_SHA:
        raise ValueError("the packed counter template has changed")
    if balanced:
        from .hardware import clock_control
        if any(cp.sha(m.COMPACT_TEMPLATE) != m.COMPACT_SHA for m in (clock_control, raw_counter)):
            raise ValueError("the shorter clock corridors have changed")
    image = build_default_os_image(geometry.flash_bytes)
    if set(image.app_pc_words) != set(APP_IDS) or set(APP_IDS.values()) != set(range(9)):
        raise ValueError("the physical image must contain all nine application entries")
    if ((root / "rtl/shama_boot_params.svh").read_text() != render_boot_parameters(image)
            or (root / "rtl/shama_flash_params.svh").read_text() != render_flash_parameters(image)
            or image.boot_binary):
        raise ValueError("boot firmware, physical cache and mapped RTL parameters disagree")
    tool = _tool(settings.get("yosys", "yosys"))
    units = _check_rtl(root,tool["path"], **({"balanced": True} if balanced else {}))
    comparison = None
    if balanced:
        from .workloads import available_workloads
        workloads, reason = available_workloads(root)
        comparison = dict(architectures=["reference","balanced"], paired_workloads=workloads is not None,
                          reason=reason, selection="after complete routing and timing")
    def free(path):
        while not path.exists():
            path = path.parent
        if not path.is_dir():
            raise ValueError(f"expected a directory at {path}")
        return shutil.disk_usage(path).free
    banks = [key for group in system.PRIVATE_BANKS.values() for key in group]
    return dict(source_inputs="passed", profile=profile, architecture="balanced" if balanced else "reference",
        processor_comparison=comparison,
        yosys=tool["version"], rtl_files=len(inputs),
        supervisor_file=OS_FILE, supervisor_bytes=len(ShamaFS.deserialize(image.image).read_file(OS_FILE)),
        supervisor_ram_bytes=RESIDENT_BYTES,
        parsed_compact_units=units, cpu_word_bits=32, architectural_registers=16,
        stack_depth_each=256, gpu_commands=256, display_buffers=2, input_event_slots=16,
        direct_components=[name for name, _ in system.PARTITION_SPECS],
        input_helpers=[name for name, _ in system.INPUT_HELPERS] + ["u_panel_pulse"],
        private_banks=banks, private_bytes=1024*len(banks),
        physical_bytes=dict(ram=geometry.ram_bytes, cache=geometry.cache_bytes,
                            vram=geometry.vram_bytes, flash=geometry.flash_bytes),
        screen=[geometry.display_width, geometry.display_height], grass_y=geometry.surface_y,
        minimum_block_y=geometry.minimum_build_y, maximum_block_y=319,
        maximum_bank_layers=geometry.maximum_memory_layers, firmware_apps=len(image.app_pc_words),
        cache_free_bytes=free(cache), world_free_bytes=free(destination),
        checkpoint_reserve_bytes=8 << 30, full_disk_fit_verified=False,
        geometry_generated=False, world_written=False, runtime_verified=False)


_PROCESSOR_MAPS = frozenset(("shama_cpu", "shama_gpu"))


def _compact_gates(top, mapped, *, data=False, compounds=False):
    """Fold private gates in temporary maps before publishing their digests."""
    if data:
        if top not in _PROCESSOR_MAPS:
            raise ValueError("data reductions apply only to the compact CPU and GPU")
        from .compact_data import compact_data as fold
    else:
        if top not in system.AIG_PARTITION_MODULES:
            raise ValueError("only the two direct AIG mappings use local inversion folding")
        from .compact_aig import compact_aig as fold
    before = cp.sha(mapped)
    netlist = json.loads(mapped.read_bytes())
    if data:
        module, counts = fold(netlist["modules"][top], wide=True, **({"compounds":True} if compounds else {}))
    else:
        module, counts = fold(netlist["modules"][top])
    if counts["removed_cells"]:
        netlist["modules"][top] = module
        with mapped.open("w", encoding="utf-8") as stream:
            json.dump(netlist, stream, separators=(",",":"), allow_nan=False)
    receipt = dict(top=top, original_sha256=before, compact_sha256=cp.sha(mapped), **counts)
    restart._save_json(mapped.with_suffix(".folds.json"), receipt, 0)
    return counts


def map_machine(root, directory, yosys, *, reserve_bytes, progress, balanced=False, register_bank=False):
    """Save each complete synthesis output, including every clock child and its shell."""
    tool = _tool(yosys)
    sources = _sources(root)
    stores = system.PRIVATE_BANKS.keys() <= dict(system.PARTITION_SPECS).keys()
    specs = (*system.PARTITION_SPECS, *system.INPUT_HELPERS) if stores else system.PARTITION_SPECS
    # The register-file change has exactly two RTL boundaries. Reuse the
    # other source-pinned artifacts, including the calibrated clock island.
    shared = {}
    if register_bank:
        if not (balanced and stores):
            raise ValueError("vertical register file needs the balanced flash CPU")
        original, _ = map_machine(root, directory, yosys, reserve_bytes=reserve_bytes,
                                  progress=progress, balanced=True)
        shared = {name: path for name, _, path in original if name != "u_cpu" and path is not None}
    identity = dict(schema=9, tool=tool, sources=sources, specs=specs, private_stores=stores,
                    register_bank=register_bank,
                    balanced=balanced and stores,
                    mapping=cp.sha(cp.PACKAGE / "synthesis.py"),
                    compactor=cp.sha(cp.PACKAGE / "compact_aig.py"),
                    reductions=cp.sha(cp.PACKAGE / "compact_data.py"),
                    shapes=cp.sha(cp.PACKAGE / "hardware/logic.py"),
                    gate_delays=cp.sha(cp.PACKAGE / "hardware/register_timing.py"),
                    pipeline=cp.sha(cp.PACKAGE / "machine_build.py"),
                    driver=cp.sha(cp.PACKAGE / "system_build.py"))
    signature = _digest(identity)
    directory = directory / "maps" / signature
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "maps.json"
    records = {}
    if manifest.exists():
        prior = json.loads(manifest.read_text())
        if _digest(prior["identity"]) != signature:
            raise ValueError("mapped component sources differ from the current build")
        records = prior["maps"]
    artifacts = []
    for name, top in (*specs, ("shell", "shama_soc")):
        shell = name == "shell"
        path = directory / ("shama_soc-shell-mapped.json" if shell else f"partition-{name}-{top}.json")
        outputs = [path]
        reduce_data = stores and top in _PROCESSOR_MAPS
        if reduce_data or top in system.AIG_PARTITION_MODULES:
            outputs.append(path.with_suffix(".folds.json"))
        if reduce_data and balanced:
            outputs.extend((path.with_suffix(".compounds.json"),path.with_suffix(".compounds.folds.json")))
        if top == "shama_clock_control":
            outputs.extend(system.clock_control_artifacts(path).values())
        if name in shared:
            path = shared[name]
        elif name in records:
            pins = records[name]
            if set(pins) != {p.name for p in outputs}:
                raise ValueError(f"mapped {name} is missing an output")
            cp.verify_files({str(p): pins[p.name] for p in outputs})
            progress("mapped-reuse", name=name)
        else:
            restart._check_space(directory, reserve_bytes)
            progress("mapping", name=name)
            # Do not let a stale output from a failed tool invocation count.
            with tempfile.TemporaryDirectory(dir=directory, prefix=".mapping-") as scratch:
                temp = Path(scratch) / path.name
                if shell:
                    system.synthesize_soc_shell(root, temp, yosys=tool["path"],
                        clock_mapped=shared.get("u_clock_control",directory / "partition-u_clock_control-shama_clock_control.json"),
                        **({"register_bank": True} if register_bank else {}),
                        **({"private_stores": True, "balanced": balanced} if stores else {}))
                elif stores and (name in system.PRIVATE_BANKS or name in system.MEMORY_ADAPTERS
                                 or name in ("u_input", "u_input_capture", "u_display_bridge")):
                    system.synthesize_partition(root, top, temp, yosys=tool["path"], private_stores=True,
                                                balanced=balanced and name in system.PRIVATE_BANKS,
                                                **({"register_bank":True} if register_bank else {}))
                else:
                    system.synthesize_partition(root, top, temp, yosys=tool["path"])
                if reduce_data and balanced:
                    # Both netlists start from the exact same unmodified ABC
                    # map. A fusion is not selected until after physical routing.
                    variant = temp.with_suffix(".compounds.json")
                    shutil.copyfile(temp,variant)
                    counts = _compact_gates(top,variant,data=True,compounds=True)
                    progress("compound-folds",name=name,**counts)
                if reduce_data or top in system.AIG_PARTITION_MODULES:
                    counts = _compact_gates(top, temp, data=reduce_data)
                    progress("gate-folds", name=name, **counts)
                if any(not (temp.parent / p.name).is_file() for p in outputs):
                    raise ValueError(f"mapper omitted outputs for {name}")
                if sources != _sources(root) or cp.sha(tool["path"]) != tool["sha256"]:
                    raise ValueError("synthesis inputs changed during mapping")
                for output in temp.parent.iterdir():
                    output.replace(directory / output.name)
            records[name] = {p.name: cp.sha(p) for p in outputs}
            restart._save_json(manifest, dict(identity=identity, maps=records), reserve_bytes)
        if not shell:
            artifacts.append((name, top, path))
            if register_bank and name == "u_cpu":
                from .register_links import INSTANCE, TOP
                artifacts.append((INSTANCE, TOP, None))
            if stores:
                artifacts.extend((key, "shama_stack_bank", None) for key in system.PRIVATE_BANKS.get(name, ()))
    if sources != _sources(root):
        raise ValueError("RTL changed while binding component maps")
    if stores:
        from .stack_links import verify_stack_links
        from .input_schedule import verify_panel_links
        from .memory_timing import verify_memory_links
        from .display_timing import verify_display_links
        module = json.loads(path.read_bytes())["modules"]["shama_soc"]
        verify_stack_links(module, full=True)
        verify_panel_links(module)
        verify_memory_links(module)
        verify_display_links(module)
        if register_bank:
            from .register_links import verify_register_links
            verify_register_links(module)
        # Check the original AND the optional compound wiring. A gate
        # hidden behind an opcode select can still create real feedback.
        from .bus_dependencies import verify_shell
        for compound in ((False,True) if balanced else (False,)):
            checked = verify_shell(artifacts,path,compounds=compound)
            progress("dependencies", name="shell", **checked)
    return artifacts, path


_CONTROLLER_GROUPS = {"u_cache": 96, "u_ram": 104, "u_flash": 120, "u_vram": 96}


def _variants(name):
    original = dict(port_budget=64, stacked_logic=False, compact_wiring=False, compact_io=False,
                    group_port_nets=False, shorter_row=False, clock_only_padding=False)
    if name in _CONTROLLER_GROUPS:
        # Wider rows and shorter trunks do not always reduce occupied
        # chunks. Keep the original controller available for comparison.
        yield "original", original
        yield "stack", dict(port_budget=_CONTROLLER_GROUPS[name], stacked_logic=True, low_profile=True)
    # Try short local connections and stacked gate groups inside every
    # processor and controller. An unsafe timing or routing result must
    # fall back to the older compact profile before ordinary spacing.
    yield "dense", dict(port_budget=_CONTROLLER_GROUPS.get(name, 120), stacked_logic=True,
                        dense_logic=True, low_profile=True)
    yield "compact", dict(port_budget=_CONTROLLER_GROUPS.get(name, 120), stacked_logic=False, low_profile=True)
    if name not in _CONTROLLER_GROUPS:
        # Local compaction can leave insufficient space at a later parent.
        # Retry only after a real routing or timing rejection.
        yield "original", original


def _place_one(name, top, mapped, work, scratch, stack, *, surface, roof, reserve, progress,
               alternatives=None, shortlist=None, compound_map=None):
    settings = dict(surface_y=surface, maximum_y=roof)
    if name == "u_registers" and top == "shama_register_bank":
        from .hardware.register_partition import place_register_bank
        return place_register_bank(**settings)
    if top == "shama_stack_bank" and any(name in group for group in system.PRIVATE_BANKS.values()):
        from .hardware.stack_bank import place_stack_bank
        return place_stack_bank(**settings)
    if top == "shama_clock_control":
        def controller(**kwargs):
            return place_clock_control(mapped, system.clock_control_artifacts(mapped),
                                       origin=Vec3(0, surface+1, 0), folded=True, **settings, **kwargs)
        original = controller()
        if alternatives is not None:
            from .input_schedule import RAW
            variants = {"folded":original}
            if shortlist is None or "corridors" in shortlist:
                variants["corridors"] = controller(compact_clock=True)
            candidates = alternatives[name] = {}
            for label, part in variants.items():
                mask = ChunkFootprint()
                part.add_footprint(mask)
                record = part.manifest()
                candidates[label] = (part, dict(**mask.report(), circuit_blocks=record["literal_blocks"],
                    height=part.bounds.size.y, local_ticks=RAW, geometry_sha256=record["layout_sha256"],
                    raw_clock_only=True))
        return original
    # The old cache policy reserved a particular domain number in the
    # separate-write-register map. The compact controllers share a register
    # and require clock matching against their own actual domain IDs.
    def event(stage, **fields):
        if stage in ("checkpoint", "plan", "restored"):
            progress(stage, name=name, **fields)
    from .machine_timing import component_timing_problem, period_for
    # The selected index lives until the machine finishes streaming.
    # Release every rejected or superseded candidate while comparing.
    retained = stack.enter_context(ExitStack())
    best, details = None, {}
    variants = list(_variants(name))
    if alternatives is not None:
        # A different cut can shorten a shared control path that a denser
        # grouping has to send up to a parent and back down again.
        local = dict(port_budget=_CONTROLLER_GROUPS.get(name,80), stacked_logic=True,
                     native_layout=True, dense_logic=True, low_profile=True)
        variants.append(("local", local))
        # Evaluate a compact stack of complete gate rows. Its measured
        # clock period and wire costs compete with the ordinary layouts.
        if name in {"u_cpu","u_gpu","u_shell_logic","u_input","u_input_capture","u_display_bridge"}:
            stacked = dict(local, stacked_rows=True, localize=True,
                           port_budget=120 if compound_map is not None else 80)
            variants.append(("stacked-rows",stacked))
            if (name,top) in (("u_cpu","shama_cpu"),("u_gpu","shama_gpu")):
                variants.append(("port-shelf",stacked))
        # Smaller cuts may lengthen a critical register path. Leave the
        # unmodified native plan eligible and only route distinct trees.
        if shortlist is None or "localized" in shortlist:
            if restart.locality_changes_map(mapped,top,port_budget=local["port_budget"]):
                variants.append(("localized", dict(local,localize=True)))
        if compound_map is not None and cp.sha(compound_map)!=cp.sha(mapped):
            variants.append(("compounds", dict(local,port_budget=120)))
            if shortlist is None or "localized-compounds" in shortlist:
                if restart.locality_changes_map(compound_map,top,port_budget=120):
                    variants.append(("localized-compounds",dict(local,port_budget=120,localize=True)))
    viable = {}
    for label, options in variants:
        if shortlist is not None and label not in shortlist:
            continue
        if label=="original" and compound_map is not None and viable and shortlist is None:
            # On the two processors this is an emergency spacing fallback.
            # Retain the original selected cut, not every failed fallback.
            continue
        fused = label in ("compounds","localized-compounds") or (
            label in ("stacked-rows","port-shelf") and compound_map is not None)
        source = compound_map if fused else mapped
        location = work / name / ("stacked-rows" if label=="port-shelf" else label)
        if fused:
            location = location / cp.sha(source)
        try:
            pins = place_component(source, top, location, progress=event,
                reserve_bytes=reserve, packed_geometry=True, **settings, **options)
            if label=="port-shelf":
                from .port_shelf import recenter
                pins = recenter(pins,name,scratch/(name+"-ports.pickle"),reserve_bytes=reserve)
        except (PlacementError, ClockCapacityError) as error:
            details[label] = {"rejected": str(error)}
            progress("layout-rejected", name=name, layout=label, reason=str(error))
            continue
        part = cp.seal_placement(**pins, cache=scratch / (name + "-" + label),
                                 reuse_geometry=True, period_ticks=period_for(name))
        with ExitStack() as trial:
            trial.callback(part.close)
            timing = part.register_timing()
            problem = component_timing_problem(name, timing)
            if problem:
                details[label] = dict(rejected=problem, static_violation=True)
                progress("layout-rejected", name=name, layout=label, reason=problem)
                continue
            if alternatives is None and name not in _CONTROLLER_GROUPS:
                retained.enter_context(trial.pop_all())
                return part
            footprint = ChunkFootprint()
            part.add_footprint(footprint)
            summary = footprint.report()
            intervals = (timing.get("mailboxes") or {}).get("minimum_period_ticks", {})
            ticks = max(timing.get("minimum_clock_period_ticks") or 0,
                        timing.get("minimum_period_ticks") or 0, *intervals.values())
            details[label] = dict(**summary, circuit_blocks=part.circuit_blocks,
                                  local_ticks=ticks, height=part.bounds.size.y,
                                  mapped_sha256=pins["mapped_sha256"],
                                  static_violation=False, geometry_sha256=pins["expected_sha256"])
            cost = (summary["occupied_horizontal_chunks"], part.circuit_blocks,
                    summary["chunk_width"] * summary["chunk_depth"])
            if alternatives is not None:
                viable[label] = part
                retained.enter_context(trial.pop_all())
                if best is None or (name in _CONTROLLER_GROUPS and label!="local" and cost < best[0]):
                    best = cost, label, part
            elif best is None or cost < best[0]:
                retained.close()
                retained.enter_context(trial.pop_all())
                best = cost, label, part
    if best is None:
        raise PlacementError(f"no routable layout meeting timing for {name}: {details}")
    _, selected, part = best
    if alternatives is not None:
        # Preserve the old policy as the first entry. The same geometry can
        # result from different cut budgets, especially on small circuits.
        retained_parts = {}
        seen = set()
        for key in dict.fromkeys((selected, *viable)):
            digest = details[key]["geometry_sha256"]
            if digest not in seen:
                retained_parts[key] = (viable[key], details[key])
                seen.add(digest)
            else:
                viable[key].close()
        from .optimization import VARIANT_LIMIT
        while len(retained_parts)>VARIANT_LIMIT:
            # Keep the prior controller winner and score remaining placements
            # with the same balance used for the assignment shortlist.
            old = details[selected]
            def cost_ratio(key):
                row = details[key]
                return (row["occupied_horizontal_chunks"]/old["occupied_horizontal_chunks"] +
                        row["chunk_width"]*row["chunk_depth"]/(old["chunk_width"]*old["chunk_depth"]) +
                        2*row["local_ticks"]/max(1,old["local_ticks"]), row["circuit_blocks"],key)
            key = max(retained_parts.keys()-{selected},key=cost_ratio)
            retained_parts.pop(key)[0].close()
        alternatives[name] = retained_parts
    restart._save_json(work / name / "selection.json", dict(selected=selected, candidates=details), reserve)
    progress("selected", name=name, layout=selected, **details[selected])
    return part


def _retry_shorter_routes(choices, moves, *, native_search, qualify):
    """Try compacting a pinned board before giving up on its divider tap.

    An initial route can miss setup while its shorter, clock-matched
    alternative fits. This is only a recovery for a single known placement.
    Keep every component, clock and protected contact fixed and repeat
    the same timing and footprint checks on the resulting wire plan.
    """
    if not native_search or moves or len(choices)!=1:
        return None
    original, = choices
    if original.shell.source.get("height_buses") not in ("parallel-rows","central-rows"):
        return None
    from .clock_profile import restore_compact_routes
    from .hardware.data_runs import fit_data_runs
    from dataclasses import replace
    wired = restore_compact_routes(original,layered=True)
    if wired is original:
        return None
    wired = fit_data_runs(wired)
    source = dict(wired.shell.source)
    source["layout"] += "-"+source["clock_wire_refit"]["selected"].removeprefix("routed-")
    wired = replace(wired,shell=replace(wired.shell,source=source))
    return compare_layouts(wired,previous_count=1,qualify=qualify)


def connect_components(parts, shell_mapped, *, shell_top="shama_soc", origin, minimum_y,
                       gap=GAP, branch_y=SHELL_BRANCH, trunk_y=SHELL_TRUNK, device_geometry=None,
                       native_search=False, layouts=None):
    """Bring each completed partition to the common face and shorten the mapped buses."""
    _strict_shell(shell_mapped, shell_top, parts)
    if layouts is not None and (not layouts or not all(isinstance(k,str) and k for k in layouts)):
        raise ValueError("an explicit route trial needs at least one floorplan")
    row = {}
    right = 0
    for name, part in parts.items():
        box = part.bounds
        if box.min.y != minimum_y or box.max.y > branch_y - SHELL_BRANCH_CLEARANCE:
            raise ValueError(f"{name} is not grounded or enters the shell wiring planes")
        row[name] = part.translated(Vec3(right - box.max.x, 0, -box.max.z))
        right = row[name].bounds.min.x - gap
    provisional = build_physical_netlist(shell_mapped, top=shell_top,
        origin=Vec3(0, minimum_y, 0), minimum_build_y=minimum_y,
        macro_instances={key: MacroInstance(key, part.top, part) for key, part in row.items()})
    from .hardware.receipt_row import receipt_row
    provisional = receipt_row(provisional)
    native_right = max(provisional.manifest()["max_x"],
                       max((p.x for pins in provisional.input_ports.values() for p in pins), default=0))
    fixed = Vec3(right - native_right, minimum_y, 0)
    ordered = plan_shell_placement(row, provisional=provisional, shell_origin=fixed, component_gap=gap)
    # Keep the shell itself adjacent to the external hardware. Placing its
    # west edge at the sum of every child width lengthens every device wire.
    offset = Vec3(origin.x - native_right//2 - ordered.shell_origin.x, 0, origin.z)
    positioned = {name: part.translated(offset) for name, part in ordered.partitions.items()}
    shell_origin = ordered.shell_origin.offset(offset.x, 0, offset.z)
    from .board_bands import initial_clearance, wiring_options
    def connect(group, level, close, *, close_tracks=False, from_east=False, west_front=False,
                column_center=None, clearance=16, column_pitch=3, height_buses=False):
        # Match the gate row to the top of the surrounding stacks with
        # one routing pitch of headroom for the templates and their ties.
        # Keep the ground-level row unchanged for the reference layouts.
        gate_origin = shell_origin
        if close:
            gate_y = max(minimum_y, level - SHELL_BRANCH_CLEARANCE - provisional.track_pitch)
            gate_origin = Vec3(shell_origin.x, gate_y, shell_origin.z)
        return prepare_bounded_logic(shell_mapped, shell_top=shell_top, partitions=group,
            shell_origin=gate_origin, branch_y=level, trunk_y=level+trunk_y-branch_y,
            front_clearance=clearance, compact_routes=True, compact_links=close or device_geometry is not None,
            close_tracks=close_tracks, device_geometry=device_geometry, from_east=from_east,
            west_front=west_front, column_center=column_center, column_pitch=column_pitch, height_buses=height_buses)
    from .fold_placement import fold_components
    from .shell_placement import use_clock_front
    choices, failed = [], []
    def offer(label, group, *, close=False):
        if layouts is not None and label not in layouts:
            return False
        # The shell planes are ceilings. Short stacks can reach a lower
        # pair without reducing the keepout above any circuit.
        level = (max(p.bounds.max.y for p in group.values()) + SHELL_BRANCH_CLEARANCE
                 if close else branch_y)
        try:
            connected = connect(group, level, close)
        except ValueError as error:
            failed.append((label,str(error)[:400]))
            return False
        connected.shell.source["layout"] = label
        choices.append(connected)
        return True
    offer("ordered", positioned)
    limits = dict(shell_origin=shell_origin,native_width=native_right,minimum_y=minimum_y,
                  roof=branch_y-SHELL_BRANCH_CLEARANCE)
    stacked = layer_components(positioned,**limits)
    if stacked is not None:
        offer("stacked",stacked)
    staggered = None
    if any(part.top == "shama_stack_bank" for part in positioned.values()):
        staggered = layer_components(positioned,stagger_banks=True,**limits)
        if staggered is not None:
            if stacked is not None and all(p.bounds==stacked[k].bounds for k,p in staggered.items()):
                staggered = None
            else:
                offer("staggered-banks",staggered)
    # Score only rigid moves. Reconnect the most promising rear row
    # and compare actual routed costs with the single-row alternatives.
    for group in (staggered,stacked,positioned):
        if group is None:
            continue
        inside = use_clock_front(group,shell_origin=shell_origin,native_width=native_right)
        if inside is not None and offer("clock-front",inside):
            break
    for group in (staggered, stacked, positioned):
        if group is None:
            continue
        folded = fold_components(group,provisional=provisional,shell_origin=shell_origin,
                                 native_width=native_right)
        label = "folded-staggered" if group is staggered else "folded"
        if folded is not None and offer(label,folded):
            break
    from .compact_placement import compact_rows
    from .worldio import WorldWriteError
    previous_count = len(choices)
    moves = []
    def trials():
        from .board_bands import controller_bands
        yield from controller_bands(positioned, center=origin, minimum_y=minimum_y,
                                    roof=limits["roof"], layouts=layouts)
        if layouts is not None and all(k.startswith("tight-bus") for k in layouts):
            return
        # Each controller band computes its own live exterior pin list.
        # Only the older row trials need the unabridged connector strip.
        slots = None
        if device_geometry is not None:
            from .hardware.device_columns import device_columns
            slots = device_columns(device_geometry,provisional.input_ports,provisional.output_ports)
        settings = dict(provisional=provisional, shell_origin=shell_origin, minimum_y=minimum_y,
                        roof=limits["roof"], device_slots=slots)
        seeds = []
        for label, group in compact_rows(positioned, **settings):
            if native_search and (not seeds or label.startswith(("tight-counter-", "tight-pin-", "tight-folded"))):
                seeds.append((label, group))
            yield label, group
        if seeds and (layouts is None or any(k.startswith("tight-contour-") for k in layouts)):
            from .interlock_placement import interlock_trials
            yield from interlock_trials(seeds, **settings)

    for label, group in trials():
        if label.startswith(("tight-counter-", "tight-contour-", "tight-bus")):
            # Measure this pose against the previous winner after that
            # winner has had its own data paths and clocks shortened.
            level = max(p.bounds.max.y for p in group.values()) + SHELL_BRANCH_CLEARANCE
            for east in ((False,True) if label.endswith("-paired") else (False,)):
                name = label+"-east" if east else label
                if layouts is not None and name not in layouts:
                    continue
                try:
                    candidate = connect(group, level, True, close_tracks=True, from_east=east,
                                        clearance=initial_clearance(label),**wiring_options(label,origin.x))
                except (ValueError, WorldWriteError) as error:
                    failed.append((name, str(error)[:400]))
                else:
                    candidate.shell.source["layout"] = name
                    moves.append(candidate)
        else:
            offer(label, group, close=True)
    if not choices and moves:
        choices.append(moves.pop())
    if not choices:
        raise PlacementError(f"no connected machine layout passed the shell checks: {failed}")
    from .machine_timing import external_clock_requirements, qualify_interconnect
    # Standalone mapped fixtures have no on-board divider. Production
    # layouts always carry the clock-control island and its actual domains.
    check = (qualify_interconnect if shell_top == "shama_soc" or "u_clock_control" in parts
             else external_clock_requirements)

    def refine(logic):
        if not logic.shell.source["layout"].startswith("tight-") or logic.shell.physical.track_pitch == 3:
            return
        from .compact_placement import tier_order
        for suffix, group in (("close",dict(logic.partitions)), ("tiers",tier_order(logic))):
            if group is None:
                continue
            label = logic.shell.source["layout"]+"-"+suffix
            try:
                candidate = connect(group, logic.shell.wiring.tile.branch_y, True, close_tracks=True)
            except (ValueError, WorldWriteError) as error:
                failed.append((label, str(error)[:400]))
            else:
                candidate.shell.source["layout"] = label
                yield candidate

    try:
        best = compare_layouts(*choices, previous_count=previous_count, qualify=check, cross_rows=True,
                               refine_wiring=refine, moved_layouts=moves, layered=native_search)
    except PlacementError:
        best = _retry_shorter_routes(choices,moves,native_search=native_search,qualify=check)
        if best is None:
            raise
    best.shell.source["layout_candidates"] = [item["layout"] for item in best.shell.source["layout_comparison"]["trials"]]
    best.shell.source["rejected_layouts"] = failed
    return best


def wire_assignment(parts, shell, *, owner, surface, paired, assembly, buffered, profile, base_origin,
                    original_shell, extra_child, extracted, reserve_bytes, progress, layouts=None, clock_seed=None):
    """Connect and time a complete set of audited placements, including input feedback.

    Static design comparisons can restrict the floorplans to be tried.
    They use the same clock selection, retiming and shell checks as a save.
    """
    minimum_build_y = surface+1
    parts = parts.copy()
    progress("connecting", name="shell")
    # The global alignment pass will set the precise horizontal origin
    # using the completed shell's real ports and device contacts.
    if buffered:
        from .input_schedule import bind_panel_clocks, delivery_period
        from .clock_profile import connect_local_clock, restore_compact_routes
        from .hardware.data_runs import fit_data_runs
        from .hardware.input_latch_bank import place_input_latch_bank
        bridge = parts["u_input_capture"].register_timing()["mailboxes"]
        fifo = parts["u_input"].register_timing()["input_fifo"]
        for key in ("u_panel_sample", "u_input_capture", "u_input"):
            parts[key] = parts.pop(key)

        def initial(candidate):
            progress("clock-candidate",name="shell",core_bit=candidate.core_bit,capture_bit=candidate.capture_bit)
            parts["u_panel_pulse"] = place_input_latch_bank(period_ticks=candidate.capture,
                surface_y=surface,maximum_y=PARTITION_ROOF)
            path = assembly / f"input-{candidate.capture_bit}-core-{candidate.core_bit}.json"
            bind_panel_clocks(shell, path, candidate)
            result = connect_components(parts,path,origin=base_origin,minimum_y=minimum_build_y,
                                        device_geometry=paired, native_search=profile != "reference",
                                        **({"layouts": layouts} if layouts else {}))
            if result.shell.wiring.panel_schedule != candidate:
                raise ValueError("initial routing did not retain the selected local clocks")
            result = fit_data_runs(result)
            return (result, delivery_period(result),
                    result.shell.wiring.panel_report["feedback_minimum_ticks"])

        from .hardware.shell_columns import repeat_geometry
        cache = []
        with repeat_geometry(cache):
            schedule, connected, minimum, bound, local_plan = connect_local_clock(
                bridge, fifo, parts, initial, **({"seed":clock_seed} if clock_seed is not None else {}))
        connected.shell.source["local_clock_plan"] = local_plan
        connected.shell.source["input_schedule"] = dict(schedule.report(),
            delivery_minimum_ticks=minimum, feedback_minimum_ticks=bound, raw_controls=26,
            directed_clock_sinks=1)
        restart._save_json(assembly / "input-timing.json",
                           connected.shell.source["input_schedule"], reserve_bytes)

        def retap(candidate):
            # Keep all physical child placements and their exact
            # order. Refit only the shell and exterior connections.
            if candidate.capture_bit != schedule.capture_bit or candidate.core_bit == schedule.core_bit:
                raise ValueError("unexpected clock retap request")
            progress("retiming", name="shell", core_bit=candidate.core_bit)
            path = assembly / f"input-{candidate.capture_bit}-core-{candidate.core_bit}.json"
            bind_panel_clocks(shell, path, candidate)
            frame = connected.shell.physical
            source = connected.shell.source
            with repeat_geometry(cache):
                trial = prepare_bounded_logic(path, shell_top="shama_soc", partitions=dict(connected.partitions),
                    shell_origin=frame.origin, branch_y=frame.routing_branch_y, trunk_y=frame.routing_trunk_y,
                    front_clearance=source["front_clearance_blocks"], compact_routes=True,
                    compact_links=source["raised_device_ports"], close_tracks=frame.track_pitch==3,
                    device_geometry=paired, from_east=source.get("east_sweep",False),
                    west_front=source.get("west_front",False), column_center=source.get("column_center"),
                    column_pitch=source.get("column_pitch",3),height_buses=source.get("height_buses",False))
            trial = restore_compact_routes(trial,layered=profile!="reference")
            trial = fit_data_runs(trial)
            minimum = delivery_period(trial)
            bound = trial.shell.wiring.panel_report["feedback_minimum_ticks"]
            if (trial.shell.wiring.panel_schedule != candidate or minimum>candidate.queue
                    or bound>candidate.capture):
                raise ValueError("new profile leaves insufficient mailbox time")
            trial.shell.source.update(layout=source["layout"], local_clock_plan=local_plan,
                input_schedule=dict(candidate.report(), delivery_minimum_ticks=minimum,
                    feedback_minimum_ticks=bound, raw_controls=26, directed_clock_sinks=1))
            if extracted is not None:
                trial.shell.source["shell_partition"] = extracted
            return trial

        owner.retap = retap
    else:
        connected = connect_components(parts, shell, origin=base_origin, minimum_y=minimum_build_y,
                                       device_geometry=paired, native_search=profile != "reference",
                                        **({"layouts": layouts} if layouts else {}))
    if extracted is not None:
        cp.verify_files({str(original_shell): extracted["source_sha256"],
                         str(shell): extracted["shell_sha256"],
                         str(extra_child): extracted["child_sha256"]})
        connected.shell.source["shell_partition"] = extracted
    return connected


def _report(stage, *, name, **fields):
    detail = ""
    if stage == "checkpoint":
        detail = f" {fields['saved']}/{fields['total']} groups saved"
    elif stage == "clock-candidate":
        detail = f" capture tap {fields['capture_bit']}, core tap {fields['core_bit']}"
    elif stage == "gate-folds":
        detail = f" {fields['cells_before']:,} to {fields['cells_after']:,} gates and registers"
    elif stage == "plan":
        detail = f" {fields['summary']['native_cells']:,} cells"
    elif stage == "placed":
        detail = f" {fields['width']} x {fields['height']} x {fields['depth']} blocks"
    elif stage == "selected":
        detail = f" {fields['layout']} with {fields['occupied_horizontal_chunks']:,} occupied chunks"
    elif stage == "layout-rejected":
        detail = f" {fields['layout']} ({fields['reason'][:240]})"
    elif stage == "restored":
        return
    print(f"[{name}] {stage}{detail}", flush=True)


@contextmanager
def machine_factory(directory, *, reserve_bytes=8 << 30, progress=_report, device_geometry=None,
                    profile="reference", storage_geometry=None):
    """Share the checkpoint lock across architectures, never their live indexes."""
    from .optimization import profile_for

    profile_for({"profile": profile})
    directory = Path(directory).resolve()
    with restart._writer_lock(directory), ExitStack() as stack:
        def open_policy(mode, *, register_source=None):
            return stack.enter_context(_factory(directory, reserve_bytes, progress, device_geometry,
                                                mode, storage_geometry, register_source=register_source))
        active = open_policy(profile)
        if profile != "reference" and system.PRIVATE_BANKS.keys() <= dict(system.PARTITION_SPECS).keys():
            active.original_schedule = open_policy("reference")
            active.register_layout = open_policy(profile, register_source=active)
            if profile == "balanced":
                from .board_recipe import reproduce
                active.reproduce = lambda config, build: reproduce(
                    config, directory, reserve_bytes, progress, stack, build)
        yield active


@contextmanager
def _factory(directory, reserve_bytes, progress, device_geometry, profile, storage_geometry, *,
             register_source=None):
    """All mappings of a specific CPU/GPU schedule share its context."""
    from .optimization import beam

    with ExitStack() as stack:
        restart._check_space(directory, reserve_bytes)
        scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=directory, prefix=".indexes-")))

        def prepare(*, root, build, base_origin, yosys, minimum_build_y, logic_backend, bounded_options):
            if logic_backend != "bounded":
                raise ValueError("component checkpoints require the bounded logic backend")
            settings = dict(bounded_options or {})
            if settings:
                raise ValueError("the compact machine has its own measured layout policy")
            artifacts, shell = map_machine(root, directory, yosys, reserve_bytes=reserve_bytes,
                                           progress=progress, balanced=profile != "reference",
                                           **({"register_bank": True} if register_source is not None else {}))
            surface = minimum_build_y - 1
            source_pins = {Path(path).relative_to(cp.PACKAGE).as_posix(): value
                           for path, value in cp.BOOT_SOURCES.items()}
            policy = _digest(dict(source=source_pins, surface=surface, roof=PARTITION_ROOF))
            base = directory / "components" / policy
            # The shell is always pinned to the entire set of maps. Child
            # placement is keyed by the exact mapped bytes, independent of
            # changes in a sibling. A hit still undergoes a fresh full audit.
            work = base / "systems" / shell.parent.name
            from .shell_partition import partition_shell
            original_shell = shell
            extra_shell = work / "shell" / "mapped.json"
            extra_child = work / "shell" / "logic.json"
            buffered = any(name == "u_input_capture" for name, _, _ in artifacts)
            names = [a[0] for a in artifacts]
            if buffered:
                names.append("u_panel_pulse")
            extracted = partition_shell(original_shell, "shama_soc", names,
                                        extra_shell, extra_child)
            if extracted is not None:
                shell = extra_shell
                artifacts.append((extracted["instance"], extracted["top"], extra_child))
                restart._save_json(work / "shell" / "connections.json", extracted, reserve_bytes)
            alternatives = None if profile == "reference" else {}
            # An offline comparison is a search hint, never a verification
            # result. Rebuild the reference and the winning assignment from
            # their pinned maps, then reconnect and re-time them both.
            identity = _digest(dict(origin=vars(base_origin), geometry=repr(device_geometry),
                                    storage=repr(storage_geometry), surface=surface, policy=policy, maps=original_shell.parent.name))
            hint_path = work / "shell" / ("shortlist-" + identity + ".json")
            hint = None
            if profile == "balanced" and hint_path.is_file():
                record = json.loads(hint_path.read_bytes())
                if record.get("identity") != identity or record.get("digest") != _digest(record.get("items")):
                    raise ValueError("layout shortlist does not match its source or options")
                hint = record["items"]
            def save_hint(report):
                if not report["reference_qualified"] or hint is not None:
                    return
                items = [report["reference"], report["trials"][report["selected"]]["choices"]]
                restart._save_json(hint_path, dict(identity=identity, digest=_digest(items), items=items),
                                   reserve_bytes)
            prepare.save_hint = save_hint
            parts = {}
            for name, top, mapped in artifacts:
                progress("placing", name=name)
                digest = cp.sha(mapped) if mapped is not None else None
                component_work = base / "circuits" / digest if mapped is not None else work
                # Only identical immutable maps may share indexes. The new
                # register harness always gets independent shell wiring,
                # capture/clock qualification and assignment hints.
                key = name, top, digest, policy
                if register_source is not None and key in register_source.shared_parts:
                    part, labels = register_source.shared_parts[key]
                    if hint is None or all(row.get(name) in labels for row in hint):
                        parts[name] = part
                        alternatives[name] = dict(labels)
                        progress("placed-reuse", name=name, source=digest)
                        continue
                part = _place_one(name, top, mapped, component_work, scratch, stack, surface=surface,
                                  roof=PARTITION_ROOF, reserve=reserve_bytes, progress=progress,
                                  compound_map=(mapped.with_suffix(".compounds.json")
                                      if alternatives is not None and top in _PROCESSOR_MAPS and
                                      system.PRIVATE_BANKS.keys() <= dict(system.PARTITION_SPECS).keys() else None),
                                  alternatives=alternatives, shortlist=None if hint is None else
                                  {row[name] for row in hint if name in row})
                size = part.bounds.size
                progress("placed", name=name, width=size.x, height=size.y, depth=size.z)
                parts[name] = part
                if alternatives and name in alternatives:
                    prepare.shared_parts[key] = (part, alternatives[name])
            prepare.candidates.clear()
            prepare.reference.clear()
            prepare.alternates.clear()
            for name, variants in (alternatives or {}).items():
                prepare.candidates[name] = {key: meta for key, (_, meta) in variants.items()}
                prepare.reference[name] = next(iter(variants))
            fixed_parts = parts

            def finish(labels, owner, storage=storage_geometry):
                # The logic and the retap closure must belong to the same
                # assembly. In particular the FIFO schedule cannot be reused
                # from a different input layout.
                parts = fixed_parts.copy()
                for name, key in labels.items():
                    parts[name] = alternatives[name][key][0]
                paired = storage if device_geometry is not None and storage is not None else device_geometry
                if storage is not None and storage.memory_staggered:
                    from .hardware.stack_bank import place_stack_bank
                    for group in system.PRIVATE_BANKS.values():
                        for bank in group:
                            if bank in parts:
                                parts[bank] = place_stack_bank(surface_y=surface, maximum_y=PARTITION_ROOF,
                                    staggered=True, decoder_branches=storage.memory_decoder_branches)
                assembly = work / "shell"
                if labels != prepare.reference or storage != storage_geometry:
                    assembly = assembly / _digest([labels, repr(storage)])
                    assembly.mkdir(parents=True, exist_ok=True)
                return wire_assignment(parts, shell, owner=owner, surface=surface, paired=paired,
                    assembly=assembly, buffered=buffered, profile=profile, base_origin=base_origin,
                    original_shell=original_shell, extra_child=extra_child, extracted=extracted,
                    reserve_bytes=reserve_bytes, progress=progress)

            def make_factory(labels, geometry=storage_geometry):
                def build(**_):
                    return finish(labels, build, geometry)
                return build

            if all(bank in parts for group in system.PRIVATE_BANKS.values() for bank in group):
                prepare.with_storage = make_factory
            if hint is not None:
                if (len(hint)!=2 or hint[0] != prepare.reference or hint[1].keys() != prepare.reference.keys()
                        or any(v not in prepare.candidates[k] for k,v in hint[1].items())):
                    raise ValueError("stale layout shortlist, rerun with --profile compare")
                assignments = [] if hint[0] == hint[1] else [hint[1]]
            else:
                assignments = [dict(keys) for keys in beam(prepare.candidates)[1:]]
            for labels in assignments:
                prepare.alternates.append((labels, make_factory(labels)))
            return finish(prepare.reference, prepare)

        prepare.shared_parts = {}
        prepare.candidates = {}
        prepare.reference = {}
        prepare.alternates = []
        prepare.profile = profile
        yield prepare
