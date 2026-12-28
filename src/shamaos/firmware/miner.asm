; Bitcoin Miner / native and software double SHA-256
; A Start/resume, B Stop/save, UP new generation, DOWN live,
; LEFT/RIGHT saved generation. Keyboard M changes mode, C compares both,
; D cycles difficulty, T edits full target64hex, H edits header160hex.
; Enter commits an exact-length value. Escape cancels.
; Record layout in docs/MINER.md.
; r15 points to RECORD outside the software SHA library.
define EVT_UP 0x10
define EVT_DOWN 0x11
define EVT_LEFT 0x12
define EVT_RIGHT 0x13
define EVT_A 0x14
define EVT_B 0x15
define REFRESH_CYCLES 262144
define HEADER 0x4000
define HASHBUF 0x4050
define TARGET 0x4070
define COMPARE_HASH 0x4090
define RECORD 0x40b0
define HISTORY 0x41b0
define CONFIG_BUF 0x4230
define GPU_BASE 0x02000000
define GPU_TEXT 0x02000400

LDIS r1 RECORD
LDIS r2 256
SYS SYS_MINER_LOAD_STATE
LDIS r15 RECORD
LDW r1 r15 0
LDI r2 0x31524d53
CMP r1 r2
BRS.NE .initialize
LDW r1 r15 4
LDIS r2 1
CMP r1 r2
BRS.NE .initialize
LDW r1 r15 28
CMP r1 r2
BRS.GT .initialize
; Restore data but always reopen paused.
LEA r1 r15 128
LDIS r2 HEADER
LDIS r3 80
CALLS .copy_bytes
LEA r1 r15 48
LDIS r2 HASHBUF
LDIS r3 64
CALLS .copy_bytes
STW r15 r0 24
LDW r1 r15 244
LDIS r2 2
CMP r1 r2
BRS.NE .restore_ready
LDIS r1 3
STW r15 r1 24
.restore_ready
STW r15 r0 208
STW r15 r0 220
STW r15 r0 252
JMPS .redraw
.initialize
LDIS r1 HEADER
LDIS r2 108 ; header, digests, target and record
.init_clear
STW r1 r0 0
LEA r1 r1 4
DEC r2
BRS.NE .init_clear
LDI r1 0x31524d53
STW r15 r1 0
LDIS r1 1
STW r15 r1 4
LDIS r1 8
STW r15 r1 40
CALLS .make_target
.snapshot_save_redraw
CALLS .snapshot
.save_redraw
CALLS .save_state

.redraw
CALLS .draw
.loop
SYS SYS_GET_EVENT
CMP r1 r0
BRS.NE .event
LDW r1 r15 24
LDIS r2 1
CMP r1 r2
BRS.NE .idle
; Check for work before touching the GPU's live slots.
RDPMC r1 0
SUB r1 r1 r7
LDIS r2 REFRESH_CYCLES
CMP r1 r2
BRS.NC .work
LDI r1 GPU_BASE
LDW r1 r1 0
ANDIS r1 0x1ff1
BRS.NE .work
CALLS .draw_live
JMPS .loop
.work
CALLS .hash_once
JMPS .loop
.idle
SYS SYS_YIELD
JMPS .loop

.event
MOV r12 r1
LDIS r13 10
SHR r12 r12 r13
ANDIS r12 255
LDIS r13 1
CMP r12 r13
BRS.EQ .keyboard
LDIS r13 EVT_A
CMP r12 r13
BRS.EQ .start
LDIS r13 EVT_B
CMP r12 r13
BRS.EQ .stop
LDIS r13 EVT_UP
CMP r12 r13
BRS.EQ .new_generation
LDIS r13 EVT_DOWN
CMP r12 r13
BRS.EQ .live
LDIS r13 EVT_LEFT
CMP r12 r13
BRS.EQ .previous
LDIS r13 EVT_RIGHT
CMP r12 r13
BRS.EQ .next
SYS SYS_APP_EVENT
JMPS .redraw

