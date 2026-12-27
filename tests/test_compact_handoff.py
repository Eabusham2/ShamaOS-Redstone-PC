"""Bounded source checks of reset, instruction fetch, flash pins and a paused key.

The RTL uses the real adapters with passive RAM cells. A short clock divider
keeps this check independent of any generated layout or Minecraft simulation.
"""
from pathlib import Path
import shutil
import subprocess

import pytest

from shamaos import system_build as system
from shamaos.os_image import build_reference_os_image as build_default_os_image

ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT/"rtl"


def test_production_divider_pause_step_receipt_shutdown_and_reset(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus required")
    binary = tmp_path / "clock.vvp"
    sources = [RTL / (name + ".sv") for name in (
        "shama_raw_counter", "shama_startup_control", "shama_counter_release",
        "shama_clock_control", "shama_soc")]
    built = subprocess.run(["iverilog", "-g2012", "-I", RTL, "-s", "compact_clock", "-o", binary,
                            *sources, ROOT/"tests/rtl/compact_clock.sv"],
                           text=True, capture_output=True, timeout=20)
    assert built.returncode == 0, built.stderr[-1500:]
    run = subprocess.run(["vvp", binary], text=True, capture_output=True, timeout=180)
    assert run.returncode == 0, run.stdout[-1500:] + run.stderr[-1500:]
    assert "CLOCK PASS divider=17 half=131072 admitted=6" in run.stdout


@pytest.fixture(scope="module")
def compact_handoff(tmp_path_factory):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Icarus required")
    tmp = tmp_path_factory.mktemp("handoff")
    # Reuse the actual firmware test's port harness and passive memory cells.
    # Replace only the clock speed, divider and workload. No forced CPU,
    # bus, register, handoff state or direct memory-controller overrides.
    text = (RTL/"tb_soc.sv").read_text().split("    integer cycles=0,boot_count=0;",1)[0]
    assert "cache_store" in text and "vram_store" in text and "CORE_DIV_BIT(0)" in text
    bench = tmp/"handoff.sv"
    bench.write_text(text.replace("#5 clk=~clk","#35 clk=~clk").replace("CORE_DIV_BIT(0)","CORE_DIV_BIT(2)")+WORKLOAD)
    sources = system._private_store_sources([ROOT / p for p in system.SOC_RTL_FILES],ROOT)
    binary = tmp/"handoff.vvp"
    run = subprocess.run(["iverilog","-g2012","-I",RTL,"-DSHAMA_REAL_ADAPTERS","-s","tb_soc","-o",binary,
                          *sources,ROOT/"tests/rtl/persistent_bank_models.sv",bench],
                         text=True,capture_output=True,timeout=20)
    assert run.returncode==0, run.stderr[-1500:]
    return binary


@pytest.mark.parametrize("valid",[False,True])
def test_firmware_flash_read_fault_and_paused_input(compact_handoff,tmp_path,valid):
    payload = build_default_os_image().image
    if not valid:
        payload = bytes(len(payload))
    flash = tmp_path/"image.hex"
    flash.write_text("".join(f"{int.from_bytes(payload[i:i+4],'little'):08x}\n" for i in range(0,len(payload),4)))
    result = subprocess.run(["vvp",compact_handoff,f"+flash={flash}",*(["+valid"] if valid else [])],
                             text=True,capture_output=True,timeout=15)
    assert result.returncode==0, result.stdout[-1800:]+result.stderr[-800:]
    assert ("FLASH AND PAUSED INPUT PASS" if valid else "MOUNT ERROR PASS") in result.stdout


WORKLOAD = r"""
    integer cycles=0, accepted=0, pulses=0, frozen, writes=0;
    always @(posedge clk) begin
        cycles <= cycles+1;
        if(cycles>6000)
            $fatal(1,"timeout pc=%h state=%d service=%d fs=%d reads=%d rst=%b input_rst=%b key=%h",
                    debug_pc,dut.u_cpu.state,dut.u_services.state,dut.u_fs.state,accepted,dut.rst,dut.input_reset,dut.key_code);
    end
    always @(posedge dut.core_clk) begin
        pulses <= pulses+1;
        if(!dut.rst && dut.flash_req_valid && dut.flash_req_ready) begin
            if(dut.flash_req_we) begin
                // Only the free-space bitmap is rebuilt on a clean mount.
                if(accepted!=11+writes || dut.flash_req_addr!==256+4*writes ||
                   dut.flash_req_wdata!==flash_store.memory[dut.flash_req_addr>>2] ||
                   flash_store.committed_writes!=writes+1) $fatal(1,"wrong bitmap write");
                writes <= writes+1;
            end
            if(dut.flash_req_rdata!==flash_store.memory[dut.flash_req_addr>>2])
                $fatal(1,"flash return differs at address %h",dut.flash_req_addr);
            accepted <= accepted+1;
        end
        if(!dut.rst && debug_fault!==0) $fatal(1,"boot fault %h",debug_fault);
        if(!dut.rst && input_overflow!==0) $fatal(1,"unexpected or unknown overflow at startup");
    end
    initial begin
        repeat(5) @(negedge clk);
        power_switch=1;reset_button=0;
        if(!$test$plusargs("valid")) begin
            wait(halted);
            repeat(24) @(negedge clk);
            if(!halted || accepted==0 || dut.os_loaded || dut.u_cpu.regs[1]!==32'hfffffffb ||
               dut.u_cpu.regs[2]!==32'hffffffff || flash_store.committed_writes!==0)
                $fatal(1,"lost mount error registers or changed bad image");
            $display("MOUNT ERROR PASS");
            $finish;
        end
        wait(accepted>=4 && dut.input_reset===0);
        @(negedge clk);
        pause_switch=1;
        repeat(24) @(negedge clk);
        frozen=pulses;
        kb_rows=1;kb_cols=1;
        #94;kb_rows=0;kb_cols=0;
        repeat(28) @(negedge clk);
        if(frozen!=pulses || dut.input_capture_busy!==1) $fatal(1,"lost key or unexpected clock while paused");
        pause_switch=0;
        wait(dut.event_valid && dut.key_code=="A");
        wait(accepted>=11+`SHAMA_FS_BITMAP_WORDS+1 && !dut.input_capture_busy);
        if(writes!=`SHAMA_FS_BITMAP_WORDS) $fatal(1,"incomplete bitmap");
        if(dut.input_queued_count!==1 || dut.key_code!=="A" || input_overflow!==0 || halted || debug_fault!==0)
            $fatal(1,"incorrect key or scan handoff");
        $display("FLASH AND PAUSED INPUT PASS reads=%d raw=%d",accepted,cycles);
        $finish;
    end
endmodule
"""
