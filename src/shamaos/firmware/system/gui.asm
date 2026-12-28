; Flash-resident GUI. The syscall wrapper saves the application's registers.
; The GPU's five MMIO arguments start at +8. A store at +40 enqueues them.
; r7 = GPU base, r8 = 1 (submit), r9 = opcode.
define GUI_DEVICE 0x02000000
define GUI_METERS 0x2100
define GUI_BUSY_MASK 0x1ff1
define GUI_CAPACITY 0x40000

.gui_entry
LDI r7 GUI_DEVICE
LDIS r8 1
LDW r14 r7 0
MOV r10 r14
ANDIS r10 GUI_CAPACITY
BRS.NE .gui_capacity_error
LDIS r9 SYS_GPU_SUBMIT
CMP r15 r9
BRS.EQ .gui_raw
LDIS r9 SYS_GPU_FENCE
CMP r15 r9
BRS.EQ .gui_fence_wait
BRS.GT .gui_view

; DRAW_TEXT, DRAW_RECT and MESSAGE_BOX consume the first four words.
STW r7 r1 8
STW r7 r2 12
STW r7 r3 16
STW r7 r4 20
STW r7 r0 24
LDIS r9 SYS_DRAW_RECT
CMP r15 r9
LDIS r9 12
BRS.NE .gui_submit_return
ANDIS r5 1
LEA r9 r5 7
JMPS .gui_submit_return
.gui_raw
STW r7 r2 8
STW r7 r3 12
STW r7 r4 16
STW r7 r5 20
STW r7 r6 24
MOV r9 r1
.gui_submit_return
CALLS .gui_submit
LDW r10 r7 0
ANDIS r10 GUI_CAPACITY
BRS.NE .gui_capacity_error
MOV r1 r0
MOV r2 r0
RET

.gui_submit
STW r7 r9 4
STW r7 r8 40
RET

; Reset persistent GPU state only after close has actually been accepted.
; Drain the queue before inspecting the notice register. Dismissing a
; notice scans its band, so skip the transfer if the band is already clear.
.gui_leave
LDI r7 GUI_DEVICE
LDIS r8 1
CALLS .gui_drain
; Return to the original sprite window after all outstanding draws.
STW r7 r0 96
STW r7 r0 8
STW r7 r0 12
STW r7 r0 16
LDIS r9 15
CALLS .gui_submit
INC r9
CALLS .gui_submit
LDIS r9 18
CALLS .gui_submit
LDW r10 r7 92
CMP r10 r0
BRS.EQ .gui_default_color
LDIS r9 24
CALLS .gui_submit
.gui_default_color
STW r7 r8 8
LDIS r9 17
CALLS .gui_submit
JMPS .gui_fence_wait

; Wait until work behind any previously queued fence has drained. A resource
; rejection may have dropped that previous queue, so check the sticky fault.
; May also be called directly by OS services. Clobbers r1,r2,r7..r10.
.gui_fence
LDI r7 GUI_DEVICE
LDIS r8 1
.gui_fence_wait
LDW r10 r7 0
MOV r9 r10
ANDIS r9 GUI_CAPACITY
BRS.NE .gui_capacity_error
ANDIS r10 GUI_BUSY_MASK
BRS.NE .gui_fence_wait
.gui_issue_fence
LDW r1 r7 48
INC r1
LDIS r9 22
CALLS .gui_submit
.gui_wait_count
LDW r10 r7 48
CMP r10 r1
BRS.NE .gui_wait_count
MOV r2 r0
RET
.gui_capacity_error
LDIS r1 -10
LDIS r2 -1
RET

