"""Measure the shipped, accelerated firmware on the real CPU and GPU RTL.

This microbench begins at a prepared app loop to isolate command handling
from startup. The ordinary boot and keyboard benches remain independent.
No mapping, placement, region files or Minecraft runtime are required.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile

from shamaos.flashfs import ShamaFS
from shamaos.os_image import build_default_os_image
from shamaos.assembler import assemble
from shamaos.software_resources import software_resource_usage
from shamaos.machine_build import _sources, _digest

if __package__:
    from .compact_screen import build_compact_testbench
else:
    from compact_screen import build_compact_testbench


ROOT = Path(__file__).resolve().parents[1]


def _setup(fs, name, entry):
    program = assemble(fs.read_file(f"{name}.asm").decode())
    if program.to_bytes() != fs.read_file(f"{name}.bin"):
        raise ValueError("installed binary differs from the source")
    patch = assemble(entry.format(**{k.lstrip("."):v for k,v in program.labels.items()}))
    if len(patch.words) > program.labels[".LOOP"]:
        raise ValueError("test entry could overlap the measured loop")
    words = list(program.words)
    words[:len(patch.words)] = patch.words
    code = "\n".join(f"{'cache' if i < 1024 else 'ram'}_store.memory[{i}]=32'h{v:08x};"
                     for i,v in enumerate(words))
    return code, program.labels


def stimulus(image):
    fs=ShamaFS.deserialize(image.image)
    usage={row["app"]:row for row in software_resource_usage(image)["apps"]}
    expected=sha256(sha256(bytes(80)).digest()).digest()
    check="\n".join(f"if(ram_store.memory[{0x4050//4+i}]!==32'h{v:08x}) $fatal(1,\"digest {i}\");"
                    for i,v in enumerate(struct.unpack("<8I",expected)))
    miner,m = _setup(fs, "miner", """CALLS {SOFT_CONSTANTS}
LDIS r15 16560
CALLS {DRAW}
JMPS {LOOP}""")
    editor,e = _setup(fs, "editor", """LDIS r8 3
LDIS r11 1
LDIS r6 5
LDIS r10 1
JMPS {REDRAW}""")
    return f"""
