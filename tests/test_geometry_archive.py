"""Archive format checks on a real tiny mapped hierarchy and detached records."""
from dataclasses import replace
import io
from pathlib import Path
import pickle
import random
import zlib

import pytest

from shamaos import bounded_checkpoint as checkpoint, geometry_archive as archive
from shamaos.hardware.bounded_facade import EgressCluster, audit_egress, place_with_egress
from shamaos.hardware.partition_placement import audit_placement, balance_partition_clocks
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.model import Box, BuildPlan, Vec3


@pytest.fixture(scope="module")
def pipeline():
    path = (Path(__file__).resolve().parents[1] /
            "experiments/partition_placement/raised_exports/evidence/pipeline-mapped.json")
    graph = Graph.read(path, "pipeline")
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=5, arity=4)
    return graph, plan, place_with_egress(graph, plan, compact_routes=True, local_data_tracks=True)


def _dump(node):
    out = io.BytesIO()
    archive.ChunkedWriter(out).dump(node)
    return out.getvalue()


def _load(data):
    return archive.ChunkedReader(io.BytesIO(data)).load()


def _node(cid, *children):
    p = Vec3(cid, 25, -cid)
    node = EgressCluster(cid, Box(p, p), children, {}, {f"t{cid}": p}, {cid: p}, 1,
                         shared_contacts={f"n{cid}": {"bit": cid, "position": p}},
                         exposed_ports={cid: p},
                         facade_contacts={(cid, cid): {"position": p, "entity": cid}})
    for name in archive._TABLES:
        values = {}
        for child in children:
            values.update(getattr(child, name))
        values.update(getattr(node, name))
        setattr(node, name, values)
    return node


def _compressed(data):
    encoded = zlib.compress(data)
    return archive._HEADER.pack(len(data), len(encoded)) + encoded


def _archive(*records):
    return (archive.MAGIC + b"".join(_compressed(pickle.dumps(r, protocol=5)) for r in records)
            + archive._HEADER.pack(0, 0))


def test_mapped_round_trip_and_stream_preserve_tiles_blocks_and_clocks(pipeline, tmp_path):
    graph, plan, placed = pipeline
    path = tmp_path / "cluster.pickle"
    checkpoint.publish_pickle(path, placed, pickler=archive.ChunkedWriter)
    old = io.BytesIO()
    checkpoint.GeometryWriter(old, protocol=5).dump(placed)
    assert path.stat().st_size < old.tell()
    with checkpoint.checked_stream(path, checkpoint.sha(path)) as stream:
        assert stream.read(len(archive.MAGIC)) == archive.MAGIC
        stream.seek(0)
        rebuilt = archive.ChunkedReader(stream).load()
        assert not stream.read(1)
        stream.seek(0)
        tiles = list(archive.ChunkedReader(stream).iter_tiles())
        assert not stream.read(1)
    assert rebuilt == placed
    assert tiles == list(checkpoint.tiles(placed))
    assert [p for _, tile in tiles for p in tile.iter_placements()] == list(placed.iter_placements())
    assert audit_placement(graph, plan, rebuilt)["native_cells"] == 3
    assert audit_egress(graph, rebuilt)["original_port_bits"] == 6
    assert balance_partition_clocks(plan, rebuilt)[2]["clock_leaves"] == 2
    assert rebuilt == placed


def test_only_exact_ordered_prefixes_are_omitted_and_copies_are_independent():
    tree = _node(5, _node(3, _node(1), _node(2)), _node(4))
    data = _dump(tree)
    records = list(archive._records(io.BytesIO(data)))
    assert [n.cluster_id for _, _, n, _ in records] == [1, 2, 3, 4, 5]
    for ids, mask, node, _ in records:
        assert not node.children
        assert mask == (15 if ids else 0)
        assert all(len(getattr(node, name)) == 1 for name in archive._TABLES)
    other = _load(data)
    assert other == tree
    assert other.ports[1] is other.children[0].ports[1]
    assert other.ports is not other.children[0].ports
    for name in archive._TABLES:
        assert list(getattr(other, name)) == list(getattr(tree, name))

    # These tables differ by order, by value, and by the nested field order.
    tree.terminals = dict(reversed(tree.terminals.items()))
    tree.ports[2] = Vec3(44, 5, 3)
    tree.shared_contacts["n1"] = dict(reversed(tree.shared_contacts["n1"].items()))
    data = _dump(tree)
    _, mask, local, _ = list(archive._records(io.BytesIO(data)))[-1]
    assert mask == 8
    assert local.terminals == tree.terminals and local.ports == tree.ports
    other = _load(data)
    assert other == tree
    assert list(other.terminals) == list(tree.terminals)
    assert list(other.shared_contacts["n1"]) == list(tree.shared_contacts["n1"])


