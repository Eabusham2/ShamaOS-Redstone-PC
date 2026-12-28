"""Check MMIO counters and the lamp against observed bus and execution edges."""
import shutil
import subprocess

import pytest

from shamaos.os_image import build_default_os_image
from test_flash_vectors import _load
from tools.compact_screen import build_compact_testbench


def test_observed_activity_reaches_software_and_the_debug_lamp(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus Verilog is required")
    code = """
    LDI r1 0x02000000
    LDIS r2 1
    STW r1 r2 4
    STW r1 r2 40
    LDIS r3 0x4000
    LDIS r4 0x5000
    DSHA256 r4 r3
    LDI r1 0x02001000
    LDW r5 r1 64
    LDW r6 r1 52
    LDW r7 r1 56
    LDW r8 r1 60
    HLT
    """
    stimulus = f"""
    localparam integer ORIGIN = `SHAMA_OS_FLASH >> 2;
    integer cycles=0, active=0, hash=0, draw=0, latched=0;
    always @(posedge dut.core_clk) begin
        if(dut.rst) begin cycles=0;active=0;hash=0;draw=0;end
        else if(!latched) begin
            if(dut.debug_sha_busy!==dut.u_cpu.sha_busy) $fatal(1,"SHA lamp disconnected");
            if(dut.cpu_mem_valid && dut.cpu_mem_ready && dut.cpu_mem_addr==32'h02001040)
                latched=1;
            else begin
                cycles=cycles+1;
                if(!halted && !dut.debug_stall) active=active+1;
                if(dut.u_cpu.sha_busy) hash=hash+1;
                if(dut.u_gpu.busy) draw=draw+1;
            end
            if(cycles>5000) $fatal(1,"counter watchdog");
        end
    end
    initial begin
        repeat(5) @(negedge clk);
        {_load('flash_store','SYS 4095','ORIGIN+2')}
        {_load('cache_store',code)}
        power_switch=1;reset_button=0;
        wait(!dut.rst && halted);
        @(negedge dut.core_clk);
        if(!latched || !active || !hash || !draw || debug_fault!==0 ||
           dut.u_cpu.regs[5]!==cycles || dut.u_cpu.regs[6]!==active ||
           dut.u_cpu.regs[7]!==hash || dut.u_cpu.regs[8]!==draw ||
           dut.debug_sha_busy!==0)
            $fatal(1,"counter mismatch %d/%d/%d/%d",cycles,active,hash,draw);
        $display("ACTIVITY PASS total=%d cpu=%d sha=%d gpu=%d",cycles,active,hash,draw);
        $finish;
    end
endmodule"""
    binary, flash = build_compact_testbench(tmp_path, stimulus, build_default_os_image())
    result = subprocess.run(["vvp", binary, f"+flash={flash}"], cwd=tmp_path,
                            text=True, capture_output=True, timeout=25)
    assert result.returncode == 0 and "ACTIVITY PASS" in result.stdout, result.stdout + result.stderr
