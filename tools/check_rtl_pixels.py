"""Verify visible text and memory figures on the compact RTL display."""
from __future__ import annotations

from hashlib import sha256
import json
import re
from pathlib import Path

from shamaos.font5x7 import glyph_rows
from shamaos.os_image import APP_IDS, build_default_os_image
from shamaos.flash_os import RESIDENT_BYTES, supervisor_manifest
from shamaos.flashfs import ShamaFS, FileType
from shamaos.machine_spec import CACHE_BYTES, FLASH_BYTES, FLASH_WRITE_LIMIT_BYTES, RAM_BYTES, VRAM_BYTES
from shamaos.software_resources import software_resource_usage

if __package__:
    from .compact_screen import screen_data
else:
    from compact_screen import screen_data


def check_line(rows, y, text, *, start=0):
    """Check all pixels, lit and unlit, in each addressed 5x7 glyph."""
    for column, letter in enumerate(text, start=start):
        x = 4 + column*6
        for dy, expected in enumerate(glyph_rows(ord(letter))):
            for dx in range(5):
                value = (rows[y+dy]>>(x+dx)) & 1
                if value != (expected>>(4-dx)) & 1:
                    raise ValueError(f"changed pixel ({x+dx},{y+dy}) in {letter!r} of {text!r}")
    return len(text)*35


def monitor_values(rows):
    """Decode all twelve readings and check their independently rendered bars."""
    alphabet = {tuple(glyph_rows(ord(ch))):ch for ch in " 0123456789<%"}
    def char(x,y):
        cell = tuple(int(f"{(rows[r]>>(4+6*x))&31:05b}"[::-1],2) for r in range(y,y+7))
        if cell not in alphabet:
            raise ValueError(f"invalid utilization glyph at column {x} and row {y}")
        return alphabet[cell]

    results = []
    for y in (50,60,70,80):
        readings = []
        for x in (6,22,38):
            value = "".join(char(x+i,y) for i in range(4))
            if value == " <1%":
                percent = 0
            else:
                digits = value[:3].strip()
                if not digits.isdecimal() or int(digits)>100 or value!=f"{int(digits):3d}%":
                    raise ValueError("invalid utilization value")
                percent = int(digits)
            marks = 8*percent//100
            check_line(rows,y,value+" "+"#"*marks+"."*(8-marks), start=x)
            readings.append(value.strip())
        results.append(readings)
    return results


def allocation_lines(image, usage, saved, ran):
    """Account for named extents from the initial flash and files created by this workflow."""
    fs = ShamaFS.deserialize(image.image)
    sizes = {kind:sum(f.block_count*fs.block_size for f in fs.list_files() if f.file_type==kind)
             for kind in FileType}
    sizes[FileType.TXT] += saved*fs.block_size
    sizes[FileType.ASM] += ran*fs.block_size
    sizes[FileType.BIN] += ran*fs.block_size
    metadata = fs.data_start*fs.block_size
    flash = sum(sizes.values())+metadata
    app = next(row for row in usage["apps"] if row["app"]=="monitor")
    video = usage["vram"]["total_reserved_bytes"]
    fast = app["fast_bytes"]

    def pair(a,n,b,m):
        return f"{a:<8}{n:08X} {b:<7}{m:08X}"

    return {
        4:"SYSTEM MONITOR > ALLOCATIONS", 28:"L/R PAGE    A REFRESH    B EXIT",
        40:"RAM AND VIDEO          BYTES HEX",
        50:pair("OS",RESIDENT_BYTES,"CODE",app["executable_bytes"]),
        60:pair("DATA",app["workspace_bytes"],"R FREE",RAM_BYTES-app["ram_bytes"]),
        70:pair("FAST",fast,"C FREE",CACHE_BYTES-fast),
        80:pair("VIDEO",video,"V FREE",VRAM_BYTES-video),
        90:"FLASH ALLOCATION       BYTES HEX",
        100:pair("META",metadata,"SYSTEM",sizes[FileType.SYS]),
        110:pair("PROGRAM",sizes[FileType.BIN],"SOURCE",sizes[FileType.ASM]),
        120:pair("FILES",sizes[FileType.TXT]+sizes[FileType.DATA]+sizes[FileType.DIR],
                 "STATE",sizes[FileType.CFG]+sizes[FileType.LOG]),
        130:pair("F FREE",FLASH_BYTES-flash,"TO CAP",max(0,FLASH_WRITE_LIMIT_BYTES-flash)),
    }


