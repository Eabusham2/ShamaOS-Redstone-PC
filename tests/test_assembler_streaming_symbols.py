"""Exercise the streaming RTL assembler's shared symbol and operand paths."""
import pytest

from test_hardware_assembler import rtl_assembler, run_case


def test_all_label_and_definition_rows_can_be_written_together_and_read(
    rtl_assembler, tmp_path
):
    # Each pair of names shares a row address, but addresses and constants
    # must remain distinct, including zero, the high bit and all ones.
    lines = []
    for row in range(128):
        value = (row * 0x81010101) & 0xFFFFFFFF if row < 127 else 0xFFFFFFFF
        lines += [
            f"L{row}: define D{row} 0x{value:08x}",
            f"LDI r1 D{row}",
            f"JMP L{127-row}",
        ]
    run_case(rtl_assembler, tmp_path, "\n".join(lines), flash_source=True)


@pytest.mark.parametrize("declaration,extra,code", [
    ("L{}: NOP", "other: HLT", 3),
    ("define D{} 0", "define other 0", 4),
    ("L{}: NOP", "define L127 1", 4),
    ("define D{} 0", "D127: HLT", 3),
])
def test_full_tables_reject_overflow_and_cross_table_reuse(
    rtl_assembler, tmp_path, declaration, extra, code
):
    # The standalone reference matches the flash assembler's 256 shared
    # entries. Keep the 128-entry cross-kind collision cases separate.
    length = 256 if "other" in extra else 128
    lines = [declaration.format(row) for row in range(length)]
    run_case(rtl_assembler, tmp_path, "\n".join(lines + [extra]), error=code, line=length+1)


def test_shifted_operands_and_long_names_keep_the_last_value(rtl_assembler, tmp_path):
    name = "N" * 48
    source = f"""start: define {name} 0b101
define COPY {name} // alias
CH r0 r01 r09 r15
shift: MAJ r10 r11 r12 r13
LDI r00 '\\377'
LDI r15 '\\x00'
BRS NZ shift
middle:
BR EQ start
LDW r0 r15 COPY
STW r15 r0 -2048
SYS SYS_EXIT
end: JMP end"""
    run_case(rtl_assembler, tmp_path, source)


@pytest.mark.parametrize("bad_line,code", [
    ("again: define again 17", 4),
    ("again: define missing", 4),
    ("again: BR EQ", 6),
    ("again: LDW r1 r2 1 2", 6),
    ("again: CH r1 r2 r3 r16", 6),
    ("again: LDI r20 9", 6),
    ("again: LDI r1 '\\400'", 2),
    ("again: LDI r1 0b1" + "0" * 32, 2),
    ("again: NOP a b c d e f", 6),
    ("again: NOP a b c d e f g", 2),
    ("define " + "N" * 49 + " 1", 2),
])
def test_bad_operands_do_not_reuse_preceding_fields(rtl_assembler, tmp_path, bad_line, code):
    source = "define VALID 0xffffffff\nseed: LDI r1 VALID\nCH r1 r2 r3 r4\n" + bad_line
    run_case(rtl_assembler, tmp_path, source, error=code, line=4)
