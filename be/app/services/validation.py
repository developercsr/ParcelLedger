"""Input manifest hashing and streaming JSON-array / JSONL scan validation."""

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.db.nosql import compute_canonical_scan_hash

VALID_SCAN_KINDS = frozenset({"PICKED_UP", "IN_TRANSIT", "DELIVERY_FAILED", "DELIVERED"})
REQUIRED_FIELDS = ("event_id", "parcel_id", "kind", "occurred_at", "device_id", "metadata")

# Strict UTC timestamp to the second: YYYY-MM-DDTHH:MM:SSZ or +00:00
_UTC_SECOND_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|\+00:00)$"
)
_JSON_STREAM_CHUNK_CHARS = 1024 * 1024
_MAX_ELEMENT_BUFFER_CHARS = 32 * 1024 * 1024


@dataclass(frozen=True)
class ParsedScan:
    """Validated scan event ready for duplicate/conflict check and storage."""

    event_id: str
    parcel_id: str
    kind: str
    occurred_at: str
    occurred_at_epoch: int
    device_id: str
    metadata: dict[str, Any]
    content_hash: bytes


@dataclass(frozen=True)
class RejectionRecord:
    """Validation or conflict rejection metadata."""

    filename: str
    line_number: int
    reason: str
    detail: str
    event_id: str | None = None
    parcel_id: str | None = None


@dataclass(frozen=True)
class InputFileSpec:
    """Resolved input file with deterministic relative filename."""

    rel_name: str
    abs_path: str


def parse_utc_second(value: Any) -> tuple[str, int] | None:
    """Validate and normalize a UTC timestamp string to second precision."""
    if not isinstance(value, str) or not _UTC_SECOND_RE.match(value):
        return None
    normalized = value[:-6] + "Z" if value.endswith("+00:00") else value
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo != UTC or dt.microsecond != 0:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), int(dt.timestamp())


def validate_parsed_obj(
    obj: Any,
    *,
    filename: str,
    line_number: int,
) -> ParsedScan | RejectionRecord:
    """Validate a decoded JSON scan object."""
    if not isinstance(obj, dict):
        return RejectionRecord(
            filename=filename,
            line_number=line_number,
            reason="invalid_record",
            detail="Scan event must decode to a JSON object",
        )

    raw_event_id = obj.get("event_id")
    raw_parcel_id = obj.get("parcel_id")
    event_id_hint = raw_event_id if isinstance(raw_event_id, str) else None
    parcel_id_hint = raw_parcel_id if isinstance(raw_parcel_id, str) else None

    for field in REQUIRED_FIELDS:
        if field not in obj:
            return RejectionRecord(
                filename=filename,
                line_number=line_number,
                event_id=event_id_hint,
                parcel_id=parcel_id_hint,
                reason="missing_field",
                detail=f"Missing required field '{field}'",
            )

    for str_field in ("event_id", "parcel_id", "device_id"):
        val = obj[str_field]
        if not isinstance(val, str) or not val.strip():
            return RejectionRecord(
                filename=filename,
                line_number=line_number,
                event_id=event_id_hint,
                parcel_id=parcel_id_hint,
                reason="invalid_field",
                detail=f"Field '{str_field}' must be a non-empty string",
            )

    kind = obj["kind"]
    if not isinstance(kind, str) or kind not in VALID_SCAN_KINDS:
        return RejectionRecord(
            filename=filename,
            line_number=line_number,
            event_id=obj["event_id"],
            parcel_id=obj["parcel_id"],
            reason="unsupported_scan_type",
            detail=f"Unsupported scan kind: {kind!r}",
        )

    parsed_ts = parse_utc_second(obj["occurred_at"])
    if parsed_ts is None:
        return RejectionRecord(
            filename=filename,
            line_number=line_number,
            event_id=obj["event_id"],
            parcel_id=obj["parcel_id"],
            reason="invalid_timestamp",
            detail=f"Invalid UTC second timestamp: {obj['occurred_at']!r}",
        )
    occurred_at_norm, occurred_at_epoch = parsed_ts

    metadata = obj["metadata"]
    if not isinstance(metadata, dict):
        return RejectionRecord(
            filename=filename,
            line_number=line_number,
            event_id=obj["event_id"],
            parcel_id=obj["parcel_id"],
            reason="invalid_metadata",
            detail="Field 'metadata' must be a JSON object",
        )

    event_id = obj["event_id"]
    parcel_id = obj["parcel_id"]
    device_id = obj["device_id"]
    content_hash = compute_canonical_scan_hash(
        event_id=event_id,
        parcel_id=parcel_id,
        kind=kind,
        occurred_at=occurred_at_norm,
        device_id=device_id,
        metadata=metadata,
    )
    return ParsedScan(
        event_id=event_id,
        parcel_id=parcel_id,
        kind=kind,
        occurred_at=occurred_at_norm,
        occurred_at_epoch=occurred_at_epoch,
        device_id=device_id,
        metadata=metadata,
        content_hash=content_hash,
    )


