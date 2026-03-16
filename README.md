# Mnemonic — Event-Sourced Memory Plugin for Claude Code

A structured, auditable memory system for AI agents. Replaces Claude Code's built-in file-based memory with an event-sourced SQLite engine featuring relationship graphs, metadata layers, and autonomous persistence.

## Quick Start

```bash
# Install: just point Claude Code at the plugin directory
claude --plugin-dir /path/to/mnemonic-plugin

# Or initialize in your project (creates DB + updates CLAUDE.md)
# Then run /init-memory inside Claude Code
```

## What It Does

The agent autonomously persists important information from conversations — no "remember this" required:

- **User identity** → stored with `priority: core`
- **Behavioral feedback** ("don't add comments") → stored as `feedback`
- **Project decisions** → stored with rejected alternatives marked `polarity: negative`
- **Entity relationships** → linked via `part-of`, `depends-on`, `supersedes`

Every subsequent conversation gets the stored context injected automatically.

## Architecture

```
┌──────────────────────────────────────────────┐
│  Layer 3: Metadata                           │
│  priority · polarity · confidence            │
├──────────────────────────────────────────────┤
│  Layer 2: Relationship Graph                 │
│  link/unlink · BFS traversal · annotations   │
├──────────────────────────────────────────────┤
│  Layer 1: Event-Sourced Core                 │
│  immutable events · rebuildable snapshots    │
│  incremental effects · token-budgeted header │
└──────────────────────────────────────────────┘
```

- **Event sourcing**: All changes are immutable events. Snapshots are derived views, fully rebuildable.
- **Incremental effects**: LLM outputs diffs (`set`, `append`, `remove`, `delete`), never full state rewrites.
- **Relationship graph**: `link`/`unlink` effects create typed relationships between memories (`part-of`, `depends-on`, `supersedes`, etc.).
- **Metadata**: `priority` (core/normal/ephemeral), `polarity` (positive/negative), `confidence` (0-1).
- **Zero dependencies**: Pure Python + SQLite. No external services, no API keys.

## Memory Format

The agent outputs this block at the end of its response:

```xml
<memory_effects>
[{
  "memory_type": "user|feedback|project|reference",
  "memory_id": "kebab-case-id",
  "event_type": "Created|Updated|Archived",
  "effects": [
    {"op": "set", "path": "field", "value": "..."},
    {"op": "link", "path": "depends-on", "value": {"memory_type": "project", "memory_id": "parent"}}
  ],
  "summary": "One-line description for header injection",
  "priority": "core",
  "polarity": "positive",
  "confidence": 1.0
}]
</memory_effects>
```

The Stop hook automatically parses this and writes to `.claude/memory.db`.

## Commands

| Command | Description |
|---------|-------------|
| `/init-memory` | First-time setup: create DB, update CLAUDE.md |
| `/memory` | List all active memories |
| `/memory search <keyword>` | Search memories |
| `/memory history <type> <id>` | View event audit trail |
| `/memory stats` | Memory statistics |
| `/memory rebuild` | Disaster recovery from event log |

## Tests

```bash
python3 -m pytest tests/ -v
```

127 unit tests covering: core engine, hard real-world scenarios (contradictions, temporal staleness, cascade invalidation, identity evolution), relationship graph (5 domain scenarios), and metadata layers.

## Design Document

See [DESIGN.md](DESIGN.md) for the full architecture document, including:
- Problem analysis from 22 real-world user scenarios
- Layer-by-layer design rationale
- Bugs found and fixed during development
- Known limitations and future roadmap

## License

MIT