def test_write_only_sink_and_multiblock_record():
    sink = bytearray()

    class Sink:
        def write(self, data):
            sink.extend(data)
            return len(data)

    node = _node(8)
    node.packing["bytes"] = random.Random(4).randbytes(archive._BLOCK * 3)
    archive.ChunkedWriter(Sink(), protocol=5).dump(node)
    assert len(sink) > archive._BLOCK * 2
    assert _load(sink) == node


def test_duplicate_ids_and_cycles_cannot_be_written():
    with pytest.raises(ValueError, match="duplicate"):
        _dump(_node(0, _node(1), _node(1)))
    tree = _node(2)
    tree.children = (tree,)
    with pytest.raises(ValueError, match="duplicate"):
        _dump(tree)
    with pytest.raises(ValueError, match="protocol"):
        archive.ChunkedWriter(io.BytesIO(), protocol=4)
    with pytest.raises(ValueError, match="non-geometry"):
        _dump(replace(_node(1), packing={"bad": BuildPlan()}))


def test_bad_records_are_rejected_before_projection():
    one, two = ((), 0, _node(1)), ((), 0, _node(2))
    for records in ((), (one, one), (one, two), (((1,), 0, _node(2)),),
                    (one, two, ((2, 1), 0, _node(3))), (one, ((1, 1), 0, _node(2))),
                    (one, ((1,), 0, _node(2)), ((1,), 0, _node(3))),
                    (one, ((True,), 0, _node(2))), (one, ((1,), 16, _node(2))),
                    (one, ((1,), 1, replace(_node(2), terminals={"t1": Vec3(7, 8, 9)}))),
                    (((), 0, _node(2, _node(1))),), (((), 1, _node(1)),),
                    (((), 0, _node(True)),), (((), 0, 1),), (((), 0),), (BuildPlan(),)):
        data = _archive(*records)
        with pytest.raises(ValueError):
            _load(data)
        with pytest.raises(ValueError):
            next(archive.ChunkedReader(io.BytesIO(data)).iter_tiles())


def test_truncation_corruption_and_trailing_bytes_block_the_first_tile(pipeline):
    data = _dump(pipeline[2])
    item = pickle.dumps(((), 0, _node(1)), protocol=5)
    encoded = zlib.compress(item)
    header = archive._HEADER
    bad_end = data[:-header.size - 1] + bytes([data[-header.size - 1] ^ 1]) + data[-header.size:]
    malformed = [data[1:], data[:8], data[:len(data) // 2], data[:-1], data + b"x", data + data, bad_end]
    for payload in (_compressed(item + item), _compressed(b"\x80\x05" + pickle.EXT1 + b"\x01."),
                    header.pack(len(item), len(encoded) * 2) + encoded * 2,
                    header.pack(len(item) - 1, len(encoded)) + encoded,
                    header.pack(len(item) + 1, len(encoded)) + encoded,
                    header.pack(1 << 63, 1 << 63) + b"short"):
        malformed.append(archive.MAGIC + payload + header.pack(0, 0))
    for value in malformed:
        with pytest.raises(ValueError):
            _load(value)
        with pytest.raises(ValueError):
            next(archive.ChunkedReader(io.BytesIO(value)).iter_tiles())


def test_projection_rejects_record_replacement_on_rewind():
    class Replaced(io.BytesIO):
        def seek(self, offset, *args):
            super().seek(0)
            self.write(_dump(_node(2)))
            self.truncate()
            return super().seek(offset, *args)

    with pytest.raises(ValueError, match="changed between passes"):
        next(archive.ChunkedReader(Replaced(_dump(_node(1)))).iter_tiles())
