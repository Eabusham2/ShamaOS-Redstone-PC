"""Two-sided write timing and exact byte responses at the real adapter pins."""
from pathlib import Path
import shutil
import subprocess

import pytest


RTL = Path(__file__).resolve().parents[1] / "rtl"
pytestmark = pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),
                                reason="Icarus Verilog required for compact adapter simulation")


def run_adapter(tmp_path, bench, *options, fixtures=()):
    executable = tmp_path / "memory.vvp"
    compile_result = subprocess.run([
        "iverilog", "-g2012", "-I", RTL, "-s", bench.stem, *options,
        "-o", executable, RTL / "shama_compact_memory.svh", *fixtures, bench,
    ], capture_output=True, text=True, timeout=15)
    assert compile_result.returncode == 0, compile_result.stdout + compile_result.stderr
    result = subprocess.run(["vvp", executable], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.mark.parametrize("kind", range(4), ids=["cache", "ram", "flash", "vram"])
def test_compact_capacity_wrappers(tmp_path, kind):
    output = run_adapter(tmp_path, RTL / "tb_memory_adapter.sv", f"-Ptb_memory_adapter.KIND={kind}")
    assert f"MEMORY ADAPTER LAYERED BOUNDARIES PASS kind={kind}" in output


@pytest.mark.parametrize("word_links", (False, True), ids=("byte", "word"))
def test_each_controller_receives_the_complete_byte_address(tmp_path, word_links):
    # Check the inner ports at runtime. Testing only the outer wrappers misses
    # the Icarus 12 elaboration bug that reduced the child ports to two bits.
    bench = tmp_path / "address_widths.sv"
    lines = ["module address_widths;", "reg [31:0] address;"]
    checks = []
    for device, word_bits in (("cache", 11), ("ram", 15), ("flash", 16), ("vram", 13)):
        source = f"address[{word_bits-1}:0]" if word_links else "address"
        expected = f"{{{source}, 2'b00}}" if word_links else "address"
        width = word_bits + 2 if word_links else 32
        lines.append(f"shama_{device}_adapter {device}(.req_addr({source}));")
        checks.append(f"if ($bits({device}.u.req_addr) != {width} || {device}.u.req_addr !== {expected})"
                      f' $fatal(1, "{device} truncated address %h", address);')
    lines.extend(["initial begin", "for (integer i=0; i<32; i++) begin",
                  "address = 32'd1 << i; #1;", *checks, "end",
                  '$display("ALL ADDRESS BITS PASS");', "end", "endmodule"])
    bench.write_text("\n".join(lines) + "\n")
    options = ("-DSHAMA_WORD_LINKS",) if word_links else ()
    assert "ALL ADDRESS BITS PASS" in run_adapter(tmp_path, bench, *options)


@pytest.mark.parametrize("kind,banks", [(0,2), (1,32), (2,64), (3,8)],
                         ids=["cache", "ram", "flash", "vram"])
def test_mixed_held_requests_on_word_links(tmp_path, kind, banks):
    fixture = Path(__file__).parent / "rtl"
    output = run_adapter(tmp_path, fixture / "compact_word_stream.sv",
                         "-DSHAMA_WORD_LINKS", f"-Pcompact_word_stream.KIND={kind}",
                         fixtures=(fixture / "persistent_bank_models.sv",))
    assert f"STREAM PASS banks={banks} clocks={30*banks}" in output


def test_compact_direct_write_reset(tmp_path):
    output = run_adapter(tmp_path, RTL / "tb_memory_adapter_reset.sv")
    assert "DIRECT RESET WRITE-SUPPRESSION AND RETENTION PASS" in output


def test_compact_guarded_setup_hold_merge_and_reset(tmp_path):
    bench = tmp_path / "compact_memory_tb.sv"
    bench.write_text(BENCH)
    assert "COMPACT MEMORY SETUP HOLD MERGE BUSY RANGE RESET PASS" in run_adapter(tmp_path, bench)


BENCH = r"""
module compact_memory_tb;
    logic clk=0,rst=0,req_valid=0,req_we=0;
    logic [31:0] req_addr=0,req_wdata=0;
    logic [3:0] req_wstrb=0;
    wire req_ready,read_enable,write_commit;
    wire [31:0] req_rdata,write_data;
    wire [2:0] bank_select,row_address;
    wire [4:0] index={bank_select[2:1],row_address};
    logic [31:0] words[0:20];
    logic [31:0] selected_word=0;
    integer commits=0,i;
    time changed_at=0,ended_at=0;
    bit pulse_seen=0,ignore_return=0;
    always #5 clk=~clk;

    // Only five of the eight rows in bank 2 actually exist.
    shama_memory_adapter #(.BANK_BITS(2),.ROW_BITS(3),.BANK_COUNT(3),
        .CAPACITY_BYTES(84),.GUARDED_WRITE(1)) dut(.*);

    always @(posedge clk) begin
        // Poison the entire return of a full write, even while its read
        // enable remains high. It must never merge a late or stale byte.
        selected_word<=ignore_return ? 32'hxxxxxxxx : read_enable ? words[index] : 32'hdeadbeef;
        if(read_enable && (index>=21 || !$onehot(bank_select)))
            $fatal(1,"access outside installed storage");
        if(write_commit) begin
            if(!read_enable || rst) $fatal(1,"write outside read window");
            words[index]<=write_data;
            commits<=commits+1;
        end
    end
    always @(write_data or bank_select or row_address) begin
        if(write_commit===1 || (pulse_seen && $time-ended_at<10))
            $fatal(1,"address or data changed inside hold window");
        changed_at=$time;
    end
    always @(posedge write_commit) begin
        if($time-changed_at<10 || !read_enable || rst) $fatal(1,"write setup window");
        pulse_seen=1;
    end
    always @(negedge write_commit) if(pulse_seen) ended_at=$time;

    task automatic tick;
        begin @(posedge clk);#1;end
    endtask
    task automatic access(input bit writing,input [31:0] addr,data,
                          input [3:0] mask,input integer abort_after);
        integer start_commits,phase,final_phase,commit_phase;
        logic [31:0] old_word,merged;
        begin
            start_commits=commits;
            ignore_return=writing && (&mask);
            commit_phase=(&mask) ? 2 : 4;
            final_phase=writing ? commit_phase+2 : 3;
            old_word=words[addr>>2];merged=old_word;
            for(integer lane=0;lane<4;lane=lane+1)
                if(writing && mask[lane]) merged[lane*8+:8]=data[lane*8+:8];
            @(negedge clk);req_valid=1;req_addr=addr;req_we=writing;
            req_wdata=data;req_wstrb=mask;
            for(phase=0;phase<=final_phase;phase=phase+1) begin
                tick();
                if(index!==(addr>>2) || read_enable!==(phase>=1 && phase<final_phase) ||
                   write_commit!==(writing && phase==commit_phase) || req_ready!==(phase==final_phase))
                    $fatal(1,"wrong address or phase %0d at %0h",phase,addr);
                if((phase>=3 || (writing && &mask)) && write_data!==merged) $fatal(1,"unstable merged word");
                if(req_ready && req_rdata!==merged) $fatal(1,"incorrect reply");
                // Every input can change while the latched operation is busy.
                req_valid=phase[0];req_addr=32'hffffffff;req_we=!writing;
                req_wdata=~data;req_wstrb=~mask;
                if(phase==abort_after) begin
                    @(negedge clk);rst=1;req_valid=0;#1;
                    if({write_commit,read_enable,req_ready}!==0) $fatal(1,"late reset inhibition");
                    tick();
                    if(writing && phase==commit_phase && (index!==(addr>>2) || write_data!==merged))
                        $fatal(1,"reset moved an active write");
                    tick();rst=0;
                    if({bank_select,row_address}!==6'b001000) $fatal(1,"reset selection");
                    phase=final_phase+1;
                end
            end
            req_valid=0;tick();
            if(req_ready || read_enable || write_commit) $fatal(1,"response was not one cycle");
            if(writing && (abort_after<0 || abort_after>commit_phase)) begin
                if(words[addr>>2]!==merged || commits!=start_commits+1) $fatal(1,"bad commit");
            end else if(words[addr>>2]!==old_word || commits!=start_commits)
                $fatal(1,"unintended commit");
        end
    endtask
    task automatic reject(input [31:0] addr);
        logic [4:0] prior_index;
        begin
            prior_index=index;
            @(negedge clk);req_valid=1;req_addr=addr;req_we=1;req_wstrb=15;
            tick();
            if(!req_ready || req_rdata!==0 || read_enable || write_commit || index!==prior_index)
                $fatal(1,"invalid address reached storage");
            req_valid=0;tick();
        end
    endtask
    initial begin
        for(i=0;i<21;i=i+1) words[i]=32'h67452301+i;
        // No clock or reset edge has reached the controller yet.
        #1;if(write_commit!==0) $fatal(1,"unguarded cold commit");
        rst=1;tick();tick();rst=0;
        for(i=0;i<16;i=i+1) begin
            access(1,(i*11%21)*4+(i%4),32'haabbccdd^i,i,-1);
            access(0,(i*11%21)*4,32'hffffffff,15,-1);
        end
        access(1,83,32'h88776655,4'b1000,-1);
        reject(84);reject(95);reject(96);reject(32'hffffffff);
        for(i=0;i<=6;i=i+1) access(1,83,32'h90face00+i,4'b1011,i);
        for(i=0;i<=4;i=i+1) access(1,83,32'h1940be00+i,4'b1111,i);
        for(i=0;i<=3;i=i+1) access(0,83,32'hffffffff,15,i);
        access(1,83,32'habcd0001,15,-1);
        access(0,80,0,0,-1);
        $display("COMPACT MEMORY SETUP HOLD MERGE BUSY RANGE RESET PASS");
        $finish;
    end
endmodule
"""
