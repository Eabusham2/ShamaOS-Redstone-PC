; Supervisor vectors. The CPU fetches these instructions from physical
; ShamaFS flash, including after the cache and working RAM have been erased.
.os_reset
JMPS .os_boot
.os_trap
JMPS .os_enter

define OS_FRAME 0x2000
define OS_STATE 0x2100
define OS_INPUT 0x02001000
define OS_NAME 0x2400
define OS_CTX 0x2600
define OS_TEXT 0x4000
define OS_STAGE 0x14000
define OS_RECORD 0x40b0
define OS_FLASH 0x01000000
define OS_APP 0
define OS_FLASH_USED 4
define OS_PROTECT 8
define OS_RAM_USED 12
define OS_CACHE_USED 16
define OS_LIFECYCLE 20
define OS_OVERFLOW 24
define OS_LOADED 28
define OS_PAGE_MAP 32
define OS_TARGET 36
define OS_SHUTTING 40
define OS_STAGED 44
define OS_LENGTH 48
define OS_RECOVERY 52
define OS_NOTICED 56
define OS_FORCE 60
define OS_MASK 68
define OS_SPACE 72
define OS_EDIT_BYTES 76
define OS_LAST_TOTAL 80
define OS_LAST_CPU 84
define OS_LAST_SHA 88
define OS_LAST_GPU 92
define OS_INTERVAL_HEAD 96
define OS_INTERVAL_COUNT 100
; Supervisor PUSH and POP use the entire page at 0x2200.
define OS_SAMPLES 0x2300
define OS_ALLOCATIONS 128

.os_boot
; No CALL until the volatile frame and supervisor stack have been cleared.
LDIS r1 OS_FRAME
; The mounted filesystem clears its own protected workspace at 0x2700.
LDIS r2 0x2700
.os_boot_clear
STW r1 r0 0
STW r1 r0 4
STW r1 r0 8
STW r1 r0 12
ADDIS r1 16
CMP r1 r2
BRS.NC .os_boot_clear
LDIS r15 SYS_BOOT_MOUNT
CALLS .fs_entry
CMP r2 r0
BRS.NE .os_bad_boot
LDIS r14 OS_STATE
JMPS .os_install
.os_bad_boot
HLT

; Preserve all application state other than r1/r2 on ordinary calls.
; Interrupts and CFLUSH restore both result registers as well. The CPU
; saves r15, flags and the return PC before exposing the cause in r15.
.os_enter
; Most idle time is spent yielding or polling an empty queue. Only r1,
; r2 and the hardware-saved cause register are needed on these paths.
SUBIS r15 SYS_YIELD
BRS.EQ .os_idle
DEC r15
BRS.NE .os_not_poll
; A single read both captures and acknowledges the presented record.
; Use only hardware-saved r15 and the two result registers until an
; actual foreground switch needs the complete software frame.
LDI r15 OS_INPUT
LDW r1 r15 24
CMP r1 r0
BRS.EQ .os_idle
LDW r2 r15 12
ANDIS r2 256
LDIS r15 OS_STATE
STW r15 r2 OS_OVERFLOW
LDIS r15 22
SHR r2 r1 r15
LDIS r15 10
SHL r1 r1 r15
; Only the low event byte selects a universal action (codes 22..25).
MOV r15 r1
ANDIS r15 0x3fc00
SUBIS r15 22528
BRS.C .os_switch_event
IRET
.os_switch_event
; A universal event can overtake an ordinary key before the ACK.
; Dispatch the captured word exactly once without popping its successor.
LDIS r15 SYS_APP_EVENT
JMPS .os_save_frame
.os_not_poll
ADDIS r15 SYS_GET_EVENT
SUBIS r15 SYS_GPU_FENCE
BRS.NE .os_restore_cause
; Serialize old fences and preserve the capacity error convention.
LDI r15 GUI_DEVICE
.os_fast_drain
LDW r2 r15 0
MOV r1 r2
ANDIS r2 GUI_CAPACITY
BRS.NE .os_fast_fault
ANDIS r1 GUI_BUSY_MASK
BRS.NE .os_fast_drain
LDW r1 r15 48
INC r1
LDIS r2 22
STW r15 r2 4
LDIS r2 1
STW r15 r2 40
.os_fast_wait
LDW r2 r15 48
CMP r2 r1
BRS.NE .os_fast_wait
MOV r2 r0
IRET
.os_fast_fault
LDIS r1 -10
LDIS r2 -1
IRET
.os_restore_cause
ADDIS r15 SYS_GPU_FENCE
JMPS .os_save_frame
.os_idle
MOV r1 r0
MOV r2 r0
IRET
.os_save_frame
PUSH r15
LDIS r15 OS_FRAME
STW r15 r1 0
STW r15 r2 4
STW r15 r3 8
STW r15 r4 12
STW r15 r5 16
STW r15 r6 20
STW r15 r7 24
STW r15 r8 28
STW r15 r9 32
STW r15 r10 36
STW r15 r11 40
STW r15 r12 44
STW r15 r13 48
STW r15 r14 52
POP r14
STW r15 r14 56
MOV r15 r14
LDIS r14 OS_STATE
LDI r13 OS_INPUT
LDW r12 r13 12
ANDIS r12 256
STW r14 r12 OS_OVERFLOW

