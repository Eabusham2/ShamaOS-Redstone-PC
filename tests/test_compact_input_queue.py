"""Check all visible and stored bits of the core-clock event queue at every edge."""
from pathlib import Path
import random
import shutil
import subprocess

import pytest

from shamaos.native_input_lifecycle import InputQueue, universal


RTL = Path(__file__).resolve().parents[1] / "rtl"
BENCH = r"""
module compact_queue_tb;
    parameter integer DEPTH=16;
    logic clk=0,rst,event_ack;
    logic [7:0] kb_rows,kb_cols;
    logic [9:0] controller;
    logic [25:0] event_ack_data;
    wire event_valid,keyboard_shift,input_overflow;
    wire [7:0] event_code,key_code,queued_count;
    wire [9:0] controller_latched;
    shama_input #(.FIFO_DEPTH(DEPTH)) dut(.*);

    localparam BASE=37+26*DEPTH, WIDTH=BASE+54+DEPTH;
    wire [WIDTH-1:0] observed;
    assign observed[36:0]={keyboard_shift,queued_count,input_overflow,controller_latched,key_code,event_code,event_valid};
    for(genvar i=0;i<DEPTH;i=i+1) assign observed[37+26*i+:26]=dut.fifo[i];
    assign observed[WIDTH-1:BASE]={dut.prev_event_ack,dut.prev_controller,dut.prev_cols,
                                   dut.prev_rows,dut.count_storage,dut.capture_epoch};
    integer file,edges=0;
    reg [53:0] pins;
    reg [WIDTH-1:0] expected;
    string path;
    initial begin
        if(!$value$plusargs("vectors=%s",path)) $fatal(1,"missing vectors");
        file=$fopen(path,"r");
        if(!file) $fatal(1,"missing queue trace");
        while(!$feof(file)) begin
            if($fscanf(file,"%h %h\n",pins,expected)!=2) $fatal(1,"incomplete queue trace");
            {rst,kb_rows,kb_cols,controller,event_ack,event_ack_data}=pins;
            #1;clk=1;#1;
            if(observed!==expected)
                $fatal(1,"depth=%d edge=%d pins=%h got=%h expected=%h",DEPTH,edges,pins,observed,expected);
            clk=0;#1;
            edges=edges+1;
        end
        $display("QUEUE PASS %0d",edges);
        $finish;
    end
endmodule
"""


def vectors(path, depth):
    queue = InputQueue(depth)
    previous = 0
    occupancy = set()
    with path.open("w") as out:
        def edge(rows=0, cols=0, controller=0, *, ack=False, data=0, reset=False):
            nonlocal previous
            # Controls have a capture epoch. ACK is already registered by
            # services, so use this edge's payload with last edge's inputs.
            queue.edge(reset=reset, rows=previous & 255, cols=(previous >> 8) & 255,
                       controller=previous >> 16, ack=ack, payload=data)
            previous = 0 if reset else rows | cols << 8 | controller << 16
            words = queue.records
            n = len(words)
            occupancy.add(n)
            front = next((w for w in words if universal(w)), words[0] if words else previous & 0x3ff0000)
            public = (int(queue.shift) << 36 | n << 28 | int(queue.overflow) << 27 |
                      front << 1 | bool(words))
            packed = sum(w << (26 * i) for i, w in enumerate(words))
            history = (queue.prev_rows | queue.prev_cols << 8 | queue.prev_controller << 16 |
                       int(queue.prev_ack) << 26)
            state = ((history << (depth + 1) | ((1 << n) ^ 1)) << 26) | previous
            observed = ((state << (depth * 26) | packed) << 37) | public
            pins = (int(reset) << 53 | rows << 45 | cols << 37 | controller << 27 |
                    int(ack) << 26 | data)
            out.write(f"{pins:x} {observed:x}\n")

        def fill(n, mixed=False):
            edge(reset=True)
            for i in range(n):
                if mixed and i % 2:
                    edge(controller=1 << (6 + i % 4))
                else:
                    edge(1, 1 << (i % 8))
                edge()
            assert len(queue.records) == n

        # All eleven simultaneous arrivals at every starting occupancy.
        # Stalling the reader must keep the visible event and its snapshot.
        for n in range(depth + 1):
            fill(n)
            edge(1, 4, 0x3ff)
            edge()
            edge()

        # A matching ACK can remove a record other than the head. Exercise
        # both relative orders of ACK and eviction, and a changed held ACK.
        for mask in range(16):
            fill(depth, mixed=True)
            payload = queue.records[mask % depth]
            edge(1, 2, (mask << 6) | 0x30)
            edge(ack=True, data=payload)
            edge(ack=True, data=queue.records[0])
            edge(ack=True, data=payload)
            edge()

        # Equal key records on both sides of another key distinguish removing
        # the first match from removing all duplicates or the newest match.
        edge(reset=True)
        for col in (1, 2, 1):
            edge(1, col)
            edge()
        for bit in range(26):
            edge(ack=True, data=0x4101 ^ (1 << bit))
            edge()
        edge(ack=True, data=0x4101)
        edge(ack=True, data=0x4201)
        edge()
        edge(ack=True, data=0x4201)
        edge(reset=True, ack=True, data=0x4101, controller=0x3ff)

        if depth == 16:
            for controller in range(1024):
                edge(reset=True)
                edge(1, 1, controller)
                edge()

        rng = random.Random(0x4817 + depth)
        for _ in range(400):
            rows, cols = rng.choice([(0, 0), (128, 128), (3, 3),
                                      (1 << rng.randrange(8), 1 << rng.randrange(8))])
            payload = rng.choice([*queue.records, rng.getrandbits(26)])
            edge(rows, cols, rng.randrange(1024), ack=bool(rng.randrange(2)), data=payload,
                 reset=rng.randrange(61) == 0)
        edge()
        edge(reset=True)
    assert occupancy == set(range(depth + 1))
    return queue.edges


def replay(directory, depth, source):
    bench = directory / "compact_queue.sv"
    binary = directory / "queue.vvp"
    path = directory / "queue.hex"
    bench.write_text(BENCH)
    length = vectors(path, depth)
    compiled = subprocess.run([
        "iverilog", "-g2012", "-I", RTL, "-s", "compact_queue_tb", f"-Pcompact_queue_tb.DEPTH={depth}",
        "-o", binary, source, bench,
    ], text=True, capture_output=True, timeout=15)
    assert compiled.returncode == 0, compiled.stderr
    run = subprocess.run(["vvp", binary, f"+vectors={path}"], text=True, capture_output=True, timeout=15)
    assert run.returncode == 0 and f"QUEUE PASS {length}" in run.stdout, run.stdout + run.stderr
    return length


@pytest.mark.parametrize("depth", range(1, 17))
def test_core_input_queue_matches_every_record_and_observation(tmp_path, depth):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("input FIFO traces require Icarus")
    replay(tmp_path, depth, RTL / "shama_compact_input.svh")
