"""Publish measured, connected board layers and paired static timing.

Run on two outputs from measure_connected.py --route --overlay. The earlier
uncalibrated area forecast is kept separate. No save files are needed.
"""
from __future__ import annotations

import argparse
from base64 import b64encode
from collections import defaultdict
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT/"src")]

from tools.compare_board import png
from tools.connected_masks import read_layers
from shamaos.board_recipe import choose_record
from shamaos.clock_profile import _require_profile
from shamaos.machine_build import _digest
from shamaos.input_schedule import InputSchedule
from shamaos.layout import OutletGeometry, default_origins, geometry_from_hardware, memory_specs, vram_spec
from shamaos.optimization import Cost
from shamaos.placement_footprint import ChunkFootprint
from shamaos.workloads import read_workloads


NAMES = dict(
    u_cpu="CPU + SHA", u_registers="CPU register bank", u_call_stack="Call stack",
    u_data_stack="Data stack", u_gpu="GPU", u_display_bridge="Display bridge",
    u_input="Input queue", u_input_capture="Input capture", u_panel_sample="Panel sampler",
    u_panel_pulse="Input latches", u_clock_control="Clock controller", u_shell_logic="Bus logic",
    u_cache="Cache controller", u_ram="RAM controller", u_flash="Flash controller",
    u_vram="VRAM controller", cache="8 KiB cache", ram="128 KiB RAM", flash="256 KiB flash",
    vram="32 KiB VRAM", screen="320 × 180 display", controls="Keyboard and controller",
    debug_panel="Debug panel", clock="Oscillator", shell="Motherboard wiring",
    system_interconnect="Device wiring",
    **{f"u_gpu_queue_{i}":f"GPU command bank {i+1}" for i in range(4)})
GROUPS = dict(processor=("u_cpu","u_registers","u_call_stack","u_data_stack"),
    video=("u_gpu",*(f"u_gpu_queue_{i}" for i in range(4)),"u_display_bridge","screen","u_vram","vram"),
    memory=("u_ram","ram","u_cache","cache","u_flash","flash"),
    input=("u_input","u_input_capture","u_panel_sample","u_panel_pulse","controls"),
    control=("u_shell_logic","u_clock_control","clock","debug_panel"),
    wires=("shell","system_interconnect"))
GROUP = {name:group for group,items in GROUPS.items() for name in items}


def storage_columns(hardware):
    """Show the actual bank coordinates separately from decoder and bus heights."""
    g = geometry_from_hardware(hardware)
    origins = default_origins(g)
    columns = defaultdict(list)
    total = 0
    for key,fabric in zip(("cache","ram","flash","vram"),(*memory_specs(g),vram_spec(g)),strict=True):
        origin = getattr(origins,key)
        for i in range(fabric.group_count):
            tile = fabric.tile_spec(i)
            start = i*fabric.layers
            end = start+tile.banks-1
            first = fabric.bank_origin(origin,start)
            last = fabric.bank_origin(origin,end)
            # The end stacks share their longitudinal start and have a
            # small lateral offset for the independent decoder risers.
            row = ((first.x, first.z) if isinstance(g, OutletGeometry) else
                   first.x if fabric.across else first.z)
            count = sum(fabric.bank_spec(j).bytes for j in range(start,end+1))
            total += count
            columns[row].append(dict(key=key, first_bank=start, banks=tile.banks,
                kib=count//1024, x=first.x, z=first.z, pitch=fabric.layer_pitch,
                bottom=first.y, top=last.y+fabric.bank.read_y,
                first_cell=first.y+fabric.bank.cell_y,last_cell=last.y+fabric.bank.cell_y))
    stacks = [sorted(v,key=lambda r:r["bottom"]) for _,v in sorted(columns.items(),reverse=g.memory_across)]
    if (total!=424*1024 or sum(v["banks"] for group in stacks for v in group)!=106
            or any(a["top"]>=b["bottom"] for group in stacks for a,b in zip(group,group[1:]))):
        raise ValueError("the storage preview lost a bank or overlapped data layers")
    return stacks


def layer_png(mask):
    """One transparent-background, one-bit cell per chunk. No smoothing."""
    report = mask.report()
    rows = defaultdict(int)
    for (rx,rz),region in mask.regions.items():
        dx = rx*32 - report["chunk_x_min"]
        for row in range(32):
            bits = (region >> (32*row)) & 0xffffffff
            if bits:
                rows[rz*32+row] |= bits<<dx if dx>=0 else bits>>(-dx)
    if sum(v.bit_count() for v in rows.values()) != report["occupied_horizontal_chunks"]:
        raise ValueError("rendering lost a chunk")
    image = png(rows,report["chunk_width"],report["chunk_depth"],-report["chunk_z_min"])
    return b64encode(image).decode("ascii")