LDIS r12 0x1000
CMP r15 r12
BRS.C .os_interrupt
LDIS r12 SYS_FILE_CREATE
CMP r15 r12
BRS.C .os_external
LDIS r12 SYS_GET_TIME
CMP r15 r12
BRS.EQ .os_time
LDIS r12 SYS_GET_COUNTER
CMP r15 r12
BRS.EQ .os_time
LDIS r12 SYS_PEEK_WORD
CMP r15 r12
BRS.EQ .os_peek
LDIS r12 SYS_MONITOR_SAMPLE
CMP r15 r12
BRS.EQ .os_monitor_sample
LDIS r12 SYS_NEXT_PROGRAM
CMP r15 r12
BRS.EQ .os_next_program
LDIS r12 SYS_EDITOR_RESIZE
CMP r15 r12
BRS.EQ .os_resize_editor
LDIS r12 SYS_ALLOC
CMP r15 r12
BRS.EQ .os_allocate
LDIS r12 SYS_FREE
CMP r15 r12
BRS.EQ .os_free
LDIS r12 SYS_RAM_USAGE
CMP r15 r12
BRS.EQ .os_ram_usage
LDIS r12 SYS_CACHE_USAGE
CMP r15 r12
BRS.EQ .os_cache_usage
LDIS r12 SYS_CACHE_FLUSH_APP
CMP r15 r12
BRS.EQ .os_flush_call
LDIS r12 SYS_APP_EVENT
CMP r15 r12
BRS.EQ .os_app_event
LDIS r12 SYS_LIFECYCLE_STATUS
CMP r15 r12
BRS.EQ .os_lifecycle
LDIS r12 SYS_SHUTDOWN
CMP r15 r12
BRS.EQ .os_shutdown
LDIS r12 SYS_APP_LAUNCH
CMP r15 r12
BRS.EQ .os_launch
LDIS r12 SYS_BOOT_MOUNT
CMP r15 r12
BRS.EQ .os_fs
LDIS r12 SYS_BOOT_LOAD_OS
CMP r15 r12
BRS.EQ .os_desktop
LDIS r12 SYS_EXIT
CMP r15 r12
BRS.EQ .os_desktop
LDIS r12 SYS_APP_EXIT_FOREGROUND
CMP r15 r12
BRS.EQ .os_desktop
JMPS .os_bad_call

.os_external
LDIS r12 SYS_FS_SYNC
CMP r12 r15
BRS.C .os_fs
LDIS r12 SYS_GET_CONTROLLER
CMP r15 r12
BRS.EQ .os_controller
LDIS r12 SYS_INPUT_STATUS
CMP r15 r12
BRS.EQ .os_input_status
LDIS r12 SYS_GET_KEY
CMP r15 r12
BRS.EQ .os_key
LDIS r12 SYS_GPU_SUBMIT
CMP r15 r12
BRS.NC .os_bad_call
LDIS r12 SYS_GPU_BATCH
CMP r15 r12
BRS.EQ .os_batch
LDIS r12 SYS_UI_CALCULATOR_VIEW
CMP r12 r15
BRS.C .os_gui
LDIS r12 SYS_MINER_LOG_RESULT
CMP r15 r12
BRS.NC .os_bad_call
LDIS r12 SYS_MINER_LOAD_STATE
CMP r12 r15
BRS.C .os_fs
LDIS r12 SYS_ASSEMBLE
CMP r15 r12
BRS.EQ .os_assemble
LDIS r12 SYS_RUN_BUFFER
CMP r15 r12
BRS.EQ .os_run
.os_bad_call
LDIS r1 -1
LDIS r2 -1
JMPS .os_return

.os_gui
CALLS .gui_entry
JMPS .os_return
.os_fs
CALLS .fs_entry
LDIS r14 OS_STATE
LDW r3 r14 OS_PROTECT
CMP r3 r0
BRS.NE .os_full
STW r14 r0 OS_NOTICED
; A copy-on-write reservation may exceed 95 percent even when the
; committed allocation is still below the threshold.
LDIS r4 -8
CMP r1 r4
BRS.EQ .os_refused_reservation
JMPS .os_return
.os_full
LDW r4 r14 OS_NOTICED
CMP r4 r0
BRS.NE .os_return
STW r14 r3 OS_NOTICED
.os_refused_reservation
PUSH r1
PUSH r2
LDIS r1 1
MOV r2 r0
CALLS .gui_notice
POP r2
POP r1
JMPS .os_return
.os_assemble
CALLS .asm_entry
; Restore the one borrowed symbol page, including any output there.
; Full-word writes in the upper cache bank already updated both copies.
PUSH r1
PUSH r2
LDIS r3 ASM_SCRATCH
CALLS .os_flush
POP r2
POP r1
JMPS .os_return

