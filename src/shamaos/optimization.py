"""Bounded, deterministic comparisons for the physical generator.

A local estimate is useful for limiting the search, never for accepting a
layout. Only the reconnected device and shell geometry sets the final score.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction

PROFILES = ("reference", "balanced", "compare")
VARIANT_LIMIT = 4
BEAM_WIDTH = 8


def profile_for(settings):
    profile = settings.get("profile", "reference")
    if profile not in PROFILES:
        raise ValueError("unknown optimization profile: " + str(profile))
    return profile


@dataclass(frozen=True, slots=True)
class Cost:
    occupied: int
    width: int
    depth: int
    ticks: tuple[tuple[str, int], ...]
    blocks: int = 0
    wires: int = 0
    critical: int = 0
    updates: int = 0

    def __post_init__(self):
        if (any(type(n) is not int or n < 1 for n in (self.occupied, self.width, self.depth))
                or self.occupied > self.area or not self.ticks
                or any(type(k) is not str or not k or type(v) is not int or v < 1 for k, v in self.ticks)
                or tuple(sorted(dict(self.ticks).items())) != self.ticks
                or any(type(n) is not int or n < 0 for n in
                       (self.blocks, self.wires, self.critical, self.updates))):
            raise ValueError("inconsistent physical cost or workload samples")

    @property
    def area(self):
        return self.width * self.depth

    def relative(self, baseline):
        if tuple(dict(self.ticks)) != tuple(dict(baseline.ticks)):
            raise ValueError("compare the same complete workloads")
        speed = sum(Fraction(a, b) for (_, a), (_, b) in zip(self.ticks, baseline.ticks, strict=True))
        return (Fraction(self.occupied, baseline.occupied) / 4 +
                Fraction(self.area, baseline.area) / 4 + speed / (2 * len(self.ticks)))

    def regressions(self, baseline):
        self.relative(baseline)
        reasons = [key for key in ("occupied", "width", "depth")
                   if getattr(self, key) > getattr(baseline, key)]
        reasons += [k for (k, a), (_, b) in zip(self.ticks, baseline.ticks, strict=True) if a > b]
        return reasons

    def rank(self, baseline):
        return (self.relative(baseline), self.area - self.occupied, self.critical, self.wires,
                self.blocks, self.updates)

    def report(self):
        return dict(occupied_chunks=self.occupied, width=self.width, depth=self.depth,
                    envelope=self.area, empty=self.area - self.occupied, ticks=dict(self.ticks),
                    partition_blocks=self.blocks, shell_and_device_wire_placements=self.wires,
                    critical_ticks=self.critical, redstone_updates=self.updates or None)


def beam(groups):
    """Keep the legacy assignment plus competitive swaps, including combined swaps.

    Each group is ordered with its reference first. A sum of individual
    areas deliberately does not claim to be the area of their union.
    """
    if not groups:
        return [()]
    beam = [((), 0, 0, 0, 0)]
    for name in sorted(groups):
        variants = groups[name]
        if not 1 <= len(variants) <= VARIANT_LIMIT:
            raise ValueError("each physical group needs one to four variants")
        expanded = []
        for labels, occupied, area, period, blocks in beam:
            for key, row in variants.items():
                expanded.append((labels + ((name, key),),
                    occupied + row["occupied_horizontal_chunks"],
                    area + row["chunk_width"] * row["chunk_depth"],
                    max(period, row["local_ticks"]), blocks + row["circuit_blocks"]))
        ref = expanded[0]
        def order(item):
            labels, used, extent, ticks, size = item
            return (Fraction(used, ref[1]) + Fraction(extent, ref[2]) +
                    2 * Fraction(max(1, ticks), max(1, ref[3])), size, labels)
        beam = [ref] + sorted(expanded[1:], key=order)[:BEAM_WIDTH-1]
    return [row[0] for row in beam]


def _wired_cost(prepared, footprint, timing):
    if timing.get("static_violations") != []:
        raise ValueError("ineligible static timing")
    report = footprint["computer"]
    profile = timing.get("clock_profile")
    period = timing["nominal_core_period_ticks"]
    if profile and (not profile.get("statically_eligible") or profile["turbo_period_ticks"] != period
                    or profile["normal_period_ticks"] != 2 * period
                    or period < profile["minimum_period_ticks"]):
        raise ValueError("inconsistent clock and workload basis")
    # All variants here are placements of the SAME RTL and firmware.
    # For any fixed number of retired core edges the ratio of times is
    # exactly the ratio of periods. No invented runtime samples.
    shell = prepared.logic.shell.wiring.resources
    outer = prepared.metadata["external_wiring"]
    wire_count = shell["emitted_route_placements"] + outer["emitted_route_placements"]
    blocks = sum(part.circuit_blocks if hasattr(part, "circuit_blocks") else
                 part.manifest()["literal_blocks"] for _, part in prepared.logic.partitions)
    return Cost(report["occupied_horizontal_chunks"], report["chunk_width"], report["chunk_depth"],
                (("normal_period", 2 * period), ("turbo_period", period)), blocks, wire_count,
                profile["minimum_period_ticks"] if profile else 0)


def compare_routes(reference, trials, *, profile, choices):
    """Qualify every competing route. Keep at most one winning route in memory."""
    from .hardware.partition_placement import PlacementError
    from .system_build import DeviceRoutingError
    from .hardware.local_router import ClockCapacityError
    from .component_metrics import component_metrics

    rows = []
    selected = None
    baseline = None
    best = None
    base_capture = None
    for name, connect in trials:
        row = {}
        rows.append(row)
        try:
            result = connect()
        except (PlacementError, ClockCapacityError, DeviceRoutingError) as error:
            row["rejected"] = str(error)[:400]
            continue
        finally:
            # The reference assignment is populated lazily by its own factory.
            row["choices"] = dict(name)
        config, prepared, footprint, timing = result
        if not footprint or not timing:
            raise ValueError("physical comparison requires connected routes and timing")
        if timing.get("static_violations") != []:
            row["rejected"] = "unsafe timing: " + str(timing.get("static_violations"))
            continue
        cost = _wired_cost(prepared, footprint, timing)
        capture = timing.get("clock_profile", {}).get("capture_period_ticks")
        if baseline is None:
            baseline, base_capture = cost, capture
        row.update(cost.report(), capture_period_ticks=capture,
                   score=float(cost.relative(baseline)), shell=prepared.logic.shell.source.get("layout"),
                   memory_across=config["generator"].get("memory_across", False),
                   component_metrics=component_metrics(config,prepared,footprint,timing))
        losses = cost.regressions(baseline)
        if capture != base_capture and (capture is None or base_capture is None or capture > base_capture):
            losses.append("capture_period")
        if losses:
            row["rejected"] = "regression: " + ", ".join(losses)
            continue
        rank = cost.rank(baseline)
        if best is None or rank < best:
            best, selected, winner = rank, result, len(rows) - 1
    if selected is None:
        raise PlacementError("no safe connected placement: " + str(rows))
    config, prepared, footprint, timing = selected
    comparison = dict(format="shamaos-layout-comparison-v1", profile=profile,
        basis="same mapped program and circuit, routed clock periods; no runtime measurements",
        weights=dict(occupied_chunks=0.25, enclosing_area=0.25, ticks=0.5), runtime_verified=False,
        reference=dict(reference), reference_qualified="rejected" not in rows[0],
        selected=winner, trials=rows, components=choices)
    footprint = dict(footprint, optimization=comparison)
    return config, replace(prepared, metadata={**prepared.metadata, "optimization":comparison}), footprint, timing