def bounds(layer):
    return dict(x=layer["chunk_width"],z=layer["chunk_depth"],
                min_x=layer["chunk_x_min"],min_z=layer["chunk_z_min"],
                occupied=layer["occupied_horizontal_chunks"],
                empty=layer["chunk_width"]*layer["chunk_depth"]-layer["occupied_horizontal_chunks"])


def processor_edges(parts):
    """Measure clear block planes, independently of the routed propagation delays."""
    result = []
    for processor,store in (("u_cpu","cache"),("u_cpu","ram"),("u_gpu","vram"),
                            ("u_cpu","flash"),("u_gpu","u_gpu_queue_0")):
        if processor not in parts or store not in parts:
            continue
        a,b = parts[processor],parts[store]
        if not all(v.get("origin") and v.get("size_blocks") for v in (a,b)):
            continue
        gaps = {}
        for axis in "xyz":
            x,y = a["origin"][axis],b["origin"][axis]
            gaps[axis] = max(0,x-y-b["size_blocks"][axis],y-x-a["size_blocks"][axis])
        result.append(dict(processor=processor,store=store,clear_blocks=sum(gaps.values()),axes=gaps))
    return result


def empty_chunks(layers, board):
    """Partition genuinely unoccupied X/Z positions without summing overlaps."""
    bodies,occupied = ChunkFootprint(),ChunkFootprint()
    for key,mask in layers.items():
        occupied.merge(mask)
        if GROUP[key]=="wires":
            continue
        box = mask.report()
        for z in range(box["chunk_z_min"],box["chunk_z_max"]+1):
            bodies.horizontal(z*16,box["chunk_x_min"]*16,box["chunk_x_max"]*16)
    interior = sum((bits & ~occupied.regions.get(k,0)).bit_count() for k,bits in bodies.regions.items())
    actual = bounds(occupied.report())
    if actual!=board or not 0<=interior<=board["empty"]:
        raise ValueError("empty space does not match the full physical coverage")
    return dict(inside_component_bounds=interior,elsewhere=board["empty"]-interior)


def _label(record):
    mode = record["schedule"]
    if mode!="registers":
        return {"reference":"Reference","balanced":"Balanced"}[mode]
    label = record["layout"]
    if label.startswith("tight-bus-graphics"):
        key = record["layout_filter"][0].removeprefix("tight-bus-graphics").strip("-")
        name = {"":"Queue above VRAM","flat":"Offset queue","close":"Adjacent I/O",
                "core":"Central control","row":"Aligned rows","return":"Short clock",
                "inset":"Inset controls","flush":"Close controls","stack":"Aligned graphics",
                "stack-east":"East graphics","parallel":"Paired lanes",
                "parallel-east":"Paired lanes east","overpass":"Queue over flash",
                "inward":"Short storage bay","hub":"Central bus","hub-front":"Central bus with apron",
                "layers":"Two-block latch bank","layers-high":"Raised latch bank",
                "shelves":"Stacked clock","array":"Stacked control and input"
                }.get(key,key.replace("-"," ").title())
        if record.get("plate_clock"):
            return f"{name} · {record['timing']['nominal_raw_period_ticks']} RT"
        if record["hardware"].get("register_panel"):
            name += " · local registers"
        if record.get("raised_clock"):
            name += " · folded counter"
        if record.get("return_clock"):
            return f"{name} · {record['timing']['nominal_raw_period_ticks']} RT"
        return name
    if label.startswith("tight-bus-storage"):
        return "Central storage"
    if label.startswith("tight-bus-core"):
        return "Local RAM"
    if label.startswith("tight-bus-local-side"):
        return "Rotated · "+str(record["timing"]["nominal_raw_period_ticks"])+" RT"
    if label.startswith("tight-bus-local-stacked"):
        return "Stacked · "+str(record["timing"]["nominal_raw_period_ticks"])+" RT"
    if label.startswith("tight-bus-local"):
        return "Local memory"
    if label.startswith("tight-bus-tiered"):
        return "Tiered"
    if label.startswith("tight-bus-inline"):
        return "Inline"
    if record.get("fold"):
        return "Folded"
    return "Shared registers"


