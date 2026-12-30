"""Decode the 320-bit row values latched by the compact-source RTL bench."""
from pathlib import Path
import struct
import zlib


def screen_data(path):
    records = Path(path).read_text(encoding="ascii").splitlines()
    if len(records) != 180 or any(len(r)!=80 or any(c not in "0123456789abcdefABCDEF" for c in r)
                                  for r in records):
        raise ValueError("expected exactly 180 rows of 320 known bits")
    return [int(row,16) for row in records]


def write_png(rows, destination, *, scale=1):
    """Replicate each lamp value with no smoothing or invented text."""
    if type(scale) is not int or not 1<=scale<=8 or len(rows)!=180:
        raise ValueError("invalid lamp scale or row count")
    def chunk(tag, body):
        return struct.pack(">I",len(body)) + tag + body + struct.pack(">I",zlib.crc32(tag+body))
    header = struct.pack(">IIBBBBB",320*scale,180*scale,8,0,0,0,0)
    data = bytearray()
    table = (bytes([0])*scale,bytes([255])*scale)
    for row in rows:
        if type(row) is not int or not 0<=row<1<<320:
            raise ValueError("invalid lamp row")
        line = b"\x00"+b"".join(table[(row>>i)&1] for i in range(320))
        data.extend(line*scale)
    Path(destination).write_bytes(b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",header)
        +chunk(b"IDAT",zlib.compress(data,9))+chunk(b"IEND",b""))


def build_compact_testbench(folder, stimulus, image, *, balanced=False, journal=False, register_bank=False):
    """Compile a test stimulus on the production SoC and passive storage pins."""
    import subprocess
    from shamaos import system_build as system
    from shamaos.flash_os import render_flash_parameters
    from shamaos.os_image import render_boot_parameters

    root = Path(__file__).resolve().parents[1]
    rtl = root/"rtl"
    if render_flash_parameters(image)!=(rtl/"shama_flash_params.svh").read_text():
        raise ValueError("flash OS extent differs from the hardware")
    if render_boot_parameters(image)!=(rtl/"shama_boot_params.svh").read_text():
        raise ValueError("firmware boot parameters differ from the hardware")
    harness = (rtl/"tb_soc.sv").read_text().split("    integer cycles=0,boot_count=0;",1)[0]
    if "CORE_DIV_BIT(0)" not in harness or "vram_store" not in harness or harness.count("#5 clk=~clk")!=1:
        raise ValueError("unexpected controller harness or test clock")
    source = folder/"screen.sv"
    source.write_text(harness.replace("#5 clk=~clk","#35 clk=~clk")+stimulus)
    if journal and register_bank:
        raise ValueError("measure the sparse journal and register file independently")
    units = system._flash_os_sources([root / f for f in system.SOC_RTL_FILES], root,
        balanced=balanced or journal or register_bank, register_bank=register_bank)
    flags = ["-DSHAMA_GPU_WORD_JOURNAL","-DSHAMA_CPU_PLA"] if journal else []
    binary = folder/"screen.vvp"
    result = subprocess.run(["iverilog","-g2012","-I",rtl,"-DSHAMA_REAL_ADAPTERS",*flags,
        "-s","tb_soc","-o",binary,*units,root/"tests/rtl/persistent_bank_models.sv",source],
        capture_output=True,text=True,timeout=40,cwd=root)
    if result.returncode:
        raise RuntimeError(result.stderr[-2000:])
    flash = folder/"firmware.hex"
    flash.write_text("".join(f"{int.from_bytes(image.image[i:i+4],'little'):08x}\n"
                            for i in range(0,len(image.image),4)))
    return binary, flash