; Select the text in flash before touching GPU staging.
.gui_view
; r1+256 selects within a stable view. r1+512 asks for a prepared
; back plane. Only the final app swap publishes that transaction.
MOV r5 r1
ANDIS r5 -256
LDIS r9 512
CMP r5 r9
BRS.NE .gui_view_kind
ANDIS r1 255
.gui_view_kind
LDIS r9 SYS_UI_STATUSBAR
CMP r15 r9
BRS.EQ .gui_refresh
LDIS r9 SYS_UI_REDRAW
CMP r15 r9
BRS.EQ .gui_desktop
LDIS r9 SYS_UI_FILE_LIST
CMP r15 r9
BRS.EQ .gui_files
LDIS r9 SYS_UI_EDITOR_VIEW
CMP r15 r9
BRS.EQ .gui_editor
LDIS r9 SYS_UI_SETTINGS_VIEW
CMP r15 r9
BRS.EQ .gui_settings
LDIS r9 SYS_UI_CALCULATOR_VIEW
CMP r15 r9
BRS.EQ .gui_calculator

LDIS r9 SYS_UI_MONITOR_VIEW
CMP r15 r9
BRS.NE .gui_simple_view
LDIS r9 6
CMP r1 r9
BRS.NE .gui_simple_view
LDIS r9 GUI_METERS
LDW r9 r9 0
SUBIS r9 4
BRS.NE .gui_simple_view
; Use the same Monitor frame cache across all seven pages.
LDIS r12 GUI_ALLOC_TITLE
LDIS r13 GUI_ALLOC_HELP
JMPS .gui_full

; Miner, Monitor, Terminal and Paint use consecutive title/help records.
.gui_simple_view
MOV r10 r15
SUBIS r10 SYS_UI_MINER_VIEW
LDIS r9 4
CMP r10 r9
BRS.C .gui_unknown
LDIS r9 2
SHL r10 r10 r9
LDIS r12 GUI_SIMPLE
ADD r12 r12 r10
LDIS r13 GUI_SIMPLE_HELP
ADD r13 r13 r10
LDIS r9 SYS_UI_MINER_VIEW
CMP r15 r9
BRS.NE .gui_maybe_terminal
LDIS r9 512
CMP r5 r9
BRS.NE .gui_full
CMP r1 r0
BRS.EQ .gui_full
LDIS r13 GUI_MINER_KEYS
SUBIS r1 3
BRS.NE .gui_full
ADDIS r13 4
JMPS .gui_full
.gui_maybe_terminal
LDIS r9 SYS_UI_TERMINAL_VIEW
CMP r15 r9
BRS.NE .gui_full
ANDIS r1 1
BRS.EQ .gui_full
ADDIS r13 8
JMPS .gui_full
.gui_unknown
LDIS r1 -1
LDIS r2 -1
RET

.gui_desktop
MOV r5 r0
LDIS r12 GUI_DESKTOP
LDIS r13 GUI_DESKTOP_HELP
ANDIS r1 15
LDIS r9 10
CMP r1 r9
BRS.C .gui_full
MOV r10 r1
JMPS .gui_select

.gui_files
LDIS r12 GUI_FILE_TITLES
LDIS r13 GUI_FILES_HELP
ANDIS r2 15
BRS.EQ .gui_full
ADDIS r13 4
CMP r2 r8
BRS.EQ .gui_files_delete
LDIS r9 6
CMP r2 r9
BRS.C .gui_full
LDIS r9 4
CMP r2 r9
BRS.NE .gui_files_mode
ADDIS r13 4
ANDIS r4 255
LDIS r9 9
CMP r4 r9
BRS.NE .gui_files_mode
ADDIS r13 4
.gui_files_mode
MOV r10 r2
JMPS .gui_select
.gui_files_delete
MOV r2 r3
JMPS .gui_delete