def _cost(table):
    row = table["board"]
    return Cost(row["occupied"],row["x"],row["z"],tuple(sorted(table["workload_ticks"].items())),
                table["partition_blocks"],table["wire_placements"],table["clock"]["minimum_period_ticks"])


def _local(key, row, timing):
    clock = timing["clock_profile"]
    limits = clock["local_minimum_ticks"]
    if key in ("u_input_capture", "u_panel_pulse"):
        return clock["capture_period_ticks"], "capture period"
    if key in ("u_input","u_panel_sample"):
        return timing["components"][key]["minimum_clock_period_ticks"], "local minimum"
    if key in ("clock","u_clock_control"):
        return row["raw_period_ticks"], "raw period"
    if key in ("shell","system_interconnect"):
        return row.get("maximum_single_net_repeater_ticks"), "longest wire"
    if key == "controls":
        return timing["panel_transport"]["feedback_minimum_ticks"], "input feedback"
    if key=="debug_panel":
        return None, "passive output"
    for name,desc in (("minimum_transaction_ticks","transaction minimum"),
                      ("minimum_latch_period_ticks","latch minimum"),
                      ("minimum_period_ticks","local minimum"),
                      ("minimum_clock_period_ticks","local minimum")):
        if name in row:
            return row[name], desc
    return limits.get(key), "local minimum"


def _source_checks(record, root):
    files = record["source"]["files_sha256"]
    for name in ("rtl/shama_cpu.sv","rtl/shama_gpu.sv","src/shamaos/generator.py",
                 "src/shamaos/machine_build.py","configs/default.toml"):
        if name not in files:
            raise ValueError("missing generation source "+name)
    for name,digest in files.items():
        p = (root/name).resolve()
        if not p.is_relative_to(root) or sha256(p.read_bytes()).hexdigest()!=digest:
            raise ValueError(f"stale receipt for {name}")


