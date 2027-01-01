from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import re
from typing import Iterator

from .hardware.clock import PROFILE_42, PROFILE_56, PROFILE_58, RAW_PERIOD, clock_ports, iter_clock, system_clock_origin
from .hardware.controls import control_ports
from .hardware.debug import debug_ports,iter_debug_panel
from .hardware.display import LampPanelSpec, panel_ports
from .hardware.external_router import ExternalNet, iter_external_router
from .hardware.interfaces import RoutingInterfaces, system_routing_interfaces as _full_device_interfaces
from .hardware.memory import MemoryFabricSpec
from .hardware.memory_backbone import fabric_tile_ports, iter_memory_backbone
from .layout import MachineGeometry, debug_origin, default_origins, memory_specs, vram_spec
from .model import BlockState, Placement, Vec3
from .synthesis import (
    MacroInstance,
    PhysicalNetlist,
    build_physical_netlist,
    synthesize_json,
)


# Explicit reference list for the pre-firmware regression benches. Neither
# production backend uses its service, GUI, filesystem or assembler circuits.
REFERENCE_SOC_RTL_FILES = (
    "rtl/sha256_compress.sv",
    "rtl/sha256_fixed64.sv",
    "rtl/bitcoin_dsha256.sv",
    "rtl/shama_cpu.sv",
    "rtl/shama_font5x7.sv",
    "rtl/shama_gpu.sv",
    "rtl/shama_display_bridge.sv",
    "rtl/shama_input.sv",
    "rtl/shama_onehot_ring.sv",
    "rtl/shama_ring_memctl.sv",
    "rtl/shama_memory_adapter.sv",
    "rtl/shama_services.sv",
    "rtl/shama_kernel_accel.sv",
    "rtl/shama_fs_accel.sv",
    "rtl/shama_asm_accel.sv",
    "rtl/shama_startup_control.sv",
    "rtl/shama_raw_counter.sv",
    "rtl/shama_counter_release.sv",
    "rtl/shama_clock_control.sv",
    "rtl/shama_soc.sv",
)

RETIRED_OS_MODULES = frozenset({
    "shama_services", "shama_kernel_accel", "shama_fs_accel", "shama_asm_accel",
})
# The CPU loads both message lengths into the same sha256_window.
_REFERENCE_ONLY = RETIRED_OS_MODULES | {
    "shama_onehot_ring", "shama_ring_memctl", "sha256_fixed64", "bitcoin_dsha256",
}
SOC_RTL_FILES = tuple(path for path in REFERENCE_SOC_RTL_FILES if Path(path).stem not in _REFERENCE_ONLY)


# Each direct child of shama_soc is synthesized independently. The top shell is
# then synthesized with these modules black-boxed and physically connected to
# the real partition port terminals. This is exactly the same logic hierarchy
# as the integrated RTL; it simply avoids one gigantic flatten/ABC problem.
PARTITION_SPECS: tuple[tuple[str, str], ...] = (
    ("u_cpu", "shama_cpu"),
    ("u_input", "shama_input"),
    ("u_gpu", "shama_gpu"),
    ("u_display_bridge", "shama_display_bridge"),
    ("u_vram", "shama_vram_adapter"),
    ("u_cache", "shama_cache_adapter"),
    ("u_ram", "shama_ram_adapter"),
    ("u_flash", "shama_flash_adapter"),
    ("u_clock_control", "shama_clock_control"),
)

CLOCK_CONTROL_CHILDREN = (
    ("u_raw_counter", "shama_raw_counter"),
    ("u_counter_release", "shama_counter_release"),
    ("u_startup", "shama_startup_control"),
    ("u_step", "shama_step_control"),
)

# Isolated reference maps retain their original logic synthesis policy.
# Neither accelerator is a partition of the flash computer.
AIG_PARTITION_MODULES = frozenset({
    "shama_fs_accel",
    "shama_asm_accel",
})


def partition_rtl_files(root: Path, module_type: str):
    if module_type == "shama_clock_control":
        return [root / "rtl/shama_clock_control.sv", *(
            source for _, child in CLOCK_CONTROL_CHILDREN
            for source in partition_rtl_files(root, child))]
    if module_type == "shama_cache_adapter":
        return [root / "rtl/shama_memory_adapter.sv"]
    if module_type in ("shama_startup_control", "shama_raw_counter", "shama_counter_release"):
        return [root / f"rtl/{module_type}.sv"]
    if module_type == "shama_step_control":
        return [root / "rtl/shama_soc.sv"]
    return [root / name for name in SOC_RTL_FILES]


def partition_mapping_mode(module_type: str) -> str:
    return "aig" if module_type in AIG_PARTITION_MODULES else "abc"


def clock_control_artifacts(mapped: Path) -> dict[str, Path]:
    mapped = Path(mapped)
    return {name: mapped.with_name(f"{mapped.stem}-{name}.json")
            for name, _ in CLOCK_CONTROL_CHILDREN}


STACK_INSTANCES = ("u_call_stack", "u_data_stack")
PRIVATE_BANKS = {
    "u_cpu": STACK_INSTANCES,
    "u_gpu": tuple(f"u_gpu_queue_{i}" for i in range(4)),
}
INPUT_HELPERS = (("u_panel_sample", "shama_panel_sample"), ("u_input_capture", "shama_input_capture"))
MEMORY_ADAPTERS = {f"u_{key}": f"shama_{key}_adapter" for key in ("cache", "ram", "vram", "flash")}
# All four physical apertures are powers of two. The compact bus sends
# local word numbers only after the full byte address has been checked.
WORD_LINK_WIDTHS = {"u_cache": 11, "u_ram": 15, "u_vram": 13, "u_flash": 16}


def _private_stack_sources(sources, root):
    """Compile the CPU and SoC in one private preprocessor scope."""
    unit = root / "rtl/shama_private_stacks.svh"
    return [unit if source == root / "rtl/shama_cpu.sv" else source for source in sources
            if source != root / "rtl/shama_soc.sv"]


