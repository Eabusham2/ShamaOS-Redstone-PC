"""Exercise the shared raster registers and grouped row decoder under stalls."""
from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run
from test_private_gpu_queue import private_gpu


def test_staging_counter_reaches_both_endpoints_and_restarts(private_gpu, tmp_path):
    s = Scenario(64, 19).seed_back(25)
    text = b" " * 247 + b"qA9W?@jZ!"
    sprite = bytes([0, 1, 0, 0, 1, 0, 1, 1])
    s.resource(0, text).resource(1016, sprite, sprite=True)
    # Exercise all 256 bytes, bringing just the final glyphs on screen.
    # The last staging address must not wrap when reaching the endpoint.
    s.command(G.DRAW_TEXT, 0, 256, -247 * 6, 2)
    s.command(G.BLIT, 1016, 56, 11, 8, 1)
    s.command(G.CIRCLE, -1, 7, 6).command(G.LINE, 61, 18, -7, -4)
    s.command(G.DRAW_CHAR, ord('!'), 59, 0)
    s.command(G.SPRITE, 1017, -1, 17, 7, 1)
    s.command(G.DRAW_TEXT, 253, 3, 12, 12)
    s.read(0x4fc, int.from_bytes(text[-4:], 'little'))
    s.read(0xbfc, int.from_bytes(sprite[-4:], 'little'))
    s.command(G.SWAP_BUFFER).command(G.FENCE).check().capacity_status(False)
    run(private_gpu, tmp_path, s, depth=3, bridge=True, direct_stall=True)


def test_skipped_scroll_words_cannot_leak_previous_data(private_gpu, tmp_path):
    s = Scenario(32, 1).command(G.CLEAR, 1).command(G.SWAP_BUFFER)
    for shift in range(1, 32):
        for direction in (-1, 1):
            # One frame word forces a missing neighbor on every shift.
            # Prime both temporary words with ones to expose stale lanes.
            s.command(G.COPY_BUFFER).command(G.FILL_RECT, 0, 0, 32, 1)
            s.mark_traffic().command(G.SCROLL, direction * shift, 0)
            s.traffic_at_most(2).check()
    run(private_gpu, tmp_path, s, depth=1)


def test_dirty_rows_across_partial_groups_and_cursor_edges(private_gpu, tmp_path):
    # 35 rows form four full groups of eight and a short final group.
    s = Scenario(64, 35).command(G.PUSH_DIRTY).command(G.COPY_BUFFER)
    for row in (0, 7, 8, 15, 16, 23, 24, 31, 32, 34):
        s.command(G.INVERT_PIXEL, 45, row)
    s.command(G.SET_CURSOR, 2, -2, 1).command(G.SET_CURSOR, 9, 36, 1)
    s.command(G.SWAP_BUFFER).check().command(G.SWAP_BUFFER).check()
    s.command(G.COPY_BUFFER).command(G.SWAP_BUFFER).check()
    s.command(G.SCROLL, 0, 1).command(G.SWAP_BUFFER).command(G.FENCE).check()
    run(private_gpu, tmp_path, s, depth=7, drain_delay=23)
