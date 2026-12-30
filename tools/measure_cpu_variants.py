"""Compare CPU instruction boundaries and optional isolated ABC data maps.

Run with project test dependencies. Icarus traces committed side effects
and the state entering each instruction. The mapping comparison uses the
same flash headers, SHA datapath and packed templates on both sides.
"""
from __future__ import annotations

import argparse
from collections import Counter
from functools import cache
from hashlib import sha256
from itertools import zip_longest
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from test_cpu_pipeline import HOT, _compile, _run

VARIANTS = {
    "reference": (),
    "forward": ("BYPASS",),
    "flags": ("FLAG_HINTS",),
    "loop": ("LOOP_EXIT",),
    "return": ("RETURN",),
    "balanced": ("BALANCED",),
    "sliced": ("SLICED",),
    "balanced_sliced": ("BALANCED", "SLICED"),
    "pla": ("PLA",),
    "balanced_pla": ("BALANCED", "PLA"),
    "sha_lanes": ("SHA_LANES",),
    "sha_ports": ("SHA_PORTS",),
    "sha_both": ("SHA_LANES", "SHA_PORTS"),
    "instruction": ("BALANCED", "INSTRUCTION_PAIRS"),
    "data": ("BALANCED", "DATA_PAIRS"),
    "both": ("BALANCED", "INSTRUCTION_PAIRS", "DATA_PAIRS"),
}

PROGRAMS = {
    "independent": HOT,
    "dependent": """
        LDIS R4 64
      .again
        INC R1
        ADD R2 R1 R4
        XOR R3 R2 R1
        MOV R1 R3
        DEC R4
        BRS.NE .again
        HLT
    """,
    "stable_flags": """
        LDIS R4 64
      .again
        INC R1
        LDIS R2 7
        BRS.NE .next
        HLT
      .next
        DEC R4
        BRS.NE .again
        HLT
    """,
    "calls": """
        LDIS R4 64
      .again
        CALLS .fn
        DEC R4
        BRS.NE .again
        HLT
      .fn
        INC R1
        RET
    """,
    "multiply": """
        LDIS R4 5
        LDIS R1 3
      .again
        MUL R1 R1 R4
        DEC R4
        BRS.NE .again
        HLT
    """,
    "code_conflict": """
        LDIS R4 32
        JMPS .body
      .head
        INC R1
        JMPS .body
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
      .body
        DEC R4
        BRS.NE .head
        HLT
    """,
    "adjacent": """
        LDIS R1 0x3000
        LDIS R4 32
      .again
        LDW R2 R1 0
        LDW R3 R1 4
        ADDIS R1 8
        DEC R4
        BRS.NE .again
        HLT
    """,
    "repeated": """
        LDIS R1 0x3000
        LDIS R4 64
      .again
        LDW R2 R1 0
        LDW R3 R1 4
        DEC R4
        BRS.NE .again
        HLT
    """,
}


def build(work, options=(), *, cpu=RTL / "shama_cpu.sv"):
    work.mkdir(parents=True, exist_ok=True)
    flags = ["-DSHAMA_CPU_TRACE", *("-DSHAMA_CPU_" + name for name in options)]
    _compile(work, cpu, options=flags)
    return work


def trace(work, program, **options):
    *state, metrics = _run(work, program, **options)
    lines = (work / "retire.log").read_text().splitlines()
    if not lines or not any(row.startswith("I ") for row in lines):
        raise ValueError("empty retirement trace")
    return (state, lines), metrics


def compare(expected, observed, label):
    base, old = expected
    trial, new = observed
    for index, (a, b) in enumerate(zip_longest(old, new)):
        if a != b:
            raise ValueError(f"{label} differs at event {index}\nreference {a}\nvariant   {b}")
    if base != trial:
        raise ValueError(f"{label} differs at halt\nreference {base}\nvariant   {trial}")


def map_core(work, cpu, options, yosys):
    from shamaos.synthesis import synthesize_json

    unit = work / "unit.sv"
    defines = ["SHAMA_FLASH_OS", "SHAMA_COMPACT_ARITHMETIC", "SHAMA_PRIVATE_STACKS",
               *("SHAMA_CPU_" + name for name in options)]
    unit.write_text("".join(f"`define {name}\n" for name in defines) +
                    '`include "shama_flash_params.svh"\n' + cpu.read_text())
    out = synthesize_json([RTL / "sha256_compress.sv", unit], top="shama_cpu",
                          output_json=work / "map.json", mapping_mode="abc-data", yosys=yosys)
    return mapped_metrics(json.loads(out.read_bytes())["modules"]["shama_cpu"])


