"""Read each register bit on its own south face, beside the existing Q lead."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace

from .memory import SUPPORT, repeater
from .register_partition import RegisterPartition
from .routing import _wire_for_point
from ..model import BlockState, Box, Placement


_FIELD = "debug_registers"
_WIDTH = 16 * 32
_REMOTE = frozenset((*range(32, 352), *range(480, 512)))
_LAMP = BlockState.of("minecraft:redstone_lamp", lit="false")


@dataclass(frozen=True)
class PanelRegisters(RegisterPartition):
    """The full 16-column, 32-level readout lies inside the register envelope.

    A lateral tap on each Q feeds one lamp. The added diode points away
    from Q. The original output driver stays in the same place, including
    the isolated low contact on the R0 column.
    """

    @property
    def panel_ports(self):
        return tuple(p.offset(dx=1) for p in self.output_ports[_FIELD])

    @property
    def panel_lamps(self):
        return tuple(p.offset(dx=6, dy=3) for p in self.output_ports[_FIELD])

    def lead_layout(self):
        """Keep the turn spacing on every register level, even at local-only pins."""
        return super().access_faces()

    @staticmethod
    def front_turn_gaps(pool, level):
        """Keep spare turn columns in a split three-block exterior pin strip.

        The west and east strips retain their original slot coordinates.
        When their two largest interior gaps match the full readout width,
        leave that space open during the CPU column sweep. The empty
        columns have no routes, placements, timing or footprint. A strip
        without this layout follows ordinary nearest-column assignment.
        """
        slots = sorted({p.x+2 for p in pool.terminals if p.y==level-6 and p.x+2 in pool.branch_x})
        gaps = sorted(((b-a,a,b) for a,b in zip(slots,slots[1:])
                       if (b-a)%3==0 and b-a>3),reverse=True)[:2]
        if len(gaps)!=2 or sum(span//3-1 for span,_,_ in gaps)!=_WIDTH:
            return ()
        return tuple(x for _,a,b in gaps for x in range(a+3,b,3)
                     if all(x+dx not in pool.branch_x for dx in (-1,0,1)))

    def access_faces(self):
        # Every Q physically remains. Only those consumed by the CPU need
        # a branch to the motherboard. The others terminate at the lamp.
        access = super().access_faces()
        for i, terminal in enumerate(self.output_ports[_FIELD]):
            if i not in _REMOTE:
                del access[terminal]
        return access

    def iter_panel(self, component="register"):
        name = f"{component}:{_FIELD}"
        for q in self.output_ports[_FIELD]:
            points = [q, q.offset(dx=1), q.offset(2,1), q.offset(3,2), q.offset(4,3)]
            for i in range(1, len(points)):
                yield Placement(points[i].offset(dy=-1), SUPPORT, name)
                yield Placement(points[i], _wire_for_point(points,i), name)
            yield Placement(q.offset(5,2), SUPPORT, name)
            yield Placement(q.offset(5,3), repeater("east"), name)
            yield Placement(q.offset(6,3), _LAMP, name)

    def iter_placements(self, component="register"):
        yield from super().iter_placements(component)
        yield from self.iter_panel(component)

    @property
    def viewing_lanes(self):
        """Leave a three-block-high flight aisle south of every bit row."""
        return tuple(Box(p.offset(-1,-1,1),p.offset(121,1,96)) for p in self.panel_lamps[:32])

    def routing_interfaces(self):
        interface = super().routing_interfaces()
        return replace(interface, obstacles=(*interface.obstacles, *self.iter_panel()),
                       obstacle_bounds=(*interface.obstacle_bounds,*self.viewing_lanes))

    def add_footprint(self, footprint):
        super().add_footprint(footprint)
        for point in self.output_ports[_FIELD][::32]:
            for dx in range(1,7):
                footprint.point(point.x+dx,point.z)

    @property
    def circuit_blocks(self):
        return super().circuit_blocks + 11*_WIDTH

    def panel_manifest(self):
        lamps = self.panel_lamps
        return dict(field=_FIELD, columns=16, rows=32, order="32*register+bit", face="south",
                    register_step=[8,0,0], bit_step=[0,8,0], first_port=asdict(self.panel_ports[0]),
                    first_lamp=asdict(lamps[0]), last_lamp=asdict(lamps[-1]),
                    viewing_eye=asdict(lamps[0].offset(60,0,86)), viewing_step=[0,8,0],
                    viewing_direction="north", viewing_depth=96,
                    lamps=len(lamps), local_only=_WIDTH-len(_REMOTE), cpu_taps=len(_REMOTE),
                    literal_blocks=11*_WIDTH, wire_steps=6*_WIDTH, repeaters=_WIDTH)

    def manifest(self):
        return {**super().manifest(), "register_panel": self.panel_manifest()}


def with_register_panel(bank):
    """Keep translation, physical CPU pins and register timing unchanged."""
    if not isinstance(bank, RegisterPartition):
        raise ValueError("the local readout requires the complete matched register partition")
    return PanelRegisters(bank.origin, bank.bits, bank.local_writes, bank.centered_clock,
                          bank.surface_y, bank.maximum_y)


def bind_register_panel(physical, bank, cpu):
    """Transfer ownership of each checked exterior sink to the matching Q tap.

    Call after the original shell has been bound and before front slot
    assignment. Preserve all other endpoints and the exact CPU arm on
    every shared net. Never infer a missing or reordered public contact.
    """
    if not isinstance(bank, PanelRegisters):
        raise ValueError("missing physical register readout")
    outputs = physical.output_ports.copy()
    pins = tuple(outputs.pop(_FIELD, ()))
    if len(pins)!=_WIDTH or len(set(pins))!=_WIDTH:
        raise ValueError("register readout needs all 512 distinct exterior contacts")
    if set(pins).intersection(physical.north_constant_high):
        raise ValueError("an exterior register contact is tied high")
    cpu_inputs = cpu.input_ports
    if (len(cpu_inputs.get("rf_operands",()))!=320 or len(cpu_inputs.get("rf_r15",()))!=32
            or len(set(cpu_inputs["rf_operands"]) | set(cpu_inputs["rf_r15"]))!=len(_REMOTE)):
        raise ValueError("invalid register operand or R15 contacts")
    sources = bank.output_ports[_FIELD]
    by_source = {q:i for i,q in enumerate(sources)}
    seen = set()
    nets = []
    for net in physical.nets:
        source = net.source
        panel = [p for p in net.sinks if p.pin==_FIELD or p.name.startswith(f"port:{_FIELD}[")]
        if not panel and source.pin!=_FIELD and not (
                source.pos in by_source and source.name.startswith("macro:u_registers[")):
            nets.append(net)
            continue
        i = by_source.get(source.pos)
        if (i is None or i in seen or source.pin!=_FIELD or not source.is_source
                or source.name!=f"macro:u_registers[{i}]" or len(panel)!=1):
            raise ValueError("invalid or repeated register readout source")
        seen.add(i)
        terminal, = panel
        if (terminal.is_source or terminal.pin!=_FIELD or terminal.name!=f"port:{_FIELD}[{i}]"
                or terminal.pos!=pins[i]):
            raise ValueError("register readout changes the physical bit order")
        rest = tuple(p for p in net.sinks if p is not terminal)
        if i in _REMOTE:
            pin, offset = ("rf_operands", i-32) if i<352 else ("rf_r15", i-480)
            if (len(rest)!=1 or rest[0].is_source or rest[0].pin!=pin
                    or rest[0].name!=f"macro:u_cpu[{offset}]" or rest[0].pos!=cpu_inputs[pin][offset]):
                raise ValueError("invalid register operand or R15 receiver")
            nets.append(replace(net, sinks=rest))
        elif rest:
            raise ValueError("unexpected nonlocal register receiver")
    if len(seen)!=_WIDTH:
        raise ValueError("incomplete register readout wiring")
    return replace(physical, nets=tuple(nets), output_ports=outputs)
