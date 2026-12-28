; ShamaFS v1. Executed by shama_cpu as part of the immutable flash kernel.
; CALLS .fs_entry takes the syscall in r15, arguments in r1..r3. RET gives
; the value in r1 and size/status in r2. CALLS .fs_cleanup closes r1's handles.
; The outer syscall frame saves the foreground registers.
;
; r14 anchors the workspace. r13 is the flash byte base. r12 names the
; current on-media entry. r10/r11 are preserved by leaf utility routines.
; All temporary state is in CPU registers or the kernel's reserved RAM.
define FS_BASE 0x2700
define FS_MEDIA 0x01000000
define FS_TABLE 0x01000200
define FS_MOUNTED 0
define FS_OWNER -1536
define FS_USED -1532
define FS_PROTECTED -1528
define FS_PENDING 4
define FS_BOOT_HANDLE 8
define FS_QUERY_PARENT 12
define FS_A1 16
define FS_A2 20
define FS_A3 24
define FS_NEW_SIZE 28
define FS_RESULT 32
define FS_SOURCE 36
define FS_KEEP 40
define FS_POST 64
define FS_HANDLES 128
define FS_BITMAP 256
define FS_QUERY 384
define FS_NEXT 448
define FS_ENTRIES 512
define FS_BUCKETS 768
; Mount validates parent paths before accepting queries, so the two
; 64-byte work areas can share one address. Keep all 64 entries and links.
define FS_PARENT 384
define FS_BUCKET_MASK 127
define FS_SCRATCH_BYTES 896
define FS_BLOCK_COUNT 800
define FS_FLASH_BYTES 204800
define FS_THRESHOLD 194560
define FS_RAM_END 98304
define FS_JRN1 0x314e524a
define FS_JRN2 0x324e524a
define FS_JRN3 0x334e524a
define FS_FINAL 0x054
define FS_PAIR_START 56
define FS_PAIR_GEN 60
define FS_ENTRY_SEED 0x53464a31
define FS_RECORD_SEED 0x53464a32

.fs_entry
LDIS r14 FS_BASE
LDI r13 FS_MEDIA
LDIS r4 SYS_BOOT_MOUNT
CMP r15 r4
BRS.EQ .fs_mount
LDW r4 r14 FS_MOUNTED
CMP r4 r0
BRS.EQ .fs_bad_media
STW r14 r1 FS_A1
STW r14 r2 FS_A2
STW r14 r3 FS_A3
LDIS r4 SYS_FLASH_USAGE
CMP r15 r4
BRS.EQ .fs_usage
LDIS r4 SYS_FS_SYNC
CMP r15 r4
BRS.EQ .fs_ok
LDIS r4 SYS_FILE_LIST
CMP r15 r4
BRS.EQ .fs_list
LDIS r4 SYS_MINER_LOG_RESULT
CMP r15 r4
BRS.C .fs_miner
LDIS r4 SYS_FILE_CREATE
CMP r15 r4
BRS.EQ .fs_create
LDIS r4 SYS_FILE_OPEN
CMP r15 r4
BRS.EQ .fs_query_path

; Handles are one-based slot numbers. One independently transferable bit
; per app allows several readers to share a single directory entry.
DEC r1
LDIS r4 64
CMP r1 r4
BRS.C .fs_bad_handle
MOV r11 r1
ADD r4 r11 r11
ADD r4 r4 r14
LDH r5 r4 FS_HANDLES
LDW r6 r14 FS_OWNER
LDIS r7 1
SHL r7 r7 r6
TEST r5 r7
BRS.EQ .fs_bad_handle
LDIS r6 SYS_FILE_CLOSE
CMP r15 r6
BRS.EQ .fs_close
LDIS r6 SYS_FILE_TRANSFER
CMP r15 r6
BRS.EQ .fs_transfer
CALLS .fs_get_entry
CMP r1 r0
BRS.NE .fs_error
CMP r12 r0
BRS.EQ .fs_bad_handle
LDIS r4 SYS_FILE_STAT
CMP r15 r4
BRS.EQ .fs_stat
LDIS r4 SYS_FILE_READ
CMP r15 r4
BRS.EQ .fs_read
LDIS r4 OS_SYS_INDEX
CMP r11 r4
BRS.EQ .fs_immutable
LDW r4 r14 FS_BOOT_HANDLE
DEC r4
CMP r11 r4
BRS.EQ .fs_immutable
LDIS r4 SYS_FILE_WRITE
CMP r15 r4
BRS.EQ .fs_write
LDIS r4 SYS_FILE_TRUNCATE
CMP r15 r4
BRS.EQ .fs_truncate
LDIS r4 SYS_FILE_RENAME
CMP r15 r4
BRS.EQ .fs_rename
LDIS r4 SYS_FILE_DELETE
CMP r15 r4
BRS.NE .fs_bad_handle
JMPS .fs_directory_guard

.fs_close
XOR r5 r5 r7
STH r4 r5 FS_HANDLES
JMPS .fs_ok

.fs_transfer
LDIS r6 16
CMP r2 r6
BRS.C .fs_bad_handle
XOR r5 r5 r7
LDIS r6 1
SHL r6 r6 r2
OR r5 r5 r6
STH r4 r5 FS_HANDLES
JMPS .fs_ok

.fs_cleanup
LDIS r14 FS_BASE
LDIS r2 16
CMP r1 r2
BRS.C .fs_bad_handle
LDIS r2 1
SHL r2 r2 r1
NOT r2 r2
LEA r3 r14 FS_HANDLES
LDIS r4 64
.fs_clean_next
LDH r5 r3 0
AND r6 r5 r2
CMP r6 r5
BRS.EQ .fs_clean_skip
STH r3 r6 0
.fs_clean_skip
ADDIS r3 2
DEC r4
BRS.NE .fs_clean_next
JMPS .fs_ok

