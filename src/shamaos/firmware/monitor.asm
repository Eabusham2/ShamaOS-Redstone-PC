; Monitor. Left/right pages, up/down 128 B, +/- 4 KiB, A refresh, B exit.
; Page 6 shows allocations.
; r15 prior counters then deltas, free RAM/FAST/flash, key, clock, limit.
LDIS r15 0x4000
LDI r14 0x020004a0
MOV r13 r0
CALLS .take
.page
MOV r12 r0
.view
LEA r1 r13 512
SYS SYS_UI_MONITOR_VIEW
LDIS r1 6
CMP r13 r1
BRS.EQ .schedule
CMP r2 r0
BRS.NE .compose
LDIS r1 19
SYS SYS_GPU_SUBMIT
.compose
LDIS r11 40
CALLS .clear
CMP r13 r0
BRS.EQ .activity
LDIS r1 1
CMP r13 r1
BRS.NE .browser
SYS SYS_RAM_USAGE
SUB r1 r2 r1
STW r15 r1 32
SYS SYS_CACHE_USAGE
SUB r1 r2 r1
STW r15 r1 36
SYS SYS_FLASH_USAGE
SUB r1 r2 r1
STW r15 r1 40
LDI r1 0x204d4152
STW r14 r1 8
LDI r1 0x20584548
STW r14 r1 12
LDI r1 0x54534146
STW r14 r1 24
LDI r1 0x58454820
STW r14 r1 28
STW r14 r1 44
LDI r1 0x48534c46
STW r14 r1 40
JMPS .table
.activity
LDI r1 0x20555043
STW r14 r1 8
LDI r1 0x20414853
STW r14 r1 24
LDI r1 0x20555047
STW r14 r1 40
CALLS .take
.table
LDI r1 0x20505041
STW r14 r1 0
LDIS r10 -1
.next
CALLS .line
CALLS .clear
CMP r10 r0
BRS.LT .now
MOV r9 r0
CALLS .field
CMP r2 r0
BRS.NE .finish
LDIS r2 9
CMP r1 r2
BRS.NC .app
MOV r1 r2
.app
; Literal words at 4,12,...
ADD r1 r1 r1
ADDIS r1 .names
LDIS r2 2
SHL r1 r1 r2
LDW r1 r1 4
STW r14 r1 0
JMPS .values
.now
CALLS .label
.values
CMP r13 r0
BRS.NE .bytes
CALLS .graph
CMP r10 r0
BRS.GE .done
STW r15 r7 44
JMPS .done
.bytes
LDIS r9 5
LEA r6 r14 6
.bytes_loop
CALLS .field
CALLS .hex
ADDIS r6 8
INC r9
LDIS r2 8
CMP r9 r2
BRS.NE .bytes_loop
.done
INC r10
LDIS r1 8
CMP r10 r1
BRS.NE .next
CALLS .line
.finish
LDIS r1 20
SYS SYS_GPU_SUBMIT
; Mirror graph history once, update only LIVE.
CMP r13 r0
BRS.NE .fence
LDIS r1 19
SYS SYS_GPU_SUBMIT
.fence
SYS SYS_GPU_FENCE
.schedule
RDPMC r1 0
STW r15 r1 48
.loop
SYS SYS_GET_EVENT
CMP r1 r0
BRS.NE .event
SYS SYS_YIELD
RDPMC r1 0
LDW r2 r15 48
SUB r1 r1 r2
LDIS r2 20
SHR r2 r1 r2
BRS.EQ .loop
.refresh
CALLS .take
CMP r13 r0
BRS.NE .schedule
CALLS .clear
CALLS .label
LDIS r10 -1
CALLS .graph
LDW r1 r15 44
CMP r1 r7
BRS.EQ .schedule
STW r15 r7 44
LDIS r11 50
LDIS r1 17
MOV r2 r0
SYS SYS_GPU_SUBMIT
LDIS r1 8
MOV r3 r11
LDIS r4 320
LDIS r5 7
SYS SYS_GPU_SUBMIT
LDIS r1 17
LDIS r2 1
SYS SYS_GPU_SUBMIT
CALLS .line
LDIS r1 20
SYS SYS_GPU_SUBMIT
JMPS .fence
.label
LDI r1 0x4556494c
CMP r13 r0
BRS.EQ .put
LDI r1 0x45455246
.put
STW r14 r1 0
RET

