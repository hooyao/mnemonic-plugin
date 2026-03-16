---
name: init-memory
description: Initialize the domain-memory plugin for this project. Sets up the database, ensures Python dependencies, and optionally injects a CLAUDE.md directive to disable built-in file memory.
---

# Initialize Domain Memory

Run this command once after installing the domain-memory plugin in a new project.

## Steps

### 1. Check Python availability

```bash
python3 --version 2>&1 || python --version 2>&1
```

If Python is not available, inform the user and stop.

### 2. Create .claude directory and initialize DB

```bash
python3 -c "
import sys, os
sys.path.insert(0, os.path.join(os.environ.get('CLAUDE_PLUGIN_ROOT', '.'), ''))
# Use plugin's bundled engine — no pip install needed
plugin_root = os.environ.get('CLAUDE_PLUGIN_ROOT', 'domain-memory-plugin')
sys.path.insert(0, plugin_root)
from domain_memory.engine import MemoryEngine
db_dir = os.path.join(os.environ.get('CLAUDE_PROJECT_DIR', os.getcwd()), '.claude')
os.makedirs(db_dir, exist_ok=True)
db_path = os.path.join(db_dir, 'memory.db')
e = MemoryEngine(db_path)
count = len(e.list_memories())
e.close()
print(f'memory.db ready at {db_path} ({count} existing memories)')
"
```

### 3. Check CLAUDE.md for memory directive

Read the project's CLAUDE.md (if it exists). Check if it already contains a memory system directive.

- If CLAUDE.md **does not exist**: Create a minimal one with just the memory directive
- If CLAUDE.md **exists but has no memory directive**: Append the directive
- If CLAUDE.md **already has a memory directive**: Skip, report already configured

The directive to inject (append to end of file, or create as new file):

```markdown

### Memory System

This project uses the `domain-memory` plugin for persistent memory (`.claude/memory.db`).
Do NOT use the built-in file-based memory system (no `.md` files in `.claude/projects/.../memory/`).
The plugin's hooks handle everything automatically — see the plugin's SKILL.md for details.
```

### 4. Clean up old file-based memories (optional)

Check if `.claude/projects/.../memory/` contains old memory files. If so, ask the user:

> Found old file-based memories in `.claude/projects/.../memory/`. These may conflict with the domain-memory plugin. Options:
> 1. **Migrate** — Import summaries into memory.db, then delete the files
> 2. **Delete** — Remove old files without migrating
> 3. **Keep** — Leave them (may cause duplicate memory behavior)

### 5. Report status

Print a summary:

```
Domain Memory initialized:
  DB: .claude/memory.db (N existing memories)
  CLAUDE.md: directive injected / already configured / created
  Old memories: migrated / deleted / kept / none found
  Hooks: UserPromptSubmit (inject-header) + Stop (apply-effects)

Ready. The plugin will autonomously persist important information.
Use /memory to query stored memories.
```