.gui_editor
LDIS r12 GUI_EDITOR_TITLES
LDIS r13 GUI_EDITOR_HELP
ANDIS r1 15
BRS.EQ .gui_editor_menu
LDIS r9 4
CMP r1 r9
BRS.EQ .gui_actions
INC r9
CMP r1 r9
BRS.EQ .gui_delete
LDIS r9 8
CMP r1 r9
BRS.GT .gui_full
BRS.NE .gui_editor_mode
LDIS r13 GUI_ERRORS
ANDIS r3 255
LDIS r9 12
CMP r3 r9
BRS.C .gui_editor_mode
LDIS r9 2
SHL r10 r3 r9
ADD r13 r13 r10
.gui_editor_mode
MOV r10 r1
JMPS .gui_select
.gui_delete
LDIS r12 GUI_DELETE
MOV r10 r2
ANDIS r10 1
JMPS .gui_select
.gui_actions
LDIS r12 GUI_ACTIONS
LDIS r9 8
JMPS .gui_menu_choice
.gui_editor_menu
LDIS r12 GUI_EDITOR_MENU
LDIS r9 2
.gui_menu_choice
MOV r10 r2
ANDIS r10 15
JMPS .gui_clamp

.gui_settings
LDIS r12 GUI_SETTINGS
LDIS r13 GUI_SETTINGS_HELP
ANDIS r3 1
BRS.NE .gui_settings_error
ANDIS r2 3
LDIS r9 2
SHL r10 r2 r9
ADD r13 r13 r10
JMPS .gui_settings_choice
.gui_settings_error
ADDIS r13 16
.gui_settings_choice
MOV r10 r1
ANDIS r10 15
LDIS r9 4
.gui_clamp
CMP r10 r9
BRS.LE .gui_select
MOV r10 r9
JMPS .gui_select

.gui_calculator
LDIS r12 GUI_CALC
LDIS r13 GUI_CALC_HELP
CMP r3 r0
BRS.NE .gui_calculator_error
MOV r10 r1
ANDIS r10 3
LDIS r9 3
CMP r10 r9
BRS.NE .gui_select
JMPS .gui_full
.gui_calculator_error
LDIS r10 3
LDIS r9 3
CMP r3 r9
BRS.C .gui_select
LDIS r9 2
SHL r9 r3 r9
ADD r13 r13 r9
.gui_select
LDIS r9 2
SHL r10 r10 r9
ADD r12 r12 r10

; Keep the five static rows in the shared back buffer between views.
; User programs may draw anywhere and never inherit this optimization.
; The 24-byte cache fits the end of the existing OS control page.
define GUI_PREVIOUS 0x2168
.gui_full
LDIS r14 GUI_PREVIOUS
LDIS r9 SYS_UI_SETTINGS_VIEW
CMP r15 r9
BRS.NE .gui_hide_cursor
LDW r9 r14 0
CMP r9 r15
BRS.NE .gui_hide_cursor
LDIS r9 256
CMP r5 r9
BRS.EQ .gui_keep_cursor
.gui_hide_cursor
STW r7 r0 16
LDIS r9 18
CALLS .gui_submit
.gui_keep_cursor
LDIS r11 31
LDIS r9 GUI_METERS
LDW r9 r9 0
SUBIS r9 15
BRS.EQ .gui_repaint
LDW r9 r14 0
CMP r15 r9
BRS.NE .gui_repaint
LDIS r9 SYS_UI_PAINT_VIEW
CMP r15 r9
BRS.EQ .gui_repaint
; The GPU copies only rows that differ between the two buffers.
LDIS r9 19
CALLS .gui_submit
STW r7 r0 8
LDIS r9 17
CALLS .gui_submit
MOV r11 r0
LDW r9 r14 4
CMP r12 r9
BRS.EQ .gui_same_title
LDIS r11 1
LDIS r1 4
CALLS .gui_clear_row
.gui_same_title
LDW r9 r14 8
CMP r13 r9
BRS.EQ .gui_same_hint
ORIS r11 2
LDIS r1 28
CALLS .gui_clear_row
.gui_same_hint
LDIS r6 GUI_METERS
LDW r9 r14 12
LDW r10 r6 12
CMP r9 r10
BRS.EQ .gui_same_ram
ORIS r11 4
LDIS r1 144
CALLS .gui_clear_row
.gui_same_ram
LDW r9 r14 16
LDW r10 r6 16
CMP r9 r10
BRS.EQ .gui_same_fast
ORIS r11 8
LDIS r1 156
CALLS .gui_clear_row
.gui_same_fast
LDW r9 r14 20
LDW r10 r6 4
CMP r9 r10
BRS.EQ .gui_content
ORIS r11 16
LDIS r1 168
CALLS .gui_clear_row
.gui_content
; Clear only the content region owned by the current view.
LDIS r9 SYS_UI_SETTINGS_VIEW
CMP r15 r9
BRS.EQ .gui_remember
LDIS r9 SYS_UI_REDRAW
CMP r15 r9
BRS.NE .gui_other_content
LDW r9 r14 4
LDIS r10 GUI_DESKTOP
ADDIS r10 36
CMP r9 r10
BRS.NE .gui_remember
JMPS .gui_one_line
.gui_other_content
; Bit 8 requests a selection change inside an existing menu.
; The caller preserves the filename and canvas on these transitions.
LDIS r9 SYS_UI_FILE_LIST
CMP r15 r9
BRS.EQ .gui_reselect
LDIS r9 SYS_UI_EDITOR_VIEW
CMP r15 r9
BRS.NE .gui_dynamic
.gui_reselect
LDIS r9 256
CMP r5 r9
BRS.EQ .gui_remember
LDIS r9 512
CMP r5 r9
BRS.NE .gui_dynamic
; Remove only old body rows. Blank gutters, the help strip and
; allocation counters are independent of the foreground data.
LDW r3 r14 4
LDIS r9 SYS_UI_FILE_LIST
CMP r15 r9
BRS.EQ .gui_old_file
LDIS r1 44
CALLS .gui_clear_row
LDIS r9 GUI_EDITOR_TITLES
SUB r3 r3 r9
SUBIS r3 12
BRS.EQ .gui_old_document
SUBIS r3 20
BRS.NE .gui_remember
LDIS r1 56
CALLS .gui_clear_row
JMPS .gui_remember
.gui_old_document
LDIS r3 56
JMPS .gui_eight_rows

