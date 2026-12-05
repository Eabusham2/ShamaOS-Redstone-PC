"""Complete, count-safe collections of ordinary Litematica v6 files.

Only the current native chunk-section region is materialized. Part boundaries
never split or recenter a region; every part uses the whole machine's origin.
This is export integrity, not complete-machine runtime acceptance.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile

from .release_io import sha256, write_zip
from .schematic import (_LitematicWriter, _check_bounds, _export_regions,
                        _publish_file, machine_bounds)
from .worldio import WorldWriteError


def export_litematic_asset(world: Path, output: Path, *, name: str,
                           bounds: dict | None = None) -> tuple[Path, dict]:
    """Return one .litematic, or a ZIP of complete standard files and an index.

    ``output`` is the preferred single-file name. A multipart machine instead
    produces ``<stem>-schematics.zip`` beside it. Nothing is published until all
    parts, their shared ordered semantic digest, and the archive readback pass.
    Existing destinations are never replaced, including after a failed export.
    """
    if output.suffix != ".litematic":
        raise ValueError("schematic output must have a .litematic suffix")
    archive_output = output.with_name(f"{output.stem}-schematics.zip")
    for destination in (output, archive_output):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"Schematic output already exists: {destination}")
    bounds = machine_bounds(world) if bounds is None else bounds
    written, reopened = hashlib.sha256(), hashlib.sha256()
    parts = []
    with tempfile.TemporaryDirectory(prefix=".schematic-collection-", dir=output.parent) as temp:
        folder = Path(temp)
        writer = None

        def finish_part():
            nonlocal writer
            report = writer.finish(aggregate_digest=reopened)
            writer.__exit__(None, None, None)
            parts.append({"name": writer.path.name, "bytes": writer.path.stat().st_size,
                          "sha256": sha256(writer.path), "report": report})
            writer = None

        try:
            for region_name, region, assigned, nonair in _export_regions(world, bounds["min"]):
                size = [int(region["Size"][axis]) for axis in "xyz"]
                volume = size[0] * size[1] * size[2]
                if writer is not None and not writer.fits(volume=volume, nonair=nonair):
                    finish_part()
                if writer is None:
                    path = folder / f"{output.stem}-part-{len(parts) + 1:05d}.litematic"
                    writer = _LitematicWriter(path, name=name, origin=bounds["min"])
                    writer.__enter__()
                writer.add(region_name, region, assigned=assigned, nonair=nonair,
                           aggregate_digest=written)
            if writer is not None:
                finish_part()
        finally:
            if writer is not None:
                writer.__exit__(None, None, None)

        if not parts:
            raise WorldWriteError("cannot export an empty machine")
        aggregate = {key: sum(part["report"][key] for part in parts)
                     for key in ("regions", "assigned_blocks", "non_air_blocks", "total_volume")}
        aggregate.update({field: [operation(part["report"][field][a] for part in parts) for a in range(3)]
                          for field, operation in (("min", min), ("max", max))})
        _check_bounds(aggregate, bounds)
        if written.hexdigest() != reopened.hexdigest():
            raise WorldWriteError("schematic collection readback differs from the complete saved machine")
        if len(parts) == 1:
            _publish_file(folder / parts[0]["name"], output)
            return output, parts[0]["report"]

        placement = {"anchor_source_coordinates": list(bounds["min"]), "rotation_degrees": 0,
                     "mirror": "none", "all_parts_use_same_anchor": True}
        index = {"format": "shamaos-litematica-collection-v1", "schematic_format": "litematica-v6",
                 "data_version": 3700, "status": "passed",
                 "method": "independent-gzip-nbt-bitstream-readback",
                 "origin": list(bounds["min"]), "semantic_sha256": written.hexdigest(),
                 **aggregate, "placement": placement, "parts": parts}
        index_path = folder / "schematic-index.json"
        index_path.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        guide = folder / "PLACEMENT.txt"
        guide.write_text(
            "SHAMAOS SCHEMATIC COLLECTION\n\n"
            f"This is ONE complete machine in {len(parts)} standard Litematica v6 files.\n"
            "Load EVERY .litematic part listed in schematic-index.json, in listed order.\n"
            "Set ALL placement origins to exactly the SAME x/y/z anchor.\n"
            "Keep rotation at 0 and mirroring disabled for every part. Do not move\n"
            "parts next to each other or align their individual bounding boxes.\n"
            f"The common anchor corresponds to saved-world coordinates {bounds['min']}.\n"
            "For the original location use those coordinates as the placement origin.\n"
            "For another empty area translate that ONE anchor for all parts together,\n"
            "keeping the same grass height. Paste every part with all air blocks\n"
            "included; owned air and holes inside the cropped regions are intentional.\n"
            "The index binds every part's file hash, counts and semantic readback.\n"
            "Follow the release's tested loading/startup settings before use.\n"
            "This export check does not certify complete-machine runtime acceptance.\n",
            encoding="utf-8")
        files = {part["name"]: folder / part["name"] for part in parts}
        files.update({index_path.name: index_path, guide.name: guide})
        inventory = {filename: {"bytes": path.stat().st_size, "sha256": sha256(path)}
                     for filename, path in files.items()}
        archive = folder / archive_output.name
        write_zip(archive, files, expected_inventory=inventory)
        _publish_file(archive, archive_output)
    return archive_output, index
