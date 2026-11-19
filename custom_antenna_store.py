"""Custom antenna pattern storage: the uploaded CSV/FFD source file.

veeresh (2026-11-11): a custom antenna pattern used to be persisted as the
parsed payload (custom_antenna.json). It is now persisted as the file the user
uploaded, byte for byte, under one of two fixed names, plus a small meta file
recording what the upload passed to the parser. Every reader parses the
source file again with the same parser and the same inputs, so the payload is
identical to what the upload produced.

Fixed names only: config.json is untrusted input on the import path, so a
stored reference is accepted only if it is exactly one of
CUSTOM_ANTENNA_PATTERN_NAMES -- never a path, never a user-supplied name.

The older custom_antenna.json format is neither read nor written (Issue #149,
"Compatibility"): a project that references it opens and imports with its
pattern reported as not restored. A stale copy left in a folder is only ever
deleted.

Shared by satellite_planner.py and cli_config.py; keep this module free of
Flask imports.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

from astra_shared.custom_antenna_csv_parser import CustomAntennaCsvError, parse_custom_antenna_csv_text
from astra_shared.custom_antenna_ffd_parser import CustomAntennaFfdError, parse_custom_antenna_ffd_text
from astra_shared.custom_antenna_schema import normalize_custom_antenna

CUSTOM_ANTENNA_CSV_NAME = "custom_antenna.csv"
CUSTOM_ANTENNA_FFD_NAME = "custom_antenna.ffd"
# Stored file name -> source format (the parser to use).
CUSTOM_ANTENNA_PATTERN_NAMES: dict[str, str] = {
    CUSTOM_ANTENNA_CSV_NAME: "csv",
    CUSTOM_ANTENNA_FFD_NAME: "ffd",
}
CUSTOM_ANTENNA_REF_BY_FORMAT: dict[str, str] = {fmt: name for name, fmt in CUSTOM_ANTENNA_PATTERN_NAMES.items()}


def is_pattern_ref(value) -> bool:
    """True if value is one of the fixed stored pattern-file names.

    A reference read from a config or meta file is untrusted. A list or dict
    cannot be looked up in CUSTOM_ANTENNA_PATTERN_NAMES (TypeError), so check
    the type first (review 156-L).
    """
    return isinstance(value, str) and value in CUSTOM_ANTENNA_PATTERN_NAMES


# Server-side record of {ref, original filename, frequency_hz} for the
# pattern in a folder. Kept separate from config.json because browser
# autosave rewrites Current/config.json wholesale.
CUSTOM_ANTENNA_META_NAME = "custom_antenna_meta.json"

# The older format (the parsed payload as JSON). Not supported: the name is
# kept only to recognise an old reference (reported as not restored) and to
# delete a stale copy.
LEGACY_CUSTOM_ANTENNA_JSON = "custom_antenna.json"

# Same cap the upload routes apply.
CUSTOM_ANTENNA_UPLOAD_MAX_BYTES = 2 * 1024 * 1024
MAX_ORIGINAL_FILENAME_LENGTH = 255

# config.json / meta keys.
REF_KEY = "custom_antenna_ref"
FILENAME_KEY = "custom_antenna_filename"
FREQUENCY_KEY = "custom_antenna_frequency_hz"
META_KEYS = (REF_KEY, FILENAME_KEY, FREQUENCY_KEY)

CustomAntennaParseError = (CustomAntennaCsvError, CustomAntennaFfdError)

# Parsed-pattern cache (Issue #149, "Points to check": a 2 MB file takes about
# 0.3 s to parse, and Open, Save, run start and every viewer request without
# a handle parse it). Keyed by the file's content hash plus the parser inputs,
# not by path and modification time: the key then cannot go stale when a
# file is replaced within the clock's resolution, and a project's file and
# its copy in Current share one entry. Callers get a deep copy.
_PARSE_CACHE_MAX_ENTRIES = 8
_PARSE_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_PARSE_CACHE_LOCK = threading.Lock()


def parse_custom_antenna_pattern_text(text: str, ref: str, *, filename, frequency_hz) -> dict:
    """Parse pattern text with the parser that matches `ref`.

    `text` is the file decoded as the upload decodes it (UTF-8, a leading BOM
    removed). `frequency_hz` must be the value the upload passed to the
    parser, unchanged (the CSV parser copies it into the payload as given).
    Raises ValueError for an unknown ref, or the parser's own error type for
    a rejected file.
    """
    source_format = CUSTOM_ANTENNA_PATTERN_NAMES.get(ref) if is_pattern_ref(ref) else None
    if source_format == "csv":
        return parse_custom_antenna_csv_text(text, filename=filename, frequency_hz=frequency_hz)
    if source_format == "ffd":
        return parse_custom_antenna_ffd_text(text, filename=filename, frequency_hz=frequency_hz)
    raise ValueError(f"Unsupported custom antenna pattern reference: {ref!r}")


def validate_custom_antenna_meta(meta) -> list[str]:
    """Check a {ref, filename, frequency_hz} record from meta or config.json.

    Empty list means valid. frequency_hz may be None (a CSV uploaded without
    one, or an FFD relying on its own header); otherwise it must convert to a
    positive finite number. It is not converted here -- the stored value is
    passed to the parser exactly as recorded.
    """
    if not isinstance(meta, dict):
        return ["custom antenna pattern record must be an object"]
    errors: list[str] = []
    ref = meta.get(REF_KEY)
    if not is_pattern_ref(ref):
        errors.append(
            f"{REF_KEY} must be one of: {', '.join(sorted(CUSTOM_ANTENNA_PATTERN_NAMES))} (got {ref!r})"
        )
    filename = meta.get(FILENAME_KEY)
    if filename is not None:
        if (
            not isinstance(filename, str)
            or not filename
            or len(filename) > MAX_ORIGINAL_FILENAME_LENGTH
            or Path(filename).name != filename
            or "\\" in filename
        ):
            errors.append(f"{FILENAME_KEY} must be a plain file name of at most {MAX_ORIGINAL_FILENAME_LENGTH} characters")
    frequency = meta.get(FREQUENCY_KEY)
    if frequency is not None:
        try:
            if isinstance(frequency, bool):
                raise TypeError
            value = float(frequency)
        except (TypeError, ValueError):
            errors.append(f"{FREQUENCY_KEY} must be a number")
        else:
            if not math.isfinite(value) or value <= 0:
                errors.append(f"{FREQUENCY_KEY} must be a positive finite number")
    return errors


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    # A unique temp file per write (review 156-D): two uploads at once must
    # not share one temp name.
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(data)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _content_bytes(content) -> bytes:
    """Stored bytes for `content`: bytes as given; text (a source record's
    "text") encoded as UTF-8, which restores the original bytes because that
    text was decoded from them as plain UTF-8 (a BOM kept as U+FEFF)."""
    return content if isinstance(content, bytes) else content.encode("utf-8")


def _source_text(raw: bytes) -> str:
    """A source record's "text": the stored bytes as plain UTF-8, so a BOM is
    kept (as U+FEFF) and encoding it again gives the same bytes."""
    return raw.decode("utf-8")


def write_custom_antenna_pattern(
    folder: Path, ref: str, content, *, filename, frequency_hz, write_meta: bool = True
) -> dict:
    """Store an accepted pattern's file in `folder` under `ref`.

    `content` is the uploaded file's bytes (stored unchanged), or a source
    record's text (see _source_text). Removes the other fixed name and any
    stale custom_antenna.json, so the folder holds exactly one pattern.
    Writes the meta record when write_meta is True (the Current folder); a
    saved project folder records the same keys in its config.json instead,
    so it gets no meta file. The caller must already have parsed the content
    successfully. Returns the meta record.
    """
    meta = {REF_KEY: ref, FILENAME_KEY: filename, FREQUENCY_KEY: frequency_hz}
    errors = validate_custom_antenna_meta(meta)
    if errors:
        raise ValueError("; ".join(errors))
    folder.mkdir(parents=True, exist_ok=True)
    # Meta first out, last in (review 156-D): a failure part way leaves no
    # meta, never the new file paired with the previous upload's meta.
    (folder / CUSTOM_ANTENNA_META_NAME).unlink(missing_ok=True)
    _atomic_write_bytes(folder / ref, _content_bytes(content))
    for other in CUSTOM_ANTENNA_PATTERN_NAMES:
        if other != ref:
            (folder / other).unlink(missing_ok=True)
    (folder / LEGACY_CUSTOM_ANTENNA_JSON).unlink(missing_ok=True)
    if write_meta:
        _atomic_write_bytes(folder / CUSTOM_ANTENNA_META_NAME, json.dumps(meta).encode("utf-8"))
    return meta


def _read_stored_bytes(folder: Path, ref: str) -> bytes:
    """A stored pattern file's bytes. Raises ValueError/OSError with a reason."""
    if not is_pattern_ref(ref):
        raise ValueError(f"unsupported pattern reference {ref!r}")
    path = folder / ref
    if not path.is_file():
        raise FileNotFoundError(f"pattern file {ref} is missing")
    if path.stat().st_size > CUSTOM_ANTENNA_UPLOAD_MAX_BYTES:
        raise ValueError(f"pattern file {ref} is too large")
    raw = path.read_bytes()
    if len(raw) > CUSTOM_ANTENNA_UPLOAD_MAX_BYTES:
        raise ValueError(f"pattern file {ref} is too large")
    return raw


