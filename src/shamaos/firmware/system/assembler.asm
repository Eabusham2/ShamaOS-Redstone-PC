; SYS_ASSEMBLE. All code, lexical classes and the ISA dictionary execute
; from flash. The CPU uses the 4 KiB backing page underneath the cache.
; r15 page, r14 cursor, r13 source end, r12 line, r11 output bytes, r10 pass.
; Page 0..63 request and temporaries, 64..159 eight token slices,
; 512..1023 bucket heads, 1024..4095 all 256 twelve-byte symbols.
; Every slice points into the disjoint, immutable RAM or flash source.
.asm_entry
LDIS r15 OS_BACKING
LEA r12 r0 1
LDIS r5 OS_RAM
CMP r3 r5
BRS.C .asm_range
SUB r6 r5 r3
CMP r6 r4
BRS.NC .asm_range
LEA r6 r0 4
CMP r4 r6
BRS.NC .asm_range
MOV r6 r3
ANDIS r6 3
BRS.NE .asm_range
CMP r2 r0
BRS.EQ .asm_range
LDIS r6 65536
CMP r6 r2
BRS.NC .asm_range
ADD r13 r1 r2
BRS.C .asm_range
; A caller cannot ask the privileged assembler to inspect or overwrite
; supervisor stacks, saved registers, allocation records or FS state.
MOV r7 r3
ADD r8 r3 r4
CALLS .asm_check_ram
CMP r6 r0
BRS.NE .asm_range
CMP r1 r5
BRS.C .asm_flash_source
CMP r5 r13
BRS.NC .asm_range
MOV r7 r1
MOV r8 r13
CALLS .asm_check_ram
CMP r6 r0
BRS.NE .asm_range
CMP r3 r13
BRS.C .asm_buffers_ok
ADD r6 r3 r4
CMP r1 r6
BRS.NC .asm_range
JMPS .asm_buffers_ok
.asm_flash_source
LDI r6 0x01000000
CMP r1 r6
BRS.NC .asm_range
ADDIS r6 FS_FLASH_BYTES
CMP r6 r13
BRS.NC .asm_range
.asm_buffers_ok
STW r15 r1 0
STW r15 r3 4
STW r15 r4 8
LEA r5 r0 1024
STW r15 r5 20
; Clear only bucket heads. Unreachable entries need no initialization.
LEA r6 r15 512
LEA r7 r15 1024
.asm_clear_table
STW r6 r0 0
ADDIS r6 4
CMP r6 r7
BRS.NC .asm_clear_table

MOV r10 r0
.asm_pass
LDW r14 r15 0
LEA r12 r0 1
MOV r11 r0
.asm_line
; Scan one logical line. r9 points to the next free token, r6 is its
; length, r7 the bucket hash and r8 the quote state. The scanner never
; requires a NUL terminator, including at the last byte of physical RAM.
STW r15 r0 28
LEA r9 r15 64
LDIS r3 ASM_CHARSET
LEA r2 r0 3
MOV r6 r0
MOV r7 r0
MOV r8 r0
.asm_scan
CMP r14 r13
BRS.C .asm_eof
LDB r5 r14 0
INC r14
ADD r4 r3 r5
LDB r4 r4 0
CMP r4 r0
BRS.NE .asm_punctuation
; Ordinary identifier or number. Fold ASCII case while deriving the
; bucket. The final lookup also compares the complete token.
CMP r8 r0
BRS.NE .asm_bad_token
MOV r1 r5
ORIS r1 32
SHL r4 r7 r2
ADD r7 r7 r4
XOR r7 r7 r1
INC r6
JMPS .asm_scan

.asm_punctuation
LEA r1 r0 6
CMP r4 r1
BRS.EQ .asm_quote
BRS.C .asm_bad_token
JMPS .asm_separator

