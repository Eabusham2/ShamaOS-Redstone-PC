"""Short cold-reset, stack and privilege tests on the real compact machine."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.assembler import assemble
from shamaos.flash_link import KERNEL_WORD
from shamaos.flash_os import build_flash_os_image
from tools.compact_screen import build_compact_testbench


def _load(store, code, address="0"):
    return "\n".join(f"{store}.memory[{address}+{i}] = 32'h{word:08x};"
                     for i, word in enumerate(assemble(code).words))


@pytest.fixture(scope="module")
def machine(tmp_path_factory):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("CPU flash vectors require Icarus")
    image = build_flash_os_image()
    # The synthetic foreground fills both native stacks before invoking
    # os.sys. Even a nontrivial call must restore flags, r3-r15 and both SPs.
    user = """
        LDI r15 0xabcdef01
        LDIS r3 256
      .push
        PUSH r3
        DEC r3
        BRS.NE .push
        LDIS r3 256
        CALLS .recurse
        POP r7
        HLT
      .recurse
        DEC r3
        BRS.EQ .full
        CALLS .recurse
        RET
      .full
        LDIS r3 123
        LDIS r14 456
        CMP r3 r3
        SYS SYS_RAM_USAGE
        BRS.NE .fail
        MOV r8 r2
        SYS SYS_GET_EVENT
        BRS.NE .fail
        RET
      .fail
        HLT
    """
    write_alias = "LDI r3 0x40000\nSTW r3 r0 0"
    priv_launch = "SYS 0xfff\nHLT"
    write_state = "LDI r3 0x2104\nSTW r3 r3 0\nHLT"
    cross_frame = "LDI r3 0x1fc4\nLDI r4 0x6000\nSHA256 r4 r3\nHLT"
    cross_fs = "LDI r3 0x26fc\nLDI r4 0x6000\nDSHA256 r4 r3\nHLT"
    stimulus = f"""
    localparam integer ORIGIN = `SHAMA_OS_FLASH >> 2;
    integer scenario, watchdog=0;
    always @(posedge clk) begin
        watchdog <= watchdog+1;
        if(watchdog>100000) $fatal(1,"watchdog pc=%h state=%h",debug_pc,dut.u_cpu.state);
    end
    initial begin
        if (!$value$plusargs("scenario=%d",scenario)) $fatal(1,"missing case");
        repeat(5) @(negedge clk);
        case (scenario)
            0: flash_store.memory[ORIGIN] = 0;
            1: begin
                flash_store.memory[ORIGIN+1] = 0;
                {_load('flash_store','JMPS 65537','ORIGIN+2')}
            end
            2: begin
                {_load('flash_store',f'JMPS {KERNEL_WORD + image.supervisor_code_bytes//4}','ORIGIN+2')}
            end
            3: begin
                {_load('flash_store',write_alias,'ORIGIN+2')}
            end
            4: begin
                // Test-only launch at reset. The trap handler itself is unmodified.
                {_load('flash_store','SYS 4095','ORIGIN+2')}
                {_load('cache_store',user)}
            end
            5: flash_store.memory[0] = 0; // Valid code, invalid ShamaFS signature.
            6: begin
                {_load('flash_store','SYS 4095','ORIGIN+2')}
                {_load('cache_store',priv_launch)}
            end
            7: begin
                {_load('flash_store','SYS 4095','ORIGIN+2')}
                {_load('cache_store',write_state)}
            end
            8: begin
                {_load('flash_store','SYS 4095','ORIGIN+2')}
                {_load('cache_store',cross_frame)}
            end
            9: begin
                {_load('flash_store','SYS 4095','ORIGIN+2')}
                {_load('cache_store',cross_fs)}
            end
            default: $fatal(1,"unknown vector test");
        endcase
        power_switch=1; reset_button=0;
        wait(dut.rst===0);
        wait(halted===1);
        @(negedge dut.core_clk);
        if (flash_store.read_samples<1 || flash_store.committed_writes!==0)
            $fatal(1,"invalid fetch or unexpected flash write");
        if (scenario==4) begin
            if (debug_fault!==0 || dut.supervisor || dut.u_cpu.call_sp!==0 || dut.u_cpu.data_sp!==255 ||
                dut.u_cpu.regs[3]!==123 || dut.u_cpu.regs[7]!==1 || dut.u_cpu.regs[8]!==98304 ||
                dut.u_cpu.regs[14]!==456 || dut.u_cpu.regs[15]!==32'habcdef01 ||
                dut.u_cpu.regs[1]!==0 || dut.u_cpu.regs[2]!==0 || ram_store.committed_writes==0)
                $fatal(1,"trap failed pc=%h fault=%d",debug_pc,debug_fault);
        end else if (scenario==5) begin
            if (debug_fault!==0 || !dut.supervisor || dut.u_cpu.regs[1]!==32'hfffffffb ||
                dut.u_cpu.regs[2]!==32'hffffffff || cache_store.committed_writes!==0)
                $fatal(1,"invalid filesystem booted or lost mount diagnostics");
        end else if (scenario==6) begin
            if (debug_fault!==0 || dut.supervisor || dut.u_cpu.regs[1]!==32'hffffffff ||
                dut.u_cpu.regs[2]!==32'hffffffff)
                $fatal(1,"foreground invoked privileged launch");
        end else if (scenario>=7) begin
            if (debug_fault!==8'd8 || dut.supervisor || ram_store.committed_writes!==0 ||
                cache_store.committed_writes!==0)
                $fatal(1,"protected access reached data storage");
        end else if (debug_fault!==(scenario<2 ? 8'd1 : 8'd8) || !dut.supervisor ||
                     ram_store.committed_writes!==0 || cache_store.committed_writes!==0)
            $fatal(1,"corrupt vector was executed pc=%h fault=%d",debug_pc,debug_fault);
        $display("FLASH VECTOR PASS");
        $finish;
    end
endmodule
"""
    folder = tmp_path_factory.mktemp("real-flash-vectors")
    return build_compact_testbench(folder, stimulus, image)


@pytest.mark.parametrize("case", range(10), ids=[
    "reset", "trap", "jump-into-tables", "store-to-code-alias", "full-stacks",
    "bad-media", "privileged-launch", "state-write", "cross-frame", "cross-filesystem"])
def test_flash_vectors(machine: tuple[Path, Path], case):
    binary, flash = machine
    run = subprocess.run(["vvp", binary, f"+flash={flash}", f"+scenario={case}"],
                         cwd=binary.parent, text=True, capture_output=True, timeout=20)
    assert run.returncode == 0 and "FLASH VECTOR PASS" in run.stdout, run.stdout + run.stderr
