; ShamaOS Editor. Fully editable 64 KiB sources, insertion cursor, named files,
; visible menus, Cancel-first delete, checked assembly and durable close state.
; r5 view byte, r6 filename length, r7 source length, r8 mode, r9 selection,
; r10 open handle, r11 file type, r15 insertion cursor. Syscalls preserve r3-r15.
; Context +0 handle,+4 type,+8 length,+12 handoff magic,+16 name length,
; +20 dirty,+24 cursor,+28 view,+32 diagnostic,+40 return mode,+44 name input
; length,+48 assembled size,+52 cursor x,+56 cursor y,+64 assembly output pointer.
define CTX 0x00002600
define NAME 0x00002400
define NAME_EDIT 0x00002430
define BIN_NAME 0x00002460
define TEXT 0x00004000
define CAPACITY 65535
define GPU_TEXT 0x020004a0
define MAGIC 0x5348414d
MOV r5 r0
MOV r6 r0
MOV r7 r0
MOV r8 r0
MOV r9 r0
MOV r10 r0
LDIS r11 1
MOV r15 r0
LDIS r14 CTX
LDW r1 r14 12
LDI r2 MAGIC
CMP r1 r2
BRS.NE .fresh
LDW r10 r14 0
LDW r11 r14 4
LDW r7 r14 8
LDW r6 r14 16
LDW r15 r14 24
STW r14 r0 12
; Detect growth during handoff. Reserve the guard byte only during the read.
LEA r3 r7 1
MOV r1 r3
SYS SYS_EDITOR_RESIZE
CMP r2 r0
BRS.NE .handoff_short
MOV r1 r10
LDIS r2 TEXT
SYS SYS_FILE_READ
CMP r2 r0
BRS.NE .handoff_error
CMP r1 r7
BRS.NE .handoff_short
CALLS .trim
JMPS .back_edit
.handoff_short
LDIS r2 9
.handoff_error
MOV r4 r2
MOV r1 r10
SYS SYS_FILE_CLOSE
MOV r1 r0
SYS SYS_EDITOR_RESIZE
MOV r10 r0
MOV r6 r0
MOV r7 r0
MOV r15 r0
MOV r2 r4
JMPS .error
.fresh
STW r14 r0 20
STW r14 r0 32
STW r14 r0 36
.redraw
CALLS .sync
LEA r1 r8 512
MOV r2 r9
LDIS r14 CTX
LDW r3 r14 32
SYS SYS_UI_EDITOR_VIEW
CALLS .draw_content
.loop
; Redraw already published the complete document. Idle polling has no writes.
SYS SYS_GET_EVENT
CMP r1 r0
BRS.EQ .idle
; Publish a sequence-locked source transaction for asynchronous close/save.
LDIS r14 CTX
LDW r12 r14 36
ORIS r12 1
STW r14 r12 36
LDIS r14 10
SHR r12 r1 r14
ANDIS r12 255
LDIS r14 18
SHR r13 r1 r14
ANDIS r13 255
CMP r8 r0
BRS.EQ .menu
MOV r14 r8
SUBIS r14 3
BRS.EQ .edit
DEC r14
BRS.EQ .actions
DEC r14
BRS.EQ .confirm
SUBIS r14 3
BRS.EQ .diagnostic
JMPS .name_input
.menu
SUBIS r12 0x10
BRS.EQ .menu_up
DEC r12
BRS.EQ .menu_down
SUBIS r12 3
BRS.NE .universal
CMP r9 r0
BRS.EQ .new_text
LDIS r14 1
CMP r9 r14
BRS.EQ .new_program
LDIS r1 2
CALLS .sync
SYS SYS_APP_LAUNCH
JMPS .loop
.menu_up
CMP r9 r0
BRS.EQ .unchanged
DEC r9
JMPS .select
.menu_down
LDIS r14 2
JMPS .advance
.new_text
LDIS r4 1
JMPS .new_document
.new_program
LDIS r4 2
.new_document
; Keep the old document until the new file really exists.
CALLS .save
CMP r2 r0
BRS.NE .error
CMP r10 r0
BRS.NE .new_ready
LDIS r1 1
SYS SYS_EDITOR_RESIZE
CMP r2 r0
BRS.NE .capacity_error
.new_ready
LDIS r14 CTX
STW r14 r11 60
MOV r11 r4
MOV r8 r4
.new_name
LDIS r14 CTX
STW r14 r0 44
JMPS .redraw
.name_input
SUBIS r12 0x15
BRS.EQ .name_cancel
ADDIS r12 20
BRS.NE .universal
LDIS r14 13
CMP r13 r14
BRS.EQ .name_enter
LDIS r14 CTX
LDW r4 r14 44
LDIS r14 8
CMP r13 r14
BRS.EQ .name_backspace
LDIS r14 32
CMP r13 r14
BRS.LT .unchanged
LDIS r14 126
CMP r13 r14
BRS.GT .unchanged
LDIS r14 43
CMP r4 r14
BRS.GE .capacity_error
LDIS r14 NAME_EDIT
ADD r14 r14 r4
STB r14 r13 0
MOV r3 r4
INC r4
LDIS r2 1
JMPS .name_length
.name_backspace
CMP r4 r0
BRS.EQ .unchanged
DEC r4
MOV r3 r4
LDIS r14 NAME_EDIT
ADD r14 r14 r4
LDB r13 r14 0
MOV r2 r0
.name_length
; Append or erase just the affected glyph at the end of the filename.
LDIS r14 CTX
STW r14 r4 44
LDIS r1 19
CALLS .command
LDIS r1 17
CALLS .command
LDIS r1 6
MUL r3 r3 r1
ADDIS r3 4
LDIS r4 44
MOV r2 r13
LDIS r1 11
CALLS .command
LDIS r1 17
LDIS r2 1
CALLS .command
CALLS .draw_finish
JMPS .unchanged
.name_cancel
LDIS r14 2
CMP r8 r14
BRS.GT .name_cancel_ready
LDIS r14 CTX
LDW r11 r14 60
.name_cancel_ready
CMP r10 r0
BRS.GT .back_edit
.release
MOV r1 r0
SYS SYS_EDITOR_RESIZE
MOV r8 r0
MOV r9 r0
JMPS .redraw
.name_enter
LDIS r14 CTX
LDW r4 r14 44
CMP r4 r0
BRS.EQ .redraw
CALLS .finish_name
CMP r2 r0
BRS.NE .error
LDIS r14 6
CMP r8 r14
BRS.EQ .rename
LDIS r14 7
CMP r8 r14
BRS.EQ .save_as
; Create is exclusive. A rejected name never destroys the previous file.
LDIS r1 NAME_EDIT
MOV r2 r11
SYS SYS_FILE_CREATE
CMP r2 r0
BRS.NE .error
PUSH r1
MOV r1 r10
CMP r1 r0
BRS.LE .new_handle
SYS SYS_FILE_CLOSE
.new_handle
POP r10
MOV r6 r4
CALLS .commit_name
MOV r7 r0
MOV r15 r0
MOV r5 r0
CALLS .trim
LDIS r14 CTX
STW r14 r0 20
JMPS .back_edit
.rename
MOV r1 r10
LDIS r2 NAME_EDIT
SYS SYS_FILE_RENAME
CMP r2 r0
BRS.NE .error
MOV r6 r4
CALLS .commit_name
JMPS .back_edit
.save_as
LDIS r1 NAME_EDIT
MOV r2 r11
SYS SYS_FILE_CREATE
CMP r2 r0
BRS.NE .error
PUSH r10
MOV r10 r1
CALLS .write_current
CMP r2 r0
BRS.NE .save_as_fail
POP r1
CMP r1 r0
BRS.LE .save_as_done
SYS SYS_FILE_CLOSE
.save_as_done
MOV r6 r4
CALLS .commit_name
JMPS .back_edit
.save_as_fail
PUSH r2
MOV r1 r10
SYS SYS_FILE_DELETE
POP r2
POP r10
JMPS .error
.edit
DEC r12
BRS.EQ .key
SUBIS r12 19
BRS.EQ .save_action
DEC r12
BRS.EQ .open_actions
ADDIS r12 5
.arrow
; Controller 10..13 and keyboard 80..83 share a zero-based selector.
BRS.EQ .up
DEC r12
BRS.EQ .down
DEC r12
BRS.EQ .left
DEC r12
BRS.EQ .right
JMPS .universal
.key
MOV r12 r13
SUBIS r12 0x80
BRS.GE .arrow
; r12 holds key - 128. DEL, backspace, tab and enter precede ASCII.
INC r12
BRS.EQ .delete_char
ADDIS r12 119
BRS.EQ .backspace
DEC r12
BRS.EQ .insert
SUBIS r12 4
BRS.EQ .newline
SUBIS r12 19
BRS.LT .unchanged
JMPS .insert
.newline
LDIS r13 10
.insert
LDIS r14 CAPACITY
CMP r7 r14
BRS.GE .capacity_error
; Never shift the tail until the next page is owned.
MOV r1 r7
ANDIS r1 4095
BRS.NE .insert_fits
CMP r7 r0
BRS.EQ .insert_fits
LEA r1 r7 1
SYS SYS_EDITOR_RESIZE
CMP r2 r0
BRS.NE .capacity_error
LDIS r9 -1
.insert_fits
LDIS r2 TEXT
ADD r1 r2 r7
ADD r2 r2 r15
.insert_shift
CMP r1 r2
BRS.LE .insert_here
LDB r3 r1 -1
STB r1 r3 0
DEC r1
JMPS .insert_shift
.insert_here
STB r2 r13 0
INC r7
INC r15
CALLS .dirty
; Append changes at most one glyph unless it scrolls the document.
CMP r9 r0
BRS.NEG .show_cursor
CMP r15 r7
BRS.NE .show_cursor
LDIS r14 CTX
LDW r3 r14 52
LDW r4 r14 56
LDIS r1 10
CMP r13 r1
BRS.EQ .append_line
LDIS r1 291
CMP r3 r1
BRS.NE .append_glyph
.append_line
LDIS r1 133
CMP r4 r1
BRS.GE .show_cursor
LDIS r3 3
ADDIS r4 10
LDIS r1 10
CMP r13 r1
BRS.NE .append_glyph
LDIS r9 -1
JMPS .position
.append_glyph
LDIS r1 11
MOV r2 r13
INC r3
SUBIS r4 7
CALLS .command
ADDIS r3 5
ADDIS r4 7
.position
STW r14 r3 52
STW r14 r4 56
CALLS .draw_cursor
JMPS .loop
.backspace
CMP r15 r0
BRS.EQ .unchanged
DEC r15
.delete_char
CMP r15 r7
BRS.GE .unchanged
LDIS r2 TEXT
ADD r1 r2 r15
ADD r2 r2 r7
.delete_shift
INC r1
CMP r1 r2
BRS.GE .delete_done
LDB r3 r1 0
STB r1 r3 -1
JMPS .delete_shift
.delete_done
DEC r7
MOV r1 r7
ANDIS r1 4095
BRS.NE .delete_keep
CALLS .trim
CMP r7 r0
BRS.EQ .delete_keep
LDIS r9 -1
.delete_keep
CALLS .dirty
JMPS .show_cursor
.left
CMP r15 r0
BRS.EQ .unchanged
DEC r15
JMPS .show_cursor
.right
CMP r15 r7
BRS.GE .unchanged
INC r15
JMPS .show_cursor
.up
MOV r1 r15
CALLS .line_start
MOV r3 r1
SUB r4 r15 r1
CMP r1 r0
BRS.EQ .unchanged
DEC r1
CALLS .line_start
ADD r15 r1 r4
DEC r3
CMP r15 r3
BRS.LE .show_cursor
MOV r15 r3
JMPS .show_cursor
.down
MOV r1 r15
CALLS .line_start
SUB r4 r15 r1
MOV r1 r15
CALLS .line_end
CMP r1 r7
BRS.GE .unchanged
INC r1
MOV r3 r1
CALLS .line_end
ADD r15 r3 r4
CMP r15 r1
BRS.LE .show_cursor
MOV r15 r1
.show_cursor
; Keep the current top while the insertion point fits. Scan at most
; eight rows back, so even the last byte of a 65535-byte line is cheap.
MOV r1 r15
LDIS r2 TEXT
LDIS r3 7
LDIS r4 48
LDIS r14 10
.view_scan
CMP r1 r5
BRS.EQ .visible
CMP r1 r0
BRS.EQ .view_top
ADD r12 r2 r1
LDB r12 r12 -1
CMP r12 r14
BRS.EQ .view_newline
DEC r4
BRS.GE .view_keep
LDIS r4 47
JMPS .view_previous
.view_newline
LDIS r4 48
.view_previous
DEC r3
BRS.LT .view_top
.view_keep
DEC r1
JMPS .view_scan
.view_top
MOV r5 r1
ORIS r9 1
.visible
; Page changes affect the usage meter. Cursor moves within the window
; need no copy. Reflow and scrolling only erase the editor text band.
CMP r9 r0
BRS.NEG .back_edit
CALLS .sync
CMP r9 r0
BRS.NE .reflow
LDIS r9 -1
JMPS .present
.reflow
LDIS r1 17
MOV r2 r0
CALLS .command
PUSH r5
LDIS r1 8
MOV r2 r0
LDIS r3 56
LDIS r4 320
LDIS r5 80
CALLS .command
POP r5
LDIS r1 17
LDIS r2 1
CALLS .command
.present
CALLS .draw_document
JMPS .loop
.line_start
CMP r1 r0
BRS.EQ .line_return
LDIS r2 TEXT
ADD r2 r2 r1
LDB r2 r2 -1
LDIS r12 10
CMP r2 r12
BRS.EQ .line_return
DEC r1
JMPS .line_start
.line_end
CMP r1 r7
BRS.GE .line_return
LDIS r2 TEXT
ADD r2 r2 r1
LDB r2 r2 0
LDIS r12 10
CMP r2 r12
BRS.EQ .line_return
INC r1
JMPS .line_end
.line_return
RET
.open_actions
LDIS r8 4
MOV r9 r0
JMPS .redraw
.actions
SUBIS r12 0x15
BRS.EQ .back_edit
ADDIS r12 5
BRS.EQ .menu_up
DEC r12
BRS.EQ .action_down
SUBIS r12 3
BRS.NE .universal
CMP r9 r0
BRS.EQ .save_action
MOV r14 r9
DEC r14
BRS.EQ .save_as_action
DEC r14
BRS.EQ .rename_action
DEC r14
BRS.EQ .delete_action
SUBIS r14 2
BRS.LE .assemble_action
DEC r14
BRS.EQ .new_text
DEC r14
BRS.EQ .new_program
CALLS .sync
SYS SYS_EXIT
JMPS .loop
.action_down
LDIS r14 8
.advance
CMP r9 r14
BRS.GE .unchanged
INC r9
.select
CALLS .sync
LEA r1 r8 256
MOV r2 r9
SYS SYS_UI_EDITOR_VIEW
JMPS .loop
.save_action
CALLS .save
CMP r2 r0
BRS.NE .error
JMPS .back_edit
.save_as_action
LDIS r8 7
JMPS .new_name
.rename_action
LDIS r8 6
JMPS .new_name
.delete_action
LDIS r8 5
MOV r9 r0
JMPS .redraw
.assemble_action
LDIS r14 2
CMP r11 r14
BRS.NE .type_error
CALLS .save
CMP r2 r0
BRS.NE .error
; Use any aligned tail of a single-page document first. On output overflow
; retry with the full staging capacity, reading from the committed source.
LDIS r1 TEXT
MOV r12 r0
LDIS r14 4092
CMP r7 r14
BRS.GT .assembly_from_file
ADD r3 r1 r7
LEA r3 r3 3
ANDIS r3 -4
LDIS r4 0x5000
SUB r4 r4 r3
JMPS .assembly_buffer_ready
.assembly_from_file
LDIS r4 0x3ffc
CMP r7 r4
BRS.GE .source_saved
MOV r1 r4
SYS SYS_EDITOR_RESIZE
CMP r2 r0
BRS.NE .capacity_error
.source_saved
MOV r1 r10
SYS SYS_FILE_STAT
CMP r2 r7
BRS.NE .source_changed
; STAT packs the block number in bits 31..16; flash blocks are 256 bytes.
ANDIS r1 0xffff0000
LDIS r3 8
SHR r1 r1 r3
ORI r1 0x01000000
MOV r12 r1
LDIS r3 TEXT
.assembly_buffer_ready
LDIS r14 CTX
STW r14 r3 64
MOV r2 r7
MOV r13 r4
SYS SYS_ASSEMBLE
CMP r2 r0
BRS.EQ .assembled
CMP r12 r0
BRS.NE .restore_assembly
MOV r3 r2
ANDIS r3 255
SUBIS r3 7
BRS.EQ .assembly_from_file
JMPS .error
.assembled
MOV r13 r1
LDIS r14 CTX
STW r14 r1 48
CALLS .save_binary
CMP r2 r0
BRS.NE .restore_assembly
LDIS r14 4
CMP r9 r14
BRS.EQ .restore_assembly
LDIS r14 CTX
LDW r2 r14 48
LDW r1 r14 64
CALLS .sync
SYS SYS_RUN_BUFFER
JMPS .restore_assembly
.source_changed
LDIS r2 9
JMPS .trim_assembly
.restore_assembly
CMP r12 r0
BRS.EQ .assembly_result
; Restore only the overlapped source, even after partial assembly failure.
CMP r13 r7
BRS.LE .restore_prefix
MOV r13 r7
.restore_prefix
CMP r13 r0
BRS.EQ .trim_assembly
LDIS r3 TEXT
.restore_word
LDW r1 r12 0
STW r3 r1 0
LEA r12 r12 4
LEA r3 r3 4
SUBIS r13 4
BRS.GT .restore_word
.trim_assembly
MOV r4 r2
CALLS .trim
MOV r2 r4
.assembly_result
CMP r2 r0
BRS.NE .error
JMPS .back_edit
.confirm
SUBIS r12 0x10
BRS.EQ .cancel_select
DEC r12
BRS.EQ .delete_select
DEC r12
BRS.EQ .cancel_select
DEC r12
BRS.EQ .delete_select
SUBIS r12 2
BRS.EQ .back_edit
INC r12
BRS.NE .universal
CMP r9 r0
BRS.EQ .back_edit
MOV r1 r10
SYS SYS_FILE_DELETE
CMP r2 r0
BRS.NE .error
MOV r10 r0
MOV r6 r0
MOV r7 r0
MOV r15 r0
MOV r5 r0
LDIS r14 CTX
STW r14 r0 20
JMPS .release
.cancel_select
CMP r9 r0
BRS.EQ .unchanged
MOV r9 r0
JMPS .select
.delete_select
CMP r9 r0
BRS.NE .unchanged
LDIS r9 1
JMPS .select
.back_edit
LDIS r8 3
MOV r9 r0
JMPS .redraw
.capacity_error
LDIS r2 9
JMPS .error
.type_error
LDIS r2 10
.error
LDIS r14 CTX
STW r14 r2 32
STW r14 r8 40
LDIS r8 8
JMPS .redraw
.diagnostic
SUBIS r12 0x14
BRS.EQ .diagnostic_back
DEC r12
BRS.NE .universal
.diagnostic_back
LDIS r14 CTX
LDW r8 r14 40
STW r14 r0 32
JMPS .redraw
.universal
CALLS .sync
SYS SYS_APP_EVENT
JMPS .redraw
.unchanged
CALLS .sync
JMPS .loop
.idle
SYS SYS_YIELD
JMPS .loop

