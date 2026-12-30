"""Compare CPU/GPU schedules on matched operations and routed clock periods.

The trace describes a fixed sequence of core edges in the short-divider RTL
fixture. Multiplying that count by a qualified physical period is a projection
for the same work, never a measured wall-clock time or a timing qualification.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
from math import lcm

from .optimization import _wired_cost

_SESSIONS = {
    "editor": ("desktop","editor","typed","reboot","files","reopened","source","assemble","home"),
    "apps": ("desktop","miner","monitor","allocations","terminal","calculator","settings","paint"),
}
ARCHITECTURES = ("reference","balanced")
_FRAME_APPS = {"typed":"editor", "reboot":"desktop", "reopened":"editor",
               "source":"editor", "assemble":"editor", "home":"desktop", "allocations":"monitor"}


def _positive(value):
    if type(value) is not int or value < 1:
        raise ValueError("workload evidence needs positive integral counts")
    return value


def _samples(runs, mode, rtl, firmware):
    from .os_image import APP_IDS
    for key in ("editor","apps","periodic"):
        report = runs[key]
        if (report["architecture"] != mode or report["physical_runtime_verified"] is not False
                or report["firmware_sha256"] != firmware or report["rtl_source_digest"] != rtl):
            raise ValueError("workload evidence is from different hardware or firmware")
    if (runs["editor"]["program_checked"] is not True or runs["editor"]["save_reopen_checked"] is not True
            or runs["apps"]["apps_checked"] is not True):
        raise ValueError("workload missing app, persistence or program results")
    frames = {}
    for group,names in _SESSIONS.items():
        rows = runs[group]["frames"]
        if [r["name"] for r in rows] != list(names) or runs[group]["display"] != [320,180]:
            raise ValueError("incorrect workload frame order or geometry")
        prev = 0
        for row in rows:
            owner = _FRAME_APPS.get(row["name"],row["name"])
            if type(row["app_id"]) is not int or row["app_id"] != APP_IDS[owner]:
                raise ValueError("incorrect foreground program in benchmark")
            if row["name"] in frames and frames[row["name"]] != row:
                raise ValueError("inconsistent boot results")
            _positive(row["core_edges"]-prev)
            prev = _positive(row["core_edges"])
            if not 0 < _positive(row["lit_pixels"]) < 57600 or len(row["rows_sha256"]) != 64:
                raise ValueError("failed screen receipt")
            frames[row["name"]] = row
    keys = runs["periodic"]["key_samples"]
    if [k["letter"] for k in keys] != ["A","B","C"]:
        raise ValueError("missing key samples")
    def cycles(name):
        return frames[name]["core_edges"]
    counts = {
        "boot": cycles("desktop"),
        "editor_input": sum(_positive(k["core_cycles"]) for k in keys),
        "save_reopen": cycles("reopened")-cycles("typed"),
        "assemble_run_exit": cycles("home")-cycles("reopened"),
        "other_apps": cycles("paint")-cycles("desktop"),
    }
    attempts = {}
    for key in ("native","software"):
        row = runs["periodic"]["miner"][key]
        interval = _positive(row["interval_cycles"])
        attempts[key] = _positive(row["attempts"])
        if not _positive(row["refresh_cycles"]) < interval:
            raise ValueError("interval is missing work outside refresh")
        counts["miner_"+key] = interval
    return counts, attempts, frames


def paired_samples(raw, *, rtl, firmware):
    counts, attempts, frames = {}, {}, {}
    for mode in ARCHITECTURES:
        counts[mode], attempts[mode], frames[mode] = _samples(raw[mode],mode,rtl,firmware)
    for key,before in frames["reference"].items():
        after = frames["balanced"][key]
        # The two counters include actual elapsed ticks and work. The
        # corresponding status fields are checked by check_rtl_pixels.
        if (after["app_id"] != before["app_id"] or key not in ("monitor","miner") and
                after["rows_sha256"] != before["rows_sha256"]):
            raise ValueError(f"different visible workload in frame {key}")
    jobs = {}
    for key in ("native","software"):
        jobs[key] = lcm(*(a[key] for a in attempts.values()))
        for mode in ARCHITECTURES:
            counts[mode]["miner_"+key] *= jobs[key]//attempts[mode][key]
    return dict(cycles=counts, attempts_per_interval=attempts, common_attempts=jobs,
                source_digest=rtl, firmware_sha256=firmware)


def read_workloads(root):
    from .machine_build import _digest, _sources
    from .os_image import build_default_os_image
    where = root/"docs/evidence"
    def read(path):
        return json.loads((where/path).read_bytes())

    samples = {"reference": read("processor-reference.json"),
               "balanced": dict(editor=read("compact-rtl/session.json"), apps=read("flash-apps/session.json"),
                                periodic=read("app-cycles.json"))}
    return paired_samples(samples,rtl=_digest(_sources(root)),firmware=sha256(build_default_os_image().image).hexdigest())


def available_workloads(root):
    """A missing or stale measurement may never force a processor substitution."""
    try:
        return read_workloads(root), None
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as error:
        return None, str(error)[:400]


def compare_architectures(trials, samples, *, reason=None):
    """Score fully reconnected designs only. Timing errors cannot earn a win."""
    from .hardware.partition_placement import PlacementError
    from .hardware.local_router import ClockCapacityError
    from .system_build import DeviceRoutingError
    from .component_metrics import component_metrics

    records = {}
    selected = base = winner = best = None
    for name, build in trials:
        if name not in ARCHITECTURES or name in records:
            raise ValueError("unexpected architecture in comparison")
        row = records[name] = {}
        try:
            value = build()
        except (PlacementError, ClockCapacityError, DeviceRoutingError) as exc:
            row["rejected"] = str(exc)[:400]
            continue
        config, prepared, fp, timing = value
        if not fp or not timing:
            raise ValueError("missing a connected architecture")
        if timing.get("static_violations") != []:
            row["rejected"] = "unsafe timing: " + str(timing.get("static_violations"))
            continue
        if "clock_profile" not in timing:
            raise ValueError("missing clock qualification")
        profile = timing["clock_profile"]
        period = _positive(profile["turbo_period_ticks"])
        capture = _positive(profile["capture_period_ticks"])
        if period < _positive(profile["minimum_period_ticks"]):
            raise ValueError("clock interval below physical timing bound")
        cost = _wired_cost(prepared, fp, timing)
        if samples:
            counts = samples["cycles"][name]
            workload_ticks = tuple(sorted((job,period*_positive(n)) for job,n in counts.items()))
            cost = replace(cost,ticks=workload_ticks)
        row.update(cost.report(), turbo_period_ticks=period, normal_period_ticks=2*period,
                   capture_period_ticks=capture, layout=prepared.logic.shell.source.get("layout"),
                   component_metrics=component_metrics(config,prepared,fp,timing))
        if "optimization" in fp:
            row["layouts"] = fp["optimization"]
        if base is None:
            base, base_capture, base_period = cost, capture, period
        elif samples is None:
            row["rejected"] = "no comparable workload evidence"
            continue
        losses = cost.regressions(base)
        if capture > base_capture:
            losses.append("capture_period")
        if period > base_period:
            losses.append("core_period")
        row["score"] = float(cost.relative(base))
        if losses:
            row["rejected"] = "regression: " + ", ".join(losses)
            continue
        rank = cost.rank(base)
        if best is None or rank < best:
            best, selected, winner = rank, name, value

    if winner is None:
        raise PlacementError("no timing-safe architecture: " + str(records))
    config,prepared,fp,timing = winner
    records[selected].pop("layouts",None)
    choice = dict(selected=selected, trials=records, workloads=samples,
                  weights=dict(occupied_chunks=0.25,enclosing_area=0.25,ticks=0.5),
                  basis="short-divider RTL edge counts multiplied by each routed Turbo period",
                  full_machine_runtime_verified=False)
    if not samples:
        choice.update(basis="first timing-safe circuit", unavailable=reason)
    policy = dict(fp.get("optimization",{}), architectures=choice)
    metadata = {**prepared.metadata, "optimization":policy, "architecture":selected}
    return (config, replace(prepared,metadata=metadata), dict(fp,optimization=policy),
            dict(timing,architecture=selected))