.start
LDW r1 r15 208
CMP r1 r0
BRS.NE .redraw
LDW r1 r15 244
LDIS r2 2
CMP r1 r2
BRS.EQ .redraw
CALLS .begin_update
LDW r1 r15 244
CMP r1 r0
BRS.EQ .start_ready
LDIS r1 HEADER
LDW r2 r1 76
LDIS r3 -1
CMP r2 r3
BRS.EQ .start_exhausted
INCNONCE r1
STW r15 r0 244
.start_ready
LDIS r1 1
STW r15 r1 24
STW r15 r0 220
JMPS .snapshot_save_redraw
.start_exhausted
LDIS r1 3
STW r15 r1 24
LDIS r1 2
STW r15 r1 244
JMPS .snapshot_save_redraw
.stop
CALLS .begin_update
STW r15 r0 24
CALLS .snapshot
CALLS .log_record
JMPS .save_redraw
.new_generation
CALLS .log_record
CALLS .begin_update
LDW r1 r15 8
INC r1
STW r15 r1 8
STW r15 r0 12
STW r15 r0 16
STW r15 r0 20
STW r15 r0 24
STW r15 r0 32
STW r15 r0 36
STW r15 r0 120
STW r15 r0 124
STW r15 r0 232
STW r15 r0 248
STW r15 r0 220
STW r15 r0 244
LDIS r1 HEADER
STW r1 r0 76
LDIS r1 HASHBUF
LDIS r2 8
.new_clear_hash
STW r1 r0 0
LEA r1 r1 4
DEC r2
BRS.NE .new_clear_hash
JMPS .snapshot_save_redraw
.live
STW r15 r0 220
JMPS .redraw
.previous
LDW r1 r15 216
DEC r1
ANDIS r1 255
JMPS .history_load
.next
LDW r1 r15 216
INC r1
ANDIS r1 255
.history_load
STW r15 r1 216
STW r15 r0 24
LDIS r2 HISTORY
LDIS r3 128
SYS SYS_MINER_LOAD_HISTORY
CMP r2 r0
BRS.NE .history_empty
LDIS r2 HISTORY
LDW r3 r2 0
LDI r4 0x31524d53
CMP r3 r4
BRS.NE .history_empty
LDW r3 r2 4
LDIS r4 1
CMP r3 r4
BRS.NE .history_empty
LDIS r1 1
JMPS .history_selected
.history_empty
LDIS r1 2
.history_selected
STW r15 r1 220
JMPS .snapshot_save_redraw

.keyboard
LDIS r12 18
SHR r12 r1 r12
ANDIS r12 255
LDW r1 r15 208
CMP r1 r0
BRS.NE .config_key
; Accept commands in either case.
ANDIS r12 0xdf
LDIS r13 'M'
CMP r12 r13
BRS.EQ .toggle_mode
LDIS r13 'C'
CMP r12 r13
BRS.EQ .benchmark
LDIS r13 'D'
CMP r12 r13
BRS.EQ .difficulty
LDIS r13 'T'
CMP r12 r13
BRS.EQ .edit_target
LDIS r13 'H'
CMP r12 r13
BRS.EQ .edit_header
JMPS .loop
.toggle_mode
CALLS .begin_update
STW r15 r0 24
LDW r1 r15 28
XORIS r1 1
STW r15 r1 28
JMPS .snapshot_save_redraw
.difficulty
CALLS .begin_update
STW r15 r0 24
LDW r1 r15 40
LEA r1 r1 4
LDIS r2 32
CMP r1 r2
BRS.NC .difficulty_valid
MOV r1 r0
.difficulty_valid
STW r15 r1 40
CALLS .make_target
JMPS .snapshot_save_redraw
.edit_target
LDIS r1 1
LDIS r2 TARGET
LDIS r3 32
JMPS .edit_begin
.edit_header
LDIS r1 2
LDIS r2 HEADER
LDIS r3 80
.edit_begin
STW r15 r0 24
STW r15 r0 220
STW r15 r1 208
STW r15 r0 212
LDIS r4 CONFIG_BUF
LDIS r5 20
.clear_config
STW r4 r0 0
LEA r4 r4 4
DEC r5
BRS.NE .clear_config
MOV r1 r2
LDIS r2 CONFIG_BUF
CALLS .copy_bytes
JMPS .redraw
.config_key
LDIS r13 27
CMP r12 r13
BRS.EQ .config_cancel
LDIS r13 13
CMP r12 r13
BRS.EQ .config_commit
LDIS r13 8
CMP r12 r13
BRS.EQ .config_back
LDW r3 r15 212
LDW r1 r15 208
LDIS r2 1
CMP r1 r2
BRS.NE .config_header_size
LDIS r2 64
JMPS .config_size_ready
.config_header_size
LDIS r2 160
.config_size_ready
CMP r3 r2
BRS.C .loop
; Reject invalid hex before altering the buffer or cursor.
LDIS r1 '0'
CMP r12 r1
BRS.NC .loop
LDIS r1 '9'
CMP r12 r1
BRS.LE .config_digit
ANDIS r12 0xdf
LDIS r1 'A'
CMP r12 r1
BRS.NC .loop
LDIS r1 'F'
CMP r12 r1
BRS.GT .loop
LEA r12 r12 -55
JMPS .config_nibble
.config_digit
LEA r12 r12 -48
.config_nibble
MOV r4 r3
RSH r4 r4
LDIS r5 CONFIG_BUF
ADD r5 r5 r4
LDB r6 r5 0
MOV r4 r3
ANDIS r4 1
CMP r4 r0
BRS.NE .config_low
ANDIS r6 15
LDIS r4 4
SHL r12 r12 r4
JMPS .config_store
.config_low
ANDIS r6 240
.config_store
OR r6 r6 r12
STB r5 r6 0
LDIS r4 40
DIV r6 r3 r4
ADDIS r6 2
INC r3
STW r15 r3 212
JMPS .edit_change
.config_back
LDW r1 r15 212
CMP r1 r0
BRS.EQ .loop
DEC r1
STW r15 r1 212
LDIS r6 6
.edit_change
CALLS .edit_frame
JMPS .loop
.config_cancel
STW r15 r0 208
JMPS .redraw
.config_commit
LDW r1 r15 208
LDW r4 r15 212
LDIS r2 1
CMP r1 r2
BRS.NE .commit_header
LDIS r2 64
CMP r4 r2
BRS.NE .loop
CALLS .begin_update
LDIS r1 CONFIG_BUF
LDIS r2 TARGET
LDIS r3 32
CALLS .copy_bytes
CALLS .count_difficulty
JMPS .commit_done
.commit_header
LDIS r2 160
CMP r4 r2
BRS.NE .loop
CALLS .begin_update
LDIS r1 CONFIG_BUF
LDIS r2 HEADER
LDIS r3 80
CALLS .copy_bytes
.commit_done
STW r15 r0 208
STW r15 r0 244
JMPS .snapshot_save_redraw

