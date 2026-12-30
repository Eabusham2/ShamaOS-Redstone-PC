"""Balanced GPU transfers and queue pins under stalls, resets and wrapped commands."""
from functools import lru_cache
import subprocess

import pytest

from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run
from test_gpu_sparse import copy, transactions
from test_gpu_shared_dispatch import _prove, _section
from test_gpu_word_journal import RTL, _compile, _timings
from test_private_gpu_queue import packed_gpu, private_gpu


SELECTIVE = "-DSHAMA_GPU_SELECTIVE_COPY"


@pytest.fixture(scope="module")
def selected_gpu(tmp_path_factory):
    source = (RTL / "tb_gpu_cases.sv").read_text().replace("    shama_gpu #(", """
    wire [7:0] queue_row_address;
    wire [127:0] queue_write_data,queue_selected_word;
    wire queue_write_commit;
    queue_test_banks banks(.*);
    shama_gpu #(""", 1)

    @lru_cache(None)
    def build(width, height, depth, bridge):
        directory = tmp_path_factory.mktemp("selective-gpu")
        top = "tb_gpu_cases"
        return _compile(directory, source, top, 0, SELECTIVE,
                        f"-P{top}.WIDTH={width}", f"-P{top}.HEIGHT={height}",
                        f"-P{top}.QUEUE_DEPTH={depth}", f"-P{top}.USE_UPRIGHT_BRIDGE={int(bridge)}")

    return build


