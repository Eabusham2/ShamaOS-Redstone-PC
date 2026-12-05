"""Behavioral export/readback tests for the dependency-light Anvil backend."""
from pathlib import Path
from contextlib import closing
import json
import shutil
import sqlite3
import struct
import subprocess
import sys
import zlib

import nbtlib
import pytest

from shamaos.hardware.memory import comparator, redstone_wire, repeater
from shamaos.model import BlockState, Placement, Vec3
from shamaos.worldio import (
    AIR, NativeWorldReader, NativeWorldWriter, WorldWriteError,
    _Region, canonical_block_state, validate_native_world,
)


STONE = BlockState.of("minecraft:stone")


def put(pos, state=STONE, component="test"):
    return Placement(pos, state, component)


def one_chunk(tmp_path):
    world = tmp_path / "world"
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(Vec3(0, 64, 0)))
    return world


def rewrite_chunk(world, change):
    region = _Region(world / "region" / "r.0.0.mca")
    root = region.read(0)
    assert root is not None
    change(root)
    region.write(0, root)
    region.compact()


def drop_native_ownership(world):
    for path in (world / "region").glob("*.mca"):
        region = _Region(path)
        for index in region.locations():
            root = region.read(index)
            for section in root["sections"]:
                section.pop("shamaos_written", None)
            region.write(index, root)
        region.compact()


def make_legacy_ledger(world):
    with closing(sqlite3.connect(world / "shamaos" / "expected.sqlite3")) as db:
        db.execute("DROP TABLE ownership")
        db.execute("DROP TABLE ownership_format")
        db.commit()
    marker = world / "shamaos" / "world.json"
    metadata = json.loads(marker.read_text())
    del metadata["ownership_format"]
    marker.write_text(json.dumps(metadata))


def test_create_world_without_an_existing_save_and_read_actual_regions(tmp_path):
    world = tmp_path / "new-world"
    with NativeWorldWriter(world, name="Ready to open") as writer:
        report = writer.validate()
    level = nbtlib.load(world / "level.dat")["Data"]
    assert level["LevelName"] == "Ready to open"
    assert int(level["DataVersion"]) == 3700
    assert level["Version"]["Name"] == "1.20.4"
    assert level["WorldGenSettings"]["dimensions"]["minecraft:overworld"]["generator"]["type"] == "minecraft:flat"
    assert int(level["GameType"]) == 1
    reader = NativeWorldReader(world)
    assert reader.get_block(Vec3(-16, 63, -16)) == STONE
    assert reader.get_block(Vec3(-16, 64, -16)) == AIR
    assert report["assigned_blocks"] == 81
    assert report["status"] == "passed"
    assert len(list(reader.iter_blocks())) == 81
    for region in (world / "region").glob("*.mca"):
        assert region.stat().st_size % 4096 == 0


def test_exact_properties_and_negative_far_away_chunk_region_boundaries(tmp_path):
    world = tmp_path / "world"
    states = [
        repeater("east", powered=True, locked=True, delay=4),
        comparator("south", powered=True),
        redstone_wire(north="up", east="none", south="side", west="none", power=11),
        BlockState.of("minecraft:redstone_lamp", lit="true"),
        BlockState.of("minecraft:lever", face="ceiling", facing="west", powered="true"),
        BlockState.of("minecraft:stone_button", face="wall", facing="south", powered="false"),
        BlockState.of("minecraft:redstone_wall_torch", facing="east", lit="false"),
    ]
    points = [
        Vec3(-1, -64, -1), Vec3(-16, -1, -16), Vec3(-17, 319, -17),
        Vec3(15, 15, 15), Vec3(16, 16, 16), Vec3(511, 31, 511),
        Vec3(512, 32, 512), Vec3(-512, 64, -512), Vec3(-513, 65, -513),
        Vec3(500_123, 64, -400_017), Vec3(-29_999_984, 64, 29_999_983),
    ]
    placements = [put(point, states[index % len(states)]) for index, point in enumerate(points)]
    with NativeWorldWriter(world, spawn_platform=False, max_cached_chunks=1) as writer:
        writer.set_blocks(placements)
        report = writer.validate()
    reader = NativeWorldReader(world, max_cached_chunks=1)
    for placement in placements:
        assert reader.get_block(placement.pos) == placement.block
    assert report["assigned_blocks"] == len(placements)
    actual = {p.pos: p.block for p in reader.iter_blocks()}
    assert actual == {p.pos: p.block for p in placements}