.hash_once
CALLS .begin_update
LDIS r1 HEADER
LDW r2 r1 76
STW r15 r2 12
RDPMC r2 0
STW r15 r2 224
RDPMC r2 2
STW r15 r2 248
RDTIME r2
STW r15 r2 228
RDPMC r2 5
STW r15 r2 44
LDW r2 r15 28
CMP r2 r0
BRS.NE .hash_software
LDIS r2 HASHBUF
DSHA256 r2 r1
JMPS .hash_computed
.hash_software
LDIS r3 HASHBUF
CALLS .soft_dsha256
.hash_computed
RDPMC r1 0
RDPMC r4 2
LDW r2 r15 224
SUB r1 r1 r2
LDW r2 r15 248
SBC r4 r4 r2
LDW r2 r15 28
CMP r2 r0
BRS.NE .hash_soft_cost
STW r15 r1 112
JMPS .hash_account
.hash_soft_cost
STW r15 r1 116
.hash_account
LDW r2 r15 32
ADD r2 r2 r1
LDW r3 r15 36
ADC r3 r3 r4
STW r15 r2 32
STW r15 r3 36
RDTIME r1
RDPMC r4 5
LDW r2 r15 228
SUB r1 r1 r2
LDW r2 r15 44
SBC r4 r4 r2
STW r15 r1 232
STW r15 r4 248
LDW r2 r15 120
ADD r2 r2 r1
LDW r3 r15 124
ADC r3 r3 r4
STW r15 r2 120
STW r15 r3 124
LDW r2 r15 16
LDIS r1 1
ADD r2 r2 r1
LDW r3 r15 20
ADC r3 r3 r0
STW r15 r2 16
STW r15 r3 20
LDIS r1 HASHBUF
LDIS r2 TARGET
HASHCMP r1 r2
BRS.VALID .hash_found
LDIS r1 HEADER
LDW r2 r1 76
LDIS r3 -1
CMP r2 r3
BRS.EQ .hash_exhausted
INCNONCE r1
; Publish the changed digest and nonce before releasing close.
INC r2
STW r15 r2 204
LDW r2 r15 -96
STW r15 r2 48
LDW r2 r15 -92
STW r15 r2 52
LDW r2 r15 -88
STW r15 r2 56
LDW r2 r15 -84
STW r15 r2 60
LDW r2 r15 -80
STW r15 r2 64
LDW r2 r15 -76
STW r15 r2 68
LDW r2 r15 -72
STW r15 r2 72
LDW r2 r15 -68
STW r15 r2 76
JMPS .publish
.hash_found
LDIS r1 2
STW r15 r1 24
LDIS r1 1
STW r15 r1 244
JMPS .hash_terminal
.hash_exhausted
LDIS r1 3
STW r15 r1 24
LDIS r1 2
STW r15 r1 244
.hash_terminal
CALLS .snapshot
CALLS .log_record
CALLS .save_state
JMPS .draw

.benchmark
CALLS .begin_update
STW r15 r0 24
LDIS r1 HEADER
LDIS r3 HASHBUF
RDPMC r4 0
DSHA256 r3 r1
RDPMC r5 0
SUB r5 r5 r4
STW r15 r5 112
LDIS r3 COMPARE_HASH
RDPMC r4 0
CALLS .soft_dsha256
RDPMC r5 0
SUB r5 r5 r4
STW r15 r5 116
LDIS r1 HASHBUF
LDIS r2 COMPARE_HASH
LDIS r3 8
LDIS r6 1
.compare_loop
LDW r4 r1 0
LDW r5 r2 0
CMP r4 r5
BRS.NE .compare_fail
LEA r1 r1 4
LEA r2 r2 4
DEC r3
BRS.NE .compare_loop
JMPS .compare_done
.compare_fail
LDIS r6 2
.compare_done
STW r15 r6 236
JMPS .snapshot_save_redraw

