"""Directory validation must inspect names and headers even across sparse holes."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.os_image import build_default_os_image

ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT/"rtl"


def _run(source,tmp_path):
    prefix = (RTL/"tb_fs_accel.sv").read_text().split("    initial begin\n        // Allow passive storage",1)[0]
    assert "task automatic reset_and_mount" in prefix and "endmodule" not in prefix
    # Inject wait cycles into the test memory. Checks use accepted words only.
    prefix = prefix.replace("module tb_fs_accel;","module tb_fs_accel; integer cycles=0;")
    prefix = prefix.replace("dma_ready<=dma_valid;", "dma_ready<=dma_valid && (cycles%5!=1);")
    bench = tmp_path/"namespace.sv"
    bench.write_text(prefix+BENCH)
    image = build_default_os_image().image
    (tmp_path/"firmware.hex").write_text("".join(
        f"{int.from_bytes(image[i:i+4],'little'):08x}\n" for i in range(0,len(image),4)))
    binary = tmp_path/"probe.vvp"
    run = subprocess.run(["iverilog","-g2012","-s","tb_fs_accel","-I",RTL,"-o",binary,
                          source,bench],capture_output=True,text=True,timeout=15)
    assert run.returncode==0,run.stderr[-1200:]
    run = subprocess.run(["vvp",binary],cwd=tmp_path,text=True,capture_output=True,timeout=30)
    assert run.returncode==0, run.stdout[-1200:]+run.stderr[-800:]
    assert "SPARSE NAMES PASS" in run.stdout
    return int(run.stdout.split("CLEAN FLASH READS ")[1].split()[0])


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),reason="Icarus required")
def test_sparse_parent_duplicate_and_malformed_cases(tmp_path):
    reads = _run(RTL/"shama_fs_accel.sv",tmp_path)
    print("clean mount reads",reads)
    assert reads<5000


BENCH = r"""
    localparam T=`SHAMA_FS_TABLE_FLASH_OFFSET/4;
    integer reads=0;
    always @(posedge clk) begin
        cycles<=cycles+1;
        if(!rst && dma_ready && dma_valid && dma_flash && !dma_we) reads<=reads+1;
    end
    task automatic bad(input integer expected);
        begin
            @(negedge clk);rst=1;req_valid=0;
            repeat(2) @(negedge clk);rst=0;
            call4(12'h008,0,0,0,0);
            if(mounted || $signed(req_ret)!==expected)
                $fatal(1,"mount accepted invalid table or incorrect status %h",req_ret);
        end
    endtask
    integer n;
    string file_name;
    initial begin
        #1;
        $readmemh("firmware.hex",flash);
        reset_and_mount();
        $display("CLEAN FLASH READS %0d",reads);
        for(i=0;i<1024;i=i+1) flash[T+i]=0;
        reset_and_mount(); // An empty table is legal with REQUIRE_BOOT_BUNDLE=0.
        flash[T+63*16]=8'h80; bad(-5);
        flash[T+63*16]=0;
        // A later folder must be considered even when 62 slots in between are empty.
        entry(0,"P/F",1,0,0); bad(-6);
        entry(63,"P",1,0,0); bad(-6);
        entry(63,"P",7,0,0); reset_and_mount();
        flash[T+63*16+1]=32'hffff0000; bad(-5);
        flash[T+63*16+1]=0;
        flash[T]=0;
        // Test every position at which a final name byte can fall, including
        // an entirely single-word name and the last byte of a 64-byte record.
        file_name="";
        for(n=1;n<=43;n=n+1) begin
            file_name={file_name,"K"};
            entry(0,file_name,1,0,0);
            entry(63,file_name,1,0,0);
            bad(-4);
            file_name[n-1]="W";
            entry(63,file_name,1,0,0);
            reset_and_mount();
        end
        flash[T+5][7:0]=44; bad(-5);
        flash[T+5][7:0]=43;
        flash[T+15][31:24]="/"; bad(-6);
        $display("SPARSE NAMES PASS");
        $finish;
    end
endmodule
"""