.asm_quote
OR r1 r8 r6
BRS.NE .asm_bad_token
MOV r8 r5
LEA r6 r0 1
.asm_quote_loop
CMP r14 r13
BRS.C .asm_bad_token
LDB r5 r14 0
INC r14
INC r6
CMP r5 r8
BRS.EQ .asm_quoted
LEA r1 r0 92
CMP r5 r1
BRS.NE .asm_literal_byte
CMP r14 r13
BRS.C .asm_bad_token
LDB r5 r14 0
INC r14
INC r6
.asm_literal_byte
LEA r1 r0 10
CMP r5 r1
BRS.EQ .asm_bad_token
LEA r1 r0 13
CMP r5 r1
BRS.EQ .asm_bad_token
JMPS .asm_quote_loop
.asm_quoted
; Reject adjacent identifiers outside the closing quote.
LEA r8 r0 1
JMPS .asm_scan

.asm_eof
; Treat the missing final delimiter as an end-of-line sentinel.
INC r14
LEA r4 r0 2
MOV r5 r0
.asm_separator
CMP r6 r0
BRS.EQ .asm_delimiter
LEA r1 r0 48
CMP r1 r6
BRS.NC .asm_bad_token
LEA r1 r15 160
CMP r9 r1
BRS.C .asm_bad_token
SUB r1 r14 r6
DEC r1
STW r9 r1 0
STW r9 r6 4
ANDIS r7 255
STW r9 r7 8
ADDIS r9 12
MOV r6 r0
MOV r7 r0
MOV r8 r0
.asm_delimiter
DEC r4
BRS.EQ .asm_scan
DEC r4
BRS.EQ .asm_eol
DEC r4
BRS.EQ .asm_comment
DEC r4
BRS.EQ .asm_slash
; A colon belongs only to a first token. Keep it out of the spelling.
LEA r1 r15 76
CMP r9 r1
BRS.NE .asm_bad_token
LDW r1 r15 28
CMP r1 r0
BRS.NE .asm_bad_token
STW r15 r9 28
JMPS .asm_scan

.asm_slash
CMP r14 r13
BRS.C .asm_bad_token
LDB r5 r14 0
INC r14
LEA r1 r0 47
CMP r5 r1
BRS.NE .asm_bad_token
.asm_comment
LEA r1 r0 10
LEA r2 r0 13
.asm_comment_byte
CMP r14 r13
BRS.C .asm_tokens
LDB r5 r14 0
INC r14
CMP r5 r1
BRS.EQ .asm_tokens
CMP r5 r2
BRS.NE .asm_comment_byte
.asm_eol
; CRLF counts as one line.
LEA r1 r0 13
CMP r5 r1
BRS.NE .asm_tokens
CMP r14 r13
BRS.C .asm_tokens
LDB r1 r14 0
SUBIS r1 10
BRS.NE .asm_tokens
INC r14

.asm_tokens
STW r15 r9 24
LEA r9 r15 64
LDW r1 r15 24
CMP r9 r1
BRS.EQ .asm_next
LDW r1 r15 28
CMP r1 r0
BRS.NE .asm_label
LDW r1 r9 0
LDB r1 r1 0
SUBIS r1 46
BRS.NE .asm_mnemonic
.asm_label
CMP r10 r0
BRS.NE .asm_skip_label
CALLS .asm_valid_name
CMP r1 r0
BRS.EQ .asm_bad_token
; The next free record is shared by labels and definitions.
LDW r1 r15 20
LDIS r2 4096
CMP r1 r2
BRS.C .asm_dup
CALLS .asm_find
CMP r2 r0
BRS.NE .asm_dup
RSH1 r1 r11
RSH1 r1 r1
LEA r2 r0 1
CALLS .asm_insert
.asm_skip_label
ADDIS r9 12
LDW r1 r15 24
CMP r9 r1
BRS.EQ .asm_next
.asm_mnemonic
LEA r1 r0 1
CALLS .asm_builtin
CMP r8 r0
BRS.EQ .asm_unknown
LEA r3 r0 255
CMP r1 r3
BRS.EQ .asm_define
CMP r10 r0
BRS.NE .asm_encode
; Pass one records the exact width including all alias and branch forms.
ADDIS r11 4
LEA r3 r0 65
CMP r1 r3
BRS.EQ .asm_extra
LEA r3 r0 9
CMP r2 r3
BRS.EQ .asm_extra
LEA r3 r0 16
CMP r2 r3
BRS.NE .asm_next
.asm_extra
ADDIS r11 4
JMPS .asm_next

