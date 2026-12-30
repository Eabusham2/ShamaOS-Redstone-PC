"""Conservative height slices of a verified physical component.

The shape is derived in-process from the sealed circuit. No external shape
file can turn a solid obstacle into available space. Aggregate straight
wires as whole spans instead of walking millions of repeated dust blocks.
"""
from __future__ import annotations

from .packed_parent_union import _AxisWire, _TrunkWire, _tile_inventory
from ..model import Box, Vec3


def profile_boxes(root):
    """Cover every child, route, landing and support with at most eight slabs."""
    box = root.bounds
    if not root.children or box.size.y < 8:
        return (box,)
    floor = box.min.y
    pitch = (box.size.y + 7) // 8
    slabs = {}

    def include(x0, y0, z0, x1, y1, z1):
        if (x0 < box.min.x or x1 > box.max.x or y0 < floor or y1 > box.max.y
                or z0 < box.min.z or z1 > box.max.z):
            raise ValueError("section outside verified component bounds")
        for i in range((y0-floor)//pitch, (y1-floor)//pitch+1):
            if i not in slabs:
                slabs[i] = (x0, z0, x1, z1)
            else:
                a, b, c, d = slabs[i]
                slabs[i] = min(a,x0), min(b,z0), max(c,x1), max(d,z1)

    def visit(node, depth):
        if depth == 0 or not node.children:
            a, b = node.bounds.min, node.bounds.max
            include(a.x,a.y,a.z,b.x,b.y,b.z)
            return
        for child in node.children:
            visit(child, depth-1)
        for tile in (*node.modules.values(), *node.facade_modules.values()):
            for part in _tile_inventory(tile):
                if isinstance(part, _AxisWire):
                    p = part.start
                    origin, _, _, step, start, end, _ = part.parameters()
                    if start > end:
                        continue
                    a, b = sorted((origin + step*start, origin + step*end))
                    if part.axis == "x":
                        include(a,p.y-1,p.z,b,p.y,p.z)
                    else:
                        include(p.x,p.y-1,a,p.x,p.y,b)
                elif isinstance(part, _TrunkWire):
                    p = part.source
                    a, b, _ = part.parameters()
                    include(a,p.y-1,p.z,b,p.y,p.z)
                else:
                    p = part.pos
                    include(p.x,p.y,p.z,p.x,p.y,p.z)

    # Branches on the top two levels tend to reach over much shorter
    # siblings. Below them the original closed child box stays protected.
    visit(root, 2)
    result = []
    for i, (left,north,right,south) in sorted(slabs.items()):
        start = floor + pitch*i
        end = min(box.max.y, start+pitch-1)
        if result:
            old = result[-1]
            if (old.max.y+1==start and (old.min.x,old.min.z,old.max.x,old.max.z)==(left,north,right,south)):
                start = old.min.y
                result.pop()
        result.append(Box(Vec3(left,start,north), Vec3(right,end,south)))
    if not result:
        raise ValueError("empty physical component outline")
    return tuple(result)


def padded(box, margin=2):
    return Box(box.min.offset(-margin,-margin,-margin), box.max.offset(margin,margin,margin))


def isolated(a, b):
    """Protect two blocks around each occupied band, including climbing dust."""
    return all(not padded(left).intersects(right) for left in a for right in b)
