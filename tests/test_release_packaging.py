"""Release failures are tested separately from small archive/install fixtures."""
from copy import deepcopy
from contextlib import closing
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import nbtlib as n
import pytest

from shamaos.generator import build_plan, load_config, manifest
from shamaos.hardware.memory import comparator, repeater
from shamaos.installer import closed_world_lock, extract_ready_world, install_world
from shamaos.model import BlockState, Placement, Vec3
from shamaos.release import GATES, validate_candidate, validate_ci, required_partition_job_names
from shamaos.release_acceptance import verify_full_world_acceptance
from shamaos.release_io import extract_zip, file_inventory, inventory_digest, materialize_asset, split_asset, write_zip
from shamaos.schematic import export_litematic, verify_litematic
from shamaos.schematic_collection import export_litematic_asset
from shamaos.worldio import NativeWorldReader, NativeWorldWriter, WorldWriteError, _Region


COMMIT = "a" * 40


def ci_report():
    names = ["world-backend", "rtl", "behavioral-and-redstone",
             "behavioral-partitions (components)", "behavioral-partitions (system-lifecycle)",
             "behavioral-partitions (system-other)", "full-physical-synthesis"]
    names += [f"test ({os}, {python})" for os in ("ubuntu-24.04", "windows-latest") for python in ("3.11", "3.12")]
    names += list(required_partition_job_names())
    return {"head_sha": COMMIT, "conclusion": "success", "status": "completed",
            "path": ".github/workflows/ci.yml", "jobs": [{"name": x, "conclusion": "success"} for x in names]}


def tiny_world(path, *, surface=-61):
    with NativeWorldWriter(path, surface_y=surface, spawn=Vec3(0, surface + 2, 0), spawn_platform=False) as writer:
        writer.set_blocks([
            Placement(Vec3(-1, surface + 1, -1), BlockState.of("minecraft:stone"), "test-only"),
            Placement(Vec3(0, surface + 2, 0), comparator("east", powered=True), "test-only"),
            Placement(Vec3(17, surface + 3, 31), repeater("south", locked=True, delay=4), "test-only"),
        ])
        writer.validate()
    return path


def test_litematic_reopens_exact_negative_coordinates_and_states(tmp_path):
    world = tiny_world(tmp_path / "world")
    path = tmp_path / "test-fixture.litematic"
    report = export_litematic(world, path, name="TEST FIXTURE - NOT THE COMPUTER")
    assert report["assigned_blocks"] == report["non_air_blocks"] == 3
    root = n.load(path)
    assert int(root["Version"]) == 6
    assert int(root["MinecraftDataVersion"]) == 3700
    assert len(root["Regions"]) == 3
    found = {}
    for region in root["Regions"].values():
        local = [int(region["Position"][axis]) for axis in "xyz"]
        size = [int(region["Size"][axis]) for axis in "xyz"]
        # This fixture intentionally has one block per region; its palette
        # entry and relative coordinates can be checked without exporter code.
        assert size == [1, 1, 1]
        assert int(region["BlockStates"][0]) == 1
        state = region["BlockStatePalette"][1]
        position = tuple(report["origin"][i] + local[i] for i in range(3))
        found[position] = str(state["Name"])
        if str(state["Name"]) == "minecraft:comparator":
            assert region["TileEntities"][0]["OutputSignal"] == 15
    assert found == {(-1, -60, -1): "minecraft:stone", (0, -59, 0): "minecraft:comparator",
                     (17, -58, 31): "minecraft:repeater"}
    # Re-export is reproducible; gzip timestamps/filenames are not host dependent.
    other = tmp_path / "again.litematic"
    export_litematic(world, other, name="TEST FIXTURE - NOT THE COMPUTER")
    assert path.read_bytes() == other.read_bytes()
    with pytest.raises(WorldWriteError, match="differs"):
        verify_litematic(path, "0" * 64, report["regions"])