def summarize(record, *, root=ROOT):
    mode = record["schedule"]
    expected = set(NAMES) - ({"u_registers"} if mode!="registers" else set())
    fp = record["footprint"]
    timing = record["timing"]
    if (mode not in ("reference","balanced","registers") or record["complete_connection"] is not True
            or record["world_generated"] is not False or record["native_runtime_verified"] is not False
            or not record["devices"] or timing["static_violations"]!=[]
            or timing["runtime_verified"] is not False or fp["runtime_verified"] is not False
            or set(record["metrics"])!=expected):
        raise ValueError("a full successful static comparison is required")
    _source_checks(record,root)
    clock = timing["clock_profile"]
    links = record.get("links")
    if links is not None and any(
            links[key]!=sum(row.get(key,0) for row in links["groups"])
            for key in ("steps","nets","receivers","joined_columns","stacked_leads")):
        raise ValueError("incomplete pin connection inventory")
    devices = record.get("device_links")
    if devices is not None:
        if (devices["nets"]!=record["devices"]["external_nets"] or
                any(devices[k]!=sum(group[k] for group in devices["groups"])
                    for k in ("steps","nets","receivers","direct")) or
                any(group["steps"]!=sum(group[k] for k in ("approach","branch","trunk"))
                    for group in devices["groups"])):
            raise ValueError("device wiring lengths do not match the routed signal inventory")
    schedule = InputSchedule.from_report(clock)
    _require_profile(timing,schedule)
    measurements = read_workloads(root)
    cycles = measurements["cycles"]["reference" if mode=="reference" else "balanced"]
    if record["workload_ticks"]!={key:value*schedule.queue for key,value in cycles.items()}:
        raise ValueError("timing basis differs from the paired program traces")
    layers = read_layers(record)
    if layers.keys()!=expected:
        raise ValueError("incomplete connected layer inventory")
    parts = {}
    for key in NAMES:
        if key not in layers:
            continue
        metrics = record["metrics"][key]
        dim = bounds(layers[key].report())
        if any(dim[f]!=metrics[f] for f in ("occupied","x","z")) or dim["empty"]!=metrics["unused"]:
            raise ValueError("component projection size changed for "+key)
        ticks, scope = _local(key,metrics,timing)
        parts[key] = dict(name=NAMES[key],group=GROUP[key],**dim,
            blocks=metrics.get("circuit_blocks"),placements=metrics.get("emitted_placements"),
            native=metrics.get("native_blocks"),wire_blocks=metrics.get("wiring_and_interface_blocks"),
            route_placements=metrics.get("emitted_route_placements"),ticks=ticks,timing=scope,
            origin=metrics.get("origin"),size_blocks=metrics.get("size_blocks"),
            registers=metrics.get("registers"),image=layer_png(layers[key]))
    if {key:record["metrics"][key]["bytes"]//1024 for key in ("cache","ram","flash","vram")} != {
            "cache":8,"ram":128,"flash":256,"vram":32}:
        raise ValueError("storage capacity changed")
    # Physical overlaps are counted once. In particular the optional CPU
    # register bank sits in its own layer and the debug leads are shell nets.
    groups = {}
    for label,keys in GROUPS.items():
        mask = ChunkFootprint()
        for name in keys:
            if name in layers:
                mask.merge(layers[name])
        groups[label] = bounds(mask.report())
    return dict(schedule=mode,layout=record["layout"],label=_label(record),clock=clock,
                separation=processor_edges(parts),
                data_runs=timing.get("data_runs"),
                handoffs=timing["combinational_handoffs"]["domains"],
                memory_links={k:v for k,v in timing["device_buses"].items()
                              if k.partition("_")[0] in ("ram","cache","flash","vram")},
                empty_positions=empty_chunks(layers,bounds(fp["computer"])),
                devices=record["devices"],device_links=devices,bus_probe=record.get("bus_probe"),
                oscillator=timing.get("oscillator"),power_paths=timing.get("power_paths"),
                links=links,publication=timing["selector_paths"].get("publication"),
                fold=record.get("fold",[]),
                middle=record.get("middle",[]),narrow_clock=record.get("narrow_clock",False),
                return_clock=record.get("return_clock",False),raised_clock=record.get("raised_clock",False),
                plate_clock=record.get("plate_clock",False),capture_matrix=record.get("capture_matrix",False),
                tall_clock=record.get("tall_clock",False),pin_arrays=record.get("pin_arrays",[]),
                processor_rows=record.get("processor_rows",[]),interior_rows=record.get("interior_rows",[]),
                stacks=storage_columns(record["hardware"]),
                seed=record.get("seed") or {k:timing["local_clock_plan"]["initial"][k]
                                            for k in ("capture_bit","core_bit","raw_period_ticks")},
                sources=_digest(record["source"]["files_sha256"]),hardware=record["hardware"],
                layout_filter=record["layout_filter"],dense=record["dense"],center=record["center"],
                board=bounds(fp["computer"]),layers=parts,groups=groups,
                split=record["overlay"]["summary"],workload_ticks=record["workload_ticks"],
                partition_blocks=sum(row["blocks"] or 0 for row in parts.values()),
                wire_placements=sum(row["route_placements"] or 0 for row in parts.values()),
                device_placements=sum(row["placements"] or 0 for row in parts.values()),
                firmware=measurements["firmware_sha256"],rtl=measurements["source_digest"],
                matched_receivers=timing["shell_clocks"]["registers"],
                feedback=timing["panel_transport"]["feedback_setup_margin_ticks"])


def table(records):
    out = StringIO(newline="")
    writer = csv.writer(out,lineterminator="\n")
    fields = ("x","z","occupied","empty","min_x","min_z","blocks","native","wire_blocks",
              "placements","route_placements","registers","ticks","timing")
    writer.writerow(["Schedule","Group","Component","X chunks","Z chunks","Occupied chunks",
                     "Empty chunks","West chunk","North chunk","Circuit blocks","Native blocks",
                     "Wire and interface blocks","Device placements","Wire placements",
                     "Registers","Redstone ticks","Timing measure","Key","Design","Layout"])
    for rec in records:
        for key, row in rec["layers"].items():
            writer.writerow([rec["schedule"],row["group"],row["name"],*(row.get(k) for k in fields),
                             key,rec["label"],rec["layout"]])
        for key,row in [*rec["groups"].items(),("whole_pc",rec["board"])]:
            writer.writerow([rec["schedule"],"Union",key.replace("_"," ").title(),
                             *(row.get(k) for k in fields),key,rec["label"],rec["layout"]])
    return out.getvalue()