def _parse_pattern_bytes(raw: bytes, meta: dict) -> tuple[dict | None, str | None]:
    """Parse a pattern file's bytes as the upload does, through the cache.

    `meta` must already be valid. Returns (payload, None) for an accepted,
    valid pattern -- a deep copy the caller may change -- or (None, reason).
    """
    ref = meta[REF_KEY]
    filename = meta.get(FILENAME_KEY)
    frequency = meta.get(FREQUENCY_KEY)
    key = (
        ref,
        filename,
        type(frequency).__name__,
        repr(frequency),
        hashlib.sha256(raw).hexdigest(),
    )
    with _PARSE_CACHE_LOCK:
        cached = _PARSE_CACHE.get(key)
        if cached is not None:
            _PARSE_CACHE.move_to_end(key)
    if cached is not None:
        return copy.deepcopy(cached), None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, f"pattern file {ref} is not UTF-8 text"
    try:
        payload = parse_custom_antenna_pattern_text(text, ref, filename=filename, frequency_hz=frequency)
    except CustomAntennaParseError as exc:
        return None, f"pattern file {ref} was rejected: {getattr(exc, 'detail', None) or exc}"
    payload = normalize_custom_antenna(payload)
    if not (payload.get("enabled") and payload.get("validation", {}).get("is_valid")):
        return None, f"pattern file {ref} is not a valid pattern"
    with _PARSE_CACHE_LOCK:
        _PARSE_CACHE[key] = payload
        _PARSE_CACHE.move_to_end(key)
        while len(_PARSE_CACHE) > _PARSE_CACHE_MAX_ENTRIES:
            _PARSE_CACHE.popitem(last=False)
    return copy.deepcopy(payload), None