def validate_raw_line(
    raw_line: str,
    *,
    filename: str,
    line_number: int,
) -> ParsedScan | RejectionRecord:
    """Parse and validate a single JSONL line without loading the whole file."""
    stripped = raw_line.rstrip("\r\n")
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError as exc:
        return RejectionRecord(
            filename=filename,
            line_number=line_number,
            reason="malformed_json",
            detail=str(exc),
        )
    return validate_parsed_obj(obj, filename=filename, line_number=line_number)


def is_json_array_file(path: str | Path) -> bool:
    """Return True if the first non-whitespace character in the UTF-8 file is '['."""
    with open(path, encoding="utf-8-sig") as fh:
        while True:
            chunk = fh.read(4096)
            if not chunk:
                return False
            stripped = chunk.lstrip()
            if stripped:
                return stripped[0] == "["


def _skip_ws(fh: Any, buf: str, pos: int, eof: bool) -> tuple[str, int, bool]:
    while True:
        buf_len = len(buf)
        while pos < buf_len and buf[pos].isspace():
            pos += 1
        if pos < buf_len or eof:
            return buf, pos, eof
        buf = fh.read(_JSON_STREAM_CHUNK_CHARS)
        pos = 0
        if not buf:
            eof = True
            return buf, pos, eof


def iter_json_array_items(path: str | Path, *, start_index: int = 0) -> Iterator[tuple[int, Any]]:
    """Stream items from a JSON array file ([...]) in bounded memory."""
    decoder = json.JSONDecoder()
    with open(path, encoding="utf-8-sig") as fh:
        buf, pos, eof = _skip_ws(fh, "", 0, False)
        if pos >= len(buf) or buf[pos] != "[":
            raise ValueError(
                f"JSON file '{Path(path).name}' must contain a top-level list ([...]) of events."
            )
        pos += 1
        item_idx = 0
        expect_comma = False

        while True:
            buf, pos, eof = _skip_ws(fh, buf, pos, eof)
            if pos >= len(buf):
                raise ValueError(f"Malformed JSON array in '{Path(path).name}': missing closing ']'.")
            if buf[pos] == "]":
                pos += 1
                buf, pos, eof = _skip_ws(fh, buf, pos, eof)
                if pos < len(buf):
                    raise ValueError(
                        f"Malformed JSON in '{Path(path).name}': trailing content after ']'."
                    )
                break

            if expect_comma:
                if buf[pos] != ",":
                    raise ValueError(
                        f"Malformed JSON array in '{Path(path).name}' near item {item_idx + 1}."
                    )
                pos += 1
                buf, pos, eof = _skip_ws(fh, buf, pos, eof)
                if pos >= len(buf):
                    raise ValueError(
                        f"Malformed JSON array in '{Path(path).name}': unexpected end after ','."
                    )
                if buf[pos] == "]":
                    raise ValueError(
                        f"Malformed JSON array in '{Path(path).name}': trailing comma before ']'."
                    )

            while True:
                try:
                    obj, end_pos = decoder.raw_decode(buf, pos)
                    if end_pos == len(buf) and not eof and isinstance(obj, (int, float)):
                        more = fh.read(_JSON_STREAM_CHUNK_CHARS)
                        if not more:
                            eof = True
                        else:
                            buf += more
                            continue
                    break
                except json.JSONDecodeError as exc:
                    if eof:
                        raise ValueError(
                            f"Malformed JSON syntax in '{Path(path).name}' near item {item_idx + 1}: {exc}"
                        ) from exc
                    if pos > 0:
                        buf = buf[pos:]
                        pos = 0
                    if len(buf) >= _MAX_ELEMENT_BUFFER_CHARS:
                        raise ValueError(
                            f"JSON element {item_idx + 1} in '{Path(path).name}' exceeds max chunk limit."
                        ) from exc
                    more = fh.read(_JSON_STREAM_CHUNK_CHARS)
                    if not more:
                        eof = True
                    else:
                        buf += more

            pos = end_pos
            if pos >= _JSON_STREAM_CHUNK_CHARS:
                buf = buf[pos:]
                pos = 0
            item_idx += 1
            if item_idx > start_index:
                yield item_idx, obj
            expect_comma = True