.os_interrupt
LDIS r12 0x1014
CMP r15 r12
BRS.EQ .os_flush_op
LDIS r12 0x1004
CMP r15 r12
BRS.EQ .os_write_notice
LDIS r12 0x1003
CMP r15 r12
BRS.EQ .os_cpu_fault
LDIS r12 0x1002
CMP r15 r12
BRS.EQ .os_gpu_fault
; Never close over an odd sequence-protected write. IRET gives the
; interrupted app an instruction to finish the write, including SYS.
CALLS .os_sequence
BRS.NE .os_defer
LDIS r12 0x1000
CMP r15 r12
BRS.EQ .os_power_down
LDW r1 r13 32
ANDIS r1 255
BRS.EQ .os_resume
JMPS .os_universal
.os_defer
LDW r3 r13 44
CMP r3 r0
BRS.EQ .os_resume
JMPS .os_cpu_fault
.os_power_down
LDIS r3 2
STW r13 r3 36
.os_shutdown
LDIS r3 1
STW r14 r3 OS_SHUTTING
MOV r1 r0
MOV r2 r0
JMPS .os_close_request
.os_write_notice
LDIS r3 8
STW r13 r3 36
LDIS r1 1
MOV r2 r0
CALLS .gui_notice
JMPS .os_resume
.os_cpu_fault
LDW r1 r13 48
SUBIS r1 8
BRS.EQ .os_ram_fault
LDIS r1 5
JMPS .os_recovery
.os_gpu_fault
LDIS r3 4
STW r13 r3 36
LDIS r1 4
JMPS .os_recovery

.os_ram_usage
LDW r1 r14 OS_RAM_USED
LDIS r2 OS_RAM
JMPS .os_return
.os_cache_usage
LDW r1 r14 OS_CACHE_USED
LDIS r2 OS_CACHE
JMPS .os_return
.os_lifecycle
LDW r1 r14 OS_LIFECYCLE
LDW r2 r14 OS_TARGET
LDW r3 r14 OS_SHUTTING
CMP r3 r0
BRS.EQ .os_return
ORIS r2 16
JMPS .os_return
.os_time
RDTIME r1
RDPMC r2 5
JMPS .os_return
.os_key
LDW r1 r13 28
LDIS r2 8
SHR r1 r1 r2
ANDIS r1 255
MOV r2 r0
JMPS .os_return
.os_controller
LDW r1 r13 0
MOV r2 r0
JMPS .os_return
.os_input_status
LDW r1 r13 12
MOV r2 r0
JMPS .os_return
.os_app_event
LDIS r3 10
SHR r1 r1 r3
ANDIS r1 255
LDIS r3 22
CMP r1 r3
BRS.NC .os_zero_result
.os_universal
LDIS r3 25
CMP r3 r1
BRS.NC .os_zero_result
SUBIS r1 23
BRS.LE .os_desktop
MOV r2 r0
JMPS .os_launch
.os_desktop
MOV r1 r0
MOV r2 r0
JMPS .os_launch

; Raw MMIO returns the 26-bit FIFO record captured on the ACK edge.
.os_get_event
LDI r1 OS_INPUT
LDW r1 r1 24
PUSH r3
LDIS r3 22
SHR r2 r1 r3
LDIS r3 10
SHL r1 r1 r3
POP r3
RET
.os_flush_op
LDW r3 r14 OS_CACHE_USED
CALLS .os_flush
JMPS .os_resume
.os_flush_call
LDW r3 r14 OS_CACHE_USED
CALLS .os_flush
LDW r1 r14 OS_CACHE_USED
MOV r2 r0
JMPS .os_return
.os_flush
MOV r1 r0
LDIS r2 OS_BACKING
.os_copy
; Word-aligned executable loads and cache flushes share one loop. Read
; independent words together, then issue their stores without RAW stalls.
LDIS r6 16
.os_copy_block
CMP r3 r6
BRS.NC .os_copy_tail
LDW r4 r1 0
LDW r5 r1 4
STW r2 r4 0
STW r2 r5 4
LDW r4 r1 8
LDW r5 r1 12
STW r2 r4 8
STW r2 r5 12
ADDIS r1 16
ADDIS r2 16
SUBIS r3 16
BRS.NE .os_copy_block
RET
.os_copy_tail
CMP r3 r0
BRS.EQ .os_copy_done
.os_copy_word
LDW r4 r1 0
STW r2 r4 0
ADDIS r1 4
ADDIS r2 4
SUBIS r3 4
BRS.NE .os_copy_word
.os_copy_done
RET

.os_zero_result
MOV r1 r0
MOV r2 r0
JMPS .os_return
.os_resume
LDIS r15 OS_FRAME
LDW r1 r15 0
LDW r2 r15 4
.os_return
LDIS r15 OS_FRAME
LDW r3 r15 8
LDW r4 r15 12
LDW r5 r15 16
LDW r6 r15 20
LDW r7 r15 24
LDW r8 r15 28
LDW r9 r15 32
LDW r10 r15 36
LDW r11 r15 40
LDW r12 r15 44
LDW r13 r15 48
LDW r14 r15 52
IRET

