"""Memory Engine — Event-sourced memory for LLM agents

Core API:
  write_memory()       — Write memory event + update snapshot
  archive_memory()     — Soft-delete (archive)
  get_memory()         — Query single memory
  list_memories()      — List active memories
  search_memories()    — Keyword search
  get_history()        — Event sourcing audit trail
  generate_header()    — Generate compact context injection header
  rebuild_snapshots()  — Rebuild all snapshots from event log

Link API (Layer 2):
  add_link()           — Create relationship between memories
  remove_link()        — Remove relationship
  get_links_from()     — Forward query (outgoing links)
  get_links_to()       — Reverse query (incoming links)
  get_linked_memories()— Get related memories (BFS graph traversal)
"""

from __future__ import annotations

import copy
import json
import sqlite3
from datetime import datetime, timezone
from typing import Any


# ── Schema ──

MEMORY_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS memory_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_type  TEXT NOT NULL,
    memory_id    TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    effects      TEXT,
    payload      TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    source       TEXT
);
CREATE INDEX IF NOT EXISTS idx_mevt_entity
    ON memory_events(memory_type, memory_id);

CREATE TABLE IF NOT EXISTS memory_snapshots (
    memory_type    TEXT NOT NULL,
    memory_id      TEXT NOT NULL,
    summary        TEXT,
    snapshot_data  TEXT NOT NULL DEFAULT '{}',
    last_event_id  INTEGER,
    updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
    archived       INTEGER DEFAULT 0,
    PRIMARY KEY (memory_type, memory_id),
    FOREIGN KEY (last_event_id) REFERENCES memory_events(id)
);

CREATE TABLE IF NOT EXISTS memory_links (
    source_type  TEXT NOT NULL,
    source_id    TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    target_id    TEXT NOT NULL,
    relation     TEXT NOT NULL,
    metadata     TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (source_type, source_id, target_type, target_id, relation)
);
CREATE INDEX IF NOT EXISTS idx_mlinks_target
    ON memory_links(target_type, target_id);
"""

VALID_MEMORY_TYPES: set[str] = {'user', 'feedback', 'project', 'reference'}
VALID_OPS: set[str] = {'set', 'append', 'remove', 'delete', 'link', 'unlink'}
VALID_PRIORITIES: set[str] = {'core', 'normal', 'ephemeral'}
VALID_POLARITIES: set[str] = {'positive', 'negative'}

# Layer 3 migration: add metadata columns to existing DBs
_LAYER3_MIGRATIONS: list[str] = [
    "ALTER TABLE memory_snapshots ADD COLUMN priority TEXT NOT NULL DEFAULT 'normal'",
    "ALTER TABLE memory_snapshots ADD COLUMN polarity TEXT NOT NULL DEFAULT 'positive'",
    "ALTER TABLE memory_snapshots ADD COLUMN confidence REAL NOT NULL DEFAULT 1.0",
]


# ── Effects ──

def validate_effects(effects: list[dict[str, Any]]) -> None:
    """Validate effects list format."""
    if not isinstance(effects, list):
        raise ValueError(f"effects must be a list, got: {type(effects).__name__}")

    for i, eff in enumerate(effects):
        if not isinstance(eff, dict):
            raise ValueError(f"effects[{i}] must be a dict, got: {type(eff).__name__}")

        op = eff.get('op')
        if op not in VALID_OPS:
            raise ValueError(
                f"effects[{i}]: invalid op '{op}', valid: {sorted(VALID_OPS)}"
            )

        path = eff.get('path')
        if not isinstance(path, str) or not path:
            raise ValueError(f"effects[{i}]: path must be a non-empty string")

        if op in ('link', 'unlink'):
            val = eff.get('value')
            if not isinstance(val, dict) or 'memory_type' not in val or 'memory_id' not in val:
                raise ValueError(
                    f"effects[{i}]: op '{op}' value must be a dict "
                    f"with memory_type and memory_id"
                )
        elif op != 'delete' and 'value' not in eff:
            raise ValueError(f"effects[{i}]: op '{op}' requires a value field")


def apply_effects(old_snapshot: dict[str, Any] | None,
                  effects: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply effects to old snapshot, return new snapshot."""
    snap: dict[str, Any] = copy.deepcopy(old_snapshot) if old_snapshot else {}

    for eff in effects:
        op = eff['op']
        path = eff['path']
        value = eff.get('value')

        if op == 'set':
            snap[path] = value
        elif op == 'append':
            if path not in snap:
                snap[path] = []
            if not isinstance(snap[path], list):
                raise ValueError(
                    f"append target '{path}' is not a list, "
                    f"current type: {type(snap[path]).__name__}"
                )
            snap[path].append(value)
        elif op == 'remove':
            if path in snap and isinstance(snap[path], list):
                try:
                    snap[path].remove(value)
                except ValueError:
                    pass
        elif op == 'delete':
            snap.pop(path, None)
        elif op in ('link', 'unlink'):
            pass  # link ops don't affect snapshot data; handled by engine

    return snap