.fs_usage
LDW r1 r14 FS_USED
LDIS r2 FS_FLASH_BYTES
RET

.fs_list
LDIS r4 64
CMP r1 r4
BRS.C .fs_ok
MOV r11 r1
MOV r1 r2
LDIS r2 44
CALLS .fs_range
CMP r1 r0
BRS.NE .fs_error
CALLS .fs_get_entry
CMP r1 r0
BRS.NE .fs_error
CMP r12 r0
BRS.EQ .fs_ok
LEA r1 r12 21
LDW r2 r14 FS_A2
LDB r3 r12 20
CALLS .fs_copy
STB r2 r0 0
.fs_stat
LDB r1 r12 20
LDIS r3 8
SHL r1 r1 r3
LDB r2 r12 1
OR r1 r1 r2
LDW r2 r12 8
LDIS r3 16
SHL r2 r2 r3
OR r1 r1 r2
LDW r2 r12 4
RET

.fs_read
LDB r4 r12 1
LDIS r5 7
CMP r4 r5
BRS.EQ .fs_bad_range
LDW r1 r14 FS_A2
LDW r2 r14 FS_A3
CALLS .fs_range
CMP r1 r0
BRS.NE .fs_error
LDW r3 r14 FS_A3
LDW r4 r12 4
CMP r3 r4
BRS.NC .fs_read_count
MOV r3 r4
.fs_read_count
LDW r1 r12 8
LDIS r4 8
SHL r1 r1 r4
ADD r1 r1 r13
LDW r2 r14 FS_A2
.fs_read_copy
MOV r10 r3
CALLS .fs_copy
MOV r1 r10
JMPS .fs_success

.fs_create
LDIS r4 8
CMP r2 r4
BRS.C .fs_bad_range
JMPS .fs_query_path

.fs_rename
LDW r4 r14 FS_PROTECTED
CMP r4 r0
BRS.NE .fs_full_guard
.fs_directory_guard
LDB r4 r12 1
LDIS r5 7
CMP r4 r5
BRS.NE .fs_dir_clear
; A child must match all directory bytes and have a separator immediately
; after the prefix. Shared spelling alone ("a" / "ab") is not a child.
LDB r10 r12 20
LEA r8 r14 FS_ENTRIES
LDIS r9 64
.fs_child_loop
LDW r7 r8 0
CMP r7 r0
BRS.EQ .fs_advance_child
LDB r6 r7 20
CMP r10 r6
BRS.C .fs_advance_child
ADD r6 r7 r10
LDB r6 r6 21
LDIS r5 47
CMP r6 r5
BRS.NE .fs_advance_child
LEA r1 r12 21
LEA r2 r7 21
MOV r3 r10
CALLS .fs_equal
CMP r1 r0
BRS.NE .fs_busy
.fs_advance_child
ADDIS r8 4
DEC r9
BRS.NE .fs_child_loop
.fs_dir_clear
LDIS r4 SYS_FILE_DELETE
CMP r15 r4
BRS.EQ .fs_delete
LDW r1 r14 FS_A2

; OPEN, CREATE and RENAME normalize the optional leading slash before
; validating the whole path. No look-ahead beyond the legal RAM span.
.fs_query_path
MOV r10 r1
LDIS r2 44
CALLS .fs_range
CMP r1 r0
BRS.NE .fs_error
LDB r4 r10 0
LDIS r5 47
CMP r4 r5
BRS.NE .fs_copy_name
INC r10
.fs_copy_name
LEA r2 r14 FS_QUERY
LDIS r3 44
CALLS .fs_zero
LEA r2 r14 FS_QUERY
LDIS r3 0
LDIS r4 43
.fs_query_next
LDB r5 r10 0
CMP r5 r0
BRS.EQ .fs_query_ready
STB r2 r5 1
INC r10
INC r2
INC r3
CMP r3 r4
BRS.NC .fs_query_next
; With an initial slash the terminator of a 43-byte name may be the
; only byte outside the original 44-byte range. Test only when needed.
MOV r1 r10
LDIS r2 1
CALLS .fs_range
CMP r1 r0
BRS.NE .fs_error
LDB r5 r10 0
CMP r5 r0
BRS.NE .fs_bad_path
LDIS r3 43
.fs_query_ready
STB r14 r3 FS_QUERY
LEA r1 r14 FS_QUERY
CALLS .fs_check_path
CMP r1 r0
BRS.NEG .fs_error
STW r14 r1 FS_QUERY_PARENT
LEA r1 r14 FS_QUERY
LDB r2 r1 0
INC r1
CALLS .fs_find
CMP r1 r0
BRS.EQ .fs_not_found
LDIS r3 SYS_FILE_OPEN
CMP r15 r3
BRS.EQ .fs_grant
LDIS r3 SYS_FILE_RENAME
CMP r15 r3
BRS.NE .fs_exists
DEC r1
CMP r1 r11
BRS.EQ .fs_ok
JMPS .fs_exists
.fs_not_found
LDW r2 r14 FS_QUERY_PARENT
CMP r2 r0
BRS.EQ .fs_parent_ready
LEA r1 r14 FS_QUERY
INC r1
CALLS .fs_find
CMP r1 r0
BRS.EQ .fs_bad_path
LDB r3 r2 1
LDIS r4 7
CMP r3 r4
BRS.NE .fs_bad_path
; An empty directory cannot become its own parent either.
LDIS r3 SYS_FILE_RENAME
CMP r15 r3
BRS.NE .fs_parent_ready
DEC r1
CMP r1 r11
BRS.EQ .fs_bad_path
.fs_parent_ready
LDIS r3 SYS_FILE_OPEN
CMP r15 r3
BRS.EQ .fs_bad_handle
LDIS r3 SYS_FILE_RENAME
CMP r15 r3
BRS.EQ .fs_rename_commit
; Exclusive CREATE allocates the first free slot even after a deletion.
LEA r1 r14 FS_ENTRIES
LDIS r11 0
LDIS r3 64
.fs_free_slot
LDW r2 r1 0
CMP r2 r0
BRS.EQ .fs_create_slot
ADDIS r1 4
INC r11
CMP r11 r3
BRS.NC .fs_free_slot
JMPS .fs_no_space
.fs_create_slot
LDW r1 r14 FS_PROTECTED
CMP r1 r0
BRS.NE .fs_full_guard
CALLS .fs_address
LEA r2 r14 FS_POST
LDIS r3 20
CALLS .fs_zero
LEA r2 r14 FS_POST
LDIS r1 1
STB r2 r1 0
STW r2 r1 16
LDW r1 r14 FS_A2
STB r2 r1 1
JMPS .fs_name_commit