.gui_old_file
LDIS r1 48
CALLS .gui_clear_row
LDIS r9 GUI_FILE_TITLES
SUB r3 r3 r9
BRS.EQ .gui_old_directory
SUBIS r3 8
BRS.NE .gui_remember
LDIS r3 60
JMPS .gui_eight_rows
.gui_old_directory
LDIS r1 60
CALLS .gui_clear_row
LDIS r3 84
LDIS r4 3
JMPS .gui_twelve_pitch
.gui_dynamic
LDIS r9 512
CMP r5 r9
BRS.NE .gui_regular
LDIS r9 SYS_UI_MINER_VIEW
CMP r15 r9
BRS.EQ .gui_old_miner
LDIS r9 SYS_UI_MONITOR_VIEW
CMP r15 r9
BRS.NE .gui_regular
LDIS r3 40
LDIS r4 10
JMPS .gui_ten_pitch
.gui_old_miner
LDW r3 r14 8
LDIS r9 GUI_MINER_KEYS
SUB r3 r3 r9
BRS.EQ .gui_old_config
SUBIS r3 4
BRS.NE .gui_old_run
LDIS r1 64
CALLS .gui_clear_row
JMPS .gui_remember
.gui_old_run
LDIS r3 44
LDIS r4 8
.gui_twelve_pitch
LDIS r6 12
JMPS .gui_old_rows
.gui_old_config
LDIS r3 48
LDIS r4 5
LDIS r6 16
JMPS .gui_old_rows
.gui_eight_rows
LDIS r4 8
.gui_ten_pitch
LDIS r6 10
.gui_old_rows
MOV r1 r3
CALLS .gui_clear_row
ADD r3 r3 r6
DEC r4
BRS.NE .gui_old_rows
JMPS .gui_remember
.gui_regular
LDIS r9 SYS_UI_CALCULATOR_VIEW
CMP r15 r9
BRS.EQ .gui_one_line
LDIS r9 SYS_UI_TERMINAL_VIEW
CMP r15 r9
BRS.EQ .gui_one_line
LDIS r1 40
LDIS r2 100
CALLS .gui_clear_region
JMPS .gui_remember
.gui_one_line
LDIS r1 48
CALLS .gui_clear_row
JMPS .gui_remember