.asm_define
CMP r10 r0
BRS.NE .asm_next
LEA r1 r9 36
LDW r2 r15 24
CMP r1 r2
BRS.NE .asm_definition_error
ADDIS r9 12
CALLS .asm_valid_name
CMP r1 r0
BRS.EQ .asm_definition_error
; The next free record is shared by labels and definitions.
LDW r1 r15 20
LDIS r2 4096
CMP r1 r2
BRS.C .asm_definition_error
CALLS .asm_find
CMP r2 r0
BRS.NE .asm_definition_error
ADDIS r9 12
CALLS .asm_operand
CMP r2 r0
BRS.EQ .asm_constant
SUBIS r2 2
BRS.EQ .asm_bad_token
JMPS .asm_definition_error
.asm_constant
SUBIS r9 12
; Entry kind 2 is a nonnegative definition, kind 4 a signed negative.
ADD r2 r3 r3
ADDIS r2 2
CALLS .asm_insert
JMPS .asm_next

; The normal descriptor has a register count, an immediate class and
; the store bit. The high half selects conditional and variable forms.
.asm_encode
ADDIS r9 12
MOV r7 r2
LEA r3 r0 24
SHL r8 r1 r3
LEA r4 r0 128
CMP r7 r4
BRS.NC .asm_operands
LEA r4 r0 144
CMP r7 r4
BRS.NC .asm_dot_condition
; 0x90 BRH or BRS needs a separate condition. Plain BR also supports
; a single operand as a full-width absolute jump. RSH may have 2 or 3.
LEA r4 r0 146
CMP r7 r4
BRS.EQ .asm_rsh
LEA r4 r0 145
CMP r7 r4
BRS.NE .asm_condition
LEA r4 r9 12
LDW r5 r15 24
CMP r4 r5
BRS.NE .asm_condition
LDI r8 0x40000000
LEA r7 r0 16
JMPS .asm_operands

.asm_rsh
LEA r7 r0 2
LEA r4 r9 36
LDW r5 r15 24
CMP r4 r5
BRS.NE .asm_operands
LDI r8 0x28000000
INC r7
JMPS .asm_operands

.asm_condition
LEA r1 r9 24
LDW r2 r15 24
CMP r1 r2
BRS.NE .asm_bad_operand
STW r15 r8 32
LEA r1 r0 2
CALLS .asm_builtin
CMP r8 r0
BRS.EQ .asm_bad_operand
LDW r8 r15 32
ADDIS r9 12
MOV r7 r1
.asm_dot_condition
ANDIS r7 15
LEA r4 r0 20
SHL r7 r7 r4
OR r8 r8 r7
LEA r7 r0 16
LDI r4 0x47000000
CMP r8 r4
BRS.NC .asm_operands
LEA r7 r0 32

