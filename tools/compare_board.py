"""Rebuild the paired planning report, component CSV and standalone board map.

Run from a checkout containing the comparison base, after measuring the
current RTL, devices and four isolated adapters. No machine is placed.
"""
from __future__ import annotations

import argparse
from base64 import b64decode, b64encode
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import struct
import subprocess
import zlib

if __package__:
    from . import estimate_chunks as model
else:
    import estimate_chunks as model

from shamaos.hardware import clock_control, raw_counter
from shamaos.size_floor import clock_size, planning_digest
from shamaos.workloads import read_workloads

ROOT = model.ROOT
EVIDENCE = ROOT/"docs/evidence"
BASE = "e8b133fe7c854ac75d2e7bce4aa89cf6f9cfb2e2"


def read(path):
    return json.loads(path.read_bytes())


def write(path,data):
    path.write_text(json.dumps(data,indent=2,sort_keys=True)+"\n",encoding="utf8")


def previous(file):
    return subprocess.check_output(["git","show",f"{BASE}:docs/evidence/{file}"],cwd=ROOT)


def png(mask, width, depth, north):
    """Lossless indexed route union. Each bit is one X/Z chunk."""
    flip = bytes(int(f"{i:08b}"[::-1],2) for i in range(256))
    stride = (width+7)//8
    if any(not 0<=z+north<depth or bits.bit_length()>width for z,bits in mask.items()):
        raise ValueError("wire mask exceeds the estimated board")
    raw = b"".join(b"\0"+mask.get(i-north,0).to_bytes(stride,"little").translate(flip)
                  for i in range(depth))
    def block(name,payload):
        return (struct.pack(">I",len(payload))+name+payload+
                struct.pack(">I",zlib.crc32(name+payload)&0xffffffff))
    return (b"\x89PNG\r\n\x1a\n"+
            block(b"IHDR",struct.pack(">IIBBBBB",width,depth,1,3,0,0,0))+
            block(b"PLTE",bytes((0,0,0,244,68,44)))+block(b"tRNS",bytes((0,255)))+
            block(b"IDAT",zlib.compress(raw,9))+block(b"IEND",b""))


def geometry(forecast):
    cfg = model.load_config(ROOT/"configs/default.toml")
    cfg["memory"].update(forecast.get("storage_profile",{}))
    model._planning_geometry(cfg,forecast["hierarchy"].get("architecture","reference"))
    return model.geometry_from_config(cfg)


def project_mask(forecast,scenario,yosys):
    g = geometry(forecast)
    if forecast["planning_digest"] != planning_digest(ROOT,g):
        raise ValueError("planner changed, regenerate the estimate first")
    balanced = forecast["hierarchy"].get("architecture")=="balanced"
    current,modules = model.read_hierarchy(yosys,optimize=True,balanced=balanced,
        register_bank=forecast["hierarchy"].get("register_file")=="shared_write")
    if current["source_digest"] != forecast["hierarchy"]["source_digest"]:
        raise ValueError("RTL changed, regenerate the estimate first")
    signals = []
    names,weights,nets = model._graph(modules,signals=signals)
    if len(nets)!=forecast["internal_nets"] or weights!=forecast["operator_weights"]:
        raise ValueError("widths or signal inventory changed")
    pins = model._pin_columns(g,modules["shama_soc"]["ports"],signals)
    sizes = model._sizes(names,weights,current["external_bits"],1.,1.,(266,278,110),
                         geometry=g,compact_clock=forecast["compact_clock"],
                         register_charge=forecast.get("register_charge"))
    for k,d in scenario["modules"].items():
        sizes[k] = model.Estimate(d["x"],d["z"],d["occupied"],d["assumed_height_blocks"])
    placement = {None:(0,0),**scenario["estimated_centers_x_and_fronts_z"]}
    label = scenario["layout"]
    trial = scenario["layout_trials"][label]
    layer = label.endswith("-layered")
    label = label.removesuffix("-layered")
    interior = label.endswith(("-interior","-bundled"))
    base = label.removesuffix("-interior").removesuffix("-bundled")
    pitch = trial["track_pitch"]
    leads = (model._counter_leads(modules["shama_soc"], compact_clock=forecast["compact_clock"])
             if label.startswith("counter-") else ())
    mask,metrics = {},{}
    board,wires,added = model._project(sizes,placement,nets,interior=interior,metrics=metrics,pitch=pitch,
        bundle=label.endswith("-bundled"),counter_leads=leads,port_x=pins[pitch],from_east=base.endswith("-east"),
        layered=layer,wire_rows=mask)
    if (wires.report()!=scenario["internal_routes"] or board.report()!=scenario["logic_with_routes"]
            or added!=scenario["internal_routes_outside_logic"] or sum(v.bit_count() for v in mask.values())!=wires.occupied
            or any(trial[key]!=value for key,value in metrics.items())):
        raise ValueError("wire overlay disagrees with the planning data")
    shape = scenario["whole_pc"]
    return png(mask,shape["x"],shape["z"],board.z)


