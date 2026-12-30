"""Boot a temporary flash image with PAGES.BIN and check every displayed pixel."""
from dataclasses import replace
from hashlib import sha256
import argparse
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from shamaos.assembler import assemble
from shamaos.flashfs import FileType, ShamaFS
from shamaos.machine_build import _digest, _sources
from shamaos.os_image import build_default_os_image

if __package__:
    from .compact_screen import build_compact_testbench, screen_data, write_png
else:
    from compact_screen import build_compact_testbench, screen_data, write_png

ROOT = Path(__file__).resolve().parents[1]


def sprite_image():
    base = build_default_os_image()
    fs = ShamaFS.deserialize(base.image)
    code = assemble((ROOT/"examples/vram_pages.asm").read_text()).to_bytes()
    fs.create_file("PAGES.BIN", code, FileType.BIN)
    return replace(base, image=fs.serialize()), code


def check_pixels(rows):
    if len(rows) != 180:
        raise ValueError("missing display rows")
    for y, row in enumerate(rows):
        expected = sum(65535 << (8 + 18*i) for i in range(17) if 115-3*(i+1) <= y < 115)
        if expected != row:
            raise ValueError(f"wrong sprite pixels at row {y}")
    return 320*180


def check(output, *, balanced=False):
    stimulus = (ROOT/"tests/rtl/compact_session.sv").read_text().split("    task automatic program_test;")[0]
    stimulus += r"""
    integer fh,j,slot,word_number,base,expected;
    initial begin
        repeat(5) @(negedge clk);
        power_switch=1; reset_button=0;
        idle(0);
        repeat(8) control(1,0);
        if(dut.u_cpu.regs[8]!==9) $fatal(1,"installed program missing on Desktop");
        press_control(4);
        wait(debug_app==15 && halted);
        repeat(4) @(negedge dut.core_clk);
        if(!(&touched) || dut.gpu_busy || dut.u_gpu.sprite_page!==0 ||
           vram_store.last_word_writes==0 || vram_store.last_word_reads==0)
            $fatal(1,"incomplete page or display transfer");
        for(slot=0;slot<17;slot=slot+1) begin
            base = (slot==0 ? 14656 : (15+slot)*1024) + 208;
            for(word_number=0;word_number<204;word_number=word_number+1) begin
                expected = (word_number/12 >= 16-slot) ? 32'h01010101 : 0;
                if(vram_store.memory[base/4+word_number]!==expected)
                    $fatal(1,"page %0d word %0d was overwritten",slot,word_number);
            end
        end
        fh=$fopen("pages.hex","w");
        if(!fh) $fatal(1,"cannot open sprite display file");
        for(j=0;j<180;j=j+1) $fdisplay(fh,"%080h",frame[j]);
        $fclose(fh);
        $display("PAGES DISPLAY core=%0d rows=%0d",ticks,rows);
        control(6,0);
        if(halted || debug_app!=0 || dut.u_gpu.sprite_page!==0) $fatal(1,"Home did not restore Desktop");
        $display("PAGES PASS");
        $finish;
    end
endmodule
"""
    source = _digest(_sources(ROOT))
    image, code = sprite_image()
    with TemporaryDirectory(prefix="shama-sprites-") as work:
        folder = Path(work)
        binary, flash = build_compact_testbench(folder, stimulus, image, balanced=balanced)
        run = subprocess.run(["vvp", binary, f"+flash={flash}"], cwd=folder, capture_output=True,
                             text=True, timeout=900)
        match = re.search(r"PAGES DISPLAY core=(\d+) rows=(\d+)", run.stdout)
        if run.returncode or not match or "PAGES PASS" not in run.stdout:
            raise ValueError(run.stdout[-1400:]+run.stderr[-500:])
        raw = (folder/"pages.hex").read_bytes()
        pixels = screen_data(folder/"pages.hex")
    count = check_pixels(pixels)
    if source != _digest(_sources(ROOT)) or sprite_image() != (image, code):
        raise ValueError("hardware or PAGES.BIN changed during the check")
    report = dict(scope="Desktop launch in compact RTL with a temporary PAGES.BIN, passive storage and divider bit 0.",
                  architecture="balanced" if balanced else "reference",
                  physical_runtime_verified=False, rtl_source_digest=source, installed_bytes=len(code),
                  installed_sha256=sha256(code).hexdigest(), flash_with_example_sha256=sha256(image.image).hexdigest(),
                  launched_from_desktop=True, home_checked=True, pages=17, checked_sprite_words=17*204,
                  checked_pixels=count, rows_sha256=sha256(raw).hexdigest(),
                  core_edges=int(match[1]), row_commits=int(match[2]))
    output.mkdir(parents=True, exist_ok=True)
    (output/"pages.hex").write_bytes(raw)
    write_png(pixels, output/"pages.png", scale=3)
    (output/"pages.json").write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--balanced", action="store_true", help="use the optimized CPU and GPU")
    args = parser.parse_args()
    check(args.output, balanced=args.balanced)
