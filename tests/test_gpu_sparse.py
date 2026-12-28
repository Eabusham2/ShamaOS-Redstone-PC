"""Check the production GPU's copy traffic and select its second font."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from shamaos.font5x7 import FONT5X7
from shamaos.gpu import GPUCommand, GPUOp as G, GPUReference
from test_compact_gpu_rows import rows_gpu
from test_gpu_execution import Scenario, run
from test_private_gpu_queue import private_gpu


def copy(s, words):
    return s.mark_traffic().command(G.COPY_BUFFER).command(G.FENCE).traffic_at_most(2*words)


def transactions(stdout):
    return [int(x) for x in re.findall(r"GPU VRAM TRANSACTIONS actual=(\d+)", stdout)]


def test_native_one_row_clean_and_full_copy_costs(private_gpu, tmp_path):
    s = Scenario(320, 180).seed_back(701)
    s.command(G.SWAP_BUFFER)
    copy(s, 1800).check()
    s.command(G.SET_CLIP, 5, 8, 300, 160)
    s.command(G.INVERT_PIXEL, 31, 8).command(G.INVERT_PIXEL, 32, 8)
    s.command(G.SWAP_BUFFER).command(G.SET_CURSOR, 4, 160, 1)
    copy(s, 10).read(0x3c, 1)
    copy(s, 0).read(0x3c, 1)
    s.command(G.PUSH_DIRTY).check().read(0x3c, 5)
    s.read(0x44, 5).read(0x48, 8).read(0x4c, 300).read(0x50, 160)
    # No swap before copy. Discard three unpresented rows and retain the
    # currently visible frame, including the non-destructive cursor.
    for y in (8, 97, 160):
        s.command(G.INVERT_PIXEL, 30, y)
    copy(s, 30).command(G.SWAP_BUFFER).check().read(0x3c, 0)
    s.command(G.CLEAR, 0)
    copy(s, 1800).check()
    log = run(private_gpu, tmp_path, s, depth=256, bridge=True)
    assert transactions(log) == [3600, 20, 0, 60, 3600]


@pytest.mark.parametrize("width,height", [(32,1), (32,19), (64,16), (96,17), (320,13), (37,19)])
def test_copy_handles_stalls_final_rows_and_pending_cursors(rows_gpu, tmp_path, width, height):
    s = Scenario(width, height).seed_back(197)
    words = (width * height + 31) // 32
    s.command(G.SWAP_BUFFER)
    copy(s, words)
    for y in sorted({0, min(8,height-1), height - 1}):
        s.command(G.INVERT_PIXEL, width - 1, y).command(G.SWAP_BUFFER)
        s.command(G.SET_CURSOR, 0, y, 1)
        copy(s, width//32 if width%32 == 0 else words)
        s.command(G.PUSH_DIRTY).check()
        copy(s, 0 if width%32 == 0 else words)
        s.command(G.SWAP_BUFFER).check()
    s.command(G.SCROLL, 1, 0)
    copy(s, words).check()
    run(rows_gpu, tmp_path, s, depth=3, drain_delay=12)


def test_duplicate_free_heavy_font_leaves_open_gaps():
    gpu = GPUReference(6, 8)
    gpu.execute(GPUCommand(G.SET_FONT, (1,)))
    rendered = set()
    changed = 0
    for char, rows in FONT5X7.items():
        gpu.execute(GPUCommand(G.CLEAR))
        gpu.execute(GPUCommand(G.DRAW_CHAR, (char,0,0)))
        result = gpu.back.packed()
        assert result not in rendered
        rendered.add(result)
        assert result[-1] == 0 and all(bits < 32 for bits in result)
        changed_char = False
        for y, row in enumerate(rows):
            base = f"{row:05b}"
            for x, pixel in enumerate(base):
                heavier = (x > 0 and base[x-1] == "1" and (x == 4 or base[x+1] == "0"))
                assert gpu.back.get(x, y) == (pixel == "1" or heavier)
                changed_char |= pixel == "0" and heavier
        changed += changed_char
    assert len(rendered) == 95 and changed == 91


def test_both_fonts_on_real_queue_keep_text_clip_and_status(private_gpu, tmp_path):
    s = Scenario(96, 64)
    s.resource(0, bytes(range(32,127)))
    s.command(G.SET_FONT, 1)
    for index in range(0, 95, 16):
        s.command(G.DRAW_TEXT, index, min(16,95-index), 0, index//2)
    s.command(G.DRAW_CHAR, ord("G"), 32, 48).command(G.DRAW_CHAR, ord("6"), 38, 48)
    s.command(G.SET_CLIP, 1, 3, 93, 58).command(G.SET_COLOR, 0)
    s.command(G.DRAW_TEXT, 0, 16, 0, 0)
    s.command(G.SWAP_BUFFER).command(G.FENCE).check().read(0x54, 1)
    s.command(G.SET_FONT, 0x10001).check().read(0x54, 1)
    s.command(G.SET_FONT, 0).command(G.SET_COLOR, 1).command(G.DRAW_TEXT, 56, 6, 0, 3)
    s.command(G.SWAP_BUFFER).check().read(0x54, 0)
    run(private_gpu, tmp_path, s, depth=3, bridge=True)


def test_notice_uses_regular_font_and_copy_preserves_notice(private_gpu, tmp_path):
    s = Scenario(320, 180).seed_back(314)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER).command(G.SET_FONT, 1)
    s.command(G.NOTICE, 6).check().read(0x54, 1)
    s.command(G.DRAW_CHAR, ord("G"), 12, 93).command(G.SWAP_BUFFER)
    s.command(G.SET_CURSOR, 31, 9, 3)
    copy(s, 70).check()
    s.command(G.PUSH_DIRTY).check().read(0x3c, 5)
    s.command(G.NOTICE, 0).check().read(0x54, 1)
    log = run(private_gpu, tmp_path, s, depth=7, drain_delay=13)
    assert transactions(log) == [140]


def test_copy_cycles_on_production_vram_adapter_and_reset(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus Verilog required for adapter timing")
    root = Path(__file__).resolve().parents[1]
    rtl = root / "rtl"
    exe = tmp_path / "copy.vvp"
    subprocess.run([
        "iverilog", "-g2012", "-I", rtl, "-s", "gpu_copy_latency", "-o", exe,
        rtl / "shama_flash_memory.svh", rtl / "shama_font5x7.sv", rtl / "shama_gpu.sv",
        root / "tests/rtl/gpu_copy_latency.sv",
    ], capture_output=True, check=True, timeout=20)
    result = subprocess.run(["vvp", exe], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "COPY LATENCY PASS" in result.stdout, result.stdout + result.stderr
    measurements = re.findall(r"COPY words=(\d+) cycles=(\d+)", result.stdout)
    assert [(int(words), int(cycles)) for words, cycles in measurements] == [
        (1800, 19800), (0, 181), (10, 291), (10, 290), (1800, 19800), (1800, 19800),
    ]