def _compact_sources(sources, root, unit, *, memory="shama_compact_memory.svh"):
    replace_unit = {root / "rtl/shama_cpu.sv": unit,
                    root / "rtl/shama_input.sv": root / "rtl/shama_compact_input.svh",
                    root / "rtl/shama_display_bridge.sv": root / "rtl/shama_compact_display.svh",
                    root / "rtl/shama_memory_adapter.sv": root / "rtl" / memory}
    return [replace_unit.get(source, source) for source in sources
            if source.name not in ("shama_gpu.sv", "shama_soc.sv", "shama_asm_accel.sv")]


def _private_store_sources(sources, root):
    """Legacy all-accelerator input for differential simulation only."""
    sources = list(sources)
    for path in REFERENCE_SOC_RTL_FILES:
        if Path(path).stem in RETIRED_OS_MODULES and root / path not in sources:
            sources.append(root / path)
    return _compact_sources(sources, root, root / "rtl/shama_compact_machine.svh")


def _flash_os_sources(sources, root, *, compact=True, balanced=False, register_bank=False):
    """Select the flash OS before parsing either CPU or shell in all production paths."""
    sources = [source for source in sources if source.stem not in RETIRED_OS_MODULES]
    if register_bank and not (balanced and compact):
        raise ValueError("the physical register bank requires balanced scalar forwarding")
    if compact:
        unit = "shama_balanced_machine.svh" if balanced else "shama_flash_machine.svh"
        if register_bank:
            unit = "shama_register_machine.svh"
        return _compact_sources(sources, root, root / "rtl" / unit,
                                memory="shama_flash_memory.svh")
    if balanced:
        raise ValueError("balanced CPU/GPU need the compact memory and panel interfaces")
    return [root / "rtl/shama_flash_flat.svh" if source == root / "rtl/shama_cpu.sv" else source
            for source in sources if source != root / "rtl/shama_soc.sv"]


def synthesize_partition(root: Path, module_type: str, output: Path, *, yosys="yosys",
                         private_stacks=False, private_stores=False, balanced=False, register_bank=False):
    if register_bank and not (private_stores and module_type == 'shama_cpu'):
        raise ValueError('only the private-store CPU has a register bank boundary')
    blackboxes = ()
    if private_stores and module_type == "shama_display_bridge":
        return synthesize_json([root / "rtl/shama_compact_display.svh"], top=module_type,
            output_json=output, yosys=yosys, repo_root=root, mapping_mode="abc-data")
    if private_stores and module_type == "shama_input":
        return synthesize_json([root / "rtl/shama_compact_input.svh"], top=module_type,
            output_json=output, yosys=yosys, repo_root=root, mapping_mode="abc-data")
    if private_stores and module_type in MEMORY_ADAPTERS.values():
        return synthesize_json([root / "rtl/shama_flash_memory.svh"], top=module_type,
            output_json=output, yosys=yosys, repo_root=root, mapping_mode="abc-data")
    if module_type in dict(INPUT_HELPERS).values():
        return synthesize_json([root / "rtl" / f"{module_type}.sv"], top=module_type,
            output_json=output, yosys=yosys, repo_root=root,
            mapping_mode="abc-capture" if private_stores and module_type == "shama_input_capture" else "abc")
    if module_type == "shama_clock_control":
        artifacts = clock_control_artifacts(output)
        for name, child in CLOCK_CONTROL_CHILDREN:
            synthesize_json(partition_rtl_files(root, child), top=child,
                output_json=artifacts[name], yosys=yosys, repo_root=root,
                mapping_mode=partition_mapping_mode(child))
        blackboxes = tuple(child for _, child in CLOCK_CONTROL_CHILDREN)
    sources = partition_rtl_files(root, module_type)
    if private_stores:
        if module_type not in ("shama_gpu", "shama_cpu"):
            raise ValueError("no private memory binding for this partition")
        sources = _flash_os_sources(sources, root, balanced=balanced, register_bank=register_bank)
    elif private_stacks:
        if module_type != "shama_cpu":
            raise ValueError("the private stack interface belongs only to the CPU")
        sources = _private_stack_sources(sources, root)
    elif module_type in RETIRED_OS_MODULES:
        # The standalone reference helper can still map a named regression
        # module. It cannot add it to PARTITION_SPECS or the machine shell.
        sources = [root / name for name in REFERENCE_SOC_RTL_FILES]
    elif module_type in ("shama_cpu", "shama_gpu", "shama_input", "shama_display_bridge"):
        sources = _flash_os_sources(sources, root, compact=False)
    return synthesize_json(sources, top=module_type,
        output_json=output, yosys=yosys, repo_root=root,
        mapping_mode="abc-data" if private_stores else partition_mapping_mode(module_type),
        blackbox_modules=blackboxes)


def synthesize_soc_shell(root: Path, output: Path, *, yosys="yosys", clock_mapped=None,
                         private_stacks=False, private_stores=False, balanced=False, register_bank=False):
    """Bind the exact mapped control interface before parameter derivation.

    Reading its original parameterized RTL here would allow hierarchy to
    derive/flatten a second control implementation before blackboxing it.
    """
    output = Path(output)
    if ("u_clock_control", "shama_clock_control") not in PARTITION_SPECS:
        return synthesize_json([root / name for name in SOC_RTL_FILES], top="shama_soc",
            output_json=output, yosys=yosys, repo_root=root,
            blackbox_modules=tuple(module for _, module in PARTITION_SPECS))
    clock_mapped = Path(clock_mapped or output.parent / "partition-u_clock_control-shama_clock_control.json")
    module = json.loads(clock_mapped.read_text())["modules"]["shama_clock_control"]
    parameters = module.get("parameter_default_values", {})
    if parameters != {"CORE_DIV_BIT": format(17, "032b")}:
        raise ValueError("the physical clock control requires exactly CORE_DIV_BIT=17")
    ports = []
    for name, port in module["ports"].items():
        if not re.fullmatch(r"[A-Za-z_]\w*", name) or port["direction"] not in ("input", "output") or not port["bits"]:
            raise ValueError("mapped clock control has an unsupported interface")
        width = len(port["bits"])
        vector = f" [{width-1}:0]" if width > 1 else ""
        ports.append(f"    {port['direction']} wire{vector} {name}")
    interface = output.with_name(f"{output.stem}-clock-interface.sv")
    interface.parent.mkdir(parents=True, exist_ok=True)
    interface.write_text("(* blackbox *) module shama_clock_control #(parameter integer CORE_DIV_BIT=17)(\n"
                         + ",\n".join(ports) + "\n);\nendmodule\n")
    sources = [interface if name == "rtl/shama_clock_control.sv" else root / name
               for name in SOC_RTL_FILES]
    if private_stacks and not private_stores:
        raise ValueError("the complete flash machine requires matching CPU and GPU private stores")
    sources = _flash_os_sources(sources, root, compact=private_stores, balanced=balanced,
                                 register_bank=register_bank)
    macros = (*PARTITION_SPECS, *INPUT_HELPERS) if private_stores else PARTITION_SPECS
    result = synthesize_json(sources, top="shama_soc", output_json=output,
        yosys=yosys, repo_root=root,
        blackbox_modules=tuple(module for _, module in macros))
    module = json.loads(output.read_text())["modules"]["shama_soc"]
    verify_flash_bus(module)
    if register_bank:
        from .register_links import verify_register_links
        verify_register_links(module)
    cell = module["cells"]["u_clock_control"]
    if cell["type"] != "shama_clock_control" or cell.get("parameters", {}) != parameters:
        raise ValueError("SoC shell changed the mapped clock control identity or parameters")
    return result