; Read-only diagnostic windows. MMIO reads could acknowledge keys or
; touch a device, so the browser can never issue them, even on wraparound.
.os_peek
LDW r4 r14 OS_APP
SUBIS r4 4
BRS.NE .os_bad_call
MOV r4 r1
ANDIS r4 3
BRS.NE .os_bad_call
LDIS r4 OS_RAM
CMP r1 r4
BRS.NC .os_peek_read
LDIS r4 OS_BACKING
CMP r1 r4
BRS.NC .os_bad_call
ADDIS r4 OS_CACHE
CMP r1 r4
BRS.NC .os_peek_read
LDI r4 OS_FLASH
CMP r1 r4
BRS.NC .os_bad_call
LDI r4 OS_FLASH_END
CMP r1 r4
BRS.C .os_bad_call
.os_peek_read
LDW r1 r1 0
MOV r2 r0
JMPS .os_return

; Eight complete app intervals live in the protected 0x2300 page.
; Counter differences are modulo 2^32. Reading TOTAL latches all three
; concurrent hardware activity counters on the same admitted core edge.
.os_monitor_sample
LDW r3 r14 OS_INTERVAL_COUNT
CMP r1 r3
BRS.C .os_bad_call
LDIS r3 8
CMP r2 r3
BRS.C .os_bad_call
LDW r3 r14 OS_INTERVAL_HEAD
DEC r3
SUB r3 r3 r1
ANDIS r3 7
LDIS r4 5
SHL r3 r3 r4
LDIS r4 2
SHL r2 r2 r4
ADD r3 r3 r2
ADDIS r3 OS_SAMPLES
LDW r1 r3 0
MOV r2 r0
JMPS .os_return

.os_begin_interval
LDI r3 OS_INPUT
LDW r4 r3 64
STW r14 r4 OS_LAST_TOTAL
LDW r4 r3 52
STW r14 r4 OS_LAST_CPU
LDW r4 r3 56
STW r14 r4 OS_LAST_SHA
LDW r4 r3 60
STW r14 r4 OS_LAST_GPU
RET

.os_end_interval
LDIS r14 OS_STATE
LDW r4 r14 OS_INTERVAL_HEAD
LDIS r3 5
SHL r5 r4 r3
ADDIS r5 OS_SAMPLES
INC r4
ANDIS r4 7
STW r14 r4 OS_INTERVAL_HEAD
LDW r4 r14 OS_INTERVAL_COUNT
LDIS r3 8
CMP r4 r3
BRS.C .os_interval_full
INC r4
STW r14 r4 OS_INTERVAL_COUNT
.os_interval_full
LDW r4 r14 OS_APP
STW r5 r4 0
LDI r3 OS_INPUT
LDW r4 r3 64
LDW r6 r14 OS_LAST_TOTAL
SUB r4 r4 r6
STW r5 r4 4
LDW r4 r3 52
LDW r6 r14 OS_LAST_CPU
SUB r4 r4 r6
STW r5 r4 8
LDW r4 r3 56
LDW r6 r14 OS_LAST_SHA
SUB r4 r4 r6
STW r5 r4 12
LDW r4 r3 60
LDW r6 r14 OS_LAST_GPU
SUB r4 r4 r6
STW r5 r4 16
LDW r4 r14 OS_RAM_USED
STW r5 r4 20
LDW r4 r14 OS_CACHE_USED
STW r5 r4 24
LDW r4 r14 OS_FLASH_USED
STW r5 r4 28
RET

; Submit RAM-backed lists through the same independent GPU FIFO. Each
; immutable record is one opcode followed by five argument words. Validate
; the complete range and opcode set before ringing the first doorbell.
.os_batch
LDIS r3 256
CMP r3 r2
BRS.NC .os_bad_call
MOV r3 r1
ANDIS r3 3
BRS.NE .os_bad_call
CMP r2 r0
BRS.EQ .os_zero_result
MOV r11 r1
MOV r12 r2
LDIS r3 24
MUL r2 r2 r3
CALLS .fs_range
CMP r1 r0
BRS.NE .os_return
MOV r4 r11
MOV r5 r12
LDIS r6 24
.os_batch_check
LDW r9 r4 0
CMP r6 r9
BRS.NC .os_bad_call
ADDIS r4 24
DEC r5
BRS.NE .os_batch_check
LDI r7 0x02000000
LDIS r8 1
MOV r13 r12
.os_batch_issue
LDW r3 r7 0
ANDIS r3 0x40000
BRS.NE .os_batch_fault
LDW r9 r11 0
LDW r1 r11 4
LDW r2 r11 8
LDW r3 r11 12
LDW r4 r11 16
LDW r5 r11 20
STW r7 r1 8
STW r7 r2 12
STW r7 r3 16
STW r7 r4 20
STW r7 r5 24
CALLS .gui_submit
ADDIS r11 24
DEC r13
BRS.NE .os_batch_issue
MOV r1 r12
MOV r2 r0
JMPS .os_return
.os_batch_fault
LDIS r1 -10
LDIS r2 -1
JMPS .os_return

