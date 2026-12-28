"""Render the compact bench's saved pixel records as a portable screen viewer."""
from __future__ import annotations

from base64 import b64encode
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import tempfile

if __package__:
    from .compact_screen import screen_data,write_png
else:
    from compact_screen import screen_data,write_png


LABELS = {
    "desktop": ("Desktop","The firmware loaded from flash and entered the event loop."),
    "editor": ("Editor","The Editor control opened a new document menu."),
    "typed": ("Text entry","The keyboard signals entered ABC into X.TXT."),
    "reboot": ("Restart","Home saved the dirty document. The simulated power cycle cleared the cache and reloaded Desktop."),
    "files": ("File Explorer","Selecting X found the saved three-byte document in the directory."),
    "reopened": ("Reopened text","The Left control handed the file back to Editor. The test checked all three bytes in memory."),
    "source": ("Program source","The simulated keyboard entered the two instructions in Z.ASM."),
    "assemble": ("Assemble and run","The assembler saved a separate 12-byte Z.BIN executable."),
    "home": ("Return home","The CPU loaded 42 into R1 and halted. Home returned control to Desktop and released staging memory."),
    "miner": ("Bitcoin Miner","The keyboard C command ran the native and software hash routines and compared their results."),
    "monitor": ("System Monitor","The activity bars use live CPU, SHA and GPU counters and retain three previous sessions."),
    "allocations": ("Memory detail","Left from Monitor showed the live RAM and video allocation, file categories and space under the write guard."),
    "terminal": ("Terminal","The keyboard entered CALC. Enter launched Calculator."),
    "calculator": ("Calculator","The calculator evaluated 6 × 7 and displayed 42."),
    "settings": ("Settings","The controller selected the single-pixel cursor and saved it to flash."),
    "paint": ("Paint","Paint loaded the saved cursor shape. Moving right left the painted pixel in place."),
}


def gallery(directory:Path) -> str:
    report = json.loads((directory/"session.json").read_text())
    if report.get("physical_runtime_verified") is not False or report.get("display") != [320,180]:
        raise ValueError("expected compact source-level display records")
    frames = report["frames"]
    expected = ["desktop"]
    if report.get("save_reopen_checked"):
        expected.extend(["editor","typed","reboot","files","reopened"])
    if report.get("program_checked"):
        expected.extend(["source","assemble","home"])
    if report.get("apps_checked"):
        expected.extend(["miner","monitor","allocations","terminal","calculator","settings","paint"])
    if [r["name"] for r in frames]!=expected:
        raise ValueError("incomplete or reordered display workflow")
    options,buttons,views,rules = [],[],[],[]
    previous = 0
    required = {"core_edges","row_commits","app_id","pc","lit_pixels"}
    with tempfile.TemporaryDirectory() as scratch:
        scratch = Path(scratch)
        for number,frame in enumerate(frames,1):
            key = frame["name"]
            if any(type(frame.get(k)) is not int or frame[k]<0 for k in required):
                raise ValueError(f"invalid counters for {key}")
            name,details = LABELS[key]
            raw = directory/f"{key}.hex"
            rows = screen_data(raw)
            if (sha256(raw.read_bytes()).hexdigest()!=frame["rows_sha256"] or
                sum(row.bit_count() for row in rows)!=frame["lit_pixels"] or frame["core_edges"]<=previous):
                raise ValueError(f"inconsistent display sample {key}")
            previous = frame["core_edges"]
            image = scratch/f"{key}.png"
            write_png(rows,image)
            if image.read_bytes() != (directory/image.name).read_bytes():
                raise ValueError(f"screen image disagrees with sampled row bits for {key}")
            data = b64encode(image.read_bytes()).decode("ascii")
            checked = "checked" if number==1 else ""
            options.append(f'<input class="pick" id="p{number}" name="screen" type="radio" {checked}>')
            buttons.append(f'<label for="p{number}"><small>{number:02d}</small>{name}</label>')
            rules += [f'#p{number}:checked ~ section #v{number} {{display:block}}',
                      f'#p{number}:checked ~ nav [for=p{number}] {{background:#abf2cf;color:#11251e}}',
                      f'#p{number}:focus-visible ~ nav [for=p{number}] {{outline:2px solid #ffcd73}}']
            views.append(f"""<article id="v{number}">
            <div class="detail"><h2>{name}</h2><small>{number:02d} / {len(frames):02d}</small></div>
            <img width="320" height="180" alt="{escape(name)} display. {escape(details)}" src="data:image/png;base64,{data}">
            <div class="numbers"><div>Core edges<b>{frame['core_edges']:,}</b></div>
            <div>Row commits<b>{frame['row_commits']:,}</b></div>
            <div>Lit pixels<b>{frame['lit_pixels']:,}</b></div></div>
            <p>{escape(details)}</p></article>""")
    return PAGE.replace("<!--rules-->","\n".join(rules)).replace("<!--options-->","\n".join(options)).replace(
        "<!--buttons-->","\n".join(buttons)).replace("<!--views-->","\n".join(views))


PAGE = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>ShamaOS · Screen captures</title>
<style>
*{box-sizing:border-box}body{background:#101718;color:#ecf1ef;font:16px/1.5 system-ui,sans-serif;margin:0}
main{width:min(1200px,94%);margin:30px auto}header{border-bottom:1px solid #3a4748;margin:0 0 24px;padding:0 0 18px}
h1,h2,p{margin:0}h1{font-size:clamp(26px,4vw,44px);line-height:1.15;letter-spacing:-.03em}
h2{font-size:21px;margin:0 0 12px}header p{margin-top:12px}p,footer{color:#bdcac8;max-width:80ch}
small,b{font-family:ui-monospace,monospace;font-variant-numeric:tabular-nums}
header small{display:block;color:#abf2cf;letter-spacing:.15em;margin-bottom:10px}
.viewer{display:grid;grid-template-columns:222px 1fr;gap:30px;align-items:start}
.pick{position:absolute;opacity:0;width:1px;height:1px}
nav{display:grid;gap:4px}label{padding:11px 10px;display:flex;gap:12px;align-items:center;font-weight:550;cursor:pointer;border-radius:5px}
label small{opacity:.76}label:hover{background:#263537}.detail,.numbers{display:flex;align-items:baseline;justify-content:space-between}
article{display:none}img{display:block;background:black;image-rendering:pixelated;width:100%;height:auto;outline:1px solid #445654}
.numbers{gap:10px;padding:16px 0 12px;font-size:13px;color:#b2c5c2}.numbers b{font-size:clamp(16px,2vw,23px);color:#fff;display:block}
footer{font-size:13px;margin-top:25px;padding-top:15px;border-top:1px solid #3a4748}
@media(max-width:740px){.viewer{grid-template-columns:1fr;gap:16px}nav{grid-template-columns:repeat(2,1fr)}label{padding:6px;font-size:14px}}
<!--rules-->
</style>
<main><header><small>HARDWARE SIMULATION &nbsp; / &nbsp; 320 × 180</small>
<h1>ShamaOS screen captures</h1>
<p>Choose a step to inspect the monochrome display output from the RTL simulation.</p></header>
<div class="viewer"><!--options--><nav aria-label="Captured screens"><!--buttons--></nav>
<section><!--views--></section></div>
<footer>Each pixel comes from a latched row after correcting the panel’s alternating polarity.
The bench uses a shortened clock divider and passive storage models. Minecraft placement, electrical timing and saved-world behavior remain unverified.</footer>
</main></html>
"""


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    args.output.write_text(gallery(args.directory),encoding="utf-8")