.begin_update
; Scratch r1..r4.
LDW r1 r15 252
ORIS r1 1
STW r15 r1 252
RET
.snapshot
LDIS r1 HASHBUF
LEA r2 r15 48
LDIS r3 64
CALLS .copy_bytes
LDIS r1 HEADER
LEA r2 r15 128
LDIS r3 80
CALLS .copy_bytes
.publish
LDW r1 r15 252
INC r1
ANDIS r1 0xfffffffe
STW r15 r1 252
RET
.copy_bytes
; Word-aligned ranges and byte count.
.copy_bytes_loop
CMP r3 r0
BRS.EQ .copy_bytes_done
LDW r4 r1 0
STW r2 r4 0
LEA r1 r1 4
LEA r2 r2 4
LEA r3 r3 -4
JMPS .copy_bytes_loop
.copy_bytes_done
RET
.log_record
MOV r1 r15
LDIS r2 128
LDW r3 r15 8
ANDIS r3 255
STW r15 r3 216
SYS SYS_MINER_LOG_RESULT
RET
.save_state
MOV r1 r15
LDIS r2 256
SYS SYS_MINER_SAVE_STATE
LDIS r2 256
CMP r1 r2
BRS.EQ .save_ok
STW r15 r1 240
JMPS .save_done
.save_ok
STW r15 r0 240
.save_done
RET
.make_target
LDIS r1 TARGET
LDW r2 r15 40
LDIS r3 32
.make_target_loop
LDIS r4 8
CMP r2 r4
BRS.NC .target_partial
STB r1 r0 0
LEA r2 r2 -8
JMPS .target_advance
.target_partial
LDIS r4 255
SHR r4 r4 r2
STB r1 r4 0
MOV r2 r0
.target_advance
INC r1
DEC r3
BRS.NE .make_target_loop
RET
.count_difficulty
LDIS r1 TARGET
MOV r2 r0
LDIS r3 32
.count_target_bytes
LDB r4 r1 0
CMP r4 r0
BRS.NE .count_target_bits
LEA r2 r2 8
INC r1
DEC r3
BRS.NE .count_target_bytes
JMPS .count_target_done
.count_target_bits
LDIS r3 128
.count_bit
AND r5 r4 r3
CMP r5 r0
BRS.NE .count_target_done
INC r2
RSH r3 r3
JMPS .count_bit
.count_target_done
STW r15 r2 40
RET