; Desktop walks only executable records. Keep the selected table slot
; one-based, with zero for the position before the first user program.
; The returned read-only flash address is valid until a file mutation.
.os_next_program
LDW r3 r14 OS_APP
CMP r3 r0
BRS.NE .os_bad_call
LDIS r3 64
CMP r3 r1
BRS.NC .os_bad_call
MOV r13 r2
LDIS r3 1
CMP r2 r3
BRS.EQ .os_program_index
INC r2
BRS.NE .os_bad_call
.os_program_index
MOV r11 r1
.os_program_next
ADD r11 r11 r13
LEA r3 r11 -1
LDIS r4 64
CMP r3 r4
BRS.C .os_zero_result
LDIS r4 2
SHL r3 r3 r4
ADDIS r3 0x2900
LDW r12 r3 0
CMP r12 r0
BRS.EQ .os_program_next
LDB r4 r12 1
SUBIS r4 3
BRS.NE .os_program_next
LDW r4 r12 4
CMP r4 r0
BRS.EQ .os_program_next
LDIS r5 OS_EXEC
CMP r5 r4
BRS.NC .os_program_next
ANDIS r4 3
BRS.NE .os_program_next
LDB r7 r12 20
LDIS r8 OS_APP_RECORDS
LDIS r9 9
.os_program_filter
LDB r3 r8 16
CMP r3 r7
BRS.NE .os_program_more
LEA r1 r12 21
LEA r2 r8 17
CALLS .fs_equal
CMP r1 r0
BRS.NE .os_program_next
.os_program_more
ADDIS r8 32
DEC r9
BRS.NE .os_program_filter
MOV r1 r11
MOV r2 r12
JMPS .os_return

; Editor owns a contiguous prefix of its document arena only while in use.
; Bit 0 of the arena bitmap is 0x3000, so Editor starts at bit 1. Both
; masks are built before touching state or a page owned by SYS_ALLOC.
.os_resize_editor
LDW r4 r14 OS_APP
DEC r4
BRS.NE .os_bad_call
LDIS r4 65536
CMP r4 r1
BRS.NC .os_bad_call
ADDIS r1 4095
ANDIS r1 -4096
LDW r5 r14 OS_EDIT_BYTES
CMP r5 r1
BRS.EQ .os_resize_done
MOV r6 r1
LDIS r3 12
LDIS r4 2
SHR r7 r5 r3
SHL r7 r4 r7
SUBIS r7 2
SHR r8 r6 r3
SHL r8 r4 r8
SUBIS r8 2
LDW r9 r14 OS_PAGE_MAP
XOR r9 r9 r7
TEST r9 r8
BRS.NE .os_resize_busy
OR r9 r9 r8
; Sanitize exactly the acquired or returned pages, without clearing a
; single byte of the retained document or an unrelated heap allocation.
SUB r2 r6 r5
MOV r10 r2
MOV r1 r5
BRS.C .os_resize_clear
NEG r2 r2
MOV r1 r6
.os_resize_clear
ADDIS r1 OS_TEXT
CALLS .os_clear
STW r14 r9 OS_PAGE_MAP
STW r14 r6 OS_EDIT_BYTES
LDW r4 r14 OS_RAM_USED
ADD r4 r4 r10
STW r14 r4 OS_RAM_USED
MOV r1 r6
.os_resize_done
MOV r2 r0
JMPS .os_return
.os_resize_busy
LDIS r1 -7
LDIS r2 -1
JMPS .os_return

