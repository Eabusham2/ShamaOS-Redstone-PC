; ShamaOS Terminal. Up to 31 characters. Each edit submits one RAM batch.
define BUF 0x5000
define LIST 0x5020
LDIS r7 LIST
MOV r1 r7
LDIS r2 30
.init
STW r1 r0 0
ADDIS r1 4
DEC r2
BRS.NE .init
; COPY, two variable commands, SET_COLOR 1, SWAP.
LDIS r1 19
STW r7 r1 0
LDIS r1 17
STW r7 r1 72
LDIS r1 1
STW r7 r1 76
LDIS r1 20
STW r7 r1 96
LDIS r1 48
STW r7 r1 36
STW r7 r1 56
LDIS r1 5
STW r7 r1 60
LDIS r1 7
STW r7 r1 64
MOV r9 r0
.empty
MOV r8 r0
LDIS r15 4
CALLS .title
.loop
SYS SYS_GET_EVENT
CMP r1 r0
BRS.EQ .idle
LDIS r14 10
SHR r12 r1 r14
ANDIS r12 255
LDIS r14 21
CMP r12 r14
BRS.EQ .desktop
DEC r12
BRS.NE .universal
LDIS r14 18
SHR r13 r1 r14
ANDIS r13 255
LDIS r14 13
CMP r13 r14
BRS.EQ .execute
LDIS r14 8
CMP r13 r14
BRS.EQ .back
LDIS r14 32
CMP r13 r14
BRS.LT .loop
LDIS r14 126
CMP r13 r14
BRS.GT .loop
LDIS r14 31
CMP r8 r14
BRS.GE .loop
LDIS r14 97
CMP r13 r14
BRS.LT .append
LDIS r14 122
CMP r13 r14
BRS.GT .append
SUBIS r13 32
.append
CMP r9 r0
BRS.EQ .save
MOV r9 r0
CALLS .title
.save
LDIS r14 BUF
ADD r14 r14 r8
STB r14 r13 0
INC r8
STW r7 r15 32
ADDIS r15 6
LDIS r14 32
CMP r13 r14
BRS.EQ .loop
; COPY / DRAW_CHAR / SWAP.
LDIS r1 11
STW r7 r1 24
STW r7 r13 28
LDIS r1 20
STW r7 r1 48
LDIS r2 3
JMPS .submit
.back
CMP r8 r0
BRS.EQ .loop
DEC r8
SUBIS r15 6
LDIS r14 BUF
ADD r14 r14 r8
LDB r2 r14 0
SUBIS r2 32
BRS.EQ .loop
; COPY / SET_COLOR 0 / FILL_RECT / SET_COLOR 1 / SWAP.
LDIS r1 17
STW r7 r1 24
STW r7 r0 28
LDIS r1 8
STW r7 r1 48
STW r7 r15 52
LDIS r2 5
.submit
MOV r1 r7
SYS SYS_GPU_BATCH
SYS SYS_GPU_FENCE
JMPS .loop
.title
MOV r1 r9
SYS SYS_UI_TERMINAL_VIEW
RET
.execute
; One to five letters. Codes 1..26 make all tokens prefix-safe.
LDIS r1 5
CMP r8 r1
BRS.GT .unknown
CMP r8 r0
BRS.EQ .unknown
MOV r2 r0
MOV r3 r0
LDIS r4 BUF
.pack
LDB r5 r4 0
SUBIS r5 65
LDIS r6 26
CMP r5 r6
BRS.C .unknown
INC r5
SHL r2 r2 r1
OR r2 r2 r5
INC r4
INC r3
CMP r3 r8
BRS.NE .pack
LDIS r3 403 ; LS
CMP r2 r3
BRS.EQ .files
LDIS r3 168244 ; EDIT
CMP r2 r3
BRS.EQ .editor
LDIS r3 13485 ; MEM
CMP r2 r3
BRS.EQ .monitor
LDI r3 6686312 ; FLASH
CMP r2 r3
BRS.EQ .monitor
LDIS r3 7701 ; GPU
CMP r2 r3
BRS.EQ .monitor
LDI r3 13940914 ; MINER
CMP r2 r3
BRS.EQ .miner
LDI r3 16819668 ; PAINT
CMP r2 r3
BRS.EQ .paint
LDIS r3 99715 ; CALC
CMP r2 r3
BRS.EQ .calc
LDIS r3 19118 ; RUN
CMP r2 r3
BRS.EQ .files
LDIS r3 3124 ; CAT
CMP r2 r3
BRS.EQ .files
LDIS r3 589 ; RM
CMP r2 r3
BRS.EQ .files
LDIS r3 438 ; MV
CMP r2 r3
BRS.EQ .files
LDI r3 3544114 ; CLEAR
CMP r2 r3
BRS.EQ .empty
.unknown
LDIS r9 1
JMPS .empty
.files
LDIS r1 2
JMPS .launch
.editor
LDIS r1 1
JMPS .launch
.monitor
LDIS r1 4
JMPS .launch
.miner
LDIS r1 3
JMPS .launch
.paint
LDIS r1 7
JMPS .launch
.calc
LDIS r1 6
JMPS .launch
.desktop
MOV r1 r0
.launch
SYS SYS_APP_LAUNCH
HLT
.universal
SYS SYS_APP_EVENT
JMPS .loop
.idle
SYS SYS_YIELD
JMPS .loop