.fs_rename_commit
CALLS .fs_unlink
CMP r1 r0
BRS.NE .fs_error
MOV r1 r12
LEA r2 r14 FS_POST
LDIS r3 20
CALLS .fs_copy
LEA r2 r14 FS_POST
LDW r1 r2 16
INC r1
STW r2 r1 16
.fs_name_commit
LEA r1 r14 FS_QUERY
LEA r2 r14 FS_POST
ADDIS r2 20
LDIS r3 44
CALLS .fs_copy
CALLS .fs_commit
CALLS .fs_insert
LDIS r1 SYS_FILE_RENAME
CMP r15 r1
BRS.EQ .fs_ok
LEA r1 r11 1
.fs_grant
LEA r4 r1 -1
ADD r4 r4 r4
ADD r4 r4 r14
LDH r5 r4 FS_HANDLES
LDW r6 r14 FS_OWNER
LDIS r7 1
SHL r7 r7 r6
OR r5 r5 r7
STH r4 r5 FS_HANDLES
JMPS .fs_success

.fs_delete
CALLS .fs_unlink
CMP r1 r0
BRS.NE .fs_error
ADD r4 r11 r11
ADD r4 r4 r14
STH r4 r0 FS_HANDLES
LEA r2 r14 FS_POST
LDIS r3 64
CALLS .fs_zero
STW r14 r0 FS_RESULT
JMPS .fs_replace_commit

; WRITE, TRUNCATE and the 256-byte state save reserve the complete new
; extent before changing the old one. An empty truncate can always reclaim.
define FS_OLD_START 44
define FS_OLD_COUNT 48
define FS_NEXT_USED 52
.fs_write
LDB r4 r12 1
LDIS r5 7
CMP r4 r5
BRS.EQ .fs_bad_range
LDW r1 r14 FS_A2
LDW r2 r14 FS_A3
CALLS .fs_range
CMP r1 r0
BRS.NE .fs_error
LDW r4 r14 FS_A2
LDW r5 r14 FS_A3
STW r14 r4 FS_SOURCE
STW r14 r5 FS_KEEP
STW r14 r5 FS_RESULT
MOV r10 r5
JMPS .fs_replace

.fs_truncate
LDB r4 r12 1
LDIS r5 7
CMP r4 r5
BRS.EQ .fs_bad_range
LDW r10 r14 FS_A2
LDIS r4 FS_FLASH_BYTES
CMP r4 r10
BRS.NC .fs_bad_range
LDW r1 r12 8
LDIS r4 8
SHL r1 r1 r4
ADD r1 r1 r13
STW r14 r1 FS_SOURCE
LDW r5 r12 4
CMP r10 r5
BRS.C .fs_keep_prefix
MOV r5 r10
.fs_keep_prefix
STW r14 r5 FS_KEEP
STW r14 r0 FS_RESULT

.fs_replace
STW r14 r10 FS_NEW_SIZE
MOV r1 r12
LEA r2 r14 FS_POST
LDIS r3 64
CALLS .fs_copy
LEA r9 r14 FS_POST
LDW r4 r9 16
INC r4
STW r9 r4 16
STW r9 r10 4
STW r9 r0 8
STW r9 r0 12
CMP r10 r0
BRS.NE .fs_reserve
LDIS r4 SYS_FILE_TRUNCATE
CMP r15 r4
BRS.EQ .fs_replace_commit
.fs_reserve
LDW r4 r14 FS_PROTECTED
CMP r4 r0
BRS.NE .fs_full_guard
CMP r10 r0
BRS.EQ .fs_replace_commit
LEA r1 r10 255
ANDIS r1 -256
LDW r2 r14 FS_USED
ADD r2 r2 r1
LDIS r4 FS_THRESHOLD
CMP r4 r2
BRS.NC .fs_full_guard
LDIS r4 8
SHR r1 r1 r4
STW r9 r1 12
CALLS .fs_first_fit
CMP r1 r0
BRS.NEG .fs_error
STW r9 r1 8
LDW r2 r9 12
LDIS r3 1
CALLS .fs_mark
CMP r1 r0
BRS.NE .fs_error
LDW r2 r9 8
LDIS r4 8
SHL r2 r2 r4
ADD r2 r2 r13
LDW r1 r14 FS_SOURCE
LDW r3 r14 FS_KEEP
CALLS .fs_copy
LDW r3 r14 FS_KEEP
SUB r3 r10 r3
CALLS .fs_zero

.fs_replace_commit
LDW r4 r12 8
STW r14 r4 FS_OLD_START
LDW r4 r12 12
STW r14 r4 FS_OLD_COUNT
LEA r5 r14 FS_POST
LDW r6 r5 12
SUB r6 r6 r4
LDIS r5 8
SHL r6 r6 r5
LDW r5 r14 FS_USED
ADD r6 r6 r5
STW r14 r6 FS_NEXT_USED
CALLS .fs_commit
LDW r1 r14 FS_OLD_START
LDW r2 r14 FS_OLD_COUNT
MOV r3 r0
CALLS .fs_mark
LDW r1 r14 FS_NEXT_USED
CALLS .fs_usage_commit
LDW r1 r14 FS_RESULT
JMPS .fs_success