def verify_flash_bus(module):
    """Require the CPU-owned OS bus and its core-clocked shutdown receipt."""
    cells = {key.lstrip("\\"): value for key, value in module["cells"].items()}
    if (len(cells) != len(module["cells"]) or
            {"u_services", "u_kernel", "u_fs", "u_asm", "u_asm_hash", "u_asm_value"} & cells.keys() or
            any(c["type"].lstrip("\\") in RETIRED_OS_MODULES for c in cells.values())):
        raise ValueError("stale or duplicate hardware instance in flash machine")
    cpu_cell = cells.get("u_cpu", {})
    pins = cpu_cell.get("connections", {})
    if (cpu_cell.get("type") != "shama_cpu" or "sys_valid" in pins or "sys_args" in pins or
            any(field not in pins for field in ("supervisor", "event_ack", "event_ack_data",
                                                "shutdown_request", "gpu_capacity_fault", "flash_notice"))):
        raise ValueError("flash machine requires the CPU supervisor interface")
    controller = cells["u_clock_control"]["connections"]
    shutdown = controller["shutdown_ready"]
    if (shutdown != module["ports"]["shutdown_ready"]["bits"] or shutdown != pins["external_hold"]
            or len(shutdown) != 1 or type(shutdown[0]) is not int):
        raise ValueError("CPU hold and physical shutdown acknowledgment differ")
    # Check both the process-lowered source and the mapped, gate-only shell.
    drivers = []
    for cell in cells.values():
        for pin, bits in cell["connections"].items():
            direction = cell.get("port_directions", {}).get(pin, "output" if pin in ("Q", "Y") else "input")
            if direction == "output" and shutdown[0] in bits:
                drivers.append((cell, pin))
    if len(drivers) != 1 or drivers[0][1] != "Q":
        raise ValueError("shutdown acknowledgment needs exactly one register driver")
    reg = drivers[0][0]
    q = reg["connections"]
    if (reg["type"].lstrip("\\") not in ("DFF", "$dff", "$sdff", "$dffe", "$sdffe")
            or q.get("CLK", q.get("C")) != controller["core_clk"] or q.get("Q") != shutdown):
        raise ValueError("shutdown acknowledgment lost its core clock")
    controls = [pins[key] for key in ("mem_valid", "mem_we", "mem_ready", "supervisor",
                                     "shutdown_request", "gpu_capacity_fault", "flash_notice", "external_hold")]
    if (any(len(bits) != 1 or type(bits[0]) is not int for bits in controls)
            or len({bits[0] for bits in controls}) != len(controls)):
        raise ValueError("CPU firmware controls are detached or aliased")
    gpu = cells["u_gpu"]["connections"]
    if (gpu["capacity_fault"] != pins["gpu_capacity_fault"] or gpu["mmio_addr"] != pins["mem_addr"][:12]
            or gpu["mmio_we"] != pins["mem_we"]):
        raise ValueError("CPU/GPU firmware bus mismatch")
    if "u_panel_pulse" in cells:
        if pins.get("sha_busy") != module["ports"].get("debug_sha_busy", {}).get("bits"):
            raise ValueError("dedicated SHA lamp is not attached to the live compressor")
        for name, width in WORD_LINK_WIDTHS.items():
            row = cells[name]["connections"]["req_addr"]
            source = gpu["vram_addr"] if name == "u_vram" else pins["mem_addr"]
            # Supervisor flash fetches translate the block number. The six
            # low word bits stay on the common address bus in both modes.
            direct = 6 if name == "u_flash" else width
            if (len(row) != width or len(set(row)) != width or any(type(b) is not int for b in row)
                    or row[:direct] != source[2:2+direct]):
                raise ValueError(f"invalid compact word address on {name}")
    for name in ("u_cache", "u_ram", "u_flash", "u_gpu"):
        device = cells[name]["connections"]
        prefix = "mmio" if name == "u_gpu" else "req"
        for field, width in (("wdata", 32), ("wstrb", 4)):
            bits = pins["mem_"+field]
            if (device[prefix+"_"+field] != bits or len(bits) != width or len(set(bits)) != width or
                    any(type(bit) is not int for bit in bits)):
                raise ValueError(f"CPU bus wiring changed on {name}.{field}")


