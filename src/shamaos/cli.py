from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from .assembler import assemble_file, write_binary, write_listing
from .generator import build_plan, create_runtime_fixture_world, generation_preflight, load_config, manifest, validate_manifest_capacity, write_available_placements, write_manifest
from .os_image import build_default_os_image
from .machine_spec import FLASH_BYTES
from .software_resources import software_resource_usage
from .synthesis import build_physical_netlist, synthesize_json
from .model import Vec3
from .worldio import NativeWorldWriter, WorldWriteError, validate_native_world, resolve_world_surface


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="shamaos")
    sub = p.add_subparsers(dest="command", required=True)

    asm = sub.add_parser("asm", help="assemble Shama Assembly")
    asm.add_argument("source")
    asm.add_argument("-o", "--output", required=True)
    asm.add_argument("--listing")

    plan = sub.add_parser("plan", help="create deterministic machine layout manifest")
    plan.add_argument("--config", default="configs/default.toml")
    plan.add_argument("--profile", choices=("reference","balanced"),
                      help="show the regular or optimized candidate geometry")
    plan.add_argument("--manifest", default="build/plan.json")
    plan.add_argument("--chunks", action="store_true",
                      help="show fixed device spans and matching whole-PC estimates without building a save")

    fs = sub.add_parser("flash-image", help="build preloaded ShamaOS flash image")
    fs.add_argument("-o", "--output", default="build/shamaos-flash.img")
    fs.add_argument("--bytes", type=int, default=FLASH_BYTES)

    usage = sub.add_parser("software-usage", help="report assembled app RAM/fast-memory and shared VRAM/flash occupancy")
    usage.add_argument("--report", default="build/software-usage.json")

    synth = sub.add_parser("synth-redstone", help="synthesize SystemVerilog into physical redstone cells/routes")
    synth.add_argument("--top", required=True)
    synth.add_argument("--rtl", action="append", required=True, help="RTL file; repeat for multiple files")
    synth.add_argument("--json", default="build/redstone-netlist.json")
    synth.add_argument("--manifest", default="build/redstone-physical.json")
    synth.add_argument("--origin-x", type=int, default=0)
    synth.add_argument("--origin-y", type=int, default=64)
    synth.add_argument("--origin-z", type=int, default=0)

    gen = sub.add_parser("generate", help="create a Java 1.20.4 world from the full physical generators")
    gen.add_argument("--world", required=True)
    gen.add_argument("--config", default="configs/default.toml")
    gen.add_argument("--manifest", default="build/generated-manifest.json")
    gen.add_argument("--logic-backend", choices=("flat", "bounded"),
                     help="explicit physical logic backend; bounded remains experimental and requires all normal validation gates")
    gen.add_argument("--checkpoint-dir", help="resume the compact bounded computer from a trusted local directory")
    from .optimization import PROFILES
    gen.add_argument("--profile", choices=PROFILES,
                     help="physical layout policy; compare runs the full routing search without writing a save")
    gen.add_argument("--yosys", help="path to the Yosys 0.33 executable for the clock-control layout")
    gen.add_argument("--build-dir", help="directory for wiring reports, geometry checks and default checkpoints")
    stop = gen.add_mutually_exclusive_group()
    stop.add_argument("--check-only", action="store_true",
                      help="check compact build inputs without synthesis, placement or world creation")
    stop.add_argument("--route-only", action="store_true",
                      help="place and time the complete compact circuit without creating a Minecraft save")

    create = sub.add_parser("create-world", help="create a Java 1.20.4 grass superflat world with protected ground")
    create.add_argument("--world", required=True)
    create.add_argument("--name", default="ShamaOS Redstone PC")
    create.add_argument("--config", default="configs/default.toml")

    validate = sub.add_parser("validate-world", help="read saved Anvil chunks and verify every generated block state")
    validate.add_argument("--world", required=True)

    loading = sub.add_parser("world-loading", help="verify a saved world and write exact load/stop/unload chunk functions")
    loading.add_argument("--world", required=True)

    fixture = sub.add_parser("fixture-world", help="create and verify a small playable redstone fixture (not the full computer)")
    fixture.add_argument("--world", required=True)
    fixture.add_argument("--runtime-runner", default=os.environ.get("SHAMA_MCHPRS_RUNNER"), help="optional compiled MCHPRS runner to exercise the saved blocks")

    stacked = sub.add_parser("stacked-fixture-world", help="save and verify an above-ground stacked memory fixture")
    stacked.add_argument("--world", required=True)
    stacked.add_argument("--surface-y", type=int, default=-61)
    stacked.add_argument("--runtime-runner", default=os.environ.get("SHAMA_MCHPRS_RUNNER"))

    preflight = sub.add_parser("generation-preflight", help="measure storage geometry and report full-capacity resource/loading limits")
    preflight.add_argument("--config", default="configs/default.toml")
    preflight.add_argument("--world", help="destination whose available disk space should be checked")
    preflight.add_argument("--benchmark", help="optional JSON from a measured default-bank export")
    preflight.add_argument("--report", default="build/generation-preflight.json")

    capacity = sub.add_parser("validate-manifest", help="check manifest capacity against the literal full-machine specification")
    capacity.add_argument("--manifest", required=True)

    return p


