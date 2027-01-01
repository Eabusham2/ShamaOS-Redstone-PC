"""Physical source-register fixture for the CPU bank clock boundary.

A real neighboring folded DFF launches every bit of one 32-bit bus from the
same clock as the bank. Its clock branch samples a balanced slice prefix.
Only this independent measurement fixture includes those extra launch DFFs.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..model import Vec3
from .logic import template_for
from .memory import DUST, repeater
from .register_bank import RegisterBank, _cell
from .routing import iter_stair


@dataclass(frozen=True)
class RegisterLaunchFixture:
    bank: RegisterBank

    @property
    def destination(self):
        return "write_data" if self.bank.local_writes else "incoming[2]"

    @property
    def _source(self):
        return template_for("DFF", narrow=True, packed=True, folded=True)

    def _anchor(self, bit):
        # Output X coincides with the destination. The CPU data pin sits
        # four blocks west of Q and faces the clear southern approach.
        return self.bank.origin.offset(1 if self.bank.local_writes else 4, 8*bit - 1, -24)

    def pins(self, name):
        p = self._source.pins[name]
        return tuple(self._anchor(i).offset(p.x, p.y, p.z) for i in range(self.bank.bits))

    @property
    def input_ports(self):
        inputs = self.bank.input_ports
        del inputs[self.destination]
        inputs["launch_data"] = self.pins("D")
        return inputs

    @property
    def output_ports(self):
        return self.bank.output_ports | {"launched": self.pins("Q"), "launch_clock": self.pins("C")}

    def iter_placements(self):
        yield from self.bank.iter_placements()
        source = self._source
        local = self.bank.local_writes
        # The bank has either eight or thirteen ticks of row fanout after
        # the common prefix. One tick is reserved for the last C buffer.
        delays = dict(zip((-8, -13, -17, -20), (3, 3, 3, 3) if local else (2, 2, 2, 1)))
        for i, (c, q, d) in enumerate(zip(self.pins("C"), self.pins("Q"),
                                         self.bank.input_ports[self.destination], strict=True)):
            yield from source.emitter(self._anchor(i), "launch")
            base = self.bank.origin.offset(dy=8*i)
            for z in range(-7 if local else -6, -21, -1):
                block = repeater("north", delay=delays[z]) if z in delays else DUST
                yield from _cell(base.offset(-5, -3, z), block, "launch-clock")
            yield from iter_stair(base.offset(-5, -3, -21), c.offset(dz=3), axis="x",
                                  signal_forward=True, component="launch-clock")
            yield from _cell(c.offset(dz=2), repeater("north"), "launch-clock")
            yield from _cell(c.offset(dz=1), DUST, "launch-clock")
            for z in range(q.z+1, d.z):
                refresh = z == d.z-1 or not local and z == base.z-14
                yield from _cell(Vec3(q.x, q.y, z), repeater("south") if refresh else DUST, "launch-data")

    def receipt(self, states=None):
        """Read the actual launch C and Q branch programs, including any skew."""
        if states is None:
            states = {}
            for b in self.iter_placements():
                if b.pos in states:
                    raise ValueError(f"launch fixture collision at {b.pos}")
                states[b.pos] = b.block
        bank_clock = self.bank.clock_receipt(states)
        phase = bank_clock["master_lock_ticks"] - 1
        result = []

        def read(point, direction):
            state = states.get(point)
            if state is not None and state.name == "minecraft:redstone_wire":
                return 0
            if state is not None and state.name == "minecraft:repeater":
                delay = int(dict(state.properties)["delay"])
                if state == repeater(direction, delay=delay):
                    return delay
            raise ValueError(f"broken launch branch at {point}")

        for i, (c, q, d) in enumerate(zip(self.pins("C"), self.pins("Q"),
                                         self.bank.input_ports[self.destination], strict=True)):
            base = self.bank.origin.offset(dy=8*i)
            bus = base.offset(dy=-3, dz=-6 if self.bank.local_writes else -5)
            # Subtract one actual local branch from the measured common C
            # phase. The last two torch inversions are part of this branch.
            x = self.bank.pitch + 2
            row = sum(read(bus.offset(dx=j), "east") for j in range(-5, x+1))
            row += sum(read(Vec3(base.x+x, bus.y, z), "south") for z in range(bus.z+1, base.z-1))
            prefix = phase - row - 2
            north = sum(read(Vec3(base.x-5, bus.y, z), "north") for z in range(bus.z-1, base.z-21, -1))
            cross = sum(read(Vec3(base.x-5+j, bus.y+min(3, j), base.z-21), "east")
                        for j in range(c.x - base.x + 6))
            arrival = prefix + north + cross + read(c.offset(dz=2), "north") + read(c.offset(dz=1), "north")
            link = sum(read(Vec3(q.x, q.y, z), "south") for z in range(q.z + 1, d.z))
            if arrival != phase or link != (1 if self.bank.local_writes else 2):
                raise ValueError(f"launch timing changed for {self.destination}[{i}]")
            result.append(dict(index=i, source_clock_ticks=arrival, bank_clock_ticks=phase, link_ticks=link))
        return result


def _parallel_outputs(bank, points, columns, branch_y, pool, boxes, center):
    """Fan Q out at its 32 native bit heights before climbing to the roof.

    Eight registers leave each side at every height. The outer register
    turns first. Lower bits pass underneath and rise beyond the earlier
    turns. Keep the same signal for the debug wall and the SHA reader.
    """
    from collections import Counter
    from .external_router import _VolumeIndex
    from .height_buses import _try_level
    from .shell_columns import _reach

    routes = {}
    volumes = _VolumeIndex(boxes)
    for sign in (-1, 1):
        side = [p for p in points if (p.x < center) == (sign < 0)]
        edge = bank.bounds.min.x if sign < 0 else bank.bounds.max.x
        x = sign * (max(sign * edge, max(sign * a for a in columns.values())) + 3)
        counts = Counter()
        for p in sorted(side, key=lambda p: (-p.y, -sign*p.x)):
            while any(x+i in pool.branch_x for i in (-1, 0, 1)):
                x += 2 * sign
            pool.blocked_wires.discard(p)
            try:
                # These stairs can return north alongside the registers.
                # Check all positions, including other banks' approaches.
                route = _try_level(p, x, branch_y, bank.bounds, p.z-_reach(p,branch_y),
                                   counts[p.y], pool, volumes)
            finally:
                pool.blocked_wires.add(p)
            if route is None:
                raise ValueError(f"no isolated parallel register output for {p}")
            counts[p.y] += 1
            routes[p] = route
            x += 2 * sign
    return routes


def plan_register_prefixes(bank: RegisterBank, *, branch_y: int, pool=None, boxes=None, split=True,
                           parallel=False, compact=False, reuse=False):
    """Reserve every endpoint's complete escape, ahead of any external trunks.

    Reserve the east-facing outputs first. On each face the outermost
    control and Q leads turn first. Work from the highest layer down so
    later taps can pass safely below the previous layer's stair heads.
    """
    from .external_router import _PrefixReservations, _plan_escapes

    if type(branch_y) is not int or not bank.bounds.max.y + 6 <= branch_y <= 315:
        raise ValueError("insufficient headroom above register bank")
    if parallel and not (split and bank.local_writes and bank.centered_clock):
        raise ValueError("parallel outputs require a centered shared-write register file")
    if reuse and not compact:
        raise ValueError("shared register columns need the compact planner")
    if compact and (not parallel or pool is None):
        raise ValueError("compact register exits require the shared reservation pool")
    if compact:
        from .register_leads import compact_register_prefixes
        return compact_register_prefixes(bank, branch_y, pool, boxes if boxes is not None else (bank.bounds,),reuse=reuse)
    access = bank.access_faces()
    points = set(access)
    if pool is None:
        pool = _PrefixReservations(points, bank.iter_placements())
    east = {p for p, face in access.items() if face == ("east",)}
    options = dict(branch_y=branch_y, minimum_y=bank.bounds.min.y, maximum_y=319,
                   endpoint_bounds=dict.fromkeys(points, bank.bounds),
                   obstacle_bounds=(bank.bounds,) if boxes is None else boxes,
                   north_lane_limit=len(points), reservations=pool)
    routes = _plan_escapes(east, access=dict.fromkeys(east, ("edge-east",)), **options)
    runs = {}
    outputs = set(bank.output_ports["debug_registers"]) if parallel else set()
    remaining = points-east-outputs
    if split:
        # Pay the east reader fanout only once. The other buses can
        # climb toward either side and share depth when heading apart.
        ordered = sorted(remaining, key=lambda p:(p.x,p.z,p.y))
        center = bank.origin.x+15*bank.pitch//2-1 if parallel else ordered[(len(points)-1)//2].x
        taken, columns = set(pool.branch_x), {}
        for sign in (-1,1):
            side = [p for p in remaining if (p.x<=center)==(sign<0)]
            last = None
            for p in sorted(side,key=lambda p:(-p.y,-sign*p.x,p.z)):
                rise = abs(branch_y-4-p.y)
                x = p.x + sign*(rise + 2*max(0,(rise-1)//10))
                if last is not None:
                    x = sign*max(sign*x,sign*last+3)
                while any(x+i in taken for i in (-2,-1,0,1,2)):
                    x += sign * 3
                columns[p] = last = x
                taken.add(x)
        options.update(branch_columns=columns, half_pitch=True, compact_faces=True, outward_first=True)
    for face, border in (("north", min(e.escape_z for e in routes.values()) - 12),
                         ("south", bank.bounds.max.z + (45 if parallel else 12))):
        row = [p for p in remaining if access[p] == (face,)]
        for sign in ((-1,1) if split else (1,)):
            side = [p for p in row if not split or (p.x<=center)==(sign<0)]
            start = bank.bounds.min.z-(10 if parallel else 12) if sign<0 and face=="north" else border
            for i,p in enumerate(sorted(side,key=lambda p:(-p.y,-sign*p.x,p.z))):
                runs[p] = abs(p.z-start) + (3 if split else 6)*i
    routes.update(_plan_escapes(remaining, access=access, delivery_runs=runs, **options))
    if parallel:
        routes.update(_parallel_outputs(bank,outputs,columns,branch_y,pool,options["obstacle_bounds"],center))
    if routes.keys() != points or len({e.branch_x for e in routes.values()}) != len(points):
        raise ValueError("incomplete or aliased register escape routes")
    return routes
