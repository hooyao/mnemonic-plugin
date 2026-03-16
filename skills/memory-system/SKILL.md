---
name: memory-system
description: Autonomous memory management for persistent agent memory. Triggers when the user shares ANY information worth persisting (personal info, preferences, decisions, feedback) OR when recalling past context. This skill should fire proactively — the user should NOT need to say "remember this" for the agent to persist important information.
version: 0.2.0
---

# Event-Sourced Memory System

Persistent memory stored in SQLite (`.claude/memory.db`) using event sourcing.

## Core Principle: Be Proactive

**Do NOT wait for the user to say "remember this".** Autonomously detect and persist:

| Signal in conversation | Action | Type |
|------------------------|--------|------|
| User reveals identity/role/background | Store | `user` |
| User states a preference or pet peeve | Store | `feedback` |
| User gives behavioral correction | Store with `polarity: negative` | `feedback` |
| Discussion produces a decision | Store decision + rejected alternatives | `project` |
| User mentions external resources | Store | `reference` |
| Safety/health information | Store with `priority: core` | `user` |
| Topic belongs to an existing project | Create `link: part-of` to parent | any |
| New approach replaces old one | Create `link: supersedes` | `project` |
| User says "forget" / "never mind" | Archive (event_type: Archived) | any |

## Memory Format

Output at end of response:

```
<memory_effects>
[{
  "memory_type": "user|feedback|project|reference",
  "memory_id": "kebab-case-id",
  "event_type": "Created|Updated|Archived",
  "effects": [
    {"op": "set", "path": "field", "value": "..."},
    {"op": "append", "path": "list_field", "value": "item"},
    {"op": "remove", "path": "list_field", "value": "item"},
    {"op": "delete", "path": "old_field"},
    {"op": "link", "path": "relation", "value": {"memory_type": "...", "memory_id": "..."}},
    {"op": "unlink", "path": "relation", "value": {"memory_type": "...", "memory_id": "..."}}
  ],
  "summary": "Concise one-liner for header injection",
  "priority": "core|normal|ephemeral",
  "polarity": "positive|negative",
  "confidence": 0.0-1.0
}]
</memory_effects>
```

## Memory ID Rules

The injected header includes **Existing IDs**. When updating known information:
- **MUST reuse the existing memory_id** (event_type: Updated)
- **NEVER create a duplicate** with a different ID for the same topic
- Only use `Created` for genuinely new topics

## Effects Operations

| Op | Purpose | Example |
|----|---------|---------|
| `set` | Set/replace a value | `{"op": "set", "path": "role", "value": "engineer"}` |
| `append` | Add to a list | `{"op": "append", "path": "skills", "value": "Rust"}` |
| `remove` | Remove from list | `{"op": "remove", "path": "skills", "value": "Java"}` |
| `delete` | Remove entire field | `{"op": "delete", "path": "old_field"}` |
| `link` | Create relationship | `{"op": "link", "path": "part-of", "value": {"memory_type": "project", "memory_id": "parent"}}` |
| `unlink` | Remove relationship | `{"op": "unlink", "path": "part-of", "value": {"memory_type": "project", "memory_id": "parent"}}` |

**Output diffs only** — use `append`/`remove` for lists, never overwrite with `set` unless replacing entirely.

## Relationships (link/unlink)

| Relation | Meaning | Example |
|----------|---------|---------|
| `part-of` | Component belongs to parent | wheel → bicycle-build |
| `depends-on` | Requires another memory | algebra → factoring |
| `supersedes` | Replaces a previous approach | MusicXML → SVG (rejected) |
| `relates-to` | Loosely associated | bug-report → feature-spec |
| `sequence-next` | Temporal ordering | prospect → meeting → contract |

## Metadata (Top-Level Fields)

These are **top-level fields** on the memory item, NOT inside effects:

| Field | Values | When to use |
|-------|--------|-------------|
| `priority` | `core` / `normal` / `ephemeral` | `core` = safety info, identity, immutable rules. `ephemeral` = temporary overrides |
| `polarity` | `positive` / `negative` | `negative` = rejected approach, prohibition, "don't do X" |
| `confidence` | `0.0` - `1.0` | `1.0` = user explicitly stated. `< 0.5` = AI inferred from behavior |

## What NOT to Store

- Ephemeral: current file being edited, temp debug state
- Derivable: info already in codebase or git history
- Redundant: info already in CLAUDE.md

## Querying

- `/memory list` — all active memories
- `/memory search <keyword>` — keyword search
- `/memory history <type> <id>` — event audit trail
- `/memory links <type> <id>` — relationship graph
- `/memory stats` — counts and metrics
- `/memory rebuild` — disaster recovery from event log