.asm_operands
MOV r6 r7
ANDIS r6 7
LEA r5 r0 20
MOV r4 r7
ANDIS r4 64
BRS.EQ .asm_regs
LEA r5 r0 16
.asm_regs
CMP r6 r0
BRS.EQ .asm_field
LDW r1 r15 24
CMP r9 r1
BRS.C .asm_bad_operand
LDW r1 r9 0
LDW r2 r9 4
LDB r3 r1 0
ORIS r3 32
SUBIS r3 114
BRS.NE .asm_bad_operand
DEC r2
BRS.EQ .asm_bad_operand
; Long zero-padded decimal register numbers are legal. Stop as soon
; as the value exceeds 15, before the small accumulator can wrap.
.asm_reg_digit
INC r1
LDB r4 r1 0
SUBIS r4 48
; A non-first digit can only follow zero or one.
SUBIS r4 10
BRS.C .asm_bad_operand
ADDIS r4 10
CMP r3 r0
BRS.EQ .asm_first_digit
DEC r3
BRS.NE .asm_bad_operand
LEA r3 r0 10
.asm_first_digit
ADD r3 r3 r4
DEC r2
BRS.NE .asm_reg_digit
LEA r1 r0 16
CMP r3 r1
BRS.C .asm_bad_operand
SHL r3 r3 r5
OR r8 r8 r3
ADDIS r9 12
DEC r6
BRS.EQ .asm_field
SUBIS r5 4
LEA r1 r0 8
CMP r5 r1
BRS.NE .asm_regs
; CH and MAJ use the low nibble for the fourth register.
MOV r5 r0
JMPS .asm_regs

.asm_field
LEA r1 r0 3
SHR r7 r7 r1
ANDIS r7 7
BRS.NE .asm_imm
LDW r1 r15 24
CMP r1 r9
BRS.NE .asm_bad_operand
JMPS .asm_word
.asm_imm
LDW r1 r15 24
LEA r2 r9 12
CMP r1 r2
BRS.NE .asm_bad_operand
STW r15 r8 32
STW r15 r7 36
CALLS .asm_operand
CMP r2 r0
BRS.NE .asm_error
LDW r8 r15 32
LDW r7 r15 36
DEC r7
BRS.EQ .asm_two
DEC r7
BRS.EQ .asm_unsigned_word
DEC r7
BRS.EQ .asm_signed20
DEC r7
BRS.EQ .asm_unsigned20
DEC r7
BRS.EQ .asm_unsigned24
DEC r7
BRS.EQ .asm_signed12
LDIS r4 4096
JMPS .asm_bound
.asm_unsigned_word
CMP r3 r0
BRS.NE .asm_bad_operand
JMPS .asm_two
.asm_signed20
; Sign-extending bit 19 must reconstruct the original input word.
LEA r3 r0 12
SHL r4 r1 r3
SAR r4 r4 r3
CMP r4 r1
BRS.NE .asm_bad_operand
ANDI r1 0xfffff
JMPS .asm_merge
.asm_unsigned20
LDI r4 0x100000
JMPS .asm_bound
.asm_unsigned24
LDI r4 0x1000000
.asm_bound
CMP r1 r4
BRS.C .asm_bad_operand
JMPS .asm_merge
.asm_signed12
; Signed offsets accept -2048 through 2047.
CMP r3 r0
BRS.NE .asm_negative_offset
LDIS r4 2048
CMP r1 r4
BRS.C .asm_bad_operand
JMPS .asm_merge
.asm_negative_offset
LDIS r4 -2048
CMP r1 r4
BRS.NC .asm_bad_operand
ANDIS r1 4095
.asm_merge
OR r8 r8 r1
.asm_word
LEA r2 r0 4
JMPS .asm_write
.asm_two
LEA r2 r0 8
.asm_write
; Reserve both words before writing either one. Caller commits a file
; only on success, so a later error cannot replace a good executable.
ADD r4 r11 r2
LDW r5 r15 8
CMP r5 r4
BRS.NC .asm_full
LDW r5 r15 4
ADD r5 r5 r11
MOV r11 r4
; A privileged STW to cache also writes the RAM backing. While the
; symbol page underneath is live, use cache-only halves in that page.
LDIS r3 ASM_SCRATCH
CMP r5 r3
BRS.NC .asm_cache_word
STW r5 r8 0
SUBIS r2 4
BRS.EQ .asm_next
.asm_last_word
STW r5 r1 4
JMPS .asm_next
.asm_cache_word
LDIS r7 16
STH r5 r8 0
SHR r8 r8 r7
STH r5 r8 2
SUBIS r2 4
BRS.EQ .asm_next
LEA r4 r5 4
CMP r4 r3
BRS.C .asm_last_word
STH r5 r1 4
SHR r1 r1 r7
STH r5 r1 6
.asm_next
INC r12
CMP r14 r13
BRS.NC .asm_line
CMP r10 r0
BRS.NE .asm_success
INC r10
JMPS .asm_pass
.asm_success
MOV r1 r11
MOV r2 r0
RET