; RAM allocation is first-fit across all heap pages. Each of the 16 ownership
; records holds its address and length. The mask also reserves app pages.
.os_allocate
CMP r1 r0
BRS.EQ .os_bad_call
LDIS r3 OS_HEAP_BYTES
CMP r3 r1
BRS.NC .os_ram_fault
ADDIS r1 4095
LDIS r4 12
SHR r5 r1 r4
LDIS r3 1
SHL r3 r3 r5
DEC r3
LDW r6 r14 OS_PAGE_MAP
LDIS r7 0x3000
LDI r8 OS_HEAP_LIMIT
.os_find_run
CMP r3 r8
BRS.C .os_ram_fault
TEST r6 r3
BRS.EQ .os_find_slot
ADD r3 r3 r3
ADDIS r7 4096
JMPS .os_find_run
.os_find_slot
LEA r8 r14 OS_ALLOCATIONS
LDIS r9 16
.os_slot_loop
LDW r10 r8 0
CMP r10 r0
BRS.EQ .os_claim
ADDIS r8 8
DEC r9
BRS.NE .os_slot_loop
JMPS .os_ram_fault
.os_claim
OR r6 r6 r3
STW r14 r6 OS_PAGE_MAP
STW r8 r7 0
SHL r2 r5 r4
STW r8 r2 4
LDW r3 r14 OS_RAM_USED
ADD r3 r3 r2
STW r14 r3 OS_RAM_USED
MOV r1 r7
CALLS .os_clear
MOV r1 r7
MOV r2 r0
JMPS .os_return
.os_free
CMP r1 r0
BRS.EQ .os_bad_call
LEA r8 r14 OS_ALLOCATIONS
LDIS r9 16
.os_free_next
LDW r3 r8 0
CMP r3 r1
BRS.EQ .os_release
ADDIS r8 8
DEC r9
BRS.NE .os_free_next
JMPS .os_bad_call
.os_release
LDW r2 r8 4
STW r8 r0 0
STW r8 r0 4
LDIS r4 12
SHR r5 r2 r4
LDIS r6 1
SHL r6 r6 r5
DEC r6
SHR r5 r1 r4
SUBIS r5 3
SHL r6 r6 r5
LDW r5 r14 OS_PAGE_MAP
XOR r5 r5 r6
STW r14 r5 OS_PAGE_MAP
LDW r5 r14 OS_RAM_USED
SUB r5 r5 r2
STW r14 r5 OS_RAM_USED
CALLS .os_clear
JMPS .os_zero_result

.os_run
LDIS r3 OS_EXEC
CMP r3 r2
BRS.NC .os_code_fault
CMP r2 r0
BRS.EQ .os_bad_run
OR r4 r1 r2
ANDIS r4 3
BRS.NE .os_bad_run
ADD r4 r1 r2
BRS.C .os_ram_fault
LDI r3 OS_FLASH
CMP r1 r3
BRS.C .os_run_flash
LDIS r3 OS_RAM
CMP r3 r4
BRS.NC .os_ram_fault
LDIS r3 OS_STAGE
CMP r1 r3
BRS.C .os_run_ok
CMP r3 r4
BRS.NC .os_bad_run
LDIS r3 OS_TEXT
CMP r1 r3
BRS.NC .os_bad_run
LDW r3 r14 OS_APP
DEC r3
BRS.EQ .os_run_ok
DEC r3
BRS.NE .os_bad_run
JMPS .os_run_ok
.os_run_flash
LDI r3 OS_FLASH_END
CMP r3 r4
BRS.NC .os_ram_fault
.os_run_ok
STW r14 r1 OS_STAGED
STW r14 r2 OS_LENGTH
STW r14 r0 OS_SHUTTING
STW r14 r0 OS_FORCE
STW r14 r0 OS_LIFECYCLE
LDIS r1 15
STW r14 r1 OS_TARGET
JMPS .os_try_close
.os_bad_run
LDIS r1 -6
LDIS r2 -1
JMPS .os_return
.os_ram_fault
LDIS r1 2
JMPS .os_recovery
.os_code_fault
LDIS r1 3
.os_recovery
STW r14 r1 OS_RECOVERY
STW r14 r0 OS_SHUTTING
STW r14 r0 OS_TARGET
STW r14 r0 OS_STAGED
STW r14 r0 OS_FORCE
CALLS .os_sequence
BRS.EQ .os_try_close
; A faulting writer cannot complete an odd snapshot. Preserve the
; existing committed extent and report unsaved work after recovery.
.os_unsaved
LDW r1 r14 OS_RECOVERY
ORIS r1 128
STW r14 r1 OS_RECOVERY
JMPS .os_release_app

.os_sequence
LDW r7 r14 OS_APP
LDIS r8 1
CMP r7 r8
BRS.EQ .os_edit_seq
LDIS r8 3
CMP r7 r8
BRS.EQ .os_miner_seq
CMP r0 r0
RET
.os_edit_seq
LDIS r8 OS_CTX
LDW r8 r8 36
ANDIS r8 1
RET
.os_miner_seq
LDIS r8 OS_RECORD
LDW r8 r8 252
ANDIS r8 1
RET

