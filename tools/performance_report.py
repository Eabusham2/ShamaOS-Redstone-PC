"""Render an offline clock calculator from both RTL sessions and the measured Miner loops."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from shamaos.input_schedule import RAW, InputSchedule
from shamaos.machine_build import _digest, _sources
from shamaos.os_image import build_default_os_image

ROOT = Path(__file__).resolve().parents[1]


def measurements(directory, *, architecture="balanced"):
    """Do not combine different firmware or hardware revisions in the same chart."""
    def read(path):
        return json.loads((directory / path).read_text(encoding="utf-8"))

    if architecture == "reference":
        bundle = read("processor-reference.json")
        editing, apps, samples = (bundle[k] for k in ("editor","apps","periodic"))
    elif architecture == "balanced":
        editing = read("compact-rtl/session.json")
        apps = read("flash-apps/session.json")
        samples = read("app-cycles.json")
    else:
        raise ValueError("unknown processor schedule")
    code = sha256(build_default_os_image().image).hexdigest()
    rtl = _digest(_sources(ROOT))
    if {item.get("architecture", "reference") for item in (editing, apps, samples)} != {architecture}:
        raise ValueError("incompatible RTL architectures in performance evidence")
    for item in (editing, apps, samples):
        if (item["firmware_sha256"] != code or item["rtl_source_digest"] != rtl
                or item["physical_runtime_verified"] is not False):
            raise ValueError("refresh the connected and periodic runs on the current sources")
    if (not editing["program_checked"] or not editing["save_reopen_checked"]
            or not apps["apps_checked"] or editing["frames"][0] != apps["frames"][0]
            or [row["name"] for row in apps["frames"]] != [
                "desktop","miner","monitor","allocations","terminal","calculator","settings","paint"]
            or [row["name"] for row in editing["frames"]] != [
                "desktop","editor","typed","reboot","files","reopened","source","assemble","home"]):
        raise ValueError("missing the shared boot, saved program or app session")
    keys = samples["key_samples"]
    if [k["letter"] for k in keys] != ["A", "B", "C"]:
        raise ValueError("missing Editor key samples")
    intervals, overlap = {}, {}
    for name in ("native", "software"):
        run = samples["miner"][name]
        total, count = run["interval_cycles"], run["attempts"]
        if (type(count) is not int or count < 1 or not 0 < run["refresh_cycles"] < total
                or total/count != run["cycles_per_attempt"]):
            raise ValueError("inconsistent mining interval")
        started, finished = run["started_during_draw"], run["completed_during_draw"]
        work, busy = run["concurrent_sha_cycles"], run["background_cycles"]
        if (not all(type(n) is int for n in (started, finished, work, busy))
                or not 0 < work <= busy or started < 1 or not 0 <= finished <= started
                or (name == "native" and finished < 1)):
            raise ValueError("inconsistent concurrent dashboard sample")
        intervals[name] = (total, count)
        overlap[name] = [started, finished, work, busy]
    return dict(
        raw=RAW, firmware=code[:12], sources=rtl[:12],
        startup=editing["frames"][0]["core_edges"],
        program=editing["frames"][-1]["core_edges"],
        apps=apps["frames"][-1]["core_edges"],
        keys=[k["core_cycles"] for k in keys],
        rows=[k["rows"] for k in keys], intervals=intervals, overlap=overlap,
    )


def render(directory):
    measured = {k:measurements(directory,architecture=k) for k in ("reference","balanced")}
    path = directory/"connected-comparison.json"
    if path.is_file():
        from shamaos.board_recipe import choose_record
        from shamaos.workloads import read_workloads
        report = json.loads(path.read_bytes())
        first = report["designs"][0]
        # These profiles describe the published measurements. Generation
        # rechecks the current source inventory and reconnects the board.
        winner = choose_record(report,read_workloads(ROOT),first["sources"])
        for row in (first,winner):
            key = "reference" if row["schedule"]=="reference" else "balanced"
            clock = row["clock"]
            taps = InputSchedule.from_report(clock)
            if (any(clock[k]!=v for k,v in taps.report().items())
                    or clock["turbo_margin_ticks"]!=taps.queue-clock["minimum_period_ticks"]):
                raise ValueError("inconsistent connected clock")
            measured[key]["wired"] = clock
    payload = json.dumps(measured, separators=(",", ":"), allow_nan=False)
    return TEMPLATE.replace("@DATA@", payload.replace("<", "\\u003c"))


TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ShamaOS · Clock and performance</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f7f4;color:#142e28;font:16px/1.52 system-ui,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1100px;margin:auto;padding:20px clamp(14px,4vw,46px) 44px}
header,footer,.eyebrow{font:600 12px/1.4 ui-monospace,monospace;letter-spacing:.07em;color:#365e52}
header,footer{display:flex;gap:12px;justify-content:space-between;align-items:center;padding-block:12px;flex-wrap:wrap}
header{border-bottom:1px solid #bdcfc6}footer{border-top:1px solid #bdcfc6;margin-top:24px}
header b{font:700 18px system-ui;letter-spacing:-.03em;color:#173d32}
h1,h2,p{margin:0}h1{font-size:clamp(32px,5.6vw,54px);letter-spacing:-.045em;line-height:1.14;margin:24px 0 10px}
h2{font-size:23px;letter-spacing:-.03em;line-height:1.22;margin-bottom:8px}
p{max-width:85ch;color:#3a5a51}.grid{display:grid;grid-template-columns:1fr 1.3fr;gap:16px;margin:22px 0 16px}
section,.box{background:white;border:1px solid #d2ded8;border-radius:16px;padding:clamp(14px,2vw,24px);min-width:0}
section{margin-top:16px}.grid section{margin:0}.controls{display:grid;gap:13px;align-content:start}
label{display:grid;gap:5px;font-weight:650;font-size:14px;min-width:0}input,select,button,.file{font:inherit;color:inherit;border:1px solid #a2bcb2;border-radius:8px;padding:10px 12px;background:#f5f8f6;width:100%}
select,button,.file{cursor:pointer}button,.file{width:auto;text-align:center;font-size:14px;font-weight:650}
button[aria-pressed=true]{color:white;background:#18664f;border-color:#18664f}
button:focus-visible,input:focus-visible,select:focus-visible,.file:focus-within{outline:3px solid #b97420;outline-offset:2px}
.mode{display:flex;gap:8px}.mode button{flex:1}.file{display:block;position:relative}.file input{position:absolute;inset:0;opacity:0;cursor:pointer}
small,.note{display:block;color:#506e63;font-size:13px}.warn{max-width:none;background:#fff5de;color:#784709;padding:10px 13px;border-radius:8px;font-size:14px}
.dark{background:#103c33;color:white;border-color:#103c33;display:flex;flex-direction:column;gap:12px}
.dark .eyebrow,.dark p,.dark small{color:#c7e1d7}.big{font-size:clamp(34px,4.8vw,54px);line-height:1.12;letter-spacing:-.045em;overflow-wrap:anywhere}
.data{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:auto}.data div{border-top:1px solid #ffffff45;padding:11px 0 3px}
.data b{font-size:clamp(18px,2.4vw,25px);display:block;letter-spacing:-.025em;overflow-wrap:anywhere}
.scroll{overflow-x:auto}table{width:100%;border-spacing:0;margin:12px 0 9px;font-size:15px;white-space:nowrap}
td,th{text-align:right;padding:10px 10px;border-bottom:1px solid #dfe6e2}td:first-child,th:first-child{text-align:left;padding-left:0}
th{font-weight:600;font-size:13px;color:#4a685f}td:last-child{font-weight:650;color:#14654e}
.bar{display:block;background:#dbe7e0;height:6px;min-width:80px;border-radius:3px;overflow:hidden}
.bar i{display:block;background:#1b8364;height:100%}
details{margin-top:16px}summary{font-weight:650;cursor:pointer}details p{margin-top:8px}
@media(max-width:750px){.grid{grid-template-columns:1fr}table{font-size:14px}.data{gap:10px}td,th{padding:8px}header,footer{font-size:11px}}
</style></head><body><main>
<header><b>ShamaOS</b><span>REDSTONE PC &nbsp; / &nbsp; PERFORMANCE</span></header>
<h1>What sets the speed?</h1>
<p>The simulator counts core cycles. The selected clock converts them to estimated time. Published clock settings come from the connected circuit's static timing checks.</p>
<div class="grid">
<section class="controls"><h2>Clock scenario</h2>
<div class="mode" role="group" aria-label="Clock setting">
<button id="normal" aria-pressed="false">Normal</button><button id="turbo" aria-pressed="true">Turbo</button>
</div>
<label>Processor schedule<select id="schedule"><option value="balanced">Balanced</option><option value="reference">Reference</option></select></label>
<label>Divider tap<select id="tap"></select></label>
<label>Redstone ticks per second<input type="number" id="rate" min="0.000001" max="1000000000000" step="any" value="10" required></label>
<small>10 is the nominal baseline. Higher rates assume the host can sustain them.</small>
<label class="file">Load a local wired-timing.json<input type="file" accept=".json,application/json" id="file"></label>
<small id="source" style="overflow-wrap:anywhere" role="status"></small>
</section>
<div class="box dark" aria-live="polite">
<span class="eyebrow" id="setting">EXAMPLE</span>
<b class="big" id="period"></b><p id="relation"></p>
<div class="data">
<div><small>Core clock</small><b id="hz"></b></div>
<div><small>Ticks per cycle</small><b id="ticks"></b></div>
<div><small>Native Miner attempt</small><b id="native"></b></div>
<div><small>Software attempt</small><b id="software"></b></div>
</div>
<small>Both Miner figures include polling and the average cost of a scheduled dashboard update.</small>
</div></div>
<p class="warn" id="limit">Time estimates assume all chunks stay active and every cycle succeeds. No Minecraft runtime speed has been verified.</p>
<section><h2>How much work changed?</h2>
<p>Both runs include the same input sequence. Both schedules use the same 8 KiB executable cache and RAM backing. The measurements include display work and input handling.</p>
<div class="scroll" tabindex="0" role="region" aria-label="Core cycles and estimated time">
<table><thead><tr><th>Workflow</th><th>Reference cycles</th><th>Balanced cycles</th><th>Reduction</th><th>Estimated time</th></tr></thead><tbody id="runs"></tbody></table></div>
<p class="note">The time column uses the selected schedule and clock. The program workflow includes a power cycle, reopening a file, assembling instructions and returning Home. The app workflow visits Miner, Monitor, Terminal, Calculator, Settings and Paint. Both runs open Monitor’s allocation page.</p>
</section>
<section><h2>Editor and Miner</h2><p id="editing"></p>
<div class="scroll" tabindex="0" role="region" aria-label="Mining work and attempts"><table>
<thead><tr><th>Mode</th><th>Core cycles</th><th>Attempts</th><th>Cycles per attempt</th><th>Attempts / second</th></tr></thead>
<tbody id="miners"></tbody></table></div>
<p id="overlap"></p>
<p class="note">The Miner samples cover one ordinary non-winning interval each, with the display warmed up. The rate on the actual dashboard covers the hashing section only and uses raw periods per hash.</p>
<details><summary>How the clock calculation works</summary>
<p>Turbo uses the raw oscillator period × 2<sup>tap + 1</sup> redstone ticks per core cycle. Normal admits alternate pulses and takes twice as long. The examples illustrate the effect of the tap. A lower tap is usable only if the rerouted circuit passes its clock, storage, STEP and signal checks.</p>
<p>Use a timing file from the intended generator run. This viewer checks its reported period, margins and static status locally. It cannot independently verify the physical layout or the speed of a server.</p>
</details></section>
<footer><span id="revision"></span><span>OFFLINE CALCULATOR</span></footer></main>
<script>
const samples=@DATA@;
const el=id=>document.getElementById(id), output=(id,value)=>{el(id).textContent=value};
const fmt=(v,d=0)=>v.toLocaleString('en-US',{maximumFractionDigits:d});
const precise=v=>v<.001||v>=1e6?v.toExponential(3):v.toLocaleString('en-US',{maximumSignificantDigits:5});
const duration=t=>{
 for(const [n,unit] of [[31557600,'yr'],[86400,'days'],[3600,'hr'],[60,'min'],[1,'s'],[.001,'ms'],[1e-6,'µs']])
  if(t>=n) return fmt(t/n,2)+' '+unit;
 return precise(t)+' s';
};
let turbo=true, imported=null, request=0;
for(let i=8;i<=17;i++) el('tap').add(new Option('Tap '+i+(i===17?' · conservative ceiling':''),String(i)));
const published=()=>samples[el('schedule').value].wired;
el('tap').value=String(published()?.core_bit??17);
const rows=(id,items)=>{
 el(id).replaceChildren();
 for(const line of items){
   const r=el(id).insertRow();
   for(const value of line)r.insertCell().textContent=value;
 }
};
const scenarios=[['Boot to Desktop','startup'],['Editor to program return','program'],['Six additional apps','apps']]
 .map(([label,key])=>[label,samples.reference[key],samples.balanced[key]]);
function update(){
 const schedule=el('schedule').value, data=samples[schedule];
 const k=Number(el('tap').value), rate=el('rate').valueAsNumber;
 const wired=data.wired;
 const raw=imported?.raw_period_ticks??wired?.raw_period_ticks??data.raw;
 const ticks=raw*2**(k+1)*(turbo?1:2);
 const valid=el('rate').checkValidity() && Number.isFinite(rate);
 const at=n=>valid?duration(n*ticks/rate):'—';
 output('setting',(imported?'LOADED PROFILE':wired?.core_bit===k?'ROUTED PROFILE':'EXAMPLE')+' / '+schedule.toUpperCase()+' / TAP '+k+' / '+(turbo?'TURBO':'NORMAL'));
 output('period',valid?at(1)+' per cycle':'Enter a valid rate');
 output('ticks',fmt(ticks));output('hz',valid?precise(rate/ticks)+' Hz':'—');
 output('relation','Raw period '+raw+' ticks. '+(turbo?'Every complete fast pulse reaches the core.':'One of every two fast pulses reaches the core.'));
 for(const key of ['normal','turbo'])el(key).setAttribute('aria-pressed',String((key==='turbo')===turbo));
 rows('runs',scenarios.map(([title,a,b])=>[title,fmt(a),fmt(b),fmt((1-b/a)*100,1)+'%',at(schedule==='balanced'?b:a)]));
 for(const [i,[,a,b]] of scenarios.entries()){
   const track=document.createElement('span'),fill=document.createElement('i');
   track.className='bar';fill.style.width=((1-b/a)*100)+'%';track.append(fill);
   el('runs').rows[i].cells[3].append(track);
 }
 rows('miners',Object.entries(data.intervals).map(([name,[total,count]])=>{
   output(name,at(total/count));
   return [name==='native'?'Native SHA':'CPU software',fmt(total),fmt(count),fmt(total/count,2),valid?precise(count*rate/(total*ticks)):'—'];
 }));
output('editing','The A, B and C keys took '+data.keys.map(x=>fmt(x)).join(', ')+' core cycles respectively. They committed '+data.rows.join(', ')+' rows out of 180.');
output('overlap','While the GPU drew the new dashboard, the CPU started '+fmt(data.overlap.native[0])+' native attempts and completed '+fmt(data.overlap.native[1])+'. The separate software run overlapped '+fmt(data.overlap.software[2])+' cycles of work with drawing.');
output('revision','RTL '+data.sources+' / FLASH '+data.firmware);
}
function example(message){
 const p=published();
 const label=p&&p.core_bit===Number(el('tap').value)
   ?'Published static profile. Turbo has '+fmt(p.turbo_margin_ticks)+' ticks of margin. The limiting path is '+p.critical.replaceAll('_',' ')+'.'
   :'Example tap. This setting needs its own routing and clock checks.';
 imported=null;request++;output('source',message||label);
 update();
}
el('turbo').onclick=()=>{turbo=true;update()};
el('normal').onclick=()=>{turbo=false;update()};
el('rate').oninput=update;el('tap').onchange=()=>example();
el('schedule').onchange=()=>{el('tap').value=String(published()?.core_bit??17);example()};
el('file').onchange=async event=>{
 const file=event.target.files[0];if(!file)return;
 const task=++request;event.target.value='';
 try{
   const doc=JSON.parse(await file.text()), p=doc.clock_profile;
   if(task!==request)return;
   const schedule=doc.architecture??'reference';
   if(!['reference','balanced'].includes(schedule)) throw new Error();
   const raw=p.raw_period_ticks,k=p.core_bit,fast=raw*2**(k+1);
   if(![42,56,58,64,70].includes(raw) || raw!==70&&(
      doc.oscillator?.raw_period_ticks!==raw||doc.oscillator.half_period_ticks!==raw/2||
      !Number.isSafeInteger(doc.power_paths?.power_lead_ticks)||doc.power_paths.power_lead_ticks<0))throw new Error();
   const limits=Object.values(p.local_minimum_ticks);
   if(!limits.length || limits.some(x=>!Number.isSafeInteger(x)||x<0) ||
      p.local_minimum_ticks[p.critical]!==p.minimum_period_ticks ||
      !limits.every(x=>x<=p.minimum_period_ticks) || doc.nominal_core_period_ticks!==fast ||
      doc.nominal_raw_period_ticks!==raw || !Number.isInteger(p.capture_bit) ||
      p.capture_bit<0 || p.capture_bit>k-2 || p.capture_period_ticks!==raw*2**(p.capture_bit+1))
      throw new Error();
   if(!Array.isArray(doc.static_violations)||doc.static_violations.length||p.statically_eligible!==true||
      !Number.isInteger(k)||k<8||k>17||p.turbo_period_ticks!==fast||
      p.normal_period_ticks!==fast*2||!Number.isInteger(p.minimum_period_ticks)||p.minimum_period_ticks<=0||
      p.minimum_period_ticks>fast||p.turbo_margin_ticks!==fast-p.minimum_period_ticks||
      p.normal_margin_ticks!==fast*2-p.minimum_period_ticks)throw new Error();
   imported=p;el('tap').value=String(k);el('schedule').value=schedule;
   output('source','Loaded static profile for '+schedule+'. The limiting path is '+p.critical+'. Turbo margin is '+fmt(p.turbo_margin_ticks)+' redstone ticks. No file was uploaded.');
   update();
 }catch{if(task===request)example('Could not confirm a safe static profile. Using the selected schedule and tap.')}
};
example();
</script></body></html>
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(render(ROOT / "docs/evidence"), encoding="utf-8")