def test_schematic_continuous_palette_packing_crosses_long_boundaries(tmp_path):
    world = tmp_path / "world"
    colors = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray",
              "light_gray", "cyan", "purple", "blue", "brown", "green", "red", "black")
    with NativeWorldWriter(world, spawn_platform=False, surface_y=-61) as writer:
        for index in range(81):
            writer.set_block(Placement(Vec3(index % 9, -60, index // 9),
                BlockState.of(f"minecraft:{colors[index % 16]}_concrete"), "test-only"))
    path = tmp_path / "palette.litematic"
    export_litematic(world, path, name="test-only")
    root = n.load(path)
    region = next(iter(root["Regions"].values()))
    longs = [int(v) & ((1 << 64) - 1) for v in region["BlockStates"]]
    bits = "".join(f"{word:064b}"[::-1] for word in longs)
    # Independent string-bit decoder across 5-bit palette values and 64-bit words.
    for index in range(81):
        value = int(bits[index * 5:index * 5 + 5][::-1], 2)
        assert region["BlockStatePalette"][value]["Name"] == f"minecraft:{colors[index % 16]}_concrete"


@pytest.mark.parametrize("strength", [0, 1, 7, 14, 15])
def test_litematic_preserves_saved_comparator_strength_and_entity_data(tmp_path, strength):
    world = tmp_path / "world"
    point = Vec3(-1, -59, -1)
    with NativeWorldWriter(world, spawn_platform=False, surface_y=-61) as writer:
        writer.set_block(Placement(point, comparator("east", powered=strength > 0), "test-only"))
    source = _Region(world / "region" / "r.-1.-1.mca")
    chunk = source.read(1023)
    entity = chunk["block_entities"][0]
    entity["OutputSignal"] = n.Int(strength)
    entity["keepPacked"] = n.Byte(1)
    source.write(1023, chunk)
    source.compact()
    expected = deepcopy(entity)
    expected.update({axis: n.Int(0) for axis in "xyz"})
    output = tmp_path / "saved-comparator.litematic"
    export_litematic(world, output, name="test-only")
    saved = next(iter(n.load(output)["Regions"].values()))["TileEntities"][0]
    assert saved == expected


def cropped_section_world(path):
    """Three real native sections, each sparse but cropped to exactly 16 cubed."""
    chunks = [(-2, -1), (0, 0), (17, 2)]
    with NativeWorldWriter(path, spawn_platform=False, surface_y=-61) as writer:
        for cx, cz in chunks:
            for local, state in (((0, 0, 0), BlockState.of("minecraft:stone")),
                                 ((15, 15, 15), repeater("south", locked=True, delay=4)),
                                 ((7, 2, 3), comparator("east", powered=True)),
                                 ((4, 1, 4), BlockState.of("minecraft:air"))):
                writer.set_block(Placement(Vec3(cx * 16 + local[0], local[1], cz * 16 + local[2]),
                                           state, "test-only"))
    for strength, (cx, cz) in zip((1, 7, 14), chunks):
        source = _Region(path / "region" / f"r.{cx // 32}.{cz // 32}.mca")
        slot = (cx & 31) + (cz & 31) * 32
        chunk = source.read(slot)
        chunk["block_entities"][0]["OutputSignal"] = n.Int(strength)
        chunk["block_entities"][0]["keepPacked"] = n.Byte(1)
        tick = {"x": n.Int(cx * 16 + 7), "y": n.Int(2), "z": n.Int(cz * 16 + 3),
                "t": n.Int(7), "p": n.Int(-1)}
        chunk["block_ticks"] = n.List[n.Compound]([n.Compound({"i": n.String("minecraft:comparator"), **tick})])
        chunk["fluid_ticks"] = n.List[n.Compound]([n.Compound({"i": n.String("minecraft:water"), **tick})])
        source.write(slot, chunk)
        source.compact()
    return path


def decoded_schematic_cells(root, origin):
    """Independent bit-string decoder with common absolute world coordinates."""
    cells = {}
    for region in root["Regions"].values():
        position = [origin[i] + int(region["Position"][axis]) for i, axis in enumerate("xyz")]
        size = [int(region["Size"][axis]) for axis in "xyz"]
        palette = region["BlockStatePalette"]
        width = max(2, (len(palette) - 1).bit_length())
        bits = "".join(f"{int(word) & ((1 << 64) - 1):064b}"[::-1] for word in region["BlockStates"])
        for y in range(size[1]):
            for z in range(size[2]):
                for x in range(size[0]):
                    offset = ((y * size[2] + z) * size[0] + x) * width
                    state = palette[int(bits[offset:offset + width][::-1], 2)]
                    point = position[0] + x, position[1] + y, position[2] + z
                    assert point not in cells
                    cells[point] = state.snbt()
    return cells


@pytest.mark.parametrize("native_ownership_tags", (True, False))
def test_collection_reconstructs_every_region_at_one_anchor_without_dense_gaps(tmp_path, monkeypatch, native_ownership_tags):
    import shamaos.schematic as schematic
    world = cropped_section_world(tmp_path / "world")
    if not native_ownership_tags:
        for path in (world / "region").glob("*.mca"):
            region = _Region(path)
            for slot in region.locations():
                chunk = region.read(slot)
                for section in chunk["sections"]:
                    section.pop("shamaos_written", None)
                region.write(slot, chunk)
            region.compact()
    whole_path = tmp_path / "whole.litematic"
    whole = export_litematic(world, whole_path, name="TEST ONLY")
    root = n.load(whole_path)
    expected_regions = {key: value.snbt() for key, value in root["Regions"].items()}
    expected_cells = decoded_schematic_cells(root, whole["origin"])
    monkeypatch.setattr(schematic, "_METADATA_COUNT_LIMIT", 4096)
    asset, report = export_litematic_asset(world, tmp_path / "ShamaOS.litematic", name="TEST ONLY")
    assert asset.name == "ShamaOS-schematics.zip"
    assert not (tmp_path / "ShamaOS.litematic").exists()
    with zipfile.ZipFile(asset) as archive:
        index = json.loads(archive.read("schematic-index.json"))
        assert index == report
        assert "SAME x/y/z anchor" in archive.read("PLACEMENT.txt").decode()
        assert set(archive.namelist()) == {"schematic-index.json", "PLACEMENT.txt", *[p["name"] for p in index["parts"]]}
        found_regions, found_cells = {}, {}
        for part in index["parts"]:
            payload = archive.read(part["name"])
            assert len(payload) == part["bytes"]
            assert hashlib.sha256(payload).hexdigest() == part["sha256"]
            saved = tmp_path / part["name"]
            saved.write_bytes(payload)
            verify_litematic(saved, part["report"]["semantic_sha256"], part["report"]["regions"])
            part_root = n.load(saved)
            assert int(part_root["Version"]) == 6
            assert part["report"]["origin"] == whole["origin"]
            assert len(part_root["Regions"]) == 1
            for field, expected in (("RegionCount", 1), ("TotalBlocks", 3), ("TotalVolume", 4096)):
                assert isinstance(part_root["Metadata"][field], n.Int)
                assert int(part_root["Metadata"][field]) == expected
            for key, value in part_root["Regions"].items():
                assert key not in found_regions
                found_regions[key] = value.snbt()
            cells = decoded_schematic_cells(part_root, index["origin"])
            assert not found_cells.keys() & cells.keys()
            found_cells.update(cells)
    assert found_regions == expected_regions  # Includes exact palette, analog NBT and both tick lists.
    assert found_cells == expected_cells
    assert found_cells[(-28, 1, -12)] == '{Name: "minecraft:air"}'  # Owned AIR survives.
    for key in ("origin", "min", "max", "assigned_blocks", "non_air_blocks", "regions", "total_volume", "semantic_sha256"):
        assert index[key] == whole[key]
    assert index["assigned_blocks"] == 12 and index["non_air_blocks"] == 9
    assert index["total_volume"] == 3 * 4096
    assert index["placement"]["all_parts_use_same_anchor"] is True
    assert index["placement"]["anchor_source_coordinates"] == whole["origin"]
    repeat = tmp_path / "repeat"
    repeat.mkdir()
    repeated, _ = export_litematic_asset(world, repeat / "ShamaOS.litematic", name="TEST ONLY")
    assert repeated.read_bytes() == asset.read_bytes()


@pytest.mark.parametrize("limit,region_counts", [(3, [3]), (2, [2, 1]), (1, [1, 1, 1])])
def test_collection_obeys_exact_metadata_count_boundaries(tmp_path, monkeypatch, limit, region_counts):
    import shamaos.schematic as schematic
    world = tiny_world(tmp_path / "world")
    monkeypatch.setattr(schematic, "_METADATA_COUNT_LIMIT", limit)
    asset, report = export_litematic_asset(world, tmp_path / "ShamaOS.litematic", name="TEST ONLY")
    if limit == 3:
        assert asset.name == "ShamaOS.litematic"
        direct = tmp_path / "direct.litematic"
        assert export_litematic(world, direct, name="TEST ONLY") == report
        assert direct.read_bytes() == asset.read_bytes()
    else:
        assert [p["report"]["regions"] for p in report["parts"]] == region_counts
        for part in report["parts"]:
            for key in ("regions", "non_air_blocks", "total_volume"):
                assert part["report"][key] <= limit
        direct = tmp_path / "direct.litematic"
        with pytest.raises(WorldWriteError, match="signed 32-bit"):
            export_litematic(world, direct, name="TEST ONLY")
        assert not direct.exists()
    assert report["regions"] == report["non_air_blocks"] == report["total_volume"] == 3


def test_collection_rejects_an_indivisible_region_without_partial_output(tmp_path, monkeypatch):
    import shamaos.schematic as schematic
    world = cropped_section_world(tmp_path / "world")
    monkeypatch.setattr(schematic, "_METADATA_COUNT_LIMIT", 4095)
    with pytest.raises(WorldWriteError, match="signed 32-bit"):
        export_litematic_asset(world, tmp_path / "ShamaOS.litematic", name="TEST ONLY")
    assert {p.name for p in tmp_path.iterdir()} == {"world"}


@pytest.mark.parametrize("existing", ["ShamaOS.litematic", "ShamaOS-schematics.zip"])
def test_collection_never_overwrites_existing_output(tmp_path, monkeypatch, existing):
    import shamaos.schematic as schematic
    world = tiny_world(tmp_path / "world")
    monkeypatch.setattr(schematic, "_METADATA_COUNT_LIMIT", 2)
    path = tmp_path / existing
    path.write_bytes(b"keep existing download")
    with pytest.raises(FileExistsError):
        export_litematic_asset(world, tmp_path / "ShamaOS.litematic", name="TEST ONLY")
    assert path.read_bytes() == b"keep existing download"
    assert {p.name for p in tmp_path.iterdir()} == {"world", existing}


def test_collection_removes_every_staged_part_after_later_readback_failure(tmp_path, monkeypatch):
    import shamaos.schematic as schematic
    world = tiny_world(tmp_path / "world")
    monkeypatch.setattr(schematic, "_METADATA_COUNT_LIMIT", 1)
    real_verify, calls = schematic.verify_litematic, []

    def fail_second(path, *args, **kwargs):
        calls.append(path.name)
        if len(calls) == 2:
            raise WorldWriteError("simulated second-part readback failure")
        return real_verify(path, *args, **kwargs)

    monkeypatch.setattr(schematic, "verify_litematic", fail_second)
    with pytest.raises(WorldWriteError, match="second-part"):
        export_litematic_asset(world, tmp_path / "ShamaOS.litematic", name="TEST ONLY")
    assert len(calls) == 2
    assert {p.name for p in tmp_path.iterdir()} == {"world"}


@pytest.mark.parametrize("replacement", [b"modified", b"short", b"original-extra"])
def test_archive_binds_streamed_bytes_to_the_expected_inventory(tmp_path, replacement):
    source = tmp_path / "source.bin"
    source.write_bytes(b"original")
    expected = {"world/source.bin": {"bytes": 8, "sha256": hashlib.sha256(b"original").hexdigest()}}
    source.write_bytes(replacement)
    with pytest.raises(WorldWriteError, match="accepted inventory"):
        write_zip(tmp_path / "changed.zip", {"world/source.bin": source}, expected_inventory=expected)


def test_archive_expected_inventory_round_trips_empty_and_multichunk_files(tmp_path):
    payload = b"physical-world-data" * 65536
    source, empty = tmp_path / "source.bin", tmp_path / "empty.bin"
    source.write_bytes(payload)
    empty.write_bytes(b"")
    files = {"world/data.bin": source, "world/empty.bin": empty}
    expected = {name: {"bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                for name, path in files.items()}
    output = tmp_path / "accepted.zip"
    write_zip(output, files, expected_inventory=expected)
    with zipfile.ZipFile(output) as archive:
        assert archive.read("world/data.bin") == payload
        assert archive.read("world/empty.bin") == b""


def test_archive_rehashes_actual_members_after_compression(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    source.write_bytes(b"original")
    expected = {"world/data.bin": {"bytes": 8, "sha256": hashlib.sha256(b"original").hexdigest()}}
    real_open = zipfile.ZipFile.open

    class CorruptingMember:
        def __init__(self, member): self.member = member
        def __enter__(self): self.member.__enter__(); return self
        def __exit__(self, *args): return self.member.__exit__(*args)
        def write(self, data): return self.member.write(data.replace(b"original", b"modified"))

    def corrupt_member(archive, name, mode="r", *args, **kwargs):
        member = real_open(archive, name, mode, *args, **kwargs)
        return CorruptingMember(member) if mode == "w" else member

    monkeypatch.setattr(zipfile.ZipFile, "open", corrupt_member)
    output = tmp_path / "bad-readback.zip"
    with pytest.raises(WorldWriteError, match="readback differs from accepted inventory"):
        write_zip(output, {"world/data.bin": source}, expected_inventory=expected)
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None  # CRC alone accepts the wrong bytes.
        assert archive.read("world/data.bin") == b"modified"


def test_archive_crc_readback_failure_has_a_release_diagnostic(tmp_path, monkeypatch):
    source, output = tmp_path / "source.bin", tmp_path / "crc.zip"
    source.write_bytes(b"original")
    expected = {"data.bin": {"bytes": 8, "sha256": hashlib.sha256(b"original").hexdigest()}}
    close = zipfile.ZipFile.close

    def corrupt_crc(archive):
        writing = archive.mode == "x" and archive.fp is not None
        close(archive)
        if writing:
            data = bytearray(output.read_bytes())
            data[data.index(b"PK\x01\x02") + 16] ^= 1
            output.write_bytes(data)

    monkeypatch.setattr(zipfile.ZipFile, "close", corrupt_crc)
    with pytest.raises(WorldWriteError, match="Archive readback failed"):
        write_zip(output, {"data.bin": source}, expected_inventory=expected)


def test_archive_round_trip_split_join_and_missing_parts(tmp_path):
    files = tmp_path / "files"
    files.mkdir()
    (files / "hello.txt").write_text("hello\n", encoding="utf-8")
    archive = tmp_path / "world.zip"
    write_zip(archive, {"hello.txt": files / "hello.txt"})
    expected = file_inventory(files)
    original = archive.read_bytes()
    descriptor = split_asset(archive, part_bytes=25)
    joined = materialize_asset(tmp_path, descriptor, tmp_path / "joined.zip")
    assert joined.read_bytes() == original
    extract_zip(joined, tmp_path / "unpacked", inventory=expected)
    assert file_inventory(tmp_path / "unpacked") == expected
    (tmp_path / descriptor["parts"][1]["name"]).unlink()
    with pytest.raises(WorldWriteError, match="missing or incomplete"):
        materialize_asset(tmp_path, descriptor, tmp_path / "failed.zip")
    assert not (tmp_path / "failed.zip").exists()


@pytest.mark.parametrize("name", ["../outside", "/absolute", "C:/drive", "a\\b", "normal/../../outside"])
def test_archive_rejects_unsafe_paths_without_leaving_output(tmp_path, name):
    path = tmp_path / "bad.zip"
    stored = name.replace("\\", "/")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(stored, "bad")
    if stored != name:
        # ZipInfo itself normalizes os.sep while writing on Windows. Replace
        # both equal-length filename fields after ZIP creation so every platform
        # actually reads a malicious backslash from the saved archive bytes.
        raw = path.read_bytes()
        assert raw.count(stored.encode()) == 2
        path.write_bytes(raw.replace(stored.encode(), name.encode()))
    with pytest.raises(WorldWriteError, match="Unsafe"):
        extract_zip(path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_archive_rejects_case_duplicate_and_corrupt_expected_hash(tmp_path):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a", "one")
        archive.writestr("A", "two")
    with pytest.raises(WorldWriteError, match="Duplicate"):
        extract_zip(path, tmp_path / "out")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a", "one")
    with pytest.raises(WorldWriteError, match="check failed"):
        extract_zip(path, tmp_path / "out", inventory={"a": {"bytes": 3, "sha256": "0" * 64}})


def test_installer_preserves_original_and_existing_chunks_and_relocates_comparator(tmp_path):
    source = tiny_world(tmp_path / "Original")
    template = tiny_world(tmp_path / "TEMPLATE-TEST-ONLY")
    (source / "playerdata").mkdir()
    (source / "playerdata" / "player.dat").write_bytes(b"existing player inventory")
    before = file_inventory(source)
    old_record = _Region(source / "region" / "r.0.0.mca").record(0)
    output = tmp_path / "New"
    report = install_world(template, source, output, console={"x": 0, "y": -59, "z": 0},
        source_commit=COMMIT, setup_steps=["Console /tp @s {x} {y} {z}"])
    assert file_inventory(source) == before
    assert (output / "playerdata" / "player.dat").read_bytes() == b"existing player inventory"
    assert _Region(output / "region" / "r.0.0.mca").record(0) == old_record
    offset = report["offset_blocks"][0]
    assert offset >= 512 and offset % 16 == 0
    reader = NativeWorldReader(output)
    assert reader.get_block(Vec3(offset, -59, 0)) == comparator("east", powered=True)
    assert reader.get_block(Vec3(offset, -61, 0)).name == "minecraft:grass_block"
    assert reader.get_block(Vec3(offset, -64, 0)).name == "minecraft:bedrock"
    assert reader.get_block(Vec3(0, -59, 0)) == comparator("east", powered=True)
    assert report["copied_files_verified"] == len(before)
    assert report["installed_chunks"] == 3


def test_installed_ownership_survives_native_save_at_translated_coordinates(tmp_path):
    import sqlite3

    source = tiny_world(tmp_path / "Original")
    template = tiny_world(tmp_path / "TEMPLATE-TEST-ONLY")
    air = Vec3(-18, -59, -18)
    with NativeWorldWriter(template, spawn_platform=False) as writer:
        writer.set_block(Placement(air, BlockState.of("minecraft:air"), "test-only"))
    for path in (template / "region").glob("*.mca"):
        region = _Region(path)
        for slot in region.locations():
            root = region.read(slot)
            for section in root["sections"]:
                section.pop("shamaos_written", None)
            region.write(slot, root)
        region.compact()
    original, template_before = file_inventory(source), file_inventory(template)
    output = tmp_path / "Installed"
    report = install_world(template, source, output, offset_chunks=(64, -64),
        console={"x": 0, "y": -59, "z": 0}, source_commit=COMMIT, setup_steps=[])
    assert file_inventory(source) == original
    assert file_inventory(template) == template_before
    assert report["offset_blocks"] == [1024, 0, -1024]
    index = output / "shamaos-install" / "ownership.sqlite3"
    assert index.is_file()
    with closing(sqlite3.connect(index)) as db:
        chunks = db.execute("SELECT x,z FROM chunks ORDER BY x,z").fetchall()
    assert set(chunks) == {(x + 64, z - 64) for x, z in ((-2, -2), (-1, -1), (0, 0), (1, 1))}
    # A second independent native reserialization must not undo the installer's
    # translated ownership, including an AIR-only above-ground section.
    for cx, cz in chunks:
        region = _Region(output / "region" / f"r.{cx // 32}.{cz // 32}.mca")
        slot = (cx & 31) + (cz & 31) * 32
        root = region.read(slot)
        for section in root["sections"]:
            section.pop("shamaos_written", None)
        region.write(slot, root)
        region.compact()
    reader = NativeWorldReader(output, max_cached_chunks=1)
    translated_air = air.offset(1024, 0, -1024)
    section = reader.chunk(translated_air.x // 16, translated_air.z // 16).sections[translated_air.y // 16]
    cell = ((translated_air.y & 15) << 8) | ((translated_air.z & 15) << 4) | (translated_air.x & 15)
    assert section.assigned[cell >> 3] & (1 << (cell & 7))
    assert not any(reader.chunk(translated_air.x // 16, translated_air.z // 16).sections[-4].assigned[:4 * 32])
    assert reader.get_block(Vec3(1024, -59, -1024)) == comparator("east", powered=True)
    assert file_inventory(source) == original
    index.unlink()
    with pytest.raises(WorldWriteError, match="ownership ledger"):
        NativeWorldReader(output)


def test_installer_rejects_overlap_height_and_existing_output_without_mutation(tmp_path):
    source = tiny_world(tmp_path / "original")
    template = tiny_world(tmp_path / "template")
    before = file_inventory(source)
    kwargs = {"console": {"x": 0, "y": -59, "z": 0}, "source_commit": COMMIT, "setup_steps": ["Start"]}
    with pytest.raises(WorldWriteError, match="already has saved chunks"):
        install_world(template, source, tmp_path / "out", offset_chunks=(0, 0), **kwargs)
    high = tiny_world(tmp_path / "high", surface=0)
    with pytest.raises(WorldWriteError, match="different ground height"):
        install_world(template, high, tmp_path / "out", **kwargs)
    with pytest.raises(WorldWriteError, match="already exists"):
        install_world(template, source, source, **kwargs)
    assert file_inventory(source) == before
    assert not (tmp_path / "out").exists()


def test_installer_lock_rejects_world_in_another_process(tmp_path):
    source = tiny_world(tmp_path / "original")
    template = tiny_world(tmp_path / "template")
    code = """from pathlib import Path
from shamaos.installer import install_world
from shamaos.worldio import WorldWriteError
import sys
try:
 install_world(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), console={'x':0,'y':-59,'z':0}, source_commit='a'*40, setup_steps=['start'])
except WorldWriteError as exc:
 print(exc)
 sys.exit(3)
"""
    with NativeWorldWriter(source, spawn_platform=False, surface_y=-61):
        result = subprocess.run([sys.executable, "-c", code, str(template), str(source), str(tmp_path / "out")],
                                capture_output=True, text=True)
    assert result.returncode == 3
    assert "Close Minecraft" in result.stdout
    assert not (tmp_path / "out").exists()


def test_shared_world_lock_allows_independent_inventory_and_copy_reads(tmp_path):
    import shutil
    world = tiny_world(tmp_path / "world")
    expected = file_inventory(world)
    with closed_world_lock(world):
        assert file_inventory(world) == expected
        shutil.copytree(world, tmp_path / "copy")
        assert file_inventory(tmp_path / "copy") == expected
    assert file_inventory(world) == expected


def test_installer_lock_survives_inventory_and_complete_copy(tmp_path, monkeypatch):
    import shamaos.installer as installer
    source = tiny_world(tmp_path / "original")
    template = tiny_world(tmp_path / "template")
    real_copy = installer._copy_locked_world
    checked = []
    code = """from shamaos.worldio import NativeWorldWriter, WorldWriteError
import sys
try:
 with NativeWorldWriter(sys.argv[1], spawn_platform=False, surface_y=-61):
  pass
except WorldWriteError as exc:
 print(exc)
 sys.exit(3)
"""
    def copy_then_probe(source, staging, lock_stream):
        real_copy(source, staging, lock_stream)
        result = subprocess.run([sys.executable, "-c", code, str(source)], capture_output=True, text=True)
        assert result.returncode == 3, result.stdout + result.stderr
        assert "locked by another writer" in result.stdout
        checked.append(True)
    monkeypatch.setattr(installer, "_copy_locked_world", copy_then_probe)
    install_world(template, source, tmp_path / "out", console={"x": 0, "y": -59, "z": 0},
        source_commit=COMMIT, setup_steps=["start"])
    assert checked == [True]


def test_pending_ticks_survive_installer_translation_and_schematic_export(tmp_path):
    source = tiny_world(tmp_path / "original")
    template = tiny_world(tmp_path / "template")
    region = _Region(template / "region" / "r.0.0.mca")
    chunk = region.read(0)
    tick = n.Compound({"i": n.String("minecraft:comparator"), "x": n.Int(0), "y": n.Int(-59),
                       "z": n.Int(0), "t": n.Int(7), "p": n.Int(-1)})
    chunk["block_ticks"] = n.List[n.Compound]([tick])
    chunk["fluid_ticks"] = n.List[n.Compound]([n.Compound({**tick, "i": n.String("minecraft:water")})])
    region.write(0, chunk)
    region.compact()
    result = install_world(template, source, tmp_path / "out", console={"x": 0, "y": -59, "z": 0},
        source_commit=COMMIT, setup_steps=["start"], offset_chunks=(64, -64))
    translated = _Region(tmp_path / "out" / "region" / "r.2.-2.mca").read(0)
    for field in ("block_ticks", "fluid_ticks"):
        assert translated[field][0]["x"] == 1024
        assert translated[field][0]["z"] == -1024
        assert translated[field][0]["t"] == 7
        assert translated[field][0]["p"] == -1
    assert result["offset_blocks"] == [1024, 0, -1024]
    path = tmp_path / "pending.litematic"
    export_litematic(template, path, name="test-only")
    section = next(region for region in n.load(path)["Regions"].values() if region["PendingBlockTicks"])
    assert section["PendingBlockTicks"][0]["Time"] == 7
    assert section["PendingBlockTicks"][0]["Priority"] == -1
    assert section["PendingBlockTicks"][0]["x"] == section["PendingBlockTicks"][0]["z"] == 0
    assert section["PendingFluidTicks"][0]["Fluid"] == "minecraft:water"


@pytest.mark.parametrize("folder", ["entities", "poi", "data", "DIM-1", "dimensions"])
def test_installer_rejects_unhandled_coordinate_sidecars(tmp_path, folder):
    source = tiny_world(tmp_path / "original")
    template = tiny_world(tmp_path / "template")
    (template / folder).mkdir()
    (template / folder / "unknown.dat").write_bytes(b"coordinates")
    with pytest.raises(WorldWriteError, match="cannot safely relocate"):
        install_world(template, source, tmp_path / "out", console={"x": 0, "y": -59, "z": 0},
            source_commit=COMMIT, setup_steps=["start"])
    assert not (tmp_path / "out").exists()


def test_ready_world_extraction_is_verified_and_atomic(tmp_path, monkeypatch):
    template = tiny_world(tmp_path / "template")
    expected = file_inventory(template)
    extract_ready_world(template, tmp_path / "ready", expected)
    assert file_inventory(tmp_path / "ready") == expected
    bad = deepcopy(expected)
    bad["level.dat"]["sha256"] = "0" * 64
    with pytest.raises(WorldWriteError, match="file check"):
        extract_ready_world(template, tmp_path / "bad", bad)
    assert not (tmp_path / "bad").exists()
    assert not list(tmp_path.glob(".bad-unpack-*"))


def test_failed_install_removes_staging_and_never_changes_original(tmp_path, monkeypatch):
    source = tiny_world(tmp_path / "original")
    template = tiny_world(tmp_path / "template")
    before = file_inventory(source)
    def fail_write(*args):
        raise OSError("simulated disk failure")
    monkeypatch.setattr(_Region, "write", fail_write)
    with pytest.raises(OSError, match="simulated disk failure"):
        install_world(template, source, tmp_path / "out", console={"x": 0, "y": -59, "z": 0},
            source_commit=COMMIT, setup_steps=["start"])
    assert file_inventory(source) == before
    assert not (tmp_path / "out").exists()
    assert not list(tmp_path.glob(".out-install-*"))


def test_ci_gate_requires_exact_commit_and_all_real_jobs():
    report = ci_report()
    validate_ci(report, COMMIT)
    for modify in (lambda r: r.update(head_sha="b" * 40), lambda r: r["jobs"].pop(),
                   lambda r: r["jobs"][0].update(conclusion="skipped")):
        bad = deepcopy(report)
        modify(bad)
        with pytest.raises(WorldWriteError):
            validate_ci(bad, COMMIT)


@pytest.mark.parametrize("kind", ["platform", "partition"])
@pytest.mark.parametrize("fault", ["duplicate", "invented", "wrong-module"])
def test_ci_same_job_count_cannot_hide_missing_matrix_entry(kind, fault):
    report = ci_report()
    prefix = "test (" if kind == "platform" else "full-physical-partitions ("
    rows = [job for job in report["jobs"] if job["name"].startswith(prefix)]
    if fault == "duplicate":
        rows[-1]["name"] = rows[0]["name"]
    elif fault == "invented":
        rows[-1]["name"] = prefix + "unbuilt)"
    else:
        name = rows[-1]["name"]
        rows[-1]["name"] = name.replace(name.split(", ")[1] if kind == "partition" else "3.12",
                                         "wrong-source")
    with pytest.raises(WorldWriteError, match="distinct|exact production"):
        validate_ci(report, COMMIT)


def test_ci_matrix_covers_the_actual_direct_production_children():
    import re
    from shamaos.system_build import CLOCK_CONTROL_CHILDREN, PARTITION_SPECS

    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    section = workflow.split("\n  full-physical-partitions:", 1)[1].split("\n    steps:", 1)[0]
    entries = re.findall(r"- instance: (\w+)\s+module: (\w+)\s+index: (\d+)", section)
    assert entries == [(instance, module, str(index))
                       for index, (instance, module) in enumerate(PARTITION_SPECS)]
    assert ("u_clock_control", "shama_clock_control") in PARTITION_SPECS
    assert dict(CLOCK_CONTROL_CHILDREN) == {
        "u_raw_counter": "shama_raw_counter", "u_counter_release": "shama_counter_release",
        "u_startup": "shama_startup_control", "u_step": "shama_step_control"}
    assert "artifacts/partition-${{ matrix.instance }}-${{ matrix.module }}-u_*.json" in workflow
    assert "artifacts/partition-${{ matrix.instance }}-${{ matrix.module }}-u_*.yosys.log" in workflow


@pytest.fixture
def component_artifact_layout(tmp_path):
    """Materialize v4's concrete multi-path root and subsequent download."""
    import posixpath
    from pathlib import PurePosixPath

    def download(search_paths, destination):
        # These CI inputs are concrete paths. Wildcard roots need a different
        # glob model and must not silently pass this contract guard.
        assert search_paths and all(not any(char in path for char in "*?![]") for path in search_paths)
        artifact_root = PurePosixPath(posixpath.commonpath(search_paths))
        report = PurePosixPath("build/required/components/report.json")
        member = report.relative_to(artifact_root)
        checkout = tmp_path / "downloaded-job"
        target = checkout / Path(destination) / Path(member)
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({"partition": "components", "fixture": "artifact-layout-only"}))
        return artifact_root, member, checkout, target

    return download


def test_components_artifact_download_preserves_the_aggregate_report_path(component_artifact_layout):
    import re
    from pathlib import PurePosixPath

    workflow = Path(".github/workflows/ci.yml").read_text()
    upload = workflow.split("      - name: Archive circuit results and saved-world fixtures\n", 1)[1]
    upload = upload.split("      - name: Archive processor and OS integration results\n", 1)[0]
    paths = upload.split("          path: |\n", 1)[1].split("          retention-days:", 1)[0]
    paths = [line.strip() for line in paths.splitlines() if line.strip()]
    aggregate = workflow.split("\n  behavioral-and-redstone:", 1)[1]
    name = re.escape("name: shamaos-behavior-components-${{ github.sha }}")
    destination = re.search(name + r"\n\s+path: (\S+)", aggregate).group(1)
    reports = re.search(r"^\s+--reports (\S+)", aggregate, re.MULTILINE).group(1)
    artifact_root, member, checkout, downloaded = component_artifact_layout(paths, destination)
    expected = checkout / reports / "components/report.json"
    assert artifact_root == PurePosixPath("build"), "components artifact must retain build/ as its root"
    assert member == PurePosixPath("required/components/report.json")
    assert downloaded == expected
    # This is the same filesystem location read by required_regressions verify,
    # not merely the occurrence of a path string in the workflow.
    assert json.loads(expected.read_text())["partition"] == "components"


def test_repo_root_patch_upload_reproduces_the_old_double_build_prefix(component_artifact_layout):
    from pathlib import PurePosixPath

    old_paths = ["build/required/components", "build/mchprs-owned/terrain-engine-provenance.json",
                 "tools/mchprs-owned-compiler.patch"]
    artifact_root, member, checkout, downloaded = component_artifact_layout(old_paths, "build/combined")
    assert artifact_root == PurePosixPath(".")
    assert member == PurePosixPath("build/required/components/report.json")
    assert downloaded == checkout / "build/combined/build/required/components/report.json"
    expected = checkout / "build/combined/required/components/report.json"
    assert not expected.exists()
    with pytest.raises(FileNotFoundError):
        expected.read_text()


def test_components_staged_owned_patch_matches_the_recorded_digest(tmp_path, monkeypatch):
    import ast
    import hashlib
    import textwrap

    workflow = Path(".github/workflows/ci.yml").read_text()
    step = workflow.split("      - name: Build streamed and dense native-world terrain engines\n", 1)[1]
    step = step.split("      - name: Run every assigned required regression\n", 1)[0]
    program = step.split("python - <<'PY'\n", 1)[1].split("          PY\n", 1)[0]
    tree = ast.parse(textwrap.dedent(program))
    start = next(i for i, node in enumerate(tree.body) if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "owned_patch" for target in node.targets))
    staging = ast.Module(body=tree.body[start:start + 4], type_ignores=[])
    patch = Path("tools/mchprs-owned-compiler.patch").read_bytes()
    digest = hashlib.sha256(patch).hexdigest()
    pinned = json.loads(Path("tests/mchprs_sparse_runtime/pinned-source-provenance.json").read_text())
    assert digest == pinned["owned_compiler"]["patch_sha256"]
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/mchprs-owned-compiler.patch").write_bytes(patch)
    metadata = tmp_path / "build/mchprs-owned/terrain-engine-provenance.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(json.dumps({"owned_compiler_patch_sha256": digest}))
    monkeypatch.chdir(tmp_path)
    # Execute the actual CI staging statements, without running Cargo or a native world.
    exec(compile(staging, "ci-owned-patch-staging", "exec"),
         {"Path": Path, "json": json, "hashlib": hashlib})
    staged = Path("build/mchprs-owned/mchprs-owned-compiler.patch")
    assert staged.read_bytes() == patch
    assert hashlib.sha256(staged.read_bytes()).hexdigest() == digest


def test_required_native_ci_builds_and_exports_the_compiled_capable_runner():
    import re
    import tomllib

    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    section = workflow.split("\n  behavioral-partitions:", 1)[1].split("\n  behavioral-and-redstone:", 1)[0]
    environment = dict(re.findall(r"^      (SHAMA_\w+): (.+)$", section, re.MULTILINE))
    assert environment["SHAMA_REQUIRE_OWNED_RUNTIME"] == '"1"'
    for kind, binary in [("COMPILED", "shama-dense-world-check-terrain-owned"),
                         ("SPARSE_COMPILED", "shama-sparse-world-check-terrain-owned")]:
        assert environment["SHAMA_MCHPRS_" + kind + "_RUNNER"] == "${{ github.workspace }}/build/mchprs-owned/target/release/" + binary
        assert "build/mchprs-owned/target/release/" + binary in section
    assert "'--compiled', '--build', '--test'" in section
    assert "'build/mchprs-owned/terrain-owned-runner/Cargo.toml'" in section
    assert "'-p', 'mchprs_redpiler'" in section
    assert "tools/mchprs-owned-compiler.patch" in section
    for name in ["mchprs_runtime", "mchprs_sparse_runtime"]:
        manifest = tomllib.loads((Path("tests") / name / "Cargo.toml").read_text())
        assert manifest["features"]["owned_compiler"] == ["compiled"]
        assert "patch" not in manifest  # Normal builds never point into a private checkout.


def labeled_candidate(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    world = tiny_world(candidate / "world")
    config = load_config("configs/default.toml")
    generated = manifest(config, build_plan(config))
    generated.update(source={"base_revision": COMMIT, "working_tree_dirty": False},
        physical_generation_status="generated-topology-readback-verified",
        stage_counts={"synthesized-soc": 1, "system-infrastructure": 1, "system-interconnect": 1})
    (candidate / "generated-manifest.json").write_text(json.dumps(generated))
    (candidate / "evidence").mkdir()
    evidence = candidate / "evidence" / "test-only.json"
    evidence.write_text('{"description":"FAKE LABELS FOR NEGATIVE TEST ONLY"}')
    acceptance = {"format": "shamaos-full-world-acceptance-v1", "scope": "complete-machine", "status": "passed",
        "source_commit": COMMIT, "world_inventory_sha256": inventory_digest(file_inventory(world)),
        "observed_capacity_bytes": {"ram": generated["logical_ram_bytes"], "cache": generated["cache_bytes"],
                                   "vram": generated["vram_bytes"], "flash": generated["flash_bytes"]},
        "gates": {name: {"status": "passed", "scope": "complete-machine", "evidence": [{"path": "evidence/test-only.json",
                    "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest()}]} for name in GATES},
        "runtime": {"name": "test-only", "version": "test", "clock": "test", "loading": "test",
                    "setup_steps": ["test"], "render_distance": 1, "simulation_distance": 1},
        "installer_setup_steps": ["test"], "console": {"x": 0, "y": -59, "z": 0}}
    (candidate / "acceptance.json").write_text(json.dumps(acceptance))
    return candidate, acceptance


def test_fixture_cannot_be_released_even_with_copied_full_capacity_labels(tmp_path):
    candidate, _ = labeled_candidate(tmp_path)
    with pytest.raises(WorldWriteError, match="too small"):
        validate_candidate(candidate, COMMIT, ci_report())


def test_candidate_fails_missing_runtime_gate_changed_world_and_missing_evidence(tmp_path):
    candidate, acceptance = labeled_candidate(tmp_path)
    for name in GATES:
        bad = deepcopy(acceptance)
        bad["gates"][name]["status"] = "not-run"
        (candidate / "acceptance.json").write_text(json.dumps(bad))
        with pytest.raises(WorldWriteError, match=f"gate remains open: {name}"):
            validate_candidate(candidate, COMMIT, ci_report())
    (candidate / "acceptance.json").write_text(json.dumps(acceptance))
    (candidate / "world" / "changed.txt").write_text("changed")
    with pytest.raises(WorldWriteError, match="accepted runtime snapshot"):
        validate_candidate(candidate, COMMIT, ci_report())
    (candidate / "evidence" / "test-only.json").unlink()
    with pytest.raises(WorldWriteError, match="Missing or changed"):
        validate_candidate(candidate, COMMIT, ci_report())


def test_invented_pass_records_cannot_certify_complete_world_runtime(tmp_path):
    candidate, acceptance = labeled_candidate(tmp_path)
    digest = acceptance["world_inventory_sha256"]
    with pytest.raises(WorldWriteError, match="not a source/world-bound"):
        verify_full_world_acceptance(candidate, acceptance, commit=COMMIT, world_digest=digest)
    # Even correctly shaped, source-bound claims cannot invent a trusted runner.
    acceptance["runner"] = "invented-full-world-runner"
    report = {"format": "shamaos-full-world-trace-v1", "scope": "complete-machine",
              "source_commit": COMMIT, "world_inventory_sha256": digest,
              "runner": acceptance["runner"], "gates": list(GATES), "status": "passed"}
    (candidate / "evidence" / "test-only.json").write_text(json.dumps(report))
    with pytest.raises(WorldWriteError, match="no supported full-world acceptance validator exists"):
        verify_full_world_acceptance(candidate, acceptance, commit=COMMIT, world_digest=digest)


@pytest.mark.parametrize("multipart,binary_split", [(False, False), (True, False), (True, True)])
def test_only_package_writes_all_artifacts_after_mocked_acceptance(tmp_path, monkeypatch, multipart, binary_split):
    """Exercise packaging plumbing, explicitly NOT a runtime/release proof."""
    import shamaos.release as release_module
    from shamaos.schematic import machine_bounds
    candidate, acceptance = labeled_candidate(tmp_path)
    root = Path(__file__).resolve().parents[1]
    checked = {"acceptance": acceptance, "manifest": {}, "readback": {}, "evidence": {},
               "world_files": file_inventory(candidate / "world"), "bounds": machine_bounds(candidate / "world")}
    # No production flag can do this: only this test replaces the real gate.
    monkeypatch.setattr(release_module, "validate_candidate", lambda *args: checked)
    monkeypatch.setattr(release_module, "_source_files", lambda *args: {"ShamaOS-source/README.md": root / "README.md"})
    if multipart:
        import shamaos.schematic as schematic
        monkeypatch.setattr(schematic, "_METADATA_COUNT_LIMIT", 2)
    if binary_split:
        monkeypatch.setattr(release_module, "split_asset", lambda path: split_asset(
            path, part_bytes=128 if path.name == "ShamaOS-schematics.zip" else 1 << 30))
    ci_dir = tmp_path / "ci"
    ci_dir.mkdir()
    with zipfile.ZipFile(ci_dir / "full-soc-test-fixture.zip", "w") as archive:
        archive.writestr("TEST-ONLY.txt", "Unit test evidence, not the complete computer")
    destination = tmp_path / "test-only-release"
    result = release_module.package_release(candidate, destination, commit=COMMIT, tag="TEST-ONLY",
        ci=ci_report(), ci_artifacts=ci_dir, root=root)
    names = {p.name for p in destination.iterdir()}
    assert {"ShamaOS-world.zip", "ShamaOS-installer.zip", "ShamaOS-source-and-tools.zip",
            "ShamaOS-validation.zip", "README.txt", "SHA256SUMS.txt", "release-manifest.json",
            "full-soc-test-fixture.zip"} <= names
    for descriptor in result["assets"].values():
        assert set(descriptor) == {"name", "bytes", "sha256", "parts"}
        materialized = materialize_asset(destination, descriptor, tmp_path / descriptor["name"])
        assert hashlib.sha256(materialized.read_bytes()).hexdigest() == descriptor["sha256"]
    descriptor = result["assets"]["schematic"]
    assert descriptor["name"] == ("ShamaOS-schematics.zip" if multipart else "ShamaOS.litematic")
    assert len(descriptor["parts"]) > 1 if binary_split else len(descriptor["parts"]) == 1
    assert result["schematic"]["regions"] == checked["bounds"]["regions"]
    if multipart:
        schematic_asset = tmp_path / descriptor["name"] if binary_split else destination / descriptor["name"]
        with zipfile.ZipFile(schematic_asset) as archive:
            assert json.loads(archive.read("schematic-index.json")) == result["schematic"]
    with zipfile.ZipFile(destination / "ShamaOS-world.zip") as archive:
        assert set(archive.namelist()) == {"ShamaOS/" + name for name in checked["world_files"]}
    with zipfile.ZipFile(destination / "ShamaOS-validation.zip") as archive:
        assert json.loads(archive.read("schematic-readback.json")) == result["schematic"]
    with zipfile.ZipFile(destination / "ShamaOS-installer.zip") as archive:
        assert {"Install-ShamaOS.py", "Start-Windows.cmd", "Start-Mac-Linux.command", "README.txt",
                "src/shamaos/installer.py", "release-manifest.json"} <= set(archive.namelist())
    assert "THIS RELEASE'S TESTED SETTINGS" in (destination / "README.txt").read_text()


def test_package_refuses_a_world_changed_during_archiving_even_if_restored(tmp_path, monkeypatch):
    """Packaging integrity only; the acceptance gate is explicitly a test double."""
    import shamaos.release as release_module
    from shamaos.schematic import machine_bounds
    candidate, acceptance = labeled_candidate(tmp_path)
    root = Path(__file__).resolve().parents[1]
    marker = candidate / "world" / "saved-state.bin"
    marker.write_bytes(b"original")
    checked = {"acceptance": acceptance, "manifest": {}, "readback": {}, "evidence": {},
               "world_files": file_inventory(candidate / "world"), "bounds": machine_bounds(candidate / "world")}
    acceptance["world_inventory_sha256"] = inventory_digest(checked["world_files"])
    monkeypatch.setattr(release_module, "validate_candidate", lambda *args: checked)
    monkeypatch.setattr(release_module, "_source_files", lambda *args: {"source/README.md": root / "README.md"})
    real_write = release_module.write_zip

    def changed_while_reading(output, files, **kwargs):
        if output.name != "ShamaOS-world.zip":
            return real_write(output, files, **kwargs)
        marker.write_bytes(b"modified")
        try:
            return real_write(output, files, **kwargs)
        finally:
            marker.write_bytes(b"original")

    monkeypatch.setattr(release_module, "write_zip", changed_while_reading)
    ci = tmp_path / "ci"
    ci.mkdir()
    with zipfile.ZipFile(ci / "test-only.zip", "w") as archive:
        archive.writestr("test.txt", "not runtime evidence")
    destination = tmp_path / "release"
    with pytest.raises(WorldWriteError, match="accepted inventory"):
        release_module.package_release(candidate, destination, commit=COMMIT, tag="TEST-ONLY",
            ci=ci_report(), ci_artifacts=ci, root=root)
    assert marker.read_bytes() == b"original"
    assert not destination.exists()


def test_asset_upload_preserves_unknown_assets_and_checks_collisions_first(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("release_ci_tools", Path(__file__).resolve().parents[1] / "tools/release_ci.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "release-manifest.json").write_text(json.dumps({"source_commit": COMMIT}))
    (tmp_path / "new.zip").write_bytes(b"new artifact")
    monkeypatch.setattr(module, "api", lambda path: {"sha": COMMIT} if "/commits/" in path else {"id": 9})
    monkeypatch.setattr(module, "paginated", lambda *args: iter([{"id": 1, "name": "preexisting-extra.zip"}]))
    calls = []
    monkeypatch.setattr(module.subprocess, "run", lambda args, **kwargs: calls.append(args))
    module.append_assets("owner/repo", "test", tmp_path)
    assert all(args[:3] == ["gh", "release", "upload"] for args in calls)
    assert not any("delete" in args or "--clobber" in args for args in calls)
    assert not any("preexisting-extra.zip" in args for args in calls)
    calls.clear()
    monkeypatch.setattr(module, "api", lambda path: {"sha": "b" * 40} if "/commits/" in path else {"id": 9})
    with pytest.raises(WorldWriteError, match="tag moved"):
        module.append_assets("owner/repo", "test", tmp_path)
    assert not calls