def _load_pattern(folder: Path, meta) -> tuple[dict | None, bytes | None, str | None]:
    """(payload, the file's bytes, None), or (None, None, reason). The file is
    read once, so the bytes are exactly the ones that were parsed."""
    errors = validate_custom_antenna_meta(meta)
    if errors:
        return None, None, "; ".join(errors)
    try:
        raw = _read_stored_bytes(folder, meta[REF_KEY])
    except (OSError, ValueError) as exc:
        return None, None, str(exc)
    payload, reason = _parse_pattern_bytes(raw, meta)
    if payload is None:
        return None, None, reason
    return payload, raw, None


def load_custom_antenna_pattern(folder: Path, meta) -> tuple[dict | None, str | None]:
    """Parse the pattern `meta` names from `folder`.

    Returns (payload, None) on success, or (None, reason) when the record is
    invalid, the file is missing/unreadable, or the parser rejects it.
    """
    payload, _raw, reason = _load_pattern(folder, meta)
    return payload, reason


def read_custom_antenna_source(folder: Path, meta) -> tuple[dict | None, dict | None, str | None]:
    """The pattern in `folder` as a self-contained source record.

    Returns (source, payload, None) where source is the meta record plus the
    file's "text" (see _source_text) -- what a run records and a save writes
    -- or (None, None, reason) if the file is not an accepted pattern.
    """
    payload, raw, reason = _load_pattern(folder, meta)
    if payload is None:
        return None, None, reason
    return {**{key: meta.get(key) for key in META_KEYS}, "text": _source_text(raw)}, payload, None


