"""Physical Normal/Turbo selector in the free corridor behind the STEP island.

The original 17th publication drove both the startup and STEP receivers
through a single repeater. Detach its first eight conductors, keeping their
supports. The following south-facing diode and *all* downstream splitting
and pulse matching stay in place. The pin is now driven by a phase guard.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache

from ..model import Placement, Vec3
from .logic import template_for
from .memory import DUST, SUPPORT, repeater

CELLS = {"speed/guard": ("CLOCK_GUARD", (5900,-28,4660)),
         "speed/inhibit": ("NOR", (5936,-28,4690))}
INPUTS = {"fast_tap": (5900,-27,4660), "phase_tap": (5936,-27,4690),
          "turbo_switch": (5944,-27,4690)}
OUTPUT = (5914, -27, 4660)
JOIN = (6005, -27, 4626)
CUT = frozenset((6005,-27,z) for z in range(4618,4626))
INHIBIT = ((5952,4690),(5952,4692),(5956,4692),(5956,4682),(5908,4682),(5908,4660))
PULSE = ((5914,4660),(5914,4662),(5956,4662),(5956,4626),(6005,4626))


def _wire(corners):
    """Leave each corner as dust. Both endpoints belong to the receiving cells."""
    for i, ((x,z),(end_x,end_z)) in enumerate(zip(corners,corners[1:])):
        dx,dz = (end_x>x)-(end_x<x), (end_z>z)-(end_z<z)
        if abs(dx)+abs(dz)!=1:
            raise ValueError("diagonal or empty clock profile segment")
        length = abs(end_x-x)+abs(end_z-z)
        facing = {(1,0):"east",(-1,0):"west",(0,1):"south",(0,-1):"north"}[dx,dz]
        # Isolate outputs immediately. A diode at the last step into
        # the retained line ensures it sees a strong correct signal.
        for j in range(1, length+1):
            if j == length and i==len(corners)-2:
                continue
            refresh = j < length and (j % 10 == 1 or j == length-1)
            p=Vec3(x+dx*j,-27,z+dz*j)
            yield p.offset(dy=-1), SUPPORT
            yield p, repeater(facing) if refresh else DUST


@lru_cache(maxsize=1)
def states():
    items = {}
    def add(p,state):
        if p in items:
            raise ValueError(f"clock selector has duplicate position {p}")
        items[p]=state
    for kind,origin in CELLS.values():
        for block in template_for(kind).emitter(Vec3(*origin),"speed"):
            add(block.pos,block.block)
    for corners in (INHIBIT,PULSE):
        for point,state in _wire(corners):
            add(point,state)
    if any(items[Vec3(*point)] != DUST for point in (*INPUTS.values(),OUTPUT)):
        raise ValueError("selector lost an exterior contact")
    return tuple(items.items())


NET_BLOCKS = len(states()) - len(CUT)


def extra_blocks(translation, component):
    for p,block in states():
        yield Placement(translation.offset(p.x,p.y,p.z),block,component)


def lead_delays():
    return tuple(sum(block.name=="minecraft:repeater" for _,block in _wire(path))
                 for path in (INHIBIT,PULSE))


def audit_template(rows, palette):
    """Check every replaced block, retained diode and neighboring signal."""
    expected = {**{p:DUST for p in CUT}, JOIN:DUST, (6005,-27,4618):repeater("south"),
                (6005,-27,4627):repeater("south")}
    observed={}
    new = {tuple(vars(p).values()):b for p,b in states()}
    for x,y,z,code in rows:
        here=x,y,z
        if here in expected:
            observed[here]=palette[code]
        if here in new or (5898 <= x <= 6006 and -29<=y<=-25 and 4624<=z<=4694
                           and here not in CUT and here!=JOIN and here!=(6005,-28,4626)
                           and any((x+dx,y+dy,z+dz) in new for dx, dz in ((1,0),(-1,0),(0,1),(0,-1),(0,0))
                                   for dy in (-1,0,1))):
            raise ValueError("clock selector intersects original circuitry")
    if observed!=expected:
        raise ValueError("stale counter connection into the STEP clock tree")
    return Counter(b.name for b in new.values())