localparam integer ORIGIN = `SHAMA_OS_FLASH >> 2;
integer job, tick=0, poll=-1, press=-1, rows=0, seen=0, first=-1;
integer paint=0, last_rows=0;
always @(posedge dut.core_clk) begin
    tick=tick+1;
    if(tick>1200000) $fatal(1,"watchdog %h",debug_pc);
    if(!dut.rst) begin
        if(debug_fault!==0 || dut.gpu_capacity_fault!==0 || input_overflow!==0)
            $fatal(1,"device fault at %h",debug_pc);
        if(dut.display_row_commit) rows=rows+1;
        if(!dut.supervisor && dut.u_cpu.state==2) begin
            if(job<3 && debug_pc=={m['.DRAW_LIVE']+1}) begin
                paint=tick;
                last_rows=rows;
            end
            if(job<3 && debug_pc=={m['.LOOP']+1}) begin
                if(poll<0) begin
                    if(rows<180) $fatal(1,"Miner did not initialize its display");
                    poll=tick; first=tick; last_rows=rows;
                end
                else if(paint!=0) begin
                    if(seen<1 || rows<=last_rows) $fatal(1,"missing scheduled redraw");
                    $display("BENCH loop %0d %0d %0d %0d %0d",job,tick-first,seen,tick-poll,rows-last_rows);
                    $finish;
                end else begin
                    seen=seen+1;
                    if(ram_store.memory['h40c0>>2]!==seen || rows!=last_rows ||
                       ram_store.memory['h40b0>>2]!==32'h31524d53 ||
                       ram_store.memory[('h40b0+252)>>2][0]!==0)
                        $fatal(1,"incoherent snapshot or unintended redraw");
                    if(seen==1) begin
                        {check}
                        $display("BENCH attempt %0d %0d",job,tick-poll);
                        $fflush();
                        if(!$test$plusargs("periodic")) $finish;
                    end
                    poll=tick;
                end
            end
            if(job==3 && debug_pc=={e['.LOOP']+1}) begin
                if(poll<0) begin
                    if(rows<180) $fatal(1,"Editor did not initialize its display");
                    poll=tick; last_rows=rows;
                end
                else if(ram_store.memory[('h2600+8)>>2]==seen+1) begin
                    if(ram_store.memory['h4000>>2][8*seen+:8]!==65+seen || rows==last_rows)
                        $fatal(1,"missing typed byte or scanout");
                    $display("BENCH key %0d %0d %0d",seen,tick-press,rows-last_rows);
                    last_rows=rows;seen=seen+1;
                    if(seen==3) $finish;
                end
            end
        end
    end
end
initial begin
    if(!$value$plusargs("job=%d",job)) $fatal(1,"missing case");
    repeat(5) @(negedge clk);
    // Only the reset entry is short-circuited. Traps, cache, all four
    // memory controllers and the full app bodies use production logic.
    flash_store.memory[ORIGIN+2]=32'h{assemble('SYS 4095').words[0]:08x};
    ram_store.memory['h2104>>2]={fs.used_bytes};
    if(job<3) begin
        {miner}
        ram_store.memory['h2100>>2]=3;
        ram_store.memory['h210c>>2]={usage['miner']['ram_bytes']};
        ram_store.memory['h2110>>2]={usage['miner']['fast_bytes']};
        ram_store.memory['h40b0>>2]=32'h31524d53;
        ram_store.memory['h40b4>>2]=1;
        ram_store.memory['h40c8>>2]=1;
        ram_store.memory['h40cc>>2]=job-1;
        // All-zero target keeps the same non-winning path through a
        // scheduled refresh. No success or persistence is measured here.
        ram_store.memory['h40d8>>2]=256;
    end else begin
        {editor}
        ram_store.memory['h2100>>2]=1;
        ram_store.memory['h210c>>2]={usage['editor']['ram_bytes']+4096};
        ram_store.memory['h214c>>2]=4096;
        ram_store.memory['h2120>>2]=2;
        ram_store.memory['h2634>>2]=3;
        ram_store.memory['h2638>>2]=63;
        ram_store.memory['h2110>>2]={usage['editor']['fast_bytes']};
        ram_store.memory['h2400>>2]=32'h58542e58;
        ram_store.memory['h2404>>2]=84;
    end
    power_switch=1; reset_button=0;
    if(job==3) begin
        wait(poll>=0);
        for(integer n=0;n<3;n=n+1) begin
            @(negedge clk);press=tick;
            kb_rows[0]=1;#18;kb_cols[n]=1;#101;kb_rows[0]=0;#18;kb_cols[n]=0;
            wait(dut.event_ack===1);
            if(dut.event_ack_data[15:0]!==16'h4101+n*256) $fatal(1,"key acknowledgment");
            wait(!dut.event_ack && seen>n);
        end
    end
end
endmodule
"""


def measure(*, periodic=False):
    before = _digest(_sources(ROOT))
    image=build_default_os_image()
    result=dict(rtl_source_digest=before, firmware_sha256=sha256(image.image).hexdigest(),
                scope="Prepared app states in RTL with real adapters, passive memory cells and a short divider",
                physical_runtime_verified=False, key_samples=[], miner={})
    with tempfile.TemporaryDirectory(prefix="shama-apps-") as work:
        binary,flash=build_compact_testbench(Path(work),stimulus(image),image)
        if _digest(_sources(ROOT))!=before:
            raise ValueError("source changed during compilation")
        for job,name in [(3,"editor"),(1,"native"),(2,"software")]:
            command=["vvp",binary,f"+job={job}",f"+flash={flash}"]
            if periodic:
                command.append("+periodic")
            run=subprocess.run(command,cwd=work,text=True,capture_output=True,timeout=900)
            if run.returncode:
                raise ValueError(run.stdout[-1200:]+run.stderr[-600:])
            for kind,numbers in re.findall(r"^BENCH (\w+) ([\d ]+)$",run.stdout,re.M):
                values=list(map(int,numbers.split()))
                if kind=="key":
                    i,cycles,rows=values
                    if i!=len(result["key_samples"]) or name!="editor":
                        raise ValueError("key sequence changed")
                    result["key_samples"].append(dict(letter=chr(65+i), core_cycles=cycles, rows=rows))
                elif kind=="attempt":
                    index,cycles=values
                    if index!=job or name in result["miner"]:
                        raise ValueError("unexpected attempt")
                    result["miner"][name]=dict(first_attempt_cycles=cycles)
                elif kind=="loop":
                    index,cycles,count,refresh,rows=values
                    if index!=job or not periodic or cycles<=refresh or count<1:
                        raise ValueError("invalid refresh window")
                    result["miner"][name].update(interval_cycles=cycles, attempts=count,
                        refresh_cycles=refresh, refresh_rows=rows, cycles_per_attempt=cycles/count)
    if (len(result["key_samples"])!=3 or set(result["miner"])!={"native","software"} or
            any(("interval_cycles" in sample)!=periodic for sample in result["miner"].values())):
        raise ValueError("timing samples incomplete")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--periodic",action="store_true",help="Include the next scheduled Miner redraw")
    args=parser.parse_args()
    print(json.dumps(measure(periodic=args.periodic),indent=2))
