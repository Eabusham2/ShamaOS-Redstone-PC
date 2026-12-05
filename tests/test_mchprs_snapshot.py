"""Execute and reopen actual saved memory; reject inexact native persistence."""
from __future__ import annotations

import copy
import io
import json
import os
from pathlib import Path
import subprocess

import nbtlib
import pytest

from shamaos.mchprs_import import digest, export_world
from shamaos.model import BlockState, Placement, Vec3
import shamaos.mchprs_snapshot as snapshot_module
from shamaos.mchprs_snapshot import restore_snapshot
from shamaos.worldio import (AIR, NativeWorldWriter, WorldWriteError, _Chunk, _Region,
    _chunk_nbt, _decode_chunk, _pack_indices, canonical_block_state)

from mchprs_snapshot_fixture import prepare_roundtrip


@pytest.fixture(scope="module")
def saved_roundtrip(tmp_path_factory):
    runner = os.environ.get("SHAMA_MCHPRS_TERRAIN_RUNNER")
    if not runner or not Path(runner).is_file():
        pytest.skip("terrain-enabled actual MCHPRS runner unavailable; native persistence is unverified")
    directory = tmp_path_factory.mktemp("native-quiescent-persistence") / "roundtrip"
    report = prepare_roundtrip(directory, Path(runner))
    output = Path(os.environ.get("SHAMA_VALIDATION_REPORT_DIR", directory))
    output.mkdir(parents=True, exist_ok=True)
    (output / "quiescent-native-persistence-runtime.json").write_text(json.dumps(report, indent=2) + "\n")
    return directory, Path(runner), report


def test_actual_memory_write_native_save_and_fresh_process_retention(saved_roundtrip):
    _, _, report = saved_roundtrip
    assert report["status"] == "passed"
    assert report["native_bits_independently_checked_before_fresh_process"] == 128
    assert report["every_quiescent_section_and_comparator_unchanged_after_reopen_reads"]
    assert report["analog_comparator_strength_saved_and_reloaded"] == 12
    assert report["nonempty_pending_tick_snapshot_rejected"]
    assert report["restore"]["original_chunk_inventory_preserved"]
    assert report["restore"]["original_source_chunks"] == report["source_import"]["chunks"]
    assert report["restore"]["additional_runtime_chunks"] == 1
    assert report["complete_machine_runtime_verified"] is False


def records(directory):
    return [json.loads(line) for line in (directory / 'write-snapshot.jsonl').read_text().splitlines()]


def rewrite(tmp_path, rows):
    path = tmp_path / 'case.jsonl'
    path.write_text(''.join(json.dumps(r, separators=(',', ':')) + '\n' for r in rows))
    return path


