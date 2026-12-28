"""Check command storage reuse and the GPU's shared buses under contention."""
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