def run_session(output, *, full=False, program=False, apps=False, timeout=1800, balanced=False, journal=False,
                register_bank=False):
    """Use the real compact RTL with a short simulation divider and passive cells."""
    from hashlib import sha256
    import json
    import re
    import subprocess
    import tempfile
    from shamaos import machine_build
    from shamaos.flash_os import build_flash_os_image, supervisor_manifest

    root = Path(__file__).resolve().parents[1]
    output = Path(output).resolve()
    output.mkdir(parents=True,exist_ok=True)
    image = build_flash_os_image()
    inputs = machine_build._sources(root)
    stimulus = (root/"tests/rtl/compact_session.sv").read_text()
    with tempfile.TemporaryDirectory(prefix="shamaos-screen-") as work:
        folder = Path(work)
        binary, flash = build_compact_testbench(folder, stimulus, image, balanced=balanced, journal=journal,
                                                register_bank=register_bank)
        if inputs != machine_build._sources(root):
            raise ValueError("RTL changed while compiling the testbench")
        # Collect the simulated rows in the new working directory. Publish
        # completed frames after checking the exit and pass markers.
        with (output/"session.log").open("w",encoding="utf8") as log:
            result = subprocess.run(["vvp",binary,f"+flash={flash}",*(["+session"] if full else []),
                                     *(["+program"] if program else []), *(["+apps"] if apps else [])],
                cwd=folder,stdout=log,stderr=subprocess.STDOUT,text=True,timeout=timeout)
        log = (output/"session.log").read_text()
        if result.returncode or "COMPACT RTL PASS" not in log:
            raise RuntimeError(log[-1600:])
        frames = []
        records = re.findall(r"^FRAME (\w+) core=(\d+) commits=(\d+) app=(\d+) pc=(\d+)$",log,re.M)
        expected = [("desktop",0)]
        if full:
            expected += [("editor",1),("typed",1),("reboot",0),("files",2),("reopened",1)]
        if program:
            expected += [("source",1),("assemble",1),("home",0)]
            if "PROGRAM PASS Z.ASM=14 Z.BIN=12 R1=42 HLT" not in log:
                raise ValueError("missing program result")
        if apps:
            expected += [("miner",3), ("monitor",4), ("allocations",4), ("terminal",5), ("calculator",6),
                         ("settings",8), ("paint",7)]
            if "APPS PASS miner monitor terminal calculator settings paint" not in log:
                raise ValueError("missing foreground application checks")
        if [(r[0],int(r[3])) for r in records]!=expected:
            raise ValueError("missing, reordered or unexpected compact-screen frame")
        for name,ticks,commits,app,pc in records:
            raw = folder/f"{name}.hex"
            rows = screen_data(raw)
            if len(set(rows))<3 or int(commits)<180:
                raise ValueError(f"incomplete {name} screen")
            (output/raw.name).write_bytes(raw.read_bytes())
            write_png(rows,output/f"{name}.png")
            write_png(rows,output/f"{name}-3x.png",scale=3)
            frames.append(dict(name=name,app_id=int(app),core_edges=int(ticks),row_commits=int(commits),
                pc=int(pc),lit_pixels=sum(row.bit_count() for row in rows),rows_sha256=sha256(raw.read_bytes()).hexdigest()))
        summary = dict(scope="Source RTL with passive storage models and divider bit 0. No physical layout or game engine.",
            physical_runtime_verified=False,display=[320,180],firmware_sha256=sha256(image.image).hexdigest(),
            architecture="registers" if register_bank else "journal" if journal else "balanced" if balanced else "reference",
            rtl_source_digest=machine_build._digest(inputs),supervisor=supervisor_manifest(image),
            save_reopen_checked=full,program_checked=program,apps_checked=apps,frames=frames)
        (output/"session.json").write_text(json.dumps(summary,indent=2)+"\n")
        return summary


if __name__=="__main__":
    import argparse
    import json
    parser = argparse.ArgumentParser(description="Capture actual compact RTL screen rows into PNG files.")
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--session",action="store_true",help="open Editor, save X.TXT, power off, reboot and reopen via Files")
    parser.add_argument("--program",action="store_true",help="type and run a program, check R1 and exit a halted app")
    parser.add_argument("--apps",action="store_true",help="exercise Miner, Monitor, Terminal, Calculator, Settings and Paint")
    parser.add_argument("--timeout",type=int,default=1800)
    parser.add_argument("--balanced",action="store_true",help="use the optimized processor and packed raster")
    parser.add_argument("--journal",action="store_true",help="also test the shared control PLA and sparse GPU journal")
    parser.add_argument("--register-bank",action="store_true",help="use balanced CPU with the shared-write register bank")
    args = parser.parse_args()
    print(json.dumps(run_session(args.output,full=args.session,program=args.program,apps=args.apps,
                                 timeout=args.timeout,balanced=args.balanced,journal=args.journal,
                                 register_bank=args.register_bank),indent=2))
