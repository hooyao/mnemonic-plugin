# Domain Memory Engine — Design Document

A general-purpose, event-sourced memory system for AI agents. Built as a Claude Code plugin, but architecturally independent — the core engine is a standalone Python module with zero external dependencies beyond the standard library.

## Problem Statement

AI assistants forget everything between conversations. Existing solutions are either:

- **Naive key-value stores** that silently overwrite history, can't express relationships, and treat all facts as equally important
- **RAG-based systems** that retrieve chunks but can't reason about temporal evolution, causal chains, or negative knowledge
- **File-based memory** (Claude Code's built-in) that creates unstructured markdown files with no schema, no audit trail, and no protection against silent corruption

We need a memory system that handles what real users actually do: track evolving projects over months, remember rejected approaches, maintain entity relationships, and distinguish critical safety information from ephemeral preferences.

## Architecture

```
┌──────────────────────────────────────────────────────────────┐
│  Layer 3: Memory Metadata                                    │
│                                                              │
│  priority: core | normal | ephemeral                         │
│  polarity: positive | negative                               │
│  confidence: 0.0 - 1.0                                       │
├──────────────────────────────────────────────────────────────┤
│  Layer 2: Relationship Graph                                 │
│                                                              │
│  memory_links table: part-of / depends-on / supersedes / ... │
│  BFS traversal: get_linked_memories(depth=N)                 │
├──────────────────────────────────────────────────────────────┤
│  Layer 1: Event-Sourced Core                                 │
│                                                              │
│  memory_events  (append-only immutable log)                  │
│  memory_snapshots  (materialized views, rebuildable)         │
│  Incremental effects: set / append / remove / delete         │
│  Header injection with token budgeting                       │
└──────────────────────────────────────────────────────────────┘
```

### Why Event Sourcing?

Every alternative we considered fails on auditability:

| Approach | "When did belief X change?" | "What was rejected and why?" | Disaster recovery |
|----------|---------------------------|------------------------------|-------------------|
| Key-value store | Impossible | Not tracked | Total data loss |
| Document store | Manual versioning | Not tracked | Backup-dependent |
| **Event sourcing** | **Query event log** | **Preserved in events** | **Replay from log** |

The event log is the source of truth. Snapshots are derived views that can be fully reconstructed from events via `rebuild_snapshots()`.

## Database Schema

Three tables in SQLite (WAL mode, ~0ms read latency):

```sql
-- Immutable event log
CREATE TABLE memory_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_type  TEXT NOT NULL,     -- user | feedback | project | reference
    memory_id    TEXT NOT NULL,     -- kebab-case identifier
    event_type   TEXT NOT NULL,     -- Created | Updated | Archived
    effects      TEXT,              -- JSON array of operations
    payload      TEXT DEFAULT '{}', -- reserved for future use
    created_at   TEXT NOT NULL,
    source       TEXT               -- session ID or conversation identifier
);

-- Materialized snapshot (rebuildable from events)
CREATE TABLE memory_snapshots (
    memory_type    TEXT NOT NULL,
    memory_id      TEXT NOT NULL,
    summary        TEXT,            -- LLM-generated one-liner for header injection
    snapshot_data  TEXT DEFAULT '{}',-- JSON: current state after applying all effects
    last_event_id  INTEGER,
    updated_at     TEXT NOT NULL,
    archived       INTEGER DEFAULT 0,
    priority       TEXT DEFAULT 'normal',    -- Layer 3
    polarity       TEXT DEFAULT 'positive',  -- Layer 3
    confidence     REAL DEFAULT 1.0,         -- Layer 3
    PRIMARY KEY (memory_type, memory_id)
);

-- Relationship graph (Layer 2)
CREATE TABLE memory_links (
    source_type  TEXT NOT NULL,
    source_id    TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    target_id    TEXT NOT NULL,
    relation     TEXT NOT NULL,     -- part-of, depends-on, supersedes, etc.
    metadata     TEXT DEFAULT '{}', -- JSON extension point
    created_at   TEXT NOT NULL,
    PRIMARY KEY (source_type, source_id, target_type, target_id, relation)
);
```

## Effects System

The core abstraction: instead of the LLM writing full state, it outputs **diffs** (effects). This prevents accidental data loss from incomplete rewrites.

### Operations

| Op | Purpose | Example |
|----|---------|---------|
| `set` | Set or replace a field | `{"op": "set", "path": "role", "value": "engineer"}` |
| `append` | Add item to list | `{"op": "append", "path": "skills", "value": "Rust"}` |
| `remove` | Remove item from list | `{"op": "remove", "path": "skills", "value": "Java"}` |
| `delete` | Remove entire field | `{"op": "delete", "path": "old_field"}` |
| `link` | Create relationship | `{"op": "link", "path": "part-of", "value": {"memory_type": "project", "memory_id": "bicycle"}}` |
| `unlink` | Remove relationship | `{"op": "unlink", "path": "part-of", "value": {"memory_type": "project", "memory_id": "bicycle"}}` |

### LLM Output Format

```xml
<memory_effects>
[{
  "memory_type": "project",
  "memory_id": "settlement-migration",
  "event_type": "Created",
  "effects": [
    {"op": "set", "path": "framework", "value": "Dubbo"},
    {"op": "link", "path": "supersedes", "value": {"memory_type": "project", "memory_id": "grpc-rejected"}}
  ],
  "summary": "Settlement engine migration: chose Dubbo over gRPC",
  "priority": "normal",
  "polarity": "positive",
  "confidence": 1.0
}]
</memory_effects>
```

The parser (`parser.py`) extracts this block from arbitrary LLM output using regex, validates required fields, and silently skips malformed entries.

## Layer 2: Relationship Graph

Memories are not isolated facts — they form a graph. A bicycle project has parts; a tech decision supersedes a rejected alternative; a course topic depends on prerequisites.

### Supported Patterns

| Relation | Direction | Use Case |
|----------|-----------|----------|
| `part-of` | child → parent | Wheel is part-of bicycle-build |
| `depends-on` | dependent → prerequisite | Algebra depends-on factoring |
| `supersedes` | new → old | MusicXML supersedes SVG-approach |
| `relates-to` | bidirectional | Bug-report relates-to feature-spec |
| `sequence-next` | current → previous | Contract sequence-next meeting |

Relations are open vocabulary — the LLM can create any relation string. The engine doesn't enforce a fixed set.

### Graph Traversal

`get_linked_memories(type, id, depth=N)` performs BFS traversal:
- `depth=1`: direct neighbors only
- `depth=2`: neighbors of neighbors
- Bidirectional: follows both outgoing and incoming links
- Returns deduplicated, non-archived snapshots

### Header Annotations

Links appear in the injected header as compact annotations:

```
[project] Bicycle build [part-of→wheels; part-of→groupset; part-of→brakes]
[project] REJECTED: gRPC approach [superseded-by→settlement-migration]
```

### Lifecycle

When a memory is archived, all its links (both directions) are automatically cleaned up, preventing dangling references in the header.

## Layer 3: Memory Metadata

Not all memories are equal. Some are life-critical identity facts; others are temporary overrides. Some represent approved decisions; others are rejected approaches that should never be re-suggested.

### Priority

| Value | Meaning | Header Behavior |
|-------|---------|-----------------|
| `core` | Safety info, identity, immutable rules | Sorted first, tagged `[CORE]`, never truncated |
| `normal` | Standard memory (default) | Standard ordering by recency |
| `ephemeral` | Temporary overrides, session-specific | Sorted last, first to be truncated |

### Polarity

| Value | Meaning | Header Behavior |
|-------|---------|-----------------|
| `positive` | Approved decision, preference (default) | No annotation |
| `negative` | Rejected approach, prohibition | Tagged `[REJECTED]` |

Negative polarity solves the "Cursor re-suggests SVG" problem: by explicitly marking rejected approaches, the LLM sees `[REJECTED]: SVG approach (no semantic capability)` in its context and avoids re-suggesting it.

### Confidence

| Value | Meaning | Header Behavior |
|-------|---------|-----------------|
| `1.0` | User explicitly stated | No annotation |
| `0.5 - 0.99` | Reasonably certain | No annotation |
| `< 0.5` | AI inferred, not confirmed | Tagged `[LOW-CONF]` |

Prevents the echo chamber problem: AI inferences are clearly distinguished from user-stated facts, allowing the LLM to treat them with appropriate skepticism.

## Hook Integration (Claude Code Plugin)

Two hooks connect the engine to the conversation lifecycle. The plugin is **fully self-contained** — no CLAUDE.md edits required. Any project that loads the plugin with `--plugin-dir` gets autonomous memory behavior automatically.

### UserPromptSubmit → inject-header.py

Fires on every user message. Injects a single `systemMessage` containing:
1. **Compact instruction block** (~200 tokens) — format spec, autonomous storage rules, diff-only policy, link/metadata syntax. This replaces any need for CLAUDE.md documentation.
2. **Active Memory header** — summaries of all non-archived memories, with Layer 2/3 annotations
3. **Existing ID registry** — `Existing IDs: user:profile, project:bicycle-build, ...` for dedup

The instruction is embedded in the hook script itself (`INSTRUCTION` constant), not read from external files. This ensures the plugin works as a drop-in for any project.

### Stop → apply-effects.py

Fires when Claude finishes responding. Extracts `<memory_effects>` blocks from `last_assistant_message` (not from JSONL transcript — we discovered JSONL double-escapes quotes, breaking JSON parsing inside the block).

Routes `Archived` events to `archive_memory()` (which sets `archived=1` and cleans up links) and all others to `write_memory()`.

### Host Project Integration

The host project's CLAUDE.md only needs:
```
Memory is handled by the domain-memory plugin. Do not use built-in file memory.
```

All format specifications, autonomous storage rules, and memory injection are handled by the plugin's hooks and skills.

## Autonomous Storage

The agent should persist information **without being asked**. The CLAUDE.md and SKILL.md define detection rules:

| Signal | Action |
|--------|--------|
| User reveals personal info | Store as `user` type |
| User gives behavioral feedback | Store as `feedback`, polarity=negative if prohibition |
| Discussion produces a decision | Store decision + rejected alternative (negative polarity) |
| External resource mentioned | Store as `reference` |
| Safety/health critical info | priority=core |
| AI infers something unconfirmed | confidence < 0.5 |
| New info belongs to existing project | link: part-of |
| New approach replaces old | link: supersedes |

The header includes `Existing IDs` so the agent can update existing memories rather than creating duplicates.

## Bugs Found and Fixed During Development

| Bug | Root Cause | Fix |
|-----|-----------|-----|
| Stop hook failed to parse `<memory_effects>` from JSONL transcript | JSONL double-escapes quotes (`\"` → `\\\"`) | Use `last_assistant_message` from hook input instead of reading transcript file |
| `archive_memory()` didn't set `archived=1` when called via Stop hook | Stop hook called `write_memory()` for all events including Archived | Route Archived events to `archive_memory()` |
| `rebuild_snapshots()` didn't reset `archived=0` after revive | Non-archive events after archive didn't clear the flag | Reset `archived=0` on any non-Archive event following an Archive |
| Claude put `priority`/`polarity` inside effects data instead of top-level | CLAUDE.md format example didn't show metadata fields | Updated format documentation with explicit top-level field examples |
| Claude used built-in file memory instead of plugin | CLAUDE.md didn't prohibit built-in system; old MEMORY.md files still existed | Added explicit prohibition, deleted old files, emptied MEMORY.md |
| `"systemMessage": null` in hook output failed JSON schema validation | `null` is not a valid string in Claude Code's hook schema | Omit field entirely when no message |

## Known Limitations

1. **Headless `-p` mode**: `UserPromptSubmit` hooks do not fire. Memory injection requires manual prompt construction. `Stop` hooks do fire.
2. **LLM compliance**: Claude outputs `<memory_effects>` blocks approximately 85% of the time without explicit prompting. The remaining 15% is a fundamental LLM reliability issue.
3. **Memory ID consistency**: Claude sometimes creates new IDs instead of reusing existing ones. The `Existing IDs` header mitigates but doesn't fully solve this.
4. **Rebuild limitations**: `rebuild_snapshots()` restores data and links but resets `summary`, `priority`, `polarity`, and `confidence` to defaults (these are LLM-generated metadata not encoded in effects).
5. **No semantic search**: Current search is `LIKE '%keyword%'`. No embedding-based retrieval. Analysis shows this becomes a bottleneck at ~80+ active memories.

## Test Coverage

| Suite | Tests | What it covers |
|-------|-------|----------------|
| `test_memory_engine.py` | 68 | Core engine: effects, events, snapshots, header, rebuild, parser, edge cases, performance |
| `test_memory_hard_scenarios.py` | 25 | 11 real-world categories: contradictions, implicit feedback, temporal staleness, granularity conflicts, cascade invalidation, multi-entity relationships, retrieval noise, identity evolution, cross-session threading, disaster recovery, LLM output robustness |
| `test_memory_links.py` | 15 | Layer 2: bicycle parts, novel characters, sales pipeline, coding decisions, education DAG, rebuild with links, LLM integration |
| `test_memory_metadata.py` | 19 | Layer 3: priority ordering, polarity marking, confidence tagging, combined metadata, rebuild defaults |
| `test_e2e_headless.py` | 7 scenarios | Full headless Claude sessions: write, recall, contradiction, feedback, multi-fact, forget, audit trail |
| `test_e2e_layers.py` | 6 scenarios | Layer 2+3 with real Claude: bicycle links, supersedes+negative, core priority, education DAG, archive cleanup |
| **Total** | **145 tests** | **All passing, 0.5s** |

## Future: Layer 4 (Semantic Retrieval)

Analysis of 22 real-world scenarios across 9 domains showed that embedding-based retrieval solves 23% of failure cases (vs. 55% for relationship graph, 36% for metadata). The breakpoint where embeddings become essential is ~80 active memories, where recency-based header truncation starts losing 34% of information.

Planned approach: add `context_hint` parameter to `generate_header()` that scores memories by relevance to the current conversation, using progressively more sophisticated methods:

1. **Now**: `LIKE` keyword search (sufficient for < 80 memories)
2. **Phase 2**: BM25-style scoring (no external dependencies)
3. **Phase 3**: Local embedding model (sentence-transformers)
4. **Phase 4**: Full vector store (only when truly needed)

## Research: Real-World Scenarios That Informed the Design

22 scenarios collected from ChatGPT/Claude user complaints, academic benchmarks (LongMemEval, MemoryBench), and product analyses (Mem0, Zep, MemGPT):

| Category | Example | Layer That Solves It |
|----------|---------|---------------------|
| Therapy memory wipe | 8 months of progress lost to backend update | L3: priority=core |
| Cursor re-suggests rejected SVG | Same approach proposed after explicit rejection | L3: polarity=negative + L2: supersedes |
| Dead character reappears in novel | No entity state tracking | L2: relationships + L1: event history |
| Customer repeats problem every session | No cross-session entity linking | L1: persistent snapshots + header injection |
| AI gives contradictory financial advice | No persistent constraint tracking | L1: effects preserve all fields + L3: priority=core |
| Student prerequisites lost | No dependency DAG | L2: depends-on links |
| Echo chamber from unverified inferences | AI treats inference same as stated fact | L3: confidence < 0.5 |
| Sales pipeline stage lost | No temporal state chain | L2: sequence-next links + L1: event history |

## File Structure

```
domain-memory-plugin/
  .claude-plugin/
    plugin.json              # Plugin metadata
  domain_memory/
    __init__.py
    engine.py                # Core engine (672 lines)
    parser.py                # LLM output parser (58 lines)
  hooks/
    hooks.json               # Hook registration
    scripts/
      inject-header.py       # UserPromptSubmit: context injection
      apply-effects.py       # Stop: memory persistence
  skills/
    memory-system/
      SKILL.md               # Autonomous storage rules
  commands/
    memory.md                # /memory slash command
```