.asm_range
LEA r2 r0 1
JMPS .asm_error
.asm_bad_token
LEA r2 r0 2
JMPS .asm_error
.asm_dup
LEA r2 r0 3
JMPS .asm_error
.asm_definition_error
LEA r2 r0 4
JMPS .asm_error
.asm_unknown
LEA r2 r0 5
JMPS .asm_error
.asm_bad_operand
LEA r2 r0 6
JMPS .asm_error
.asm_full
LEA r2 r0 7
.asm_error
LEA r1 r0 8
SHL r12 r12 r1
OR r2 r12 r2
MOV r1 r0
RET

; [r7,r8) lies entirely outside 0x2000..23ff and 0x2700..2fff.
.asm_check_ram
LDIS r6 0x2000
CMP r6 r8
BRS.C .asm_allowed
LDIS r6 0x3000
CMP r7 r6
BRS.C .asm_allowed
LDIS r6 0x2400
CMP r7 r6
BRS.NC .asm_blocked
LDIS r6 0x2700
CMP r6 r8
BRS.NC .asm_blocked
.asm_allowed
MOV r6 r0
.asm_blocked
RET

; r9 points at a token (absolute byte address, length, hash).
; Identifiers consist of letters, digits, dots or underscores and cannot
; begin with a digit. A literal cannot be redefined by a source line.
.asm_valid_name
LDW r3 r9 0
LDW r4 r9 4
MOV r1 r0
LDB r5 r3 0
SUBIS r5 48
LEA r6 r0 10
CMP r5 r6
BRS.NC .asm_name_end
LDIS r6 ASM_CHARSET
.asm_name_loop
LDB r5 r3 0
ADD r2 r6 r5
LDB r2 r2 0
CMP r2 r0
BRS.NE .asm_name_end
LEA r2 r0 43
CMP r5 r2
BRS.EQ .asm_name_end
LEA r2 r0 45
CMP r5 r2
BRS.EQ .asm_name_end
INC r3
DEC r4
BRS.NE .asm_name_loop
LEA r1 r0 1
.asm_name_end
RET

; Directory entries contain an offset into ASM_NAMES. Each collision
; bucket contains (length, namespace, opcode/value, format, spelling).
; r1 = namespace 1 instruction, 2 condition, 3 syscall.
; r8 = nonzero on success, r1 value and r2 descriptor.
.asm_builtin
LDIS r8 ASM_NAMES
LDW r4 r9 8
ADD r4 r4 r4
ADD r4 r4 r8
LDH r4 r4 0
CMP r4 r0
BRS.EQ .asm_miss
ADD r8 r8 r4
LDW r3 r9 4
.asm_probe
LDB r4 r8 0
CMP r4 r0
BRS.EQ .asm_miss
CMP r4 r3
BRS.NE .asm_next_builtin
LDB r5 r8 1
CMP r5 r1
BRS.NE .asm_next_builtin
LDW r5 r9 0
LEA r6 r8 4
CALLS .asm_match
CMP r2 r0
BRS.NE .asm_matched_builtin
.asm_next_builtin
ADD r8 r8 r4
ADDIS r8 4
JMPS .asm_probe
.asm_matched_builtin
LDB r1 r8 2
LDB r2 r8 3
RET
.asm_miss
MOV r8 r0
MOV r2 r0
RET