.sync
; r1/r2 can hold a pending syscall; r12/r13 can hold flash restoration state.
LDIS r14 CTX
STW r14 r10 0
STW r14 r11 4
STW r14 r7 8
STW r14 r6 16
STW r14 r15 24
STW r14 r5 28
LDW r3 r14 36
INC r3
ANDIS r3 -2
STW r14 r3 36
RET
.dirty
ORIS r9 1
LDIS r1 1
LDIS r14 CTX
STW r14 r1 20
JMPS .sync
.save
LDIS r14 CTX
LDW r1 r14 20
CMP r1 r0
BRS.NE .write_current
MOV r2 r0
RET
.write_current
CMP r10 r0
BRS.LE .save_no_name
MOV r1 r10
LDIS r2 TEXT
MOV r3 r7
SYS SYS_FILE_WRITE
CMP r2 r0
BRS.NE .save_return
LDIS r14 CTX
STW r14 r0 20
.save_return
RET
.save_no_name
LDIS r2 10
RET
.finish_name
; r4 is typed length. Existing '.xxx' is preserved; otherwise add .TXT/.ASM.
MOV r2 r0
LDIS r1 NAME_EDIT
ADD r1 r1 r4
LDIS r14 4
CMP r4 r14
BRS.LT .append_extension
LDB r3 r1 -4
LDIS r14 46
CMP r3 r14
BRS.EQ .name_terminate
.append_extension
LDIS r14 39
CMP r4 r14
BRS.GT .name_too_long
LDI r3 0x5458542e
LDIS r14 2
CMP r11 r14
BRS.NE .extension_ready
LDI r3 0x4d53412e
.extension_ready
; Write bytes so every filename length remains valid on the aligned-word bus.
LDIS r2 4
LDIS r14 8
.extension_byte
STB r1 r3 0
SHR r3 r3 r14
INC r1
DEC r2
BRS.NE .extension_byte
LEA r4 r4 4
.name_terminate
STB r1 r0 0
RET
.name_too_long
LDIS r2 9
RET
.commit_name
LDIS r1 NAME_EDIT
LDIS r2 NAME
.copy_name
MOV r3 r6
.commit_loop
LDB r14 r1 0
STB r2 r14 0
INC r1
INC r2
DEC r3
BRS.GE .commit_loop
RET
.trim
MOV r1 r7
CMP r1 r0
BRS.NE .resize
INC r1
.resize
SYS SYS_EDITOR_RESIZE
RET
.save_binary
; Only reached after a successful complete assembly. Last good BIN is retained
; if compilation or replacement write fails. Name length excludes its NUL.
LDIS r1 NAME
LDIS r2 BIN_NAME
CALLS .copy_name
LEA r1 r2 -1
LDIS r14 4
CMP r6 r14
BRS.LT .binary_append
LDB r3 r1 -4
LDIS r14 46
CMP r3 r14
BRS.EQ .binary_replace
.binary_append
LDIS r14 39
CMP r6 r14
BRS.GT .binary_conflict
LDIS r14 46
STB r1 r14 0
LEA r1 r1 4
JMPS .binary_upper
.binary_replace
; The filesystem is case-sensitive. Match factory .asm to its .bin,
; and refuse any case of .bin as a source name.
LDIS r14 8
LDB r3 r1 -1
SHL r3 r3 r14
LDB r2 r1 -2
OR r3 r3 r2
SHL r3 r3 r14
LDB r2 r1 -3
OR r3 r3 r2
LDI r14 0x6d7361
CMP r3 r14
BRS.EQ .binary_lower
ORI r3 0x202020
LDI r14 0x6e6962
CMP r3 r14
BRS.EQ .binary_conflict
.binary_upper
LDI r14 0x4e4942
JMPS .binary_open
.binary_lower
LDI r14 0x6e6962
.binary_open
CALLS .binary_suffix
SYS SYS_FILE_OPEN
CMP r2 r0
BRS.EQ .binary_check_type
; Keep a previously assembled uppercase sibling on older installations.
SUBIS r14 110
BRS.NE .binary_create
LDIS r1 BIN_NAME
ADD r1 r1 r6
LDI r14 0x4e4942
CALLS .binary_suffix
SYS SYS_FILE_OPEN
CMP r2 r0
BRS.EQ .binary_check_type
LDIS r1 BIN_NAME
ADD r1 r1 r6
LDI r14 0x6e6962
CALLS .binary_suffix
.binary_create
LDIS r1 BIN_NAME
LDIS r2 3
SYS SYS_FILE_CREATE
CMP r2 r0
BRS.NE .binary_return
JMPS .binary_handle
.binary_check_type
PUSH r1
SYS SYS_FILE_STAT
LDIS r3 255
AND r3 r1 r3
LDIS r4 3
CMP r3 r4
BRS.EQ .binary_type_ok
POP r1
SYS SYS_FILE_CLOSE
JMPS .binary_conflict
.binary_type_ok
POP r1
.binary_handle
PUSH r1
LDIS r14 CTX
LDW r3 r14 48
LDW r2 r14 64
SYS SYS_FILE_WRITE
MOV r4 r2
POP r1
SYS SYS_FILE_CLOSE
MOV r2 r4
.binary_return
RET
.binary_conflict
LDIS r2 11
RET
.binary_suffix
LDIS r3 8
STB r1 r14 -3
SHR r14 r14 r3
STB r1 r14 -2
SHR r14 r14 r3
STB r1 r14 -1
STB r1 r0 0
LDIS r1 BIN_NAME
RET