.draw_live
; Stage one immutable frame before its first command. Six RAM descriptors
; borrow the paused-history workspace. The pitch leaves the last P at
; 200 intact because the elapsed field starts at 220.
LDIS r6 HISTORY
LDI r7 GPU_TEXT
LDIS r1 32
STB r7 r1 19
STB r7 r1 41
STB r7 r1 81
STB r7 r1 169
STB r7 r1 179
MOV r11 r15
JMPS .draw_record
.draw
MOV r6 r0
SYS SYS_UI_MINER_VIEW
CALLS .gpu_fence
; Keep the title and meters.
LDIS r1 0x13
CALLS .gpu_cmd
LDW r1 r15 208
CMP r1 r0
BRS.NE .draw_config
MOV r11 r15
LDW r1 r15 220
CMP r1 r0
BRS.EQ .draw_record
LDIS r2 2
CMP r1 r2
BRS.EQ .draw_empty_history
LDIS r11 HISTORY
.draw_record
CALLS .line_start
LDIS r9 10
CMP r6 r0
BRS.NE .draw_nonce
MOV r9 r0
LDW r1 r11 8
LDIS r2 'G'
CALLS .draw_field
.draw_nonce
LDW r1 r11 12
LDIS r2 'N'
CALLS .draw_field
LDW r1 r11 20
LDIS r2 'A'
CALLS .draw_field
LDW r1 r11 16
LDIS r2 29
CALLS .line_hex32
LDIS r1 37
LDIS r2 44
LDIS r5 10
CALLS .line_submit
LEA r8 r11 48
LDIS r9 56
LDIS r10 4
.draw_digest_rows
CALLS .line_start
LDIS r1 'H'
LDIS r2 2
CMP r10 r2
BRS.GT .draw_digest_label
LDIS r1 'T'
.draw_digest_label
MOV r2 r0
CALLS .line_char
MOV r1 r8
LDIS r2 16
LDIS r3 2
CALLS .line_hex_bytes
LDIS r1 34
MOV r5 r0
MOV r2 r9
CALLS .line_submit
LEA r8 r8 16
LEA r9 r9 12
DEC r10
CMP r10 r0
BRS.EQ .after_hashes
CMP r6 r0
BRS.EQ .draw_digest_rows
LDIS r1 2
CMP r10 r1
BRS.NE .draw_digest_rows
.after_hashes
CMP r6 r0
BRS.EQ .show_state
LDIS r12 HISTORY
LDW r1 r12 96
CMP r1 r0
BRS.EQ .show_state
; Every ordinary attempt is still running with V=0.
ADDIS r7 40
LDW r1 r15 112
LDW r2 r12 100
CMP r1 r2
BRS.NE .remember_rate
LDW r1 r15 116
LDW r2 r12 104
CMP r1 r2
BRS.NE .remember_rate
LDW r1 r15 232
LDW r2 r12 108
CMP r1 r2
BRS.NE .remember_rate
LDW r1 r15 248
LDW r2 r12 112
CMP r1 r2
BRS.NE .remember_rate
ADDIS r7 40
JMPS .time_line
.show_state
CALLS .line_start
MOV r1 r0
LDIS r9 30
CMP r6 r0
BRS.NE .draw_valid_done
MOV r9 r0
LDW r1 r11 24
LDIS r2 'S'
CALLS .draw_field
LDW r1 r11 28
LDIS r2 'M'
CALLS .draw_field
LDW r1 r11 40
LDIS r2 'D'
CALLS .draw_field
LEA r1 r11 48
LEA r2 r11 80
HASHCMP r1 r2
MOV r1 r0
BRS.NVALID .draw_valid_done
LDIS r1 1
.draw_valid_done
LDIS r2 'V'
CALLS .draw_field
LDIS r1 39
LDIS r2 104
LDIS r5 30
CALLS .line_submit
CMP r6 r0
BRS.EQ .rate_line
.remember_rate
LDIS r12 HISTORY
STW r12 r6 96
LDW r1 r15 112
STW r12 r1 100
LDW r1 r15 116
STW r12 r1 104
LDW r1 r15 232
STW r12 r1 108
LDW r1 r15 248
STW r12 r1 112
.rate_line
CALLS .line_start
MOV r9 r0
LDW r1 r11 112
LDIS r2 'N'
CALLS .draw_field
LDW r1 r11 116
LDIS r2 'S'
CALLS .draw_field
; One hash per 64-bit count of raw periods.
MOV r5 r7
LDW r1 r15 248
LDW r2 r15 232
OR r3 r1 r2
BRS.EQ .unknown
LDI r3 0x2f483152 ; R1H/
STW r5 r3 20
LDIS r2 24
CALLS .line_hex32
LDW r1 r15 232
CALLS .line_hex32
LDIS r3 'P'
STB r5 r3 40
JMPS .after_rate
.unknown
LDI r3 0x20202020
STW r5 r3 20
STW r5 r3 24
STW r5 r3 28
STW r5 r3 32
STW r5 r3 36
STB r5 r3 40
LDIS r3 0x2d52
STH r5 r3 20
.after_rate
LDIS r1 41
CMP r6 r0
BRS.NE .draw_cost
LDIS r9 42
LDW r1 r15 236
LDIS r2 'C'
CALLS .draw_field
LDIS r1 51
.draw_cost
LDIS r2 116
MOV r5 r0
CALLS .line_submit
.time_line
CALLS .line_start
LDIS r9 20
CMP r6 r0
BRS.NE .draw_elapsed
MOV r9 r0
LDW r1 r15 240
LDIS r2 'E'
CALLS .draw_field
LDW r1 r15 244
LDIS r2 'X'
CALLS .draw_field
.draw_elapsed
LDW r1 r11 124
LDIS r2 'T'
CALLS .draw_field
LDW r1 r11 120
LDIS r2 29
CALLS .line_hex32
LDIS r1 37
LDIS r2 128
LDIS r5 20
CALLS .line_submit
CMP r6 r0
BRS.EQ .draw_finish
LDIS r8 HISTORY
.post
LDW r1 r8 0
LDW r2 r8 4
LDW r5 r8 8
LDW r7 r8 12
CALLS .emit
ADDIS r8 16
CMP r8 r6
BRS.NE .post
LDIS r1 20
CALLS .gpu_cmd
LDIS r1 19
CALLS .gpu_cmd
RDPMC r7 0
RET
.draw_empty_history
CALLS .line_clear
LDI r1 GPU_TEXT
LDI r2 0x54504d45 ; EMPT, little endian.
STW r1 r2 0
LDIS r2 'Y'
STB r1 r2 4
LDW r1 r15 216
LDIS r2 6
CALLS .line_hex32
LDIS r1 14
LDIS r2 64
CALLS .line_submit
JMPS .draw_finish
.edit_frame
LDIS r1 19
CALLS .gpu_cmd
.draw_config
CALLS .line_clear
MOV r9 r0
LDW r1 r15 208
LDIS r2 'E'
CALLS .draw_field
LDW r1 r15 212
LDIS r2 10
CALLS .line_hex32
LDIS r1 18
LDIS r2 48
MOV r5 r0
CALLS .line_submit
LDIS r8 CONFIG_BUF
LDIS r9 64
LDIS r10 4
.draw_config_rows
; r6=0 all rows, 2..5 changed row, 6 counter only.
CMP r6 r0
BRS.EQ .paint_row
ADD r1 r6 r10
SUBIS r1 6
BRS.NE .next_row
.paint_row
CALLS .line_clear
MOV r1 r8
LDIS r2 20
MOV r3 r0
CALLS .line_hex_bytes
LDIS r1 40
MOV r2 r9
MOV r5 r0
CALLS .line_submit
.next_row
LEA r8 r8 20
LEA r9 r9 16
DEC r10
BRS.NE .draw_config_rows

