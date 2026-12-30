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
from shamaos.machine_spec import CACHE_BYTES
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
    if len(words) * 4 > CACHE_BYTES:
        raise ValueError("prepared executable exceeds the physical cache")
    # Prepare the same two physical copies produced by a supervisor load.
    code = "\n".join(f"{bank}_store.memory[{i}]=32'h{v:08x};"
                     for i,v in enumerate(words) for bank in ("cache", "ram"))
    return code, program.labels


# Save only strobed panel data. The short divider changes the elapsed period
# count but leaves the displayed numerator and the full 64-bit format intact.
DASHBOARD = r"""
reg [319:0] frame [0:179];
integer frame_file;
always @(posedge dut.core_clk) if (!dut.rst && dut.display_row_commit) begin
    if (dut.display_row_index >= 180 ||
        dut.display_row_select !== (180'b1 << dut.display_row_index) ||
        (^dut.display_row_data) === 1'bx)
        $fatal(1,"invalid live display row");
    frame[dut.display_row_index] <= dut.display_row_data ^ {320{dut.display_row_index[0]}};
end
task automatic capture_dashboard;
    begin
        frame_file=$fopen("live.hex","w");
        if (!frame_file) $fatal(1,"cannot open panel sample");
        for(integer j=0;j<180;j++) $fdisplay(frame_file,"%080h",frame[j]);
        $fclose(frame_file);
        $display("DASH %0d %0d %0d %0d",shown_nonce,shown_cost,shown_periods,shown_total);
    end
endtask
"""


