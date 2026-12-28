"""Assemble user text by executing the flash kernel's Shama instructions."""
from pathlib import Path
import shutil
import struct
import subprocess

import pytest

from shamaos.assembler import assemble
from shamaos.firmware_cpu import FirmwareCPU
from shamaos.flash_link import FLASH_ADDRESS, link
from shamaos.flash_os import memory_constants
from shamaos.isa import ALIASES, BY_NAME, CONDITION_ALIASES, Format, SYSCALLS
from shamaos.machine_spec import CACHE_BYTES, FLASH_BYTES, RAM_BYTES
from shamaos.softasm import assembler_tables, _index


ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "src/shamaos/firmware"
SOURCE = (FIRMWARE / "system/assembler.asm").read_text()
SYS_ASSEMBLE = SYSCALLS["SYS_ASSEMBLE"]


@pytest.fixture(scope="module")
def cpu():
    core = FirmwareCPU(SOURCE, tables=assembler_tables(), constants=memory_constants())
    assert len(core.binary) <= 11 * 1024
    return core


def _invoke(cpu, source, *, flash=False, capacity=0x3ffc, expected=0, line=1):
    text = source.encode()
    address, dest = 0x4000, 0x14000
    storage = cpu.flash if flash else cpu.memory
    storage[address:address+len(text)] = text
    cpu.memory[dest:dest+capacity+4] = b"\xa5" * (capacity+4)
    args = [address + (FLASH_ADDRESS if flash else 0), len(text), dest, capacity]
    size, status = cpu.call(".asm_entry", args, syscall=SYS_ASSEMBLE)
    assert storage[address:address+len(text)] == text
    assert cpu.memory[dest+capacity:dest+capacity+4] == b"\xa5"*4
    if expected:
        assert (size, status) == (0, (line << 8) | expected)
    else:
        reference = assemble(source).to_bytes()
        assert (size, status) == (len(reference), 0)
        assert cpu.memory[dest:dest+size] == reference


@pytest.mark.parametrize("app", sorted(p.stem for p in FIRMWARE.glob("*.asm")))
def test_shipped_sources_execute_on_cpu_assembler(cpu, app):
    _invoke(cpu, (FIRMWARE / f"{app}.asm").read_text())


def test_complete_instruction_set_conditions_syscalls_and_aliases(cpu):
    operands = {
        Format.NONE: "", Format.R: "r15", Format.RR: "r14,r1",
        Format.RRR: "r3,r4,r5", Format.RRRR: "r4 r1 r12 r15",
        Format.RI32: "r09 -2147483648", Format.RI20: "r8 0xfff80000",
        Format.J24: "here", Format.J32: "here", Format.BR20: "C here",
        Format.BR32: "NVALID here", Format.MEM: "r4 r11 -2048",
        Format.SYS: "SYS_GET_CONTROLLER", Format.R_SYS: "r7 4095",
    }
    lines = [f"{name} {operands[spec.fmt]}" for name,spec in BY_NAME.items()]
    lines.extend(f"{alias} {operands[BY_NAME[target].fmt]}" for alias,target in ALIASES.items())
    lines.extend(["RSH r01 r2 r3", "BR here", "BRH NZ here"])
    for cond in CONDITION_ALIASES:
        lines.extend([f"BR.{cond} here", f"BRS.{cond} here", f"BRS {cond} here"])
    lines.extend(f"SYS {name}" for name in SYSCALLS)
    lines.append("here:HLT")
    _invoke(cpu, "\r\n".join(lines).lower(), flash=True)


