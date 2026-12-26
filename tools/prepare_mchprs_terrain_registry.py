"""Reproduce a three-block native-terrain registry extension in a private copy.

The pinned engine ships the authoritative Java registry but omits these blocks
from its implemented subset. Only generated registration/classification is
extended. Redstone source and all pre-existing block arms are unchanged.
Both sparse native-world and dense reference harnesses use that same extension;
their original unmodified-registry binaries remain separate build targets.
An optional owned compiler profile applies a separately audited sparse frontend
and exact queue patch while retaining the pinned redstone implementation.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil

REPOSITORY = Path(__file__).resolve().parents[1]
PINNED_REVISION = "f9e10d2572116bf5dcb9a36a305f28e40641a61a"
EXPECTED_GENERATED_SHA256 = "3dcbf366da901d487c04fd6fbf60930614a44e384be160ea2d279d6861c4a468"
EXPECTED_REGISTRY_SHA256 = "18d83f2c0c04adda138cd8caeb8db14442628f1e6ca3c949b202db2d63573f73"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def insert_method(text, method, anchor, added):
    start = text.index("    pub fn " + method + "(")
    end = text.find("    pub fn ", start + 1)
    if end < 0:
        end = len(text)
    section = text[start:end]
    assert section.count(anchor) == 1, (method, anchor)
    section = section.replace(anchor, anchor + added)
    return text[:start] + section + text[end:]


def prepare_runner(root: Path, *, directory: str, original_manifest: Path,
                   original_name: str, name: str, terrain_feature: bool = False,
                   owned_compiler: bool = False) -> dict:
    """Copy complete harness modules and preserve exact dependency resolutions."""
    runner = root / directory
    runner.mkdir()
    package = f'name = "{original_name}"'
    original = original_manifest.read_text()
    if original.count(package) != 1:
        raise ValueError("ambiguous harness package identity")
    manifest = original.replace(package, f'name = "{name}"', 1)
    if terrain_feature:
        manifest = manifest.replace('[features]\n', '[features]\ndefault = ["terrain_registry"]\n', 1)
    shutil.copytree(original_manifest.parent / "src", runner / "src")
    manifest += '\n[[bin]]\nname=' + json.dumps(name) + '\npath="src/main.rs"\n'
    manifest += '\n[patch."https://github.com/MCHPR/MCHPRS"]\n'
    crates = ("blocks", "world", "redstone", "redpiler") if owned_compiler else ("blocks", "world", "redstone")
    for crate in crates:
        manifest += f'mchprs_{crate}={{path="../vendor/mchprs/crates/{crate}"}}\n'
    (runner / "Cargo.toml").write_text(manifest)
    lock = original_manifest.with_name("Cargo.lock").read_text().replace(package, f'name = "{name}"', 1)
    # Exact path-identity normalization only. Registry versions/checksums and
    # non-MCHPRS source pins are retained byte for byte, including both syns.
    local = {"mchprs_blocks", "mchprs_proc_macros", "mchprs_utils", "mchprs_world", "mchprs_redstone"}
    if owned_compiler:
        local |= {"mchprs_world", "mchprs_redstone", "mchprs_redpiler", "redpiler_graph"}
    import re
    parts = lock.split("[[package]]")
    for index in range(1, len(parts)):
        name_match = re.search(r'name = "([^"\n]+)"', parts[index])
        if name_match.group(1) in local:
            parts[index] = re.sub(r'\nsource = "git\+https://github.com/MCHPR/MCHPRS[^\n]+', '', parts[index])
    (runner / "Cargo.lock").write_text("[[package]]".join(parts))
    sources = {str(path.relative_to(runner)): sha(path) for path in sorted((runner / "src").glob("*.rs"))}
    source_set = hashlib.sha256()
    for path in sorted((runner / "src").glob("*.rs")):
        source_set.update(path.name.encode() + b"\0" + path.read_bytes())
    return {"manifest": str(runner / "Cargo.toml"), "binary_name": name,
            "manifest_sha256": sha(runner / "Cargo.toml"), "lock_sha256": sha(runner / "Cargo.lock"),
            "original_manifest_sha256": sha(original_manifest),
            "original_lock_sha256": sha(original_manifest.with_name("Cargo.lock")),
            "source_files_sha256": sources, "source_set_sha256": source_set.hexdigest(),
            "features": ["owned_compiler"] if owned_compiler else [],
            "unchanged_source": str(original_manifest.parent / "src/main.rs"),
            "unchanged_source_sha256": sha(original_manifest.parent / "src/main.rs")}


def apply_owned_compiler(source: Path, destination: Path, specification: dict) -> None:
    """Apply the audited unified diff exactly, with no fuzz or external tools."""
    import re
    patch = REPOSITORY / specification["patch"]
    if sha(patch) != specification["patch_sha256"]:
        raise ValueError("owned compiler patch digest changed")
    lines = patch.read_text().splitlines(keepends=True)
    index = 0
    outputs = {}
    while index < len(lines):
        if not lines[index].startswith("--- a/"):
            raise ValueError("invalid owned compiler patch header")
        relative = lines[index][6:].rstrip("\n")
        index += 1
        if lines[index] != "+++ b/" + relative + "\n" or relative not in specification["files_sha256"]:
            raise ValueError("unowned compiler patch path")
        index += 1
        original = (source / relative).read_text().splitlines(keepends=True)
        result = []
        cursor = 0
        while index < len(lines) and lines[index].startswith("@@ "):
            match = re.fullmatch(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*\n", lines[index])
            if not match:
                raise ValueError("invalid owned compiler hunk")
            start = int(match[1]) - 1
            old_count, new_count = int(match[2] or 1), int(match[4] or 1)
            if start < cursor:
                raise ValueError("overlapping compiler hunks")
            result.extend(original[cursor:start]); cursor = start
            index += 1
            removed = added = 0
            while removed < old_count or added < new_count:
                line = lines[index]; index += 1
                if line[0] in " -":
                    if cursor >= len(original) or original[cursor] != line[1:]:
                        raise ValueError("owned compiler patch context changed")
                    cursor += 1; removed += 1
                if line[0] in " +":
                    result.append(line[1:]); added += 1
                if line[0] not in " +-":
                    raise ValueError("unsupported compiler patch line")
            if removed != old_count or added != new_count:
                raise ValueError("owned compiler hunk length changed")
        result.extend(original[cursor:])
        data = "".join(result).encode()
        if hashlib.sha256(data).hexdigest() != specification["files_sha256"][relative]:
            raise ValueError("owned compiler output differs from audited source")
        outputs[relative] = data
    if set(outputs) != set(specification["files_sha256"]):
        raise ValueError("owned compiler file inventory changed")
    for relative, data in outputs.items():
        (destination / relative).write_bytes(data)


def _add_tinted_glass(text):
    """Register the exact Java state alongside the existing inert glass arms."""
    text = text.replace("    Glass,\n", "    Glass,\n    TintedGlass,\n", 1)
    text = insert_method(text, "get_name", '            Block::Glass => "minecraft:glass",',
                         '\n            Block::TintedGlass => "minecraft:tinted_glass",')
    text = insert_method(text, "from_name", '            "minecraft:glass" => Block::Glass,',
                         '\n            "minecraft:tinted_glass" => Block::TintedGlass,')
    for method in ("is_cube", "is_transparent", "is_glass"):
        text = insert_method(text, method, "            Block::Glass => true,",
                             "\n            Block::TintedGlass => true,")
    for method in ("set_properties", "properties", "rotate", "flip"):
        text = insert_method(text, method, "            Block::Glass => {}",
                             "\n            Block::TintedGlass => {}")
    text = insert_method(text, "get_id", "            Block::Glass => 519,",
                         "\n            Block::TintedGlass => 22317,")
    return insert_method(text, "from_id", "            79 => Block::Bedrock,",
                         "\n            22317 => Block::TintedGlass,")


def prepare(source: Path, output: Path, *, owned_compiler: bool = False, tinted_glass: bool = False) -> dict:
    PINNED = source.resolve()
    ROOT = output.resolve()
    DEST = ROOT / "vendor/mchprs"
    cargo_home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo")).resolve()
    if ROOT == PINNED or PINNED in ROOT.parents or ROOT == cargo_home or cargo_home in ROOT.parents:
        raise ValueError("prepared output must be outside pinned sources and the Cargo cache")
    if sha(PINNED / "crates/blocks/src/generated.rs") != EXPECTED_GENERATED_SHA256:
        raise ValueError("the source is not the unchanged pinned block registry")
    if sha(PINNED / "mc_data/blocks.json") != EXPECTED_REGISTRY_SHA256:
        raise ValueError("the bundled native Java registry does not match the pinned revision")
    expected_source = json.loads((REPOSITORY / "tests/mchprs_sparse_runtime/pinned-source-provenance.json").read_text())
    if expected_source["revision"] != PINNED_REVISION:
        raise ValueError("source manifest revision differs from the pinned engine")
    for relative, expected_hash in expected_source["files_sha256"].items():
        if sha(PINNED / relative) != expected_hash:
            raise ValueError(f"pinned engine source changed: {relative}")
    if ROOT.exists():
        raise ValueError("prepared output already exists; choose a fresh directory")
    ROOT.mkdir(parents=True)
    shutil.copytree(PINNED, DEST, ignore=shutil.ignore_patterns(".git", "target", ".cargo-ok"))
    for relative, expected_hash in expected_source["files_sha256"].items():
        if relative in ("crates/blocks/src/generated.rs", "mc_data/gen_info.yaml"):
            continue
        if sha(DEST / relative) != expected_hash:
            raise ValueError(f"private engine contains an unreviewed source change: {relative}")
    registry = json.loads((PINNED / "mc_data/blocks.json").read_text())
    expected = {
        "minecraft:bedrock": [{"default": True, "id": 79}],
        "minecraft:dirt": [{"default": True, "id": 10}],
        "minecraft:grass_block": [{"id": 8, "properties": {"snowy": "true"}},
                                  {"default": True, "id": 9, "properties": {"snowy": "false"}}],
    }
    if tinted_glass:
        expected["minecraft:tinted_glass"] = [{"default": True, "id": 22317}]
    for name, states in expected.items():
        assert registry[name]["states"] == states
    rel = "crates/blocks/src/generated.rs"
    original = (PINNED / rel).read_text()
    text = original.replace("    Air,\n    Stone,", "    Air,\n    Stone,\n    Bedrock,\n    Dirt,\n    GrassBlock { snowy: bool },", 1)
    text = insert_method(text, "get_name", '            Block::Stone => "minecraft:stone",',
                         '\n            Block::Bedrock => "minecraft:bedrock",\n            Block::Dirt => "minecraft:dirt",\n            Block::GrassBlock { .. } => "minecraft:grass_block",')
    text = insert_method(text, "from_name", '            "minecraft:stone" => Block::Stone,',
                         '\n            "minecraft:bedrock" => Block::Bedrock,\n            "minecraft:dirt" => Block::Dirt,\n            "minecraft:grass_block" => Block::GrassBlock { snowy: false },')
    for method in ("is_solid", "is_cube"):
        text = insert_method(text, method, "            Block::Stone => true,",
                             "\n            Block::Bedrock | Block::Dirt | Block::GrassBlock { .. } => true,")
    text = insert_method(text, "set_properties", "            Block::Stone => {}",
                         '\n            Block::Bedrock | Block::Dirt => {}\n            Block::GrassBlock { snowy } => { <bool as BlockProperty>::decode(snowy, &props, "snowy"); }')
    text = insert_method(text, "properties", "            Block::Stone => {}",
                         '\n            Block::Bedrock | Block::Dirt => {}\n            Block::GrassBlock { snowy } => { <bool as BlockProperty>::encode(*snowy, &mut props, "snowy"); }')
    for method in ("rotate", "flip"):
        text = insert_method(text, method, "            Block::Stone => {}",
                             "\n            Block::Bedrock | Block::Dirt | Block::GrassBlock { .. } => {}")
    text = insert_method(text, "get_id", "            Block::Stone => 1,",
                         "\n            Block::Bedrock => 79,\n            Block::Dirt => 10,\n            Block::GrassBlock { snowy } => if snowy { 8 } else { 9 },")
    start = text.index("    pub fn from_id(")
    pos = text.index("        match id {", start) + len("        match id {")
    text = text[:pos] + "\n            79 => Block::Bedrock,\n            10 => Block::Dirt,\n            8..=9 => Block::GrassBlock { snowy: id == 8 }," + text[pos:]
    text = insert_method(text, "is_stone", "            Block::Stone => true,", "\n            Block::Bedrock => true,")
    if tinted_glass:
        text = _add_tinted_glass(text)
    (DEST / rel).write_text(text)
    yaml_rel = "mc_data/gen_info.yaml"
    original_yaml = (PINNED / yaml_rel).read_text()
    yaml = original_yaml.replace('  "minecraft:stone": "solid,cube,simple_item,stone"',
                                '  "minecraft:stone": "solid,cube,simple_item,stone"\n'
                                '  "minecraft:bedrock": "solid,cube,stone"\n'
                                '  "minecraft:dirt": "solid,cube"\n'
                                '  "minecraft:grass_block": "solid,cube"', 1)
    if tinted_glass:
        anchor = '  "minecraft:glass": "transparent,cube,simple_item,glass"'
        yaml = yaml.replace(anchor, anchor + '\n  "minecraft:tinted_glass": "transparent,cube,glass"', 1)
    (DEST / yaml_rel).write_text(yaml)
    patch = "".join(difflib.unified_diff(original.splitlines(True), text.splitlines(True),
                                         fromfile="a/" + rel, tofile="b/" + rel))
    patch += "".join(difflib.unified_diff(original_yaml.splitlines(True), yaml.splitlines(True),
                                          fromfile="a/" + yaml_rel, tofile="b/" + yaml_rel))
    (ROOT / "native-terrain-registry.patch").write_text(patch)
    redstone = {}
    for path in sorted((PINNED / "crates/redstone").rglob("*")):
        if path.is_file():
            name = str(path.relative_to(PINNED))
            assert path.read_bytes() == (DEST / name).read_bytes(), name
            redstone[name] = sha(path)
    report = {
        "engine_revision": "f9e10d2572116bf5dcb9a36a305f28e40641a61a",
        "patch_sha256": sha(ROOT / "native-terrain-registry.patch"),
        "bundled_java_registry_sha256": sha(PINNED / "mc_data/blocks.json"),
        "original_generated_sha256": sha(PINNED / rel),
        "extended_generated_sha256": sha(DEST / rel),
        "added_native_states": expected,
        "redstone_source_unchanged_sha256": redstone,
        "scope": ("Terrain and tinted glass registration with unchanged redstone logic" if tinted_glass
                  else "native inert full-cube terrain registration only; all redstone implementation unchanged"),
    }
    (ROOT / "terrain-engine-provenance.json").write_text(json.dumps(report, indent=2) + "\n")
    profile = "native-cased-registry.patch" if tinted_glass else "native-terrain-registry.patch"
    expected_patch = REPOSITORY / "tests/mchprs_sparse_runtime" / profile
    if patch != expected_patch.read_text():
        raise ValueError("generated terrain extension differs from the audited patch")
    if owned_compiler:
        specification = expected_source["owned_compiler"]
        apply_owned_compiler(PINNED, DEST, specification)
        report["owned_compiler_patch_sha256"] = specification["patch_sha256"]
        report["owned_compiler_files_sha256"] = specification["files_sha256"]
    else:
        report["owned_compiler_patch_sha256"] = None
    suffix = "-owned" if owned_compiler else ""
    report["runners"] = {
        "sparse": prepare_runner(ROOT, directory="terrain" + suffix + "-runner",
            original_manifest=REPOSITORY / "tests/mchprs_sparse_runtime/Cargo.toml",
            original_name="shama-sparse-world-check", name="shama-sparse-world-check-terrain" + suffix,
            terrain_feature=True, owned_compiler=owned_compiler),
        "dense": prepare_runner(ROOT, directory="dense-terrain" + suffix + "-runner",
            original_manifest=REPOSITORY / "tests/mchprs_runtime/Cargo.toml",
            original_name="shama-redstone-check", name="shama-dense-world-check-terrain" + suffix,
            owned_compiler=owned_compiler),
    }
    report["engine_source_files_sha256"] = {relative: sha(DEST / relative) for relative in expected_source["files_sha256"]}
    report["runner_manifest"] = report["runners"]["sparse"]["manifest"]
    report["dense_runner_manifest"] = report["runners"]["dense"]["manifest"]
    (ROOT / "terrain-engine-provenance.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def build_prepared(report: dict, root: Path, *, run_tests: bool = False) -> None:
    import os
    import subprocess
    target = root / "target" if report["owned_compiler_patch_sha256"] else Path(os.environ.get("CARGO_TARGET_DIR", root / "target"))
    environment = dict(os.environ, CARGO_BUILD_JOBS="1", CARGO_TARGET_DIR=str(target),
                       SHAMA_TERRAIN_PATCH_SHA256=report["patch_sha256"])
    environment.pop("SHAMA_COMPILER_PATCH_SHA256", None)
    if report["owned_compiler_patch_sha256"]:
        environment["SHAMA_COMPILER_PATCH_SHA256"] = report["owned_compiler_patch_sha256"]
    # Reject drift before invoking Cargo, then check again after every build.
    vendor = root / "vendor/mchprs"
    for relative, digest in report["engine_source_files_sha256"].items():
        if sha(vendor / relative) != digest:
            raise ValueError("prepared engine source changed before build")
    for runner in report["runners"].values():
        manifest = Path(runner["manifest"])
        if sha(manifest) != runner["manifest_sha256"] or sha(manifest.with_name("Cargo.lock")) != runner["lock_sha256"]:
            raise ValueError("prepared manifest or lock changed before build")
        for relative, digest in runner["source_files_sha256"].items():
            if sha(manifest.parent / relative) != digest:
                raise ValueError("prepared harness source changed before build")
    for runner in report["runners"].values():
        environment["SHAMA_SPARSE_RUNTIME_SOURCE_SHA256"] = runner["source_set_sha256"]
        for action in (["build", "test"] if run_tests else ["build"]):
            command = ["cargo", action, "--offline", "--locked", "--release", "--manifest-path", runner["manifest"]]
            if runner["features"]:
                command += ["--features", ",".join(runner["features"])]
            subprocess.run(command, env=environment, check=True)
        for relative, digest in runner["source_files_sha256"].items():
            if sha(Path(runner["manifest"]).parent / relative) != digest:
                raise ValueError("prepared harness source changed during build")
        if sha(Path(runner["manifest"])) != runner["manifest_sha256"] or sha(Path(runner["manifest"]).with_name("Cargo.lock")) != runner["lock_sha256"]:
            raise ValueError("prepared manifest or lock changed during build")
        binary = target / "release" / runner["binary_name"]
        runner["binary_sha256"] = sha(binary)
        runner["binary"] = str(binary)
    vendor = root / "vendor/mchprs"
    for relative, digest in report["engine_source_files_sha256"].items():
        if sha(vendor / relative) != digest:
            raise ValueError("prepared engine source changed during build")
    for relative, digest in report["redstone_source_unchanged_sha256"].items():
        if sha(vendor / relative) != digest:
            raise ValueError("redstone source changed during build")
    for relative, digest in report.get("owned_compiler_files_sha256", {}).items():
        if sha(vendor / relative) != digest:
            raise ValueError("owned compiler source changed during build")
    (root / "terrain-engine-provenance.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    import argparse
    import os
    import subprocess
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="unchanged pinned MCHPRS checkout")
    parser.add_argument("--output", type=Path, required=True, help="private generated engine/build directory")
    parser.add_argument("--build", action="store_true", help="build both terrain harnesses offline using cached Rust dependencies")
    parser.add_argument("--compiled", action="store_true", help="prepare the audited owned Direct engine; normal runtime selection stays interpreted")
    parser.add_argument("--test", action="store_true", help="also run the existing prepared Rust unit tests")
    parser.add_argument("--tinted-glass", action="store_true", help="support the framed computer's glass cases")
    args = parser.parse_args()
    report = prepare(args.source, args.output, owned_compiler=args.compiled, tinted_glass=args.tinted_glass)
    if args.build or args.test:
        build_prepared(report, args.output.resolve(), run_tests=args.test)
    print(json.dumps({key: value for key, value in report.items() if key != "redstone_source_unchanged_sha256"}, indent=2))