@dataclass(frozen=True)
class PartitionedLogic:
    shell: PhysicalNetlist
    partitions: tuple[tuple[str, PhysicalNetlist], ...]

    @property
    def input_ports(self) -> dict[str, tuple[Vec3, ...]]:
        return self.shell.input_ports

    @property
    def output_ports(self) -> dict[str, tuple[Vec3, ...]]:
        return self.shell.output_ports

    def manifest(self) -> dict[str, object]:
        part_manifests = {
            name: physical.manifest()
            for name, physical in self.partitions
        }
        shell_manifest = self.shell.manifest()
        return {
            "top": "shama_soc",
            "strategy": "partitioned-blackbox-shell",
            "cell_count": (
                shell_manifest["cell_count"]
                + sum(int(m["cell_count"]) for m in part_manifests.values())
            ),
            "net_count": (
                shell_manifest["net_count"]
                + sum(int(m["net_count"]) for m in part_manifests.values())
            ),
            "routing_tracks": (
                shell_manifest["routing_tracks"]
                + sum(int(m["routing_tracks"]) for m in part_manifests.values())
            ),
            "shell": shell_manifest,
            "partitions": part_manifests,
            "input_ports": shell_manifest["input_ports"],
            "output_ports": shell_manifest["output_ports"],
        }

    def iter_placements(self, *, component: str = "shama-soc") -> Iterator[Placement]:
        for instance_name, physical in self.partitions:
            yield from physical.iter_placements(
                component=f"{component}:partition:{instance_name}"
            )
        yield from self.shell.iter_placements(component=f"{component}:shell")


@dataclass(frozen=True)
class PreparedSystem:
    logic: PartitionedLogic
    nets: tuple[ExternalNet, ...]
    clock_origin: Vec3
    constant_high: Vec3
    metadata: dict[str, object]
    routing: RoutingInterfaces
    fabric_routes: object | None = None
    device_geometry: MachineGeometry | None = None


def _geometry_from_config(config: dict) -> MachineGeometry:
    from .generator import geometry_from_config
    return geometry_from_config(config)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _require_port(
    ports: dict[str, tuple[Vec3, ...]],
    name: str,
    width: int,
) -> tuple[Vec3, ...]:
    try:
        result = ports[name]
    except KeyError as exc:
        raise RuntimeError(f"synthesized shama_soc is missing port {name!r}") from exc
    if len(result) != width:
        raise RuntimeError(
            f"synthesized shama_soc port {name!r} is {len(result)} bits; "
            f"expected {width}"
        )
    return result


def _vector_nets(
    prefix: str,
    sources: tuple[Vec3, ...],
    sinks: tuple[Vec3, ...],
) -> Iterator[ExternalNet]:
    if len(sources) != len(sinks):
        raise ValueError(
            f"{prefix}: source/sink width mismatch {len(sources)} != {len(sinks)}"
        )
    for bit, (source, sink) in enumerate(zip(sources, sinks)):
        yield ExternalNet(f"{prefix}[{bit}]", source, (sink,))


def memory_fabric_nets(
    name: str,
    origin: Vec3,
    fabric: MemoryFabricSpec,
    *,
    inputs: dict[str, tuple[Vec3, ...]],
    outputs: dict[str, tuple[Vec3, ...]],
) -> Iterator[ExternalNet]:
    """Join the unchanged controller ABI to every actual physical tile.

    Bank selectors remain one-to-one in increasing logical bank order. Rows,
    write data and global enables broadcast to all tiles. Isolated return
    trunks OR each tile's selected word into the controller read-data input.
    """
    tiles = fabric_tile_ports(origin, fabric)
    bank_pins = tuple(pin for tile in tiles for pin in tile.bank_select)
    if len(bank_pins) != fabric.bank_count:
        raise ValueError("physical tile selectors do not match literal bank capacity")
    yield from _vector_nets(f"{name}_bank_select", _require_port(outputs, f"{name}_bank_select", fabric.bank_count), bank_pins)
    row_field = ("row_address", max(1, (fabric.bank.words - 1).bit_length())) if getattr(fabric, "binary_rows", False) else ("row_select", fabric.bank.words)
    for field, width in (row_field, ("write_data", fabric.bank.word_bits)):
        for bit, source in enumerate(_require_port(outputs, f"{name}_{field}", width)):
            sinks = tuple(getattr(tile, field)[bit] for tile in tiles if bit < len(getattr(tile, field)))
            if sinks:
                yield ExternalNet(f"{name}_{field}[{bit}]", source, sinks)
    for port_name, tile_field in (("read_enable", "read_enable"), ("write_commit", "write_enable")):
        yield ExternalNet(f"{name}_{port_name}", _require_port(outputs, f"{name}_{port_name}", 1)[0],
                          tuple(getattr(tile, tile_field) for tile in tiles))
    for bit, central_sink in enumerate(_require_port(inputs, f"{name}_selected_word", fabric.bank.word_bits)):
        leaves = tuple(tile.selected_word[bit] for tile in tiles)
        yield ExternalNet(f"{name}_selected_word[{bit}]", central_sink, leaves, wired_or=True)


def _partition_origin(base: Vec3, index: int) -> Vec3:
    # Four-column physical grid. Each partition owns a generous independent
    # redstone-routing region, while remaining far inside the Java world border.
    col = index % 4
    row = index // 4
    return Vec3(
        base.x - 900_000 + col * 260_000,
        base.y,
        base.z - 900_000 - row * 260_000,
    )


def place_flat_partition(mapped: Path, *, top: str, origin: Vec3,
                         minimum_build_y: int = -64):
    """Use the same physical child placement in generation and synthesis CI.

    The flat top-level shell can still contain a bounded local clock domain.
    Its startup child must retain the measured private-clock adjustment.
    """
    if top == "shama_clock_control":
        from .hardware.clock_control import place_clock_control
        return place_clock_control(mapped, clock_control_artifacts(mapped), origin=origin,
            surface_y=minimum_build_y-1, maximum_y=285)
    if top == "shama_raw_counter":
        from .hardware.raw_counter import place_raw_counter
        return place_raw_counter(mapped, origin=origin, surface_y=minimum_build_y-1,
                                 maximum_y=285)
    if top == "shama_counter_release":
        from .hardware.raw_counter import place_counter_release
        return place_counter_release(mapped, origin=origin, surface_y=minimum_build_y-1,
                                     maximum_y=285)
    if top not in ("shama_startup_control", "shama_step_control"):
        return build_physical_netlist(
            mapped, top=top, origin=origin, minimum_build_y=minimum_build_y,
        )
    from .bounded_system import place_startup_control, place_step_control

    factory = place_startup_control if top == "shama_startup_control" else place_step_control
    control = factory(mapped, surface_y=minimum_build_y - 1, maximum_y=285)
    offset = Vec3(origin.x - control.bounds.min.x, origin.y - control.bounds.min.y,
                  origin.z - control.bounds.min.z)
    physical = replace(control, placed=control.placed.translated(offset))
    physical.audit()
    return physical


