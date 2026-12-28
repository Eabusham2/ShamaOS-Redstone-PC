"""Word-aligned screen resources for the CPU's flash-resident GUI routines."""
from __future__ import annotations

from struct import pack

from .machine_spec import CACHE_BYTES, FLASH_BYTES, FLASH_WRITE_LIMIT_BYTES, RAM_BYTES, VRAM_BYTES
from .memory_map import VIDEO_RESERVED_BYTES


def _lines(*text: str) -> bytes:
    if any(len(s) > 32 for s in text):
        raise ValueError("a GUI resource exceeds the 32-character staging slot")
    return "".join(s.ljust(32) for s in text).encode("ascii")


def gui_tables() -> dict[str, bytes]:
    """Encode each 32-byte display row as four indices into shared 8-byte runs."""
    from .flash_os import RESIDENT_BYTES
    from .flashfs import DEFAULT_BLOCK_SIZE, ENTRY_SIZE, FileType

    def pair(a, b):
        return f"{a:<8}00000000 {b:<7}00000000"

    groups = {
        "GUI_ALLOC_TITLE": _lines("SYSTEM MONITOR > ALLOCATIONS"),
        "GUI_ALLOC_HELP": _lines("L/R PAGE    A REFRESH    B EXIT"),
        "GUI_ALLOC_ROWS": _lines(
            "RAM AND VIDEO          BYTES HEX", pair("OS", "CODE"), pair("DATA", "R FREE"),
            pair("FAST", "C FREE"), pair("VIDEO", "V FREE"),
            "FLASH ALLOCATION       BYTES HEX", pair("META", "SYSTEM"),
            pair("PROGRAM", "SOURCE"), pair("FILES", "STATE"), pair("F FREE", "TO CAP")),

        "GUI_STATUS": _lines(*(f"{label:<8}00000000/{capacity:08X} B HEX"
                               for label, capacity in (("RAM", RAM_BYTES), ("FAST", CACHE_BYTES),
                                                       ("FLASH", FLASH_BYTES)))),
        "GUI_DESKTOP": _lines("SHAMAOS DESKTOP", "DESKTOP > EDITOR", "DESKTOP > FILE EXPLORER",
                              "DESKTOP > BITCOIN MINER", "DESKTOP > SYSTEM MONITOR",
                              "DESKTOP > TERMINAL", "DESKTOP > CALCULATOR", "DESKTOP > PAINT",
                              "DESKTOP > SETTINGS", "DESKTOP > INSTALLED PROGRAM"),
        "GUI_FOLDER_KEYS": _lines("UP/DOWN SELECT  B PARENT/EXIT", "KEYBOARD N FOLDER  R RENAME"),
        "GUI_FILE_TITLES": _lines("FILE EXPLORER", "DELETE > CANCEL   A SELECT",
                                  "TEXT VIEW  UP/DOWN SCROLL", "RENAME  TYPE NAME ENTER",
                                  "ERROR - A/B BACK; FILE PRESERVED", "NEW FOLDER - TYPE PATH ENTER"),
        "GUI_DELETE": _lines("DELETE > CANCEL   A SELECT", "DELETE > CONFIRM   B CANCEL"),
        "GUI_FILES_HELP": _lines("A OPEN LEFT EDIT RIGHT DELETE", "A OPEN  B BACK  EDITOR  EXIT",
                                 "FILE OPERATION FAILED", "FILE TOO LARGE - NOT MODIFIED"),
        "GUI_EDITOR_TITLES": _lines("EDITOR", "EDITOR > NEW TEXT NAME", "EDITOR > NEW PROGRAM NAME",
                                    "EDITOR > EDIT  A SAVE B MENU", "EDITOR > ACTIONS A SELECT",
                                    "DELETE FILE? A YES  B NO", "EDITOR > RENAME", "EDITOR > SAVE AS",
                                    "ERROR - A/B BACK; FILE PRESERVED"),
        "GUI_EDITOR_MENU": _lines("EDITOR > NEW TEXT", "EDITOR > NEW PROGRAM", "EDITOR > OPEN FILE"),
        "GUI_ACTIONS": _lines("ACTION > SAVE", "ACTION > SAVE AS", "ACTION > RENAME",
                              "ACTION > DELETE", "ACTION > ASSEMBLE", "ACTION > ASSEMBLE AND RUN",
                              "ACTION > NEW TEXT", "ACTION > NEW PROGRAM", "ACTION > EXIT"),
        "GUI_ERRORS": _lines("FILE OPERATION FAILED", "SOURCE OR OUTPUT RANGE INVALID",
                             "INVALID TOKEN OR NUMBER", "DUPLICATE LABEL OR SYMBOL LIMIT",
                             "INVALID OR DUPLICATE DEFINE", "UNKNOWN INSTRUCTION",
                             "BAD OPERANDS OR UNDEFINED NAME", "PROGRAM EXCEEDS EXECUTABLE SPACE",
                             "FILE OPERATION FAILED", "TEXT CAPACITY REACHED",
                             "SAVE A NAMED ASM PROGRAM FIRST", "BIN NAME OR TYPE CONFLICT"),
        "GUI_SETTINGS": _lines("SETTINGS > CURSOR VISIBILITY", "SETTINGS > CURSOR SHAPE",
                               "SETTINGS > SAVE", "SETTINGS > SYSTEM MONITOR", "SETTINGS > EXIT"),
        "GUI_SETTINGS_HELP": _lines("CURSOR OFF CROSS  A TOGGLE", "CURSOR ON CROSS   A TOGGLE",
                                    "CURSOR OFF POINT  A TOGGLE", "CURSOR ON POINT   A TOGGLE",
                                    "SAVE FAILED - SELECT SAVE RETRY"),
        "GUI_CALC": _lines("CALCULATOR > FIRST OPERAND", "CALCULATOR > SECOND OPERAND",
                           "CALCULATOR > RESULT", "CALCULATOR > ERROR"),
        "GUI_CALC_HELP": _lines("SIGNED + - * / % ENTER B CLEAR", "ZERO DIVISOR - BACKSPACE/B CLEAR",
                                "OVERFLOW - BACKSPACE OR B CLEAR"),
        # Entries 0..3 correspond to SYS_UI_MINER_VIEW through SYS_UI_PAINT_VIEW.
        "GUI_MINER_KEYS": _lines("ENTER SAVE  ESC CANCEL  BKSP", "L/R HISTORY    DOWN LIVE"),
        "GUI_SIMPLE": _lines("BITCOIN MINER", "SYSTEM MONITOR", "TERMINAL", "PAINT"),
        "GUI_SIMPLE_HELP": _lines("A START  B STOP  RUNS  EXIT", "L/R PAGE  U/D SCROLL  A SAMPLE",
                                  "TYPE COMMAND  ENTER  EXIT", "DPAD MOVE  A DRAW  B ERASE",
                                  "UNKNOWN COMMAND - LS EDIT MEM"),
        "GUI_DESKTOP_HELP": _lines("A OPEN  EDITOR  FILES  EXIT"),
        "GUI_EDITOR_HELP": _lines("KEYBOARD  SAVE  FILES  EXIT"),
    }
    runs = {}
    tables = {"GUI_HEX": b"0123456789ABCDEF"}
    for name, group in groups.items():
        indices = bytearray()
        for pos in range(0, len(group), 8):
            run = group[pos:pos+8]
            index = runs.setdefault(run, len(runs))
            if index > 255:
                raise ValueError("GUI text exceeds the one-byte run index")
            indices.append(index)
        tables[name] = bytes(indices)
    # The live supervisor subtracts measured usage and sums mounted extents.
    video = VIDEO_RESERVED_BYTES
    metadata = 2 * DEFAULT_BLOCK_SIZE + 64 * ENTRY_SIZE
    tables["GUI_ALLOC_INITIAL"] = pack("<16I", RESIDENT_BYTES, 0, 0, RAM_BYTES,
        0, CACHE_BYTES, video, VRAM_BYTES-video, metadata, 0, 0, 0, 0, 0,
        FLASH_BYTES, FLASH_WRITE_LIMIT_BYTES)
    offsets = {FileType.DATA:48, FileType.TXT:48, FileType.ASM:44, FileType.BIN:40,
               FileType.SYS:36, FileType.LOG:52, FileType.CFG:52, FileType.DIR:48}
    tables["GUI_ALLOC_KINDS"] = bytes(offsets[FileType(i)] for i in range(8))
    tables["GUI_RUNS"] = b"".join(runs)
    return tables
