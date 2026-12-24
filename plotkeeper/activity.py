"""Read-only advisory liveness. Never used to authorize review or enrollment."""
from __future__ import annotations

import json
from typing import BinaryIO, Iterator


# Keep the existing scanner's event vocabulary. Only the newest decisive
# record matters. A token count or assistant output cannot reopen a turn.
_WAKE = tuple(
    key + sep + value
    for key, value in ((b'"role"', b'"user"'), (b'"type"', b'"reasoning"'),
                       (b'"type"', b'"function_call"'), (b'"type"', b'"custom_tool_call"'))
    for sep in (b':', b': ')
)


def reverse_records(handle: BinaryIO, size: int, block: int = 65536) -> Iterator[bytes]:
    """Walk an exact byte snapshot from EOF. Join a split record only once."""
    parts = []
    while size:
        count = min(block, size)
        size -= count
        handle.seek(size)
        chunk = handle.read(count)
        if len(chunk) != count:
            raise OSError('transcript changed during read')
        end = count
        while (newline := chunk.rfind(b'\n', 0, end)) != -1:
            piece = chunk[newline + 1:end]
            if parts:
                parts.append(piece)
                piece = b''.join(reversed(parts))
                parts.clear()
            if piece.strip():
                yield piece
            end = newline
        if end:
            parts.append(chunk[:end])
    first = b''.join(reversed(parts))
    if first.strip():
        yield first


def active_at_end(handle: BinaryIO, size: int, terminal: set[str]) -> bool:
    saw_record = False
    for raw in reverse_records(handle, size):
        saw_record = True
        if b'"type":"event_msg"' not in raw and b'"type": "event_msg"' not in raw:
            if any(marker in raw for marker in _WAKE):
                return True
            continue
        try:
            obj = json.loads(raw.decode('utf-8', 'ignore'))
        except ValueError:
            # Preserve historical handling of an unfinished event record.
            return True
        if not isinstance(obj, dict):
            continue
        payload = obj.get('payload')
        event = (payload.get('type') if isinstance(payload, dict) else None) or obj.get('payload_type')
        if event != 'token_count':
            return isinstance(event, str) and event not in terminal or event is None
    return saw_record
