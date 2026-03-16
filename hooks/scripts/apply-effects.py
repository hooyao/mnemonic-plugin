#!/usr/bin/env python3
"""Stop hook: parse <memory_effects> from assistant output and write to DB

Reads the conversation transcript → finds <memory_effects> blocks
in the last assistant message → applies effects to memory DB.
"""

import json
import os
import sys
from typing import Any

plugin_root = os.environ.get('CLAUDE_PLUGIN_ROOT', os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, plugin_root)

from domain_memory.engine import MemoryEngine
from domain_memory.parser import parse_memory_effects

project_dir = os.environ.get('CLAUDE_PROJECT_DIR', os.getcwd())
db_path = os.path.join(project_dir, '.claude', 'memory.db')


def _extract_text_from_message(message: Any) -> str:
    """Extract plain text from last_assistant_message (str or structured content)."""
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        # Content blocks: [{"type":"text","text":"..."}, ...]
        parts: list[str] = []
        for block in message:
            if isinstance(block, dict) and block.get('type') == 'text':
                parts.append(block.get('text', ''))
        return '\n'.join(parts)
    return str(message)


def main() -> None:
    # Read hook input from stdin
    try:
        hook_input = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, ValueError):
        print(json.dumps({"decision": "approve"}))
        return

    # Strategy: prefer last_assistant_message (decoded text, no JSONL escaping)
    # Fall back to reading transcript file for backward compatibility
    assistant_text = ''

    lam = hook_input.get('last_assistant_message')
    if lam:
        assistant_text = _extract_text_from_message(lam)

    if not assistant_text:
        # Fallback: read transcript file
        transcript_path = hook_input.get('transcript_path', '')
        if not transcript_path or not os.path.exists(transcript_path):
            print(json.dumps({"decision": "approve"}))
            return
        try:
            with open(transcript_path, 'r', encoding='utf-8') as f:
                assistant_text = f.read()
        except Exception:
            print(json.dumps({"decision": "approve"}))
            return

    # Parse memory effects
    effects_list = parse_memory_effects(assistant_text)
    if not effects_list:
        print(json.dumps({"decision": "approve"}))
        return

    # Ensure .claude directory exists
    os.makedirs(os.path.dirname(db_path), exist_ok=True)

    # Apply effects to DB
    try:
        engine = MemoryEngine(db_path=db_path)
        applied = 0
        for item in effects_list:
            try:
                if item.get('event_type') == 'Archived':
                    engine.archive_memory(
                        memory_type=item['memory_type'],
                        memory_id=item['memory_id'],
                        source=hook_input.get('session_id', 'unknown'),
                    )
                else:
                    engine.write_memory(
                        memory_type=item['memory_type'],
                        memory_id=item['memory_id'],
                        event_type=item['event_type'],
                        effects=item['effects'],
                        summary=item.get('summary'),
                        source=hook_input.get('session_id', 'unknown'),
                        priority=item.get('priority'),
                        polarity=item.get('polarity'),
                        confidence=item.get('confidence'),
                    )
                applied += 1
            except (ValueError, KeyError):
                continue  # Skip invalid entries
        engine.close()

        result: dict[str, str] = {"decision": "approve"}
        if applied > 0:
            result["systemMessage"] = f"Memory updated: {applied} item(s) written to memory.db"
        print(json.dumps(result))
    except Exception as e:
        print(json.dumps({
            "decision": "approve",
            "systemMessage": f"Memory write failed: {e}",
        }))


if __name__ == '__main__':
    main()
