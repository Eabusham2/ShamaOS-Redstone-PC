"""Temporary, disk-backed integrity bookkeeping for native snapshot restores.

Coordinates and digests arrive from the strict snapshot decoder. This index
keeps whole-world coordinate sets and readback records out of Python memory;
its caller owns the temporary directory and removes it after closing.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3

from .worldio import WorldWriteError


class SnapshotInventory:
    def __init__(self, path: Path):
        # SQLite's ordinary connect would open an existing database. Never
        # adopt somebody else's index, even when the caller chose a fresh dir.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)
        self.connection = sqlite3.connect(path)
        try:
            self.connection.execute("PRAGMA cache_size=-2048")
            self.connection.execute("PRAGMA temp_store=FILE")
            self.connection.execute("PRAGMA mmap_size=0")
            self.connection.execute("CREATE TABLE source (x INTEGER,z INTEGER,PRIMARY KEY(x,z)) WITHOUT ROWID")
            self.connection.execute("CREATE TABLE output (x INTEGER,z INTEGER,digest BLOB NOT NULL,blocks INTEGER NOT NULL,entities BLOB NOT NULL,PRIMARY KEY(x,z)) WITHOUT ROWID")
        except Exception:
            self.connection.close()
            raise
        self.source_count = self.output_count = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.connection.close()

    def add_source(self, x: int, z: int):
        try:
            self.connection.execute("INSERT INTO source VALUES (?,?)", (x, z))
        except sqlite3.IntegrityError as error:
            raise WorldWriteError("snapshot source repeats a native chunk") from error
        self.source_count += 1

    def has_source(self, x: int, z: int) -> bool:
        return self.connection.execute("SELECT 1 FROM source WHERE x=? AND z=?", (x, z)).fetchone() is not None

    def record_output(self, x: int, z: int, fingerprint: tuple[str, int], entity_digest: str):
        digest, blocks = fingerprint
        try:
            self.connection.execute("INSERT INTO output VALUES (?,?,?,?,?)",
                                    (x, z, bytes.fromhex(digest), blocks, bytes.fromhex(entity_digest)))
        except sqlite3.IntegrityError as error:
            raise WorldWriteError("snapshot repeats a native chunk") from error
        self.output_count += 1

    def missing_source_count(self) -> int:
        return self.connection.execute(
            "SELECT count(*) FROM source WHERE NOT EXISTS "
            "(SELECT 1 FROM output WHERE output.x=source.x AND output.z=source.z)"
        ).fetchone()[0]

    def source_digest(self) -> str:
        # Byte-for-byte parity with json.dumps(sorted(coordinate_set),
        # separators=(',', ':')), without building that list or JSON string.
        digest = hashlib.sha256(b"[")
        separator = b""
        for row in self.connection.execute("SELECT x,z FROM source ORDER BY x,z"):
            digest.update(separator)
            digest.update(json.dumps(row, separators=(",", ":")).encode())
            separator = b","
        digest.update(b"]")
        return digest.hexdigest()

    def outputs(self):
        for x, z, digest, blocks, entities in self.connection.execute(
                "SELECT x,z,digest,blocks,entities FROM output ORDER BY x,z"):
            yield x, z, (digest.hex(), blocks), entities.hex()
