"""Validate a paired RTL benchmark and refresh the offline evidence.

Use the directories from compact_screen.py, check_sprite_pages.py and the
JSON redirected from measure_app_cycles.py --periodic --live-dashboard.
No Yosys, world writer or game is started by this command.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from shamaos.machine_build import _digest, _sources
from shamaos.workloads import paired_samples
from shamaos.os_image import build_default_os_image

if __package__:
    from .check_rtl_pixels import monitor_values, screen_data, verify_session
    from .check_sprite_pages import check_pixels
    from .compact_screen import write_png
    from .measure_app_cycles import check_dashboard
    from .performance_report import render
    from .rtl_gallery import gallery
else:
    from check_rtl_pixels import monitor_values, screen_data, verify_session
    from check_sprite_pages import check_pixels
    from compact_screen import write_png
    from measure_app_cycles import check_dashboard
    from performance_report import render
    from rtl_gallery import gallery

ROOT = Path(__file__).resolve().parents[1]


def _read(path):
    return json.loads(path.read_bytes())


def _write(path, content):
    path.write_text(json.dumps(content,indent=2)+"\n",encoding="utf8")


def _trace(folder):
    log = folder/"session.log"
    if not log.is_file():
        log = folder/"checks.txt"
    return [s for s in log.read_text().splitlines()
            if s.startswith(("FRAME ", "KEY ", "COMPARE ", "PROGRAM ", "APPS ", "COMPACT RTL PASS "))]


def verify_pair(reference, candidate):
    """Dynamic time fields may vary. Compare every other bit in every frame."""
    changed = {}
    for frame in _read(candidate/"session.json")["frames"]:
        name = frame["name"]
        x,y = (screen_data(where/(name+".hex")) for where in (reference,candidate))
        allowed = {}
        if name == "miner":
            allowed = {r:((1<<48)-1)<<(4+11*6) for r in range(116,123)}
        if name == "monitor":
            mask = sum(((1<<78)-1)<<(4+6*c) for c in (6,22,38))
            allowed = {r:mask for row in (50,60,70,80) for r in range(row,row+7)}
        diff = [a^b for a,b in zip(x,y,strict=True)]
        if any(bits & ~allowed.get(r,0) for r,bits in enumerate(diff)):
            raise ValueError(f"mismatched static pixels in {name}")
        changed[name] = sum(v.bit_count() for v in diff)
    return changed


def collect(editor, apps, cycles):
    for path in (editor,apps):
        verify_session(path)
        if not any(line.startswith("COMPACT RTL PASS ") for line in _trace(path)):
            raise ValueError("incomplete RTL session")
    if "PROGRAM PASS Z.ASM=14 Z.BIN=12 R1=42 HLT" not in _trace(editor):
        raise ValueError("missing in-machine program")
    if "APPS PASS miner monitor terminal calculator settings paint" not in _trace(apps):
        raise ValueError("missing installed application results")
    return dict(editor=_read(editor/"session.json"), apps=_read(apps/"session.json"),
                periodic=_read(cycles), monitor=monitor_values(screen_data(apps/"monitor.hex")),
                traces={"editor":_trace(editor),"apps":_trace(apps)})


def _publish_session(folder, dest):
    dest.mkdir()
    summary = _read(folder/"session.json")
    _write(dest/"session.json", summary)
    (dest/"checks.txt").write_text("\n".join(_trace(folder))+"\n")
    for frame in summary["frames"]:
        name = frame["name"]
        raw = dest/(name+".hex")
        shutil.copyfile(folder/raw.name, raw)
        write_png(screen_data(raw),dest/(name+".png"))
    _write(dest/"pixels.json", verify_session(dest))
    (dest/"screens.html").write_text(gallery(dest),encoding="utf-8")


def publish(args):
    rtl = _digest(_sources(ROOT))
    firmware = sha256(build_default_os_image().image).hexdigest()
    stages = {name:collect(*(getattr(args,name+"_"+part) for part in ("editor","apps","cycles")))
              for name in ("reference","balanced")}
    samples = paired_samples(stages, rtl=rtl, firmware=firmware)
    changes = {key:verify_pair(getattr(args,"reference_"+key),getattr(args,"balanced_"+key))
               for key in ("editor","apps")}
    live = _read(args.live/"live.json")
    video = _read(args.sprites/"pages.json")
    if any(item["architecture"] != "balanced" or item["rtl_source_digest"] != rtl or
           item["physical_runtime_verified"] is not False for item in (live,video)):
        raise ValueError("inconsistent auxiliary RTL receipts")
    if (live["firmware_sha256"] != firmware or
            live["checked_pixels"] != check_dashboard(args.live/"live.hex",live) or
            any(live[k] != stages["balanced"]["periodic"]["miner"]["native"][k]
                for k in ("interval_cycles","attempts","refresh_cycles","refresh_rows"))):
        raise ValueError("dashboard does not match the measured sample")
    if (not video["launched_from_desktop"] or not video["home_checked"] or video["pages"]!=17 or
            video["checked_sprite_words"]!=3468 or check_pixels(screen_data(args.sprites/"pages.hex"))!=57600):
        raise ValueError("incomplete sprite-page check")
    with TemporaryDirectory() as tmp:
        dest = Path(tmp)
        for src,name in ((args.balanced_editor,"compact-rtl"),(args.balanced_apps,"flash-apps")):
            _publish_session(src,dest/name)
        _write(dest/"app-cycles.json",stages["balanced"]["periodic"])
        for k in ("editor","apps"):
            for img,count in changes[k].items():
                if count:
                    raw = getattr(args,"reference_"+k)/(img+".hex")
                    where = dest/"reference-frames"
                    where.mkdir(exist_ok=True)
                    shutil.copyfile(raw,where/raw.name)
        _write(dest/"processor-reference.json",dict(stages["reference"], differing_pixels=changes))
        bank_dirs = (getattr(args,"register_editor",None),getattr(args,"register_apps",None))
        if any(bank_dirs):
            if not all(bank_dirs):
                raise ValueError("both stacked register sessions are required")
            evidence = {}
            for key, folder in zip(("editor","apps"), bank_dirs, strict=True):
                verify_session(folder)
                measured = _read(folder/"session.json")
                normal = stages["balanced"]
                if (measured["architecture"] != "registers"
                        or normal[key] != dict(measured, architecture="balanced")
                        or normal["traces"][key] != _trace(folder)
                        or any(verify_pair(getattr(args,"balanced_"+key),folder).values())):
                    raise ValueError(f"stacked register execution differs from balanced {key}")
                evidence[key] = measured
            _write(dest/"register-file.json",evidence)
        extra = (args.journal_editor,args.journal_apps,args.journal_cycles)
        if any(extra):
            if not all(extra):
                raise ValueError("all three experimental traces must be provided together")
            experimental = collect(*extra)
            for part in ("editor","apps","periodic"):
                result = experimental[part]
                if (result["architecture"]!="journal" or result["physical_runtime_verified"] is not False or
                        result["firmware_sha256"]!=firmware or result["rtl_source_digest"]!=rtl):
                    raise ValueError("experimental journal results use different inputs")
            changes_to_balanced = {key:verify_pair(getattr(args,"balanced_"+key),getattr(args,"journal_"+key))
                                   for key in ("editor","apps")}
            _write(dest/"journal-trial.json",dict(experimental,differing_pixels=changes_to_balanced,
                selected=False,defines=["SHAMA_CPU_PLA","SHAMA_GPU_WORD_JOURNAL"]))
        for item,folder,source,stem in ((video,"sprite-pages",args.sprites,"pages"),
                                        (live,"miner-live",args.live,"live")):
            prefix = dest/folder
            prefix.mkdir()
            frame = source/(stem+".hex")
            if sha256(frame.read_bytes()).hexdigest()!=item["rows_sha256"]:
                raise ValueError("changed extra frame")
            _write(prefix/(stem+".json"),item)
            shutil.copyfile(frame,prefix/frame.name)
            write_png(screen_data(frame),prefix/(stem+".png"),scale=3)
        (dest/"performance.html").write_text(render(dest),encoding="utf-8")
        if _digest(_sources(ROOT)) != rtl:
            raise ValueError("hardware changed during evidence generation")
        shutil.copytree(dest,args.output,dirs_exist_ok=True)
    return dict(samples=samples,differing_pixels=changes)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for schedule in ("reference","balanced"):
        for part in ("editor","apps","cycles"):
            parser.add_argument("--"+schedule+"-"+part, type=Path,required=True)
    for part in ("editor","apps","cycles"):
        parser.add_argument("--journal-"+part,type=Path)
    parser.add_argument("--register-editor",type=Path)
    parser.add_argument("--register-apps",type=Path)
    parser.add_argument("--sprites",type=Path,required=True)
    parser.add_argument("--live",type=Path,required=True)
    parser.add_argument("--output",type=Path,default=ROOT/"docs/evidence")
    print(json.dumps(publish(parser.parse_args()),indent=2))
