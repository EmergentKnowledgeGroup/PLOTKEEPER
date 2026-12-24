"""Parse explicit Markdown task files; never infer a project or follow links in text."""
from __future__ import annotations

import re
from pathlib import Path

_CHECKBOX = re.compile(r'^\s*[-*+]\s*\[([ xX])\]\s*(.+?)\s*$')
_NUMBER = re.compile(r'^\s*(?:Task\s+)?(\d+)[.):]\s+(.+?)\s*$', re.I)
_FENCE = re.compile(r'^\s*(`{3,}|~{3,})')


def parse(text: str, file: Path, offset: int = 0) -> list[dict]:
    stream = file.stem.replace('_', ' ').title()
    fence = None
    tasks = []
    for line in text.splitlines():
        if fence:
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = None
            continue
        marker = _FENCE.match(line)
        if marker:
            fence = marker[1]
            continue
        box = _CHECKBOX.match(line)
        item = box or _NUMBER.match(line)
        if not item or not item[2].strip():
            continue
        tasks.append(dict(task_id=f'T{offset + len(tasks) + 1:03d}', title=item[2].strip(),
                          status='completed' if box and box[1].strip() else 'pending',
                          owner='unassigned', workstream=stream, source=str(file)))
    return tasks