def bind_flat_shell(mapped, *, top, origin, macro_instances,
                    routing_branch_y=300, routing_trunk_y=304, minimum_build_y=-64):
    """Keep each complete control island's real access faces and obstacles."""
    custom = {name: macro.physical for name, macro in macro_instances.items()
              if callable(getattr(macro.physical, "routing_interfaces", None))}
    arguments = dict(top=top, origin=origin, macro_instances=macro_instances,
        routing_branch_y=routing_branch_y, routing_trunk_y=routing_trunk_y,
        minimum_build_y=minimum_build_y)
    if not custom:
        return build_physical_netlist(mapped, **arguments)
    from .bounded_system import BoundedShell, _sha, _strict_shell, merge_interfaces

    source = {"path": str(Path(mapped).resolve()), "sha256": _sha(mapped), "top": top}
    _strict_shell(mapped, top, {name: macro.physical for name, macro in macro_instances.items()})
    physical = build_physical_netlist(mapped, **arguments)
    contracts = []
    for part in custom.values():
        part.audit()
        contract = part.routing_interfaces()
        pins = {p for ports in (part.input_ports, part.output_ports) for values in ports.values() for p in values}
        if not pins <= contract.access.keys() or contract.minimum_y > minimum_build_y:
            raise ValueError("custom shell macro lacks a complete compatible physical routing contract")
        contracts.append(contract)
    access = {p: ("north",) for ports in (physical.input_ports, physical.output_ports)
              for values in ports.values() for p in values}
    for name, macro in macro_instances.items():
        if name not in custom:
            access.update({p: ("south",) for ports in (macro.physical.input_ports, macro.physical.output_ports)
                           for values in ports.values() for p in values})
    local = tuple(physical._iter_local_placements("shell-native"))
    routing = merge_interfaces(*contracts, RoutingInterfaces(access, local, {}, (), minimum_build_y))
    if _sha(mapped) != source["sha256"]:
        raise ValueError("mapped shell changed while binding complete physical macros")
    return BoundedShell(physical, routing, source, 319, None)


def _prepare_partitioned_logic(
    *,
    root: Path,
    build: Path,
    base_origin: Vec3,
    yosys: str,
    minimum_build_y: int = -64,
    logic_backend: str = "flat",
    bounded_options: dict | None = None,
) -> PartitionedLogic:
    if logic_backend == "bounded":
        from .bounded_system import prepare_from_artifacts
        artifacts = []
        for instance_name, module_type in PARTITION_SPECS:
            output = build / f"partition-{instance_name}-{module_type}.json"
            synthesize_partition(root, module_type, output, yosys=yosys)
            artifacts.append((instance_name, module_type, output))
        shell_output = build / "shama_soc-shell-mapped.json"
        synthesize_soc_shell(root, shell_output, yosys=yosys)
        return prepare_from_artifacts(artifacts, shell_output, base_origin=base_origin,
            minimum_build_y=minimum_build_y, options=bounded_options)
    if logic_backend != "flat":
        raise ValueError(f"unknown physical logic backend: {logic_backend!r}")
    partition_list: list[tuple[str, PhysicalNetlist]] = []
    macro_bindings: dict[str, MacroInstance] = {}

    for index, (instance_name, module_type) in enumerate(PARTITION_SPECS):
        print(f"[partition-synth] START {instance_name}: {module_type}", flush=True)
        output = build / f"partition-{instance_name}-{module_type}.json"
        synthesize_partition(root, module_type, output, yosys=yosys)
        physical = place_flat_partition(
            output, top=module_type, origin=_partition_origin(base_origin, index),
            minimum_build_y=minimum_build_y,
        )
        pm = physical.manifest()
        print(
            f"[partition-synth] DONE  {instance_name}: "
            f"{pm['cell_count']} cells, {pm['net_count']} nets",
            flush=True,
        )
        partition_list.append((instance_name, physical))
        macro_bindings[instance_name] = MacroInstance(
            instance_name=instance_name,
            module_type=module_type,
            physical=physical,
        )

    print("[partition-synth] START shell: shama_soc", flush=True)
    shell_output = build / "shama_soc-shell-mapped.json"
    synthesize_soc_shell(root, shell_output, yosys=yosys)

    shell = bind_flat_shell(
        shell_output,
        top="shama_soc",
        origin=Vec3(
            base_origin.x + 250_000,
            base_origin.y,
            base_origin.z - 1_750_000,
        ),
        macro_instances=macro_bindings,
        routing_branch_y=300,
        routing_trunk_y=304,
        minimum_build_y=minimum_build_y,
    )
    sm = shell.manifest()
    print(
        f"[partition-synth] DONE  shell: "
        f"{sm['cell_count']} cells, {sm['net_count']} nets",
        flush=True,
    )

    return PartitionedLogic(
        shell=shell,
        partitions=tuple(partition_list),
    )


class DeviceRoutingError(ValueError):
    """An exterior stair or bus could not be routed at this placement."""


def _raw_clock(logic):
    """The physical receiver and the actual input divider must agree."""
    shell = getattr(logic,"shell",None)
    if shell is None:
        return RAW_PERIOD
    schedule = getattr(getattr(shell,"wiring",None),"panel_schedule",None)
    controller = dict(getattr(logic,"partitions",())).get("u_clock_control")
    period = getattr(controller,"raw_period_ticks",RAW_PERIOD)
    if period != (schedule.raw_period_ticks if schedule else RAW_PERIOD):
        raise ValueError("oscillator and routed input schedule disagree")
    return period