.gui_clear_row
LDIS r2 7
.gui_clear_region
STW r7 r0 8
STW r7 r1 12
LDIS r9 320
STW r7 r9 16
STW r7 r2 20
STW r7 r0 24
LDIS r9 8
JMPS .gui_submit

.gui_repaint
STW r7 r0 8
LDIS r9 1
CALLS .gui_submit
.gui_remember
STW r14 r15 0
STW r14 r12 4
STW r14 r13 8
LDIS r6 GUI_METERS
LDW r9 r6 12
STW r14 r9 12
LDW r9 r6 16
STW r14 r9 16
LDW r9 r6 4
STW r14 r9 20
JMPS .gui_white

; A status refresh keeps the canvas. Copy the front to the back and
; black out only the bottom forty rows before redrawing the counters.
.gui_refresh
MOV r5 r0
LDIS r11 28
LDIS r14 GUI_PREVIOUS
STW r14 r0 0
LDIS r9 19
CALLS .gui_submit
STW r7 r0 8
LDIS r9 17
CALLS .gui_submit
LDIS r9 140
STW r7 r9 12
LDIS r9 320
STW r7 r9 16
LDIS r9 40
STW r7 r9 20
STW r7 r0 24
LDIS r9 8
CALLS .gui_submit
.gui_white
; Preserve both the row mask and the deferred-present request.
MOV r14 r11
LDIS r9 512
CMP r5 r9
BRS.NE .gui_color
ORIS r14 32
.gui_color
STW r7 r8 8
LDIS r9 17
CALLS .gui_submit
MOV r9 r14
ANDIS r9 1
BRS.EQ .gui_status
MOV r3 r12
MOV r4 r0
CALLS .gui_line
LDIS r3 4
CALLS .gui_draw_line

; One 32-byte staging slot per row. Total capacities are fixed when
; building the flash image, used bytes are read from OS state at draw time.
.gui_status
LDIS r12 GUI_STATUS
MOV r9 r14
ANDIS r9 4
BRS.EQ .gui_fast
MOV r3 r12
LDIS r4 32
CALLS .gui_line
LDIS r3 GUI_METERS
LDW r3 r3 12
ADDIS r5 8
CALLS .gui_hex
LDIS r3 144
CALLS .gui_draw_line

.gui_fast
MOV r9 r14
ANDIS r9 8
BRS.EQ .gui_flash
LEA r3 r12 4
LDIS r4 64
CALLS .gui_line
LDIS r3 GUI_METERS
LDW r3 r3 16
ADDIS r5 8
CALLS .gui_hex
LDIS r3 156
CALLS .gui_draw_line

.gui_flash
MOV r9 r14
ANDIS r9 16
BRS.EQ .gui_hint
LEA r3 r12 8
LDIS r4 96
CALLS .gui_line
LDIS r3 GUI_METERS
LDW r3 r3 4
ADDIS r5 8
CALLS .gui_hex
LDIS r3 168
CALLS .gui_draw_line
.gui_hint
MOV r9 r14
ANDIS r9 2
BRS.EQ .gui_present

MOV r3 r13
LDIS r4 128
CALLS .gui_line
LDIS r3 28
CALLS .gui_draw_line
.gui_present
LDIS r9 SYS_UI_MONITOR_VIEW
CMP r15 r9
BRS.NE .gui_maybe_folder
LDIS r9 GUI_ALLOC_HELP
CMP r13 r9
BRS.EQ .gui_allocations
.gui_maybe_folder
; Folder instructions belong to the directory screen. Keep them in
; shared flash with the other fixed labels, outside the app executable.
LDIS r9 SYS_UI_FILE_LIST
CMP r15 r9
BRS.NE .gui_swap
LDIS r9 GUI_FILES_HELP
CMP r13 r9
BRS.NE .gui_swap
LDIS r9 GUI_METERS
LDW r9 r9 0
SUBIS r9 2
BRS.NE .gui_swap
LDIS r3 GUI_FOLDER_KEYS
LDIS r4 160
CALLS .gui_line
ADDIS r3 4
LDIS r4 192
CALLS .gui_line
LDIS r3 96
LDIS r4 160
CALLS .gui_draw_line
LDIS r3 108
LDIS r4 192
CALLS .gui_draw_line
.gui_swap
ANDIS r14 32
BRS.EQ .gui_swap_now
MOV r1 r0
LDIS r2 1
RET
.gui_swap_now
LDIS r9 20
CALLS .gui_submit
JMPS .gui_fence_wait