def test_five_bit_palette_packing_at_long_boundaries(tmp_path):
    world = tmp_path / "world"
    states = [redstone_wire(power=i) for i in range(16)] + [STONE, BlockState.of("minecraft:redstone_lamp", lit="true")]
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        for index in range(4096):
            writer.set_block(put(Vec3(index & 15, 64 + (index >> 8), (index >> 4) & 15), states[index % len(states)]))
        writer.validate()
    root = _Region(world / "region" / "r.0.0.mca").read(0)
    encoded = next(section for section in root["sections"] if int(section["Y"]) == 4)["block_states"]
    assert len(encoded["palette"]) == 18
    assert len(encoded["data"]) == (4096 + 11) // 12
    # Decode the on-disk longs independently from NativeWorldReader. Five-bit
    # entries leave four high padding bits in every 64-bit word.
    palette = [BlockState.of(str(entry["Name"]), **{k: str(v) for k, v in entry.get("Properties", {}).items()}) for entry in encoded["palette"]]
    for index in range(4096):
        word = int(encoded["data"][index // 12]) & ((1 << 64) - 1)
        actual = palette[(word >> ((index % 12) * 5)) & 31]
        assert actual == states[index % len(states)]
    assert all((int(word) & ((1 << 64) - 1)) >> 60 == 0 for word in encoded["data"])


def test_identical_overlap_allowed_but_conflicts_survive_eviction_save_reopen(tmp_path):
    world = tmp_path / "world"
    point = Vec3(0, 64, 0)
    with NativeWorldWriter(world, spawn_platform=False, max_cached_chunks=1) as writer:
        writer.set_block(put(point))
        writer.set_block(put(point, component="shared-terminal"))
        assert writer.identical_overlaps == 1
        writer.set_block(put(Vec3(512, 64, 0)))
        with pytest.raises(WorldWriteError, match="conflicting placements"):
            writer.set_block(put(point, BlockState.of("minecraft:redstone_block"), "crossing-route"))
        writer.save()
        with pytest.raises(WorldWriteError, match="implicit overwrite"):
            writer.set_block(put(point, AIR))
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        with pytest.raises(WorldWriteError, match="conflicting placements"):
            writer.set_block(put(point, BlockState.of("minecraft:black_concrete")))
        assert writer.validate()["assigned_blocks"] == 2
    assert NativeWorldReader(world).get_block(point) == STONE


def test_explicit_air_assignment_is_not_lost_across_save(tmp_path):
    world = tmp_path / "world"
    point = Vec3(0, 64, 0)
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(point, AIR))
        assert writer.validate()["assigned_blocks"] == 1
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        with pytest.raises(WorldWriteError, match="conflicting placements"):
            writer.set_block(put(point))
    reader = NativeWorldReader(world)
    assert list(reader.iter_blocks()) == []
    assert [p.pos for p in reader.iter_blocks(include_assigned_air=True)] == [point]


def test_native_reserialization_preserves_owned_air_and_unowned_terrain(tmp_path):
    from shamaos.native_lifecycle_topology import audit_native_contents
    from shamaos.schematic import owned_sections

    world = tmp_path / "world"
    placements = [put(Vec3(-17, 64, -33)), put(Vec3(-18, 80, -34), AIR),
                  put(Vec3(512, 64, 0), comparator("east", powered=True))]
    with NativeWorldWriter(world, spawn_platform=False, surface_y=-61,
                           max_cached_chunks=1) as writer:
        writer.set_blocks(placements)
        assert writer.validate()["assigned_blocks"] == len(placements)

    # Re-encode a real Anvil save exactly as a native serializer may: retain
    # all block states/entities, but omit optional exporter-specific tags.
    drop_native_ownership(world)
    assert audit_native_contents(world, -61) == (2048, len(placements))

    reader = NativeWorldReader(world, max_cached_chunks=1)
    air = placements[1].pos
    section = reader.chunk(air.x // 16, air.z // 16).sections.get(air.y // 16)
    index = ((air.y & 15) << 8) | ((air.z & 15) << 4) | (air.x & 15)
    assert section is not None and section.assigned[index >> 3] & (1 << (index & 7))
    assert not any(reader.chunk(-2, -3).sections[-4].assigned)
    assert validate_native_world(world)["assigned_blocks"] == len(placements)
    exported = {
        Vec3(cx * 16 + (cell & 15), sy * 16 + (cell >> 8), cz * 16 + ((cell >> 4) & 15)):
            section.palette[section.indices[cell]]
        for cx, sy, cz, section, cells, _ticks in owned_sections(world)
        for cell in cells
    }
    assert exported == {placement.pos: placement.block for placement in placements}
    assert air in {p.pos for p in reader.iter_blocks(include_assigned_air=True)}
    with NativeWorldWriter(world, spawn_platform=False, max_cached_chunks=1) as writer:
        writer.set_block(put(air, AIR))
        writer.set_block(put(Vec3(1024, 96, -512)))
        with pytest.raises(WorldWriteError, match="conflicting placements"):
            writer.set_block(put(air))
        assert writer.validate()["assigned_blocks"] == len(placements) + 1


@pytest.mark.parametrize("corruption", (
    "missing-ledger", "missing-table", "missing-row", "wrong-format", "bad-zlib", "trailing-zlib",
    "short-mask", "oversized-output", "oversized-input", "bad-hash", "bad-count", "text-mask",
))
def test_required_ownership_sidecar_fails_closed_even_with_native_tags(tmp_path, corruption):
    world = one_chunk(tmp_path)
    ledger = world / "shamaos" / "expected.sqlite3"
    if corruption == "missing-ledger":
        ledger.unlink()
    else:
        with closing(sqlite3.connect(ledger)) as db:
            if corruption == "missing-table":
                db.execute("DROP TABLE ownership")
            elif corruption == "missing-row":
                db.execute("DELETE FROM ownership")
            elif corruption == "wrong-format":
                db.execute("UPDATE ownership_format SET format='unknown'")
            elif corruption == "bad-hash":
                db.execute("UPDATE ownership SET sha256=?", (bytes(32),))
            elif corruption == "bad-count":
                db.execute("UPDATE chunks SET blocks=2")
            else:
                packed = db.execute("SELECT masks FROM ownership").fetchone()[0]
                masks = zlib.decompress(packed)
                replacement = {
                    "bad-zlib": b"not zlib", "trailing-zlib": packed + b"trailing",
                    "short-mask": zlib.compress(masks[:-1]),
                    "oversized-output": zlib.compress(masks + bytes(1 << 20)),
                    "oversized-input": bytes((24 * 512) + 65), "text-mask": "not a blob",
                }[corruption]
                db.execute("UPDATE ownership SET masks=?", (replacement,))
            db.commit()
    with pytest.raises(WorldWriteError, match="ownership"):
        NativeWorldReader(world).chunk(0, 0)
    with pytest.raises(WorldWriteError):
        validate_native_world(world)
    with pytest.raises(WorldWriteError):
        NativeWorldWriter(world, spawn_platform=False)


@pytest.mark.parametrize("table,legacy", (
    pytest.param("chunks", False, id="generated_chunks"),
    pytest.param("ownership", False, id="generated_masks"),
    pytest.param("chunks", True, id="legacy_chunks"),
))
@pytest.mark.parametrize("malformation", ("duplicate", "unindexed"))
def test_ownership_ledgers_require_unique_indexed_chunk_keys(tmp_path, table, legacy, malformation):
    from shamaos.schematic import owned_sections

    world = one_chunk(tmp_path)
    if legacy:
        make_legacy_ledger(world)
    with closing(sqlite3.connect(world / "shamaos" / "expected.sqlite3")) as db:
        db.execute(f"ALTER TABLE {table} RENAME TO original_{table}")
        db.execute(f"CREATE TABLE {table} AS SELECT * FROM original_{table}")
        if malformation == "duplicate":
            db.execute(f"INSERT INTO {table} SELECT * FROM original_{table}")
            if table == "ownership":
                # The valid first row must never hide this contradictory row.
                db.execute("UPDATE ownership SET sha256=zeroblob(32) WHERE rowid=2")
        db.commit()
    for read in (lambda: NativeWorldReader(world).chunk(0, 0),
                 lambda: validate_native_world(world),
                 lambda: list(owned_sections(world))):
        with pytest.raises(WorldWriteError, match="ownership.*unique indexed"):
            read()


def test_ownership_lookup_refuses_index_removed_after_reader_open(tmp_path):
    world = one_chunk(tmp_path)
    ledger = world / "shamaos" / "expected.sqlite3"
    with closing(sqlite3.connect(ledger)) as db:
        db.execute("ALTER TABLE ownership RENAME TO original_ownership")
        db.execute("CREATE TABLE ownership (x INTEGER NOT NULL,z INTEGER NOT NULL,masks BLOB NOT NULL,sha256 BLOB NOT NULL)")
        db.execute("INSERT INTO ownership SELECT * FROM original_ownership")
        db.execute("CREATE UNIQUE INDEX ownership_xy ON ownership(x,z)")
        db.commit()
    reader = NativeWorldReader(world)
    assert reader.get_block(Vec3(0, 64, 0)) == STONE
    with closing(sqlite3.connect(ledger)) as db:
        db.execute("DROP INDEX ownership_xy")
        db.commit()
    root = _Region(world / "region" / "r.0.0.mca").read(0)
    with pytest.raises(WorldWriteError, match="ownership.*unique indexed"):
        reader.decode_chunk(root, 0, 0)


def test_native_and_sidecar_ownership_must_agree(tmp_path):
    world = one_chunk(tmp_path)
    def disagree(root):
        section = next(section for section in root["sections"] if int(section["Y"]) == 4)
        section["shamaos_written"] = nbtlib.ByteArray([0] * 512)
    rewrite_chunk(world, disagree)
    with pytest.raises(WorldWriteError, match="ownership disagree"):
        NativeWorldReader(world).chunk(0, 0)
    with pytest.raises(WorldWriteError, match="ownership disagree"):
        validate_native_world(world)


def test_ownership_hash_binds_masks_to_their_chunk_coordinates(tmp_path):
    world = one_chunk(tmp_path)
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(Vec3(17, 64, 0)))
    drop_native_ownership(world)
    with closing(sqlite3.connect(world / "shamaos" / "expected.sqlite3")) as db:
        masks, checksum = db.execute("SELECT masks,sha256 FROM ownership WHERE x=1 AND z=0").fetchone()
        db.execute("UPDATE ownership SET masks=?,sha256=? WHERE x=0 AND z=0", (masks, checksum))
        db.commit()
    with pytest.raises(WorldWriteError, match="invalid placement ownership masks"):
        NativeWorldReader(world).chunk(0, 0)


def test_recovered_ownership_never_rebaselines_changed_initial_states(tmp_path):
    world = one_chunk(tmp_path)
    ledger = world / "shamaos" / "expected.sqlite3"
    before = ledger.read_bytes()
    drop_native_ownership(world)
    def changed_state(root):
        for section in root["sections"]:
            for entry in section["block_states"]["palette"]:
                if str(entry["Name"]) == STONE.name:
                    entry["Name"] = nbtlib.String("minecraft:black_concrete")
    rewrite_chunk(world, changed_state)
    assert NativeWorldReader(world).get_block(Vec3(0, 64, 0)).name == "minecraft:black_concrete"
    with pytest.raises(WorldWriteError, match="readback mismatch"):
        validate_native_world(world)
    with pytest.raises(WorldWriteError, match="readback mismatch"):
        NativeWorldWriter(world, spawn_platform=False)
    assert ledger.read_bytes() == before


def test_legacy_original_tags_remain_readable_and_upgrade_transactionally(tmp_path):
    world = one_chunk(tmp_path)
    point = Vec3(-17, 80, -33)
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(point, AIR))
    make_legacy_ledger(world)
    reader = NativeWorldReader(world, max_cached_chunks=1)
    assert point in {p.pos for p in reader.iter_blocks(include_assigned_air=True)}
    assert validate_native_world(world)["assigned_blocks"] == 2
    with NativeWorldWriter(world, spawn_platform=False, max_cached_chunks=1) as writer:
        with pytest.raises(WorldWriteError, match="conflicting placements"):
            writer.set_block(put(point))
        assert writer.validate()["assigned_blocks"] == 2
    drop_native_ownership(world)
    assert validate_native_world(world)["assigned_blocks"] == 2


