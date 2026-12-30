"""Compare packed and scalar drawing to the same pixel oracle under stalls."""
from pathlib import Path
import random
import shutil
import subprocess

import pytest

from shamaos.font5x7 import FONT5X7
from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run
from test_gpu_sparse import copy, transactions
from test_private_gpu_queue import packed_gpu, private_gpu

ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"


def _measure(tmp_path, mode):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus required for GPU timing")
    binary = tmp_path / f"latency-{mode}.vvp"
    result = subprocess.run([
        "iverilog", "-g2012", "-I", RTL, "-DSHAMA_PRIVATE_GPU_QUEUE", "-DSHAMA_GUARDED_PANEL",
        *(["-DSHAMA_PACKED_GPU"] if mode!="reference" else []),
        *(["-DSHAMA_SERIAL_GPU_PRODUCT"] if mode=="serial" else []),
        "-s", "gpu_raster_latency", "-o", binary, RTL / "shama_flash_memory.svh",
        RTL / "shama_private_stacks.svh", RTL / "shama_font5x7.sv", RTL / "shama_gpu.sv",
        RTL / "tb_private_gpu_queue.sv", ROOT / "tests/rtl/gpu_raster_latency.sv",
    ], text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    result = subprocess.run(["vvp", binary], text=True, capture_output=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    samples, changes = {}, []
    for line in result.stdout.splitlines():
        if line.startswith("RASTER "):
            _, name, clocks, reads, writes = line.split()
            samples[name] = (int(clocks), int(reads), int(writes))
        elif line.startswith("CHANGES "):
            changes.append(line)
    assert len(changes) == len(samples) and any("=" in row for row in changes)
    return samples, changes


def test_compact_adapter_cycles_and_every_changed_vram_word(tmp_path):
    scalar, previous = _measure(tmp_path, "reference")
    packed, current = _measure(tmp_path, "packed")
    serial, smaller = _measure(tmp_path, "serial")
    assert current == smaller == previous
    assert scalar.keys() == packed.keys() == serial.keys()
    print("\nCommand           Reference clocks/R/W          Packed clocks/R/W             Serial clocks/R/W")
    for name, sample in scalar.items():
        print(f"{name:17} {str(sample):29} {str(packed[name]):29} {serial[name]}")
        assert all(a <= b for a, b in zip(packed[name], sample, strict=True)), name
        assert serial[name][1:] == packed[name][1:]
        # At most two extra nine-edge products, even when the entire
        # visible bounding box consists of one rejected point.
        assert packed[name][0] <= serial[name][0] <= packed[name][0]+18
    assert scalar["corner"] == packed["corner"] == (3, 0, 0)
    assert packed["edge_ring"][2] > 0 and packed["right_ring"][2] > 0
    # Include dispatch in every sample, including serial-product setup.
    assert scalar["full_copy"] == packed["full_copy"] == (19801, 1800, 1800)
    assert scalar["one_word"] == (292, 10, 10)
    assert packed["one_word"] == (193, 1, 1)
    assert packed["glyph"] == (92, 7, 7)
    assert packed["split"] == (183, 14, 14)
    assert packed["clean"] == (1, 0, 0)
    # The packed engine advances the primitive as it issues a point.
    # Subsequent lanes in an open word consume a single edge apiece.
    assert packed["blit"] == (665, 72, 8)
    assert packed["sprite"] == (285, 31, 5)
    assert packed["word_fill"] == (8, 0, 1)
    assert packed["edge_fill"] == (456, 10, 15)
    assert packed["horizontal"] == (431, 10, 10)
    assert packed["circle"] == (9423, 260, 260)
    for name in ("glyph", "text", "blit", "sprite", "edge_fill", "horizontal", "shallow"):
        assert 2*packed[name][0] <= scalar[name][0], name
    for name in ("circle", "split", "one_word"):
        assert packed[name][0] < scalar[name][0], name


def test_shallow_lines_end_runs_on_direction_row_clip_and_word_edges(packed_gpu, tmp_path):
    s = Scenario(96, 37).seed_back(19)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER)
    for i, (x, y, end_x, end_y) in enumerate([
        (-20, 1, 115, 1), (95, 2, 0, 2), (0, 3, 95, 5), (97, 4, -7, 7),
        (31, 9, 32, 9), (64, 10, 63, 10), (41, 11, 41, 11), (39, 31, 10, 12),
        (10, 12, 39, 31), (-4096, 31, 4096, 32), (4096, 31, -4096, 32),
    ]):
        s.command(G.SET_CLIP, 2, 1, 92, 32).command(G.SET_COLOR, i % 2)
        s.command(G.LINE, x, y, end_x, end_y).check()
        s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER).check()
    s.command(G.FENCE).check()
    run(packed_gpu, tmp_path, s, depth=3, bridge=True)


