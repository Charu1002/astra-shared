"""Custom antenna pattern storage: the uploaded CSV/FFD source file.

veeresh (2026-11-11): a custom antenna pattern used to be persisted as the
parsed payload (custom_antenna.json). It is now persisted as the file the user
uploaded, under one of two fixed names, plus a small meta file recording what
the upload passed to the parser. Every reader parses the source file again
with the same parser and the same inputs, so the payload is identical to what
the upload produced.

Fixed names only: config.json is untrusted input on the import path, so a
stored reference is accepted only if it is exactly one of
CUSTOM_ANTENNA_PATTERN_NAMES -- never a path, never a user-supplied name.

Shared by satellite_planner.py and cli_config.py; keep this module free of
Flask imports.
"""

from __future__ import annotations

import json
import math
import os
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

# Server-side record of {ref, original filename, frequency_hz} for the
# pattern in a folder. Kept separate from config.json because browser
# autosave rewrites Current/config.json wholesale.
CUSTOM_ANTENNA_META_NAME = "custom_antenna_meta.json"

# Older projects stored the parsed payload. Never produced from an upload;
# only an existing one is carried forward (carry_forward_legacy_custom_antenna).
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


def parse_custom_antenna_pattern_text(text: str, ref: str, *, filename, frequency_hz) -> dict:
    """Parse pattern text with the parser that matches `ref`.

    `frequency_hz` must be the value the upload passed to the parser, unchanged
    (the CSV parser copies it into the payload as given). Raises ValueError for
    an unknown ref, or the parser's own error type for a rejected file.
    """
    source_format = CUSTOM_ANTENNA_PATTERN_NAMES.get(ref)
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
    if ref not in CUSTOM_ANTENNA_PATTERN_NAMES:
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
    tmp_path = path.with_name(path.name + ".tmp")
    try:
        with open(tmp_path, "wb") as fp:
            fp.write(data)
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def write_custom_antenna_pattern(
    folder: Path, ref: str, text: str, *, filename, frequency_hz, write_meta: bool = True
) -> dict:
    """Store an accepted pattern's source text in `folder` under `ref`.

    Removes the other fixed name and any legacy custom_antenna.json, so the
    folder holds exactly one pattern. Writes the meta record when write_meta
    is True (the Current folder); a saved project folder records the same
    keys in its config.json instead, so it gets no meta file. The caller must
    already have parsed `text` successfully. Returns the meta record.
    """
    meta = {REF_KEY: ref, FILENAME_KEY: filename, FREQUENCY_KEY: frequency_hz}
    errors = validate_custom_antenna_meta(meta)
    if errors:
        raise ValueError("; ".join(errors))
    folder.mkdir(parents=True, exist_ok=True)
    # Bytes, not text mode: no newline translation, so re-reading gives the
    # parser exactly the text the upload gave it.
    _atomic_write_bytes(folder / ref, text.encode("utf-8"))
    for other in CUSTOM_ANTENNA_PATTERN_NAMES:
        if other != ref:
            (folder / other).unlink(missing_ok=True)
    (folder / LEGACY_CUSTOM_ANTENNA_JSON).unlink(missing_ok=True)
    if write_meta:
        _atomic_write_bytes(folder / CUSTOM_ANTENNA_META_NAME, json.dumps(meta).encode("utf-8"))
    else:
        (folder / CUSTOM_ANTENNA_META_NAME).unlink(missing_ok=True)
    return meta


def read_custom_antenna_source(folder: Path, meta) -> tuple[dict | None, dict | None, str | None]:
    """The pattern in `folder` as a self-contained source record.

    Returns (source, payload, None) where source is the meta record plus the
    file's "text" -- what a run records and a save writes -- or
    (None, None, reason) if the file is not an accepted pattern.
    """
    payload, reason = load_custom_antenna_pattern(folder, meta)
    if payload is None:
        return None, None, reason
    text = read_custom_antenna_pattern_text(folder, meta[REF_KEY])
    return {**{key: meta.get(key) for key in META_KEYS}, "text": text}, payload, None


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
        payload = parse_custom_antenna_pattern_text(
            source["text"], meta[REF_KEY], filename=meta.get(FILENAME_KEY), frequency_hz=meta.get(FREQUENCY_KEY)
        )
    except CustomAntennaParseError as exc:
        return None, f"pattern file {meta[REF_KEY]} was rejected: {getattr(exc, 'detail', None) or exc}"
    payload = normalize_custom_antenna(payload)
    if not (payload.get("enabled") and payload.get("validation", {}).get("is_valid")):
        return None, f"pattern file {meta[REF_KEY]} is not a valid pattern"
    written = write_custom_antenna_pattern(
        folder,
        meta[REF_KEY],
        source["text"],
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
    """Read a stored pattern's text. Raises ValueError/OSError with a reason."""
    if ref not in CUSTOM_ANTENNA_PATTERN_NAMES:
        raise ValueError(f"unsupported pattern reference {ref!r}")
    path = folder / ref
    if not path.is_file():
        raise FileNotFoundError(f"pattern file {ref} is missing")
    if path.stat().st_size > CUSTOM_ANTENNA_UPLOAD_MAX_BYTES:
        raise ValueError(f"pattern file {ref} is too large")
    try:
        return path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"pattern file {ref} is not UTF-8 text") from exc