def dimensions(forecast,scenario):
    return {**scenario["modules"], **forecast["fixed_devices"], **{k:scenario[k] for k in
            ("internal_routes","external_routes","logic_with_routes","whole_pc")}}


def coordinates(forecast,scenario):
    result = {}
    centers = scenario["estimated_centers_x_and_fronts_z"]
    parts = scenario["modules"]
    west = min(x-parts[k]["x"]//2 for k,(x,z) in centers.items())
    depth = scenario["logic_with_routes"]["z"]
    for k,(x,z) in centers.items():
        a,b = parts[k]["x"],parts[k]["z"]
        result[k] = [x-a//2-west,depth+z-b,a,b]
    total = scenario["whole_pc"]
    fixed = forecast["fixed_devices"]["union"]
    result["union"] = [(total["x"]-fixed["x"]+1)//2,total["z"]-fixed["z"],fixed["x"],fixed["z"]]
    for key,(x,z,w,d) in result.items():
        if x<0 or z<0 or x+w>total["x"] or z+d>total["z"]:
            raise ValueError(f"{key} outside the board")
    return result


def component_csv(before,after):
    old = csv.DictReader(StringIO(previous("chunk-sizes.csv").decode("utf-8-sig")))
    output = StringIO(newline="")
    writer = csv.DictWriter(output,fieldnames=old.fieldnames,lineterminator="\n")
    writer.writeheader()
    seen = set()
    for row in old:
        key = row["Key"]
        if key in seen:
            raise ValueError("repeated size entry")
        seen.add(key)
        for k,label,prior in zip(("x","z","occupied"),("X chunks","Z chunks","Occupied chunks"),
                                 ("Previous X","Previous Z","Previous occupied"),strict=True):
            if int(row[label])!=before[key][k]:
                raise ValueError(f"stale baseline for {key}")
            row[prior],row[label] = row[label],after[key][k]
        writer.writerow(row)
    if seen!=before.keys() or seen!=after.keys():
        raise ValueError("lost a computer component")
    return output.getvalue().encode("utf-8-sig")


def board_row(scenario):
    trial = scenario["layout_trials"][scenario["layout"]]
    return dict(whole_pc=scenario["whole_pc"],space=scenario["space"],inter_module=scenario["internal_routes"],
                device_wires=scenario["external_routes"],wire_steps=trial["wire_steps"],
                wires_outside_envelopes=trial["wires_outside_envelopes"])


def comparison(forecast, controllers, samples, old,old_controllers, *, where=EVIDENCE):
    last = read(where/"memory-comparison.json")
    if last["current"]["planning_digest"] != old["planning_digest"]:
        raise ValueError("mismatched previous planning report")
    processor = read(where/"processor-folds.json")
    interfaces = read(where/"interface-maps.json")
    if (not processor["balanced"] or not forecast["compact_clock"]
            or interfaces["source_digest"]!=forecast["hierarchy"]["source_digest"]):
        raise ValueError("use the optimized hardware report")
    if forecast["planning_digest"]!=controllers["planning_digest"] or forecast["device_fixture"]!=controllers["device_fixture"]:
        raise ValueError("unrelated controller projection")
    prior = last["processor_sources"]["after"]
    source = {name:sha256((ROOT/"rtl"/name).read_bytes()).hexdigest() for name in prior}
    clock = clock_size(compact_clock=True)
    old_clock = clock_size()
    savings = [a-b for row,col in zip(old_clock.pop("counts"),clock.pop("counts"),strict=True)
               for a,b in zip(row,col,strict=True)]
    current = dict(board_row(forecast["scenarios"]["central"]),
        hierarchy=forecast["hierarchy"]["source_digest"], planning_digest=forecast["planning_digest"],
        operator_weight={k:round(forecast["operator_weights"][k],6) for k in last["current"]["operator_weight"]},
        register_bits={**{"u_"+k.removeprefix("shama_"):v["wide"]["registers"] for k,v in processor["processors"].items()},
                       **{key:interfaces["components"][key]["registers"]
                          for key in ("u_input","u_input_capture","u_display_bridge")}})
    workloads = read_workloads(ROOT)
    if current["hierarchy"]!=workloads["source_digest"]:
        raise ValueError("workload and physical report differ")
    return dict(scope="Planning model, isolated circuits and short-divider RTL workloads. No whole-machine placement.",
                comparison_base=BASE, previous=last["current"],current=current,
                devices=dict(before=old["device_fixture"],after=forecast["device_fixture"]),
                controller_projection=dict(before=board_row(old_controllers["projected_with_measured_controllers"]),
                    after=board_row(controllers["projected_with_measured_controllers"])),
                workload_samples=workloads, processor_sources=dict(before=prior,after=source),
                clock_templates=dict(before=old_clock,after=clock,
                    compact_sha256=raw_counter.COMPACT_SHA,compact_controller_sha256=clock_control.COMPACT_SHA,
                    minimum_saving=min(savings),maximum_saving=max(savings)),
                firmware_sha256=workloads["firmware_sha256"], in_game_verified=False, full_placement=False,
                matched_layouts=dict(totals=samples["totals"],
                    map_sha256={k:v["map_sha256"] for k,v in samples["examples"].items()}))


def publish(where,yosys):
    old = json.loads(previous("flash-chunk-estimate.json"))
    old_ctl = json.loads(previous("controller-routes.json"))
    latest,ctl = (read(where/name) for name in ("flash-chunk-estimate.json","controller-routes.json"))
    samples = read(where/"native-layouts.json")
    report = comparison(latest,ctl,samples,old,old_ctl,where=where)
    this,prior = (row["scenarios"]["central"] for row in (latest,old))
    chart = component_csv(dimensions(old,prior),dimensions(latest,this))
    image = project_mask(latest,this,yosys)
    previous_overlay = re.findall(rb'<image [^>]*href="data:image/png;base64,([^"]+)"',previous("chunk-map.html"))[0]
    data = dict(summary=report,components={},positions={},controllers={},samples=samples["examples"])
    storage = read(where/"storage-options.json")
    if storage["source_digest"]!=latest["hierarchy"]["source_digest"]:
        raise ValueError("refresh storage options before building the board map")
    data["memory"] = {}
    for key,row in ctl.get("storage_trials",{}).items():
        f = row["device_fixture"]
        bank = storage["fixed_profiles"][key]
        if f["connections"]!=ctl["device_fixture"]["connections"] or not all(
                b["phase_ok"] and not b["runtime_verified"] for b in row["bank_phases"].values()):
            raise ValueError("incomplete contact or timing evidence")
        data["memory"][key] = dict(
            banks=bank["primary_bytes"]//4096, fixed=bank["combined"]["occupied_horizontal_chunks"],
            moves=sum(q["emitted_placements"] for q in bank["devices"].values()),
            links=f["selected"], longest=f["maximum_wire_ticks"],
            minimum=max(b["minimum_fixture_ticks"] for b in row["bank_phases"].values()))
    data["activity"] = read(where/"routing-activity.json")
    for key,f,core,details in (("current",latest,this,ctl),("previous",old,prior,old_ctl)):
        data["positions"][key] = coordinates(f,core)
        data["components"][key] = dimensions(f,core)
        data["controllers"][key] = {k:v["shape"] for k,v in details["controllers"].items()}
    data["items"] = list(csv.DictReader(StringIO(chart.decode("utf-8-sig"))))
    template = (ROOT/"tools/board_report.html").read_text(encoding="utf8")
    page = (template.replace("__DATA__",json.dumps(data,separators=(",",":"),ensure_ascii=False).replace("</","<\\/"))
            .replace("__CSV__",b64encode(chart).decode())
            .replace("__CURRENT__",b64encode(image).decode())
            .replace("__PREVIOUS__",previous_overlay.decode()))
    if b64decode(previous_overlay)[:8]!=image[:8]:
        raise ValueError("invalid earlier projection")
    (where/"chunk-map.html").write_text(page,encoding="utf8")
    (where/"chunk-sizes.csv").write_bytes(chart)
    write(where/"optimization-comparison.json",report)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory",type=Path,default=EVIDENCE)
    parser.add_argument("--yosys",default="yosys")
    args = parser.parse_args()
    publish(args.directory,args.yosys)
