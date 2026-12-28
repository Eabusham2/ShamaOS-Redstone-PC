; ShamaOS Desktop
; App IDs:
; 0 Desktop, 1 Editor, 2 File Explorer, 3 Bitcoin Miner,
; 4 System Monitor, 5 Terminal, 6 Calculator, 7 Paint, 8 Settings.

define EVT_UP 0x10
define EVT_DOWN 0x11
define EVT_LEFT 0x12
define EVT_RIGHT 0x13
define EVT_A 0x14

LEA r8 r0 1
MOV r6 r0

.redraw
MOV r1 r8
SYS SYS_UI_REDRAW
CMP r6 r0
BRS.NE .program_title

.loop
SYS SYS_GET_EVENT
CMP r1 r0
BRS.EQ .idle

; Extract event code: (r1 >> 10) & 0xff.
MOV r9 r1
LEA r10 r0 10
SHR r9 r9 r10
LEA r10 r0 0xff
AND r9 r9 r10

LEA r10 r0 EVT_UP
CMP r9 r10
BRS.EQ .prev
LEA r10 r0 EVT_LEFT
CMP r9 r10
BRS.EQ .prev
LEA r10 r0 EVT_DOWN
CMP r9 r10
BRS.EQ .next
LEA r10 r0 EVT_RIGHT
CMP r9 r10
BRS.EQ .next
LEA r10 r0 EVT_A
CMP r9 r10
BRS.EQ .open

; Kernel handles universal Home/Exit/Editor/Files.
SYS SYS_APP_EVENT
JMPS .redraw

.prev
CMP r6 r0
BRS.EQ .prev_menu
MOV r1 r6
LDIS r2 -1
SYS SYS_NEXT_PROGRAM
CMP r1 r0
BRS.GT .select_program
MOV r6 r0
.prev_menu
LEA r10 r0 1
CMP r8 r10
BRS.LE .redraw
DEC r8
JMPS .redraw

.next
LEA r10 r0 8
CMP r8 r10
BRS.GE .next_program
INC r8
JMPS .redraw

.next_program
MOV r1 r6
LDIS r2 1
SYS SYS_NEXT_PROGRAM
CMP r1 r0
BRS.LE .loop
.select_program
MOV r6 r1
MOV r7 r2
LDIS r8 9
JMPS .redraw

.program_title
LDIS r1 19
SYS SYS_GPU_SUBMIT
LDB r3 r7 20
LEA r4 r7 21
LDI r5 0x02000400
MOV r12 r3
.title_char
LDB r13 r4 0
STB r5 r13 0
INC r4
INC r5
DEC r12
BRS.NE .title_char
MOV r2 r0
LDIS r1 12
LDIS r4 4
LDIS r5 48
SYS SYS_GPU_SUBMIT
LDIS r1 20
SYS SYS_GPU_SUBMIT
SYS SYS_GPU_FENCE
JMPS .loop

.open
CMP r6 r0
BRS.EQ .open_app
; The directory cannot change underneath the only foreground application.
LDW r1 r7 8
LDIS r3 8
SHL r1 r1 r3
ORI r1 0x01000000
LDW r2 r7 4
SYS SYS_RUN_BUFFER
JMPS .loop
.open_app
MOV r1 r8
MOV r2 r0
SYS SYS_APP_LAUNCH
HLT

.idle
; Every view publishes the allocation meters. Idle polls change none.
SYS SYS_YIELD
JMPS .loop
