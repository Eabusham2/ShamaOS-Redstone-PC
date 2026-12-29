; Show all 17 sprite pages as a staircase on the 320 x 180 screen.
; Upload every image before drawing any of them. Each 16 x 51 sprite
; ends on the last byte of its 1 KiB page. Home returns to Desktop.
define GPU 0x02000000
define IMAGE 0x020008D0

LDI r8 GPU
LDI r9 0x01010101
MOV r10 r0
LEA r14 r0 17

.upload
CALLS .select_page
LDI r12 IMAGE
LEA r11 r0 16
.band
MOV r7 r0
CMP r10 r11
BRS.LT .blank
MOV r7 r9
.blank
LEA r13 r0 3
.row
STW r12 r7 0
STW r12 r7 4
STW r12 r7 8
STW r12 r7 12
LEA r12 r12 16
LEA r13 r13 -1
CMP r13 r0
BRS.NE .row
LEA r11 r11 -1
CMP r11 r0
BRS.GE .band
LEA r10 r10 1
CMP r10 r14
BRS.LT .upload

; Clear the back buffer. Read the resident pages in reverse order.
LEA r1 r0 1
MOV r2 r0
SYS SYS_GPU_SUBMIT
LEA r10 r0 16
LEA r11 r0 296
.draw
SYS SYS_GPU_FENCE
CALLS .select_page
LEA r1 r0 9
LEA r2 r0 208
MOV r3 r11
LEA r4 r0 64
LEA r5 r0 16
LEA r6 r0 51
SYS SYS_GPU_SUBMIT
LEA r11 r11 -18
LEA r10 r10 -1
CMP r10 r0
BRS.GE .draw
LEA r1 r0 20
SYS SYS_GPU_SUBMIT
SYS SYS_GPU_FENCE
HLT

; Index 0 selects the original page. Indices 1 through 16 select
; upper pages 0x10 through 0x1F.
.select_page
MOV r7 r10
CMP r7 r0
BRS.EQ .apply
LEA r7 r7 15
.apply
STW r8 r7 96
RET