; Journal words 68..136 are ignored until the single final marker store.
; The PENDING slot is reconstructed on recovery only, never needed here.
.fs_commit
STW r13 r11 68
LEA r1 r14 FS_POST
LEA r2 r13 72
LDIS r3 64
CALLS .fs_copy
LDI r1 FS_ENTRY_SEED
LEA r2 r13 68
LDIS r3 17
CALLS .fs_checksum
STW r13 r1 136
LDIS r4 FS_FINAL
CMP r15 r4
BRS.EQ .fs_pair_commit
LDI r4 FS_JRN1
STW r13 r4 64
.fs_apply_entry
LEA r1 r13 72
MOV r2 r12
LDIS r3 64
CALLS .fs_copy
STW r13 r0 64
RET

; JRN3 publishes a copy-on-write state and its 128-byte history prefix
; with one marker. The descriptor and checksums occupy reserved space.
; Retrying after any acknowledged word replays the same generation.
.fs_pair_commit
LDIS r4 OS_HISTORY_INDEX
STW r13 r4 140
LDW r4 r14 FS_PAIR_START
STW r13 r4 144
LDW r4 r14 FS_PAIR_GEN
STW r13 r4 148
CALLS .fs_pair_sum
STW r13 r1 152
LDI r4 FS_JRN3
STW r13 r4 64
.fs_apply_pair
LDW r2 r13 144
LDIS r4 8
SHL r2 r2 r4
ADD r2 r2 r13
LDW r1 r13 80
SHL r1 r1 r4
ADD r1 r1 r13
LDB r3 r1 8
LDIS r4 7
SHL r3 r3 r4
ADD r2 r2 r3
LDIS r3 128
CALLS .fs_copy
LDW r4 r13 148
INC r4
LDI r5 FS_TABLE
LDIS r6 OS_HISTORY_INDEX
LDIS r3 6
SHL r6 r6 r3
ADD r5 r5 r6
STW r5 r4 16
JMPS .fs_apply_entry

.fs_pair_sum
LDW r1 r13 136
LEA r2 r13 140
LDIS r3 3
CALLS .fs_checksum
LDW r2 r13 80
LDIS r3 8
SHL r2 r2 r3
ADD r2 r2 r13
LDIS r3 64
JMPS .fs_checksum

; The normal mount pass has already checked the post-image's complete
; directory and bitmap. Validate both identities before any replay write.
.fs_pair_validate
LEA r12 r13 72
CALLS .fs_state_identity
CMP r1 r0
BRS.NE .fs_error
LDW r4 r13 140
LDIS r5 OS_HISTORY_INDEX
CMP r4 r5
BRS.NE .fs_bad_media
CALLS .fs_history_file
CMP r1 r0
BRS.NE .fs_error
LDW r4 r12 8
LDW r5 r13 144
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r12 16
LDW r5 r13 148
SUB r4 r4 r5
LDIS r5 2
CMP r4 r5
BRS.C .fs_bad_media
CALLS .fs_pair_sum
LDW r4 r13 152
CMP r1 r4
BRS.NE .fs_bad_media
LDIS r11 OS_STATE_INDEX
LDW r12 r14 FS_PENDING
CALLS .fs_apply_pair
JMPS .fs_ok

; Miner persistence. Slot indices are generated from the installed image.
; Verify both the slot and the canonical identity before touching file data.
.fs_miner
LDIS r4 FS_FINAL
CMP r15 r4
BRS.NE .fs_public_miner
LDIS r4 256
CMP r2 r4
BRS.NE .fs_bad_range
CALLS .fs_history_file
CMP r1 r0
BRS.NE .fs_error
LDW r4 r12 8
STW r14 r4 FS_PAIR_START
LDW r4 r12 16
STW r14 r4 FS_PAIR_GEN
JMPS .fs_miner_state
.fs_public_miner
LDIS r4 SYS_MINER_LOAD_STATE
CMP r4 r15
BRS.NC .fs_bad_handle
MOV r4 r15
ANDIS r4 1
BRS.NE .fs_miner_state
CALLS .fs_history_file
CMP r1 r0
BRS.NE .fs_error
LDIS r4 SYS_MINER_LOAD_HISTORY
CMP r15 r4
BRS.NE .fs_log_result
LDW r4 r14 FS_A1
LDIS r5 256
CMP r4 r5
BRS.C .fs_bad_range
LDW r1 r14 FS_A2
LDW r2 r14 FS_A3
LDIS r5 128
CMP r5 r2
BRS.NC .fs_bad_range
CALLS .fs_range
CMP r1 r0
BRS.NE .fs_error
LDW r1 r12 8
LDIS r4 8
SHL r1 r1 r4
ADD r1 r1 r13
LDW r3 r14 FS_A1
LDIS r4 7
SHL r3 r3 r4
ADD r1 r1 r3
LDW r2 r14 FS_A2
LDW r3 r14 FS_A3
JMPS .fs_read_copy