@pytest.mark.parametrize("font", [0, 1])
def test_every_glyph_alignment_clip_and_crossing_word(packed_gpu, tmp_path, font):
    s = Scenario(96, 16).seed_back(321)
    s.resource(252, b"W69G").command(G.SET_FONT, font)
    # Check each fragment against its own destination word. Two pixels
    # in the same word cost one RMW and transparent rows cost nothing.
    expected = []
    for x in range(32):
        s.command(G.SET_COLOR, x & 1).mark_traffic().command(G.DRAW_CHAR, ord("W"), x, 0)
        words = set()
        for y, row in enumerate(FONT5X7[ord("W")]):
            if font:
                row |= (row >> 1) & ~(row << 1)
            for col in range(5):
                if row & (16 >> col):
                    words.add((y, (x+col)//32))
        expected.append(2*len(words))
        s.traffic_at_most(expected[-1]).check()
        s.command(G.SET_CLIP, 31, 8, 33, 13)
        s.command(G.DRAW_CHAR, ord("A"), 28+x%5, 7).check().command(G.RESET_CLIP)
    s.command(G.SET_CLIP, -9, -1, 0x7fffffff, 15)
    for x in (-4, -2, 28, 30, 61, 93):
        s.command(G.DRAW_TEXT, 252, 4, x, -2).check()
    s.command(G.SET_CLIP, 45, 0, 21, 15).mark_traffic()
    s.command(G.DRAW_CHAR, ord("W"), 24, 0).traffic_at_most(0)
    s.command(G.SWAP_BUFFER).command(G.FENCE).check()
    result = run(packed_gpu, tmp_path, s, depth=3, bridge=True)
    assert transactions(result) == [*expected, 0]


@pytest.mark.parametrize("width", [37, 96])
def test_source_words_span_rows_and_transparent_tails(packed_gpu, tmp_path, width):
    s = Scenario(width, 17).seed_back(901)
    rng = random.Random(7363)
    for page in (0, *range(16, 32)):
        s.select_sprite_page(page)
        image = bytearray(rng.randbytes(1024))
        # Force runs that end in transparent bytes, including a whole word.
        image[16:68] = b"\xfe" * 52
        s.resource(0, image, sprite=True)
        for op in (G.BLIT, G.SPRITE):
            for src, x, y, w, h in ((page%4, -3, -1, 35, 4), (3, 31, 4, 33, 3),
                                     (1023, 32, 8, 1, 1), (956, 18, 10, 17, 4)):
                s.command(G.SET_COLOR, (page+x) & 1)
                s.command(G.SET_CLIP, 1, 0, width-3, 15).command(op, src, x, y, w, h).check()
        s.command(G.RESET_CLIP)
    s.command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(packed_gpu, tmp_path, s, depth=7, bridge=True)


def test_packed_blit_sprite_and_unaligned_fill_traffic(packed_gpu, tmp_path):
    s = Scenario(96, 12).seed_back(879)
    s.resource(0, bytes(range(256)), sprite=True)
    s.mark_traffic().command(G.BLIT, 0, 32, 0, 32, 8).traffic_at_most(64+16).check()
    s.mark_traffic().command(G.SPRITE, 3, 31, 8, 33, 3).traffic_at_most(26+12).check()
    s.resource(3, b"\x80"*99, sprite=True)
    s.mark_traffic().command(G.SPRITE, 3, 31, 8, 33, 3).traffic_at_most(26).check()
    # Two partial words plus one full word per row.
    s.mark_traffic().command(G.FILL_RECT, 1, 3, 94, 5).traffic_at_most(25).check()
    s.command(G.SET_CLIP, 31, 0, 64, 11).command(G.SET_COLOR, 0)
    s.command(G.FILL_RECT, -21, 0, 100, 10).command(G.RECT, 31, -1, 34, 12).check()
    s.command(G.SWAP_BUFFER).command(G.FENCE).check()
    log = run(packed_gpu, tmp_path, s, depth=3, drain_delay=17)
    # The middle sprite row starts on an even (transparent) source byte.
    assert transactions(log) == [80, 36, 26, 25]


def test_dirty_extents_survive_swaps_pending_overlays_and_fences(packed_gpu, tmp_path):
    s = Scenario(320, 180).seed_back(412)
    s.command(G.SWAP_BUFFER)
    copy(s, 1800)
    for x, y in ((66, 0), (74, 179), (194, 60)):
        s.command(G.INVERT_PIXEL, x, y)
    s.command(G.SWAP_BUFFER).command(G.SWAP_BUFFER).command(G.NOTICE, 7).check()
    s.command(G.SET_CURSOR, 31, 3, 1)
    # Union of word columns 2 through 6 on the three changed rows.
    copy(s, 15).check().command(G.PUSH_DIRTY).read(0x5c, 7)
    s.command(G.NOTICE, 0).command(G.INVERT_PIXEL, 319, 179).command(G.SWAP_BUFFER)
    copy(s, 1).check()
    copy(s, 0).command(G.FENCE).check()
    result = run(packed_gpu, tmp_path, s, depth=256, bridge=True)
    assert transactions(result) == [3600, 30, 2, 0]


def test_shared_product_clipped_circles_and_invalid_dma(packed_gpu, tmp_path):
    s = Scenario(64, 19).seed_back(4231)
    s.resource(0, random.Random(676).randbytes(1024), sprite=True)
    for radius in (0, 1, 2, 7, 31, 255, 511, 512):
        for x, y in ((0, 0), (-radius, 1), (32, radius), (radius, 16), (0, -radius)):
            s.command(G.SET_COLOR, int((x+y) % 2 == 0)).command(G.CIRCLE, x, y, radius)
        s.command(G.BLIT, 1, 29, -1, 31, 33).check().capacity_status(False)
    for w, h in ((2, 512), (8, 128), (32, 32), (1024, 1), (1, 1024)):
        s.command(G.SPRITE, 0, -3, 11, w, h).check()
        s.mark_traffic().command(G.BLIT, 1, 0, 0, w, h).traffic_at_most(0)
        s.check().capacity_status(True, acknowledge=True)
    s.command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(packed_gpu, tmp_path, s, depth=1, drain_delay=16)
