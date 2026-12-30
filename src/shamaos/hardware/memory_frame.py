"""Rotate whole bank groups without changing bank numbers or address order."""
from __future__ import annotations

from functools import lru_cache

from .pulse import rotate_block
from ..model import Box, Placement, Vec3


def across(p: Vec3) -> Vec3:
    # Rotate around a chunk corner, including the end block at negative X.
    return Vec3(-p.z - 1, p.y, p.x)


def longitudinal(p: Vec3) -> Vec3:
    return Vec3(p.z, p.y, -p.x - 1)


def across_box(box: Box) -> Box:
    return Box(Vec3(-box.max.z-1, box.min.y, box.min.x),
               Vec3(-box.min.z-1, box.max.y, box.max.x))


def across_chunks(chunks):
    return {(-z-1, x) for x,z in chunks}


@lru_cache(maxsize=512)
def _turned(block):
    return rotate_block(block, 1)


def across_blocks(placements):
    for p in placements:
        yield Placement(across(p.pos), _turned(p.block), p.component)


def across_ports(ports):
    """Map every tap, including the individual read bus on each bank."""
    def turn(value):
        return across(value) if isinstance(value, Vec3) else tuple(map(turn, value))
    return type(ports)(**{name: turn(value) for name, value in vars(ports).items()})


def cell_position(origin, bank, row, bit, *, turned):
    x, z = 2 + bit*bank.bit_pitch, 3 + row*bank.word_pitch + bank.bit_z_offset(bit)
    return origin.offset(-z, bank.cell_y, x) if turned else origin.offset(x, bank.cell_y, z)
