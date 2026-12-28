"""Exercise all compressed event symbols and the exact cross-clock read protocol."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.hardware.input_timing import CORE_STATE_WIDTHS
from shamaos.native_input_lifecycle import KEYS, STATE_WIDTHS

RTL = Path(__file__).resolve().parents[1] / "rtl"


def run_bench(directory, source, name, bench, *args):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus is required for the input protocol checks")
    tb = directory / f"{name}.sv"
    tb.write_text(bench)
    output = directory / f"{name}.vvp"
    compiled = subprocess.run(["iverilog", "-g2012", "-I", RTL, "-s", name, "-o", output,
                               RTL / source, tb], capture_output=True, text=True, timeout=30)
    assert compiled.returncode == 0, compiled.stderr
    run = subprocess.run(["vvp", output, *args], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0 and f"{name} PASS" in run.stdout, run.stdout + run.stderr


def test_all_physical_keys_controller_snapshots_and_noncanonical_acks(tmp_path):
    keys = tmp_path / "matrix.hex"
    keys.write_text("".join(f"{value:02x}\n" for value in KEYS))
    assert sum(CORE_STATE_WIDTHS.values()) == 344
    assert sum(STATE_WIDTHS.values()) == 515
    assert all(CORE_STATE_WIDTHS[f"compact_fifo[{slot}]"] == 17 for slot in range(16))
    run_bench(tmp_path, "shama_compact_input.svh", "symbols", SYMBOLS, f"+matrix={keys}")


def test_all_mailbox_slots_authorize_only_their_own_26_bits(tmp_path):
    run_bench(tmp_path, "shama_input_capture.sv", "slots", SLOTS)


SYMBOLS = r"""
module symbols;
    logic clk=0, rst=0, event_ack=0;
    logic [7:0] kb_rows=0, kb_cols=0;
    logic [9:0] controller=0;
    logic [25:0] event_ack_data=0;
    wire event_valid, input_overflow, keyboard_shift;
    wire [7:0] event_code, key_code, queued_count;
    wire [9:0] controller_latched;
    shama_input dut(.*);

    task automatic tick;
        begin #1; clk=1; #1; clk=0; end
    endtask
    task automatic sample(input [7:0] rows, cols, input [9:0] levels);
        begin
            kb_rows=rows;kb_cols=cols;controller=levels;tick();
            kb_rows=0;kb_cols=0;controller=0;tick();
            tick();
        end
    endtask
    task automatic check(input [25:0] record);
        begin
            if ({input_overflow,queued_count,event_valid,controller_latched,key_code,event_code}
                 !== {1'b0,8'd1,1'b1,record})
                $fatal(1,"wrong visible event after ACK %h expected %h",event_ack_data,record);
        end
    endtask
    task automatic consume(input [25:0] record);
        integer bit_index;
        begin
            check(record);
            for(bit_index=0;bit_index<26;bit_index=bit_index+1) begin
                event_ack=1;event_ack_data=record ^ (26'b1<<bit_index);tick();
                check(record);
                event_ack_data=record;tick(); // A held ACK gains no new credit.
                check(record);
                event_ack=0;tick();
            end
            event_ack=1;event_ack_data=record;tick();
            if(queued_count!==0 || event_valid!==0) $fatal(1,"failed to consume %h",record);
            event_ack=0;tick();
        end
    endtask

    reg [7:0] expected[0:127];
    integer i;
    string file;
    initial begin
        if (!$value$plusargs("matrix=%s",file)) $fatal(1,"missing key legend");
        $readmemh(file,expected);
        rst=1;tick();rst=0;
        // Exhaust the internal code space, including values a real key
        // cannot produce. The ACK validator also calls this decoder.
        for(i=0;i<128;i=i+1) begin
            if(dut.expand_symbol(i[6:0]) !== ((i>=16 && i<=25) ? i[15:0] :
                    {i<4,i[6:0],8'h01})) $fatal(1,"incorrect expansion of symbol %h",i);
            if(dut.universal_symbol(i[6:0]) !== (i>=22 && i<=25))
                $fatal(1,"incorrect priority of symbol %h",i);
        end
        // Every possible row mask and every possible column mask.
        for(i=0;i<256;i=i+1) begin
            sample(i[7:0],1,0);
            if (event_valid!==$onehot(i[7:0])) $fatal(1,"bad row chord %d",i);
            rst=1;tick();rst=0;
            sample(1,i[7:0],0);
            if (event_valid!==$onehot(i[7:0])) $fatal(1,"bad column chord %d",i);
            rst=1;tick();rst=0;
        end
        for(i=0;i<128;i=i+1) begin
            sample(8'd1<<i[5:3],8'd1<<i[2:0],0);
            if (i[5:0]==63) begin
                if (queued_count!==0 || keyboard_shift!==!i[6]) $fatal(1,"bad shift");
            end else consume({10'b0,expected[i],8'h01});
        end
        for(i=0;i<10;i=i+1) begin
            sample(0,0,10'd1<<i);
            consume({10'd1<<i,8'h00,8'h10+i[7:0]});
        end
        // A malformed controller ACK cannot be reinterpreted as a key.
        sample(0,0,1);
        event_ack=1;event_ack_data={10'd1,8'h10,8'h01};tick();
        check({10'd1,8'd0,8'h10});
        $display("symbols PASS");$finish;
    end
endmodule
"""


SLOTS = r"""
module slots;
    logic clk=0, queue_clk=0, rst=1;
    logic [7:0] kb_rows=0,kb_cols=0;
    logic [9:0] controller=0;
    wire [7:0] rows_out,cols_out;
    wire [9:0] controller_out;
    wire [25:0] feedback;
    wire feedback_reset,queue_reset,input_busy,capture_overflow;
    shama_input_capture dut(.*);

    // Independent indexed reference on the slow side of the toggle ring.
    // Its inputs are the producer's actual retained data and token wires.
    reg [31:0] meta, sync, received, seen=0;
    reg [25:0] sample;
    integer head, reads=0;
    always @(posedge queue_clk) begin
        if (queue_reset) begin
            meta<=0;sync<=0;received<=0;head<=0;sample<=0;
        end else begin
            meta<=dut.issued;
            sync<=meta;
            if (sync[head]!=received[head]) begin
                sample<=dut.payload[head];
                received[head]<=sync[head];
                seen[head]<=1;
                reads<=reads+1;
                head<=(head+1)%32;
            end
        end
        #1;
        if (dut.received!==received || dut.read_index!==head ||
            {controller_out,cols_out,rows_out}!==sample ||
            dut.token_meta!==meta || dut.token_sync!==sync)
            $fatal(1,"wrong capture handoff at slot %d after %d reads", head, reads);
    end

    integer n, seed=4817;
    reg [31:0] random;
    initial begin
        for (n=0;n<6000;n=n+1) begin
            random=$random(seed);
            // Deliberately vary the producer and consumer independently.
            // Long pauses fill the entire ring. Reset also crosses a pause.
            rst=(n<6 || n==1980 || n==4140);
            {controller,kb_cols,kb_rows}=random[25:0];
            #2;clk=(n<6 || rst || random[31]);
            queue_clk=(n<6 || (n%137>=60 && random[30]));
            #2;clk=0;queue_clk=0;
        end
        {controller,kb_cols,kb_rows}=26'd0;
        repeat(100) begin #2;clk=1;queue_clk=1;#2;clk=0;queue_clk=0;end
        if (seen!==32'hffffffff || reads<500 || !capture_overflow || input_busy!==0 || sample!==0)
            $fatal(1,"missing wrap, overflow or final release");
        $display("slots PASS reads=%d", reads);$finish;
    end
endmodule
"""