.os_launch
LDIS r3 9
CMP r1 r3
BRS.C .os_bad_call
STW r14 r0 OS_SHUTTING
.os_close_request
STW r14 r1 OS_TARGET
ANDIS r2 1
STW r14 r2 OS_FORCE
STW r14 r0 OS_STAGED
STW r14 r0 OS_LIFECYCLE
.os_try_close
LDW r3 r14 OS_FORCE
CMP r3 r0
BRS.NE .os_release_app
LDW r3 r14 OS_APP
LDIS r4 3
CMP r3 r4
BRS.EQ .os_save_miner
LDIS r4 1
CMP r3 r4
BRS.NE .os_release_app
LDIS r4 OS_CTX
LDW r3 r4 20
CMP r3 r0
BRS.EQ .os_release_app
LDW r1 r4 0
CMP r1 r0
BRS.EQ .os_invalid_save
LDW r3 r4 8
LDIS r2 65535
CMP r2 r3
BRS.NC .os_invalid_save
LDIS r2 OS_TEXT
LDIS r15 SYS_FILE_WRITE
JMPS .os_save
.os_save_miner
LDIS r1 OS_RECORD
; Leaving before the miner has restored or initialized a record must
; never replace a valid saved run with an all-zero workspace.
LDW r4 r1 0
LDI r5 0x31524d53
CMP r4 r5
BRS.NE .os_release_app
LDW r4 r1 4
DEC r4
BRS.NE .os_release_app
STW r1 r0 24
LDIS r2 256
LDIS r15 0x054
.os_save
CALLS .fs_entry
LDIS r14 OS_STATE
LDIS r4 -1
CMP r2 r4
BRS.NE .os_release_app
JMPS .os_refuse
.os_invalid_save
LDIS r1 -6
.os_refuse
STW r14 r1 OS_LIFECYCLE
LDW r3 r14 OS_RECOVERY
CMP r3 r0
BRS.NE .os_unsaved
; A failed ordinary close remains cancelable. Do not touch the
; foreground's allocations, open files or code before confirmation.
LDIS r1 6
LDIS r2 1
CALLS .gui_notice
LDIS r14 OS_STATE
CMP r1 r0
BRS.NE .os_release_app
LDIS r4 OS_FRAME
LDW r3 r4 56
LDIS r5 0x1000
CMP r3 r5
BRS.C .os_resume
LDW r1 r14 OS_LIFECYCLE
LDIS r2 -1
JMPS .os_return

.os_release_app
CALLS .os_end_interval
CALLS .gui_leave
LDIS r14 OS_STATE
LDW r1 r14 OS_APP
CALLS .fs_cleanup
LDIS r14 OS_STATE
LDW r3 r14 OS_SHUTTING
CMP r3 r0
BRS.EQ .os_install
CALLS .os_clear_code
JMPS .os_purge
.os_install
; Cache and its shadow are always separate physical memories. A staged
; program is copied before any heap or Editor release can erase it.
LDW r1 r14 OS_STAGED
CMP r1 r0
BRS.NE .os_install_staged
LDW r4 r14 OS_TARGET
LDIS r5 5
SHL r4 r4 r5
LDIS r10 OS_APP_RECORDS
ADD r10 r10 r4
LDW r5 r10 8
STW r14 r5 OS_SPACE
LDW r5 r10 12
STW r14 r5 OS_MASK
; Always boot the rescue Desktop after a fault. A changed binary can
; relocate on every save, so resolve it against the mounted namespace.
LDW r4 r14 OS_RECOVERY
CMP r4 r0
BRS.NE .os_rescue
LEA r1 r10 17
LDB r2 r10 16
LDIS r14 0x2700
CALLS .fs_find
LDIS r14 OS_STATE
CMP r1 r0
BRS.EQ .os_rescue
MOV r12 r2
CALLS .fs_validate_entry
CMP r1 r0
BRS.NE .os_rescue
LDB r3 r12 1
SUBIS r3 3
BRS.NE .os_rescue
LDW r2 r12 4
LDIS r3 OS_EXEC
CMP r3 r2
BRS.NC .os_rescue
CMP r2 r0
BRS.EQ .os_rescue
MOV r3 r2
ANDIS r3 3
BRS.NE .os_rescue
LDW r1 r12 8
LDIS r3 8
SHL r1 r1 r3
ORI r1 OS_FLASH
JMPS .os_install_copy
.os_rescue
LDW r1 r10 0
CMP r1 r0
BRS.EQ .os_bad_slot
LDW r2 r10 4
LDW r5 r1 0
CMP r5 r2
BRS.NE .os_bad_slot
ADDIS r1 4
JMPS .os_install_copy
.os_install_staged
LDW r2 r14 OS_LENGTH
STW r14 r0 OS_SPACE
STW r14 r0 OS_MASK
.os_install_copy
STW r14 r2 OS_LOADED
; Each aligned supervisor word fills cache and its physical RAM backing
; in parallel. Wipe only the unused suffix before granting execution.
MOV r3 r2
MOV r2 r0
CALLS .os_copy
MOV r1 r2
LDIS r2 OS_EXEC
SUB r2 r2 r1
CALLS .os_clear
JMPS .os_purge
.os_bad_slot
LDW r1 r14 OS_TARGET
CMP r1 r0
BRS.EQ .os_bad_desktop
LDIS r1 3
STW r14 r1 OS_RECOVERY
STW r14 r0 OS_TARGET
STW r14 r0 OS_STAGED
JMPS .os_install
.os_bad_desktop
CALLS .os_clear_code
LDIS r1 -7
LDIS r2 -1
HLT

.os_purge
LEA r8 r14 OS_ALLOCATIONS
LDIS r9 16
.os_purge_next
LDW r1 r8 0
CMP r1 r0
BRS.EQ .os_purge_skip
LDW r2 r8 4
CALLS .os_clear
STW r8 r0 0
STW r8 r0 4
.os_purge_skip
ADDIS r8 8
DEC r9
BRS.NE .os_purge_next