.draw_finish
LDIS r1 0x14
CALLS .gpu_cmd
; Seed static labels on both planes once per run.
CMP r6 r0
BRS.NE .present
LDW r1 r15 24
DEC r1
BRS.NE .present
LDIS r1 HISTORY
STW r1 r0 96
LDIS r1 19
CALLS .gpu_cmd
.present
CALLS .gpu_fence
RDPMC r7 0
RET

.gpu_cmd
; Retain r6..r11 and r15.
LDI r2 GPU_BASE
STW r2 r1 4
LDIS r3 1
STW r2 r3 40
RET
.line_start
LDIS r4 HISTORY
CMP r6 r4
BRS.C .line_clear_done
.line_clear
PUSH r1
PUSH r2
PUSH r3
LDI r7 GPU_TEXT
MOV r1 r7
LDIS r2 13
LDI r3 0x20202020
.line_clear_loop
STW r1 r3 0
LEA r1 r1 4
DEC r2
BRS.NE .line_clear_loop
; Preserve subsequent bytes.
STB r1 r3 0
POP r3
POP r2
POP r1
.line_clear_done
RET

.line_char
; r1 ascii, r2 text index.
PUSH r3
ADD r3 r7 r2
STB r3 r1 0
POP r3
RET

.draw_field
; r1 value, r2 label, r9 current label column; advance to next field.
MOV r5 r1
MOV r1 r2
MOV r2 r9
CALLS .line_char
MOV r1 r5
INC r2
CALLS .line_hex32
LEA r9 r9 10
RET

.line_hex32
; r1 value, r2 text index; scratch r3/r4/r12/r13/r14.
LDIS r3 28
LDIS r4 8
ADD r14 r7 r2
.hex32_loop
SHR r12 r1 r3
ANDIS r12 15
CALLS .nibble_ascii
STB r14 r12 0
INC r14
INC r2
LEA r3 r3 -4
DEC r4
BRS.NE .hex32_loop
RET

.line_hex_bytes
; r1 byte ptr, r2 count, r3 text index; scratch r4/r12/r13/r14.
ADD r14 r7 r3
.hexbytes_loop
CMP r2 r0
BRS.EQ .hexbytes_done
LDB r4 r1 0
LDIS r13 4
SHR r12 r4 r13
CALLS .nibble_ascii
STB r14 r12 0
MOV r12 r4
ANDIS r12 15
CALLS .nibble_ascii
STB r14 r12 1
LEA r14 r14 2
LEA r3 r3 2
INC r1
DEC r2
JMPS .hexbytes_loop
.hexbytes_done
RET

.nibble_ascii
; r12 nibble -> r12 ASCII; scratch r13.
LDIS r13 10
CMP r12 r13
BRS.LT .nibble_digit
LEA r12 r12 55
RET
.nibble_digit
LEA r12 r12 48
RET

.line_submit
LDIS r3 HISTORY
CMP r6 r3
BRS.NC .emit
STW r6 r1 0
STW r6 r2 4
STW r6 r5 8
MOV r3 r7
ANDIS r3 255
STW r6 r3 12
ADDIS r7 40
ADDIS r6 16
RET
.emit
LDI r3 GPU_BASE
LDIS r4 4
CMP r6 r0
BRS.NE .erase
MOV r5 r0
JMPS .text
.erase
; Clear through x=255, just before the comparison label.
SUB r1 r1 r5
LDIS r4 6
MUL r4 r5 r4
ADDIS r4 4
LEA r12 r4 8
ANDIS r12 -32
LDIS r13 17
LDIS r14 1
STW r3 r0 8
STW r3 r13 4
STW r3 r14 40
STW r3 r12 8
STW r3 r2 12
LDIS r13 256
SUB r13 r13 r12
STW r3 r13 16
LDIS r13 7
STW r3 r13 20
LDIS r13 8
STW r3 r13 4
STW r3 r14 40
LDIS r13 17
STW r3 r14 8
STW r3 r13 4
STW r3 r14 40
.text
ANDIS r7 255
ADD r5 r5 r7
STW r3 r5 8
STW r3 r1 12
STW r3 r4 16
STW r3 r2 20
LDIS r4 0x0c
STW r3 r4 4
LDIS r4 1
STW r3 r4 40
LDIS r3 HISTORY
CMP r6 r3
BRS.NC .gpu_fence
RET

.gpu_fence
LDI r1 GPU_BASE
LDW r2 r1 48
LDIS r3 0x16
STW r1 r3 4
LDIS r3 1
STW r1 r3 40
INC r2
.gpu_fence_wait
LDW r3 r1 48
CMP r3 r2
BRS.NE .gpu_fence_wait
RET