.draw_content
; The GPU grants text access only after the last command finishes.
; Fence at presentation, not between successive staging writes.
CMP r2 r0
BRS.NE .content_ready
LDIS r1 0x13
CALLS .command
.content_ready
LDIS r2 44
LDIS r3 NAME
MOV r4 r6
MOV r1 r8
DEC r1
BRS.EQ .draw_candidate
DEC r1
BRS.EQ .draw_candidate
SUBIS r1 4
BRS.EQ .draw_candidate
DEC r1
BRS.NE .draw_name_ready
.draw_candidate
LDIS r3 NAME_EDIT
LDIS r14 CTX
LDW r4 r14 44
.draw_name_ready
CALLS .draw_span
LDIS r1 8
CMP r8 r1
BRS.EQ .draw_diagnostic
LDIS r1 3
CMP r8 r1
BRS.NE .draw_finish
; Eight readable logical lines, at most 48 characters each.
.draw_document
MOV r1 r5
LDIS r2 56
.draw_line
MOV r3 r1
MOV r4 r0
.draw_count
CMP r1 r15
BRS.NE .draw_not_cursor
LDIS r12 CTX
LDIS r13 6
MUL r13 r4 r13
; Put the cross in the gap beside and below the 5x7 glyphs.
LEA r13 r13 3
STW r12 r13 52
LEA r13 r2 7
STW r12 r13 56
; An exact wrap may still move this cursor to the following line.
CMP r9 r0
BRS.GE .draw_not_cursor
LDIS r14 48
CMP r4 r14
BRS.NE .draw_cursor
.draw_not_cursor
CMP r1 r7
BRS.GE .draw_last
LDIS r12 TEXT
ADD r12 r12 r1
LDB r13 r12 0
LDIS r14 10
CMP r13 r14
BRS.EQ .draw_newline
LDIS r14 48
CMP r4 r14
BRS.GE .draw_line_ready
INC r4
INC r1
JMPS .draw_count
.draw_newline
INC r1
.draw_line_ready
CALLS .draw_source_span
LEA r2 r2 10
LDIS r14 136
CMP r2 r14
BRS.LT .draw_line
JMPS .draw_cursor
.draw_last
CALLS .draw_source_span
.draw_cursor
LDIS r12 CTX
LDW r2 r12 52
LDW r3 r12 56
LDIS r4 1
LDIS r1 0x12
CALLS .command
CMP r9 r0
MOV r9 r0
BRS.NEG .only_cursor
; Finish the mirror before accepting edits.
LDIS r1 20
CALLS .command
LDIS r1 19
JMPS .present_now
.only_cursor
LDIS r1 0x15
JMPS .present_now
.draw_diagnostic
; Packed hardware error -> explicit decimal source line and hex error code.
LDI r3 GPU_TEXT
LDI r12 0x454e494c
STW r3 r12 0
LDI r12 0x45444f43
STW r3 r12 12
LDIS r12 32
STB r3 r12 4
STB r3 r12 10
STB r3 r12 11
STB r3 r12 16
LDIS r14 CTX
LDW r4 r14 32
LDIS r2 8
SHR r1 r4 r2
LDIS r2 9
LDIS r13 10
.diag_decimal
MOD r12 r1 r13
LEA r12 r12 48
ADD r14 r3 r2
STB r14 r12 0
DIV r1 r1 r13
DEC r2
LDIS r14 5
CMP r2 r14
BRS.GE .diag_decimal
LDIS r2 4
LEA r3 r3 17
.diag_hex
SHR r12 r4 r2
ANDIS r12 15
LDIS r13 10
CMP r12 r13
BRS.LT .diag_digit
LDIS r13 55
JMPS .diag_emit
.diag_digit
LDIS r13 48
.diag_emit
ADD r12 r12 r13
STB r3 r12 0
INC r3
SUBIS r2 4
CMP r2 r0
BRS.GE .diag_hex
LDIS r4 19
LDIS r2 56
CALLS .submit_text