@pytest.mark.parametrize("depth", [1, 16, 48, 255, 256])
def test_striped_clip_tags_and_shared_argument_pins(packed_gpu, depth):
    # Fill every slot with alternating clip and cursor commands. Sample
    # payloads on accepted reads, inject a capacity fault and reset during
    # each phase of a write. Nonmultiples of 16 use addressed tags.
    binary = packed_gpu(None, None, depth)
    result = subprocess.run(["vvp", binary], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"PRIVATE GPU QUEUE PASS depth={depth} " in result.stdout


def test_compact_adapter_selective_cycles_and_every_changed_word(tmp_path):
    bounded, before = _timings(tmp_path, 0)
    selective, after = _timings(tmp_path, 0, SELECTIVE)
    assert before == after and bounded.keys() == selective.keys()
    for name in bounded:
        assert all(x <= y for x, y in zip(selective[name], bounded[name], strict=True)), name
    assert selective["single"] == (40, 1, 1)
    assert selective["same_row"] == (51, 2, 2)
    assert selective["opposite"] == (53, 2, 2)
    assert selective["seven"] == (106, 7, 7)
    assert selective["rows8"] == (288, 14, 14)
    assert selective["rows9"] == (325, 16, 16)
    assert selective["dense"] == (19981, 1800, 1800)
    assert selective["after_reset"] == selective["after_clear"] == (19801, 1800, 1800)
    assert selective["new_epoch"] == (40, 1, 1)
    assert selective["clean"] == (1, 0, 0)

    # The optional eight-word stack can coexist with the production
    # selector. Its overflow must use the current masks, not stale bounds.
    journal, again = _timings(tmp_path, 8, SELECTIVE)
    assert again == before
    assert journal["rows8"] == (89, 8, 8)
    assert journal["rows9"] == selective["rows9"]


@pytest.mark.parametrize("width,height", [(96, 1), (96, 15), (96, 16), (96, 17), (96, 31), (320, 180)])
def test_sparse_rows_slot_reuse_page_boundaries_and_mask_overflow(selected_gpu, tmp_path, width, height):
    s = Scenario(width, height).seed_back(302)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER)
    rows = list(dict.fromkeys([height-1, 0, height//2, 1, height-2, height//2+1])) if height > 1 else [0]
    # Issue the last screen word first. Revisit the same two tagged rows,
    # skip the interior of both rows and exercise a third distinct set.
    for y in rows[:3]:
        for x in (width-1, width-2, 0):
            s.command(G.INVERT_PIXEL, x, y)
    if height > 1:
        s.command(G.INVERT_PIXEL, 33, rows[2])
    s.command(G.SWAP_BUFFER).command(G.SWAP_BUFFER)
    exact = 2*min(3, len(rows)) + (height > 1)
    copy(s, exact).check()
    # Both independent sets must survive extra rows. Later rows share
    # two nonadjacent columns. Every changed word in every row matters.
    for i, y in enumerate(rows):
        x = 33 if i < 2 else width-1 if i % 2 else 0
        s.command(G.INVERT_PIXEL, x, y)
    count = 1 if height == 1 else 2 + 2*(len(rows)-2)
    s.command(G.SWAP_BUFFER)
    copy(s, count).check()
    copy(s, 0).check()
    s.command(G.SCROLL, 1, -1)
    copy(s, width*height//32).command(G.FENCE).check()
    result = run(selected_gpu, tmp_path, s, depth=16, bridge=True)
    assert transactions(result) == [2*exact, 2*count, 0, width*height//16]


def test_notice_mask_cursor_edges_and_private_framebuffer(selected_gpu, tmp_path):
    s = Scenario(320, 180).seed_back(731)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER)
    s.command(G.SET_FONT, 1).command(G.SET_COLOR, 0).command(G.SET_CLIP, 23, 17, 1, 1)
    # Words 1..8 are completely covered. Only edge words 0 and 9 need
    # the underlying pixels, even when an active cursor straddles them.
    for x, reason in ((31, 6), (287, 0x82), (295, 7), (24, 0)):
        s.command(G.SET_CURSOR, x, 57, 1)
        s.mark_traffic().command(G.NOTICE, reason).traffic_at_most(144 if reason else 720).check()
    result = run(selected_gpu, tmp_path, s, depth=256, drain_delay=31)
    assert transactions(result) == [144, 144, 144, 720]


def test_stationary_cursor_history_and_cross_word_inversion(selected_gpu, tmp_path):
    s = Scenario(96, 35).seed_back(612).command(G.SWAP_BUFFER)
    for i, x in enumerate((0, 1, 29, 30, 31, 32, 33, 63, 64, 95)):
        s.command(G.SET_CURSOR, x, (i*7) % 35, 1).command(G.PUSH_DIRTY).check()
        s.command(G.SET_CURSOR, x, (i*7+2) % 35, 3).command(G.PUSH_DIRTY).check()
    for y in (-2, 0, 1, 7, 15, 16, 18, 31, 32, 34, 35, 36):
        s.command(G.SET_CURSOR, 31, y, 1)
    s.command(G.COPY_BUFFER).command(G.PUSH_DIRTY).check()
    s.command(G.SET_CURSOR, 32, 16, 1).command(G.PUSH_DIRTY).check()
    s.command(G.SET_CURSOR, 0, 0, 0).command(G.PUSH_DIRTY).command(G.FENCE).check()
    run(selected_gpu, tmp_path, s, depth=16, bridge=True)


def test_streaming_points_capture_destination_before_advancing(selected_gpu, tmp_path):
    # Interleave writes to an open word, clips ending inside that word,
    # transparent tails, backwards line steps, and direct aligned stores.
    # All addresses are checked by the stalled-bus monitor. The independent
    # oracle checks the two images and the panel after each group.
    s = Scenario(96, 31).seed_back(317)
    s.resource(0, bytes([0, 1, 3, 4, 6, 7, 0, 0])*128, sprite=True)
    for i, x in enumerate((-3998, -31, -2, 0, 1, 31, 32, 33, 62, 63, 93, 94)):
        s.command(G.SET_COLOR, i & 1).command(G.SET_CLIP, i, 1, 95-i, 29)
        s.command(G.FILL_RECT, x, i, 4096 if i == 0 else 94, 2)
        s.command(G.RECT, x, i, 66, 5)
        s.command(G.SPRITE, i % 4, x, i+2, 73, 3).command(G.BLIT, 511, x, i+9, 37, 2)
        s.command(G.LINE, 95, 30-i, 0, 30-2*i)
        s.command(G.CIRCLE, 32, 2*i, i)
        s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER).check()
    s.command(G.RESET_CLIP).command(G.FENCE).check()
    run(selected_gpu, tmp_path, s, depth=16, drain_delay=19)


@pytest.mark.parametrize("depth", [16, 48, 256])
def test_striped_tag_read_launch_and_write_for_arbitrary_counts(tmp_path, depth):
    # Start from arbitrary contents. Check the entire tag bank after
    # one write and the prefetched tag against a flat index on read.
    source = (RTL / "shama_native_cells.svh").read_text() + """
`define SHAMA_PACKED_GPU
module verify(input clk,rst,input [7:0] q_head,q_tail,input [8:0] q_count,input submit,launch,
              input [128:0] submitted, output mismatch);
""" + f"    localparam integer QUEUE_DEPTH={depth};\n" + """
    logic [QUEUE_DEPTH-1:0] queue_tags;
    wire queue_start_read=launch && !rst && q_head<QUEUE_DEPTH && q_count>0 && q_count<=QUEUE_DEPTH;
    wire push_event=submit && q_tail<QUEUE_DEPTH;
    wire mmio_ready=!rst && !queue_start_read;
    wire push_accept=push_event && mmio_ready;
""" + _section("    localparam integer TAG_GROUPS", "`else") + """
    reg [QUEUE_DEPTH-1:0] next_tags;
    wire [7:0] newer=q_count-1'b1;
    reg valid,saved;
    always @(posedge clk) begin
        valid<=queue_start_read;
        saved<=queue_tags[{newer[7:4],q_head[3:0]}];
        for(integer i=0;i<QUEUE_DEPTH;i++)
            next_tags[i]<=push_accept && q_tail[3:0]==i%16 ?
                           (i<16 ? submitted[128] : queue_tags[i-16]) : queue_tags[i];
    end
    assign mismatch=(valid && saved!=read_tag) || next_tags!=queue_tags;
endmodule
"""
    _prove(tmp_path, source, sequential=True)


def test_arbitrary_sparse_write_cannot_lose_an_earlier_word(tmp_path):
    # Tap the real generated mask storage. The watched row is arbitrary.
    # Any previously recorded bit must still be offered on the next
    # lookup, including when both row tags were already occupied. The
    # same property covers a simultaneous mark on that row. Check the
    # priority encoder independently against the lowest set bit.
    body = _section("    wire [COLUMN_BITS-1:0] copy_start_column;", "`ifdef SHAMA_GPU_WORD_JOURNAL")
    probes = {
        "wire [SETS-1:0] enable_mark =": """
        wire [KEYS-1:0] prev_hit;
        for(genvar k=0;k<KEYS;k++)
            assign prev_hit[k]=used[k] && tag[k*Y_BITS+:Y_BITS]==watch;
        wire [SETS-1:0] watching = {!(|prev_hit) && (&used),prev_hit};
        wire [SETS-1:0] enable_mark =""",
        "assign candidates[c]": """
            assign observed[c]=|(touched & watching);
            assign candidates[c]""",
        "assign copy_last_column=!(|candidates);": """
        assign copy_last_column=!(|candidates);
        assign offered=candidates;
        assign onehot=first;""",
    }
    for marker, probe in probes.items():
        assert body.count(marker) == 1
        body = body.replace(marker, probe)
    source = (RTL / "shama_native_cells.svh").read_text() + """
`define SHAMA_PRIVATE_GPU_QUEUE
module verify(input clk,rst,input [4:0] state,input [7:0] pix_y,push_row,watch,
              input [3:0] pix_column,push_word_column,input ready,output mismatch);
    localparam integer ROW_GROUPS=12,Y_BITS=8,COLUMN_BITS=4,ROW_WORDS=10;
    localparam [4:0] ST_COPY_FIND=31, ST_PIXEL_WRITE=4;
    localparam bit SELECTIVE_COPY=1;
    wire mark_pixel = state==ST_PIXEL_WRITE && ready && !rst;
    wire all_rows = 0, copy_done = 0;
    wire [ROW_GROUPS-1:0] dirty_high=0,dirty_select=0;
    wire [ROW_WORDS-1:0] observed,offered,onehot;
""" + body + """
    reg valid;
    reg [7:0] old_watch;
    reg [9:0] expected;
    always @(posedge clk) begin
        valid<=!rst;
        old_watch<=watch;
        expected<=observed | ((mark_pixel && watch==pix_y && pix_column<10) ? (10'b1<<pix_column) : 10'b0);
    end
    wire reading = state==ST_COPY_FIND && push_row==old_watch;
    wire lost = valid && reading && (expected & ~offered)!=0;
    wire bad_next = (|offered) && (onehot!=(offered & -offered) || onehot!=(10'b1<<copy_start_column));
    assign mismatch=lost || bad_next || (copy_last_column && |offered);
endmodule
"""
    _prove(tmp_path, source, sequential=True)