@pytest.mark.parametrize("state", (AIR, STONE))
def test_missing_legacy_ownership_is_never_guessed_from_count_or_nonair(tmp_path, state):
    world = tmp_path / "legacy"
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(Vec3(0, 64, 0), state))
    make_legacy_ledger(world)
    drop_native_ownership(world)
    with pytest.raises(WorldWriteError, match="legacy placement ownership"):
        NativeWorldReader(world).chunk(0, 0)
    with pytest.raises(WorldWriteError, match="legacy placement ownership"):
        NativeWorldWriter(world, spawn_platform=False)


def test_unowned_native_world_keeps_existing_nonair_fallback(tmp_path):
    world = one_chunk(tmp_path)
    drop_native_ownership(world)
    shutil.rmtree(world / "shamaos")
    chunk = NativeWorldReader(world).chunk(0, 0)
    assert chunk.sections[4].assigned[0] == 1


def test_mask_and_initial_digest_roll_back_together_on_failed_save(tmp_path, monkeypatch):
    import shamaos.worldio as worldio
    world = one_chunk(tmp_path)
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        before = writer._ledger.execute("SELECT digest,blocks FROM chunks").fetchall()
        masks_before = writer._ledger.execute("SELECT masks,sha256 FROM ownership").fetchall()
        writer.set_block(put(Vec3(1, 64, 0), AIR))
        with monkeypatch.context() as patch:
            patch.setattr(worldio, "_store_ownership", lambda *_: (_ for _ in ()).throw(OSError("test interruption")))
            with pytest.raises(OSError, match="test interruption"):
                writer.save()
        assert writer._ledger.execute("SELECT digest,blocks FROM chunks").fetchall() == before
        assert writer._ledger.execute("SELECT masks,sha256 FROM ownership").fetchall() == masks_before
        assert writer.validate()["assigned_blocks"] == 2