.fs_miner_state
LDIS r11 OS_STATE_INDEX
CALLS .fs_get_entry
CMP r1 r0
BRS.NE .fs_error
CALLS .fs_state_identity
CMP r1 r0
BRS.NE .fs_error
JMPS .fs_state_args
.fs_state_identity
CMP r12 r0
BRS.EQ .fs_bad_media
LDB r4 r12 0
DEC r4
BRS.NE .fs_bad_media
LDB r4 r12 1
LDIS r5 6
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r12 4
LDIS r5 256
CMP r4 r5
BRS.NE .fs_bad_media
LDB r3 r12 20
LDIS r4 15
CMP r3 r4
BRS.NE .fs_bad_media
LEA r1 r12 21
LDIS r2 FS_STATE_NAME
CALLS .fs_equal
CMP r1 r0
BRS.EQ .fs_bad_media
JMPS .fs_ok
.fs_state_args
LDW r1 r14 FS_A1
LDW r2 r14 FS_A2
LDIS r5 256
CMP r5 r2
BRS.NC .fs_bad_range
CALLS .fs_range
CMP r1 r0
BRS.NE .fs_error
LDIS r4 SYS_MINER_LOAD_STATE
CMP r15 r4
BRS.NE .fs_state_save
LDW r1 r12 8
LDIS r4 8
SHL r1 r1 r4
ADD r1 r1 r13
LDW r2 r14 FS_A1
LDW r3 r14 FS_A2
JMPS .fs_read_copy
.fs_state_save
LDW r4 r14 FS_A1
LDW r5 r14 FS_A2
STW r14 r4 FS_SOURCE
STW r14 r5 FS_KEEP
STW r14 r5 FS_RESULT
LDIS r10 256
JMPS .fs_replace

.fs_history_file
LDIS r11 OS_HISTORY_INDEX
CALLS .fs_get_entry
CMP r1 r0
BRS.NE .fs_error
CMP r12 r0
BRS.EQ .fs_bad_media
LDB r4 r12 1
LDIS r5 5
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r12 4
LDIS r5 32768
CMP r4 r5
BRS.NE .fs_bad_media
LDB r3 r12 20
LDIS r4 17
CMP r3 r4
BRS.NE .fs_bad_media
LEA r1 r12 21
LDIS r2 FS_HISTORY_NAME
CALLS .fs_equal
CMP r1 r0
BRS.EQ .fs_bad_media
JMPS .fs_ok

.fs_log_result
LDW r3 r14 FS_A3
LDIS r4 256
CMP r3 r4
BRS.C .fs_bad_range
LDW r1 r14 FS_A1
LDW r2 r14 FS_A2
LDIS r5 128
CMP r5 r2
BRS.NC .fs_bad_range
CALLS .fs_range
CMP r1 r0
BRS.NE .fs_error
LDW r4 r14 FS_PROTECTED
CMP r4 r0
BRS.NE .fs_full_guard
LDW r1 r14 FS_A1
LEA r2 r13 88
LDW r3 r14 FS_A2
CALLS .fs_copy
LDW r3 r14 FS_A2
LDIS r5 128
SUB r3 r5 r3
CALLS .fs_zero
STW r13 r11 68
LDW r4 r14 FS_A3
STW r13 r4 72
LDW r4 r12 8
STW r13 r4 76
LDW r4 r12 16
STW r13 r4 80
CALLS .fs_record_checksum
STW r13 r1 84
LDI r4 FS_JRN2
STW r13 r4 64
CALLS .fs_apply_record
LDW r1 r14 FS_A2
JMPS .fs_success

.fs_record_checksum
LDI r1 FS_RECORD_SEED
LEA r2 r13 68
LDIS r3 4
CALLS .fs_checksum
LEA r2 r13 88
LDIS r3 32
JMPS .fs_checksum

.fs_apply_record
LDW r2 r13 76
LDIS r4 8
SHL r2 r2 r4
ADD r2 r2 r13
LDW r3 r13 72
LDIS r4 7
SHL r3 r3 r4
ADD r2 r2 r3
LEA r1 r13 88
LDIS r3 128
CALLS .fs_copy
LDW r4 r13 80
INC r4
STW r12 r4 16
STW r13 r0 64
RET

; Mount first validates the entire effective directory and ownership map in
; RAM. A committed JRN1 entry is read in place of its target until validation
; succeeds. No media write, including a bitmap write, precedes validation.
.fs_mount
MOV r2 r14
LDIS r3 FS_SCRATCH_BYTES
CALLS .fs_zero
STW r14 r0 FS_USED
STW r14 r0 FS_PROTECTED
LDIS r1 FS_SUPER
MOV r2 r13
LDIS r3 8
.fs_super_loop
LDW r4 r1 0
LDW r5 r2 0
CMP r4 r5
BRS.NE .fs_bad_media
ADDIS r1 4
ADDIS r2 4
DEC r3
BRS.NE .fs_super_loop
LDW r4 r13 64
CMP r4 r0
BRS.EQ .fs_rebuild
LDW r11 r13 68
LDIS r5 64
CMP r11 r5
BRS.C .fs_bad_media
LDI r5 FS_JRN2
CMP r4 r5
BRS.EQ .fs_hj_check
LDI r5 FS_JRN1
CMP r4 r5
BRS.EQ .fs_entry_check
LDI r5 FS_JRN3
CMP r4 r5
BRS.NE .fs_bad_media
LDIS r5 OS_STATE_INDEX
CMP r11 r5
BRS.NE .fs_bad_media
.fs_entry_check
LDIS r5 OS_SYS_INDEX
CMP r11 r5
BRS.EQ .fs_bad_media
LDI r1 FS_ENTRY_SEED
LEA r2 r13 68
LDIS r3 17
CALLS .fs_checksum
LDW r4 r13 136
CMP r4 r1
BRS.NE .fs_bad_media
CALLS .fs_address
STW r14 r12 FS_PENDING
JMPS .fs_rebuild

.fs_hj_check
LDIS r4 OS_HISTORY_INDEX
CMP r11 r4
BRS.NE .fs_bad_media
LDW r4 r13 72
LDIS r5 256
CMP r4 r5
BRS.C .fs_bad_media
CALLS .fs_record_checksum
LDW r4 r13 84
CMP r4 r1
BRS.NE .fs_bad_media