def _oscillator_contract(routing, origin, period):
    """Apply the actual oscillator settings to the fixed device reservations."""
    if period==RAW_PERIOD:
        return routing
    old = tuple(iter_clock(origin))
    new = tuple(iter_clock(origin,raw_period_ticks=period))
    changes = {}
    for before,after in zip(old,new,strict=True):
        if before.pos!=after.pos or before.block.name!=after.block.name:
            raise ValueError("oscillator settings changed the wiring footprint")
        if before!=after:
            changes[before] = after
    sites = {origin.offset(31,1,12)}
    if period in (PROFILE_58,PROFILE_56,PROFILE_42):
        sites.add(origin.offset(32,1,7))
    if period in (PROFILE_56,PROFILE_42):
        sites.add(origin.offset(32,1,5))
    if period==PROFILE_42:
        sites.update(origin.offset(32,1,z) for z in (1,3))
    if (len(changes)!=len(sites) or {p.pos for p in changes}!=sites
            or not changes.keys() <= set(routing.obstacles)):
        raise ValueError("missing or unexpected oscillator timing stage")
    return replace(routing,obstacles=tuple(changes.get(b,b) for b in routing.obstacles))


def system_routing_interfaces(geometry,inputs,outputs,*,clock_origin,constant_high):
    """Rebind the console face when the register file owns its readout."""
    result = _full_device_interfaces(geometry,inputs,outputs,clock_origin=clock_origin,constant_high=constant_high)
    if not getattr(geometry,"register_panel",False):
        return result
    if "debug_registers" in outputs or "input_capture_busy" not in outputs:
        raise ValueError("inconsistent local and remote debug outputs")
    origin = debug_origin(geometry,default_origins(geometry).input)
    fields = dict(display_signals=True,capture_signal=True)
    previous = debug_ports(origin,**fields)
    face = debug_ports(origin,register_panel=True,**fields)
    access = result.access.copy()
    for points in previous.values():
        for pin in points:
            if access.pop(pin,None)!=("wall-south",):
                raise ValueError("missing console readout contact")
    for points in face.values():
        for pin in points:
            if pin in access:
                raise ValueError("console readout touches another device")
            access[pin] = ("wall-south",)
    rest = tuple(op for op in result.obstacles if not op.component.startswith("debug-panel:"))
    if len(result.obstacles)-len(rest)!=sum(map(len,previous.values()))*6:
        raise ValueError("incomplete console readout geometry")
    return replace(result,access=access,obstacles=(*rest,*iter_debug_panel(origin,register_panel=True,**fields)))


def _register_readout(logic,geometry):
    """Recover the indicators from the exact physical register geometry."""
    if not getattr(geometry,"register_panel",False):
        return None
    from .hardware.register_panel import PanelRegisters
    bank = dict(logic.partitions).get("u_registers")
    if (not isinstance(bank,PanelRegisters) or "debug_registers" in logic.output_ports
            or logic.shell.source.get("local_register_lamps")!=512
            or len(set(bank.panel_ports))!=512 or len(set(bank.panel_lamps))!=512):
        raise ValueError("missing register indicators or duplicated exterior register bus")
    return bank


def prepare_system(
    config: dict,
    *,
    build_dir: str | Path = "build/physical",
    yosys: str = "yosys",
    logic_factory=None,
) -> PreparedSystem:
    """Prepare complete logic and its unchanged external hardware connections."""
    root = _repo_root()
    g = _geometry_from_config(config)
    if g.display_orientation != "upright":
        raise ValueError("the complete computer requires the upright display bridge; horizontal panels are standalone fixtures")
    build = Path(build_dir)
    build.mkdir(parents=True, exist_ok=True)

    prepare_logic = _prepare_partitioned_logic if logic_factory is None else logic_factory
    logic = prepare_logic(
        root=root,
        build=build,
        # The plan's control zone is an unsynthesized reservation 400,000
        # blocks north. Both backends already reserve their own complete
        # logic district; applying that placeholder again needlessly extends
        # every control, memory and display connection across an empty gap.
        base_origin=g.origin,
        yosys=yosys,
        minimum_build_y=g.minimum_build_y,
        logic_backend=config.get("generator", {}).get("logic_backend", "flat"),
        bounded_options=config.get("generator", {}).get("bounded_logic"),
    )

    onboard = getattr(getattr(logic,"shell",None),"local_banks",None) is not None
    if onboard:
        from .local_devices import seat
        logic = seat(logic)
    inputs = logic.input_ports
    outputs = logic.output_ports
    nets, clock_origin, constant_high, metadata = _device_netlist(g, inputs, outputs)
    raw = _raw_clock(logic)
    if raw!=RAW_PERIOD:
        from .hardware.clock_control import check_clock_rate
        metadata["oscillator"] = check_clock_rate(dict(logic.partitions)["u_clock_control"],raw)
    routing = system_routing_interfaces(g, inputs, outputs, clock_origin=clock_origin, constant_high=constant_high)
    metadata.update(logic=logic.manifest(),
                    logic_backend=config.get("generator", {}).get("logic_backend", "flat"))
    panel = _register_readout(logic,g)
    if panel is not None:
        metadata["debug_panel"]["debug_registers"] = [asdict(p) for p in panel.panel_ports]
        metadata["register_panel"] = panel.panel_manifest()
    prepared = PreparedSystem(
        logic=logic,
        nets=nets,
        clock_origin=clock_origin,
        constant_high=constant_high,
        metadata=metadata,
        routing=_oscillator_contract(routing,clock_origin,raw),
        device_geometry=g,
    )
    if getattr(getattr(logic, "shell", None), "wiring", None) is not None:
        from .system_compaction import align_devices
        from .worldio import WorldWriteError
        try:
            if onboard:
                from .local_devices import connect
                prepared = connect(prepared)
            else:
                prepared = align_devices(prepared)
        except (ValueError, WorldWriteError) as error:
            if not g.memory_across:
                raise
            raise DeviceRoutingError(str(error)) from error
        if g.compact_regular_layout or "input_capture_busy" in outputs:
            connections = check_device_connections(prepared)
            prepared = replace(prepared, metadata={**prepared.metadata, "device_connections": connections})
    return prepared