@pytest.mark.parametrize("flash", (False, True))
def test_symbol_equality_is_checked_beyond_the_bucket_and_all_256_slots_work(cpu, flash):
    names = []
    for i in range(65000):
        trial = f"PrefixShared_{i:05d}"
        if _index(trial.encode()) == 17:
            names.append(trial)
            if len(names) == 8:
                break
    assert len(names) == 8
    names.extend(f"SamePrefix_{i:04d}" for i in range(248))
    declarations = [f"{names[i]}: define {names[i+128]} {(i*0x81234567)&0xffffffff}"
                    for i in range(128)]
    uses = [f"LDI r6 {names[i+128]}\nJMP {names[127-i]}" for i in range(128)]
    _invoke(cpu, "\n".join(declarations + uses), flash=flash)
    _invoke(cpu, "\n".join(declarations + ["one_more: RET"]), flash=flash, expected=3, line=129)
    _invoke(cpu, "\n".join(declarations + ["define MORE 5"]), flash=flash, expected=4, line=129)
    _invoke(cpu, f"BR.NZ {names[0]}", expected=6)


@pytest.mark.parametrize("text,code", [
    ("LDIS r1 524288",6), ("LDIS r5 -524289",6), ("JMPS 0x1000000",6), ("JMP -1",6),
    ("BRS.EQ 0x100000",6), ("BRS Z -1",6), ("BRS WHAT 1",6), ("BRS 1",6),
    ("LDI r1 4294967296",2), ("LDI r1 -2147483649",2),
    ("LDI r1 0x100000000",2), ("LDI r1 0b102",2), ("LDI r1 0x",2),
    ("LDI r1 ++1",2), ("LDI r1 '\\400'",2), ("LDI r1 '\\x1'",2),
    ("LDI r1 '",2), ("LDI r1 /",2), ("LDW r1 r2 2048",6),
    ("STB r2 r3 -2049",6), ("RDPMC r1 4096",6), ("SYS 4096",6),
    ("CH r1 r2 r3 r16",6), ("LDW r1 r2",6), ("uNknown r1",5),
    ("JMP missing_label",6), ("start: HLT",3), ("SYS_EXIT: HLT",3),
    ("define START 2",4), ("define SYS_EXIT 2",4), ("define -1 2",4),
    ("define N 1 2",4), ("define K START",4), ("define K missing",4),
    ("define N 0x100000000",2), ("NOP a b c d e f g",6), ("NOP a b c d e f g h",2),
    ("LDI r1 "+"0"*49,2)
])
def test_error_code_and_line_survive_subroutine_cleanup(cpu,text,code):
    _invoke(cpu,"start: NOP\r\n"+text+"\n",expected=code,line=2)


def test_character_escapes_symbols_and_limit_literals(cpu):
    lines = [r"LDI r1 '\n'", r"LDI r1 '\r'", r"LDI r1 '\t'", r"LDI r1 '\0'",
             r"LDI r1 '\377'", r"LDI r1 '\xff'", r"LDI r1 '\\'", r"LDI r1 '\''",
             'LDI r2 "a"', "LDI r3 ';'", "LDI r4 '/' // comment", "LDI r5 ' '", "LDI r6 ','"]
    lines += ["define NEGATIVE -0x80000000", "define ALIAS NEGATIVE", "LDI r1 ALIAS",
              "define R1 50", "LDI r1 R1", "LDI r2 +0xFFFFFFFF", "LDI r3 4294967295",
              "LDI r4 +0b" + "0"*15+"1"*30, "LDIS r5 -0", "LDIS r1 -524288",
              "LDIS r15 524287", "JMPS 0xffffff", "BRS.EQ 0xfffff"]
    _invoke(cpu,"\n".join(lines))


def test_full_64_kib_source_and_largest_staging_result(cpu):
    body = "NOP\n"*4094 + "HLT\n"
    _invoke(cpu,";" + "x"*(65536-len(body)-2) + "\n"+body,flash=True)
    _invoke(cpu,"NOP\n"*4096,expected=7,line=4096)
    _invoke(cpu,"NOP\nLDI r1 0",capacity=8,expected=7,line=2)
    assert cpu.memory[0x14004:0x14008] == b"\xa5"*4