def load_custom_antenna_pattern(folder: Path, meta) -> tuple[dict | None, str | None]:
    """Parse the pattern `meta` names from `folder`.

    Returns (payload, None) on success, or (None, reason) when the record is
    invalid, the file is missing/unreadable, or the parser rejects it.
    """
    errors = validate_custom_antenna_meta(meta)
    if errors:
        return None, "; ".join(errors)
    ref = meta[REF_KEY]
    try:
        text = read_custom_antenna_pattern_text(folder, ref)
    except (OSError, ValueError) as exc:
        return None, str(exc)
    try:
        payload = parse_custom_antenna_pattern_text(
            text, ref, filename=meta.get(FILENAME_KEY), frequency_hz=meta.get(FREQUENCY_KEY)
        )
    except CustomAntennaParseError as exc:
        return None, f"pattern file {ref} was rejected: {getattr(exc, 'detail', None) or exc}"
    payload = normalize_custom_antenna(payload)
    if not (payload.get("enabled") and payload.get("validation", {}).get("is_valid")):
        return None, f"pattern file {ref} is not a valid pattern"
    return payload, None


def copy_custom_antenna_pattern(src_dir: Path, dst_dir: Path, meta) -> tuple[dict | None, str | None]:
    """Copy the pattern `meta` names from `src_dir` to `dst_dir`, replacing
    whatever pattern `dst_dir` held.

    The source is parsed first (load_custom_antenna_pattern) and only copied
    if it is accepted, so a missing, oversized or rejected file is never
    propagated. Returns (meta written to dst_dir, None) or (None, reason).
    """
    payload, reason = load_custom_antenna_pattern(src_dir, meta)
    if payload is None:
        return None, reason
    text = read_custom_antenna_pattern_text(src_dir, meta[REF_KEY])
    written = write_custom_antenna_pattern(
        dst_dir, meta[REF_KEY], text, filename=meta.get(FILENAME_KEY), frequency_hz=meta.get(FREQUENCY_KEY)
    )
    return written, None


def meta_from_rf(rf) -> dict:
    """The {ref, filename, frequency_hz} record held in a config's rf block."""
    if not isinstance(rf, dict):
        return {}
    return {key: rf.get(key) for key in META_KEYS}


def _is_valid_payload(payload) -> bool:
    return isinstance(payload, dict) and bool(
        payload.get("enabled") and (payload.get("validation") or {}).get("is_valid")
    )


def read_legacy_custom_antenna_payload(folder: Path) -> dict | None:
    """The normalized payload in `folder`/custom_antenna.json, or None if it is
    absent, unreadable, oversized or not a valid pattern."""
    path = folder / LEGACY_CUSTOM_ANTENNA_JSON
    try:
        if not path.is_file() or path.stat().st_size > 4 * CUSTOM_ANTENNA_UPLOAD_MAX_BYTES:
            return None
        with open(path, encoding="utf-8") as fp:
            payload = normalize_custom_antenna(json.load(fp))
    except (OSError, ValueError):
        return None
    return payload if _is_valid_payload(payload) else None


def carry_forward_legacy_custom_antenna(folder: Path, payload) -> bool:
    """Write an existing legacy pattern's payload as `folder`/custom_antenna.json.

    veeresh (2026-11-11), Stage 5: the legacy format is never produced from a
    new upload. This is used only to keep a pattern that already came from a
    legacy project -- its working copy in Current while it is open, and the
    project's own file when it is saved again -- so re-saving such a project
    does not drop its pattern. Removes any CSV/FFD and meta in `folder`, so
    the folder holds exactly one pattern. Returns False (writing nothing) for
    an invalid payload.
    """
    payload = normalize_custom_antenna(payload) if isinstance(payload, dict) else None
    if not _is_valid_payload(payload):
        return False
    folder.mkdir(parents=True, exist_ok=True)
    _atomic_write_bytes(folder / LEGACY_CUSTOM_ANTENNA_JSON, json.dumps(payload).encode("utf-8"))
    for name in (*CUSTOM_ANTENNA_PATTERN_NAMES, CUSTOM_ANTENNA_META_NAME):
        (folder / name).unlink(missing_ok=True)
    return True


def clear_custom_antenna_pattern(folder: Path) -> None:
    """Remove every stored pattern file, the meta record and any legacy JSON."""
    for name in (*CUSTOM_ANTENNA_PATTERN_NAMES, CUSTOM_ANTENNA_META_NAME, LEGACY_CUSTOM_ANTENNA_JSON):
        (folder / name).unlink(missing_ok=True)