.fs_rebuild
; Blocks 0..17 are always owned. The 800-bit map is exactly 25 words.
LDIS r4 0x3ffff
STW r14 r4 FS_BITMAP
LDIS r10 18
MOV r11 r0
.fs_load_slot
CALLS .fs_address
LDW r4 r14 FS_PENDING
CMP r4 r12
BRS.NE .fs_check_slot
LEA r12 r13 72
.fs_check_slot
CALLS .fs_validate_entry
CMP r1 r0
BRS.NE .fs_error
LDB r4 r12 0
CMP r4 r0
BRS.EQ .fs_next_slot
LEA r1 r12 20
CALLS .fs_check_path
CMP r1 r0
BRS.NEG .fs_error
ADD r3 r14 r11
STB r3 r1 FS_PARENT
LEA r1 r12 21
LDB r2 r12 20
CALLS .fs_find
CMP r1 r0
BRS.NE .fs_exists
CALLS .fs_insert
LDW r1 r12 8
LDW r2 r12 12
ADD r10 r10 r2
LDIS r3 1
CALLS .fs_mark
CMP r1 r0
BRS.NE .fs_error
.fs_next_slot
INC r11
LDIS r4 64
CMP r11 r4
BRS.NC .fs_load_slot

; Parents may occur later than their children. The second pass needs just
; the recorded slash index of each path and the RAM bucket heads.
MOV r11 r0
.fs_next_parent
ADD r4 r14 r11
LDB r2 r4 FS_PARENT
CMP r2 r0
BRS.EQ .fs_parent_ok
LDIS r4 2
SHL r4 r11 r4
ADD r4 r4 r14
LDW r1 r4 FS_ENTRIES
ADDIS r1 21
CALLS .fs_find
CMP r1 r0
BRS.EQ .fs_bad_path
LDB r3 r2 1
LDIS r4 7
CMP r3 r4
BRS.NE .fs_bad_path
.fs_parent_ok
INC r11
LDIS r4 64
CMP r11 r4
BRS.NC .fs_next_parent

; Both loader records must be present at the installed offsets. No valid
; application transaction can have the kernel or bundle as a redo target.
LDIS r1 FS_BUNDLE_NAME
LDIS r2 11
CALLS .fs_find
CMP r1 r0
BRS.EQ .fs_bad_media
STW r14 r1 FS_BOOT_HANDLE
LEA r4 r13 72
CMP r4 r2
BRS.EQ .fs_bad_media
LDB r4 r2 1
LDIS r5 4
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r2 8
LDIS r5 18
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r2 4
LDIS r5 OS_BUNDLE_BYTES
CMP r4 r5
BRS.NE .fs_bad_media
LDIS r1 FS_SYSTEM_NAME
LDIS r2 6
CALLS .fs_find
DEC r1
LDIS r5 OS_SYS_INDEX
CMP r1 r5
BRS.NE .fs_bad_media
LDB r4 r2 1
LDIS r5 4
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r2 8
LDIS r5 OS_SYS_BLOCK
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r2 12
LDIS r5 OS_SYS_BLOCKS
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r2 4
LDIS r5 OS_SYS_BYTES
CMP r4 r5
BRS.NE .fs_bad_media

LDW r4 r13 64
CMP r4 r0
BRS.EQ .fs_mounted
LDW r12 r14 FS_PENDING
CMP r12 r0
BRS.EQ .fs_history_replay
LDI r5 FS_JRN3
CMP r4 r5
BRS.NE .fs_single_replay
CALLS .fs_pair_validate
CMP r2 r0
BRS.NEG .fs_error
JMPS .fs_redone
.fs_single_replay
LDW r11 r13 68
CALLS .fs_apply_entry
.fs_redone
; A live redone entry was provisionally referenced at journal offset 72.
; Its index chain uses slots, so only the pointer to that slot changes.
LDB r4 r12 0
CMP r4 r0
BRS.EQ .fs_mounted
LDIS r4 2
SHL r4 r11 r4
ADD r4 r4 r14
STW r4 r12 FS_ENTRIES
JMPS .fs_mounted

.fs_history_replay
CALLS .fs_history_file
CMP r1 r0
BRS.NE .fs_error
LDW r4 r12 8
LDW r5 r13 76
CMP r4 r5
BRS.NE .fs_bad_media
LDW r4 r12 16
LDW r5 r13 80
SUB r4 r4 r5
LDIS r5 2
CMP r4 r5
BRS.C .fs_bad_media
CALLS .fs_apply_record

.fs_mounted
LDIS r1 8
SHL r1 r10 r1
CALLS .fs_usage_commit
LDIS r4 1
STW r14 r4 FS_MOUNTED
LDW r1 r14 FS_USED
JMPS .fs_success

; Publish the allocation and guard at the end of a serialized operation.
; Bitmap data is derived from committed entries on every boot.
.fs_usage_commit
STW r14 r1 FS_USED
LDIS r2 FS_THRESHOLD
CMP r1 r2
LDIS r3 0
BRS.NC .fs_not_protected
LDIS r3 1
.fs_not_protected
STW r14 r3 FS_PROTECTED
LEA r1 r14 FS_BITMAP
LEA r2 r13 256
LDIS r3 100
JMPS .fs_copy

; Return the first contiguous run of r1 free blocks. Skip fully allocated
; words, which predominate at boot and after long sequential saves.
.fs_first_fit
MOV r2 r0
MOV r3 r0
LEA r4 r14 FS_BITMAP
LDIS r8 -1
.fs_alloc_word
LDIS r6 FS_BLOCK_COUNT
CMP r2 r6
BRS.C .fs_no_space
LDW r5 r4 0
ADDIS r4 4
CMP r5 r8
BRS.NE .fs_scan_word
ADDIS r2 32
MOV r3 r0
JMPS .fs_alloc_word
.fs_scan_word
LDIS r6 32
LDIS r7 1
.fs_alloc_bit
TEST r5 r7
BRS.NE .fs_not_free
INC r3
CMP r3 r1
BRS.EQ .fs_found
JMPS .fs_scan_more
.fs_not_free
MOV r3 r0
.fs_scan_more
INC r2
ADD r7 r7 r7
DEC r6
BRS.NE .fs_alloc_bit
JMPS .fs_alloc_word
.fs_found
SUB r1 r2 r1
INC r1
RET