; Compare source bytes against another slice of identical length.
; Input length r3, pointers r5/r6. r1,r3,r8 and above survive.
.asm_match
ADD r7 r5 r3
.asm_match_char
LDB r2 r5 0
LDB r4 r6 0
ORIS r2 32
ORIS r4 32
CMP r2 r4
BRS.NE .asm_not_equal
INC r5
INC r6
CMP r5 r7
BRS.NC .asm_match_char
LEA r2 r0 1
RET
.asm_not_equal
; Preserve record length for a static collision bucket.
MOV r4 r3
MOV r2 r0
RET

; A dynamic entry is (source pointer, value, next offset, length, kind).
; Kind 1 label, 2 positive or zero definition, 3 built-in syscall,
; 4 negative definition. A zero result in r2 marks a miss.
.asm_find
LEA r1 r0 3
CALLS .asm_builtin
CMP r8 r0
BRS.EQ .asm_dynamic
LEA r2 r0 3
RET
.asm_dynamic
LDW r3 r9 4
LDW r8 r9 8
ADD r8 r8 r8
ADD r8 r8 r15
LDH r8 r8 512
.asm_probe_dynamic
CMP r8 r0
BRS.EQ .asm_miss
ORIS r8 OS_BACKING
LDB r4 r8 10
CMP r4 r3
BRS.NE .asm_follow
LDW r5 r9 0
LDW r6 r8 0
CALLS .asm_match
CMP r2 r0
BRS.NE .asm_matched_dynamic
.asm_follow
LDH r8 r8 8
JMPS .asm_probe_dynamic
.asm_matched_dynamic
LDW r1 r8 4
LDB r2 r8 11
RET

.asm_insert
LDW r8 r15 20
LDW r5 r9 8
ADD r5 r5 r5
ADD r5 r5 r15
LDH r6 r5 512
STH r5 r8 512
LEA r7 r8 12
STW r15 r7 20
ADD r8 r8 r15
LDW r4 r9 0
STW r8 r4 0
STW r8 r1 4
STH r8 r6 8
LDW r4 r9 4
STB r8 r4 10
STB r8 r2 11
RET

; Decode a single immediate. On success r1 is the 32-bit word, r2 zero,
; r3 the negative marker. Pass one sees earlier definitions but no labels.
.asm_operand
LDW r4 r9 0
LDW r5 r9 4
LDB r6 r4 0
MOV r3 r0
LEA r7 r0 39
CMP r6 r7
BRS.EQ .asm_char
LEA r7 r0 34
CMP r6 r7
BRS.EQ .asm_char
LEA r7 r0 45
CMP r6 r7
BRS.EQ .asm_negative
LEA r7 r0 43
CMP r6 r7
BRS.EQ .asm_sign
LEA r7 r6 -48
LEA r8 r0 10
CMP r7 r8
BRS.NC .asm_number
CALLS .asm_find
CMP r2 r0
BRS.EQ .asm_unresolved
LEA r3 r0 1
CMP r2 r3
BRS.NE .asm_found
CMP r10 r0
BRS.EQ .asm_unresolved
.asm_found
LEA r4 r0 4
CMP r2 r4
BRS.EQ .asm_signed_result
JMPS .asm_value
.asm_unresolved
LEA r2 r0 6
RET
.asm_invalid_value
LEA r2 r0 2
RET
.asm_negative
LEA r3 r0 1
.asm_sign
INC r4
DEC r5
BRS.EQ .asm_invalid_value
LDB r6 r4 0
.asm_number
MOV r1 r0
LEA r8 r6 -48
LEA r6 r0 10
LDI r7 429496729
CMP r8 r0
BRS.NE .asm_digit
LEA r8 r0 2
CMP r5 r8
BRS.NC .asm_digit
LDB r8 r4 1
ORIS r8 32
LEA r2 r0 120
CMP r8 r2
BRS.EQ .asm_hex
LEA r2 r0 98
CMP r8 r2
BRS.NE .asm_digit
LEA r6 r0 2
LDI r7 0x7fffffff
JMPS .asm_prefix
.asm_hex
LEA r6 r0 16
LDI r7 0x0fffffff
.asm_prefix
ADDIS r4 2
SUBIS r5 2
BRS.EQ .asm_invalid_value
.asm_digit
; Before multiply/add, compare against floor((2^32-1)/base). Only
; decimal has a restricted final digit at equality.
LDB r8 r4 0
LDIS r2 ASM_DIGITS
ADD r8 r8 r2
LDB r8 r8 0
CMP r8 r6
BRS.C .asm_invalid_value
CMP r7 r1
BRS.NC .asm_invalid_value
BRS.NE .asm_accumulate
LEA r2 r0 10
CMP r6 r2
BRS.NE .asm_accumulate
LEA r2 r0 6
CMP r8 r2
BRS.C .asm_invalid_value
.asm_accumulate
MUL r1 r1 r6
ADD r1 r1 r8
INC r4
DEC r5
BRS.NE .asm_digit
CMP r3 r0
BRS.EQ .asm_value
CMP r1 r0
BRS.EQ .asm_value
LDI r7 0x80000000
CMP r7 r1
BRS.NC .asm_invalid_value
NEG r1 r1
.asm_signed_result
LEA r3 r0 1
MOV r2 r0
RET
.asm_value
MOV r3 r0
MOV r2 r0
RET

