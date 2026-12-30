"""Shorten the main buses with a floorplan built around the CPU contact groups.

The processor has a long electrically quiet span between the execution
ports at one end and status/stack ports at the other. Put the low clock
counter in this span, then face the GPU and input contacts toward the
device strip. Keep the two-sided stack decoders outside the CPU ramps.
These are routing proposals, never a shortcut around the component,
timing, keepout or final device checks.
"""
from __future__ import annotations

from dataclasses import replace
from itertools import combinations

from .compact_placement import _translate
from .hardware.clock_control import ClockControlPartition
from .model import Vec3


_REQUIRED = frozenset("u_" + name for name in (
    "cpu", "gpu", "call_stack", "data_stack", "input", "input_capture",
    "gpu_queue_0", "gpu_queue_1", "gpu_queue_2", "gpu_queue_3", "panel_pulse",
    "display_bridge", "vram", "ram", "flash", "cache", "clock_control",
    "shell_logic", "panel_sample"))


def _positions(parts, minimum_y, *, video_west=False, inset=False):
    """Block offsets relative to the bus center, with fronts specified at Z.

    These lane starts were selected with the complete mapped pin vectors.
    Tier heights, bank widths, rear clearance and the precise origin move
    with each template. A different cut can make a lane unusable.
    """
    poses = {}
    shared = "u_registers" in parts

    def place(label, x, z, lift=0):
        name = "u_" + label
        size = parts[name].bounds.size
        poses[name] = Vec3(x, minimum_y + lift, z - size.z + 1)
        return size

    def stack(first, second, x, z):
        below = place(first, x, z)
        above = place(second, x, z, below.y + 2)
        return x + max(below.x, above.x) + 4

    # Narrow, independently routed front bank. The position of the GPU
    # determines the location of its four private command banks.
    gpu_x = -8030 if video_west else -4096
    gpu = place("gpu", gpu_x, -40)
    queue_x = gpu_x - (592 if video_west else 614)
    middle = stack("gpu_queue_0", "gpu_queue_1", queue_x, -40)
    stack("gpu_queue_2", "gpu_queue_3", middle, -40)
    if video_west:
        stack("call_stack", "data_stack", gpu_x-1290, -476)
    elif shared:
        stack("call_stack", "data_stack", max(gpu_x + gpu.x + 19, 9110), -800)
    else:
        stack("call_stack", "data_stack", -16800, 0)

    # Avoid sending controller and keyboard return leads across the command banks.
    fifo_x = gpu_x + gpu.x + 47 if video_west else -11720
    place("input", fifo_x, -1100)
    capture = place("input_capture", fifo_x, -144)
    place("panel_sample", fifo_x + 1020, -144, capture.y + 2)
    place("panel_pulse", fifo_x + 4660, -144, 84)
    place("display_bridge", 5930 if video_west else 4660, 840 if video_west else 730)
    place("shell_logic", -120 if inset else 0, 780)
    if video_west:
        place("vram", -4700, 1340)
    elif inset:
        place("vram", -6950, 900)
    else:
        place("vram", -6450, 1250 if shared else 1420)
    place("cache", -14900, 0)
    place("ram", -14300, 0)
    place("flash", -13450, 0)
    if shared:
        if video_west:
            place("registers", -11280, 800)
        elif inset:
            place("registers", -9100, 1070)
        else:
            place("registers", -9700, 1350)

    # The tall western clock tower stays beside the FIFO. The eastern arm
    # needs only the counter's own low outlet and feedback keepouts.
    clock_front = min(-3060, -40 - gpu.z - 114)
    clock = place("clock_control", -11700, clock_front)
    clearance = (940 if inset else 160) if shared else 2100
    place("cpu", -16000 if shared else -19700, clock_front-clock.z+1-clearance)
    return poses


def controller_bands(parts, *, center, minimum_y, roof, layouts=None):
    if (set(parts) - {"u_registers"} != _REQUIRED
            or type(parts["u_clock_control"]) is not ClockControlPartition):
        return
    base = dict(parts)
    base["u_clock_control"] = replace(parts["u_clock_control"], share_counter_space=True)
    designs = [("tight-bus", {})]
    if "u_registers" in parts:
        designs.extend((("tight-bus-inset", dict(inset=True)), ("tight-bus-video", dict(video_west=True))))
    for label, options in designs:
        if layouts is not None and label not in layouts:
            continue
        targets = _positions(parts, minimum_y, **options)
        if any(targets[k].y + p.bounds.size.y - 1 > min(roof, p.maximum_y)
               for k, p in parts.items()):
            continue
        shifts = {k: Vec3(center.x + pos.x - base[k].bounds.min.x,
                          pos.y - base[k].bounds.min.y, center.z + pos.z - base[k].bounds.min.z)
                  for k, pos in targets.items()}
        group = _translate(base, shifts)
        def boxes(part):
            return part.collision_boxes if part is group["u_clock_control"] else (part.bounds,)
        if not any(a.intersects(b) for left,right in combinations(group.values(), 2)
                   for a in boxes(left) for b in boxes(right)):
            yield label, group
