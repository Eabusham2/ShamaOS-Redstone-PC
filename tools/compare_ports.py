"""Compare isolated processor connectors and retain their supporting circuits.

All numbers come from measure_connected.py --parts on the shared-write
register schedule. Overlapping horizontal masks and the final signal
distribution still require a separate whole-board measurement.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from shamaos.generator import source_provenance
from shamaos.machine_build import _digest

PROCESSORS = {"u_cpu", "u_gpu"}
SUPPORT = {"u_" + suffix for suffix in (
    "registers", "call_stack", "data_stack", "gpu_queue_0", "gpu_queue_1",
    "gpu_queue_2", "gpu_queue_3", "cache", "ram", "flash", "vram",
    "display_bridge", "input", "input_capture", "clock_control",
    "panel_sample", "shell_logic")}


def validate(result):
    if (result["schema"] != 1 or result["schedule"] != "registers"
            or any(result[k] is not False for k in ("complete_connection", "world_generated", "native_runtime_verified"))
            or result["before"].keys() != PROCESSORS or result["after"].keys() != PROCESSORS
            or result["support"].keys() != SUPPORT):
        raise ValueError("expected two processor pairs plus every independent support circuit")
    for group in ("before", "after", "support"):
        for key, row in result[group].items():
            fp = row["footprint"]
            size = row["size"]
            bounds = row["bounds"]
            if (row["part"] != key or row["schedule"] != "registers" or row["connected"] is not False
                    or row["in_game_verified"] is not False
                    or row["blocks"] != row["native_blocks"] + row["wire_and_port_blocks"]
                    or fp["occupied_horizontal_chunks"] + row["empty"] != fp["chunk_width"] * fp["chunk_depth"]
                    or not 0 <= row["empty"] < fp["chunk_width"] * fp["chunk_depth"]
                    or not -60 <= bounds["min"]["y"] <= bounds["max"]["y"] <= 287
                    or any(size[k] != bounds["max"][k] - bounds["min"][k] + 1 for k in "xyz")
                    or row.get("centered_ports", False) is not (group == "after")):
                raise ValueError("inconsistent circuit data for " + key)
            if "clock_receivers" in row and row["clock_receivers"] != row["registers"]:
                raise ValueError("unmatched clock contacts on " + key)
    for key in PROCESSORS:
        before, after = result["before"][key], result["after"][key]
        if (any(before[k] != after[k] for k in ("top", "native_blocks", "registers", "clock_receivers", "recipe"))
                or after["hold_margin_ticks"] < max(0, before["hold_margin_ticks"])
                or after["local_minimum_ticks"] > before["local_minimum_ticks"]
                or after["wire_and_port_blocks"] >= before["wire_and_port_blocks"]
                or any(after["footprint"][k] > before["footprint"][k]
                       for k in ("chunk_width", "chunk_depth", "occupied_horizontal_chunks"))):
            raise ValueError("connector change has a regression on " + key)


def compare(before, after, support):
    source = source_provenance()["files_sha256"]
    result = dict(schema=1, schedule="registers", complete_connection=False,
                  world_generated=False, native_runtime_verified=False, sources=_digest(source))
    for key, record in (("before", before), ("after", after), ("support", support)):
        if (record["source"]["files_sha256"] != source or any(record[k] != result[k] for k in
                ("schedule", "complete_connection", "world_generated", "native_runtime_verified"))):
            raise ValueError("source or scope mismatch")
        result[key] = record["parts"]
    validate(result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "support"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    result = compare(*(json.loads(path.read_bytes()) for path in (args.before, args.after, args.support)))
    args.report.parent.mkdir(exist_ok=True, parents=True)
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf8")
