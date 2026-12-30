"""Count storage alternatives without placing a machine or writing a world.

The ROM probe uses an interpreted MCHPRS runner. Local memory costs
include regular decoder, select and return routes. The register fixtures
retain their measured clock windows. No local result sets the PC clock.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from shamaos import memory_timing
from shamaos.cli import _use_compact_geometry
from shamaos.component_metrics import device_metrics
from shamaos.generator import load_config, geometry_from_config
from shamaos.hardware.constant_rom import constant_rom_report
from shamaos.hardware.input_latch_bank import place_input_latch_bank
from shamaos.hardware.register_bank import register_bank_report
from shamaos.hardware.serial_storage import serial_storage_report
from shamaos.hardware.stack_bank import place_stack_bank
from shamaos.input_schedule import RAW
from shamaos.machine_build import _digest, _sources
from shamaos.placement_footprint import ChunkFootprint
from shamaos.system_compaction import device_footprint

ROOT = Path(__file__).resolve().parents[1]


def _physical(component):
    shape = ChunkFootprint()
    component.add_footprint(shape)
    return dict(blocks=component.circuit_blocks,size_blocks=vars(component.bounds.size),
                native_blocks=component.native_cell_counts()["literal_unique_cell_blocks"],
                **shape.report())


def fixed():
    result = {}
    for branches in (0,1,16,32):
        cfg = load_config(ROOT/"configs/default.toml")
        _use_compact_geometry(cfg)
        params = dict(staggered=bool(branches),decoder_branches=branches or 1)
        cfg["memory"].update(params)
        g = geometry_from_config(cfg)
        devices = device_metrics(g)
        names = ("ram","flash","cache","vram")
        capacity = sum(devices[k]["bytes"] for k in names)
        if capacity != 424*1024:
            raise ValueError("physical memory profile changed capacity")
        output = device_footprint(g)
        for name,item in output["components"].items():
            devices[name].update(item)
        private = _physical(place_stack_bank(**params))
        result["staggered-"+str(branches) if branches else "reference"] = dict(
            devices=devices, combined=output["devices"], single_private_bank=private,
            primary_bytes=capacity, **params)
    return result


def measure(runner, *, contacts):
    before = _digest(_sources(ROOT))
    if not runner or not Path(runner).is_file():
        raise ValueError("an interpreted SHAMA_MCHPRS_RUNNER is required to measure the ROM")
    result = dict(source_digest=before, activated_in_machine=False, world_placed=False,
        scope="Storage and isolated devices only. Chunk projections use their common origin.",
        local_bank=memory_timing.memory_candidate_report(),
        pulse_latches=_physical(place_input_latch_bank(period_ticks=RAW)),
        rom=constant_rom_report(runner=str(runner)), serial=serial_storage_report(),
        registers=register_bank_report(check_contacts=contacts), fixed_profiles=fixed())
    if before!=_digest(_sources(ROOT)):
        raise ValueError("circuit revision changed during comparison")
    return result


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner",default=os.environ.get("SHAMA_MCHPRS_RUNNER"))
    parser.add_argument("--contacts",action="store_true",help="also route the register boundary prefixes")
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    data = measure(args.runner,contacts=args.contacts)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(data,indent=2,sort_keys=True)+"\n")
