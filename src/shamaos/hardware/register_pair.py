"""Physical feedback pairs for bounded register rows.

The mapped selector and DFF remain separate cells. The DFF returns Q behind
the selector so both short data connections can run through one diode each.
An optional aligned export stays a second arm of the very same Q signal.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial

from ..model import Vec3
from .external_router import _Escape, _PrefixReservations, _wire_x
from .logic import _folded_select, _register, normalize_cell_type
from .memory import SUPPORT


# X position of the Y output. AO21 and AO22 need a deeper return.
_KINDS = {"MUX": 6, "NMUX": 6, "AO21": 7, "AO22": 8, "NAND": 4}
_RETURN = {f"return{width}" for width in _KINDS.values()} | {"return10"}


@dataclass(frozen=True)
class _Pair:
    register: str
    selector: str
    kind: str
    feedback: str | None = None
    first_nand: str | None = None
    join_pin: str | None = None

    @property
    def return_pose(self):
        return "return10" if self.first_nand else f"return{_KINDS[self.kind]}"


def _emit_return(origin, component, *, distance, back):
    yield from _register(origin.offset(dx=distance), component, clock=2, output=-distance, back=back)


def pair_template(source, pose):
    """Use only the validated return lengths and select-polarity reversal."""
    kind = normalize_cell_type(source.cell_type)
    if pose in _RETURN and kind == "DFF":
        distance = int(pose.removeprefix("return")) + 4
        back = 10 if distance in (11, 12) else 8
        return replace(source, width=distance+3, depth=back+1,
                       pins={"Q": Vec3(0, 1, 0), "D": Vec3(distance, 1, 0), "C": Vec3(distance+2, 1, 0)},
                       emitter=partial(_emit_return, distance=distance, back=back))
    if pose == "reverse-data" and kind in ("MUX", "NMUX"):
        # Swap the two product masks with the data contacts. Swapping
        # the data pins alone would implement the opposite select.
        pins = source.pins
        return replace(source, pins={**pins, "A": pins["B"], "B": pins["A"]},
                       emitter=partial(_folded_select, invert=kind == "NMUX", reverse=True))
    raise ValueError("invalid register feedback template")


def _pairs(physical, clocks):
    """Find private Y->D feeds and, where possible, a local Q->A/B arm."""
    kinds = {name: normalize_cell_type(kind) for name, kind in physical.cell_types.items()}
    by_q = {net.source.name: net for net in physical.nets if net.source.pin == "Q"}
    # Sequential lowering uses two product NANDs and a final NAND.
    # Only the product carrying old Q belongs inside the DFF's return.
    private = {n.source.name: n.sinks[0] for n in physical.nets
               if n.source.pin == "Y" and len(n.sinks) == 1 and n.bit not in clocks}
    for net in physical.nets:
        gate = net.source.name
        if (net.bit in clocks or net.source.pin != "Y" or kinds.get(gate) not in _KINDS
                or len(net.sinks) != 1 or net.sinks[0].pin != "D"):
            continue
        reg = net.sinks[0].name
        output = by_q.get(reg)
        if kinds.get(reg) != "DFF":
            continue
        pair = _Pair(reg, gate, kinds[gate])
        if output is not None and output.bit not in clocks:
            local = [p for p in output.sinks if not p.name.startswith("port:")]
            if len(local) == 1 and len(output.sinks) <= 2 and local[0].pin in ("A", "B"):
                tap = local[0]
                join = private.get(tap.name)
                if tap.name == gate:
                    pair = replace(pair, feedback=tap.pin)
                elif (kinds.get(tap.name) == kinds[gate] == "NAND" and join is not None
                      and join.name == gate and join.pin in ("A", "B")):
                    pair = replace(pair, feedback=tap.pin, first_nand=tap.name, join_pin=join.pin)
        yield pair


def pair_trials(physical, clocks):
    """Keep an independent forward-only trial if a return cannot align."""
    candidates = list(_pairs(physical, clocks))
    if any(p.feedback for p in candidates):
        yield "feedback"
    if candidates:
        yield "forward"


def arrange(physical, order, clocks, mode):
    """Plan disjoint DFF returns and move all endpoint and constant identities."""
    if not (physical.packed_cells and physical.folded_registers and physical.folded_gates):
        raise ValueError("paired register rows require the folded gate geometry")
    if physical.cell_poses:
        raise ValueError("register feedback trial needs an unmodified source row")
    if mode not in ("feedback", "forward"):
        raise ValueError("unknown register pair trial")
    poses, owners, groups = {}, {}, {}
    for pair in _pairs(physical, clocks):
        reg, gate = pair.register, pair.selector
        if not pair.feedback or mode == "forward":
            groups[reg] = (gate, reg)
            continue
        poses[reg] = pair.return_pose
        if pair.first_nand:
            groups[reg] = (reg, pair.first_nand, gate)
            owners[pair.first_nand] = reg, 2
            owners[gate] = reg, 8
            if pair.join_pin == "B":
                poses[gate] = "FBA"
        else:
            groups[reg] = (reg, gate)
            owners[gate] = reg, 2
        if pair.feedback == "B":
            poses[pair.first_nand or gate] = {"AO21": "FBAC", "AO22": "FBACD",
                                             "NAND": "FBA"}.get(pair.kind, "reverse-data")
    if not groups or mode == "feedback" and not owners:
        raise ValueError("no eligible register feedback connection")
    result = replace(physical, cell_poses=poses)
    moves = {}
    for name in poses:
        base = physical.cell_origins[name]
        before, after = physical.cell_template(name), result.cell_template(name)
        for pin, p in before.pins.items():
            q = after.pins[pin]
            moves[base.offset(p.x, p.y, p.z)] = base.offset(q.x, q.y, q.z)

    def moved(pin):
        return replace(pin, pos=moves.get(pin.pos, pin.pos))

    result = replace(result, constant_high=tuple(moves.get(p, p) for p in physical.constant_high),
                     nets=tuple(replace(n, source=moved(n.source), sinks=tuple(map(moved, n.sinks)))
                                for n in physical.nets))
    anchor = {name: reg for reg, group in groups.items() for name in group}
    units = dict.fromkeys(anchor.get(name, name) for name in order)
    sequence = [cell for name in units for cell in groups.get(name, (name,))]
    if len(sequence) != len(order) or set(sequence) != set(order):
        raise ValueError("register pairing changed the mapped cell inventory")
    return result, sequence, owners


def is_pair_route(physical, net):
    if net.source.pin == "Q" and physical.cell_poses.get(net.source.name) in _RETURN:
        return True
    if len(net.sinks) != 1 or net.sinks[0].pin != "D":
        return False
    src, dest = net.source, net.sinks[0]
    return (src.pin == "Y" and dest.pos == src.pos.offset(dx=2)
            and normalize_cell_type(physical.cell_types.get(src.name, "")) in _KINDS
            and normalize_cell_type(physical.cell_types.get(dest.name, "")) == "DFF")


def _arms(physical, net):
    """Reconstruct each directed arm from named, literal pins rather than order."""
    from .local_router import _direct_blocks
    src = net.source
    feedback = src.pin == "Q"
    internal = [pin for pin in net.sinks if pin.name in physical.cell_types]
    if (not is_pair_route(physical, net) or len(internal) != 1 or len(net.sinks) > 2
            or not src.is_source or any(p.is_source for p in net.sinks)):
        raise ValueError("unexpected register feedback fanout")
    tap, = internal
    reg, gate = (src, tap) if feedback else (tap, src)
    kind = normalize_cell_type(physical.cell_types[gate.name])
    if (not physical.packed_cells or not physical.folded_registers or not physical.folded_gates
            or kind not in _KINDS or gate.pin not in (("A", "B") if feedback else ("Y",))
            or tap.pos != src.pos.offset(dx=2)):
        raise ValueError("inconsistent register feedback geometry")
    if feedback or physical.cell_poses.get(reg.name) in _RETURN:
        pose = physical.cell_poses.get(reg.name)
        double = pose == "return10" and kind == "NAND"
        if (not double and pose != f"return{_KINDS[kind]}" or
                physical.cell_origins[gate.name] != physical.cell_origins[reg.name].offset(
                    dx=8 if double and not feedback else 2)):
            raise ValueError("inconsistent register return position")
    for pin in (src, tap):
        offset = physical.cell_template(pin.name).pins[pin.pin]
        if pin.pos != physical.cell_origins[pin.name].offset(offset.x, offset.y, offset.z):
            raise ValueError("register feedback moved a mapped pin")

    name = f"local-tile:net-{net.bit}"
    a, b = src.pos, tap.pos
    escapes = {p: _Escape(p, p.z, q.x, branch_direction=0) for p, q in ((a, b), (b, a))}
    arms = {}
    for sink in net.sinks:
        if sink == tap:
            arms[sink] = tuple(_wire_x(a, b, signal_forward=True, component=name))
        else:
            p = sink.pos
            if (not feedback or not sink.name.startswith("port:") or p not in physical.output_ports.get(sink.pin, ())
                    or (a.x, a.y) != (p.x, p.y) or not 6 <= p.z-a.z <= 512):
                raise ValueError("unaligned or invalid register Q export")
            escapes[p] = _Escape(p, a.z, p.x, branch_direction=0)
            arms[sink] = tuple(_direct_blocks(replace(net, sinks=(sink,))))
    return escapes, arms


def paired_arms(tile, net):
    escapes, arms = _arms(tile.physical, net)
    if (net.bit in tile.tracks or any(tile.escapes.get(pin) != value for pin, value in escapes.items())
            or any(p.pos in tile.overrides for arm in arms.values() for p in arm)):
        raise ValueError("register handoff has a changed escape, track or override")
    return arms


def reserve_pairs(physical, native, clocks):
    """Reserve both arms before allowing the normal router to approach them."""
    from .parent_density import gate_handoffs

    pins = [p.pos for net in physical.nets for p in (net.source, *net.sinks)]
    if len(pins) != len(set(pins)):
        raise ValueError("register pair contacts cannot alias")
    reservations = _PrefixReservations(pins, native)
    direct, pending = {}, []
    for net in physical.nets:
        if not is_pair_route(physical, net):
            pending.append(net)
            continue
        if net.bit in clocks:
            raise ValueError("a register feedback wire cannot be a clock")
        escapes, arms = _arms(physical, net)
        wires = reservations.blocked_wires
        for point in escapes:
            wires.discard(point)
        blocks = [block for arm in arms.values() for block in arm]
        for block in blocks:
            point = block.pos
            if point in escapes or block.block == SUPPORT:
                continue
            if (wires.nearby(point) or point in reservations.placed
                    or reservations.placed.get(point.offset(dy=-1)) not in (None, SUPPORT)):
                raise ValueError("register pair occupies another wire's clearance")
        wires.update(block.pos for block in blocks if block.block != SUPPORT)
        native.extend(blocks)
        direct.update(escapes)
    others, remaining = gate_handoffs(replace(physical, nets=tuple(pending)), native, clocks)
    return direct | others, remaining


def validate_feedback(physical):
    """A packed register pose must still own both original direct arms."""
    paired = {name for name, pose in physical.cell_poses.items() if pose in _RETURN}
    reversed_gates = {name for name, pose in physical.cell_poses.items() if pose == "reverse-data"}
    if not paired and not reversed_gates:
        return
    valid = {p.register: p.selector for p in _pairs(physical, ())
             if p.feedback and physical.cell_poses.get(p.register) == p.return_pose}
    if paired != valid.keys() or not reversed_gates.issubset(valid.values()):
        raise ValueError("incomplete paired register inventory")
    sources = paired | set(valid.values())
    for net in physical.nets:
        if net.source.name in sources:
            _arms(physical, net)