# ── Engine ──

class MemoryEngine:
    """Event-sourced memory engine for LLM agents"""

    def __init__(self, db_path: str | None = None) -> None:
        path = db_path or ':memory:'
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(MEMORY_SCHEMA_SQL)
        self._run_migrations()

    def _run_migrations(self) -> None:
        """Backward-compatible migration: add new columns to existing DBs."""
        for sql in _LAYER3_MIGRATIONS:
            try:
                self.conn.execute(sql)
            except sqlite3.OperationalError:
                pass  # column already exists
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ── Write ──

    def write_memory(self, memory_type: str, memory_id: str,
                     event_type: str,
                     effects: list[dict[str, Any]],
                     summary: str | None = None,
                     source: str | None = None,
                     priority: str | None = None,
                     polarity: str | None = None,
                     confidence: float | None = None) -> int:
        """Write a memory event and update its snapshot.

        Layer 3 metadata (optional, preserves old value if not provided):
          priority:   'core' | 'normal' | 'ephemeral'
          polarity:   'positive' | 'negative'
          confidence: 0.0 ~ 1.0

        Returns:
            event_id
        """
        validate_effects(effects)

        old_snap = self._get_raw_snapshot(memory_type, memory_id)
        old_data: dict[str, Any] = (
            json.loads(old_snap['snapshot_data'])
            if old_snap and old_snap['snapshot_data']
            else {}
        )

        new_data = apply_effects(old_data, effects)

        effects_json = json.dumps(effects, ensure_ascii=False)
        now = datetime.now(timezone.utc).isoformat()
        cur = self.conn.execute("""
            INSERT INTO memory_events
                (memory_type, memory_id, event_type, effects, payload, created_at, source)
            VALUES (?, ?, ?, ?, '{}', ?, ?)
        """, (memory_type, memory_id, event_type, effects_json, now, source))
        event_id: int = cur.lastrowid  # type: ignore[assignment]

        # Resolve metadata: new value > old value > default
        p_priority = priority or (old_snap['priority'] if old_snap else 'normal')
        p_polarity = polarity or (old_snap['polarity'] if old_snap else 'positive')
        p_confidence = confidence if confidence is not None else (
            old_snap['confidence'] if old_snap else 1.0)

        summary_to_write = summary or (old_snap['summary'] if old_snap else None)
        data_json = json.dumps(new_data, ensure_ascii=False)
        self.conn.execute("""
            INSERT INTO memory_snapshots
                (memory_type, memory_id, summary, snapshot_data,
                 last_event_id, updated_at, archived,
                 priority, polarity, confidence)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
            ON CONFLICT(memory_type, memory_id) DO UPDATE SET
                summary=excluded.summary,
                snapshot_data=excluded.snapshot_data,
                last_event_id=excluded.last_event_id,
                updated_at=excluded.updated_at,
                archived=0,
                priority=excluded.priority,
                polarity=excluded.polarity,
                confidence=excluded.confidence
        """, (memory_type, memory_id, summary_to_write, data_json, event_id, now,
              p_priority, p_polarity, p_confidence))

        # Process link/unlink effects
        self._apply_link_effects(memory_type, memory_id, effects)

        self.conn.commit()
        return event_id

    def _apply_link_effects(self, memory_type: str, memory_id: str,
                            effects: list[dict[str, Any]]) -> None:
        """Extract and execute link/unlink ops from effects (no commit)."""
        now = datetime.now(timezone.utc).isoformat()
        for eff in effects:
            op = eff['op']
            if op == 'link':
                relation = eff['path']
                val = eff['value']
                meta = val.get('metadata', {})
                meta_json = json.dumps(meta, ensure_ascii=False)
                self.conn.execute("""
                    INSERT OR IGNORE INTO memory_links
                        (source_type, source_id, target_type, target_id,
                         relation, metadata, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (memory_type, memory_id,
                      val['memory_type'], val['memory_id'],
                      relation, meta_json, now))
            elif op == 'unlink':
                relation = eff['path']
                val = eff['value']
                self.conn.execute("""
                    DELETE FROM memory_links
                    WHERE source_type=? AND source_id=?
                      AND target_type=? AND target_id=?
                      AND relation=?
                """, (memory_type, memory_id,
                      val['memory_type'], val['memory_id'],
                      relation))

    def archive_memory(self, memory_type: str, memory_id: str,
                       source: str | None = None) -> None:
        """Archive a memory (soft-delete) and clean up its links."""
        now = datetime.now(timezone.utc).isoformat()

        self.conn.execute("""
            INSERT INTO memory_events
                (memory_type, memory_id, event_type, effects, payload, created_at, source)
            VALUES (?, ?, 'Archived', NULL, '{}', ?, ?)
        """, (memory_type, memory_id, now, source))

        self.conn.execute("""
            UPDATE memory_snapshots
            SET archived=1, updated_at=?
            WHERE memory_type=? AND memory_id=?
        """, (now, memory_type, memory_id))

        self.conn.execute("""
            DELETE FROM memory_links
            WHERE (source_type=? AND source_id=?)
               OR (target_type=? AND target_id=?)
        """, (memory_type, memory_id, memory_type, memory_id))

        self.conn.commit()

    # ── Read ──

    def get_memory(self, memory_type: str,
                   memory_id: str) -> dict[str, Any] | None:
        """Query a single memory, returning structured dict with Layer 3 metadata."""
        row = self._get_raw_snapshot(memory_type, memory_id)
        if not row:
            return None
        return {
            'memory_type': row['memory_type'],
            'memory_id': row['memory_id'],
            'summary': row['summary'],
            'data': json.loads(row['snapshot_data']) if row['snapshot_data'] else {},
            'last_event_id': row['last_event_id'],
            'updated_at': row['updated_at'],
            'archived': bool(row['archived']),
            'priority': row['priority'],
            'polarity': row['polarity'],
            'confidence': row['confidence'],
        }

    def list_memories(self, memory_type: str | None = None) -> list[dict[str, Any]]:
        """List active (non-archived) memories."""
        if memory_type:
            rows = self.conn.execute("""
                SELECT * FROM memory_snapshots
                WHERE memory_type=? AND archived=0
                ORDER BY updated_at DESC
            """, (memory_type,)).fetchall()
        else:
            rows = self.conn.execute("""
                SELECT * FROM memory_snapshots
                WHERE archived=0
                ORDER BY updated_at DESC
            """).fetchall()

        return [{
            'memory_type': r['memory_type'],
            'memory_id': r['memory_id'],
            'summary': r['summary'],
            'data': json.loads(r['snapshot_data']) if r['snapshot_data'] else {},
            'updated_at': r['updated_at'],
        } for r in rows]

    def search_memories(self, keyword: str) -> list[dict[str, Any]]:
        """Keyword search across summary and snapshot_data (case-insensitive)."""
        pattern = f'%{keyword}%'
        rows = self.conn.execute("""
            SELECT * FROM memory_snapshots
            WHERE archived=0
              AND (summary LIKE ? COLLATE NOCASE
                   OR snapshot_data LIKE ? COLLATE NOCASE)
            ORDER BY updated_at DESC
        """, (pattern, pattern)).fetchall()

        return [{
            'memory_type': r['memory_type'],
            'memory_id': r['memory_id'],
            'summary': r['summary'],
            'data': json.loads(r['snapshot_data']) if r['snapshot_data'] else {},
            'updated_at': r['updated_at'],
        } for r in rows]

    def get_history(self, memory_type: str,
                    memory_id: str) -> list[dict[str, Any]]:
        """Event sourcing: return full event history for a memory."""
        rows = self.conn.execute("""
            SELECT * FROM memory_events
            WHERE memory_type=? AND memory_id=?
            ORDER BY id
        """, (memory_type, memory_id)).fetchall()

        return [{
            'id': r['id'],
            'event_type': r['event_type'],
            'effects': json.loads(r['effects']) if r['effects'] else None,
            'payload': json.loads(r['payload']) if r['payload'] else None,
            'created_at': r['created_at'],
            'source': r['source'],
        } for r in rows]

    # ── Links (Layer 2) ──

    def add_link(self, source_type: str, source_id: str,
                 target_type: str, target_id: str,
                 relation: str,
                 metadata: dict[str, Any] | None = None) -> None:
        """Create a relationship link between two memories."""
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute("""
            INSERT OR IGNORE INTO memory_links
                (source_type, source_id, target_type, target_id,
                 relation, metadata, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (source_type, source_id, target_type, target_id,
              relation, meta_json, now))
        self.conn.commit()

    def remove_link(self, source_type: str, source_id: str,
                    target_type: str, target_id: str,
                    relation: str) -> None:
        """Remove a specific relationship link."""
        self.conn.execute("""
            DELETE FROM memory_links
            WHERE source_type=? AND source_id=?
              AND target_type=? AND target_id=?
              AND relation=?
        """, (source_type, source_id, target_type, target_id, relation))
        self.conn.commit()

    def get_links_from(self, memory_type: str, memory_id: str,
                       relation: str | None = None) -> list[dict[str, Any]]:
        """Get all outgoing links from a memory (optionally filtered by relation)."""
        if relation:
            rows = self.conn.execute("""
                SELECT target_type, target_id, relation, metadata
                FROM memory_links
                WHERE source_type=? AND source_id=? AND relation=?
            """, (memory_type, memory_id, relation)).fetchall()
        else:
            rows = self.conn.execute("""
                SELECT target_type, target_id, relation, metadata
                FROM memory_links
                WHERE source_type=? AND source_id=?
            """, (memory_type, memory_id)).fetchall()
        return [{
            'target_type': r['target_type'],
            'target_id': r['target_id'],
            'relation': r['relation'],
            'metadata': json.loads(r['metadata']) if r['metadata'] else {},
        } for r in rows]

    def get_links_to(self, memory_type: str, memory_id: str,
                     relation: str | None = None) -> list[dict[str, Any]]:
        """Get all incoming links pointing to a memory."""
        if relation:
            rows = self.conn.execute("""
                SELECT source_type, source_id, relation, metadata
                FROM memory_links
                WHERE target_type=? AND target_id=? AND relation=?
            """, (memory_type, memory_id, relation)).fetchall()
        else:
            rows = self.conn.execute("""
                SELECT source_type, source_id, relation, metadata
                FROM memory_links
                WHERE target_type=? AND target_id=?
            """, (memory_type, memory_id)).fetchall()
        return [{
            'source_type': r['source_type'],
            'source_id': r['source_id'],
            'relation': r['relation'],
            'metadata': json.loads(r['metadata']) if r['metadata'] else {},
        } for r in rows]

    def get_linked_memories(self, memory_type: str, memory_id: str,
                            relation: str | None = None,
                            depth: int = 1) -> list[dict[str, Any]]:
        """Get related memory snapshots via BFS graph traversal.

        depth=1 returns direct neighbors only, depth=2 includes neighbors of neighbors.
        Returns deduplicated, non-archived snapshots (excluding the root node).
        """
        visited: set[tuple[str, str]] = {(memory_type, memory_id)}
        frontier: set[tuple[str, str]] = {(memory_type, memory_id)}
        result_keys: list[tuple[str, str]] = []

        for _ in range(depth):
            next_frontier: set[tuple[str, str]] = set()
            for mt, mid in frontier:
                for link in self.get_links_from(mt, mid, relation):
                    key = (link['target_type'], link['target_id'])
                    if key not in visited:
                        visited.add(key)
                        next_frontier.add(key)
                        result_keys.append(key)
                for link in self.get_links_to(mt, mid, relation):
                    key = (link['source_type'], link['source_id'])
                    if key not in visited:
                        visited.add(key)
                        next_frontier.add(key)
                        result_keys.append(key)
            frontier = next_frontier
            if not frontier:
                break

        results: list[dict[str, Any]] = []
        for mt, mid in result_keys:
            snap = self.get_memory(mt, mid)
            if snap and not snap['archived']:
                results.append(snap)
        return results

    # ── Header Generation ──

    def generate_header(self, max_tokens: int = 500) -> str:
        """Generate compact memory header for context injection.

        Layer 3 sorting: core first, then normal, then ephemeral.
        Negative polarity tagged [REJECTED], low confidence tagged [LOW-CONF].
        Layer 2: linked memories get relationship annotations.
        Rough token estimate: 1 token ~ 4 chars (English) / 2 chars (CJK).
        """
        rows = self.conn.execute("""
            SELECT memory_type, memory_id, summary,
                   priority, polarity, confidence
            FROM memory_snapshots
            WHERE archived=0
            ORDER BY
                CASE priority
                    WHEN 'core' THEN 0
                    WHEN 'normal' THEN 1
                    WHEN 'ephemeral' THEN 2
                    ELSE 1
                END,
                updated_at DESC
        """).fetchall()

        if not rows:
            return ''

        # Preload link summaries
        link_tags: dict[tuple[str, str], str] = {}
        for r in rows:
            key = (r['memory_type'], r['memory_id'])
            links = self.get_links_from(r['memory_type'], r['memory_id'])
            if links:
                parts: list[str] = []
                for lnk in links[:3]:
                    parts.append(f"{lnk['relation']}\u2192{lnk['target_id']}")
                if len(links) > 3:
                    parts.append(f"+{len(links)-3}")
                link_tags[key] = f" [{'; '.join(parts)}]"

        # Group by type with metadata annotations
        by_type: dict[str, list[str]] = {}
        for r in rows:
            t = r['memory_type']
            if t not in by_type:
                by_type[t] = []
            s = r['summary'] or r['memory_id']

            # Layer 3 annotations
            tags: list[str] = []
            if r['polarity'] == 'negative':
                tags.append('REJECTED')
            if r['priority'] == 'core':
                tags.append('CORE')
            if r['confidence'] is not None and r['confidence'] < 0.5:
                tags.append('LOW-CONF')
            if tags:
                s = f"{'|'.join(tags)}: {s}"

            # Layer 2 link annotations
            key = (r['memory_type'], r['memory_id'])
            s += link_tags.get(key, '')
            by_type[t].append(s)

        # Build header with token budget
        char_budget = max_tokens * 4
        lines: list[str] = []
        total_chars = 0

        type_order = ['user', 'feedback', 'project', 'reference']
        for t in type_order:
            if t not in by_type:
                continue
            items = by_type[t]
            section = f"[{t}] " + '; '.join(items)
            if total_chars + len(section) > char_budget:
                remaining = char_budget - total_chars
                if remaining > 20:
                    section = section[:remaining - 3] + '...'
                    lines.append(section)
                break
            lines.append(section)
            total_chars += len(section) + 1

        return '\n'.join(lines)

    # ── Rebuild ──

    def rebuild_snapshots(self) -> int:
        """Rebuild all snapshots and links from the event log (disaster recovery)."""
        self.conn.execute("DELETE FROM memory_snapshots")
        self.conn.execute("DELETE FROM memory_links")

        entities = self.conn.execute("""
            SELECT DISTINCT memory_type, memory_id FROM memory_events
        """).fetchall()

        for entity in entities:
            mtype = entity['memory_type']
            mid = entity['memory_id']

            events = self.conn.execute("""
                SELECT * FROM memory_events
                WHERE memory_type=? AND memory_id=?
                ORDER BY id
            """, (mtype, mid)).fetchall()

            snapshot_data: dict[str, Any] = {}
            last_event_id: int | None = None
            summary: str | None = None
            archived = 0

            for ev in events:
                last_event_id = ev['id']

                if ev['event_type'] == 'Archived':
                    archived = 1
                    continue

                # Non-archive event after archive = revive
                if archived == 1:
                    archived = 0

                effects_raw = ev['effects']
                if effects_raw:
                    effects = json.loads(effects_raw)
                    snapshot_data = apply_effects(snapshot_data, effects)

            # Note: summary cannot be recovered (it's LLM-generated, not in effects)
            now = datetime.now(timezone.utc).isoformat()
            data_json = json.dumps(snapshot_data, ensure_ascii=False)
            self.conn.execute("""
                INSERT INTO memory_snapshots
                    (memory_type, memory_id, summary, snapshot_data,
                     last_event_id, updated_at, archived,
                     priority, polarity, confidence)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'normal', 'positive', 1.0)
            """, (mtype, mid, summary, data_json, last_event_id, now, archived))

        # Second pass: rebuild links from events
        for entity in entities:
            mtype = entity['memory_type']
            mid = entity['memory_id']
            events = self.conn.execute("""
                SELECT effects FROM memory_events
                WHERE memory_type=? AND memory_id=?
                  AND event_type != 'Archived'
                ORDER BY id
            """, (mtype, mid)).fetchall()
            for ev in events:
                if ev['effects']:
                    effs = json.loads(ev['effects'])
                    self._apply_link_effects(mtype, mid, effs)

        self.conn.commit()
        return len(entities)

    # ── Internal ──

    def _get_raw_snapshot(self, memory_type: str,
                          memory_id: str) -> sqlite3.Row | None:
        return self.conn.execute("""
            SELECT * FROM memory_snapshots
            WHERE memory_type=? AND memory_id=?
        """, (memory_type, memory_id)).fetchone()
