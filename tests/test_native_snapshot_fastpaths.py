"""Exact native output and strict section validation for snapshot fast paths."""
from array import array
import hashlib
import io
import json
import sqlite3
import weakref

import pytest

from shamaos import mchprs_snapshot as snapshot
from shamaos import worldio
from shamaos.model import BlockState


def test_snapshot_inventory_preserves_sorted_source_digest_and_streamed_readback(tmp_path):
    from shamaos.snapshot_inventory import SnapshotInventory

    points = [(32, -1), (-33, 45), (0, 0), (-1, -1)]
    with SnapshotInventory(tmp_path / "inventory.sqlite3") as inventory:
        for x, z in points:
            inventory.add_source(x, z)
        assert inventory.source_count == 4
        assert inventory.source_digest() == hashlib.sha256(
            json.dumps(sorted(points), separators=(",", ":")).encode()).hexdigest()
        assert inventory.has_source(-33, 45)
        assert not inventory.has_source(45, -33)
        for i, (x, z) in enumerate(reversed(points)):
            inventory.record_output(x, z, (f"{i:064x}", i), f"{i + 10:064x}")
        assert inventory.output_count == 4 and inventory.missing_source_count() == 0
        output = inventory.outputs()
        assert iter(output) is output
        assert [(x, z) for x, z, fingerprint, entities in output] == sorted(points)


def test_snapshot_inventory_rejects_duplicates_and_detects_substituted_source_chunks(tmp_path):
    from shamaos.snapshot_inventory import SnapshotInventory

    with SnapshotInventory(tmp_path / "inventory.sqlite3") as inventory:
        inventory.add_source(-4, 7)
        inventory.add_source(8, 9)
        inventory.record_output(-4, 7, ("a" * 64, 4), "b" * 64)
        inventory.record_output(80, 90, ("c" * 64, 0), "d" * 64)
        assert inventory.output_count == inventory.source_count == 2
        assert inventory.missing_source_count() == 1
        with pytest.raises(worldio.WorldWriteError, match="repeats a native chunk"):
            inventory.record_output(-4, 7, ("e" * 64, 9), "f" * 64)
        assert inventory.output_count == 2
        assert next(inventory.outputs()) == (-4, 7, ("a" * 64, 4), "b" * 64)


@pytest.mark.parametrize("publication_platform", ("host", "unsupported"))
def test_snapshot_restore_bounds_region_objects_and_reopens_evicted_regions(tmp_path, monkeypatch, publication_platform):
    from types import SimpleNamespace
    from test_mchprs_snapshot import _small_quiescent_snapshot
    from shamaos.mchprs_import import digest

    path, source, rows = _small_quiescent_snapshot(tmp_path)
    # Touch more regions than the cache, then return to the first new region
    # at a different chunk slot. Both slots must survive independent readback.
    chunks = [(32 * i, 96) for i in range(1, 41)] + [(33, 96)]
    extra = [{"kind": "uniform_section", "chunk": [x, z], "y": sy,
              "state": state_record(AIR), "nonair": 0}
             for x, z in chunks for sy in range(-4, 20)]
    footer = rows[-1] | {"chunks": rows[-1]["chunks"] + len(chunks),
                        "sections": rows[-1]["sections"] + len(extra)}
    path.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n"
                            for row in [*rows[:-1], *extra, footer]))
    live = weakref.WeakSet()
    peak = 0

    class ObservedRegion(worldio._Region):
        def __init__(self, region_path):
            nonlocal peak
            super().__init__(region_path)
            if region_path.parent.parent.name.startswith("bounded.partial-"):
                live.add(self)
                peak = max(peak, len(live))

    monkeypatch.setattr(snapshot, "_Region", ObservedRegion)
    destination = tmp_path / "bounded"
    publish = snapshot._publish_no_replace
    checked = []

    def verify_then_publish(staged, target):
        checked.append(json.loads((staged / "shamaos/quiescent-snapshot.json").read_bytes()))
        revisited = worldio._Region(staged / "region" / "r.1.3.mca")
        assert revisited.read(0) is not None and revisited.read(1) is not None
        publish(staged, target)

    monkeypatch.setattr(snapshot, "_publish_no_replace", verify_then_publish)
    if publication_platform == "unsupported":
        monkeypatch.setattr(snapshot, "sys", SimpleNamespace(platform="unsupported-test"))
    supported = snapshot.sys.platform.startswith("linux") or snapshot.sys.platform == "darwin"
    if supported:
        snapshot.restore_snapshot(path, source, destination, expected_sha256=digest(path))
        assert destination.is_dir()
    else:
        with pytest.raises(worldio.WorldWriteError, match="atomic native snapshot publication"):
            snapshot.restore_snapshot(path, source, destination, expected_sha256=digest(path))
        assert not destination.exists()
    assert len(checked) == 1
    result = checked[0]
    assert peak <= 34  # 32 cached plus the current compaction/readback objects.
    assert result["chunks"] == footer["chunks"]
    assert result["additional_runtime_chunks"] == len(chunks) + 1
    assert not list(tmp_path.glob("*inventory*"))
    assert not list(tmp_path.glob("bounded.partial-*"))