def test_assembler_preserves_input_and_does_not_write_on_invalid_ranges(cpu):
    cpu.memory[-4:] = b"HLT\n"
    cpu.flash[-4:] = b"HLT\n"
    for src in (RAM_BYTES-4, FLASH_ADDRESS+FLASH_BYTES-4):
        assert cpu.call(".asm_entry", [src,4,0,4], syscall=SYS_ASSEMBLE) == (4,0)
        assert cpu.memory[:4] == assemble("HLT").to_bytes()
    saved = bytes(cpu.memory)
    for args in ((0,0,4,4),(0,65537,65540,4),(0,5,4,4),(4,4,0,5),
                 (0,4,RAM_BYTES-4,5),(RAM_BYTES-3,4,0,4),(FLASH_ADDRESS+FLASH_BYTES-3,4,0,4),
                 (0,4,6,4),(0,4,4,3),(0xffffffff,2,0,4),(0,4,FLASH_ADDRESS,4),
                 (0x1fff,2,0,4),(0x2040,4,0,4),(0x23ff,4,0,4),
                 (0,4,0x1ffc,5),(0,4,0x2040,4),(0,4,0x26fc,5),(0,4,0x2ffc,4),
                 (0x26ff,2,0,4),(0x2800,4,0,4),(0x2fff,4,0,4)):
        assert cpu.call(".asm_entry",args,syscall=SYS_ASSEMBLE) == (0,0x101)
    assert bytes(cpu.memory) == saved and len(cpu.backing) == CACHE_BYTES


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"), reason="Icarus required")
def test_flash_assembler_executes_on_the_actual_cpu_with_stalled_reads_and_writes(tmp_path):
    text = b"""LDI R1 42
start: define NEXT SYS_GET_EVENT
LDIS r2 -42
STW r4 r1 -4
SYS NEXT
BRH NZ start
BRS NC end
JMP start
end: HLT"""
    wrapper = f"""LDI r1 {FLASH_ADDRESS}
LDIS r2 {len(text)}
LDIS r3 0x14000
LDIS r4 0x3ffc
CALLS .asm_entry
HLT
"""
    kernel = link(wrapper+SOURCE, tables=assembler_tables(), constants=memory_constants()).binary
    reference = assemble(text.decode()).to_bytes()

    def words(filename, data):
        data += b"\0" * (-len(data)%4)
        (tmp_path / filename).write_text("".join(f"{x:08x}\n" for (x,) in struct.iter_unpack("<I",data)))
        return len(data)//4

    counts = [words(name,payload) for name,payload in
              (("kernel.hex",kernel), ("source.hex",text), ("expected.hex",reference))]
    params = [f"-Pflash_assembler.{k}={n}" for k,n in zip(("KWORDS","SWORDS","EXPECTED"), counts)]
    rtl = ROOT/"rtl"
    binary = tmp_path/"assembler.vvp"
    result = subprocess.run(["iverilog","-g2012","-I",str(rtl),"-DSHAMA_FLASH_OS",
                             "-DSHAMA_COMPACT_ARITHMETIC","-DSHAMA_PRIVATE_STACKS",
                             "-s","flash_assembler",*params,"-o",binary,
                             rtl/"shama_native_cells.svh",rtl/"sha256_compress.sv",
                             rtl/"sha256_fixed64.sv",rtl/"bitcoin_dsha256.sv",rtl/"shama_cpu.sv",
                             ROOT/"tests/rtl/flash_assembler.sv"],cwd=tmp_path,text=True,capture_output=True,timeout=30)
    assert result.returncode==0,result.stderr[-2000:]
    result = subprocess.run(["vvp",binary],cwd=tmp_path,text=True,capture_output=True,timeout=90)
    assert result.returncode==0,result.stdout+result.stderr
    assert "FLASH ASSEMBLER PASS" in result.stdout

@pytest.mark.parametrize("is_label", [False,True])
def test_full_symbol_pool_can_be_used_by_one_kind(cpu, is_label):
    rows=[f"sym{n}: NOP" if is_label else f"define sym{n} {n}" for n in range(256)]
    _invoke(cpu, "\n".join(rows + ["LDI r1 sym255", "HLT"]), flash=True)
    more="another: HLT" if is_label else "define another 1"
    _invoke(cpu, "\n".join(rows + [more]), expected=3 if is_label else 4, line=257)
