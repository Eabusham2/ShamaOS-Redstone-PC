"""Conservative height slices of a verified physical component.

The shape is derived in-process from the sealed circuit. No external shape
file can turn a solid obstacle into available space. Aggregate straight
wires as whole spans instead of walking millions of repeated dust blocks.
"""
from __future__ import annotations

from .packed_parent_union import _AxisWire, _TrunkWire, _tile_inventory
from ..model import Box, Vec3


def _merge_cells(boxes):
    """Join only complete coincident faces. No missing corner is filled."""
    from collections import defaultdict
    for axis in (1, 2, 0):
        groups = defaultdict(list)
        for block in boxes:
            coords = ((block.min.x,block.max.x), (block.min.y,block.max.y), (block.min.z,block.max.z))
            groups[coords[:axis]+coords[axis+1:]].append(coords[axis])
        result = []
        for other, spans in sorted(groups.items()):
            def emit(a, b):
                spans = other[:axis] + ((a,b),) + other[axis:]
                lo,hi = zip(*spans,strict=True)
                result.append(Box(Vec3(*lo),Vec3(*hi)))
            ordered = sorted(spans)
            start, end = ordered[0]
            for a, b in ordered[1:]:
                if a <= end:
                    raise ValueError("circuit cover contains intersecting cells")
                if a > end+1:
                    emit(start, end)
                    start = a
                end = b
            emit(start, end)
        boxes = result
    return tuple(boxes)


class _Pockets:
    """Clip occupied spans in all three axes, retaining a common terminal face.

    A path may pass through several cells. Intersect the whole axis run
    with each cell so the interior of a long connecting wire is protected
    even if both ends are far outside a cavity. At the south edge reserve
    the full contact face to keep the approach to every tap unobstructed.
    """
    def __init__(self, box):
        self.box = box
        self.cells = {}
        self.pitch = (max(16,(box.size.x+3)//4), max(4,(box.size.y+15)//16),
                      max(16,(box.size.z+2)//3))

    def include(self, x0,y0,z0,x1,y1,z1):
        x,y,z = self.box.min.x,self.box.min.y,self.box.min.z
        px,py,pz = self.pitch
        z1 = min(z1,self.box.max.z-2)
        if z0 > z1:
            return
        for i in range((x0-x)//px,(x1-x)//px+1):
            a, b = max(x0,x+i*px),min(x1,x+(i+1)*px-1)
            for j in range((y0-y)//py,(y1-y)//py+1):
                c, d = max(y0,y+j*py),min(y1,y+(j+1)*py-1)
                for k in range((z0-z)//pz,(z1-z)//pz+1):
                    e, f = max(z0,z+k*pz),min(z1,z+(k+1)*pz-1)
                    old = self.cells.get((i,j,k))
                    if old is None:
                        self.cells[i,j,k] = (a,c,e,b,d,f)
                    else:
                        self.cells[i,j,k] = (min(a,old[0]),min(c,old[1]),min(e,old[2]),
                                             max(b,old[3]),max(d,old[4]),max(f,old[5]))

    def finish(self):
        bounds = self.box
        face = Box(Vec3(bounds.min.x,bounds.min.y,max(bounds.min.z,bounds.max.z-1)),bounds.max)
        leaves = [Box(Vec3(*v[:3]),Vec3(*v[3:])) for v in self.cells.values()]
        return (*_merge_cells(leaves), face)


def volume(boxes):
    return sum(b.size.x*b.size.y*b.size.z for b in boxes)


def profile_boxes(root, *, pockets=False):
    """Cover every child, route, landing and support. Optionally cut out 3D gaps."""
    box = root.bounds
    if not root.children or box.size.y < 8:
        return (box,)
    floor = box.min.y
    pitch = (box.size.y + 7) // 8
    slabs = {}
    detail = _Pockets(box) if pockets else None

    def include(x0, y0, z0, x1, y1, z1):
        if (x0 < box.min.x or x1 > box.max.x or y0 < floor or y1 > box.max.y
                or z0 < box.min.z or z1 > box.max.z):
            raise ValueError("section outside verified component bounds")
        if detail is not None:
            detail.include(x0,y0,z0,x1,y1,z1)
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
    visit(root, 3 if pockets else 2)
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
    if detail is not None:
        pieces = detail.finish()
        if volume(pieces) < volume(result):
            return pieces
    return tuple(result)


def padded(box, margin=2):
    return Box(box.min.offset(-margin,-margin,-margin), box.max.offset(margin,margin,margin))


def isolated(a, b):
    """Protect two blocks around each occupied band, including climbing dust."""
    return all(not padded(left).intersects(right) for left in a for right in b)
