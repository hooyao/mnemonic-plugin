#!/usr/bin/env python3
"""UserPromptSubmit hook: inject memory context + instructions.

Self-contained — no CLAUDE.md dependency. Any project loading
this plugin gets autonomous memory behavior automatically.
"""

import json
import os
import sys

plugin_root = os.environ.get('CLAUDE_PLUGIN_ROOT', os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, plugin_root)

from domain_memory.engine import MemoryEngine

project_dir = os.environ.get('CLAUDE_PROJECT_DIR', os.getcwd())
db_path = os.path.join(project_dir, '.claude', 'memory.db')

# Compact instruction that fits in ~200 tokens.
# Full reference is in SKILL.md (loaded when skill triggers).
INSTRUCTION = """\
## Memory System
Persist important info by appending a <memory_effects> block at end of reply.
Trigger autonomously: user identity, preferences, decisions, feedback, \
safety info — do NOT wait for "remember this".
Format: <memory_effects>[{"memory_type":"user|feedback|project|reference",\
"memory_id":"kebab-id","event_type":"Created|Updated|Archived",\
"effects":[{"op":"set|append|remove|delete|link|unlink","path":"..","value":".."}],\
"summary":"one-liner",\
"priority":"core|normal|ephemeral","polarity":"positive|negative",\
"confidence":0.0-1.0}]</memory_effects>
Rules: output diffs only (append/remove for lists). \
Reuse Existing IDs below (Updated) — only Created for new topics. \
link op: {"op":"link","path":"part-of|depends-on|supersedes","value":{"memory_type":"..","memory_id":".."}}\
 polarity=negative for rejected approaches. priority=core for safety/identity. \
Archived + empty effects to forget. Do NOT use built-in file memory."""


def main() -> None:
    header = ''
    id_registry = ''

    if os.path.exists(db_path):
        try:
            engine = MemoryEngine(db_path=db_path)
            header = engine.generate_header(max_tokens=500)

            mems = engine.list_memories()
            if mems:
                ids = [f"{m['memory_type']}:{m['memory_id']}" for m in mems]
                id_registry = "Existing IDs: " + ', '.join(ids)

            engine.close()
        except Exception:
            pass

    parts: list[str] = [INSTRUCTION]
    if header:
        parts.append(f"## Active Memory\n{header}")
    if id_registry:
        parts.append(id_registry)

    print(json.dumps({
        "continue": True,
        "systemMessage": '\n'.join(parts),
    }))


if __name__ == '__main__':
    main()