; CPU-only SHA-256. All rounds use ordinary ALU/load/store instructions.
; .soft_sha256: r1 source, r2 byte length (0..119), r3 output32.
; .soft_dsha256: r1 header80, r3 output32. Preserves all registers.
; Scratch 0x4230..0x43ef. Read round words from the program.
define SOFT_BASE 0x4230
define SOFT_MSG 0x4270
define SOFT_W 0x42f0
; The schedule is dead by digest writeback.
define SOFT_TMP SOFT_W
.soft_constants
LDI r0 0x428a2f98
LDI r0 0x71374491
LDI r0 0xb5c0fbcf
LDI r0 0xe9b5dba5
LDI r0 0x3956c25b
LDI r0 0x59f111f1
LDI r0 0x923f82a4
LDI r0 0xab1c5ed5
LDI r0 0xd807aa98
LDI r0 0x12835b01
LDI r0 0x243185be
LDI r0 0x550c7dc3
LDI r0 0x72be5d74
LDI r0 0x80deb1fe
LDI r0 0x9bdc06a7
LDI r0 0xc19bf174
LDI r0 0xe49b69c1
LDI r0 0xefbe4786
LDI r0 0x0fc19dc6
LDI r0 0x240ca1cc
LDI r0 0x2de92c6f
LDI r0 0x4a7484aa
LDI r0 0x5cb0a9dc
LDI r0 0x76f988da
LDI r0 0x983e5152
LDI r0 0xa831c66d
LDI r0 0xb00327c8
LDI r0 0xbf597fc7
LDI r0 0xc6e00bf3
LDI r0 0xd5a79147
LDI r0 0x06ca6351
LDI r0 0x14292967
LDI r0 0x27b70a85
LDI r0 0x2e1b2138
LDI r0 0x4d2c6dfc
LDI r0 0x53380d13
LDI r0 0x650a7354
LDI r0 0x766a0abb
LDI r0 0x81c2c92e
LDI r0 0x92722c85
LDI r0 0xa2bfe8a1
LDI r0 0xa81a664b
LDI r0 0xc24b8b70
LDI r0 0xc76c51a3
LDI r0 0xd192e819
LDI r0 0xd6990624
LDI r0 0xf40e3585
LDI r0 0x106aa070
LDI r0 0x19a4c116
LDI r0 0x1e376c08
LDI r0 0x2748774c
LDI r0 0x34b0bcb5
LDI r0 0x391c0cb3
LDI r0 0x4ed8aa4a
LDI r0 0x5b9cca4f
LDI r0 0x682e6ff3
LDI r0 0x748f82ee
LDI r0 0x78a5636f
LDI r0 0x84c87814
LDI r0 0x8cc70208
LDI r0 0x90befffa
LDI r0 0xa4506ceb
LDI r0 0xbef9a3f7
LDI r0 0xc67178f2

.soft_dsha256
PUSH r1
PUSH r2
PUSH r3
LDIS r2 80
LDIS r3 SOFT_TMP
CALLS .soft_sha256
POP r3
LDIS r1 SOFT_TMP
LDIS r2 32
CALLS .soft_sha256
POP r2
POP r1
RET

.soft_sha256
PUSH r1
PUSH r2
PUSH r3
PUSH r4
PUSH r5
PUSH r6
PUSH r7
PUSH r8
PUSH r9
PUSH r10
PUSH r11
PUSH r12
PUSH r13
PUSH r14
PUSH r15
LDIS r15 SOFT_BASE
STW r15 r1 32
STW r15 r2 36
STW r15 r3 40
STW r15 r0 44
LDIS r4 56
CMP r2 r4
BRS.NC .soft_one_block
LDIS r4 128
JMPS .soft_block_count
.soft_one_block
LDIS r4 64
.soft_block_count
STW r15 r4 48
LDIS r1 SOFT_MSG
LDIS r2 32
.soft_clear_msg
STW r1 r0 0
LEA r1 r1 4
DEC r2
BRS.NE .soft_clear_msg
LDW r1 r15 32
LDW r2 r15 36
LDIS r3 SOFT_MSG
.soft_copy_msg
CMP r2 r0
BRS.EQ .soft_pad
LDB r4 r1 0
STB r3 r4 0
INC r1
INC r3
DEC r2
JMPS .soft_copy_msg
.soft_pad
LDIS r4 128
STB r3 r4 0
LDIS r3 SOFT_MSG
LDW r4 r15 48
ADD r3 r3 r4
LDW r1 r15 36
LDIS r2 3
SHL r1 r1 r2
STB r3 r1 -1
LDIS r2 8
SHR r1 r1 r2
STB r3 r1 -2
LDI r1 0x6a09e667
STW r15 r1 0
LDI r1 0xbb67ae85
STW r15 r1 4
LDI r1 0x3c6ef372
STW r15 r1 8
LDI r1 0xa54ff53a
STW r15 r1 12
LDI r1 0x510e527f
STW r15 r1 16
LDI r1 0x9b05688c
STW r15 r1 20
LDI r1 0x1f83d9ab
STW r15 r1 24
LDI r1 0x5be0cd19
STW r15 r1 28

