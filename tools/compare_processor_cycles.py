"""Repeat the opt-in CPU and GPU cycle comparisons with a local Git reference.

Run from the checkout with the project test dependencies and Icarus installed.
Only the four named source files are read from the earlier commit. Both sides
use the same generated headers and the same simulated devices.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"
BENCH = ROOT / "tests/rtl"
EVIDENCE = ROOT / "docs/evidence"
BASE = "8daaf8b1fe5af0b0e5928259e2c6ee92c461933b"


def previous(file, expected):
    raw = subprocess.check_output(["git", "show", f"{BASE}:rtl/{file}"], cwd=ROOT)
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"unexpected baseline for {file}")
    return raw.decode("utf-8")


def compile_bench(path, top, *sources, options=()):
    result = subprocess.run(["iverilog", "-g2012", "-I", RTL, "-s", top, *options,
                             "-o", path, *sources], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr[-3000:])
    return path


def compare_cpu(folder):
    report = json.loads((EVIDENCE/"cpu-paths.json").read_bytes())
    ref = report["sources"]["previous"]
    if report["base"] != BASE:
        raise ValueError("wrong processor reference")
    # Rename all three compression modules as well as their instantiations.
    old = previous("sha256_compress.sv", ref["sha256_compress.sv"])
    old += "\n" + previous("shama_cpu.sv", ref["shama_cpu.sv"])
    old = old.replace("sha256_", "previous_sha256_").replace("module shama_cpu (", "module previous_cpu (")
    ref_file = folder/"previous_cpu.sv"
    ref_file.write_text(old)
    binary = compile_bench(folder/"cpu.vvp", "compare_machines", RTL/"shama_flash_params.svh",
                           ref_file, RTL/"sha256_compress.sv", RTL/"shama_cpu.sv", BENCH/"compare_cpu.sv",
                           options=("-DSHAMA_FLASH_OS", "-DSHAMA_PRIVATE_STACKS", "-DSHAMA_COMPACT_ARITHMETIC"))
    result = subprocess.run(["vvp", binary], capture_output=True, text=True, timeout=200)
    if result.returncode or f"CPU matched {report['cycle_comparison']['edges']} clocks" not in result.stdout:
        raise RuntimeError(result.stdout + result.stderr)
    print(result.stdout.splitlines()[0], flush=True)


def compare_gpu(folder):
    # Use the existing pixel checker in addition to comparing pins on each edge.
    sys.path[:0] = [str(ROOT/"src"), str(ROOT/"tests")]
    from test_gpu_execution import G, Scenario, run

    report = json.loads((EVIDENCE/"gpu-paths.json").read_bytes())
    if report["baseline"] != BASE:
        raise ValueError("wrong graphics reference")
    old = previous("shama_gpu.sv", report["before"]["source_sha256"])
    ref_file = folder/"gold_gpu.sv"
    ref_file.write_text(old.replace("module shama_gpu #", "module gold_gpu #"))
    # The two versions share one unchanged font module definition.
    reference_font = subprocess.check_output(["git", "show", f"{BASE}:rtl/shama_font5x7.sv"], cwd=ROOT)
    if reference_font != (RTL/"shama_font5x7.sv").read_bytes():
        raise ValueError("a different reference font needs its own module")
    harness = (RTL/"tb_gpu_cases.sv").read_text()
    anchor = "    shama_gpu #("
    if harness.count(anchor) != 1:
        raise ValueError("GPU bench must instantiate one device")
    test = folder/"graphics.sv"
    test.write_text(harness.replace(anchor, (BENCH/"compare_gpu.svh").read_text() + anchor))

    def build(width, height, depth, bridge):
        top = "tb_gpu_cases"
        args = ("-DSHAMA_PRIVATE_GPU_QUEUE", "-DSHAMA_GUARDED_PANEL",
                f"-P{top}.WIDTH={width}", f"-P{top}.HEIGHT={height}",
                f"-P{top}.QUEUE_DEPTH={depth}", f"-P{top}.USE_UPRIGHT_BRIDGE={int(bridge)}")
        return compile_bench(folder/"gpu.vvp", top, RTL/"shama_private_stacks.svh",
                             RTL/"shama_font5x7.sv", ref_file, RTL/"shama_gpu.sv",
                             RTL/"shama_display_bridge.sv", RTL/"tb_private_gpu_queue.sv",
                             test, options=args)

    for case in report["pair_test"]["cases"]:
        width, height, depth = case["width"], case["height"], case["queue"]
        s = Scenario(width, height).seed_back(123)
        s.command(G.NOP).command(G.SET_PIXEL, 1, 2).command(G.CLEAR_PIXEL, 2, 3).command(G.INVERT_PIXEL, 3, 5)
        s.command(G.READ_PIXEL, 5, 7).command(G.SET_CLIP, 0x80000000, -200, 0x7fffffff, 10)
        s.command(G.LINE, -41, -1, 13, 7).command(G.CIRCLE, 2, 3, 6).command(G.CLEAR, 1)
        s.command(G.RECT, -3, 2, 4096, 4).command(G.FILL_RECT, 1, -1, width, 3).command(G.SET_FONT, 0)
        s.command(G.RESET_CLIP).command(G.SET_COLOR, 1).command(G.SET_FONT, 1)
        s.resource(253, b"GPU").resource(1004, bytes(range(20)), sprite=True)
        s.command(G.DRAW_TEXT, 253, 3, -2, -3).command(G.DRAW_CHAR, ord("Z"), 29, 3)
        s.command(G.BLIT, 1004, 4, 5, 5, 4).command(G.SPRITE, 1016, 1, 7, 4, 2)
        s.command(G.SET_CURSOR, width-1, height-1, 1).command(G.SWAP_BUFFER)
        s.command(G.COPY_BUFFER).command(G.SCROLL, 1, 0).command(G.SCROLL, -1, -1)
        s.command(G.SET_CURSOR, 30, 3, 3).command(G.PUSH_DIRTY).command(G.FENCE).check()
        s.command(G.NOTICE, 0x84).check().command(G.NOTICE, 0).check()
        s.command(G.DRAW_TEXT, 255, 2, 0, 0).check().capacity_status(True, acknowledge=True)
        s.command(G.SET_PIXEL, 7, 3).command(G.FENCE)
        output = run(build, folder, s, depth=depth, bridge=True, drain_delay=17)
        count = re.search(r"paired cycles=(\d+)", output)
        if not count or int(count.group(1)) != case["edges"]:
            raise RuntimeError(output)
        print(f"GPU {width}x{height}, {depth} commands matched {case['edges']} clocks", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="shama-pairs-") as work:
        compare_cpu(Path(work))
        compare_gpu(Path(work))
