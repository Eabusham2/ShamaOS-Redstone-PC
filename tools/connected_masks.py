"""Lossless, per-layer X/Z masks for a checked, connected machine.

The artifact only represents horizontal occupancy. Each 1,024-bit word
covers one physical Anvil region, including its unused chunk columns.
Keep the component layers separate so overlaps and the final union can
be checked independently without retaining a large block stream.
"""
from __future__ import annotations

from base64 import b64decode, b64encode
from hashlib import sha256
import struct
import zlib

from shamaos.placement_footprint import ChunkFootprint


_REGION = struct.Struct("<ii128s")


def encode(mask):
    raw = b"".join(_REGION.pack(x,z,bits.to_bytes(128,"little"))
                   for (x,z),bits in sorted(mask.regions.items()) if bits)
    return dict(regions=len(raw)//_REGION.size, sha256=sha256(raw).hexdigest(),
                data=b64encode(zlib.compress(raw,9)).decode("ascii"))


def decode(record):
    count = record.get("regions")
    if type(count) is not int or not 1 <= count <= 1_000_000:
        raise ValueError("invalid region count")
    size = count * _REGION.size
    reader = zlib.decompressobj()
    raw = reader.decompress(b64decode(record["data"],validate=True),size+1)
    if (len(raw)!=size or not reader.eof or reader.unused_data or reader.unconsumed_tail
            or sha256(raw).hexdigest()!=record["sha256"]):
        raise ValueError("corrupt or incomplete region masks")
    result = ChunkFootprint()
    for x,z,bits in _REGION.iter_unpack(raw):
        n = int.from_bytes(bits,"little")
        if not n or (x,z) in result.regions:
            raise ValueError("empty or repeated region")
        result.regions[x,z] = n
    return result


def _overlap(mask, other):
    return sum((v & other.regions.get(k,0)).bit_count() for k,v in mask.regions.items())


def check(layers, footprint):
    """Reproduce the occupancy and split new wire columns from overlap."""
    if set(layers)!=set(footprint["components"]):
        raise ValueError("changed component inventory")
    body = ChunkFootprint()
    for name,mask in layers.items():
        if mask.report()!=footprint["components"][name]:
            raise ValueError(f"footprint disagrees with routed layer {name}")
        if name not in ("shell","system_interconnect"):
            body.merge(mask)
    wires = ChunkFootprint()
    for name in ("shell","system_interconnect"):
        wires.merge(layers[name])
    simultaneous = _overlap(body,wires)
    used = body.report()["occupied_horizontal_chunks"]
    linked = wires.report()["occupied_horizontal_chunks"]
    whole = ChunkFootprint()
    whole.merge(body)
    whole.merge(wires)
    if whole.report()!=footprint["computer"]:
        raise ValueError("layer union does not reproduce the connected result")
    total = footprint["computer"]
    if used+linked-simultaneous!=total["occupied_horizontal_chunks"]:
        raise ValueError("incorrect wire/body overlap")
    return dict(component_union=used,wire_union=linked,shared=simultaneous,
                only_wires=linked-simultaneous,only_components=used-simultaneous,
                occupied=total["occupied_horizontal_chunks"],
                empty=total["chunk_width"]*total["chunk_depth"]-total["occupied_horizontal_chunks"])


def project(prepared, geometry, footprint):
    """Replay the placements that supplied the selected routing result."""
    from shamaos.hardware.interfaces import iter_constant_high
    from shamaos.system_compaction import _devices

    layers = {}
    for name,part in prepared.logic.partitions:
        layer = layers[name] = ChunkFootprint()
        layer.add_component(part)
    layers.update(_devices(geometry))
    shell = layers["shell"] = ChunkFootprint()
    shell.add_tile(prepared.logic.shell.wiring.tile)
    external = layers["system_interconnect"] = ChunkFootprint()
    prepared.fabric_routes.add_footprint(external)
    for block in iter_constant_high(prepared.constant_high):
        external.point(block.pos.x,block.pos.z)
    summary = check(layers,footprint)
    return dict(summary=summary, masks={k:encode(mask) for k,mask in sorted(layers.items())})


def read_layers(data):
    result = {k:decode(row) for k,row in data["overlay"]["masks"].items()}
    if data["overlay"]["summary"]!=check(result,data["footprint"]):
        raise ValueError("incorrect connected occupancy breakdown")
    return result