@pytest.mark.parametrize("position", [
    Vec3(0, -65, 0), Vec3(0, 320, 0), Vec3(-29_999_985, 64, 0),
    Vec3(29_999_984, 64, 0), Vec3(0, 64, -29_999_985), Vec3(0, 64, 29_999_984),
    Vec3(0.5, 64, 0), Vec3(False, 64, 0),
])
def test_rejects_invalid_java_coordinates(tmp_path, position):
    with NativeWorldWriter(tmp_path / "world", spawn_platform=False) as writer:
        with pytest.raises(WorldWriteError):
            writer.set_block(put(position))


@pytest.mark.parametrize("state", [
    BlockState.of("minecraft:not_a_real_block"), BlockState.of("mod:repeater"),
    BlockState.of("minecraft:repeater", delay="5"),
    BlockState.of("minecraft:comparator", powered="yes"),
    BlockState.of("minecraft:stone", facing="north"),
    BlockState.of("minecraft:redstone_wire", north="left"),
    BlockState.of("minecraft:redstone_wall_torch", facing="up"),
])
def test_rejects_unknown_blocks_or_invalid_functional_states(tmp_path, state):
    with NativeWorldWriter(tmp_path / "world", spawn_platform=False) as writer:
        with pytest.raises(WorldWriteError):
            writer.set_block(put(Vec3(0, 64, 0), state))