.soft_next_block
LDIS r15 SOFT_BASE
LDW r14 r15 44
LDIS r13 SOFT_MSG
ADD r14 r14 r13
LDIS r15 SOFT_W
LDIS r13 16
.soft_initial_words
LDB r1 r14 0
LDIS r4 8
SHL r1 r1 r4
LDB r2 r14 1
OR r1 r1 r2
SHL r1 r1 r4
LDB r2 r14 2
OR r1 r1 r2
SHL r1 r1 r4
LDB r2 r14 3
OR r1 r1 r2
STW r15 r1 0
LEA r14 r14 4
LEA r15 r15 4
DEC r13
BRS.NE .soft_initial_words
LDIS r13 48
.soft_schedule
LDW r1 r15 -8
LDIS r4 17
ROR r2 r1 r4
LDIS r4 19
ROR r5 r1 r4
XOR r2 r2 r5
LDIS r4 10
SHR r5 r1 r4
XOR r2 r2 r5
LDW r1 r15 -60
LDIS r4 7
ROR r3 r1 r4
LDIS r4 18
ROR r5 r1 r4
XOR r3 r3 r5
LDIS r4 3
SHR r5 r1 r4
XOR r3 r3 r5
LDW r5 r15 -28
LDW r6 r15 -64
ADD r2 r2 r3
ADD r2 r2 r5
ADD r2 r2 r6
STW r15 r2 0
LEA r15 r15 4
DEC r13
BRS.NE .soft_schedule
LDIS r15 SOFT_BASE
LDW r1 r15 0
LDW r2 r15 4
LDW r3 r15 8
LDW r4 r15 12
LDW r5 r15 16
LDW r6 r15 20
LDW r7 r15 24
LDW r8 r15 28
LDIS r15 SOFT_W
LDIS r14 .soft_constants
LDIS r13 2
SHL r14 r14 r13
LDIS r13 64
.soft_round
LDIS r12 6
ROR r9 r5 r12
LDIS r12 11
ROR r11 r5 r12
XOR r9 r9 r11
LDIS r12 25
ROR r11 r5 r12
XOR r9 r9 r11
AND r11 r5 r6
NOT r12 r5
AND r12 r12 r7
XOR r11 r11 r12
ADD r9 r9 r11
ADD r9 r9 r8
LDW r11 r14 4
ADD r9 r9 r11
LDW r11 r15 0
ADD r9 r9 r11
LDIS r12 2
ROR r10 r1 r12
LDIS r12 13
ROR r11 r1 r12
XOR r10 r10 r11
LDIS r12 22
ROR r11 r1 r12
XOR r10 r10 r11
AND r11 r1 r2
OR r12 r1 r2
AND r12 r12 r3
OR r11 r11 r12
ADD r10 r10 r11
MOV r8 r7
MOV r7 r6
MOV r6 r5
ADD r5 r4 r9
MOV r4 r3
MOV r3 r2
MOV r2 r1
ADD r1 r9 r10
LEA r14 r14 8
LEA r15 r15 4
DEC r13
BRS.NE .soft_round
LDIS r15 SOFT_BASE
LDW r9 r15 0
ADD r9 r9 r1
STW r15 r9 0
LDW r9 r15 4
ADD r9 r9 r2
STW r15 r9 4
LDW r9 r15 8
ADD r9 r9 r3
STW r15 r9 8
LDW r9 r15 12
ADD r9 r9 r4
STW r15 r9 12
LDW r9 r15 16
ADD r9 r9 r5
STW r15 r9 16
LDW r9 r15 20
ADD r9 r9 r6
STW r15 r9 20
LDW r9 r15 24
ADD r9 r9 r7
STW r15 r9 24
LDW r9 r15 28
ADD r9 r9 r8
STW r15 r9 28
LDW r1 r15 44
LEA r1 r1 64
STW r15 r1 44
LDW r2 r15 48
CMP r1 r2
BRS.NC .soft_next_block
LDW r1 r15 40
LDIS r2 8
.soft_digest_words
LDW r3 r15 0
LDIS r4 24
SHR r5 r3 r4
STB r1 r5 0
LDIS r4 16
SHR r5 r3 r4
STB r1 r5 1
LDIS r4 8
SHR r5 r3 r4
STB r1 r5 2
STB r1 r3 3
LEA r1 r1 4
LEA r15 r15 4
DEC r2
BRS.NE .soft_digest_words
POP r15
POP r14
POP r13
POP r12
POP r11
POP r10
POP r9
POP r8
POP r7
POP r6
POP r5
POP r4
POP r3
POP r2
POP r1
RET