.event
LDIS r2 10
SHR r3 r1 r2
ANDIS r3 255
LDIS r4 128
SUBIS r3 16
BRS.EQ .up
DEC r3
BRS.EQ .scroll
DEC r3
BRS.EQ .left
DEC r3
BRS.EQ .right
DEC r3
BRS.EQ .manual
DEC r3
BRS.EQ .exit
ADDIS r3 20
BRS.NE .other
LDIS r2 18
SHR r3 r1 r2
ANDIS r3 255
LDIS r4 4096
SUBIS r3 43
BRS.EQ .scroll
SUBIS r3 2
BRS.EQ .up
JMPS .loop
.manual
CMP r13 r0
BRS.EQ .refresh
JMPS .view
.other
SYS SYS_APP_EVENT
JMPS .loop
.exit
SYS SYS_EXIT
JMPS .loop
.left
DEC r13
BRS.GE .page
LDIS r13 6
JMPS .page
.right
INC r13
LDIS r1 7
CMP r13 r1
BRS.NE .page
MOV r13 r0
JMPS .page
.up
NEG r4 r4
.scroll
LEA r1 r13 -2
LDIS r2 4
CMP r1 r2
BRS.C .loop
ADD r1 r12 r4
BRS.GE .max
MOV r1 r0
.max
LDW r2 r15 52
CMP r1 r2
BRS.LE .set
MOV r1 r2
.set
CMP r1 r12
BRS.EQ .loop
MOV r12 r1
JMPS .view

.browser
MOV r8 r0
MOV r7 r13
SUBIS r7 2
BRS.NE .fast
SYS SYS_RAM_USAGE
LDI r1 0x204d4152
JMPS .region
.fast
SYS SYS_CACHE_USAGE
LDI r1 0x54534146
DEC r7
BRS.EQ .region
LDIS r8 0x20000
LDI r1 0x4b434142
DEC r7
BRS.EQ .region
SYS SYS_FLASH_USAGE
LDI r8 0x1000000
LDI r1 0x48534c46
.region
SUBIS r2 128
STW r15 r2 52
STW r14 r1 0
LDI r1 0x58454820
STW r14 r1 4
LDI r1 0x524f5720
STW r14 r1 8
LDIS r1 0x5344
STH r14 r1 12
LDI r1 0x2d2f2b20
STW r14 r1 16
LDIS r1 0x4b34
STH r14 r1 20
CALLS .line
ADD r10 r8 r12
LDIS r8 8
.row
CALLS .clear
MOV r1 r10
MOV r6 r14
CALLS .hex
INC r6
LDIS r7 4
.words
MOV r1 r10
SYS SYS_PEEK_WORD
CMP r2 r0
BRS.EQ .valid
LDIS r1 '-'
STB r6 r1 0
ADDIS r6 8
JMPS .advance
.valid
CALLS .hex
.advance
ADDIS r10 4
INC r6
DEC r7
BRS.NE .words
CALLS .line
DEC r8
BRS.NE .row
CALLS .clear
LDI r1 0x20435943
STW r14 r1 0
LDI r1 0x54534e49
STW r14 r1 16
LEA r6 r14 4
RDPMC r8 1
RDPMC r1 0
CALLS .hex
LEA r6 r14 21
MOV r1 r8
CALLS .hex
CALLS .line
JMPS .finish