; Mark a validated run in the allocation map, one word at a time.
; r1 first block, r2 number, r3 set/clear. Preserve r9 and above.
.fs_mark
CMP r2 r0
BRS.EQ .fs_ok
.fs_mark_word
LDIS r4 5
SHR r4 r1 r4
LDIS r5 2
SHL r4 r4 r5
ADD r4 r4 r14
MOV r5 r1
ANDIS r5 31
LDIS r6 32
SUB r6 r6 r5
CMP r2 r6
BRS.C .fs_mark_shape
MOV r6 r2
.fs_mark_shape
ADD r1 r1 r6
SUB r2 r2 r6
LDIS r8 32
SUB r8 r8 r6
LDIS r7 -1
SHR r7 r7 r8
SHL r7 r7 r5
LDW r8 r4 FS_BITMAP
CMP r3 r0
BRS.EQ .fs_clear_mask
TEST r7 r8
BRS.NE .fs_bad_media
OR r8 r8 r7
JMPS .fs_mark_store
.fs_clear_mask
NOT r7 r7
AND r8 r8 r7
.fs_mark_store
STW r4 r8 FS_BITMAP
CMP r2 r0
BRS.NE .fs_mark_word
JMPS .fs_ok

; r11 zero-based slot to r12 flash pointer.
.fs_address
LDIS r4 6
SHL r12 r11 r4
LDI r4 FS_TABLE
ADD r12 r12 r4
RET

.fs_get_entry
CALLS .fs_address
LDB r4 r12 0
CMP r4 r0
BRS.NE .fs_validate_entry
MOV r12 r0
JMPS .fs_ok

; Range-check the original 32-bit media values before using a shift for
; the rounded block count or dereferencing a file data address.
.fs_validate_entry
LDB r1 r12 0
CMP r1 r0
BRS.EQ .fs_ok
DEC r1
BRS.NE .fs_bad_media
LDB r1 r12 20
DEC r1
LDIS r2 43
CMP r1 r2
BRS.C .fs_bad_media
LDB r1 r12 1
LDIS r2 7
CMP r2 r1
BRS.NC .fs_bad_media
LDW r3 r12 4
BRS.NE .fs_size_check
CMP r3 r0
BRS.NE .fs_bad_media
.fs_size_check
LDIS r4 FS_FLASH_BYTES
CMP r4 r3
BRS.NC .fs_bad_media
ADDIS r3 255
LDIS r4 8
SHR r3 r3 r4
LDW r2 r12 12
CMP r2 r3
BRS.NE .fs_bad_media
LDW r1 r12 8
CMP r2 r0
BRS.EQ .fs_empty_extent
LDIS r4 18
CMP r1 r4
BRS.NC .fs_bad_media
LDIS r4 FS_BLOCK_COUNT
CMP r1 r4
BRS.C .fs_bad_media
SUB r4 r4 r1
CMP r4 r2
BRS.NC .fs_bad_media
JMPS .fs_ok
.fs_empty_extent
CMP r1 r0
BRS.NE .fs_bad_media
JMPS .fs_ok

; Per-name lookup uses 128 bucket heads and 64 slot links in RAM. The
; first byte and path length choose a bucket. Compare every byte on a hit.
; r1 bytes, r2 length -> r1 handle (0 missing), r2 address. Preserve r10+.
.fs_find
LDB r3 r1 0
XOR r3 r3 r2
ANDIS r3 FS_BUCKET_MASK
ADD r3 r3 r14
LDB r3 r3 FS_BUCKETS
.fs_find_next
CMP r3 r0
BRS.EQ .fs_ok
LEA r4 r3 -1
ADD r4 r4 r4
ADD r4 r4 r4
ADD r4 r4 r14
LDW r4 r4 FS_ENTRIES
LDB r5 r4 20
CMP r2 r5
BRS.NE .fs_find_link
MOV r5 r1
LEA r6 r4 21
MOV r7 r2
.fs_find_byte
LDB r8 r5 0
LDB r9 r6 0
CMP r8 r9
BRS.NE .fs_find_link
INC r5
INC r6
DEC r7
BRS.NE .fs_find_byte
MOV r1 r3
MOV r2 r4
RET
.fs_find_link
ADD r3 r3 r14
LDB r3 r3 447
JMPS .fs_find_next

.fs_bucket
LDB r1 r12 20
LDB r2 r12 21
XOR r1 r1 r2
ANDIS r1 FS_BUCKET_MASK
ADD r1 r1 r14
ADDIS r1 FS_BUCKETS
ADD r3 r14 r11
ADDIS r3 FS_NEXT
ADD r4 r11 r11
ADD r4 r4 r4
ADD r4 r14 r4
LEA r5 r11 1
RET
.fs_insert
CALLS .fs_bucket
STW r4 r12 FS_ENTRIES
LDB r6 r1 0
STB r3 r6 0
STB r1 r5 0
RET

.fs_unlink
CALLS .fs_bucket
.fs_unlink_next
LDB r6 r1 0
CMP r6 r5
BRS.EQ .fs_unlink_found
CMP r6 r0
BRS.EQ .fs_bad_media
ADD r1 r14 r6
ADDIS r1 447
JMPS .fs_unlink_next
.fs_unlink_found
LDB r6 r3 0
STB r1 r6 0
STB r3 r0 0
STW r4 r0 FS_ENTRIES
JMPS .fs_ok