; The scanner consumed and checked the closing quote, including escapes.
.asm_char
SUBIS r5 2
BRS.EQ .asm_invalid_value
LDB r1 r4 1
LEA r6 r0 92
CMP r1 r6
BRS.EQ .asm_escaped
LEA r6 r0 128
CMP r1 r6
BRS.C .asm_invalid_value
DEC r5
BRS.NE .asm_invalid_value
JMPS .asm_value
.asm_escaped
DEC r5
BRS.EQ .asm_invalid_value
LDB r1 r4 2
LEA r6 r0 120
CMP r1 r6
BRS.EQ .asm_hex_byte
LEA r6 r1 -48
LEA r7 r0 8
CMP r6 r7
BRS.NC .asm_octal_byte
DEC r5
BRS.NE .asm_invalid_value
LEA r6 r0 92
CMP r1 r6
BRS.EQ .asm_value
LEA r6 r0 34
CMP r1 r6
BRS.EQ .asm_value
LEA r6 r0 39
CMP r1 r6
BRS.EQ .asm_value
LEA r6 r0 110
CMP r1 r6
BRS.NE .asm_maybe_cr
LEA r1 r0 10
JMPS .asm_value
.asm_maybe_cr
LEA r6 r0 114
CMP r1 r6
BRS.NE .asm_maybe_tab
LEA r1 r0 13
JMPS .asm_value
.asm_maybe_tab
SUBIS r1 116
BRS.NE .asm_invalid_value
LEA r1 r0 9
JMPS .asm_value
.asm_hex_byte
SUBIS r5 3
BRS.NE .asm_invalid_value
LEA r5 r0 2
LEA r6 r0 16
LEA r7 r0 4
ADDIS r4 3
JMPS .asm_byte_loop
.asm_octal_byte
LEA r7 r0 3
CMP r7 r5
BRS.NC .asm_invalid_value
LEA r6 r0 8
ADDIS r4 2
.asm_byte_loop
MOV r1 r0
LDIS r2 ASM_DIGITS
.asm_byte_digit
LDB r8 r4 0
ADD r8 r8 r2
LDB r8 r8 0
CMP r8 r6
BRS.C .asm_invalid_value
SHL r1 r1 r7
OR r1 r1 r8
INC r4
DEC r5
BRS.NE .asm_byte_digit
LDIS r8 256
CMP r1 r8
BRS.C .asm_invalid_value
JMPS .asm_value
