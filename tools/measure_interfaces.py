"""Measure isolated bridge, latch, FIFO and controller maps at production widths."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from shamaos import machine_build, system_build
from shamaos.hardware.logic import template_for, normalize_cell_type
from shamaos.model import Vec3
from shamaos.synthesis import _expand_sequential_cells
if __package__:
    from .measure_density import _tag_metrics
else:
    from measure_density import _tag_metrics

ROOT = Path(__file__).resolve().parents[1]


def measure(yosys):
    inputs = machine_build._sources(ROOT)
    tool = machine_build._tool(yosys)
    results = {}
    specs = dict((*system_build.PARTITION_SPECS,*system_build.INPUT_HELPERS))
    with TemporaryDirectory(prefix="shama-interfaces-") as tmp:
        for name in ("u_panel_sample","u_input_capture","u_input","u_display_bridge",
                     *system_build.MEMORY_ADAPTERS.keys()):
            top = specs[name]
            output = Path(tmp)/(name+".json")
            system_build.synthesize_partition(ROOT,top,output,yosys=tool["path"],private_stores=True,
                                               balanced=True)
            if top in system_build.AIG_PARTITION_MODULES:
                machine_build._compact_gates(top,output)
            data = output.read_bytes()
            module = json.loads(data)["modules"][top]
            _expand_sequential_cells(module)
            row = _tag_metrics(module)
            parts = Counter(normalize_cell_type(c["type"]) for c in module["cells"].values())
            origin = Vec3(0,0,0)
            blocks = sum(n*sum(1 for _ in template_for(k,narrow=True,packed=True).emitter(origin,k))
                         for k,n in parts.items())
            results[name] = dict(**row,cell_types=dict(parts),packed_template_blocks=blocks,
                                 map_sha256=sha256(data).hexdigest())
    if inputs!=machine_build._sources(ROOT):
        raise ValueError("RTL changed during interface benchmark")
    return dict(source_digest=machine_build._digest(inputs), yosys=tool["version"], components=results,
                scope="Isolated production maps. Delays include gates only. No inter-cell wiring or placement.")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yosys",default="yosys")
    parser.add_argument("--report",type=Path,required=True)
    args = parser.parse_args()
    report = measure(args.yosys)
    args.report.parent.mkdir(exist_ok=True,parents=True)
    args.report.write_text(json.dumps(report,sort_keys=True,indent=2)+"\n")