def stimulus(image, *, capture=False):
    fs=ShamaFS.deserialize(image.image)
    usage={row["app"]:row for row in software_resource_usage(image)["apps"]}
    expected=sha256(sha256(bytes(80)).digest()).digest()
    check="\n".join(f"if(ram_store.memory[{0x4050//4+i}]!==32'h{v:08x}) $fatal(1,\"digest {i}\");"
                    for i,v in enumerate(struct.unpack("<8I",expected)))
    miner,m = _setup(fs, "miner", """LDIS r15 16560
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
integer paint=0, last_rows=0, queued=0, concurrent=0, completed=0, started=0;
reg [31:0] shown_nonce,shown_cost;
reg [63:0] shown_periods,shown_total;
{DASHBOARD if capture else ""}
always @(posedge dut.core_clk) begin
    tick=tick+1;
    if(tick>1200000) $fatal(1,"watchdog %h",debug_pc);
    if(!dut.rst) begin
        if(debug_fault!==0 || dut.gpu_capacity_fault!==0 || input_overflow!==0)
            $fatal(1,"device fault at %h",debug_pc);
        if(dut.display_row_commit) rows=rows+1;
        if(queued!=0) begin
            // Count only work which is demonstrably concurrent with the GPU.
            if(dut.gpu_busy) begin
                if(!dut.supervisor && dut.u_cpu.state==2) begin
                    if(debug_pc=={m['.HASH_ONCE']+1}) started=started+1;
                    if(debug_pc=={m['.LOOP']+1}) completed=completed+1;
                    if(job==2 && debug_pc>={m['.SOFT_SHA256']+1}) concurrent=concurrent+1;
                end
                if(job==1 && dut.sha_busy) concurrent=concurrent+1;
            end else begin
                if(rows<=last_rows || concurrent==0 || started==0 || (job==1 && completed==0))
                    $fatal(1,"no independent GPU and Miner progress");
                $display("BENCH loop %0d %0d %0d %0d %0d",job,queued-first,seen,queued-poll,rows-last_rows);
                $display("BENCH overlap %0d %0d %0d %0d %0d",job,tick-queued,started,completed,concurrent);
                {"if(job==1) capture_dashboard();" if capture else ""}
                $finish;
            end
        end else if(!dut.supervisor && dut.u_cpu.state==2) begin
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
                    if(seen<1 || !dut.gpu_busy || rows!=last_rows) $fatal(1,"redraw blocked the miner");
                    // Snapshot the numbers the GPU will show. The CPU may
                    // advance by many nonces before the last row is visible.
                    queued=tick;
                    shown_nonce=ram_store.memory[('h40b0+12)>>2];
                    shown_cost=ram_store.memory[('h40b0+112)>>2];
                    shown_periods={{ram_store.memory[('h40b0+248)>>2],ram_store.memory[('h40b0+232)>>2]}};
                    shown_total={{ram_store.memory[('h40b0+124)>>2],ram_store.memory[('h40b0+120)>>2]}};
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


def measure(*, periodic=False, dashboard=None, balanced=False, journal=False):
    if dashboard is not None:
        periodic = True
    before = _digest(_sources(ROOT))
    image=build_default_os_image()
    result=dict(rtl_source_digest=before, firmware_sha256=sha256(image.image).hexdigest(),
                architecture="journal" if journal else "balanced" if balanced else "reference",
                scope="Prepared app states in RTL with real adapters, passive memory cells and a short divider",
                physical_runtime_verified=False, key_samples=[], miner={})
    with tempfile.TemporaryDirectory(prefix="shama-apps-") as work:
        binary,flash=build_compact_testbench(Path(work),stimulus(image, capture=dashboard is not None),
                                             image, balanced=balanced,journal=journal)
        if _digest(_sources(ROOT))!=before:
            raise ValueError("source changed during compilation")
        for job,name in [(3,"editor"),(1,"native"),(2,"software")]:
            command=["vvp",binary,f"+job={job}",f"+flash={flash}"]
            if periodic:
                command.append("+periodic")
            run=subprocess.run(command,cwd=work,text=True,capture_output=True,timeout=900)
            if run.returncode:
                raise ValueError(run.stdout[-1200:]+run.stderr[-600:])
            if job==1 and dashboard is not None:
                folder = Path(work)
                record = dashboard_record(folder, run.stdout, image, before)
                record["architecture"] = result["architecture"]
                dashboard.mkdir(exist_ok=True, parents=True)
                for filename in ("live.hex", "live.png"):
                    (dashboard/filename).write_bytes((folder/filename).read_bytes())
                (dashboard/"live.json").write_text(json.dumps(record, indent=2)+"\n")
            for kind,numbers in re.findall(r"^BENCH (\w+) ([\d ]+)$",run.stdout,re.M):
                values=list(map(int,numbers.split()))
                if kind=="key":
                    i,cycles,rows=values
                    if i!=len(result["key_samples"]) or name!="editor":
                        raise ValueError("key sequence changed")
                    result["key_samples"].append(dict(letter=chr(65+i), core_cycles=cycles, rows=rows))
                elif kind=="overlap":
                    index,delivery,started,completed,concurrent=values
                    if index!=job or not periodic or not 0<concurrent<=delivery or not 0<=completed<=started:
                        raise ValueError("invalid display overlap")
                    result["miner"][name].update(background_cycles=delivery, started_during_draw=started,
                        completed_during_draw=completed, concurrent_sha_cycles=concurrent)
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
            any((key in sample)!=periodic for sample in result["miner"].values()
                for key in ("interval_cycles", "background_cycles"))):
        raise ValueError("timing samples incomplete")
    return result


def check_dashboard(path, record):
    """Read the displayed nonce, digest, status and period counters independently."""
    if __package__:
        from .check_rtl_pixels import check_line, screen_data
    else:
        from check_rtl_pixels import check_line, screen_data

    nonce, attempts = record["nonce"], record["attempts"]
    period, total = record["last_raw_periods"], record["total_raw_periods"]
    if (not 0 < period <= total < 1 << 64 or not 0 <= nonce < 1 << 32
            or attempts != nonce+1 or record["refresh_rows"] != 42):
        raise ValueError("invalid nonce, timing sample or refresh")
    header = bytes(76) + nonce.to_bytes(4, "little")
    digest = sha256(sha256(header).digest()).hexdigest().upper()
    expected = {
        44: f"G00000000 N{nonce:08X} A{attempts:016X}",
        56: "H " + digest[:32], 68: "H " + digest[32:],
        80: "T " + "0"*32, 92: "T " + "0"*32,
        104: "S00000001 M00000000 D00000100 V00000000",
        116: f"N{record['native_cycles']:08X} S00000000 R1H/{period:016X}P C00000000",
        128: f"E00000000 X00000000 T{total:016X}",
    }
    rows = screen_data(path)
    return sum(check_line(rows, y, label) for y,label in expected.items())


def dashboard_record(folder, log, image, source_digest):
    if __package__:
        from .compact_screen import screen_data, write_png
    else:
        from compact_screen import screen_data, write_png
    values, = re.findall(r"^DASH (\d+) (\d+) (\d+) (\d+)$", log, re.M)
    loop, = re.findall(r"^BENCH loop 1 (\d+) (\d+) (\d+) (\d+)$", log, re.M)
    nonce, cycles, periods, total = map(int, values)
    duration, attempts, refresh, rows = map(int, loop)
    record = dict(
        scope="Prepared native Miner loop with a short test divider and a zero target. No world.",
        firmware_sha256=sha256(image.image).hexdigest(), rtl_source_digest=source_digest,
        physical_runtime_verified=False, nonce=nonce, native_cycles=cycles,
        last_raw_periods=periods, total_raw_periods=total, interval_cycles=duration,
        attempts=attempts, refresh_cycles=refresh, refresh_rows=rows,
        rows_sha256=sha256((folder/"live.hex").read_bytes()).hexdigest(),
    )
    record["checked_pixels"] = check_dashboard(folder/"live.hex", record)
    write_png(screen_data(folder/"live.hex"), folder/"live.png", scale=3)
    return record


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--periodic",action="store_true",help="Include the next scheduled Miner redraw")
    parser.add_argument("--balanced",action="store_true",help="use the optimized CPU and GPU")
    parser.add_argument("--journal",action="store_true",help="also test the control PLA and sparse GPU journal")
    parser.add_argument("--live-dashboard", type=Path, help="Capture a native interval and the actual panel rows")
    args=parser.parse_args()
    report = measure(periodic=args.periodic, dashboard=args.live_dashboard, balanced=args.balanced, journal=args.journal)
    print(json.dumps(report,indent=2))