def _count_file_rows(path: str, *, require_json_array: bool) -> int:
    if is_json_array_file(path):
        count = 0
        for count, _ in iter_json_array_items(path):
            pass
        return count
    if require_json_array:
        raise ValueError(
            f"JSON file '{Path(path).name}' must contain a JSON array (list) of scan events."
        )
    file_rows = 0
    last_byte = b""
    with open(path, "rb") as fh:
        while True:
            buf = fh.read(1024 * 1024)
            if not buf:
                break
            file_rows += buf.count(b"\n")
            last_byte = buf[-1:]
    file_size = Path(path).stat().st_size
    if file_size > 0 and last_byte != b"\n":
        file_rows += 1
    return file_rows


def resolve_input_manifest(
    input_path: str | Path,
    *,
    require_json_array: bool = False,
) -> tuple[list[InputFileSpec], str, int]:
    """Resolve deterministic sorted file list, streaming SHA-256 manifest hash, and row count."""
    path = Path(input_path)
    if not path.exists():
        raise FileNotFoundError(f"Input path does not exist: {input_path}")

    allowed_exts = {".json"} if require_json_array else {".json", ".jsonl", ".ndjson"}
    files: list[InputFileSpec] = []
    if path.is_file():
        files.append(InputFileSpec(rel_name=path.name, abs_path=str(path)))
    elif path.is_dir():
        candidates = sorted(
            (p for p in path.iterdir() if p.is_file() and p.suffix.lower() in allowed_exts),
            key=lambda p: p.name,
        )
        if not candidates:
            ext_label = ".json" if require_json_array else ".json, .jsonl, or .ndjson"
            raise ValueError(f"No {ext_label} files found in directory: {input_path}")
        for p in candidates:
            files.append(InputFileSpec(rel_name=p.name, abs_path=str(p)))
    else:
        raise ValueError(f"Unsupported input path type: {input_path}")

    manifest_entries: list[dict[str, Any]] = []
    total_rows = 0

    for spec in files:
        sha = hashlib.sha256()
        with open(spec.abs_path, "rb") as fh:
            while True:
                buf = fh.read(1024 * 1024)
                if not buf:
                    break
                sha.update(buf)
        file_size = Path(spec.abs_path).stat().st_size
        total_rows += _count_file_rows(spec.abs_path, require_json_array=require_json_array)
        manifest_entries.append(
            {
                "filename": spec.rel_name,
                "size": file_size,
                "sha256": sha.hexdigest(),
            }
        )

    manifest_hash = hashlib.sha256(
        json.dumps(manifest_entries, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return files, manifest_hash, total_rows