def test_missing_properties_have_explicit_java_defaults():
    state = canonical_block_state(BlockState.of("repeater"))
    assert dict(state.properties) == {"delay": "1", "facing": "north", "locked": "false", "powered": "false"}


def test_saved_state_corruption_is_detected_instead_of_validating_cache(tmp_path):
    world = one_chunk(tmp_path)

    def corrupt(root):
        section = next(section for section in root["sections"] if int(section["Y"]) == 4)
        for entry in section["block_states"]["palette"]:
            if entry["Name"] == "minecraft:stone":
                entry["Name"] = nbtlib.String("minecraft:black_concrete")

    rewrite_chunk(world, corrupt)
    assert NativeWorldReader(world).get_block(Vec3(0, 64, 0)).name == "minecraft:black_concrete"
    with pytest.raises(WorldWriteError, match="readback mismatch"):
        validate_native_world(world)
    with pytest.raises(WorldWriteError, match="readback mismatch"):
        NativeWorldWriter(world)


def test_rejects_wrong_chunk_coordinates(tmp_path):
    world = one_chunk(tmp_path)
    rewrite_chunk(world, lambda root: root.__setitem__("xPos", nbtlib.Int(1)))
    with pytest.raises(WorldWriteError, match="coordinates disagree"):
        validate_native_world(world)


def test_rejects_overlapping_region_sectors(tmp_path):
    world = one_chunk(tmp_path)
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(Vec3(16, 64, 0)))
    path = world / "region" / "r.0.0.mca"
    data = bytearray(path.read_bytes())
    data[4:8] = data[0:4]
    path.write_bytes(data)
    with pytest.raises(WorldWriteError, match="overlapping Anvil"):
        validate_native_world(world)


@pytest.mark.parametrize("corruption", ["truncated", "header", "payload", "compression", "compressed-data"])
def test_rejects_corrupt_anvil_region_records(tmp_path, corruption):
    world = one_chunk(tmp_path)
    path = world / "region" / "r.0.0.mca"
    data = bytearray(path.read_bytes())
    sector = struct.unpack_from(">I", data)[0] >> 8
    start = sector * 4096
    if corruption == "truncated":
        data.pop()
    elif corruption == "header":
        struct.pack_into(">I", data, 0, (1 << 8) | 1)
    elif corruption == "payload":
        struct.pack_into(">I", data, start, 4096)
    elif corruption == "compression":
        data[start + 4] = 127
    else:
        data[start + 5] ^= 255
    path.write_bytes(data)
    with pytest.raises(WorldWriteError):
        validate_native_world(world)