.draw_finish
LDIS r1 0x14
.present_now
CALLS .command
SYS SYS_GPU_FENCE
RET
.draw_source_span
CMP r9 r0
BRS.NEG .skip_span
LDIS r14 TEXT
ADD r3 r3 r14
.draw_span
; RAM pointer r3, count r4, y r2. Only r1/r2 carry caller row/index state.
; Scratch r3,r4,r12..14.
CMP r4 r0
BRS.LE .skip_span
PUSH r1
LDI r12 GPU_TEXT
ADD r1 r3 r4
.span_copy
LDB r13 r3 0
LDIS r14 9
CMP r13 r14
BRS.NE .span_char
LDIS r13 32
.span_char
STB r12 r13 0
INC r3
INC r12
CMP r3 r1
BRS.LT .span_copy
CALLS .submit_text
POP r1
.skip_span
RET

.submit_text
LDI r12 0x02000000
LDIS r1 160
STW r12 r1 8
STW r12 r4 12
LDIS r1 4
STW r12 r1 16
STW r12 r2 20
LDIS r1 12
JMPS .issue
; The GPU snapshots arguments on submit. Keep each full frame fenced.
.command
LDI r12 0x02000000
STW r12 r2 8
STW r12 r3 12
STW r12 r4 16
STW r12 r5 20
.issue
STW r12 r1 4
LDIS r1 1
STW r12 r1 40
RET