def verify_session(folder):
    image = build_default_os_image()
    report = json.loads((folder/"session.json").read_text())
    if sha256(image.image).hexdigest()!=report["firmware_sha256"]:
        raise ValueError("the captures use a different firmware image")
    if report.get("supervisor") != supervisor_manifest(image):
        raise ValueError("the capture does not identify the installed CPU supervisor")
    usage = software_resource_usage(image)
    apps = {app["app"]:app for app in usage["apps"]}
    boot = usage["flash"]["used_bytes"]
    saved = int(report["save_reopen_checked"])
    before_apps = saved + 2*int(report["program_checked"])
    header_digest = sha256(sha256(bytes(80)).digest()).hexdigest().upper()
    desktop = {4:"DESKTOP > EDITOR"}
    text = {4:"EDITOR > EDIT  A SAVE B MENU",44:"X.TXT",56:"ABC"}
    expectations = {
        "desktop":("desktop",0,desktop), "editor":("editor",0,{4:"EDITOR > NEW TEXT"}),
        "typed":("editor",0,text), "reboot":("desktop",1,desktop),
        "files":("files",1,{4:"FILE EXPLORER",48:"X.TXT",60:"TXT SIZE 00000003    HEX"}),
        "reopened":("editor",1,text),
        "source":("editor",saved,{4:"EDITOR > EDIT  A SAVE B MENU",44:"Z.ASM",56:"LDI R1 42",66:"HLT"}),
        "assemble":("editor",saved,{4:"ACTION > ASSEMBLE AND RUN",44:"Z.ASM"}),
        "home":("desktop",saved+2,desktop),
        "miner":("miner",before_apps,{
            4:"BITCOIN MINER", 44:"G00000000 N00000000", 56:"H "+header_digest[:32],
            68:"H "+header_digest[32:], 80:"T 00"+"F"*30, 92:"T "+"F"*32,
            104:"S00000000 M00000000 D00000008", 116:"N", 128:"E00000000 X00000000",
        }),
        "monitor":("monitor",before_apps,{
            4:"SYSTEM MONITOR",28:"L/R PAGE  U/D SCROLL  A SAMPLE",
            40:"APP",50:"LIVE",60:"DESK",70:"MINE",80:"DESK",
        }),
        "allocations":("monitor",before_apps,allocation_lines(image,usage,saved,int(report["program_checked"]))),
        "terminal":("terminal",before_apps,{4:"TERMINAL",48:"CALC"}),
        "calculator":("calculator",before_apps,{4:"CALCULATOR > RESULT",48:" "*14+"42"}),
        "settings":("settings",before_apps+1,{4:"SETTINGS > CURSOR SHAPE"}),
        "paint":("paint",before_apps+1,{4:"PAINT"}),
    }
    checks = {}
    for frame in report["frames"]:
        name = frame["name"]
        raw = folder/f"{name}.hex"
        if sha256(raw.read_bytes()).hexdigest()!=frame["rows_sha256"]:
            raise ValueError(f"changed frame data for {name}")
        rows = screen_data(raw)
        key, allocated, labels = expectations[name]
        if frame["app_id"] != APP_IDS[key] or name in checks:
            raise ValueError(f"incorrect app or repeated frame for {name}")
        app = apps[key]
        ram,cache,flash = app["ram_bytes"],app["fast_bytes"],boot+allocated*256
        # A named short document owns one newly reserved text page.
        if name in ("typed", "reopened", "source", "assemble"):
            ram += 4096
        lines = {**labels,
                 144:f"RAM     {ram:08X}/{RAM_BYTES:08X} B HEX",
                 156:f"FAST    {cache:08X}/{CACHE_BYTES:08X} B HEX",
                 168:f"FLASH   {flash:08X}/{FLASH_BYTES:08X} B HEX"}
        count = sum(check_line(rows,y,value) for y,value in lines.items())
        if name == "miner":
            path = folder/"checks.txt"
            if not path.exists():
                path = folder/"session.log"
            pair, = re.findall(r"^COMPARE native=(\d+) software=(\d+)$", path.read_text(), re.M)
            native, software = map(int,pair)
            if not 0 < native < software:
                raise ValueError("invalid measured operation counts")
            count += check_line(rows,116,f"N{native:08X} S{software:08X} R-")-35
        if name == "monitor":
            # The comparison occupies less than one percent of the Miner
            # interval. The previous Desktop interval has no SHA activity.
            readings = monitor_values(rows)
            if readings[2][1] != "<1%" or readings[3][1] != "0%":
                raise ValueError("incorrect prior SHA utilization")
            count += 12*13*35
        if name == "paint":
            # The artwork stays lit as the single-pixel cursor moves right.
            if (rows[90] >> 159) & 15 != 6:
                raise ValueError("changed Paint pixel or cursor")
            count += 4
        checks[name] = dict(checked_pixels=count, ram_bytes=ram, cache_bytes=cache, flash_bytes=flash)
    return checks


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    args = parser.parse_args()
    print(json.dumps(verify_session(args.folder),indent=2))