; r1 points to a length-prefixed name. Require nonempty components,
; reject "." and ".." and validate UTF-8, including the scalar limits.
; Return the byte length of the immediate parent or -6.
.fs_check_path
LDB r2 r1 0
CMP r2 r0
BRS.EQ .fs_bad_path
MOV r3 r0
MOV r4 r0
MOV r5 r0
MOV r8 r0
.fs_path_next
LDB r6 r1 1
CMP r8 r0
BRS.NE .fs_utf8_continuation
LDIS r7 32
CMP r6 r7
BRS.NC .fs_bad_path
LDIS r7 92
CMP r6 r7
BRS.EQ .fs_bad_path
LDIS r7 47
CMP r6 r7
BRS.EQ .fs_slash
LDIS r7 46
CMP r6 r7
BRS.EQ .fs_dot
LDIS r4 3
LDIS r7 128
CMP r6 r7
BRS.NC .fs_next_char
LDIS r7 194
CMP r6 r7
BRS.NC .fs_bad_path
LDIS r7 245
CMP r6 r7
BRS.C .fs_bad_path
MOV r9 r6
LDIS r8 1
LDIS r7 224
CMP r6 r7
BRS.NC .fs_next_char
INC r8
LDIS r7 240
CMP r6 r7
BRS.NC .fs_next_char
INC r8
JMPS .fs_next_char
.fs_utf8_continuation
LDIS r7 128
CMP r6 r7
BRS.NC .fs_bad_path
LDIS r7 192
CMP r6 r7
BRS.C .fs_bad_path
LDIS r7 224
CMP r9 r7
BRS.NE .fs_no_overlong_3
LDIS r7 160
CMP r6 r7
BRS.NC .fs_bad_path
.fs_no_overlong_3
LDIS r7 237
CMP r9 r7
BRS.NE .fs_no_surrogate
LDIS r7 160
CMP r6 r7
BRS.C .fs_bad_path
.fs_no_surrogate
LDIS r7 240
CMP r9 r7
BRS.NE .fs_no_overlong_4
LDIS r7 144
CMP r6 r7
BRS.NC .fs_bad_path
.fs_no_overlong_4
LDIS r7 244
CMP r9 r7
BRS.NE .fs_unicode_ok
LDIS r7 144
CMP r6 r7
BRS.C .fs_bad_path
.fs_unicode_ok
DEC r8
MOV r9 r0
JMPS .fs_next_char
.fs_slash
LDIS r7 3
CMP r4 r7
BRS.NC .fs_bad_path
MOV r5 r3
MOV r4 r0
JMPS .fs_next_char
.fs_dot
INC r4
.fs_next_char
INC r1
INC r3
CMP r3 r2
BRS.NC .fs_path_next
CMP r8 r0
BRS.NE .fs_bad_path
LDIS r7 3
CMP r4 r7
BRS.NC .fs_bad_path
MOV r1 r5
RET

; The user's buffers may address cache and application RAM, but not
; supervisor scratch, saved register frames, device space or mapped flash.
.fs_range
LDIS r3 FS_RAM_END
CMP r3 r1
BRS.NC .fs_bad_range
SUB r3 r3 r1
CMP r3 r2
BRS.NC .fs_bad_range
CMP r2 r0
BRS.EQ .fs_ok
LDIS r3 0x3000
CMP r1 r3
BRS.C .fs_ok
ADD r2 r1 r2
LDIS r3 0x2000
CMP r3 r2
BRS.C .fs_ok
LDIS r3 0x2400
CMP r1 r3
BRS.NC .fs_bad_range
LDIS r3 0x2700
CMP r3 r2
BRS.NC .fs_bad_range
JMPS .fs_ok

; Utility routines touch only r1..r6. Copy returns r2 immediately after
; the destination so callers can append a terminator or zero-fill a tail.
.fs_copy
CMP r3 r0
BRS.EQ .fs_copy_ret
OR r4 r1 r2
ANDIS r4 3
BRS.NE .fs_copy_byte
LDIS r5 4
.fs_copy_word
CMP r3 r5
BRS.NC .fs_copy_tail
LDW r4 r1 0
STW r2 r4 0
ADDIS r1 4
ADDIS r2 4
SUBIS r3 4
JMPS .fs_copy_word
.fs_copy_tail
CMP r3 r0
BRS.EQ .fs_copy_ret
.fs_copy_byte
LDB r4 r1 0
STB r2 r4 0
INC r1
INC r2
DEC r3
BRS.NE .fs_copy_byte
.fs_copy_ret
RET

.fs_zero
CMP r3 r0
BRS.EQ .fs_zero_ret
MOV r4 r2
ANDIS r4 3
BRS.NE .fs_zero_byte
LDIS r5 4
.fs_zero_word
CMP r3 r5
BRS.NC .fs_zero_tail
STW r2 r0 0
ADDIS r2 4
SUBIS r3 4
JMPS .fs_zero_word
.fs_zero_tail
CMP r3 r0
BRS.EQ .fs_zero_ret
.fs_zero_byte
STB r2 r0 0
INC r2
DEC r3
BRS.NE .fs_zero_byte
.fs_zero_ret
RET

.fs_checksum
LDW r4 r2 0
XOR r1 r1 r4
ADDIS r2 4
DEC r3
BRS.NE .fs_checksum
RET

.fs_equal
LDB r4 r1 0
LDB r5 r2 0
CMP r4 r5
BRS.NE .fs_ok
INC r1
INC r2
DEC r3
BRS.NE .fs_equal
LDIS r1 1
JMPS .fs_success

.fs_bad_handle
LDIS r1 -1
JMPS .fs_error
.fs_bad_range
LDIS r1 -2
JMPS .fs_error
.fs_no_space
LDIS r1 -3
JMPS .fs_error
.fs_exists
LDIS r1 -4
JMPS .fs_error
.fs_bad_media
LDIS r1 -5
JMPS .fs_error
.fs_bad_path
LDIS r1 -6
JMPS .fs_error
.fs_busy
LDIS r1 -7
JMPS .fs_error
.fs_full_guard
LDIS r1 -8
JMPS .fs_error
.fs_immutable
LDIS r1 -9
.fs_error
LDIS r2 -1
RET

.fs_ok
MOV r1 r0
.fs_success
MOV r2 r0
RET