; Only the allocation view uses this gap between the 32 supervisor
; return words (0x2040..0x20bf) and control state (0x2100).
define GUI_LEDGER 0x20c0
.gui_allocations
LDIS r1 GUI_LEDGER
LDIS r2 GUI_ALLOC_INITIAL
LDIS r3 16
.gui_alloc_init
LDW r4 r2 0
STW r1 r4 0
ADDIS r1 4
ADDIS r2 4
DEC r3
BRS.NE .gui_alloc_init

LDIS r1 GUI_LEDGER
LDIS r2 GUI_METERS
LDW r3 r2 12
LDW r4 r2 28
STW r1 r4 4
LDW r5 r1 12
SUB r5 r5 r3
STW r1 r5 12
SUB r3 r3 r4
LDW r5 r1 0
SUB r3 r3 r5
STW r1 r3 8
LDW r3 r2 16
STW r1 r3 16
LDW r4 r1 20
SUB r4 r4 r3
STW r1 r4 20
LDW r3 r2 4
LDW r4 r1 56
SUB r4 r4 r3
STW r1 r4 56
LDW r4 r1 60
SUB r4 r4 r3
BRS.C .gui_alloc_limit
MOV r4 r0
.gui_alloc_limit
STW r1 r4 60

; Read all mounted entries only when requested. Count allocated blocks
; including padding. An untrusted type cannot select a scratch address.
LDI r2 0x01000200
LDIS r3 64
LDIS r4 GUI_ALLOC_KINDS
LDIS r5 8
.gui_alloc_slot
LDB r6 r2 0
CMP r6 r0
BRS.EQ .gui_alloc_next
LDB r6 r2 1
CMP r6 r5
BRS.C .gui_alloc_next
ADD r6 r4 r6
LDB r6 r6 0
ADD r6 r1 r6
LDW r9 r2 12
SHL r9 r9 r5
LDW r10 r6 0
ADD r10 r10 r9
STW r6 r10 0
.gui_alloc_next
ADDIS r2 64
DEC r3
BRS.NE .gui_alloc_slot

LDIS r12 GUI_ALLOC_ROWS
MOV r13 r1
LDIS r14 40
.gui_alloc_row
MOV r3 r12
LDIS r4 160
CALLS .gui_line
LDIS r9 40
CMP r14 r9
BRS.EQ .gui_alloc_draw
LDIS r9 90
CMP r14 r9
BRS.EQ .gui_alloc_draw
LDW r3 r13 0
ADDIS r5 8
CALLS .gui_hex
LDW r3 r13 4
ADDIS r5 8
CALLS .gui_hex
ADDIS r13 8
.gui_alloc_draw
MOV r3 r14
CALLS .gui_draw_line
ADDIS r12 4
ADDIS r14 10
LDIS r9 140
CMP r14 r9
BRS.NE .gui_alloc_row
JMPS .gui_swap_now

; Each four-byte row in flash selects four shared eight-byte text runs.
; Expand them directly into the GPU slot at r4, with no RAM buffer.
.gui_line
LEA r5 r7 1024
ADD r5 r5 r4
LDIS r6 GUI_RUNS
LDIS r10 3
LDB r9 r3 0
SHL r9 r9 r10
ADD r9 r9 r6
LDW r11 r9 0
STW r5 r11 0
LDW r11 r9 4
STW r5 r11 4
LDB r9 r3 1
SHL r9 r9 r10
ADD r9 r9 r6
LDW r11 r9 0
STW r5 r11 8
LDW r11 r9 4
STW r5 r11 12
LDB r9 r3 2
SHL r9 r9 r10
ADD r9 r9 r6
LDW r11 r9 0
STW r5 r11 16
LDW r11 r9 4
STW r5 r11 20
LDB r9 r3 3
SHL r9 r9 r10
ADD r9 r9 r6
LDW r11 r9 0
STW r5 r11 24
LDW r11 r9 4
STW r5 r11 28
RET