def overview(summary):
    """Render a readable, reproducible dimensional ledger for the chosen board."""
    results = summary["designs"]
    best = results[summary["selected"]]
    full,clock,split = best["board"],best["clock"],best["split"]
    area = full["x"]*full["z"]
    lines = ["# Connected ShamaOS computer","",
        f"**{full['x']:,} × {full['z']:,} chunks** enclose {full['occupied']:,} occupied chunks. "
        f"The footprint covers {100*full['occupied']/area:.2f}% of this rectangle.","",
        "[Interactive map](connected-board.html) · [Component data](connected-sizes.csv) · "
        "[Measurements](connected-comparison.json) · [Clock calculator](performance.html)","",
        "These are routed X/Z footprints from the generator. Each measured chunk contains at least one "
        "circuit position. Terrain, glass casing and the walking platform are outside the count. "
        "Full-world generation, readback and gameplay remain unverified.","",
        "## Selection","",
        "| Layout | Chunks X × Z | Occupied | Empty | Minimum ticks | Turbo ticks | Capture ticks |",
        "|---|---:|---:|---:|---:|---:|---:|"]
    for i,row in enumerate(results):
        dim,c = row["board"],row["clock"]
        label = "**"+row["label"]+"**" if i==summary["selected"] else row["label"]
        lines.append(f"| {label} | {dim['x']:,} × {dim['z']:,} | {dim['occupied']:,} | {dim['empty']:,} "
                     f"| {c['minimum_period_ticks']:,} | {c['turbo_period_ticks']:,} | {c['capture_period_ticks']:,} |")
    lines += ["",f"The selected design uses the `{best['layout']}` layout. Its {clock['raw_period_ticks']:,}-tick "
        f"oscillator drives divider tap {clock['core_bit']}. Normal takes {clock['normal_period_ticks']:,} ticks. "
        f"Turbo leaves {clock['turbo_margin_ticks']:,} ticks of static timing margin. At a sustained 10 redstone "
        f"ticks per second, one Turbo cycle would take {clock['turbo_period_ticks']/600:,.2f} minutes.","",
        "## Footprint","",
        "| Chunk contents | Chunks | Share of enclosing area |","|---|---:|---:|"]
    gaps = best["empty_positions"]
    categories = [("Components alone",split["only_components"]),("Components and connections",split["shared"]),
                  ("Connections alone",split["only_wires"]),
                  ("Empty inside component bounds",gaps["inside_component_bounds"]),
                  ("Empty elsewhere",gaps["elsewhere"])]
    if sum(n for _,n in categories)!=area:
        raise ValueError("coverage categories do not reproduce the enclosing area")
    lines += [f"| {name} | {n:,} | {100*n/area:.2f}% |" for name,n in categories]
    lines += ["", "## Component measurements","",
        "Each row counts all chunks occupied by that layer. Overlapping layers count once in the total. "
        "Empty counts are relative to that layer’s own bounds. Timing columns distinguish local circuit "
        "limits from clock periods and the repeater delay along a single wire.","",
        "| Component | Chunks X × Z | Occupied | Empty | Redstone ticks | Measurement |",
        "|---|---:|---:|---:|---:|---|"]
    for group,keys in GROUPS.items():
        for key in keys:
            row = best["layers"].get(key)
            if row is None:
                continue
            timing = f"{row['ticks']:,}" if row["ticks"] is not None else "Passive"
            lines.append(f"| {row['name']} | {row['x']:,} × {row['z']:,} | {row['occupied']:,} "
                         f"| {row['empty']:,} | {timing} | {row['timing']} |")
    lines += ["","## Wiring and storage",""]
    if best.get("separation"):
        lines += ["These distances count intervening blocks between the component bounds along X, Y "
                  "and Z. A wire can travel farther to reach its actual contact. The timing table above "
                  "includes internal circuits and the matched delivery paths.","",
                  "| Neighbors | Blocks between bounds |","|---|---:|"]
        for e in best["separation"]:
            lines.append(f"| {NAMES[e['processor']]} and {NAMES[e['store']]} | {e['clear_blocks']:,} |")
        lines += [""]
    if info:=best.get("data_runs"):
        lines += [f"On {info['nets']:,} data nets, longer straight runs removed "
                  f"{info['repeaters_removed']:,} repeaters. The longest path between registers "
                  f"across component boundaries fell from {info['before_ticks']:,} to "
                  f"{info['after_ticks']:,} ticks. The tightest checked hold margin is "
                  f"{info['minimum_hold_margin_ticks']:,} ticks. The separate clock limits still apply.",""]
    if best.get("memory_links"):
        lines += ["Matched controller-to-bank repeater delays in redstone ticks include both local and "
                  "exterior wiring. Each column measures one phase of a memory transaction.","",
                  "| Memory | Address | Read enable | Data return | Write data | Commit |",
                  "|---|---:|---:|---:|---:|---:|"]
        for key in ("cache","ram","flash","vram"):
            fields = ("address","read_enable","selected_word","write_data","write_commit")
            delays = [best["memory_links"][key+"_"+field]["matched_ticks"] for field in fields]
            lines.append("| "+NAMES[key]+" | "+" | ".join(f"{n:,}" for n in delays)+" |")
        lines += [""]
    direct,device = best["links"],best["device_links"]
    if direct and device:
        lines += [f"Motherboard wiring spans {direct['steps']:,} horizontal steps on {direct['nets']:,} nets. "
            f"Device wiring adds {device['steps']:,} steps. The two totals count every trunk once, including "
            f"shared fanout, and include stair treads. {direct['joined_columns']:,} motherboard connections "
            f"use opposing ends of the same column. {device['direct']:,} device connections use direct columns.",""]
    lines += ["All 106 banks store 4 KiB each. The coordinates below are the first bank origins, in blocks. "
              "The Y interval gives the lowest and highest cell layers in that group.","",
              "| Stack | Store | Capacity | X | Z | Cell Y |","|---:|---|---:|---:|---:|---:|"]
    for n,column in enumerate(best["stacks"],1):
        for bank in column:
            label = {"ram":"RAM","flash":"Flash","cache":"Cache","vram":"VRAM"}[bank["key"]]
            lines.append(f"| {n} | {label} | {bank['kib']} KiB | {bank['x']:,} | {bank['z']:,} "
                         f"| {bank['first_cell']} to {bank['last_cell']} |")
    pins = best["devices"]
    lines += ["","## Check coverage","",
        f"The mapped controller and device interfaces connect {pins['shell_bits']:,} external bits to "
        f"{pins['device_contacts']:,} device contacts. {pins['unwired_shell_bits']:,} bits are unwired. "
        f"Clock matching covers {best['matched_receivers']:,} receivers.",""]
    if probe := best.get("bus_probe"):
        lines += [f"The isolated interpreter replay covered {probe['blocks']:,} physical blocks, "
                  f"{probe['signals']:,} signals and {probe['samples']:,} samples per signal. "
                  "It drove the exposed wire contacts directly. Whole-machine electrical behavior "
                  "still requires a loaded-world test.",""]
    return "\n".join(lines)