def _use_compact_geometry(config):
    settings = config.setdefault("generator", {})
    defaults = config.get("generate", {})
    if (settings.get("logic_backend", defaults.get("logic_backend")) == "bounded"
            and (settings.get("checkpoint_dir") or defaults.get("checkpoint_dir"))
            and not settings.get("bounded_logic")):
        settings["compact_regular_layout"] = True
        settings.setdefault("memory_across", True)


def _planning_geometry(config, profile=None):
    """Project one identified candidate. The writer still compares real routes."""
    from .generator import geometry_from_config
    from .optimization import profile_for
    from .layout import shared_end_stacks
    _use_compact_geometry(config)
    settings = config["generator"]
    mode = profile or settings.get("profile",config.get("generate",{}).get("profile","reference"))
    profile_for({"profile":mode})
    memory = config["memory"]
    if (mode!="reference" and settings.get("compact_regular_layout") and settings.get("memory_across")
            and not memory.keys() & {"staggered","decoder_branches","bit_pitch","bank_bit_pitch"}
            and shared_end_stacks(geometry_from_config(config))):
        memory.update(staggered=True,decoder_branches=1)
    return mode


def _planned_board(config, profile):
    """Use the winning device positions when the default build can replay them."""
    original = dict(config["memory"])
    mode = _planning_geometry(config,profile)
    settings = config["generator"]
    if mode=="balanced" and settings.get("compact_regular_layout"):
        from .board_recipe import load_choice
        from .system_build import _repo_root
        backend = settings.get("logic_backend",config.get("generate",{}).get("logic_backend"))
        preview = dict(config,generator=dict(settings,profile=mode,logic_backend=backend),memory=original)
        choice = load_choice(preview,_repo_root())
        if choice:
            config["memory"].update(choice[1])
    return mode


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    if args.command == "asm":
        result = assemble_file(args.source)
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        write_binary(result, args.output)
        if args.listing:
            write_listing(result, args.listing)
        return 0

    if args.command == "plan":
        config = load_config(args.config)
        mode = _planned_board(config,args.profile)
        plan = build_plan(config)
        summary = manifest(config, plan)
        if config.get("generator", {}).get("compact_regular_layout"):
            summary["planning_profile"] = dict(profile=mode,
                staggered=config["memory"].get("staggered",False),
                decoder_branches=config["memory"].get("decoder_branches",1),
                selection="planning candidate only, final selection requires routed comparisons")
            from .system_build import PARTITION_SPECS, PRIVATE_BANKS, INPUT_HELPERS
            summary["pending_logic"] = [name for name, _ in PARTITION_SPECS]
            summary["pending_internal_hardware"] = [
                *(name for group in PRIVATE_BANKS.values() for name in group),
                *(name for name, _ in INPUT_HELPERS), "u_panel_pulse"]
            summary["logic_bounds_scope"] = "Exact component boxes are added during generation."
        if args.chunks:
            from .generator import geometry_from_config
            from .system_compaction import device_footprint
            report = device_footprint(geometry_from_config(config))
            summary["fixed_footprint"] = report
            print(f"{'Device':<16} {'X':>7} {'Z':>7} {'Occupied chunks':>17}")
            for name, item in (*report["components"].items(), ("Device union",report["devices"])):
                print(f"{name:<16} {item['chunk_width']:>7,} {item['chunk_depth']:>7,} "
                      f"{item['occupied_horizontal_chunks']:>17,}")
            print(report["scope"])
            if config.get("generator",{}).get("compact_regular_layout"):
                from .size_floor import current_estimate, minimum_machine_size
                from .board_recipe import measured_board
                measured_layout = measured_board(geometry_from_config(config), mode)
                floor = minimum_machine_size(report["devices"],compact_clock=mode!="reference",
                         narrow_clock=bool(measured_layout and measured_layout.get("narrow_clock")),
                         tall_clock=bool(measured_layout and measured_layout.get("tall_clock")),
                         interleaved="outlets" in config["memory"])
                summary["machine_lower_bound"] = floor
                if not measured_layout:
                    print(f"This planning candidate needs at least {floor['minimum_chunk_width']:,} × "
                          f"{floor['minimum_chunk_depth']:,} enclosing chunks and "
                          f"{floor['minimum_occupied_chunks']:,} occupied chunks.")
                    print(floor["scope"])
                forecast = current_estimate(geometry_from_config(config),profile=mode)
                if forecast:
                    summary["planning_estimate"] = forecast
                if measured_layout:
                    summary["connected_measurement"] = measured_layout
                    summary["logic_bounds_scope"] = "Measured placements in connected_measurement. No world generated."
                    for key in ("pending_logic","pending_internal_hardware"):
                        summary[key] = [n for n in summary[key] if n not in measured_layout["layers"]]
                    print("\nConnected circuit measurements in horizontal chunks. Shared columns count once.")
                    print(f"{'Module or route':<29} {'X':>7} {'Z':>7} {'Occupied':>12} {'Empty':>12}")
                    rows = [(r["name"],r) for r in measured_layout["layers"].values()]
                    for name,row in [*rows,("Whole PC",measured_layout["board"])]:
                        print(f"{name:<29} {row['x']:>7,} {row['z']:>7,} {row['occupied']:>12,} {row['empty']:>12,}")
                    clock = measured_layout["clock"]
                    print(f"Normal {clock['normal_period_ticks']:,}, Turbo {clock['turbo_period_ticks']:,} "
                          "redstone ticks per cycle. Static timing only. No native runtime measurement.")
                elif forecast:
                    print("\nEstimated horizontal chunks. Components and wiring overlap.")
                    print(f"{'Module or route':<26} {'X':>7} {'Z':>7} {'Occupied':>12}")
                    for key,row in forecast["components"].items():
                        name = key.removeprefix("u_").replace("_"," ")
                        name = {"cpu":"CPU + SHA","gpu":"GPU","vram":"VRAM controller",
                                "cache":"Cache controller","ram":"RAM controller",
                                "flash":"Flash controller","internal routes":"Between modules",
                                "external routes":"To devices","whole pc":"Whole PC"}.get(name,name)
                        print(f"{name:<26} {row['x']:>7,} {row['z']:>7,} {row['occupied']:>12,}")
                    if measured := forecast.get("with_routed_controllers"):
                        print("\nAlternate estimate using four isolated, routed memory controllers.")
                        for k,row in measured["controller_shapes"].items():
                            name = k.upper() if k in ("ram","vram") else k.title()
                            print(f"{name+' controller':<26} {row['x']:>7,} {row['z']:>7,} {row['occupied']:>12,}")
                        for name,row in (("Between modules",measured["inter_module"]),
                                         ("Whole PC",measured["whole_pc"])):
                            print(f"{name:<26} {row['x']:>7,} {row['z']:>7,} {row['occupied']:>12,}")
                    print("Planning estimates only. Final placement, timing and world size are unverified.")
                else:
                    print("No saved estimate matches this checkout and geometry.")
        write_manifest(args.manifest, summary)
        return 0

    if args.command == "flash-image":
        image = build_default_os_image(args.bytes)
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image.image)
        print(f"wrote {len(image.image)} bytes with {len(image.files)} preloaded files")
        return 0

    if args.command == "software-usage":
        report = software_resource_usage()
        write_manifest(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    if args.command == "synth-redstone":
        netlist_path = synthesize_json(args.rtl, top=args.top, output_json=args.json)
        physical = build_physical_netlist(
            netlist_path,
            top=args.top,
            origin=Vec3(args.origin_x, args.origin_y, args.origin_z),
        )
        write_manifest(args.manifest, physical.manifest())
        print(
            f"synthesized {physical.manifest()['cell_count']} cells, "
            f"{physical.manifest()['net_count']} routed nets on "
            f"{physical.manifest()['routing_tracks']} tracks"
        )
        return 0

    if args.command == "generate":
        config = resolve_world_surface(load_config(args.config), args.world)
        settings = config.setdefault("generator", {})
        # Only a command-line request can suppress the requested save.
        settings.pop("route_only", None)
        defaults = config.get("generate", {})
        backend = args.logic_backend or ("bounded" if args.checkpoint_dir else
            settings.get("logic_backend", defaults.get("logic_backend", "flat")))
        if args.checkpoint_dir is not None and backend != "bounded":
            raise ValueError("--checkpoint-dir requires the bounded backend")
        settings["logic_backend"] = backend
        if args.build_dir:
            settings["build_dir"] = args.build_dir
        if backend == "bounded":
            default_cache = str(Path(args.build_dir) / "checkpoints") if args.build_dir else defaults.get("checkpoint_dir")
            directory = args.checkpoint_dir or settings.get("checkpoint_dir") or default_cache
            if settings.get("bounded_logic") and not args.checkpoint_dir and not settings.get("checkpoint_dir"):
                directory = None
            if directory:
                settings["checkpoint_dir"] = directory
                settings["compact_regular_layout"] = True
                settings.setdefault("memory_across", True)
                settings["validate_after_write"] = True
        else:
            settings.pop("checkpoint_dir", None)
        if args.yosys:
            settings["yosys"] = args.yosys
        from .optimization import profile_for
        preferred = defaults.get("profile","reference") if "checkpoint_dir" in settings else "reference"
        settings["profile"] = args.profile or settings.get("profile", preferred)
        profile = profile_for(settings)
        if profile != "reference" and "checkpoint_dir" not in settings:
            raise ValueError("layout profiles require the compact generator with a checkpoint directory")
        if args.route_only or (profile == "compare" and not args.check_only):
            if "checkpoint_dir" not in settings:
                raise ValueError("--route-only requires the compact generator with a checkpoint directory")
            destination = Path(args.world).resolve()
            output = Path(args.manifest).resolve()
            if output == destination or destination in output.parents:
                raise ValueError("keep the routing manifest outside the world destination")
            settings["route_only"] = True
        if args.check_only:
            if "checkpoint_dir" not in settings:
                raise ValueError("--check-only requires the compact generator with a checkpoint directory")
            from .machine_build import check_inputs
            report = check_inputs(config, args.world)
            shortfall = max(0, report["checkpoint_reserve_bytes"] - report["cache_free_bytes"])
            report["checkpoint_reserve_met"] = not shortfall
            report["checkpoint_shortfall_bytes"] = shortfall
            if shortfall:
                report["checkpoint_advice"] = (
                    "The checkpoint drive is below the disk reserve. Choose a larger drive with "
                    "--build-dir or --checkpoint-dir before generating the machine.")
            print(json.dumps(report, indent=2))
            return int(bool(shortfall))
        plan = build_plan(config)
        result = write_available_placements(args.world, config, plan)
        m = manifest(config, plan)
        if settings.get("route_only"):
            m.update(physical_generation_status="routed-static-checks-only",
                     system_build=result.system_metadata, written_placements=0, world_written=False,
                     stage_counts={}, world_validation=result.world_validation,
                     runtime_validation={"status": "not-run"})
            write_manifest(args.manifest, m)
            print("Routing complete. No save written. Disk readback and runtime validation remain outstanding.")
            return 0
        m["physical_generation_status"] = (
            "generated-topology-readback-verified"
            if result.world_validation.get("status") == "passed"
            else "generated-topology-readback-not-run"
        )
        m["written_placements"] = result.written_blocks
        m["system_build"] = result.system_metadata
        m["stage_counts"] = result.stage_counts
        m["world_validation"] = result.world_validation
        m["runtime_validation"] = {"status": "not-run"}
        write_manifest(args.manifest, m)
        print(
            f"wrote {result.written_blocks} placements; "
            f"disk readback: {result.world_validation.get('status', 'not-run')}; "
            "full-machine runtime validation remains outstanding"
        )
        return 0

    if args.command == "create-world":
        config = resolve_world_surface(load_config(args.config), args.world)
        world = config["world"]
        spawn = Vec3(world["origin_x"] - 16, world["surface_y"] + 2, world["origin_z"] - 16)
        with NativeWorldWriter(args.world, name=args.name, spawn=spawn, surface_y=world["surface_y"]) as writer:
            report = writer.validate()
        print(f"created Java 1.20.4 grass superflat world at {args.world}; "
              f"grass Y={world['surface_y']}, minimum build Y={world['surface_y'] + 1}; "
              f"verified {report['assigned_blocks']} spawn-platform blocks above intact ground")
        return 0

    if args.command == "validate-world":
        print(json.dumps(validate_native_world(args.world), indent=2, sort_keys=True))
        return 0

    if args.command == "world-loading":
        from .world_loading import prepare_world_loading
        report = prepare_world_loading(Path(args.world))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    if args.command == "fixture-world":
        report = create_runtime_fixture_world(args.world)
        if args.runtime_runner:
            case_path = Path(args.world) / "shamaos" / "runtime_case.json"
            result = subprocess.run([args.runtime_runner], input=case_path.read_text(encoding="utf-8"), text=True, capture_output=True, timeout=120)
            if result.returncode:
                raise WorldWriteError(f"saved-world MCHPRS fixture failed: {result.stdout}{result.stderr}")
            runtime = json.loads(result.stdout)
            if runtime.get("status") != "passed":
                raise WorldWriteError("saved-world MCHPRS fixture did not report success")
            report["runtime_validation"] = runtime
            write_manifest(Path(args.world) / "shamaos" / "fixture.json", report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    if args.command == "generation-preflight":
        config = load_config(args.config)
        _use_compact_geometry(config)
        report = generation_preflight(config, world_path=args.world, benchmark_path=args.benchmark)
        write_manifest(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["capacity_contract"]["status"] == "passed" and report["storage_minimum_fits_available_disk"] else 1

    if args.command == "stacked-fixture-world":
        from .memory_fixture import create_stacked_runtime_fixture_world
        report = create_stacked_runtime_fixture_world(
            args.world, surface_y=args.surface_y, runtime_runner=args.runtime_runner,
        )
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    if args.command == "validate-manifest":
        report = validate_manifest_capacity(json.loads(Path(args.manifest).read_text(encoding="utf-8")))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "passed" else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
