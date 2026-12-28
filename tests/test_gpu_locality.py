"""Check command storage reuse and the GPU's shared buses under contention."""
from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run
from test_private_gpu_queue import private_gpu


@pytest.mark.parametrize("width, depth", [(37, 1), (96, 17)])
def test_traversal_keeps_full_mmio_arguments_and_queued_words(private_gpu, tmp_path, width, depth):
    s = Scenario(width, 17).seed_back(524)
    clip = (0x80000000, 0xffeecc99, 0x7fffffff, 0x54321111)
    cursor = (0x7fff8123, 0xffff0001, 0x7ffffffd)
    s.resource(253, b"x?!").resource(1016, b"\x00\x01" * 4, sprite=True)
    s.command(G.SET_CLIP, *clip).command(G.SET_CURSOR, *cursor)
    # Both line directions need the signed endpoints after dispatch.
    # Circles then reuse the error field for a wider signed margin.
    s.command(G.LINE, -4096, 0, 4096, 15).command(G.CIRCLE, -511, 6, 512)
    s.command(G.LINE, 4096, -4096, -4096, 4096).command(G.CIRCLE, 511, 4, 512)
    s.command(G.RECT, -4095, -4095, 4096, 4096)
    s.command(G.BLIT, 1016, width - 3, 3, 4, 2)
    args = (253, 3, -2, 2, 0xffffffff, 0xc0011234, 0x80000000, 0x5555aaaa)
    s.command(G.DRAW_TEXT, *args).check()
    for i, value in enumerate(args):
        s.read(8 + 4 * i, value)
    for i, value in enumerate(clip):
        s.read(0x44 + 4 * i, value)
    s.read(0x34, cursor[0]).read(0x38, cursor[1]).read(0x40, 1)
    s.command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(private_gpu, tmp_path, s, depth=depth, bridge=True)


def test_vram_port_switches_streams_and_preserves_mmio_decoding(private_gpu, tmp_path):
    s = Scenario(96, 9).seed_back(701)
    sprite = b"\x01\xfe\x03\xfc"
    s.resource(252, b"End!").resource(1020, sprite, sprite=True)
    for shift in (31, -33, 1, -1):
        s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER)
        s.command(G.SCROLL, shift, 0).command(G.DRAW_TEXT, 252, 4, 1, -1)
        s.command(G.SPRITE, 1020, 92, 8, 4, 1).command(G.INVERT_PIXEL, 63, 8)
        # A direct read waits for all older requests, including pixel
        # writes. It must not switch an in-flight transfer to staging.
        s.read(0xbfc, int.from_bytes(sprite, "little"))
        s.read(0x4fc, int.from_bytes(b"End!", "little"))
        s.command(G.READ_PIXEL, 63, 8).check().read(0x2c, s.gpu.readback)
        s.command(G.FENCE).check().read(0x2c, s.gpu.fence_count).read(0x30, s.gpu.fence_count)
        for addr in (0x29, 0x60, 0x7c, 0x80, 0xbc, 0x3fc, 0xc00):
            s.read(addr, 0)
    run(private_gpu, tmp_path, s, depth=3, direct_stall=True, drain_delay=9)