def publish(paths, target):
    records = [summarize(json.loads(p.read_bytes())) for p in paths]
    baseline, *options = records
    if baseline["schedule"]!="reference" or not options:
        raise ValueError("start with a connected reference and include a new candidate")
    if any(r["rtl"]!=baseline["rtl"] or r["firmware"]!=baseline["firmware"] for r in options):
        raise ValueError("cannot compare different firmware or hardware sources")
    base = _cost(baseline)
    for row in records:
        cost = _cost(row)
        row["regressions"] = cost.regressions(base)
        if row["clock"]["capture_period_ticks"]>baseline["clock"]["capture_period_ticks"]:
            row["regressions"].append("input capture")
        if row["clock"]["turbo_period_ticks"]>baseline["clock"]["turbo_period_ticks"]:
            row["regressions"].append("core period")
    selected = min((i for i,r in enumerate(records) if not r["regressions"]),
                   key=lambda i:_cost(records[i]).rank(base))
    result = dict(schema=1, selected=selected, designs=records, in_game_verified=False)
    if choose_record(result,read_workloads(ROOT),baseline["sources"]) is not records[selected]:
        raise ValueError("board report and production selection disagree")
    data = json.dumps(result,separators=(",",":"),ensure_ascii=False,allow_nan=False)
    html = (ROOT/"tools/connected_board.html").read_text(encoding="utf8")
    target.mkdir(exist_ok=True,parents=True)
    (target/"connected-board.html").write_text(html.replace("__BOARD__",data.replace("</","<\\/")),encoding="utf8")
    (target/"connected-sizes.csv").write_text(table(records),encoding="utf-8-sig")
    summary = json.loads(data)
    for item in summary["designs"]:
        for layer in item["layers"].values():
            del layer["image"]
    (target/"connected-comparison.json").write_text(
        json.dumps(summary,indent=2,sort_keys=True,ensure_ascii=False)+"\n",encoding="utf8")
    (target/"connected-current.md").write_text(overview(summary),encoding="utf8")
    return summary["designs"][selected]["board"]


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records",type=Path,nargs="+")
    parser.add_argument("--target",type=Path,default=ROOT/"docs/evidence")
    args = parser.parse_args()
    print(publish(args.records,args.target))