; Clear exactly the workspace of the previous app. The Files-to-Editor
; transfer alone keeps the opened handle, name and edit context.
LDW r10 r14 OS_APP
LDIS r3 1
CMP r10 r3
BRS.NE .os_check_files
LDIS r1 OS_TEXT
LDW r2 r14 OS_EDIT_BYTES
CALLS .os_clear
STW r14 r0 OS_EDIT_BYTES
JMPS .os_clear_names
.os_check_files
LDIS r3 2
CMP r10 r3
BRS.NE .os_check_miner
LDW r4 r14 OS_TARGET
DEC r4
BRS.EQ .os_staging
.os_clear_names
LDIS r1 OS_NAME
LDIS r2 144
CALLS .os_clear
LDIS r1 OS_CTX
LDIS r2 68
CALLS .os_clear
JMPS .os_staging
.os_check_miner
LDIS r1 OS_TEXT
LDIS r2 64
LDIS r3 4
CMP r10 r3
BRS.EQ .os_clear_app
LDIS r2 OS_MINER_SPACE
LDIS r3 3
CMP r10 r3
BRS.EQ .os_clear_app
LDIS r1 0x5000
LDIS r2 OS_TERMINAL_SPACE
LDIS r3 5
CMP r10 r3
BRS.EQ .os_clear_app
LDIS r1 0x4200
LDIS r2 272
LDIS r3 7
CMP r10 r3
BRS.EQ .os_clear_app
LDIS r3 8
CMP r10 r3
BRS.NE .os_staging
LDIS r1 OS_TEXT
.os_clear_app
CALLS .os_clear

.os_staging
LDW r4 r14 OS_STAGED
CMP r4 r0
BRS.EQ .os_publish
LDI r3 OS_FLASH
CMP r4 r3
BRS.C .os_publish
LDIS r1 OS_STAGE
LDIS r2 16384
CMP r4 r1
BRS.NC .os_editor_stage
; Preserve cleanup of the dedicated staging area. A caller can also
; launch from high RAM, including a span crossing the old stage end.
ADD r5 r1 r2
LDW r6 r14 OS_LENGTH
ADD r6 r6 r4
CMP r5 r6
BRS.C .os_stage_clear
CMP r4 r5
BRS.NC .os_stage_extended
MOV r1 r4
.os_stage_extended
SUB r2 r6 r1
JMPS .os_stage_clear
.os_editor_stage
; If Editor owned it, the purge already cleared this whole text range.
LDIS r3 1
CMP r10 r3
BRS.EQ .os_publish
LDIS r1 OS_TEXT
LDIS r2 65536
.os_stage_clear
CALLS .os_clear
.os_publish
STW r14 r0 104
LDW r3 r14 OS_SHUTTING
CMP r3 r0
BRS.NE .os_power_ready
LDW r4 r14 OS_MASK
STW r14 r4 OS_PAGE_MAP
LDW r1 r14 OS_LOADED
LDW r2 r14 OS_SPACE
ADD r2 r2 r1
ADDIS r2 OS_RESIDENT
STW r14 r2 OS_RAM_USED
; Every executable admitted by the loader fits the complete cache.
STW r14 r1 OS_CACHE_USED
LDW r1 r14 OS_TARGET
STW r14 r1 OS_APP
LDW r1 r14 OS_RECOVERY
STW r14 r0 OS_RECOVERY
CMP r1 r0
BRS.NE .os_show_message
LDW r1 r14 OS_PROTECT
CMP r1 r0
BRS.EQ .os_execute
LDW r2 r14 OS_NOTICED
CMP r2 r0
BRS.NE .os_execute
STW r14 r1 OS_NOTICED
.os_show_message
MOV r2 r0
CALLS .gui_notice
.os_execute
LDIS r14 OS_STATE
CALLS .os_begin_interval
; A privileged launch resets the user register file, flags and stack
; pointers and fetches the first instruction from the physical cache.
SYS 0xfff
.os_power_ready
STW r14 r0 OS_APP
STW r14 r0 OS_LOADED
STW r14 r0 OS_RAM_USED
STW r14 r0 OS_CACHE_USED
LDI r3 OS_INPUT
LDIS r4 1
STW r3 r4 36
HLT

.os_clear_code
MOV r1 r0
LDIS r2 OS_EXEC
.os_clear
; r1 base, r2 number of bytes (word aligned), destroys r3 only.
LDIS r3 32
.os_clear_block
CMP r2 r3
BRS.NC .os_clear_tail
STW r1 r0 0
STW r1 r0 4
STW r1 r0 8
STW r1 r0 12
STW r1 r0 16
STW r1 r0 20
STW r1 r0 24
STW r1 r0 28
ADDIS r1 32
SUBIS r2 32
BRS.NE .os_clear_block
RET
.os_clear_tail
CMP r2 r0
BRS.EQ .os_clear_end
.os_clear_last
STW r1 r0 0
ADDIS r1 4
SUBIS r2 4
BRS.NE .os_clear_last
.os_clear_end
RET