def write_custom_antenna_source(folder: Path, source, *, write_meta: bool) -> tuple[dict | None, str | None]:
    """Write a source record (see read_custom_antenna_source) into `folder`
    after parsing its text again. Returns (meta, None) or (None, reason)."""
    if not isinstance(source, dict) or not isinstance(source.get("text"), str):
        return None, "no pattern file text was recorded"
    meta = {key: source.get(key) for key in META_KEYS}
    errors = validate_custom_antenna_meta(meta)
    if errors:
        return None, "; ".join(errors)
    try:
        raw = _content_bytes(source["text"])
    except UnicodeEncodeError:
        return None, f"pattern file {meta[REF_KEY]} is not UTF-8 text"
    if len(raw) > CUSTOM_ANTENNA_UPLOAD_MAX_BYTES:
        return None, f"pattern file {meta[REF_KEY]} is too large"
    payload, reason = _parse_pattern_bytes(raw, meta)
    if payload is None:
        return None, reason
    written = write_custom_antenna_pattern(
        folder,
        meta[REF_KEY],
        raw,
        filename=meta.get(FILENAME_KEY),
        frequency_hz=meta.get(FREQUENCY_KEY),
        write_meta=write_meta,
    )
    return written, None


def read_custom_antenna_meta(folder: Path) -> dict | None:
    """The folder's meta record, or None if absent, unreadable or invalid."""
    try:
        with open(folder / CUSTOM_ANTENNA_META_NAME, encoding="utf-8") as fp:
            meta = json.load(fp)
    except (OSError, json.JSONDecodeError):
        return None
    if validate_custom_antenna_meta(meta):
        return None
    return {key: meta.get(key) for key in META_KEYS}


def read_custom_antenna_pattern_text(folder: Path, ref: str) -> str:
    """A stored pattern's text as the parser gets it (UTF-8, BOM removed).
    Raises ValueError/OSError with a reason."""
    raw = _read_stored_bytes(folder, ref)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"pattern file {ref} is not UTF-8 text") from exc


def copy_custom_antenna_pattern(src_dir: Path, dst_dir: Path, meta) -> tuple[dict | None, str | None]:
    """Copy the pattern `meta` names from `src_dir` to `dst_dir`, replacing
    whatever pattern `dst_dir` held, with a meta record.

    The source is parsed first and only copied if it is accepted, so a
    missing, oversized or rejected file is never propagated. The bytes copied
    are the ones parsed. Returns (meta written to dst_dir, None) or
    (None, reason).
    """
    payload, raw, reason = _load_pattern(src_dir, meta)
    if payload is None:
        return None, reason
    written = write_custom_antenna_pattern(
        dst_dir, meta[REF_KEY], raw, filename=meta.get(FILENAME_KEY), frequency_hz=meta.get(FREQUENCY_KEY)
    )
    return written, None


def meta_from_rf(rf) -> dict:
    """The {ref, filename, frequency_hz} record held in a config's rf block."""
    if not isinstance(rf, dict):
        return {}
    return {key: rf.get(key) for key in META_KEYS}


def clear_custom_antenna_pattern(folder: Path) -> None:
    """Remove every stored pattern file, the meta record and any stale
    custom_antenna.json."""
    for name in (*CUSTOM_ANTENNA_PATTERN_NAMES, CUSTOM_ANTENNA_META_NAME, LEGACY_CUSTOM_ANTENNA_JSON):
        (folder / name).unlink(missing_ok=True)