def _device_netlist(g, inputs, outputs):
    """Bind shell pins at their current locations to the regular device geometry."""
    origins = default_origins(g)
    cache_spec, ram_spec, flash_spec = memory_specs(g)
    vram_fabric = vram_spec(g)

    nets: list[ExternalNet] = []

    # ---------- Physical controls / clock ----------
    controls = control_ports(origins.input)
    clock_origin = system_clock_origin(origins.input)
    clock = clock_ports(clock_origin)

    power_switch = _require_port(inputs, "power_switch", 1)[0]
    reset_button = _require_port(inputs, "reset_button", 1)[0]
    clk = _require_port(inputs, "clk", 1)[0]

    nets.append(
        ExternalNet(
            "power",
            controls.power,
            (power_switch, clock.enable),
        )
    )
    nets.append(ExternalNet("reset", controls.reset, (reset_button,)))
    nets.append(ExternalNet("clock", clock.clock, (clk,)))
    nets.append(ExternalNet("clock_hold", _require_port(outputs,"clock_hold",1)[0],(clock.hold,)))
    nets.append(ExternalNet("pause",controls.pause,(_require_port(inputs,"pause_switch",1)[0],)))
    if "turbo_switch" in inputs:
        nets.append(ExternalNet("turbo",controls.turbo,(_require_port(inputs,"turbo_switch",1)[0],)))
    nets.append(ExternalNet("manual_step",controls.step,(_require_port(inputs,"step_button",1)[0],)))
    buffered = "input_capture_busy" in outputs
    diagnostics=debug_ports(debug_origin(g, origins.input), display_signals=g.compact_regular_layout or buffered,
                            capture_signal=buffered,register_panel=getattr(g,"register_panel",False))
    for name,pins in diagnostics.items():
        nets.extend(_vector_nets(name,_require_port(outputs,name,len(pins)),pins))

    nets.extend(
        _vector_nets(
            "controller",
            controls.controller,
            _require_port(inputs, "controller", 10),
        )
    )
    nets.extend(
        _vector_nets(
            "kb_rows",
            controls.keyboard_rows,
            _require_port(inputs, "kb_rows", 8),
        )
    )
    nets.extend(
        _vector_nets(
            "kb_cols",
            controls.keyboard_cols,
            _require_port(inputs, "kb_cols", 8),
        )
    )

    # ---------- Physical cache/RAM/flash/VRAM ----------
    for name, origin, fabric in (
        ("cache", origins.cache, cache_spec),
        ("ram", origins.ram, ram_spec),
        ("flash", origins.flash, flash_spec),
        ("vram", origins.vram, vram_fabric),
    ):
        nets.extend(memory_fabric_nets(name, origin, fabric, inputs=inputs, outputs=outputs))

    # ---------- 320x180 physical lamp display ----------
    panel = LampPanelSpec(
        width=g.display_width,
        height=g.display_height,
        pixel_pitch_x=g.pixel_pitch_x,
        pixel_pitch_y=g.pixel_pitch_y,
        orientation=g.display_orientation,
    )
    display = panel_ports(origins.display, panel)

    nets.extend(
        _vector_nets(
            "display_row_data",
            _require_port(outputs, "display_row_data", g.display_width),
            display.data_in,
        )
    )
    nets.extend(
        _vector_nets(
            "display_row_select",
            _require_port(outputs, "display_row_select", g.display_height),
            display.row_select,
        )
    )

    constant_high = origins.input.offset(300, 1, 0)
    nets.append(
        ExternalNet(
            "display_ready",
            constant_high,
            (_require_port(inputs, "display_row_ready", 1)[0],),
        )
    )

    metadata = {
        "external_net_count": len(nets),
        "clock_origin": vars(clock_origin),
        "constant_high": vars(constant_high),
        "debug_panel": {name:[vars(pin) for pin in pins] for name,pins in diagnostics.items()},
        "verification_scope": "partition synthesis and port connectivity; full route timing and Minecraft runtime remain separate gates",
        "memory_backbones": {
            "cache": {
                "banks": cache_spec.bank_count,
                "rows": cache_spec.bank.words,
            },
            "ram": {
                "banks": ram_spec.bank_count,
                "rows": ram_spec.bank.words,
            },
            "flash": {
                "banks": flash_spec.bank_count,
                "rows": flash_spec.bank.words,
            },
            "vram": {
                "banks": vram_fabric.bank_count,
                "rows": vram_fabric.bank.words,
            },
        },
        "display": {
            "width": panel.width,
            "height": panel.height,
        },
    }

    return tuple(nets), clock_origin, constant_high, metadata


_SHELL_ALIASES = {
    "power": "power_switch", "reset": "reset_button", "clock": "clk",
    "pause": "pause_switch", "turbo": "turbo_switch", "manual_step": "step_button", "display_ready": "display_row_ready",
}


def check_device_connections(prepared):
    """Check external direction, fanout, real device terminals and every original port bit."""
    ports = {}
    for output, vectors in ((False, prepared.logic.input_ports), (True, prepared.logic.output_ports)):
        for name, vector in vectors.items():
            for index, point in enumerate(vector):
                if point in ports:
                    raise ValueError("two external shell bits share one pin")
                ports[point] = output, name, index
    connected = set()
    names = set()
    for net in prepared.nets:
        if net.name in names or not net.sinks:
            raise ValueError("duplicate or empty external device net")
        names.add(net.name)
        for i, point in enumerate((net.source, *net.sinks)):
            if point in connected:
                raise ValueError(f"device pin {point} is connected twice")
            connected.add(point)
            if point in ports:
                output, pin, bit = ports[point]
                if output != ((i == 0) != net.wired_or):
                    raise ValueError(f"reversed external shell bit {pin}[{bit}]")
                logical = _SHELL_ALIASES.get(net.name, net.name)
                if logical != f"{pin}[{bit}]" and not (bit == 0 and logical == pin):
                    raise ValueError(f"external device binding {net.name} goes to {pin}[{bit}]")
    for missing in ports.keys() - connected:
        _, pin, bit = ports[missing]
        raise ValueError(f"unwired shell bit {pin}[{bit}]")
    if prepared.routing.access.keys() != connected:
        raise ValueError("device terminal inventory differs from the connected wires")
    # Re-derive the other ends from device geometry after shell alignment.
    # Direction and inventory alone cannot detect swapped keys, pixels or banks.
    if prepared.device_geometry is None:
        raise ValueError("external device binding needs the regular device geometry")
    expected, clock, high, _ = _device_netlist(
        prepared.device_geometry, prepared.logic.input_ports, prepared.logic.output_ports)
    if prepared.clock_origin != clock or prepared.constant_high != high:
        raise ValueError("external device binding changed the clock or constant terminal")
    actual = {net.name: net for net in prepared.nets}
    for net in expected:
        if actual.get(net.name) != net:
            raise ValueError(f"external device binding changed for {net.name}")
    if len(actual) != len(expected):
        raise ValueError("unexpected external device binding")
    if prepared.fabric_routes is not None and prepared.fabric_routes.nets != prepared.nets:
        raise ValueError("preplanned device wiring changed")
    counts = {"shell_bits": len(ports), "device_contacts": len(connected) - len(ports),
              "external_nets": len(names), "unwired_shell_bits": 0}
    panel = _register_readout(prepared.logic,prepared.device_geometry)
    if panel is not None:
        if (prepared.metadata.get("register_panel")!=panel.panel_manifest()
                or prepared.metadata.get("debug_panel",{}).get("debug_registers")
                !=[asdict(p) for p in panel.panel_ports]):
            raise ValueError("register readout was moved or reordered")
        counts["local_register_lamps"] = len(panel.panel_ports)
    return counts


