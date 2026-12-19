"""The compressed terrain-snapshot representation carried by the plugin/endbotd link."""

from __future__ import annotations

import base64
import binascii
import math
import zlib
from collections.abc import Mapping

from endbot_core.pathfinding import Terrain

MAX_WIDTH = 129
MAX_HEIGHT = 48
MAX_DEPTH = 129
MAX_CELLS = 600_000
ENCODING = "zlib+base64"
# Deflate can expand incompressible input slightly. zlib 1.x writes 600,191 bytes for the 600,000-cell
# worst case; the small slack keeps this validation independent of a patch-level deflate implementation detail.
MAX_COMPRESSED_BYTES = MAX_CELLS + 256
MAX_ENCODED_CHARS = 4 * math.ceil(MAX_COMPRESSED_BYTES / 3)


def _triple(values: object, name: str) -> tuple[int, int, int]:
    if not isinstance(values, (list, tuple)) or len(values) != 3:
        raise ValueError(f"{name} must be three integer coordinates")
    if any(type(value) is not int for value in values):
        raise ValueError(f"{name} must be three integer coordinates")
    return tuple(values)


def _size(values: object) -> tuple[int, int, int]:
    size = _triple(values, "size")
    dx, dy, dz = size
    if dx < 1 or dy < 1 or dz < 1:
        raise ValueError("terrain dimensions must be positive")
    if dx > MAX_WIDTH or dy > MAX_HEIGHT or dz > MAX_DEPTH:
        raise ValueError(f"terrain dimensions exceed {MAX_WIDTH}x{MAX_HEIGHT}x{MAX_DEPTH}")
    if dx * dy * dz > MAX_CELLS:
        raise ValueError(f"terrain snapshots are limited to {MAX_CELLS} cells")
    return size


def encode_snapshot(snapshot: Terrain | Mapping) -> dict:
    """Encode one raw snapshot as the ``snapshot`` object of a ``terrain_status`` result."""
    if isinstance(snapshot, Terrain):
        origin, size, cells = snapshot.origin, snapshot.size, snapshot.cells
    elif isinstance(snapshot, Mapping):
        origin, size, cells = snapshot.get("origin"), snapshot.get("size"), snapshot.get("cells")
    else:
        raise TypeError("snapshot must be a Terrain or mapping")
    origin = _triple(origin, "origin")
    size = _size(size)
    if not isinstance(cells, (bytes, bytearray, memoryview)):
        raise TypeError("terrain cells must be bytes")
    raw = bytes(cells)
    expected = size[0] * size[1] * size[2]
    if len(raw) != expected:
        raise ValueError(f"terrain cells must contain exactly {expected} entries")
    compressed = zlib.compress(raw, 6)
    if len(compressed) > MAX_COMPRESSED_BYTES:
        raise ValueError("compressed terrain snapshot is too large")
    encoded = base64.b64encode(compressed).decode("ascii")
    if len(encoded) > MAX_ENCODED_CHARS:
        raise ValueError("encoded terrain snapshot is too large")
    return {"origin": list(origin), "size": list(size), "encoding": ENCODING, "cells": encoded}


def decode_cells(encoded: object, size: object) -> bytes:
    """Decode cells for ``size``, bounding decompression before the exact-length check."""
    size = _size(size)
    expected = size[0] * size[1] * size[2]
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("encoded terrain cells must be a non-empty string")
    if len(encoded) > MAX_ENCODED_CHARS:
        raise ValueError("encoded terrain snapshot is too large")
    try:
        encoded_bytes = encoded.encode("ascii")
    except UnicodeEncodeError:
        raise ValueError("encoded terrain cells must be base64") from None
    try:
        compressed = base64.b64decode(encoded_bytes, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("encoded terrain cells must be base64") from None
    if len(compressed) > MAX_COMPRESSED_BYTES:
        raise ValueError("compressed terrain snapshot is too large")
    decompressor = zlib.decompressobj()
    try:
        raw = decompressor.decompress(compressed, max_length=expected + 1)
    except zlib.error:
        raise ValueError("encoded terrain cells are not valid zlib data") from None
    if len(raw) != expected:
        raise ValueError(f"terrain cells must decompress to exactly {expected} entries")
    if not decompressor.eof or decompressor.unconsumed_tail or decompressor.unused_data:
        raise ValueError("compressed terrain cells do not end with the snapshot")
    return raw


def decode_snapshot(snapshot: object) -> Terrain:
    """Decode and validate a wire ``snapshot`` object as pathfinding terrain."""
    if not isinstance(snapshot, Mapping):
        raise TypeError("snapshot must be an object")
    if snapshot.get("encoding") != ENCODING:
        raise ValueError(f"snapshot encoding must be {ENCODING}")
    origin = _triple(snapshot.get("origin"), "origin")
    size = _size(snapshot.get("size"))
    return Terrain(origin, size, decode_cells(snapshot.get("cells"), size))


__all__ = [
    "ENCODING",
    "MAX_CELLS",
    "MAX_COMPRESSED_BYTES",
    "MAX_DEPTH",
    "MAX_ENCODED_CHARS",
    "MAX_HEIGHT",
    "MAX_WIDTH",
    "decode_cells",
    "decode_snapshot",
    "encode_snapshot",
]