@pytest.mark.parametrize("damage", ("omit-original", "repeat-chunk", "inventory-io"))
def test_snapshot_disk_inventory_failures_publish_nothing_and_remove_work_files(tmp_path, monkeypatch, damage):
    from test_mchprs_snapshot import _small_quiescent_snapshot
    from shamaos.mchprs_import import digest
    from shamaos.snapshot_inventory import SnapshotInventory

    path, source, rows = _small_quiescent_snapshot(tmp_path)
    if damage == "omit-original":
        # Replace a complete original AIR chunk with a different runtime chunk:
        # total counts alone cannot establish original-chunk preservation.
        for row in rows:
            if row.get("chunk") == [-1, -1]:
                row["chunk"] = [5, 5]
        message = "omits 1 original"
    elif damage == "repeat-chunk":
        duplicate = [row for row in rows[1:-1] if row.get("chunk") == [4, -3]]
        separator = [row | {"chunk": [5, 5]} for row in duplicate]
        rows[-1]["chunks"] += 2
        rows[-1]["sections"] += 2 * len(duplicate)
        rows = [*rows[:-1], *separator, *duplicate, rows[-1]]
        message = "repeats a native chunk"
    else:
        def fail_record(*args):
            raise sqlite3.OperationalError("test inventory write failure")
        monkeypatch.setattr(SnapshotInventory, "record_output", fail_record)
        message = "test inventory write failure"
    path.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows))
    destination = tmp_path / "refused"
    with pytest.raises(worldio.WorldWriteError, match=message):
        snapshot.restore_snapshot(path, source, destination, expected_sha256=digest(path))
    assert not destination.exists()
    assert not list(tmp_path.glob("refused.partial-*"))
    assert not list(tmp_path.glob("shama-snapshot-inventory-*"))


AIR = worldio.AIR
STONE = BlockState.of("minecraft:stone")
OFF = worldio.canonical_block_state(BlockState.of("minecraft:comparator", powered="false"))
ON = worldio.canonical_block_state(BlockState.of("minecraft:comparator", powered="true"))


def state_record(state):
    return {"name": state.name, "properties": dict(state.properties)}


@pytest.mark.parametrize("state", (AIR, STONE, OFF, ON,
    worldio.canonical_block_state(BlockState.of("minecraft:repeater", powered="true"))))
def test_uniform_section_keeps_exact_state_indices_and_empty_ownership(state):
    count = 0 if state == AIR else 4096
    section, actual = snapshot._section({"kind": "uniform_section", "state": state_record(state), "nonair": count})
    assert actual == count
    assert section.palette == [state]
    assert section.indices == array("H", [0]) * 4096
    assert section.assigned == bytearray(512)
    assert section.lookup == {state: 0}


@pytest.mark.parametrize("state,nonair", (
    (state_record(AIR), 1), (state_record(STONE), 0), (state_record(AIR), True),
    (state_record(STONE), False), (state_record(STONE), 4097), (state_record(AIR), -1),
    ({"name": "minecraft:command_block", "properties": {}}, 4096),
    ({"name": "minecraft:air", "properties": {"unknown": "true"}}, 0),
    ({"name": "minecraft:comparator", "properties": {}}, 4096),
    ({"name": "minecraft:comparator", "properties": {"powered": True}}, 4096),
    ({"name": "minecraft:stone"}, 4096),
    ({"name": 1, "properties": {}}, 4096),
))
def test_uniform_section_fast_path_keeps_strict_state_and_count_validation(state, nonair):
    with pytest.raises(worldio.WorldWriteError):
        snapshot._section({"kind": "uniform_section", "state": state, "nonair": nonair})


