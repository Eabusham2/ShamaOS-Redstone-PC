"""Verify visible text and memory figures on the compact RTL display."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from shamaos.font5x7 import glyph_rows
from shamaos.os_image import APP_IDS, build_default_os_image
from shamaos.flash_os import supervisor_manifest
from shamaos.software_resources import software_resource_usage

if __package__:
    from .compact_screen import screen_data
else:
    from compact_screen import screen_data


def check_line(rows, y, text):
    """Check all pixels, lit and unlit, in each addressed 5x7 glyph."""
    for column, letter in enumerate(text):
        x = 4 + column*6
        for dy, expected in enumerate(glyph_rows(ord(letter))):
            for dx in range(5):
                value = (rows[y+dy]>>(x+dx)) & 1
                if value != (expected>>(4-dx)) & 1:
                    raise ValueError(f"changed pixel ({x+dx},{y+dy}) in {letter!r} of {text!r}")
    return len(text)*35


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
        "monitor":("monitor",before_apps,{4:"SYSTEM MONITOR",28:"L/R PAGE  U/D SCROLL  A SAMPLE"}),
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
                 144:f"RAM     {ram:08X}/00018000 B HEX",
                 156:f"FAST    {cache:08X}/00001000 B HEX",
                 168:f"FLASH   {flash:08X}/00032000 B HEX"}
        count = sum(check_line(rows,y,value) for y,value in lines.items())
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
