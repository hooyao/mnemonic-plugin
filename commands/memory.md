---
name: memory
description: View, search, and manage the event-sourced memory database
allowed-tools:
  - Bash
  - Read
argument-hint: "[list|search <keyword>|history <type> <id>|rebuild|stats]"
---

# Memory Management Command

Manage the domain-memory database at `.claude/memory.db`.

## Subcommands

Based on the user's argument, execute the appropriate action:

### `/memory` or `/memory list`
List all active memories grouped by type:
```bash
sqlite3 .claude/memory.db "SELECT memory_type, memory_id, summary, updated_at FROM memory_snapshots WHERE archived=0 ORDER BY memory_type, updated_at DESC"
```
Format the output as a clean table grouped by type.

### `/memory search <keyword>`
Search memories by keyword:
```bash
sqlite3 .claude/memory.db "SELECT memory_type, memory_id, summary FROM memory_snapshots WHERE archived=0 AND (summary LIKE '%KEYWORD%' OR snapshot_data LIKE '%KEYWORD%')"
```

### `/memory history <type> <id>`
Show the event history for a specific memory:
```bash
sqlite3 .claude/memory.db "SELECT id, event_type, effects, source, created_at FROM memory_events WHERE memory_type='TYPE' AND memory_id='ID' ORDER BY id"
```
Display each event with its timestamp, source, and effects in a readable format.

### `/memory rebuild`
Rebuild all snapshots from the event log (disaster recovery):
```bash
python3 -c "
import sys; sys.path.insert(0, '${CLAUDE_PLUGIN_ROOT}')
from domain_memory.engine import MemoryEngine
eng = MemoryEngine(db_path='.claude/memory.db')
count = eng.rebuild_snapshots()
print(f'Rebuilt {count} memory snapshots from event log')
eng.close()
"
```

### `/memory stats`
Show memory statistics:
```bash
sqlite3 .claude/memory.db "
SELECT 'Total memories' as metric, COUNT(*) as value FROM memory_snapshots WHERE archived=0
UNION ALL
SELECT 'Archived' as metric, COUNT(*) as value FROM memory_snapshots WHERE archived=1
UNION ALL
SELECT 'Total events' as metric, COUNT(*) as value FROM memory_events
UNION ALL
SELECT memory_type as metric, COUNT(*) as value FROM memory_snapshots WHERE archived=0 GROUP BY memory_type
"
```

## Notes
- Always use the `.claude/memory.db` path relative to the project directory
- Format output cleanly for the user
- If the DB doesn't exist, inform the user that no memories have been created yet
