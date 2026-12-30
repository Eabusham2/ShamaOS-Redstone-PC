"""Exercise the optional exact dirty-word journal against the ordinary copy path."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.gpu import GPUOp as G
from test_gpu_execution import Scenario, run
from test_gpu_sparse import copy, transactions


ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"


def _compile(tmp_path, bench, top, slots, *params):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("GPU journal tests require Icarus")
    path = tmp_path / f"{top}-{slots}.sv"
    # Parameterize only the experimental instance. The zero case compiles
    # the unmodified packed path, with no journal declaration or storage.
    if slots:
        if top == "gpu_raster_latency":
            bench = bench.replace("shama_gpu gpu(", f"shama_gpu #(.JOURNAL_WORDS({slots})) gpu(")
        else:
            bench = bench.replace("shama_gpu #(", f"shama_gpu #(.JOURNAL_WORDS({slots}),")
    path.write_text(bench)
    binary = path.with_suffix(".vvp")
    build = subprocess.run([
        "iverilog", "-g2012", "-I", RTL, "-DSHAMA_PRIVATE_GPU_QUEUE", "-DSHAMA_GUARDED_PANEL",
        "-DSHAMA_PACKED_GPU", *(["-DSHAMA_GPU_WORD_JOURNAL"] if slots else []),
        "-s", top, *params, "-o", binary, RTL / "shama_flash_memory.svh",
        RTL / "shama_private_stacks.svh", RTL / "shama_font5x7.sv", RTL / "shama_gpu.sv",
        RTL / "shama_display_bridge.sv", RTL / "tb_private_gpu_queue.sv", path,
    ], capture_output=True, text=True, timeout=30)
    assert build.returncode == 0, build.stderr
    return binary


# Keep the existing compact adapter, commit monitor and full VRAM difference
# observations. Change only the workload following initialization.
SAMPLES = r"""
        measure("full_copy",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("clean",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("pixel",gpu.GPU_INVERT_PIXEL,77,42,0,0,0);
        measure("single",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("left",gpu.GPU_INVERT_PIXEL,0,72,0,0,0);
        measure("right",gpu.GPU_INVERT_PIXEL,319,72,0,0,0);
        measure("same_row",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("first",gpu.GPU_INVERT_PIXEL,0,0,0,0,0);
        measure("last",gpu.GPU_INVERT_PIXEL,319,179,0,0,0);
        // The final screen word is the first sparse read. It must not
        // terminate the copy while the first screen word is still queued.
        measure("opposite",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("letter",gpu.GPU_DRAW_CHAR,87,16,51,0,0);
        measure("seven",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        for(integer n=4;n<=9;n=n+1) if(n!=5 && n!=6 && n!=7) begin
            for(integer i=0;i<n;i++)
                measure($sformatf("draw%0d_%0d",n,i),gpu.GPU_INVERT_PIXEL,
                        i==n-1 ? 319 : 0,i*20,0,0,0);
            // Revisit the oldest entry at capacity, in a different bit.
            measure($sformatf("again%0d",n),gpu.GPU_INVERT_PIXEL,2,0,0,0,0);
            measure($sformatf("rows%0d",n),gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        end
        measure("fill",gpu.GPU_FILL_RECT,0,0,320,180,0);
        measure("dense",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("clear",gpu.GPU_CLEAR,0,0,0,0,0);
        measure("after_clear",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("later",gpu.GPU_INVERT_PIXEL,47,159,0,0,0);
        measure("new_epoch",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        // Reset after the address has been popped but before the write.
        measure("pending",gpu.GPU_INVERT_PIXEL,319,179,0,0,0);
        write_mmio(4,gpu.GPU_COPY_BUFFER);write_mmio(40,1);
        wait(gpu.state==gpu.ST_COPY_WRITE);
        @(negedge clk);rst=1;
        repeat(3) @(negedge clk);rst=0;
        measure("after_reset",gpu.GPU_COPY_BUFFER,0,0,0,0,0);
        measure("fence",gpu.GPU_FENCE,0,0,0,0,0);
        if(gpu.fence_count!==1) $fatal(1,"lost fence");
        $finish;
    end
endmodule
"""


def _timings(tmp_path, slots, *flags):
    source = (ROOT / "tests/rtl/gpu_raster_latency.sv").read_text()
    prefix = source[:source.index('        measure("full_copy"')]
    image = _compile(tmp_path, prefix+SAMPLES, "gpu_raster_latency", slots, *flags)
    result = subprocess.run(["vvp", image], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout[-800:] + result.stderr
    samples, changes = {}, []
    for line in result.stdout.splitlines():
        if line.startswith("RASTER "):
            _, name, clocks, reads, writes = line.split()
            samples[name] = (int(clocks), int(reads), int(writes))
        elif line.startswith("CHANGES "):
            changes.append(line)
    assert len(samples) == len(changes) and any("=" in row for row in changes)
    return samples, changes


def test_journal_capacity_costs_and_complete_adapter_results(tmp_path):
    reference, expected = _timings(tmp_path, 0)
    distinct = {"single": 1, "same_row": 2, "opposite": 2, "rows4": 4,
                "seven": 7, "rows8": 8, "rows9": 9, "new_epoch": 1}
    assert reference["single"] == (193, 1, 1)
    assert reference["same_row"] == (292, 10, 10)
    assert reference["opposite"] == (401, 20, 20)
    assert reference["rows8"] == (1062, 80, 80)
    assert reference["full_copy"] == reference["after_clear"] == reference["after_reset"] == (19801, 1800, 1800)
    assert reference["dense"] == (19981, 1800, 1800)
    assert reference["clean"] == (1, 0, 0)
    for slots in (2, 4, 8):
        samples, changes = _timings(tmp_path, slots)
        assert samples.keys() == reference.keys() and changes == expected
        for name, original in reference.items():
            words = distinct.get(name)
            if words and words <= slots:
                assert samples[name] == (1+11*words, words, words), (slots, name)
            else:
                assert samples[name] == original, (slots, name)
            if words or name in ("full_copy", "dense", "clean", "after_clear", "after_reset"):
                print(f"{slots} slots, {name} clocks/reads/writes {original} -> {samples[name]}")


# Independently reconstruct the differences from the actual VRAM port.
# A sparse copy must touch each distinct word exactly once. Dense and
# overflow copies may include other words, but cannot omit a dirty one.
MONITOR = r"""
    wire [7:0] queue_row_address;
    wire [127:0] queue_write_data,queue_selected_word;
    wire queue_write_commit;
    queue_test_banks banks(.*);
    reg [FRAME_WORDS-1:0] differences, seen;
    reg copying, exact;
    integer count, word_index, pending_word;
    always @(posedge clk) begin
        if(rst) begin differences='1;count=FRAME_WORDS;copying=0;end
        else begin
            word_index=vram_addr/4;
            if(word_index>=FRAME_WORDS) word_index=word_index-FRAME_WORDS;
            if(dut.state==dut.ST_DISPATCH && dut.cur_op==dut.GPU_COPY_BUFFER) begin
                copying=1;seen=0;pending_word=-1;
                exact=(WIDTH%32==0 && WIDTH>32 && count<=dut.JOURNAL_WORDS);
            end
            if(dut.state==dut.ST_DISPATCH && dut.cur_op==dut.GPU_SCROLL) begin
                differences='1;count=FRAME_WORDS;
            end
            if(copying && vram_valid && vram_addr>=8*FRAME_WORDS)
                $fatal(1,"copy addressed a resource window");
            if(vram_valid && vram_ready && vram_addr<8*FRAME_WORDS) begin
                if(copying) begin
                    if((vram_addr>=4*FRAME_WORDS)!==(dut.front_sel^vram_we))
                        $fatal(1,"wrong copy direction");
                    if(vram_we) begin
                        if(word_index!=pending_word) $fatal(1,"write without matching read");
                        pending_word=-1;
                    end else begin
                        if(pending_word!=-1 || seen[word_index] || (exact && !differences[word_index]))
                            $fatal(1,"duplicate or clean read at %d",word_index);
                        seen[word_index]=1;pending_word=word_index;
                    end
                end else if(vram_we && !differences[word_index]) begin
                    differences[word_index]=1;count=count+1;
                end
            end
            if(copying && dut.state==dut.ST_IDLE) begin
                if(pending_word!=-1 || (differences & ~seen)!=='0) $fatal(1,"missed dirty words");
                copying=0;differences=0;count=0;
            end
        end
    end
"""


@pytest.mark.parametrize("width,height,slots", [(320, 180, 8), (96, 23, 3), (37, 13, 4)])
def test_dirty_words_under_stalls_swaps_and_overlays(tmp_path, width, height, slots):
    source = (RTL / "tb_gpu_cases.sv").read_text().replace("    shama_gpu #(", MONITOR+"    shama_gpu #(", 1)
    top = "tb_gpu_cases"
    image = _compile(tmp_path, source, top, slots, f"-P{top}.WIDTH={width}", f"-P{top}.HEIGHT={height}",
                     f"-P{top}.QUEUE_DEPTH=7", f"-P{top}.USE_UPRIGHT_BRIDGE=1")
    words = (width*height+31)//32
    s = Scenario(width, height).seed_back(523)
    s.resource(252, b"WORD").select_sprite_page(31).resource(1020, b"tail", sprite=True)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER)
    for x,y in ((1,0), (30,0), (width-1,0), (width-1,height-1)):
        s.command(G.INVERT_PIXEL, x, y)
    s.command(G.SWAP_BUFFER).command(G.SWAP_BUFFER).command(G.SET_CURSOR, 31, 3, 1)
    copy(s, 3 if width%32==0 else words).command(G.PUSH_DIRTY).check()
    s.command(G.NOTICE, 7).command(G.DRAW_CHAR, 87, 30, 3)
    s.command(G.SWAP_BUFFER).command(G.COPY_BUFFER).check()
    s.command(G.NOTICE, 0).command(G.BLIT, 1020, 30, 4, 4, 1)
    s.command(G.COPY_BUFFER).command(G.SCROLL, 1, 1).command(G.COPY_BUFFER).check()
    s.command(G.INVERT_PIXEL, width-1, height-1).command(G.SWAP_BUFFER)
    copy(s, 1 if width%32==0 else words).command(G.FENCE).check()
    s.read(0x4fc, int.from_bytes(b"WORD", "little")).read(0xbfc, int.from_bytes(b"tail", "little"))
    log = run(lambda *args: image, tmp_path, s, depth=7, bridge=True)
    assert transactions(log) == ([6,2] if width%32==0 else [2*words,2*words])
