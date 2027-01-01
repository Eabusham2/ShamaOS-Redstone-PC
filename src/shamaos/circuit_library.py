"""Use prewired chips only for the exact lowered hardware and placement recipe.

The saved map in a chip is a portable subset of a fresh synthesis result.
Recompute its digest from the actual mapper output at the point of use.
Every circuit still goes through the hierarchy, geometry and timing checks.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from hashlib import sha256
import json

from . import bounded_checkpoint as cp, direct_tiles, placement_restart as restart
from .machine_timing import period_for


FOLDER = Path(__file__).with_name("hardware") / "data" / "wired"


def _identity(source, name, top, path, *, dense, center, fold, middle, pin_array, processor_rows=False,
              interior_rows=False):
    if not (name.startswith("u_") and name.isidentifier() and
            top in ("shama_"+name[2:], "shama_"+name[2:]+"_adapter")):
        raise ValueError("unrecognized prewired circuit")
    options = dict(dense=dense,center=center,fold=fold,middle=middle,pin_array=pin_array)
    if type(processor_rows) is not bool or (processor_rows and not (
            name in ("u_cpu","u_gpu") and fold and middle and pin_array and not dense and not center)):
        raise ValueError("compacted processor rows need folded, aligned processor pins")
    if processor_rows:
        options["processor_rows"] = True
    if type(interior_rows) is not bool or interior_rows and not processor_rows:
        raise ValueError("interior row routing requires the processor rows")
    if interior_rows:
        options["interior_rows"] = True
    if any(type(flag) is not bool for flag in options.values()):
        raise ValueError("prewired circuit selection must use Boolean options")
    native = sha256(direct_tiles._map_bytes(path,top)).hexdigest()
    specification = dict(schema=1,source=source,map=native,instance=name,top=top,options=options)
    return sha256(json.dumps(specification,sort_keys=True,separators=(",",":")).encode()).hexdigest(), native


@dataclass(frozen=True)
class CircuitLibrary:
    folder: Path
    source: str
    entries: dict

    @classmethod
    def open(cls, source, folder=FOLDER, *, optional=False):
        folder = Path(folder).resolve()
        index = folder / "index.json"
        if optional and not index.exists():
            return None
        data = json.loads(index.read_bytes(),object_pairs_hook=direct_tiles._unique)
        if data.get("schema")!=1 or not isinstance(data.get("circuits"),dict):
            raise ValueError("unrecognized circuit library")
        if data.get("source") != source:
            if optional:
                return None
            raise ValueError("circuit library is from a different hardware source")
        return cls(folder,source,data["circuits"])

    def restore(self, name, top, path, *, cache, reserve, surface, roof, **options):
        entry = self.entries.get(name)
        if entry is None:
            return None
        identity, native = _identity(self.source,name,top,path,**options)
        if entry["identity"]!=identity or entry["native"]!=native:
            return None
        # The index cannot redirect the reader to a different file.
        chip = self.folder / (name+".chip")
        if chip.resolve()!=chip or not chip.is_file() or chip.stat().st_size!=entry["bytes"]:
            raise ValueError("missing or moved prewired circuit "+name)
        return direct_tiles.replay_template(chip,expected_sha256=entry["sha256"],source_sha256=identity,
            top=top,surface_y=surface,maximum_y=roof,period_ticks=period_for(name),cache=cache,
            reserve_bytes=reserve)


def export_chip(folder, source, name, pins, *, options, reserve, sealed=None):
    """Write a single, explicitly named circuit. Publish the index last."""
    identity,native = _identity(source,name,pins["top"],pins["mapped"],**options)
    path = Path(folder)/(name+".chip")
    info = direct_tiles.write_template(path,source_sha256=identity,period_ticks=period_for(name),
                                       sealed=sealed,reserve_bytes=reserve,**pins)
    if info["map_sha256"]!=native:
        raise ValueError("lowered map changed during prewiring")
    return dict(identity=identity, native=native, bytes=info["bytes"], sha256=info["sha256"])


def publish_index(folder, source, entries, *, reserve):
    folder = Path(folder)
    if not entries:
        raise ValueError("cannot publish an empty circuit library")
    for name,entry in entries.items():
        if not name.startswith("u_") or not name.isidentifier():
            raise ValueError("invalid prewired circuit name")
        path = folder/(name+".chip")
        if path.stat().st_size!=entry["bytes"] or cp.sha(path)!=entry["sha256"]:
            raise ValueError("prewired circuit changed before publication")
    restart._save_json(folder/"index.json",dict(schema=1,source=source,circuits=entries),reserve)