@pytest.mark.parametrize('mutation', (
    'truncated', 'record-after-end', 'empty', 'duplicate-section', 'unsupported-state',
    'wrong-section-count', 'bool-section-count', 'wrong-nonair', 'bad-palette', 'bad-index',
    'pending-header', 'pending-footer', 'pending-bool', 'wrong-engine', 'wrong-patch',
    'terrain-without-patch', 'bad-parent-hash', 'missing-scenario-hash',
    'missing-comparator', 'duplicate-comparator', 'out-of-range-strength', 'bool-strength',
    'powered-zero-strength', 'orphan-comparator', 'out-of-range-section', 'out-of-range-chunk',
))
def test_malformed_or_nonquiescent_snapshot_is_rejected(tmp_path, mutation, saved_roundtrip):
    directory, _, _ = saved_roundtrip
    rows = records(directory)
    packed = next(r for r in rows if r['kind'] == 'section')
    analog = next(r for r in rows if r['kind'] == 'comparator' and r['output_strength'] == 12)
    if mutation == 'truncated':
        rows.pop()
    elif mutation == 'record-after-end':
        rows.append(rows[1])
    elif mutation == 'empty':
        rows = [rows[0], rows[-1] | dict(chunks=0, sections=0, nonair=0, comparators=0)]
    elif mutation == 'duplicate-section':
        rows.insert(2, rows[1])
    elif mutation == 'unsupported-state':
        r = next(r for r in rows if r['kind'] == 'uniform_section')
        r['state'] = {'name': 'minecraft:command_block', 'properties': {}}
    elif mutation == 'wrong-section-count':
        rows[-1]['sections'] += 1
    elif mutation == 'bool-section-count':
        rows[-1]['sections'] = True
    elif mutation == 'wrong-nonair':
        packed['nonair'] += 1
    elif mutation == 'bad-palette':
        packed['palette'].append(packed['palette'][0])
    elif mutation == 'bad-index':
        packed['data'][0] |= (1 << packed['bits']) - 1
    elif mutation == 'pending-header':
        rows[0]['pending_scheduled_ticks'] = 1
    elif mutation == 'pending-footer':
        rows[-1]['pending_scheduled_ticks'] = 1
    elif mutation == 'pending-bool':
        rows[0]['pending_scheduled_ticks'] = False
    elif mutation == 'wrong-engine':
        rows[0]['engine_revision'] = 'unrecognized'
    elif mutation == 'wrong-patch':
        rows[0]['engine_registry_patch_sha256'] = 'unrecognized'
    elif mutation == 'terrain-without-patch':
        rows[0]['engine_registry_patch_sha256'] = None
    elif mutation == 'bad-parent-hash':
        rows[0]['imported_stream_sha256'] = 'not-a-digest'
    elif mutation == 'missing-scenario-hash':
        del rows[0]['scenario_sha256']
    elif mutation == 'missing-comparator':
        rows.remove(analog)
    elif mutation == 'duplicate-comparator':
        rows.insert(rows.index(analog), copy.deepcopy(analog))
    elif mutation == 'out-of-range-strength':
        analog['output_strength'] = 16
    elif mutation == 'bool-strength':
        analog['output_strength'] = True
    elif mutation == 'powered-zero-strength':
        analog['output_strength'] = 0
    elif mutation == 'orphan-comparator':
        analog['pos'][0] += 1
    elif mutation == 'out-of-range-section':
        rows[1]['y'] = 20
    elif mutation == 'out-of-range-chunk':
        rows[1]['chunk'][0] = 1_874_999
    path = rewrite(tmp_path, rows)
    destination = tmp_path / 'output-world'
    foreign = tmp_path / 'output-world.partial-unrelated'
    foreign.mkdir()
    (foreign / 'user-file').write_text('retain this unrelated directory')
    with pytest.raises(WorldWriteError):
        restore_snapshot(path, directory / 'source-world', destination, expected_sha256=digest(path))
    assert not destination.exists()
    assert set(tmp_path.glob('output-world.partial-*')) == {foreign}
    assert (foreign / 'user-file').read_text() == 'retain this unrelated directory'


def test_runner_hash_binds_the_exact_snapshot(tmp_path, saved_roundtrip):
    directory, _, _ = saved_roundtrip
    snapshot, source = directory / 'write-snapshot.jsonl', directory / 'source-world'
    with pytest.raises(WorldWriteError, match="runner's reported SHA-256"):
        restore_snapshot(snapshot, source, tmp_path / 'output-world', expected_sha256='0' * 64)
    assert not (tmp_path / 'output-world').exists()
    assert not list(tmp_path.glob('output-world.partial-*'))


@pytest.mark.parametrize('populated', (False, True))
def test_destination_created_during_publication_is_never_replaced(tmp_path, saved_roundtrip, monkeypatch, populated):
    directory, _, _ = saved_roundtrip
    destination = tmp_path / 'output-world'
    publisher = snapshot_module._publish_no_replace
    original_identity = []

    def concurrent_destination(source, target):
        assert target == destination
        target.mkdir()  # Arrives after validation, immediately before the atomic operation.
        if populated:
            (target / 'user-file').write_text('retain concurrent user data')
        info = target.stat()
        original_identity.append((info.st_dev, info.st_ino))
        publisher(source, target)

    monkeypatch.setattr(snapshot_module, '_publish_no_replace', concurrent_destination)
    with pytest.raises(WorldWriteError, match='destination appeared during restore'):
        restore_snapshot(directory / 'write-snapshot.jsonl', directory / 'source-world', destination,
                         expected_sha256=digest(directory / 'write-snapshot.jsonl'))
    info = destination.stat()
    assert (info.st_dev, info.st_ino) == original_identity[0]
    if populated:
        assert (destination / 'user-file').read_text() == 'retain concurrent user data'
    else:
        assert list(destination.iterdir()) == []
    assert not list(tmp_path.glob('output-world.partial-*'))


