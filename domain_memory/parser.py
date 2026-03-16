"""LLM Output Parser — Extract memory effects from assistant responses.

Expected format in LLM output:
<memory_effects>
[
  {"memory_type": "user", "memory_id": "profile", "event_type": "Updated",
   "effects": [{"op": "set", "path": "role", "value": "engineer"}],
   "summary": "Backend engineer"}
]
</memory_effects>
"""

from __future__ import annotations

import json
import re
from typing import Any

# Match <memory_effects>...</memory_effects> blocks
EFFECTS_PATTERN = re.compile(
    r'<memory_effects>\s*(.*?)\s*</memory_effects>',
    re.DOTALL
)

REQUIRED_FIELDS: set[str] = {'memory_type', 'memory_id', 'event_type', 'effects'}


def parse_memory_effects(llm_output: str) -> list[dict[str, Any]]:
    """Extract memory effects from LLM output.

    Returns:
        list of valid memory effect dicts; invalid entries silently skipped
    """
    match = EFFECTS_PATTERN.search(llm_output)
    if not match:
        return []

    raw = match.group(1)
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return []

    if not isinstance(parsed, list):
        return []

    results: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        if not REQUIRED_FIELDS.issubset(item.keys()):
            continue
        if not isinstance(item['effects'], list):
            continue
        results.append(item)

    return results