.take
; +64 latches elapsed, CPU active, SHA busy and GPU busy together.
LDI r5 0x02001000
LDW r1 r5 64
MOV r3 r15
CALLS .delta
LDW r1 r5 52
CALLS .delta
LDW r1 r5 56
CALLS .delta
LDW r1 r5 60
.delta
LDW r2 r3 0
STW r3 r1 0
SUB r1 r1 r2
STW r3 r1 16
ADDIS r3 4
RET
.field
CMP r10 r0
BRS.GE .old
LDIS r1 2
SHL r1 r9 r1
ADD r1 r15 r1
LDW r1 r1 12
RET
.old
MOV r1 r10
MOV r2 r9
SYS SYS_MONITOR_SAMPLE
RET

.graph
LDIS r9 1
CALLS .field
MOV r8 r1
MOV r7 r0
LEA r6 r14 6
.bar
INC r9
CALLS .field
LDIS r4 100
CMP r8 r0
BRS.EQ .missing
CMP r8 r1
BRS.NC .missing
LDI r3 42949673
CMP r1 r3
BRS.C .wide
MUL r1 r1 r4
BRS.EQ .decimal
CMP r1 r8
BRS.C .divide
; A nonzero interval below 1% has its own redraw key.
LDIS r2 0x3c20
STH r6 r2 0
LDIS r2 0x2531
STH r6 r2 2
LDIS r1 254
MOV r5 r0
JMPS .marks
.divide
DIV r1 r1 r8
JMPS .decimal
; Wide products.
.wide
MOV r5 r1
MOV r1 r0
MOV r3 r0
.add
ADD r3 r3 r5
BRS.C .sub
CMP r3 r8
BRS.NC .keep
.sub
SUB r3 r3 r8
INC r1
.keep
DEC r4
BRS.NE .add
.decimal
LDIS r2 '%'
STB r6 r2 3
LDIS r3 10
MOV r5 r1
LEA r4 r6 2
.digit
MOD r2 r5 r3
ADDIS r2 48
STB r4 r2 0
DEC r4
DIV r5 r5 r3
BRS.NE .digit
LDIS r3 3
SHL r5 r1 r3
.marks
LDIS r4 8
.mark
LDIS r3 '.'
SUBIS r5 100
BRS.NEG .dot
LDIS r3 '#'
.dot
STB r6 r3 5
INC r6
DEC r4
BRS.NE .mark
JMPS .pack
.missing
LDIS r1 '-'
STB r6 r1 2
ADDIS r6 8
LDIS r1 255
.pack
LDIS r3 8
SHL r7 r7 r3
OR r7 r7 r1
ADDIS r6 8
LDIS r3 4
CMP r9 r3
BRS.NE .bar
RET

.hex
LDIS r3 8
LDIS r4 4
.nibble
ROL r1 r1 r4
MOV r2 r1
ANDIS r2 15
SUBIS r2 10
BRS.NEG .digit0
ADDIS r2 7
.digit0
ADDIS r2 58
STB r6 r2 0
INC r6
DEC r3
BRS.NE .nibble
RET
.clear
LDI r1 0x20202020
LDIS r2 13
MOV r3 r14
.space
STW r3 r1 0
ADDIS r3 4
DEC r2
BRS.NE .space
RET
.line
LDIS r1 160
LDIS r2 51
LDIS r3 4
MOV r4 r11
SYS SYS_DRAW_TEXT
SYS SYS_GPU_FENCE
ADDIS r11 10
RET
.names
LDI r0 0x4b534544 ; DESK
LDI r0 0x54494445 ; EDIT
LDI r0 0x454c4946 ; FILE
LDI r0 0x454e494d ; MINE
LDI r0 0x204e4f4d ; MON
LDI r0 0x4d524554 ; TERM
LDI r0 0x434c4143 ; CALC
LDI r0 0x57415244 ; DRAW
LDI r0 0x46455250 ; PREF
LDI r0 0x52455355 ; USER