def test_missing_original_chunk_is_rejected_even_when_total_count_still_matches_source(tmp_path, saved_roundtrip):
    directory, _, report = saved_roundtrip
    rows = records(directory)
    source = [json.loads(line) for line in (directory / 'source.jsonl').read_text().splitlines()]
    omitted = next(r['chunk'] for r in source if r['kind'] in ('section', 'uniform_section'))
    retained = [rows[0]]
    for row in rows[1:-1]:
        chunk = row.get('chunk') if row['kind'] != 'comparator' else [row['pos'][0] // 16, row['pos'][2] // 16]
        if chunk != omitted:
            retained.append(row)
    sections = [r for r in retained if r['kind'] in ('section', 'uniform_section')]
    comparators = [r for r in retained if r['kind'] == 'comparator']
    chunk_count = len({tuple(r['chunk']) for r in sections})
    assert chunk_count == report['source_import']['chunks']  # Extra drive-pad chunk hides count-only checks.
    retained.append(rows[-1] | dict(chunks=chunk_count, sections=len(sections),
                                   comparators=len(comparators), nonair=sum(r['nonair'] for r in sections)))
    path = rewrite(tmp_path, retained)
    with pytest.raises(WorldWriteError, match='omits 1 original saved native chunks'):
        restore_snapshot(path, directory / 'source-world', tmp_path / 'output-world', expected_sha256=digest(path))
    assert not (tmp_path / 'output-world').exists()
    assert not list(tmp_path.glob('output-world.partial-*'))


@pytest.mark.parametrize('platform', ('unsupported-platform', 'win32'))
def test_unsupported_publication_platform_does_not_fall_back_to_replacing_rename(tmp_path, monkeypatch, platform):
    source, destination = tmp_path / 'source', tmp_path / 'destination'
    source.mkdir()
    (source / 'native-file').write_text('retain')
    monkeypatch.setattr(snapshot_module.sys, 'platform', platform)
    def forbidden_libc(*args, **kwargs):
        raise AssertionError('unsupported host must be rejected before loading libc')
    monkeypatch.setattr(snapshot_module.ctypes, 'CDLL', forbidden_libc)
    with pytest.raises(WorldWriteError, match='requires Linux renameat2'):
        snapshot_module._publish_no_replace(source, destination)
    assert (source / 'native-file').read_text() == 'retain'
    assert not destination.exists()


@pytest.mark.parametrize('destination', ('existing', 'source', 'source-child'))
def test_existing_and_source_worlds_cannot_be_overwritten(tmp_path, destination, saved_roundtrip):
    directory, _, _ = saved_roundtrip
    snapshot, source = directory / 'write-snapshot.jsonl', directory / 'source-world'
    if destination == 'existing':
        target = tmp_path / 'existing'
        target.mkdir()
        (target / 'user-file').write_text('retain')
    else:
        target = source if destination == 'source' else source / 'new-child'
    with pytest.raises(WorldWriteError, match='fresh destination outside the source world'):
        restore_snapshot(snapshot, source, target, expected_sha256=digest(snapshot))
    if destination == 'existing':
        assert (target / 'user-file').read_text() == 'retain'


def test_runner_does_not_replace_an_existing_snapshot(tmp_path, saved_roundtrip):
    directory, runner, _ = saved_roundtrip
    target = tmp_path / 'snapshot.jsonl'
    target.write_bytes(b'user snapshot')
    result = subprocess.run([str(runner), str(directory / 'source.jsonl'), str(directory / 'write-scenario.json'),
                             '1000', '--snapshot', str(target)], capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    assert 'refusing to overwrite' in result.stderr
    assert target.read_bytes() == b'user snapshot'
    assert '"status":"passed"' not in result.stdout


def test_pending_work_is_rejected_before_any_snapshot_is_created(tmp_path, saved_roundtrip):
    directory, runner, _ = saved_roundtrip
    target = tmp_path / 'snapshot.jsonl'
    result = subprocess.run([str(runner), str(directory / 'source.jsonl'), str(directory / 'pending-scenario.json'),
                             '1000', '--snapshot', str(target)], capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    assert 'zero pending scheduled ticks' in result.stderr
    assert not target.exists()
    assert not target.with_suffix('.jsonl.partial').exists()


@pytest.fixture
def analog_native(saved_roundtrip):
    directory, _, _ = saved_roundtrip
    pos = next(r['pos'] for r in records(directory) if r['kind'] == 'comparator' and r['output_strength'] == 12)
    cx, cz = pos[0] // 16, pos[2] // 16
    root = _Region(directory / 'restored-world' / 'region' / f'r.{cx // 32}.{cz // 32}.mca').read((cx & 31) + (cz & 31) * 32)
    entity = next(e for e in root['block_entities'] if [int(e[k]) for k in ('x', 'y', 'z')] == pos)
    return root, entity, cx, cz


@pytest.mark.parametrize('strength', range(1, 16))
def test_native_powered_comparator_preserves_every_legal_positive_strength(analog_native, strength):
    root, entity, cx, cz = analog_native
    entity['OutputSignal'] = nbtlib.Int(strength)
    _decode_chunk(root, cx, cz)
    assert int(entity['OutputSignal']) == strength


@pytest.mark.parametrize('value', (nbtlib.Int(-1), nbtlib.Int(16), nbtlib.Int(0), nbtlib.Byte(12), nbtlib.Short(12), nbtlib.String('12')))
def test_native_invalid_or_inconsistent_comparator_strength_is_rejected(analog_native, value):
    root, entity, cx, cz = analog_native
    entity['OutputSignal'] = value
    with pytest.raises(WorldWriteError):
        _decode_chunk(root, cx, cz)


def _small_quiescent_snapshot(directory, air_encoding='uniform'):
    """A few valid native chunks, without launching an engine process."""
    source = directory / 'source-world'
    on = canonical_block_state(BlockState.of('minecraft:comparator', powered='true'))
    off = canonical_block_state(BlockState.of('minecraft:comparator', powered='false'))
    stone = BlockState.of('minecraft:stone')
    with NativeWorldWriter(source, surface_y=None, spawn_platform=False) as writer:
        for point, state in ((Vec3(32, 64, 48), stone), (Vec3(33, 64, 48), on),
                             (Vec3(34, 64, 48), off), (Vec3(-1, 0, -1), AIR)):
            writer.set_block(Placement(point, state, 'small-snapshot-fixture'))
        assert writer.validate()['status'] == 'passed'
    exported = directory / 'source.jsonl'
    manifest = export_world(source, exported)
    rows = [json.loads(line) for line in exported.read_text().splitlines()]
    header = dict(kind='snapshot_header', schema='shama-mchprs-quiescent-snapshot-v1',
        engine_revision=snapshot_module.ENGINE_REVISION, engine_registry_patch_sha256=None,
        pending_scheduled_ticks=0, imported_stream_sha256=manifest['stream_sha256'],
        scenario_sha256='1' * 64, surface_y=rows[0]['surface_y'], source=rows[0]['source'])
    body = rows[1:-1]
    for row in body:
        if row['kind'] == 'comparator' and row['output_strength']:
            row['output_strength'] = 12
    # An additional runtime-created chunk may be entirely air and must still
    # survive as a complete native chunk with all 24 height sections.
    body.extend(dict(kind='uniform_section', chunk=[4, -3], y=sy,
        state={'name': AIR.name, 'properties': {}}, nonair=0) for sy in range(-4, 20))
    if air_encoding != 'uniform':
        for row in body:
            if row['kind'] != 'uniform_section' or row['nonair']:
                continue
            palette = [AIR] if air_encoding == 'singleton-packed' else [stone, AIR, on]
            index = 0 if air_encoding == 'singleton-packed' else 1
            row.pop('state')
            row.update(kind='section', bits=4,
                palette=[{'name': state.name, 'properties': dict(state.properties)} for state in palette],
                data=[word & ((1 << 64) - 1) for word in _pack_indices([index] * 4096, 4)])
    sections = [row for row in body if row['kind'] in ('section', 'uniform_section')]
    footer = dict(kind='snapshot_complete', chunks=len({tuple(row['chunk']) for row in sections}),
        sections=len(sections), nonair=sum(row['nonair'] for row in sections),
        comparators=sum(row['kind'] == 'comparator' for row in body), pending_scheduled_ticks=0)
    rows = [header, *body, footer]
    path = directory / 'small-snapshot.jsonl'
    path.write_text(''.join(json.dumps(row, separators=(',', ':')) + '\n' for row in rows))
    return path, source, rows


@pytest.mark.parametrize('air_encoding', ('uniform', 'singleton-packed', 'unused-packed'))
@pytest.mark.parametrize('publication_platform', ('host', 'unsupported'))
def test_empty_snapshot_sections_keep_exact_canonical_output_and_semantics(tmp_path, monkeypatch, air_encoding, publication_platform):
    import sys
    from types import SimpleNamespace

    path, source, rows = _small_quiescent_snapshot(tmp_path, air_encoding)
    destination = tmp_path / 'restored-world'
    expected, strengths = {}, {}
    for row in rows:
        if row['kind'] in ('section', 'uniform_section'):
            chunk = expected.setdefault(tuple(row['chunk']), _Chunk(*row['chunk']))
            chunk.sections[row['y']] = snapshot_module._section(row)[0]
        elif row['kind'] == 'comparator':
            strengths[tuple(row['pos'])] = row['output_strength']
    publication = snapshot_module._publish_no_replace
    checked = []
    def verify_then_publish(staged, target):
        # Format/readback coverage must run even where atomic publication is
        # unsupported. The real publisher still decides whether it is safe.
        report = json.loads((staged / 'shamaos/quiescent-snapshot.json').read_bytes())
        assert (report['chunks'], report['sections'], report['nonair'], report['comparators']) == (3, 72, 3, 2)
        assert report['original_chunk_inventory_preserved']
        assert report['additional_runtime_chunks'] == 1
        for (cx, cz), chunk in expected.items():
            root = _Region(staged / 'region' / f'r.{cx // 32}.{cz // 32}.mca').read((cx & 31) + (cz & 31) * 32)
            assert len(root['sections']) == 24
            assert _decode_chunk(root, cx, cz).fingerprint() == chunk.fingerprint()
            reference = _chunk_nbt(chunk)
            for encoded in reference['sections']:
                section = chunk.sections[int(encoded['Y'])]
                if all(section.palette[index] == AIR for index in section.indices):
                    del encoded['shamaos_written']
            for entity in reference['block_entities']:
                position = tuple(int(entity[key]) for key in ('x', 'y', 'z'))
                entity['OutputSignal'] = nbtlib.Int(strengths[position])
            actual_bytes, expected_bytes = io.BytesIO(), io.BytesIO()
            root.write(actual_bytes); reference.write(expected_bytes)
            assert actual_bytes.getvalue() == expected_bytes.getvalue()
            assert not root['block_ticks'] and not root['fluid_ticks']
        checked.append(staged)
        publication(staged, target)
    monkeypatch.setattr(snapshot_module, '_publish_no_replace', verify_then_publish)
    if publication_platform == 'unsupported':
        monkeypatch.setattr(snapshot_module, 'sys', SimpleNamespace(platform='unsupported-test'))
    supported = publication_platform == 'host' and (sys.platform.startswith('linux') or sys.platform == 'darwin')
    if supported:
        report = restore_snapshot(path, source, destination, expected_sha256=digest(path))
        assert report['status'] == 'quiescent-snapshot-native-readback-passed'
        assert destination.is_dir()
    else:
        with pytest.raises(WorldWriteError, match='atomic native snapshot publication requires'):
            restore_snapshot(path, source, destination, expected_sha256=digest(path))
        assert not destination.exists()
    assert len(checked) == 1
    assert not list(tmp_path.glob('restored-world.partial-*'))


@pytest.mark.parametrize('mutation', ('missing-air', 'duplicate-air', 'invalid-unused-state',
    'invalid-packed-index', 'truncated-packed-air', 'false-nonair', 'wrong-uniform-count',
    'missing-comparator', 'orphan-comparator'))
def test_empty_snapshot_omission_keeps_strict_record_validation(tmp_path, mutation):
    path, source, rows = _small_quiescent_snapshot(tmp_path, 'unused-packed')
    air = next(row for row in rows if row['kind'] == 'section' and row['nonair'] == 0)
    if mutation == 'missing-air':
        rows.remove(air); rows[-1]['sections'] -= 1
    elif mutation == 'duplicate-air':
        rows.insert(rows.index(air), copy.deepcopy(air)); rows[-1]['sections'] += 1
    elif mutation == 'invalid-unused-state':
        air['palette'][0] = {'name': 'minecraft:command_block', 'properties': {}}
    elif mutation == 'invalid-packed-index':
        air['data'][0] |= 15
    elif mutation == 'truncated-packed-air':
        air['data'].pop()
    elif mutation == 'false-nonair':
        air['nonair'] = False
    elif mutation == 'wrong-uniform-count':
        air.clear(); air.update(kind='uniform_section', chunk=[-1, -1], y=-4,
            state={'name': 'minecraft:stone', 'properties': {}}, nonair=0)
    elif mutation == 'missing-comparator':
        rows.remove(next(row for row in rows if row['kind'] == 'comparator'))
        rows[-1]['comparators'] -= 1
    else:
        rows.insert(-1, dict(kind='comparator', pos=[64, 0, -48], output_strength=0))
        rows[-1]['comparators'] += 1
    path = rewrite(tmp_path, rows)
    destination = tmp_path / 'restored-world'
    with pytest.raises(WorldWriteError):
        restore_snapshot(path, source, destination, expected_sha256=digest(path))
    assert not destination.exists()
    assert not list(tmp_path.glob('restored-world.partial-*'))