def chunk_case(name):
    chunk = worldio._new_chunk(-7, 11, -61)
    if name == "empty":
        return worldio._Chunk(-7, 11)
    section = worldio._Section()
    if name == "owned_air":
        section.assigned[0] = 1
    elif name in ("uniform_stone", "unused_invalid_comparator"):
        unused = OFF if name == "uniform_stone" else BlockState.of("minecraft:comparator", powered="invalid")
        section.palette = [STONE, unused]
        section.assigned[0] = 255
    elif name == "sparse":
        section.palette = [AIR, STONE, OFF]
        for index in (0, 7, 129, 4095):
            section.indices[index] = 1
            section.assigned[index >> 3] |= 1 << (index & 7)
        section.assigned[32] |= 1  # Explicit ownership of air is preserved.
    elif name == "comparators":
        section.palette = [AIR, OFF, ON, STONE]
        for index, value in ((0, 1), (255, 2), (256, 3), (4095, 2)):
            section.indices[index] = value
            section.assigned[index >> 3] |= 1 << (index & 7)
    elif name == "uniform_comparators":
        section.palette = [ON]
        section.assigned[:] = b"\xff" * 512
    else:
        raise AssertionError(name)
    chunk.sections[4] = section
    return chunk


def nbt_bytes(root):
    stream = io.BytesIO()
    root.write(stream)
    return stream.getvalue()


# Serialized NBT hashes captured from the actual pre-fast-path f7ae2e4 method.
GOLDEN_NBT = {
    "empty": "ece5b49c15da56070eef2052e7cd1867df291597fdd21697dcfea493012fd589",
    "owned_air": "65bce79d5654a6f37829b3930e64c9ad5bfb27ab55fc1c212a25b820eed7a97b",
    "uniform_stone": "283308853942aec00d4b44876bb58f83565210e3bc744ddc8d562faecd0529f4",
    "unused_invalid_comparator": "283308853942aec00d4b44876bb58f83565210e3bc744ddc8d562faecd0529f4",
    "sparse": "c37fab04c4854d8e683380a46a71f93b57c7a132e8eccc5fa59d2ced0aac60e3",
    "comparators": "62c4bdb393ba8c7e0872dcb11eb0ea86e24503df3087a2a64509fbbd382dd6fe",
    "uniform_comparators": "886ef18117b335d08c7bba9349931d268dc29ed7098510982acc8dbc6d3046c9",
}


@pytest.mark.parametrize("name", GOLDEN_NBT)
def test_fast_paths_preserve_historical_native_bytes_and_ownership(name):
    chunk = chunk_case(name)
    root = worldio._chunk_nbt(chunk)
    assert hashlib.sha256(nbt_bytes(root)).hexdigest() == GOLDEN_NBT[name]
    assert worldio._decode_chunk(root, chunk.x, chunk.z).fingerprint() == chunk.fingerprint()
    entities = root["block_entities"]
    assert len(entities) == (4096 if name == "uniform_comparators" else 3 if name == "comparators" else 0)
    if name == "comparators":
        assert [(int(e["x"]), int(e["y"]), int(e["z"]), int(e["OutputSignal"])) for e in entities] == [
            (-112, 64, 176, 0), (-97, 64, 191, 15), (-97, 79, 191, 15)]


@pytest.mark.parametrize("index", (1, 65535))
def test_no_comparator_fast_path_still_rejects_invalid_used_palette_index(index):
    chunk = worldio._Chunk(0, 0, {0: worldio._Section()})
    chunk.sections[0].indices[4095] = index
    with pytest.raises(IndexError):
        worldio._chunk_nbt(chunk)


def test_used_comparator_still_requires_its_powered_property():
    section = worldio._Section(palette=[BlockState.of("minecraft:comparator")])
    with pytest.raises(KeyError, match="powered"):
        worldio._chunk_nbt(worldio._Chunk(0, 0, {0: section}))
