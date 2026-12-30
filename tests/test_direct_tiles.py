"""Portable connected chips carry every gate and route. No world or compiler is needed."""
from hashlib import sha256
from io import BytesIO
import json
import zlib

import pytest

from shamaos import bounded_checkpoint as cp, direct_tiles as direct, geometry_archive
from shamaos.hardware.bounded_facade import place_with_egress
from shamaos.hardware.partition_planner import Graph, build_plan
from shamaos.model import Vec3
from shamaos.placement_footprint import ChunkFootprint


SOURCE = sha256(b"fixture-rtl-and-settings").hexdigest()


@pytest.fixture(scope="module")
def fixture(tmp_path_factory):
    work = tmp_path_factory.mktemp("direct-input")
    source = work/"map.json"
    module = {
        "attributes": {"src": "/Users/private/large-project/rtl.sv"},
        "netnames": {"state": {"bits": [5, 6]}, "hidden": {"hide_name": 1, "bits": [5]}},
        "ports": {"clk": {"direction": "input", "bits": [2]},
                  "d": {"direction": "input", "bits": [3]},
                  "q": {"direction": "output", "bits": [5, 6]},
                  "one": {"direction": "output", "bits": ["1"]},
                  "zero": {"direction": "output", "bits": ["0"]}},
        "cells": {"enabled": {"type": "$_AND_", "connections": {"A": [3], "B": ["1"], "Y": [4]}},
                  "a": {"type": "$_DFF_P_", "connections": {"C": [2], "D": [4], "Q": [5]}},
                  "b": {"type": "$_DFF_P_", "connections": {"C": [2], "D": [5], "Q": [6]}}},
    }
    source.write_text(json.dumps({"modules": {"pipeline": module}}))
    graph = Graph.read(source, "pipeline")
    plan = build_plan(graph, cell_budget=1, boundary_budget=8, domain_budget=5, arity=4)
    geometry = place_with_egress(graph, plan, compact_routes=True, local_data_tracks=True)
    placement, bundle = work/"local-placement", work/"local-plan"
    cp.publish_pickle(placement, geometry, pickler=geometry_archive.ChunkedWriter)
    cp.publish_pickle(bundle, (graph, plan))
    spec = dict(top="pipeline", surface_y=-61, maximum_y=319, period_ticks=50_000)
    pins = dict(**spec, artifact=placement, expected_sha256=cp.sha(placement),
                mapped=source, mapped_sha256=cp.sha(source),
                graph_plan=bundle, graph_plan_sha256=cp.sha(bundle),
                emitter_source_sha256=cp.emitter_source_pins())
    sealed = cp.seal_placement(**pins, cache=work/"source-seal", reuse_geometry=True)
    try:
        path = work/"pipeline.chip"
        info = direct.write_template(path, **pins, source_sha256=SOURCE, sealed=sealed, reserve_bytes=0)
        claim = dict(**spec, expected_sha256=info["sha256"], source_sha256=SOURCE, reserve_bytes=0)
        yield path, claim, info, sealed, pins
    finally:
        sealed.close()


