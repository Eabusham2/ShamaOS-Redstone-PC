"""Short cold-reset, stack and privilege tests on the real compact machine."""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos.assembler import assemble
from shamaos.flash_link import KERNEL_WORD
from shamaos.flash_os import build_flash_os_image
from shamaos.machine_spec import RAM_BYTES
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
    # Exercise the extent ends through the real SoC address decoder and
    # controllers. Do not pre-seed any response that the CPU must produce.
    mirror = """
        LDIS r1 0x0ffc
        LDI r2 0x11223344
        STW r1 r2 0
        STW r1 r2 4
        LDIS r3 0x1ffc
        LDI r4 0x55667788
        STW r3 r4 0
        LDIS r5 0x20ffc
        LDW r6 r5 0
        LDW r7 r5 4
        LDIS r5 0x21ffc
        LDW r8 r5 0
        LDI r9 0xfeedface
        STH r3 r9 0
        STB r1 r9 7
        LDW r10 r3 0
        LDW r11 r5 0
        STW r5 r9 0
        LDW r12 r5 0
        LDW r13 r3 0
        LDI r5 0x0103fffc
        STW r5 r9 0
        LDW r14 r5 0
        HLT
    """
    high = """
        LDIS r1 0x0ffc
        LDI r2 0x87654321
        STW r1 r2 0
        LDIS r3 0x1ffc
        LDI r4 0x01000000
        STW r3 r4 0
        LDIS r5 0x1fffc
        STW r5 r2 0
        LDW r6 r5 0
        LDI r5 0x0103fffc
        LDW r7 r5 0
        JMPS 2047
    """
    denied = ["LDI r1 0x20000", "LDI r1 0x21ffc", "LDI r1 0x01040000"]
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
            10: begin
                {_load('flash_store',mirror,'ORIGIN+2')}
            end
            11: begin
                {_load('flash_store','SYS 4095','ORIGIN+2')}
                {_load('cache_store',high)}
                ram_store.memory[1023] = 32'h0000aaaa;
                ram_store.memory[2047] = 32'h0000bbbb;
                flash_store.memory[65535] = 32'h01234567;
            end
            12,13,14: begin
                {_load('flash_store','SYS 4095','ORIGIN+2')}
                {_load('cache_store','LDW r2 r1 0','2')}
                case (scenario)
                    12: begin {_load('cache_store',denied[0])} end
                    13: begin {_load('cache_store',denied[1])} end
                    14: begin {_load('cache_store',denied[2])} end
                endcase
            end
            default: $fatal(1,"unknown vector test");
        endcase
        power_switch=1; reset_button=0;
        wait(dut.rst===0);
        wait(halted===1);
        @(negedge dut.core_clk);
        if (flash_store.read_samples<1 || flash_store.committed_writes!==(scenario==10 ? 1 : 0))
            $fatal(1,"invalid fetch or unexpected flash write");
        if (scenario==4) begin
            if (debug_fault!==0 || dut.supervisor || dut.u_cpu.call_sp!==0 || dut.u_cpu.data_sp!==255 ||
                dut.u_cpu.regs[3]!==123 || dut.u_cpu.regs[7]!==1 || dut.u_cpu.regs[8]!=={RAM_BYTES} ||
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
        end else if (scenario==10) begin
            if (debug_fault!==0 || !dut.supervisor ||
                cache_store.committed_writes!==5 || ram_store.committed_writes!==4 ||
                dut.u_cpu.regs[6]!==32'h11223344 || dut.u_cpu.regs[7]!==32'h11223344 ||
                dut.u_cpu.regs[8]!==32'h55667788 || dut.u_cpu.regs[10]!==32'h5566face ||
                dut.u_cpu.regs[11]!==32'h55667788 || dut.u_cpu.regs[12]!==32'hfeedface ||
                dut.u_cpu.regs[13]!==32'h5566face || dut.u_cpu.regs[14]!==32'hfeedface ||
                cache_store.memory[1023]!==32'h11223344 || cache_store.memory[1024]!==32'hce223344 ||
                cache_store.memory[2047]!==32'h5566face || ram_store.memory[1023]!==32'h11223344 ||
                ram_store.memory[1024]!==32'h11223344 || ram_store.memory[2047]!==32'hfeedface ||
                flash_store.memory[65535]!==32'hfeedface)
                $fatal(1,"alias or broadcast failed pc=%h fault=%h",debug_pc,debug_fault);
        end else if (scenario==11) begin
            if (debug_fault!==0 || dut.supervisor || debug_instruction!==32'h01000000 ||
                cache_store.committed_writes!==2 || ram_store.committed_writes!==1 ||
                cache_store.memory[1023]!==32'h87654321 || cache_store.memory[2047]!==32'h01000000 ||
                ram_store.memory[1023]!==32'h0000aaaa || ram_store.memory[2047]!==32'h0000bbbb ||
                ram_store.memory[32767]!==32'h87654321 || dut.u_cpu.regs[6]!==32'h87654321 ||
                dut.u_cpu.regs[7]!==32'h01234567)
                $fatal(1,"high-memory access or final instruction fetch failed pc=%h fault=%h",debug_pc,debug_fault);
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


@pytest.mark.parametrize("case", range(15), ids=[
    "reset", "trap", "jump-into-tables", "store-to-code-alias", "full-stacks",
    "bad-media", "privileged-launch", "state-write", "cross-frame", "cross-filesystem",
    "privileged-broadcast-and-alias", "last-words", "low-alias-denied", "high-alias-denied", "flash-end-denied"])
def test_flash_vectors(machine: tuple[Path, Path], case):
    binary, flash = machine
    run = subprocess.run(["vvp", binary, f"+flash={flash}", f"+scenario={case}"],
                         cwd=binary.parent, text=True, capture_output=True, timeout=20)
    assert run.returncode == 0 and "FLASH VECTOR PASS" in run.stdout, run.stdout + run.stderr