def finalize_prepared_system(prepared, storage_report, *, temporary_parent=None):
    """Reject known disk failures before measuring a bounded complete union.

    Bounded placement keeps its local physical checks. This final resource
    phase measures all child/shell blocks and binds their actual full keepout
    before global routing or native world emission can start.
    """
    from .bounded_system import BoundedSystemLogic, measure_logic, merge_interfaces
    from .resource_accounting import prepared_system_resource_preflight

    projected = None
    if isinstance(prepared.logic, BoundedSystemLogic) and prepared.logic.shell.wiring is not None:
        from .bounded_system import planned_bounds, logic_interfaces
        from .hardware.fabric_routes import plan_fabric_routes
        if prepared.device_geometry is not None:
            check_device_connections(prepared)
        projected = planned_bounds(prepared.logic)
        routing = merge_interfaces(prepared.routing, logic_interfaces(prepared.logic, projected))
        if prepared.fabric_routes is None:
            fabric = plan_fabric_routes(prepared.nets, access=routing.access, obstacles=routing.obstacles,
                endpoint_bounds=routing.endpoint_bounds, obstacle_bounds=routing.obstacle_bounds,
                minimum_y=routing.minimum_y, branch_y=315, trunk_y=319, compact_walls=True)
            prepared = replace(prepared, fabric_routes=fabric,
                metadata={**prepared.metadata, "external_wiring": fabric.report()})
        elif prepared.fabric_routes.nets != prepared.nets:
            raise ValueError("preplanned device wiring changed")
    report = prepared_system_resource_preflight(prepared, storage_report)
    if not isinstance(prepared.logic, BoundedSystemLogic):
        return prepared, report
    if temporary_parent is not None:
        directory = Path(temporary_parent)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "bounded-resource-preflight-before-union.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if not report["disk_lower_bound_fits"]:
        return prepared, report
    measured = measure_logic(prepared.logic, temporary_parent=temporary_parent)
    if projected is not None:
        original = logic_interfaces(prepared.logic,projected)
        if (measured.geometry["bounds"]!=asdict(projected)
                or measured.routing.obstacle_bounds!=original.obstacle_bounds):
            raise ValueError("actual wired logic envelope differs from the preplanned global connections")
    prepared = replace(prepared, logic=measured,
        routing=merge_interfaces(prepared.routing, measured.routing),
        metadata={**prepared.metadata, "logic": measured.manifest()})
    return prepared, prepared_system_resource_preflight(prepared, storage_report)


def iter_system_infrastructure(
    config: dict,
    prepared: PreparedSystem,
) -> Iterator[Placement]:
    g = _geometry_from_config(config)
    origins = default_origins(g)
    cache_spec, ram_spec, flash_spec = memory_specs(g)
    vram_fabric = vram_spec(g)

    period = _raw_clock(prepared.logic)
    if period!=RAW_PERIOD:
        from .hardware.clock_control import check_clock_rate
        checked = check_clock_rate(dict(prepared.logic.partitions)["u_clock_control"],period)
        if prepared.metadata.get("oscillator")!=checked:
            raise ValueError("oscillator changed after qualification")
    yield from iter_clock(prepared.clock_origin,raw_period_ticks=period)
    buffered = "input_capture_busy" in prepared.logic.output_ports
    yield from iter_debug_panel(debug_origin(g, origins.input), display_signals=g.compact_regular_layout or buffered,
                                capture_signal=buffered,register_panel=getattr(g,"register_panel",False))

    from .hardware.interfaces import iter_constant_high
    yield from iter_constant_high(prepared.constant_high)

    yield from iter_memory_backbone(
        origins.cache,
        fabric=cache_spec,
        component="cache-backbone",
    )
    yield from iter_memory_backbone(
        origins.ram,
        fabric=ram_spec,
        component="ram-backbone",
    )
    yield from iter_memory_backbone(
        origins.flash,
        fabric=flash_spec,
        component="flash-backbone",
    )
    yield from iter_memory_backbone(
        origins.vram,
        fabric=vram_fabric,
        component="vram-backbone",
    )


def iter_logic(prepared: PreparedSystem) -> Iterator[Placement]:
    yield from prepared.logic.iter_placements(component="shama-soc")


def iter_interconnect(prepared: PreparedSystem) -> Iterator[Placement]:
    from .bounded_system import BoundedSystemLogic
    if isinstance(prepared.logic, BoundedSystemLogic):
        raise ValueError("bounded logic requires resource finalization and its measured whole-component keepout before global routing")
    if getattr(prepared, "fabric_routes", None) is not None:
        if prepared.fabric_routes.nets != prepared.nets:
            raise ValueError("external routes differ from the connected device nets")
        yield from prepared.fabric_routes.iter_placements()
        return
    yield from iter_external_router(
        prepared.nets,
        component="system-interconnect",
        access=prepared.routing.access,
        obstacles=prepared.routing.obstacles,
        endpoint_bounds=prepared.routing.endpoint_bounds,
        obstacle_bounds=prepared.routing.obstacle_bounds,
        minimum_y=prepared.routing.minimum_y,
    )