def test_direct_native_roundtrip_stream_and_relocation(fixture, tmp_path, monkeypatch):
    path, claim, info, prior, pins = fixture
    repeated = tmp_path/"copy.chip"
    again = direct.write_template(repeated, **pins, source_sha256=SOURCE, reserve_bytes=0)
    assert again == info and repeated.read_bytes() == path.read_bytes()
    assert info["mapped_sha256"] == pins["mapped_sha256"] != info["map_sha256"]
    assert info["inventory"]["registers"] == 2
    assert info["inventory"]["cells"] == 3
    assert info["clusters"] > 1
    assert cp.geometry_reader(repeated.stat().st_size, repeated) is direct.TemplateReader

    offset = Vec3(-73, 0, 117)
    expected = list(prior.translated(offset).iter_placements())
    footprint = ChunkFootprint()
    prior.translated(offset).add_footprint(footprint)

    # Neither a retained acceptance label nor a trusted pickled object can
    # provide this proof. Count the normal whole-chip audit at this location.
    def forbidden(*args, **kwargs):
        pytest.fail("direct playback invoked a compiler, planner or pickle reader")
    from shamaos import synthesis
    from shamaos.hardware import local_router, external_router
    for owner, method in ((direct.restart, "load_plan"), (direct.restart, "prepare_plan"),
                          (local_router, "_plan_escapes"), (external_router, "_plan_escapes"),
                          (synthesis, "synthesize_json"), (cp, "GeometryReader"),
                          (geometry_archive, "ChunkedReader")):
        monkeypatch.setattr(owner, method, forbidden)
    loads = cp.COUNTERS["whole_loads"]
    part = direct.replay_template(repeated, **claim, cache=tmp_path/"index")
    try:
        assert cp.COUNTERS["whole_loads"] == loads+1
        assert part.register_timing() == prior.register_timing()
        assert part.input_clock_loads() == prior.input_clock_loads()
        assert part.native_cell_counts() == prior.native_cell_counts()
        assert list(part.cell_origins.items()) == list(prior.cell_origins.items())
        assert list(part.cell_types.items()) == list(prior.cell_types.items())
        assert part.bounds == prior.bounds and part.routing_interfaces() == prior.routing_interfaces()
        assert part.input_ports == prior.input_ports and part.output_ports == prior.output_ports
        assert part.circuit_blocks == prior.circuit_blocks
        native = json.loads((tmp_path/"index"/"native.json").read_bytes())
        assert native["modules"]["pipeline"]["netnames"] == {"state": {"bits": [5, 6]}}
        assert not list((tmp_path/"index").rglob("*.pickle"))
        # Following the seal, placement reads only the native tile records.
        monkeypatch.setattr(direct, "_assemble", forbidden)
        monkeypatch.setattr(direct, "_read_plan", forbidden)
        moved = part.translated(offset)
        assert expected and list(moved.iter_placements()) == expected
        current = ChunkFootprint()
        moved.add_footprint(current)
        assert current.regions == footprint.regions
        early = moved.iter_placements()
        assert next(early) == expected[0]
        early.close()
        assert not cp.COUNTERS["active"]
        repeated.write_bytes(repeated.read_bytes()[:-1])
        with pytest.raises(ValueError, match="changed"):
            list(moved.iter_placements())
    finally:
        part.close()


def _records(blob):
    stream = BytesIO(blob)
    assert stream.read(len(direct.MAGIC)) == direct.MAGIC
    while stream.tell() < len(blob):
        kind, raw, stored, digest = direct._FRAME.unpack(stream.read(direct._FRAME.size))
        data = zlib.decompress(stream.read(stored))
        assert sha256(data).digest() == digest and len(data) == raw
        assert b"/Users/" not in data and b"/private/" not in data
        yield kind, json.loads(data)


def test_every_record_is_plain_data_and_reconstructs_the_original_tree(fixture):
    path, _, info, prior, _ = fixture
    rows = list(_records(path.read_bytes()))
    assert [k for k, _ in rows] == [b"H", b"M"] + [b"P"]*info["pages"] + [b"N", b"T"]*info["clusters"]
    with path.open("rb") as stream:
        tree = direct.TemplateReader(stream).load()
        assert not stream.read(1)
    with prior._proof.geometry.open("rb") as stream:
        original = geometry_archive.ChunkedReader(stream).load()
    assert original == tree
    assert any(t.overrides for _, t in cp.tiles(tree))
    with path.open("rb") as stream:
        assert list(direct.TemplateReader(stream).iter_tiles()) == list(cp.tiles(tree))


@pytest.mark.parametrize("key,value", [
    ("expected_sha256", "0"*64), ("source_sha256", "0"*64), ("top", "other"),
    ("maximum_y", 287), ("surface_y", -62), ("period_ticks", 2500), ("period_ticks", True),
])
def test_external_identity_is_mandatory(fixture, tmp_path, key, value):
    path, claim, *_ = fixture
    with pytest.raises(ValueError):
        direct.replay_template(path, cache=tmp_path/"cache", **{**claim, key:value})
    assert not (tmp_path/"cache").exists()


@pytest.mark.parametrize("damage", ["drop", "append", "oversize", "trailing-zlib",
                                    "invalid-json", "object", "map", "plan", "tile", "timing"])
