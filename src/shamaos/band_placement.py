"""Pack complete stacks in rows bounded by the widest component or prior layout."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache

from .compact_placement import SIDE_GAP
from .fold_placement import _distance


def _arrange(rows, widths, depths, clearance):
    """Center each row. The local gate row is first and its front stays fixed."""
    width = max(sum(widths[i] + SIDE_GAP for i in row) - SIDE_GAP for row in rows)
    x, z = [0] * len(widths), [0] * len(widths)
    depth = 0
    for row in rows:
        left = (width - sum(widths[i] + SIDE_GAP for i in row) + SIDE_GAP) // 2
        for i in row:
            x[i] = left + widths[i] // 2
            z[i] = depth + clearance[i]
            left += widths[i] + SIDE_GAP
        depth += max(depths[i] for i in row)
    return width, depth, x, z


def _seed(order, limit, widths, loads):
    """Place each stack in the tightest remaining row with room for its gap."""
    rows, used = [], []
    for i in order:
        choices = (r for r, size in enumerate(used) if size + widths[i] + SIDE_GAP <= limit)
        index = max(choices, key=used.__getitem__, default=len(rows))
        if index == len(rows):
            rows.append([])
            used.append(-SIDE_GAP)
        rows[index].append(i)
        used[index] += widths[i] + SIDE_GAP
    rows.sort(key=lambda row: (-1 not in row, -sum(loads[i] for i in row)))
    return tuple(map(tuple, rows))


def _neighbors(rows):
    """Exchange complete stacks, reinsert a stack or swap two rear rows."""
    tmp = list(map(list, rows))
    positions = [(r, i) for r, row in enumerate(rows) for i in range(len(row))]

    def aligned():
        # A move may also move the local gate. Keep that row at the front.
        return tuple(sorted((tuple(row) for row in tmp if row), key=lambda row: -1 not in row))

    for index, (r, i) in enumerate(positions):
        row = tmp[r]
        for j in range(len(row)):
            if j != i:
                row.insert(j, row.pop(i))
                yield tuple(map(tuple, tmp))
                row.insert(i, row.pop(j))
        for h, j in positions[index+1:]:
            if h != r:
                row[i], tmp[h][j] = tmp[h][j], row[i]
                yield aligned()
                row[i], tmp[h][j] = tmp[h][j], row[i]
        value = row.pop(i)
        for h, target in enumerate(tmp):
            if h != r:
                for j in range(len(target)+1):
                    target.insert(j, value)
                    yield aligned()
                    target.pop(j)
        row.insert(i, value)
    for r in range(1, len(rows)):
        for h in range(r+1, len(rows)):
            tmp[r], tmp[h] = tmp[h], tmp[r]
            yield tuple(map(tuple, tmp))
            tmp[r], tmp[h] = tmp[h], tmp[r]


def _improve(seed, limit, area_limit, geometry, paths):
    # Rank moves with the centers of each group. Collapse identical bus
    # paths here only. The final comparison uses every true terminal.
    @lru_cache(maxsize=4096)
    def rank(rows):
        width, depth, x, z = _arrange(rows, *geometry)
        area = width * depth
        if width > limit or area > area_limit:
            return 1, max(width * area_limit, area * limit)
        length = 0
        for ends, copies in paths.items():
            if len(ends) == 2:
                (i, a), (j, b) = ends
                length += copies * (abs(x[i]-x[j]) + (z[j]-z[i]) * (a if z[j] > z[i] else -b))
            else:
                xs = [x[i] for i, _ in ends]
                north = max(z[i] for i, _ in ends)
                length += copies * (max(xs)-min(xs) + sum((north-z[i])*n for i, n in ends))
        return 0, area * length

    current = seed
    for _ in range(10):
        candidate = min(_neighbors(current), key=rank, default=current)
        if rank(candidate) >= rank(current):
            break
        current = candidate
    rank.cache_clear()
    return current


def band_offsets(columns, gate, south, spans, initial, *, clock=None):
    """Find one smaller rectangle with no longer total pin paths.

    Work in blocks at the caller's original origin. Every column preserves
    all its tiers and its own south-facing stair clearance. Only one new
    candidate goes on to the full router and register timing checks.
    """
    from .cluster_placement import tighten_columns

    # The search scales with the number of complete stacks, never with
    # circuit area. Retain the existing greedy pass on unusual larger sets.
    n = len(columns)
    if not 3 <= n <= 20 or not spans:
        return None
    bodies = [*columns, (*gate, 0)]
    widths = [right-left+1 for left, right, _, _ in bodies]
    depths = [south-back+1+gap for _, _, back, gap in bodies]
    geometry = widths, depths, [body[3] for body in bodies]
    paths = Counter(tuple(sorted((i, count) for i, _, _, _, _, count in net)) for net in spans)
    loads = Counter()
    for ends, copies in paths.items():
        for i, count in ends:
            loads[i] += count*copies

    def measure(moves):
        placed = [((a+dx), (b+dx), (z+dz))
                  for (a,b,z,_), (dx,dz) in zip(bodies, moves, strict=True)]
        width = max(b for _,b,_ in placed) - min(a for a,_,_ in placed) + 1
        depth = south - min(z for _,_,z in placed) + 1
        return width, width*depth, _distance(spans, moves)

    width, area, length = measure(initial)
    widest = max(widths)
    # Prefer a narrow starting row, a bus-heavy starting row and one
    # that reserves space for the local gate before placing bulky groups.
    orders = (
        sorted(range(-1,n), key=lambda i: (i != -1, -widths[i]*depths[i])),
        sorted(range(-1,n), key=lambda i: -loads[i]*widths[i]),
        sorted(range(-1,n), key=lambda i: (i != -1, -loads[i]*depths[i])),
    )
    seen = set()
    best = None
    for limit in sorted({widest, (width+widest)//2, width}):
        for order in orders:
            seed = _seed(order, limit, widths, loads)
            rows = _improve(seed, limit, area, geometry, paths)
            if rows in seen:
                continue
            seen.add(rows)
            _, _, x, z = _arrange(rows, *geometry)
            west = gate[0] + widths[-1]//2 - x[-1]
            offsets = tuple((west + x[i] - widths[i]//2 - a, -z[i])
                            for i, (a, *_) in enumerate(bodies))
            moves = tighten_columns(columns, gate, south, spans, offsets, clock=clock)
            w, a, distance = measure(moves)
            if w > width or a >= area or distance > length:
                continue
            score = a*distance, distance, a, moves
            if best is None or score < best:
                best = score
    return None if best is None else best[-1]