; Store r3 as eight upper-case hexadecimal digits at r5 and advance it.
.gui_hex
LDIS r6 8
LDIS r9 GUI_HEX
LDIS r10 4
.gui_hex_loop
ROL r3 r3 r10
MOV r11 r3
ANDIS r11 15
ADD r11 r11 r9
LDB r11 r11 0
STB r5 r11 0
INC r5
DEC r6
BRS.NE .gui_hex_loop
RET

.gui_draw_line
STW r7 r4 8
LDIS r9 32
STW r7 r9 12
LDIS r9 4
STW r7 r9 16
STW r7 r3 20
STW r7 r0 24
LDIS r9 12
JMPS .gui_submit

; Show a scanout-only notice. The caller supplies the code in r1, including
; its unsaved-data flag. r2 requests a failed-close choice. Only an explicit
; confirmation on the already-visible Discard selection returns 1.
.gui_notice
LDI r7 GUI_DEVICE
LDIS r8 1
MOV r11 r1
MOV r12 r2
MOV r13 r0
CMP r12 r0
BRS.EQ .gui_notice_redraw
LDIS r11 6
.gui_notice_redraw
CALLS .gui_overlay
.gui_notice_wait
CALLS .os_get_event
LDIS r9 10
SHR r10 r1 r9
ANDIS r10 255
CMP r10 r8
BRS.NE .gui_notice_button
LDIS r9 18
SHR r10 r1 r9
ANDIS r10 255
LDIS r9 13
CMP r10 r9
BRS.EQ .gui_notice_accept
LDIS r9 27
CMP r10 r9
BRS.EQ .gui_notice_end
LDIS r9 130
CMP r10 r9
BRS.EQ .gui_keep
INC r9
CMP r10 r9
BRS.EQ .gui_discard
JMPS .gui_notice_wait
.gui_notice_button
LDIS r9 18
CMP r10 r9
BRS.EQ .gui_keep
INC r9
CMP r10 r9
BRS.EQ .gui_discard
INC r9
CMP r10 r9
BRS.EQ .gui_notice_accept
BRS.LT .gui_notice_wait
; B and universal navigation cancel the attempted departure.
LDIS r9 25
CMP r10 r9
BRS.LE .gui_notice_end
JMPS .gui_notice_wait
.gui_keep
LDIS r10 6
JMPS .gui_choice
.gui_discard
LDIS r10 7
.gui_choice
CMP r12 r0
BRS.EQ .gui_notice_wait
CMP r11 r10
BRS.EQ .gui_notice_wait
MOV r11 r10
JMPS .gui_notice_redraw
.gui_notice_accept
CMP r12 r0
BRS.EQ .gui_notice_end
LDIS r9 7
CMP r11 r9
BRS.NE .gui_notice_end
LDIS r13 1
.gui_notice_end
MOV r11 r0
CALLS .gui_overlay
MOV r1 r13
MOV r2 r0
RET

; Even a sticky capacity fault must not prevent its recovery screen.
; Drain the entire queue first, so a failing older app command cannot
; discard the overlay. Fence both showing and restoring the front frame.
.gui_overlay
CALLS .gui_drain
STW r7 r11 8
STW r7 r0 12
STW r7 r0 16
STW r7 r0 20
STW r7 r0 24
LDIS r9 24
CALLS .gui_submit
CALLS .gui_drain
JMPS .gui_issue_fence
.gui_drain
LDW r10 r7 0
ANDIS r10 GUI_BUSY_MASK
BRS.NE .gui_drain
RET