def test_comparator_block_entities_preserve_output_and_are_validated(tmp_path):
    world = tmp_path / "world"
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(Vec3(1, 64, 2), comparator("east", powered=True)))
        writer.validate()
    region = _Region(world / "region" / "r.0.0.mca")
    root = region.read(0)
    entity = root["block_entities"][0]
    assert (int(entity["x"]), int(entity["y"]), int(entity["z"]), int(entity["OutputSignal"])) == (1, 64, 2, 15)
    rewrite_chunk(world, lambda root: root["block_entities"][0].__setitem__("OutputSignal", nbtlib.Int(0)))
    with pytest.raises(WorldWriteError, match="comparator block entity"):
        validate_native_world(world)


def test_refuses_unowned_or_nonempty_destinations(tmp_path):
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "notes.txt").write_text("keep me")
    with pytest.raises(WorldWriteError, match="must be empty"):
        NativeWorldWriter(occupied)
    assert (occupied / "notes.txt").read_text() == "keep me"
    world = one_chunk(tmp_path)
    (world / "shamaos" / "world.json").unlink()
    with pytest.raises(WorldWriteError, match="unowned save"):
        NativeWorldWriter(world)


def test_compaction_bounds_file_growth_on_repeated_saves(tmp_path):
    world = tmp_path / "world"
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        for x in range(16):
            writer.set_block(put(Vec3(x, 64, 0)))
            writer.save()
        assert writer.validate()["assigned_blocks"] == 16
    assert (world / "region" / "r.0.0.mca").stat().st_size == 3 * 4096


def test_mutation_invalidates_previous_success_reports(tmp_path):
    world = tmp_path / "world"
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(Vec3(0, 64, 0)))
        writer.validate()
        assert (world / "shamaos" / "readback.json").is_file()
        writer.set_block(put(Vec3(1, 64, 0)))
        assert not (world / "shamaos" / "readback.json").exists()
        writer.validate()
        writer.set_block(put(Vec3(1, 64, 0)))  # Identical overlap changes nothing.
        assert (world / "shamaos" / "readback.json").is_file()
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(Vec3(2, 64, 0)))
    assert not (world / "shamaos" / "readback.json").exists()
    assert (world / "session.lock").read_bytes() == "☃".encode()


def test_disk_reserve_stops_before_saving_chunks(tmp_path, monkeypatch):
    world = tmp_path / "world"
    with NativeWorldWriter(world, spawn_platform=False) as writer:
        writer.set_block(put(Vec3(0, 64, 0)))
        with monkeypatch.context() as patch:
            from collections import namedtuple
            usage = namedtuple("usage", "total used free")
            patch.setattr("shamaos.worldio.shutil.disk_usage", lambda _path: usage(100, 99, 1))
            with pytest.raises(WorldWriteError, match="64 MiB reserve"):
                writer.save()
            assert list((world / "region").glob("*.mca")) == []
        assert writer.validate()["assigned_blocks"] == 1


def test_session_lock_excludes_other_processes_and_releases_after_close(tmp_path):
    world = one_chunk(tmp_path)
    attempt = """
import sys
from shamaos.worldio import NativeWorldWriter, WorldWriteError
try:
    with NativeWorldWriter(sys.argv[1], spawn_platform=False):
        print('opened')
except WorldWriteError as exc:
    if 'locked by another writer or Minecraft' not in str(exc):
        raise
    print('locked')
"""
    def probe():
        result = subprocess.run(
            [sys.executable, "-c", attempt, str(world)],
            capture_output=True, text=True, timeout=20, check=True,
        )
        return result.stdout.strip()

    with NativeWorldWriter(world, spawn_platform=False) as writer:
        # POSIX record locks belong to the process; closing a separately
        # opened descriptor for this inode would release the test's lock.
        writer._lock.seek(0)
        before = writer._lock.read()
        assert probe() == "locked"
        writer._lock.seek(0)
        assert writer._lock.read() == before
        assert writer.validate()["assigned_blocks"] == 1
    assert probe() == "opened"
    assert validate_native_world(world)["assigned_blocks"] == 1