def mapped_metrics(raw, *, compounds=False):
    from shamaos.compact_data import compact_data
    from shamaos.hardware.logic import normalize_cell_type, template_for
    from shamaos.hardware.register_timing import _GATE
    from shamaos.model import Vec3
    from shamaos.synthesis import _expand_sequential_cells

    module, _ = compact_data(raw, wide=True, compounds=compounds)
    _expand_sequential_cells(module)
    kinds, sinks = Counter(), Counter()
    nodes, ends = {}, []
    for cell in module["cells"].values():
        kind = normalize_cell_type(cell["type"])
        kinds[kind] += 1
        pins = cell["connections"]
        if kind == "DFF":
            ends.extend(pins["D"])
            sinks.update(pins["D"])
        else:
            inputs = [bits[0] for pin, bits in pins.items()
                      if pin != "Y" and isinstance(bits[0], int)]
            nodes[pins["Y"][0]] = (kind, inputs)
            sinks.update(inputs)
    for port in module["ports"].values():
        if port["direction"] == "output":
            ends.extend(port["bits"])
            sinks.update(port["bits"])

    @cache
    def delay(bit):
        if bit not in nodes:
            return 0
        kind, inputs = nodes[bit]
        return _GATE[kind] + max(map(delay, inputs), default=0)

    blocks = sum(count * sum(1 for _ in template_for(kind, narrow=True, packed=True)
                             .emitter(Vec3(0, 0, 0), ""))
                 for kind, count in kinds.items())
    return dict(mapped_cells=len(raw["cells"]), folded_cells=sum(kinds.values()),
                registers=kinds["DFF"], packed_template_blocks=blocks,
                max_gate_ticks=max(map(delay, ends)),
                max_data_fanout=max(n for b, n in sinks.items() if isinstance(b, int)))


def run(work, variants, *, base=None, stall=4, yosys=None):
    current = RTL / "shama_cpu.sv"
    versions = {}
    if base:
        old = work / "previous.sv"
        revision = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options",
                                            base + "^{commit}"], cwd=ROOT, text=True).strip()
        old.write_bytes(subprocess.check_output(["git", "show", f"{revision}:rtl/shama_cpu.sv"], cwd=ROOT))
        versions["original"] = (old, ())
    for name in ("reference", *variants):
        versions[name] = (current, VARIANTS[name])
    runs, expected = {}, {}
    for name, (unit, options) in versions.items():
        directory = build(work / name, options, cpu=unit)
        row = dict(source_sha256=sha256(unit.read_bytes()).hexdigest(),
                   defines=["SHAMA_CPU_" + key for key in options], workloads={})
        for case, program in PROGRAMS.items():
            observed, metrics = trace(directory, program, stall=stall)
            if observed[0][2]:
                raise ValueError(f"unexpected fault on {case} for {name}")
            if case in expected:
                compare(expected[case], observed, f"{name} {case}")
            else:
                expected[case] = observed
            schedule = {"reference": "original", "sliced": "reference",
                        "pla": "reference", "balanced_pla": "balanced",
                        "balanced_sliced": "balanced", "sha_lanes": "reference",
                        "sha_ports": "reference", "sha_both": "reference"}.get(name)
            if schedule in runs and metrics != runs[schedule]["workloads"][case]:
                raise ValueError(f"{name} changed the {schedule} schedule on {case}")
            row["workloads"][case] = metrics
        if yosys:
            row["map"] = map_core(directory, unit, options, yosys)
            (directory / "map.json").unlink()
        runs[name] = row
    inputs = ("shama_boot_params.svh", "shama_flash_params.svh", "sha256_compress.sv",
              "shama_native_cells.svh", "shama_alu_slices.svh", "shama_control_pla.svh")
    report = dict(variants=runs, wait_clocks=stall, rtl_sha256={
        name: sha256((RTL/name).read_bytes()).hexdigest() for name in inputs}, compared_events={
        case: len(events) for case, (_, events) in expected.items()},
        scope="Icarus processor only. Template totals and combinational delays exclude placement, "
              "routes, clock distribution, setup and hold. No Minecraft timing or world generation.")
    if base:
        report["original_revision"] = revision
    if yosys:
        report["yosys"] = subprocess.check_output([yosys, "-V"], text=True).strip()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=tuple(VARIANTS), action="append")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--base", help="optional local Git revision of rtl/shama_cpu.sv")
    parser.add_argument("--stall", type=int, default=4)
    parser.add_argument("--yosys", help="also synthesize with this Yosys executable")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.stall < 0:
        parser.error("wait clocks must be nonnegative")
    with TemporaryDirectory(prefix="shama-cpu-") as folder:
        result = run(Path(folder), VARIANTS if args.all else args.variant or ["balanced"],
                     base=args.base, stall=args.stall, yosys=args.yosys)
    payload = json.dumps(result, indent=2) + "\n"
    if args.report:
        args.report.write_text(payload)
    else:
        print(payload, end="")
