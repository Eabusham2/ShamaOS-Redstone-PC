"""Compact per-component measurements from an actual connected placement.

Keep literal circuit blocks, emitted route operations and unique chunk
columns in separate fields. They have different overlap semantics.
"""
from __future__ import annotations

from .model import Box, Vec3


def _bounds(box):
    return dict(origin=vars(box.min), size_blocks=vars(box.size))


def _footprint(item):
    x,z,used = (item[k] for k in ("chunk_width","chunk_depth","occupied_horizontal_chunks"))
    if not 0 < used <= x*z:
        raise ValueError("invalid component footprint")
    return dict(x=x,z=z,occupied=used,unused=x*z-used)


def device_metrics(geometry):
    """Count the same row and trunk patterns the streaming writer emits."""
    from .hardware.memory_streaming import _trunk_placements, _one_row_placements
    from .physical_resources import regular_fabric_resources
    from .layout import memory_specs, vram_spec

    report = regular_fabric_resources(geometry)
    devices = {}
    def add(name, item, placements):
        box = item["bounds"]
        devices[name] = dict(**_bounds(Box(Vec3(**box["min"]),Vec3(**box["max"]))),
                             emitted_placements=placements)

    for name,item in report["screen_controls_debug_clock"].items():
        add(name,item,item["emitted_placements"])
    for name, fabric in zip(("cache","ram","flash","vram"),
                            (*memory_specs(geometry),vram_spec(geometry)),strict=True):
        item = report["memory_local_controls"][name]
        banks = [fabric.bank_spec(i) for i in range(fabric.bank_count)]
        storage = sum(_trunk_placements(bank)+bank.words*(_one_row_placements(bank)+4) for bank in banks)
        decoder = item["binary_row_decoder_placements"]
        returns = item["local_control_and_return_placements"]
        add(name,item,storage+decoder+returns)
        devices[name].update(storage_placements=storage,decoder_placements=decoder,
                             local_control_and_return_placements=returns,bytes=fabric.total_bytes)
    return devices


def _arrival(name, timing):
    local = timing.get("components",{}).get(name,{})
    minimum = local.get("minimum_clock_period_ticks")
    info = {}
    if minimum:
        info["minimum_clock_period_ticks"] = minimum
    for k in ("registers","minimum_hold_margin_ticks","period_ticks"):
        if local.get(k) is not None:
            info[k] = local[k]
    profile = timing.get("clock_profile",{})
    local_bounds = profile.get("local_minimum_ticks",{})
    if name in local_bounds:
        info["minimum_period_ticks"] = local_bounds[name]
    elif name+" transactions" in local_bounds:
        info["minimum_transaction_ticks"] = local_bounds[name+" transactions"]
    elif name=="screen" and "panel latches" in local_bounds:
        info["minimum_latch_period_ticks"] = local_bounds["panel latches"]
    elif name=="u_panel_pulse":
        info["capture_period_ticks"] = profile.get("capture_period_ticks")
    elif name in ("clock","u_clock_control"):
        info["raw_period_ticks"] = timing.get("nominal_raw_period_ticks")
        info["turbo_period_ticks"] = profile.get("turbo_period_ticks")
        info["normal_period_ticks"] = profile.get("normal_period_ticks")
    return info


def component_metrics(config,prepared,footprint,timing):
    """Record final translations, including chunk phases after device alignment."""
    from .generator import geometry_from_config

    components = footprint.get("components",{})
    if not components:
        return {}
    result = {name:dict(**_footprint(item), **_arrival(name,timing)) for name,item in components.items()}
    if {"ram","cache","flash","vram"} <= components.keys():
        for name,data in device_metrics(geometry_from_config(config)).items():
            result[name].update(data)
    for name,part in prepared.logic.partitions:
        row = result[name]
        row.update(_bounds(part.bounds))
        blocks = part.circuit_blocks if hasattr(part,"circuit_blocks") else part.manifest()["literal_blocks"]
        native = part.native_cell_counts()
        cell_blocks = native["literal_unique_cell_blocks"]
        if cell_blocks > blocks:
            raise ValueError(f"{name} has more native blocks than total blocks")
        row.update(circuit_blocks=blocks,native_blocks=cell_blocks,
                   wiring_and_interface_blocks=blocks-cell_blocks,
                   native_cells=native.get("physical_native_cells",native["cells"]))
    for name,data in (("shell",prepared.logic.shell.wiring.resources),
                      ("system_interconnect",prepared.metadata["external_wiring"])):
        for field in ("emitted_route_placements","maximum_single_net_repeater_ticks",
                      "bundled_rows","shortened_clock_trunks","interior_trunks","lower_data_trunks","height_bus_reflow","through_rows"):
            if field in data:
                result[name][field] = data[field]
    return result
