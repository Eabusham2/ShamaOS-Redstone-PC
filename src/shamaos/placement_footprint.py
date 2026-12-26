"""Horizontal chunk union of audited bounded components at their actual offsets.

Stairs and flat wires run along one horizontal axis with no gaps. Supports,
dust and repeaters in the same column all touch the same chunk. This permits
exact coverage without allocating a Python object for every block on a long
wire. The projection checks neither collisions nor electrical behavior.
"""
from collections import defaultdict

from .hardware.local_router import LocalTile
from .model import Vec3


_COLUMN = sum(1 << (row * 32) for row in range(32))


class ChunkFootprint:
    """One 1,024-bit chunk mask per occupied Anvil region."""

    def __init__(self):
        self.regions = defaultdict(int)

    def point(self, x, z):
        self.regions[x // 512, z // 512] |= 1 << (((z // 16) & 31) * 32 + ((x // 16) & 31))

    def merge_x(self, other, dx=0):
        self.merge(other, dx=dx)

    def merge(self, other, *, dx=0, dz=0):
        """Shift an exact region mask on both axes without wrapping across rows."""
        if dx % 16 or dz % 16:
            raise ValueError("reusing a chunk projection requires a whole chunk offset")
        pages, shift = divmod(dx // 16, 32)
        rows, lines = divmod(dz // 16, 32)
        zshift = 32 * lines
        slice_mask = (1 << (1024-zshift))-1
        keep = _COLUMN * ((1 << (32 - shift)) - 1)
        def insert(x, z, mask):
            if head := mask & slice_mask:
                self.regions[x,z] |= head << zshift
            if tail := mask >> (1024-zshift):
                self.regions[x,z+1] |= tail
        for (rx, rz), bits in other.regions.items():
            low, high = bits & keep, bits & ~keep
            if low:
                insert(rx+pages, rz+rows, low << shift)
            if high:
                insert(rx+pages+1, rz+rows, high >> (32-shift))

    def horizontal(self, z, start, end):
        lo, hi = sorted((start // 16, end // 16))
        row = ((z // 16) & 31) * 32
        for rx in range(lo // 32, hi // 32 + 1):
            left, right = max(0, lo - rx * 32), min(31, hi - rx * 32)
            self.regions[rx, z // 512] |= ((1 << (right - left + 1)) - 1) << (row + left)

    def vertical(self, x, start, end):
        lo, hi = sorted((start // 16, end // 16))
        column = (x // 16) & 31
        for rz in range(lo // 32, hi // 32 + 1):
            first, last = max(0, lo - rz * 32), min(31, hi - rz * 32)
            mask = _COLUMN & ((1 << (32 * (last - first + 1))) - 1)
            self.regions[x // 512, rz] |= mask << (first * 32 + column)

    def add_tile(self, tile, offset=Vec3(0, 0, 0)):
        dx, dz = offset.x, offset.z
        if (type(tile) is not LocalTile or any(block is not None and block.name == "minecraft:air"
                                             for block in tile.overrides.values())):
            # Custom emitters and erased positions need literal handling.
            for p in tile.iter_placements():
                if p.block.name != "minecraft:air":
                    self.point(p.pos.x + dx, p.pos.z + dz)
            return
        for p in tile.physical._iter_local_placements("chunk-footprint"):
            if p.block.name != "minecraft:air":
                self.point(p.pos.x + dx, p.pos.z + dz)
        for net in tile.physical.nets:
            track = tile.track_base_z + tile.tracks[net.bit] * 4 + dz
            columns = []
            for endpoint in (net.source, *net.sinks):
                escape = tile.escapes[endpoint.pos]
                x, z = endpoint.pos.x + dx, endpoint.pos.z + dz
                branch, landing = escape.branch_x + dx, escape.escape_z + dz
                columns.append(branch)
                # These turns follow external_router._endpoint_path. Every
                # omitted end of a flat run is supplied by the next leg.
                if escape.wall_lead_z is not None:
                    lead = escape.wall_lead_z + dz
                    self.vertical(x, z, lead)
                    self.horizontal(lead, x, branch)
                    self.vertical(branch, lead, landing)
                elif escape.escape_x is None:
                    self.vertical(x, z, landing)
                    self.horizontal(landing, x, branch)
                else:
                    turn = escape.escape_x + dx
                    self.horizontal(z, x, turn)
                    self.vertical(turn, z, landing)
                    self.horizontal(landing, turn, branch)
                # Include both stair turns even when the track doubles back.
                end = landing - 6
                self.vertical(branch, min(end, track), max(landing, track + 4))
            self.horizontal(track, min(columns), max(columns))

    def add_cluster(self, cluster, offset=Vec3(0, 0, 0)):
        for child in cluster.children:
            self.add_cluster(child, offset)
        for tile in cluster.modules.values():
            self.add_tile(tile, offset)
        for tile in cluster.facade_modules.values():
            self.add_tile(tile, offset)

    def add_packed(self, layout, metadata, translation, record):
        """Project the checked clock layouts directly from their packed records.

        The normal emitter still performs the complete 3-D checks. Comparing
        floorplans needs only coordinates and palette IDs, so skip constructing
        millions of intermediate Placement, Vec3 and BlockState objects here.
        """
        import json
        import lzma
        from io import BytesIO
        low_x,low_y,low_z = metadata["min"]
        high_x,high_y,high_z = metadata["max"]
        valid = [entry["name"] != "minecraft:air" for entry in metadata["palette"]]
        last = None
        count = 0
        with lzma.open(BytesIO(layout),"rb") as data:
            if json.loads(data.readline()) != metadata:
                raise ValueError("mismatched clock template metadata")
            while group := data.read(record.size*8192):
                if len(group) % record.size:
                    raise ValueError("truncated packed clock record")
                count += len(group)//record.size
                for x,y,z,pid in record.iter_unpack(group):
                    if (pid >= len(valid) or not low_x <= x <= high_x or
                            not low_z <= z <= high_z or not low_y <= y <= high_y):
                        raise ValueError("invalid packed clock position or palette entry")
                    if valid[pid]:
                        key = ((translation.x+x)//16,(translation.z+z)//16)
                        if key != last:
                            self.point(key[0]*16,key[1]*16)
                            last = key
        if count != metadata["assigned"]:
            raise ValueError("packed clock record count changed")

    def add_component(self, component):
        if hasattr(component, "add_footprint"):
            component.add_footprint(self)
        else:
            for p in component.iter_placements():
                if p.block.name != "minecraft:air":
                    self.point(p.pos.x, p.pos.z)

    def report(self):
        chunks = sum(mask.bit_count() for mask in self.regions.values())
        result = {"occupied_horizontal_chunks": chunks, "occupied_regions": len(self.regions),
                  "minimum_anvil_bytes": 4096 * chunks + 8192 * len(self.regions)}
        if not chunks:
            return dict(result, chunk_width=0, chunk_depth=0)
        min_z = min(rz * 32 + ((mask & -mask).bit_length() - 1) // 32
                    for (_, rz), mask in self.regions.items())
        max_z = max(rz * 32 + (mask.bit_length() - 1) // 32
                    for (_, rz), mask in self.regions.items())
        columns = defaultdict(int)
        for (rx, _), mask in self.regions.items():
            for shift in (512, 256, 128, 64, 32):
                mask |= mask >> shift
            columns[rx] |= mask & 0xffffffff
        min_x = min(rx * 32 + (mask & -mask).bit_length() - 1 for rx, mask in columns.items())
        max_x = max(rx * 32 + mask.bit_length() - 1 for rx, mask in columns.items())
        return dict(result, chunk_width=max_x - min_x + 1, chunk_depth=max_z - min_z + 1,
                    chunk_x_min=min_x, chunk_x_max=max_x, chunk_z_min=min_z, chunk_z_max=max_z)