@pytest.mark.parametrize("height", [1, 5, 13, 29, 180])
def test_private_row_groups_keep_cursor_moves_across_copy_and_reset_clip(private_gpu, tmp_path, height):
    # Exercise an unpaired final row, group boundaries and centers outside
    # both edges. Copy clears differences only, even with a cursor pending.
    s = Scenario(32, height).seed_back(180)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER)
    s.command(G.SET_CLIP, 0x80000000, -1, 0x7fffffff, height - 1)
    for y in sorted({0, height - 1, height // 2, *range(7, height, 8)}):
        s.command(G.INVERT_PIXEL, 31, y)
    s.command(G.SET_CURSOR, 0x7fffffff, -2, 1)
    s.command(G.SET_CURSOR, 31, height + 1, 3).command(G.SWAP_BUFFER).check()
    s.command(G.SET_CURSOR, 31, height - 1, 1).command(G.COPY_BUFFER)
    s.command(G.SET_CURSOR, 1, 0x80000000, 1).command(G.RESET_CLIP)
    s.command(G.PUSH_DIRTY).check().command(G.SWAP_BUFFER).check()
    s.read(0x44, 0).read(0x48, 0).read(0x4c, 31).read(0x50, height - 1)
    s.read(0x34, 1).read(0x38, 0x80000000)
    s.command(G.CLEAR, 1).command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(private_gpu, tmp_path, s, depth=3, drain_delay=17)


def test_native_dirty_and_register_pairs_have_local_controls(tmp_path):
    yosys = shutil.which("yosys", path=str(Path(sys.executable).parent)) or shutil.which("yosys")
    if not yosys:
        pytest.skip("Yosys required to inspect the native GPU wiring")
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / "gpu.json"
    script = ("read_verilog -sv -defer -I rtl -DSHAMA_PRIVATE_GPU_QUEUE "
              "rtl/shama_native_cells.svh rtl/shama_font5x7.sv rtl/shama_gpu.sv; "
              "hierarchy -check -top shama_gpu; proc; opt -fast; check -assert; "
              f'write_json "{output}"')
    subprocess.run([yosys, "-Qq", "-p", script], cwd=root, check=True, timeout=30)
    gpu = json.loads(output.read_bytes())["modules"]["shama_gpu"]
    nets = {k: v["bits"] for k, v in gpu["netnames"].items()}
    cells = gpu["cells"].values()
    buffered = {c["connections"]["Y"][0] for c in cells if c["type"] == "BUF"}
    pairs = Counter(tuple(c["connections"][pin][0] for pin in "ABCD")
                    for c in cells if c["type"] == "AO22")
    for signal in ("keep_dirty", "keep_center", "shift_center"):
        assert len(set(nets[signal])) == 12
        assert set(nets[signal]) <= buffered
    dirty, columns = nets["buffer_diff_rows"], nets["dirty_column"]
    for i in range(0, 180, 2):
        assert pairs[dirty[i], columns[i % 16], dirty[i + 1], columns[i % 16 + 1]] == 1
    for i, bit in enumerate(dirty):
        assert pairs[bit, nets["keep_dirty"][i // 16], nets["dirty_high"][i // 16],
                     nets["row_low"][i % 16]] == 1
    data, select = nets["response_data"], nets["response_select"]
    for i in range(0, 16, 2):
        for lane in range(32):
            assert pairs[data[32*i+lane], select[i], data[32*(i+1)+lane], select[i+1]] == 1


@pytest.mark.parametrize("width,height", [(37,23), (320,180)])
def test_sprite_pages_are_independent_and_cannot_change_under_a_queued_draw(private_gpu, tmp_path, width, height):
    s = Scenario(width, height)
    s.read(0x60, 0).resource(252, b"TAG!")
    pages = [0, *range(16, 32)]
    for i, page in enumerate(pages):
        s.select_sprite_page(page).read(0x60, page)
        s.resource(0, bytes((page, 2, 4, 8)), sprite=True)
        s.resource(1020, bytes((page, 0, 1, 0)), sprite=True)
        s.resource(1023, bytes((page ^ 1,)), sprite=True)
    for i, page in enumerate(reversed(pages)):
        s.select_sprite_page(page)
        s.select_sprite_page(31-page, strobes=14).read(0x60, page)
        s.read(0x800, 0x08040200 | page)
        s.read(0xbfc, ((page ^ 1) << 24) | (1 << 16) | page)
        # Alternate even and odd source bytes. The next selector write
        # must leave both of the outstanding blits on the original page.
        s.command(G.BLIT, 1020, 1, i, 4, 1).command(G.SPRITE, 1023, 6, i, 1, 1)
    s.select_sprite_page(0).read(0x4fc, int.from_bytes(b"TAG!", "little"))
    s.command(G.SWAP_BUFFER).command(G.FENCE).check()
    s.select_sprite_page(31).command(G.BLIT, 1023, 0, 0, 2, 1).check()
    s.capacity_status(True, acknowledge=True).select_sprite_page(15).read(0x60, 0)
    s.read(0x800, 0x08040200)
    run(private_gpu, tmp_path, s, depth=3, drain_delay=13)