def test_no_self_asserted_seal_or_unsafe_payload(fixture, tmp_path, damage):
    path, claim, *_ = fixture
    data = path.read_bytes()
    if damage == "drop":
        data = data[:-9]
    elif damage == "append":
        data += b"extra"
    elif damage == "oversize":
        data = direct.MAGIC + direct._FRAME.pack(b"H", 1<<30, 1, bytes(32)) + b"x"
    elif damage == "trailing-zlib":
        offset = len(direct.MAGIC)
        key, n, m, digest = direct._FRAME.unpack_from(data, offset)
        end = offset + direct._FRAME.size + m
        data = (direct.MAGIC + direct._FRAME.pack(key, n, m+1, digest) +
                data[offset+direct._FRAME.size:end] + b"x" + data[end:])
    else:
        rows = list(_records(data))
        if damage == "invalid-json":
            rows[0] = b"H", b'{"one":1,"one":2}'
        elif damage == "object":
            rows[-1] = b"T", ["__import__", "os"]
        elif damage == "map":
            rows[1][1]["modules"]["pipeline"]["ports"]["clk"]["bits"] = [1000]
        elif damage == "plan":
            row = next(obj for kind, obj in rows if kind == b"P" and obj[0] == "root_cluster")
            row[2] = 9999
        elif damage == "tile":
            rows[-1] = b"T", ["tuple", {}, {}]
        elif damage == "timing":
            rows[0][1]["inventory"]["registers"] = 999
        out = BytesIO(direct.MAGIC)
        out.seek(len(direct.MAGIC))
        for key, payload in rows:
            direct._record(out, key, payload if type(payload) is bytes else direct._json(payload))
        data = out.getvalue()
    corrupt = tmp_path/"corrupt.chip"
    corrupt.write_bytes(data)
    claim = {**claim, "expected_sha256": sha256(data).hexdigest()}
    with pytest.raises(ValueError):
        direct.replay_template(corrupt, cache=tmp_path/"reject", **claim)
    assert not (tmp_path/"reject").exists()


def test_export_rejects_changed_inputs_and_shifted_seal(fixture, tmp_path):
    _, _, _, sealed, pins = fixture
    destination = tmp_path/"candidate.chip"
    with pytest.raises(ValueError, match="unshifted"):
        direct.write_template(destination, **pins, source_sha256=SOURCE,
                              sealed=sealed.translated(Vec3(1, 0, 1)), reserve_bytes=0)
    with pytest.raises(ValueError, match="clock"):
        direct.write_template(destination, **{**pins, "period_ticks": 2_000}, source_sha256=SOURCE,
                              sealed=sealed, reserve_bytes=0)
    for key in ("expected_sha256", "mapped_sha256", "graph_plan_sha256"):
        with pytest.raises(ValueError, match="differ"):
            direct.write_template(destination, **{**pins, key:"a"*64}, source_sha256=SOURCE,
                                  sealed=sealed, reserve_bytes=0)
    assert not destination.exists()
    destination.write_bytes(b"pre-existing")
    with pytest.raises(FileExistsError):
        direct.write_template(destination, **pins, source_sha256=SOURCE, reserve_bytes=0)
    assert destination.read_bytes() == b"pre-existing"


def test_emitter_change_requires_a_new_template(fixture, tmp_path, monkeypatch):
    path, claim, *_ = fixture
    monkeypatch.setattr(direct, "_contract", lambda: "b"*64)
    with pytest.raises(ValueError, match="emitter"):
        direct.replay_template(path, **claim, cache=tmp_path/"stale")
    assert not (tmp_path/"stale").exists()


def test_modified_clock_override_and_misplaced_wire_are_rejected(fixture, tmp_path):
    path, claim, *_ = fixture
    for damage in ("clock", "wire"):
        out = BytesIO()
        out.write(direct.MAGIC)
        changed = False
        for key, payload in _records(path.read_bytes()):
            if not changed and key == b"T":
                tiles = direct._unpack(payload)
                for table in tiles:
                    for tile in table.values():
                        if damage == "clock" and tile.overrides and not changed:
                            tile.overrides.pop(next(iter(tile.overrides)))
                            changed = True
                        if damage == "wire" and tile.escapes and not changed:
                            contact, arm = next(iter(tile.escapes.items()))
                            tile.escapes[contact.offset(dx=1)] = arm
                            changed = True
                payload = direct._pack(tiles)
            direct._record(out, key, direct._json(payload))
        assert changed
        tampered = tmp_path/f"{damage}.chip"
        tampered.write_bytes(out.getvalue())
        with pytest.raises(ValueError, match="clock matching|wire escape"):
            direct.replay_template(tampered, **{**claim, "expected_sha256":cp.sha(tampered)},
                                   cache=tmp_path/f"seal-{damage}")
