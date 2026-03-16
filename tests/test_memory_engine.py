"""domain-memory 引擎测试套件

设计原则: 每组测试对应一个"要向同事证明的价值主张"，
而不是按代码模块组织。这样同事看测试就能理解系统解决什么问题。

测试层次:
  I.   Effects 增量更新 — 证明 LLM 输出 diff 比全量覆盖更安全
  II.  Event Sourcing — 证明 memory 变更有完整审计链
  III. Snapshot 重建 — 证明 memory 损坏后可从 event log 恢复
  IV.  Header 生成 — 证明 context injection 可以紧凑且相关
  V.   LLM 输出解析 — 证明从 Claude 响应中提取 effects 是可靠的
  VI.  端到端场景 — 模拟真实对话流，证明整体优于文件 memory
"""

import json
import sqlite3
import os
import sys

import pytest

# 确保能导入
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


# ── 将在实现时替换为真实 import ──
# from domain_memory.engine import MemoryEngine
# from domain_memory.schema import MEMORY_SCHEMA
# from domain_memory.parser import parse_memory_effects
# from domain_memory.header import generate_header


# ============================================================
# Fixtures
# ============================================================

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
CREATE INDEX IF NOT EXISTS idx_mevt_entity ON memory_events(memory_type, memory_id);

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
"""


def create_test_db() -> sqlite3.Connection:
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.executescript(MEMORY_SCHEMA_SQL)
    return conn


@pytest.fixture
def engine():
    """基于内存数据库的 MemoryEngine"""
    from domain_memory.engine import MemoryEngine
    eng = MemoryEngine(db_path=':memory:')
    yield eng
    eng.close()


# ============================================================
# I. Effects 增量更新
#    价值主张: LLM 只需输出 diff，框架保证不丢数据
# ============================================================

class TestEffectsIncremental:
    """核心卖点：增量更新不丢失已有数据"""

    def test_set_creates_new_memory(self, engine):
        """首次写入：effects 创建新的 memory 条目"""
        engine.write_memory(
            memory_type='user',
            memory_id='profile',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'role', 'value': 'backend engineer'},
                {'op': 'set', 'path': 'expertise', 'value': ['Go', 'Python']},
            ],
            summary='Backend engineer, Go/Python',
        )
        snap = engine.get_memory('user', 'profile')
        assert snap is not None
        assert snap['data']['role'] == 'backend engineer'
        assert snap['data']['expertise'] == ['Go', 'Python']

    def test_append_preserves_existing_data(self, engine):
        """关键测试：append 新信息不丢失旧信息

        文件 memory 的致命问题：Claude 重写 memory 文件时经常丢细节。
        Effects 模式下，LLM 只需要说 "append X"，框架保证旧数据不动。
        """
        # 第一次对话：知道用户是 Go 工程师
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'role', 'value': 'backend engineer'},
                {'op': 'set', 'path': 'expertise', 'value': ['Go']},
                {'op': 'set', 'path': 'team', 'value': 'infra'},
            ],
            summary='Backend engineer, Go, infra team',
        )
        # 第二次对话：发现用户也会 Python — 只 append，不碰其他字段
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[
                {'op': 'append', 'path': 'expertise', 'value': 'Python'},
            ],
            summary='Backend engineer, Go/Python, infra team',
        )
        snap = engine.get_memory('user', 'profile')
        assert snap['data']['expertise'] == ['Go', 'Python']
        assert snap['data']['role'] == 'backend engineer'  # 没丢
        assert snap['data']['team'] == 'infra'             # 没丢

    def test_remove_from_list(self, engine):
        """用户纠正信息：从 list 中移除错误条目"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'expertise', 'value': ['Go', 'Java', 'Python']},
            ],
            summary='test',
        )
        # 用户说 "我不会 Java"
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[
                {'op': 'remove', 'path': 'expertise', 'value': 'Java'},
            ],
        )
        snap = engine.get_memory('user', 'profile')
        assert snap['data']['expertise'] == ['Go', 'Python']

    def test_delete_key(self, engine):
        """删除不再相关的字段"""
        engine.write_memory(
            memory_type='project', memory_id='auth-rewrite',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'description', 'value': 'Rewrite auth middleware'},
                {'op': 'set', 'path': 'deadline', 'value': '2026-03-15'},
            ],
            summary='Auth rewrite, deadline 2026-03-15',
        )
        # 项目完成，删除 deadline
        engine.write_memory(
            memory_type='project', memory_id='auth-rewrite',
            event_type='Updated',
            effects=[
                {'op': 'delete', 'path': 'deadline'},
                {'op': 'set', 'path': 'status', 'value': 'completed'},
            ],
            summary='Auth rewrite, completed',
        )
        snap = engine.get_memory('project', 'auth-rewrite')
        assert 'deadline' not in snap['data']
        assert snap['data']['status'] == 'completed'
        assert snap['data']['description'] == 'Rewrite auth middleware'  # 保留

    def test_multiple_effects_atomic(self, engine):
        """多条 effects 原子性应用"""
        engine.write_memory(
            memory_type='feedback', memory_id='testing-rules',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'No mocking DB in tests'},
                {'op': 'set', 'path': 'reason', 'value': 'Mock/prod divergence caused outage'},
                {'op': 'set', 'path': 'tags', 'value': ['testing', 'database']},
            ],
            summary='No DB mocks — mock/prod divergence risk',
        )
        snap = engine.get_memory('feedback', 'testing-rules')
        assert snap['data']['rule'] == 'No mocking DB in tests'
        assert snap['data']['reason'] == 'Mock/prod divergence caused outage'
        assert snap['data']['tags'] == ['testing', 'database']

    def test_invalid_effects_rejected(self, engine):
        """格式错误的 effects 被拒绝，不写入任何数据"""
        with pytest.raises(ValueError):
            engine.write_memory(
                memory_type='user', memory_id='profile',
                event_type='Created',
                effects=[{'op': 'invalid_op', 'path': 'x', 'value': 1}],
            )
        assert engine.get_memory('user', 'profile') is None

    def test_append_to_scalar_rejected(self, engine):
        """append 到 scalar 字段报错"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='test',
        )
        with pytest.raises(ValueError, match='not a list'):
            engine.write_memory(
                memory_type='user', memory_id='profile',
                event_type='Updated',
                effects=[{'op': 'append', 'path': 'role', 'value': 'manager'}],
            )


# ============================================================
# II. Event Sourcing — 审计链
#     价值主张: 每次 memory 变更都有 when/why/how 记录
# ============================================================

class TestEventSourcing:
    """证明 memory 变更有完整的历史追溯"""

    def test_events_recorded_in_order(self, engine):
        """每次 write_memory 都生成一条不可变事件"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'junior dev'}],
            summary='Junior developer',
            source='conversation_001',
        )
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[{'op': 'set', 'path': 'role', 'value': 'senior dev'}],
            summary='Senior developer',
            source='conversation_042',
        )
        history = engine.get_history('user', 'profile')
        assert len(history) == 2
        assert history[0]['event_type'] == 'Created'
        assert history[0]['source'] == 'conversation_001'
        assert history[1]['event_type'] == 'Updated'
        assert history[1]['source'] == 'conversation_042'

    def test_event_contains_effects(self, engine):
        """事件中保存了 effects 原文，可以 replay"""
        effects = [
            {'op': 'set', 'path': 'role', 'value': 'engineer'},
            {'op': 'set', 'path': 'expertise', 'value': ['Go']},
        ]
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=effects,
            summary='test',
        )
        history = engine.get_history('user', 'profile')
        assert history[0]['effects'] == effects

    def test_history_answers_when_belief_changed(self, engine):
        """场景：用户问 "你什么时候知道我喜欢 pytest 的？"

        文件 memory 无法回答这个问题。
        Event log 可以精确定位到哪次对话、什么时间写入的。
        """
        engine.write_memory(
            memory_type='feedback', memory_id='test-framework',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Use unittest'},
            ],
            summary='Prefers unittest',
            source='conv_010',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='test-framework',
            event_type='Updated',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Use pytest, not unittest'},
                {'op': 'set', 'path': 'reason', 'value': 'User switched after trying both'},
            ],
            summary='Prefers pytest',
            source='conv_025',
        )
        history = engine.get_history('feedback', 'test-framework')
        # 可以回答：conv_010 时记录了 unittest，conv_025 时更新为 pytest
        assert history[0]['source'] == 'conv_010'
        assert history[1]['source'] == 'conv_025'
        assert history[1]['effects'][0]['value'] == 'Use pytest, not unittest'

    def test_events_immutable_after_write(self, engine):
        """事件写入后不可修改（append-only 特性）"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='test',
        )
        history_before = engine.get_history('user', 'profile')
        # 再写一条新事件
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[{'op': 'set', 'path': 'role', 'value': 'senior'}],
            summary='test',
        )
        # 旧事件仍然存在且不变
        history_after = engine.get_history('user', 'profile')
        assert len(history_after) == 2
        assert history_after[0]['effects'] == history_before[0]['effects']


# ============================================================
# III. Snapshot 重建
#      价值主张: memory 损坏后可以从 event log 完全恢复
# ============================================================

class TestSnapshotRebuild:
    """证明 snapshot 是 event log 的派生物，可以随时重建"""

    def test_rebuild_from_events(self, engine):
        """删除所有 snapshots 后，从 events 重建得到相同结果"""
        # 写入多步 memory
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'role', 'value': 'engineer'},
                {'op': 'set', 'path': 'expertise', 'value': ['Go']},
            ],
            summary='Go engineer',
        )
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[
                {'op': 'append', 'path': 'expertise', 'value': 'Python'},
                {'op': 'set', 'path': 'team', 'value': 'platform'},
            ],
            summary='Go/Python, platform team',
        )
        # 记录重建前的状态
        snap_before = engine.get_memory('user', 'profile')

        # 模拟 snapshot 损坏：清空 snapshots 表
        engine.rebuild_snapshots()

        # 重建后应该得到相同数据
        snap_after = engine.get_memory('user', 'profile')
        assert snap_after['data'] == snap_before['data']

    def test_rebuild_multiple_entities(self, engine):
        """重建时正确处理多个独立的 memory 条目"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='test',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='style',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'rule', 'value': 'Be terse'}],
            summary='test',
        )
        engine.write_memory(
            memory_type='project', memory_id='auth',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'description', 'value': 'Auth rewrite'}],
            summary='test',
        )

        engine.rebuild_snapshots()

        assert engine.get_memory('user', 'profile')['data']['role'] == 'engineer'
        assert engine.get_memory('feedback', 'style')['data']['rule'] == 'Be terse'
        assert engine.get_memory('project', 'auth')['data']['description'] == 'Auth rewrite'

    def test_rebuild_replays_effects_in_order(self, engine):
        """重建时按事件顺序 replay effects"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'expertise', 'value': ['Go']}],
            summary='test',
        )
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[{'op': 'append', 'path': 'expertise', 'value': 'Python'}],
            summary='test',
        )
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[{'op': 'append', 'path': 'expertise', 'value': 'Rust'}],
            summary='test',
        )

        engine.rebuild_snapshots()

        snap = engine.get_memory('user', 'profile')
        assert snap['data']['expertise'] == ['Go', 'Python', 'Rust']


# ============================================================
# IV. Header 生成
#     价值主张: 紧凑的 context injection，不浪费 token
# ============================================================

class TestHeaderGeneration:
    """证明系统能生成紧凑、相关的 memory header"""

    def test_empty_db_returns_minimal_header(self, engine):
        """空库时返回空或极简 header"""
        header = engine.generate_header()
        # 空库不应该产出大量无用文本
        assert len(header) < 50

    def test_header_includes_all_types(self, engine):
        """header 包含所有 memory 类型的摘要"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='Backend engineer',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='style',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'rule', 'value': 'Be terse'}],
            summary='Keep responses short',
        )
        engine.write_memory(
            memory_type='project', memory_id='auth',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'description', 'value': 'Auth rewrite'}],
            summary='Auth middleware rewrite for compliance',
        )
        header = engine.generate_header()
        assert 'Backend engineer' in header
        assert 'Keep responses short' in header
        assert 'Auth middleware rewrite' in header

    def test_header_excludes_archived(self, engine):
        """archived 的 memory 不出现在 header 中"""
        engine.write_memory(
            memory_type='project', memory_id='old-project',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'description', 'value': 'Old stuff'}],
            summary='Old project, no longer relevant',
        )
        engine.archive_memory('project', 'old-project')

        engine.write_memory(
            memory_type='project', memory_id='current-project',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'description', 'value': 'Current work'}],
            summary='Active project',
        )
        header = engine.generate_header()
        assert 'Old project' not in header
        assert 'Active project' in header

    def test_header_respects_token_budget(self, engine):
        """当 memory 很多时，header 不超过指定 token 预算"""
        # 写入大量 feedback
        for i in range(50):
            engine.write_memory(
                memory_type='feedback', memory_id=f'rule-{i}',
                event_type='Created',
                effects=[
                    {'op': 'set', 'path': 'rule', 'value': f'Rule number {i} ' * 10},
                ],
                summary=f'Feedback rule {i} with lots of details',
            )
        header = engine.generate_header(max_tokens=500)
        # 粗略估算: 1 token ≈ 4 chars (英文)
        # 500 tokens ≈ 2000 chars，给 50% 余量
        assert len(header) < 3000

    def test_header_prioritizes_recent(self, engine):
        """最近更新的 memory 优先出现在 header 中"""
        # 先写旧的
        engine.write_memory(
            memory_type='feedback', memory_id='old-rule',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'rule', 'value': 'Old rule'}],
            summary='Old rule from long ago',
        )
        # 再写新的
        engine.write_memory(
            memory_type='feedback', memory_id='new-rule',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'rule', 'value': 'New rule'}],
            summary='Fresh rule just learned',
        )
        # 限制 header 很短，只能放一条
        header = engine.generate_header(max_tokens=50)
        # 新的应该优先
        assert 'Fresh rule' in header or 'New rule' in header


# ============================================================
# V. LLM 输出解析
#    价值主张: 从 Claude 响应中可靠提取 memory effects
# ============================================================

class TestLLMOutputParsing:
    """证明从 Claude 的文本输出中提取 effects 是可靠的"""

    def test_parse_valid_effects_block(self):
        """解析标准 <memory_effects> 块"""
        from domain_memory.parser import parse_memory_effects
        llm_output = """
I'll help you with that code.

<memory_effects>
[
  {"memory_type": "user", "memory_id": "profile", "event_type": "Updated",
   "effects": [{"op": "set", "path": "preferred_lang", "value": "Python"}],
   "summary": "Prefers Python"}
]
</memory_effects>

Here's the code you asked for...
"""
        results = parse_memory_effects(llm_output)
        assert len(results) == 1
        assert results[0]['memory_type'] == 'user'
        assert results[0]['effects'][0]['value'] == 'Python'

    def test_parse_multiple_memories_in_one_block(self):
        """一个 block 里包含多条 memory 更新"""
        from domain_memory.parser import parse_memory_effects
        llm_output = """
<memory_effects>
[
  {"memory_type": "user", "memory_id": "profile", "event_type": "Updated",
   "effects": [{"op": "append", "path": "expertise", "value": "React"}],
   "summary": "Added React expertise"},
  {"memory_type": "feedback", "memory_id": "code-style", "event_type": "Created",
   "effects": [{"op": "set", "path": "rule", "value": "Use functional components"}],
   "summary": "Prefers functional React components"}
]
</memory_effects>
"""
        results = parse_memory_effects(llm_output)
        assert len(results) == 2
        assert results[0]['memory_type'] == 'user'
        assert results[1]['memory_type'] == 'feedback'

    def test_parse_no_effects_block(self):
        """没有 memory_effects 块时返回空列表"""
        from domain_memory.parser import parse_memory_effects
        llm_output = "Here's your code:\n```python\nprint('hello')\n```"
        results = parse_memory_effects(llm_output)
        assert results == []

    def test_parse_malformed_json_returns_empty(self):
        """JSON 格式错误时不崩溃，返回空列表"""
        from domain_memory.parser import parse_memory_effects
        llm_output = """
<memory_effects>
{this is not valid json}
</memory_effects>
"""
        results = parse_memory_effects(llm_output)
        assert results == []

    def test_parse_missing_required_fields_skipped(self):
        """缺少必要字段的条目被跳过，不影响其他条目"""
        from domain_memory.parser import parse_memory_effects
        llm_output = """
<memory_effects>
[
  {"memory_type": "user"},
  {"memory_type": "feedback", "memory_id": "rule1", "event_type": "Created",
   "effects": [{"op": "set", "path": "rule", "value": "test"}],
   "summary": "valid entry"}
]
</memory_effects>
"""
        results = parse_memory_effects(llm_output)
        assert len(results) == 1
        assert results[0]['memory_id'] == 'rule1'


# ============================================================
# VI. 端到端场景
#     价值主张: 模拟真实对话流，展示系统整体优势
# ============================================================

class TestEndToEndScenarios:
    """最重要的测试：模拟真实使用场景，证明对比文件 memory 的优势"""

    def test_scenario_incremental_vs_overwrite(self, engine):
        """场景 A: 增量更新 vs 全量覆盖

        文件 memory 的问题：
          对话 1: 写入 "用户是 Go 工程师, infra team, 喜欢 TDD"
          对话 2: Claude 想更新 "也会 Python"，但重写文件时丢了 "infra team" 和 "TDD"

        domain-memory 的解法：
          对话 2 只需 append "Python"，其他字段完全不受影响
        """
        # 对话 1: 完整的用户画像
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'role', 'value': 'backend engineer'},
                {'op': 'set', 'path': 'team', 'value': 'infra'},
                {'op': 'set', 'path': 'expertise', 'value': ['Go']},
                {'op': 'set', 'path': 'practices', 'value': ['TDD', 'code review']},
                {'op': 'set', 'path': 'os', 'value': 'Linux'},
            ],
            summary='Backend engineer, infra team, Go, TDD advocate',
            source='conv_001',
        )

        # 对话 2: 发现新信息 — 只 append，不碰其他字段
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[
                {'op': 'append', 'path': 'expertise', 'value': 'Python'},
            ],
            summary='Backend engineer, infra team, Go/Python, TDD advocate',
            source='conv_002',
        )

        # 验证：所有旧信息都保留了
        snap = engine.get_memory('user', 'profile')
        assert snap['data']['role'] == 'backend engineer'
        assert snap['data']['team'] == 'infra'
        assert snap['data']['expertise'] == ['Go', 'Python']
        assert snap['data']['practices'] == ['TDD', 'code review']
        assert snap['data']['os'] == 'Linux'

    def test_scenario_audit_trail(self, engine):
        """场景 B: 完整审计链

        用户问: "你什么时候开始认为我喜欢 pytest 而不是 unittest?"
        文件 memory: 无法回答
        domain-memory: 精确到哪次对话、什么时间
        """
        engine.write_memory(
            memory_type='feedback', memory_id='test-framework',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Use unittest'},
                {'op': 'set', 'path': 'reason', 'value': 'Company standard'},
            ],
            summary='Use unittest (company standard)',
            source='conv_010',
        )
        # 20 conversations later...
        engine.write_memory(
            memory_type='feedback', memory_id='test-framework',
            event_type='Updated',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Use pytest'},
                {'op': 'set', 'path': 'reason', 'value': 'Team switched after evaluation'},
            ],
            summary='Use pytest (team decision)',
            source='conv_030',
        )

        # 可以回答用户的问题
        history = engine.get_history('feedback', 'test-framework')
        assert len(history) == 2

        # 第一次: conv_010, 使用 unittest
        first = history[0]
        assert first['source'] == 'conv_010'
        old_rule = next(e['value'] for e in first['effects'] if e['path'] == 'rule')
        assert old_rule == 'Use unittest'

        # 第二次: conv_030, 切换到 pytest
        second = history[1]
        assert second['source'] == 'conv_030'
        new_rule = next(e['value'] for e in second['effects'] if e['path'] == 'rule')
        assert new_rule == 'Use pytest'

    def test_scenario_corruption_recovery(self, engine):
        """场景 C: 损坏恢复

        文件 memory: 文件被错误覆盖 → 永久丢失
        domain-memory: 从 event log 重建 → 完全恢复
        """
        # 建立丰富的 memory
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'role', 'value': 'senior engineer'},
                {'op': 'set', 'path': 'expertise', 'value': ['Go', 'K8s']},
            ],
            summary='Senior engineer',
            source='conv_001',
        )
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[
                {'op': 'append', 'path': 'expertise', 'value': 'Terraform'},
                {'op': 'set', 'path': 'certifications', 'value': ['CKA']},
            ],
            summary='Senior engineer, Go/K8s/Terraform, CKA',
            source='conv_005',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='no-db-mocks',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Never mock database'},
                {'op': 'set', 'path': 'reason', 'value': 'Burned by mock/prod divergence'},
            ],
            summary='No DB mocks ever',
            source='conv_003',
        )

        # 记录正确状态
        profile_before = engine.get_memory('user', 'profile')
        feedback_before = engine.get_memory('feedback', 'no-db-mocks')

        # 重建
        engine.rebuild_snapshots()

        # 验证完全恢复
        profile_after = engine.get_memory('user', 'profile')
        feedback_after = engine.get_memory('feedback', 'no-db-mocks')
        assert profile_after['data'] == profile_before['data']
        assert feedback_after['data'] == feedback_before['data']

    def test_scenario_multi_conversation_layered_memory(self, engine):
        """场景 D: 跨多次对话逐渐丰富的 memory

        模拟 5 次对话，每次学到一点新信息，验证最终状态完整。
        """
        conversations = [
            # conv 1: 基本信息
            ('conv_001', [
                {'op': 'set', 'path': 'role', 'value': 'data scientist'},
            ]),
            # conv 2: 工具偏好
            ('conv_002', [
                {'op': 'set', 'path': 'tools', 'value': ['pandas', 'numpy']},
            ]),
            # conv 3: 又发现一个工具
            ('conv_003', [
                {'op': 'append', 'path': 'tools', 'value': 'polars'},
            ]),
            # conv 4: 工作上下文
            ('conv_004', [
                {'op': 'set', 'path': 'domain', 'value': 'NLP'},
                {'op': 'set', 'path': 'company', 'value': 'startup'},
            ]),
            # conv 5: 纠正
            ('conv_005', [
                {'op': 'set', 'path': 'role', 'value': 'ML engineer'},  # 纠正
                {'op': 'remove', 'path': 'tools', 'value': 'numpy'},    # 不常用
            ]),
        ]

        for i, (source, effects) in enumerate(conversations):
            event_type = 'Created' if i == 0 else 'Updated'
            engine.write_memory(
                memory_type='user', memory_id='profile',
                event_type=event_type,
                effects=effects,
                source=source,
            )

        snap = engine.get_memory('user', 'profile')
        assert snap['data']['role'] == 'ML engineer'        # 被纠正
        assert snap['data']['tools'] == ['pandas', 'polars'] # numpy 被移除
        assert snap['data']['domain'] == 'NLP'              # 保留
        assert snap['data']['company'] == 'startup'          # 保留

        # 审计链完整
        history = engine.get_history('user', 'profile')
        assert len(history) == 5
        assert [h['source'] for h in history] == [
            'conv_001', 'conv_002', 'conv_003', 'conv_004', 'conv_005'
        ]

    def test_scenario_contradiction_resolution(self, engine):
        """场景 E: 矛盾信息自动解决

        文件 memory: 两条矛盾的 memory 可以安静共存
        domain-memory: 同一路径的 set 自动覆盖旧值，
                      且 event log 保留变更记录便于追溯
        """
        engine.write_memory(
            memory_type='feedback', memory_id='indentation',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Use 2-space indent'},
                {'op': 'set', 'path': 'reason', 'value': 'Team convention'},
            ],
            summary='2-space indent',
            source='conv_001',
        )
        # 后来用户改主意了
        engine.write_memory(
            memory_type='feedback', memory_id='indentation',
            event_type='Updated',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Use 4-space indent'},
                {'op': 'set', 'path': 'reason', 'value': 'Switched to Python-heavy project'},
            ],
            summary='4-space indent',
            source='conv_020',
        )
        # snapshot 只有最新的值，没有矛盾
        snap = engine.get_memory('feedback', 'indentation')
        assert snap['data']['rule'] == 'Use 4-space indent'

        # 但旧值仍可追溯
        history = engine.get_history('feedback', 'indentation')
        old_rule = next(
            e['value'] for e in history[0]['effects'] if e['path'] == 'rule'
        )
        assert old_rule == 'Use 2-space indent'


# ============================================================
# VII. Archive / Soft Delete
#      价值主张: 过期 memory 可以优雅退出而非永远堆积
# ============================================================

class TestArchival:
    """证明 memory 可以被 archive 而非硬删除"""

    def test_archive_hides_from_list(self, engine):
        """archived memory 不出现在 list 结果中"""
        engine.write_memory(
            memory_type='project', memory_id='old',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'description', 'value': 'old project'}],
            summary='old',
        )
        engine.write_memory(
            memory_type='project', memory_id='current',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'description', 'value': 'current project'}],
            summary='current',
        )
        engine.archive_memory('project', 'old')

        active = engine.list_memories(memory_type='project')
        assert len(active) == 1
        assert active[0]['memory_id'] == 'current'

    def test_archive_still_queryable_directly(self, engine):
        """archived memory 仍然可以直接查询（不是硬删除）"""
        engine.write_memory(
            memory_type='project', memory_id='old',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'description', 'value': 'old project'}],
            summary='old',
        )
        engine.archive_memory('project', 'old')

        # 直接查仍然能拿到
        snap = engine.get_memory('project', 'old')
        assert snap is not None
        assert snap['archived'] is True

    def test_archive_generates_event(self, engine):
        """archive 操作本身也是一个事件，有审计链"""
        engine.write_memory(
            memory_type='project', memory_id='old',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'description', 'value': 'old'}],
            summary='old',
        )
        engine.archive_memory('project', 'old', source='user_request')

        history = engine.get_history('project', 'old')
        assert len(history) == 2
        assert history[1]['event_type'] == 'Archived'
        assert history[1]['source'] == 'user_request'


# ============================================================
# VIII. 查询能力
#       价值主张: 结构化数据支持精确查询
# ============================================================

class TestQuerying:
    """证明结构化存储支持比文件 memory 更精确的查询"""

    def test_list_by_type(self, engine):
        """按 memory 类型列表"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='test',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='rule1',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'rule', 'value': 'Be terse'}],
            summary='test',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='rule2',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'rule', 'value': 'No mocks'}],
            summary='test',
        )

        feedbacks = engine.list_memories(memory_type='feedback')
        assert len(feedbacks) == 2

        users = engine.list_memories(memory_type='user')
        assert len(users) == 1

    def test_list_all_types(self, engine):
        """不指定类型时列出所有 memory"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='test',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='rule1',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'rule', 'value': 'Be terse'}],
            summary='test',
        )

        all_memories = engine.list_memories()
        assert len(all_memories) == 2

    def test_search_by_keyword(self, engine):
        """关键词搜索（在 summary 和 snapshot_data 中搜索）"""
        engine.write_memory(
            memory_type='feedback', memory_id='db-testing',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Never mock the database'},
                {'op': 'set', 'path': 'reason', 'value': 'Mock/prod divergence'},
            ],
            summary='No DB mocks in integration tests',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='code-style',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'rule', 'value': 'Use black formatter'},
            ],
            summary='Python code formatting with black',
        )

        # 搜索 "database" 应该只命中第一条
        results = engine.search_memories('database')
        assert len(results) == 1
        assert results[0]['memory_id'] == 'db-testing'

        # 搜索 "python" 应该只命中第二条
        results = engine.search_memories('python')
        assert len(results) == 1
        assert results[0]['memory_id'] == 'code-style'


# ============================================================
# IX. 边界情况和鲁棒性
#     防止 overfit：确保引擎在边缘情况下仍然正确
# ============================================================

class TestEdgeCases:
    """边界情况 — 真实使用中会遇到的意外输入"""

    def test_unicode_content(self, engine):
        """中文/多语言内容正确存储和检索"""
        engine.write_memory(
            memory_type='user', memory_id='语言偏好',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': '偏好', 'value': '简体中文'},
                {'op': 'set', 'path': 'languages', 'value': ['中文', 'English', '日本語']},
            ],
            summary='用户偏好简体中文',
        )
        snap = engine.get_memory('user', '语言偏好')
        assert snap['data']['偏好'] == '简体中文'
        assert snap['data']['languages'] == ['中文', 'English', '日本語']
        assert snap['summary'] == '用户偏好简体中文'

    def test_unicode_search(self, engine):
        """中文关键词搜索"""
        engine.write_memory(
            memory_type='feedback', memory_id='coding-style',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'rule', 'value': '使用四空格缩进'}],
            summary='代码风格：四空格缩进',
        )
        results = engine.search_memories('缩进')
        assert len(results) == 1

    def test_empty_effects_list(self, engine):
        """空 effects 列表 — 合法但不改变数据"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='test',
        )
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[],
            summary='updated summary only',
        )
        snap = engine.get_memory('user', 'profile')
        assert snap['data']['role'] == 'engineer'  # 数据没丢
        assert snap['summary'] == 'updated summary only'  # summary 更新了

    def test_very_long_content(self, engine):
        """大量文本内容正确存储"""
        long_text = 'x' * 100000
        engine.write_memory(
            memory_type='reference', memory_id='big-doc',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'content', 'value': long_text}],
            summary='Large document reference',
        )
        snap = engine.get_memory('reference', 'big-doc')
        assert len(snap['data']['content']) == 100000

    def test_nested_data_structures(self, engine):
        """嵌套 dict/list 作为 value"""
        engine.write_memory(
            memory_type='project', memory_id='api-design',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'endpoints', 'value': [
                    {'path': '/users', 'method': 'GET', 'auth': True},
                    {'path': '/health', 'method': 'GET', 'auth': False},
                ]},
                {'op': 'set', 'path': 'config', 'value': {
                    'database': {'host': 'localhost', 'port': 5432},
                    'cache': {'ttl': 300},
                }},
            ],
            summary='API design with nested config',
        )
        snap = engine.get_memory('project', 'api-design')
        assert snap['data']['endpoints'][0]['path'] == '/users'
        assert snap['data']['config']['database']['port'] == 5432

    def test_append_complex_object(self, engine):
        """append 复杂对象到 list"""
        engine.write_memory(
            memory_type='project', memory_id='decisions',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'items', 'value': []}],
            summary='test',
        )
        engine.write_memory(
            memory_type='project', memory_id='decisions',
            event_type='Updated',
            effects=[{'op': 'append', 'path': 'items', 'value': {
                'date': '2026-03-15',
                'decision': 'Use PostgreSQL',
                'reason': 'Team familiarity',
            }}],
        )
        engine.write_memory(
            memory_type='project', memory_id='decisions',
            event_type='Updated',
            effects=[{'op': 'append', 'path': 'items', 'value': {
                'date': '2026-03-16',
                'decision': 'Use Redis for cache',
                'reason': 'Low latency requirement',
            }}],
        )
        snap = engine.get_memory('project', 'decisions')
        assert len(snap['data']['items']) == 2
        assert snap['data']['items'][0]['decision'] == 'Use PostgreSQL'
        assert snap['data']['items'][1]['decision'] == 'Use Redis for cache'

    def test_same_id_different_types(self, engine):
        """相同 memory_id 不同 memory_type 是独立实体"""
        engine.write_memory(
            memory_type='user', memory_id='config',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'editor', 'value': 'vim'}],
            summary='User config',
        )
        engine.write_memory(
            memory_type='project', memory_id='config',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'framework', 'value': 'Django'}],
            summary='Project config',
        )
        user_snap = engine.get_memory('user', 'config')
        proj_snap = engine.get_memory('project', 'config')
        assert user_snap['data']['editor'] == 'vim'
        assert 'framework' not in user_snap['data']
        assert proj_snap['data']['framework'] == 'Django'
        assert 'editor' not in proj_snap['data']

    def test_get_nonexistent_memory(self, engine):
        """查询不存在的 memory 返回 None"""
        assert engine.get_memory('user', 'nonexistent') is None

    def test_history_of_nonexistent_memory(self, engine):
        """不存在的 memory 的历史返回空列表"""
        history = engine.get_history('user', 'nonexistent')
        assert history == []

    def test_rapid_successive_updates(self, engine):
        """快速连续更新不丢数据"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'items', 'value': []}],
            summary='test',
        )
        for i in range(20):
            engine.write_memory(
                memory_type='user', memory_id='profile',
                event_type='Updated',
                effects=[{'op': 'append', 'path': 'items', 'value': f'item_{i}'}],
            )
        snap = engine.get_memory('user', 'profile')
        assert len(snap['data']['items']) == 20
        assert snap['data']['items'][0] == 'item_0'
        assert snap['data']['items'][19] == 'item_19'

        # 事件数也是 21（1 create + 20 updates）
        history = engine.get_history('user', 'profile')
        assert len(history) == 21

    def test_rebuild_preserves_archive_status(self, engine):
        """重建 snapshot 时正确恢复 archived 状态"""
        engine.write_memory(
            memory_type='project', memory_id='old',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'x', 'value': 1}],
            summary='old',
        )
        engine.archive_memory('project', 'old')
        engine.write_memory(
            memory_type='project', memory_id='current',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'x', 'value': 2}],
            summary='current',
        )

        engine.rebuild_snapshots()

        old = engine.get_memory('project', 'old')
        current = engine.get_memory('project', 'current')
        assert old['archived'] is True
        assert current['archived'] is False


# ============================================================
# X. 并发安全 & 事务
#    价值主张: 写入操作是原子的，不会产生半写状态
# ============================================================

class TestTransactionSafety:
    """验证写入的原子性"""

    def test_failed_effects_dont_write_event(self, engine):
        """effects 应用失败时，事件也不应写入"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='test',
        )
        try:
            engine.write_memory(
                memory_type='user', memory_id='profile',
                event_type='Updated',
                effects=[{'op': 'append', 'path': 'role', 'value': 'bad'}],
            )
        except ValueError:
            pass

        # 应该只有 1 条事件（Created），失败的 Updated 不应写入
        history = engine.get_history('user', 'profile')
        assert len(history) == 1
        assert history[0]['event_type'] == 'Created'

    def test_snapshot_consistent_after_error(self, engine):
        """出错后 snapshot 仍然是一致的（未被半更新）"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'role', 'value': 'engineer'},
                {'op': 'set', 'path': 'level', 'value': 'senior'},
            ],
            summary='test',
        )
        try:
            engine.write_memory(
                memory_type='user', memory_id='profile',
                event_type='Updated',
                effects=[{'op': 'append', 'path': 'role', 'value': 'X'}],
            )
        except ValueError:
            pass

        snap = engine.get_memory('user', 'profile')
        assert snap['data']['role'] == 'engineer'  # 原值不变
        assert snap['data']['level'] == 'senior'   # 原值不变


# ============================================================
# XI. Parser 边界测试补充
#     避免 overfit：更多 malformed 输入场景
# ============================================================

class TestParserRobustness:
    """解析器面对各种畸形输入的鲁棒性"""

    def test_effects_block_with_extra_whitespace(self):
        """block 前后有大量空白"""
        from domain_memory.parser import parse_memory_effects
        output = """
text before


<memory_effects>

[
  {"memory_type": "user", "memory_id": "p", "event_type": "Created",
   "effects": [{"op": "set", "path": "x", "value": 1}],
   "summary": "test"}
]

</memory_effects>


text after
"""
        results = parse_memory_effects(output)
        assert len(results) == 1

    def test_effects_block_inside_code_block(self):
        """<memory_effects> 被嵌在代码块里 — 仍然应该解析"""
        from domain_memory.parser import parse_memory_effects
        output = """```
some code
```

<memory_effects>
[{"memory_type": "feedback", "memory_id": "r1", "event_type": "Created",
  "effects": [{"op": "set", "path": "rule", "value": "test"}],
  "summary": "test"}]
</memory_effects>
"""
        results = parse_memory_effects(output)
        assert len(results) == 1

    def test_multiple_effects_blocks_takes_first(self):
        """多个 <memory_effects> 块 — 取第一个"""
        from domain_memory.parser import parse_memory_effects
        output = """
<memory_effects>
[{"memory_type": "user", "memory_id": "a", "event_type": "Created",
  "effects": [{"op": "set", "path": "x", "value": 1}], "summary": "first"}]
</memory_effects>

<memory_effects>
[{"memory_type": "user", "memory_id": "b", "event_type": "Created",
  "effects": [{"op": "set", "path": "y", "value": 2}], "summary": "second"}]
</memory_effects>
"""
        results = parse_memory_effects(output)
        assert len(results) == 1
        assert results[0]['memory_id'] == 'a'

    def test_empty_array_in_effects_block(self):
        """空数组是合法的"""
        from domain_memory.parser import parse_memory_effects
        output = "<memory_effects>\n[]\n</memory_effects>"
        results = parse_memory_effects(output)
        assert results == []

    def test_non_array_json_in_effects_block(self):
        """JSON 但不是 array — 应返回空"""
        from domain_memory.parser import parse_memory_effects
        output = '<memory_effects>\n{"not": "an array"}\n</memory_effects>'
        results = parse_memory_effects(output)
        assert results == []

    def test_partial_required_fields(self):
        """有 memory_type 和 memory_id 但缺 effects — 跳过"""
        from domain_memory.parser import parse_memory_effects
        output = """
<memory_effects>
[{"memory_type": "user", "memory_id": "p", "event_type": "Updated",
  "summary": "no effects field"}]
</memory_effects>
"""
        results = parse_memory_effects(output)
        assert results == []

    def test_effects_field_not_list(self):
        """effects 字段不是 list — 跳过"""
        from domain_memory.parser import parse_memory_effects
        output = """
<memory_effects>
[{"memory_type": "user", "memory_id": "p", "event_type": "Updated",
  "effects": "not a list", "summary": "bad"}]
</memory_effects>
"""
        results = parse_memory_effects(output)
        assert results == []


# ============================================================
# XII. Rebuild 已知缺陷文档化
#      确保 rebuild 行为明确，用户对限制有预期
# ============================================================

class TestRebuildLimitations:
    """记录 rebuild 的已知限制，确保行为可预测"""

    def test_rebuild_loses_summary(self, engine):
        """已知限制：rebuild 后 summary 丢失（因为 summary 是 LLM 生成的）

        这不是 bug 而是设计选择：effects 保存的是结构化数据，
        summary 是 LLM 生成的自然语言描述，无法从 effects 自动重建。
        """
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='A talented backend engineer who loves Go',
        )

        engine.rebuild_snapshots()

        snap = engine.get_memory('user', 'profile')
        # 数据完好
        assert snap['data']['role'] == 'engineer'
        # summary 丢失 — 这是预期行为
        assert snap['summary'] is None

    def test_rebuild_complex_effects_chain(self, engine):
        """复杂 effects 链重建后数据一致性"""
        # 创建 → append → remove → set → append → delete
        engine.write_memory(
            memory_type='user', memory_id='skills',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'languages', 'value': ['Python']},
                {'op': 'set', 'path': 'level', 'value': 'junior'},
            ],
            summary='test',
        )
        engine.write_memory(
            memory_type='user', memory_id='skills',
            event_type='Updated',
            effects=[
                {'op': 'append', 'path': 'languages', 'value': 'Go'},
                {'op': 'append', 'path': 'languages', 'value': 'Java'},
            ],
        )
        engine.write_memory(
            memory_type='user', memory_id='skills',
            event_type='Updated',
            effects=[
                {'op': 'remove', 'path': 'languages', 'value': 'Java'},
                {'op': 'set', 'path': 'level', 'value': 'senior'},
            ],
        )
        engine.write_memory(
            memory_type='user', memory_id='skills',
            event_type='Updated',
            effects=[
                {'op': 'append', 'path': 'languages', 'value': 'Rust'},
                {'op': 'delete', 'path': 'level'},
                {'op': 'set', 'path': 'focus', 'value': 'systems programming'},
            ],
        )

        snap_before = engine.get_memory('user', 'skills')
        engine.rebuild_snapshots()
        snap_after = engine.get_memory('user', 'skills')

        assert snap_after['data'] == snap_before['data']
        assert snap_after['data']['languages'] == ['Python', 'Go', 'Rust']
        assert 'level' not in snap_after['data']
        assert snap_after['data']['focus'] == 'systems programming'


# ============================================================
# XIII. 文件持久化
#       验证 DB 写到实际文件后仍然工作
# ============================================================

class TestFilePersistence:
    """验证 DB 可以持久化到文件"""

    def test_write_and_read_from_file(self, tmp_path):
        """写入文件 DB → 关闭 → 重新打开 → 数据仍在"""
        from domain_memory.engine import MemoryEngine
        db_file = str(tmp_path / 'test_memory.db')

        # 写入
        eng = MemoryEngine(db_path=db_file)
        eng.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[
                {'op': 'set', 'path': 'role', 'value': 'engineer'},
                {'op': 'set', 'path': 'expertise', 'value': ['Go', 'Python']},
            ],
            summary='Go/Python engineer',
            source='test_session',
        )
        eng.close()

        # 重新打开
        eng2 = MemoryEngine(db_path=db_file)
        snap = eng2.get_memory('user', 'profile')
        assert snap is not None
        assert snap['data']['role'] == 'engineer'
        assert snap['data']['expertise'] == ['Go', 'Python']
        assert snap['summary'] == 'Go/Python engineer'

        # 事件历史也在
        history = eng2.get_history('user', 'profile')
        assert len(history) == 1
        assert history[0]['source'] == 'test_session'
        eng2.close()

    def test_multiple_sessions_accumulate(self, tmp_path):
        """多次打开同一 DB，数据累积"""
        from domain_memory.engine import MemoryEngine
        db_file = str(tmp_path / 'test_memory.db')

        # Session 1
        eng = MemoryEngine(db_path=db_file)
        eng.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='test',
            source='session_1',
        )
        eng.close()

        # Session 2
        eng = MemoryEngine(db_path=db_file)
        eng.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Updated',
            effects=[{'op': 'set', 'path': 'team', 'value': 'platform'}],
            summary='test',
            source='session_2',
        )
        eng.close()

        # Session 3: verify
        eng = MemoryEngine(db_path=db_file)
        snap = eng.get_memory('user', 'profile')
        assert snap['data']['role'] == 'engineer'  # from session 1
        assert snap['data']['team'] == 'platform'  # from session 2

        history = eng.get_history('user', 'profile')
        assert len(history) == 2
        assert history[0]['source'] == 'session_1'
        assert history[1]['source'] == 'session_2'
        eng.close()


# ============================================================
# XIV. 端到端: Parser → Engine 集成
#      验证从 LLM 输出 → 解析 → 写入引擎的完整链路
# ============================================================

class TestParserEngineIntegration:
    """验证 parser 输出可以直接喂给 engine"""

    def test_parsed_effects_write_to_engine(self, engine):
        """完整链路: LLM 输出 → parse → write_memory"""
        from domain_memory.parser import parse_memory_effects

        llm_output = """
I noticed you prefer using pytest with fixtures. Let me remember that.

<memory_effects>
[
  {"memory_type": "feedback", "memory_id": "testing-preferences",
   "event_type": "Created",
   "effects": [
     {"op": "set", "path": "framework", "value": "pytest"},
     {"op": "set", "path": "patterns", "value": ["fixtures", "parametrize"]},
     {"op": "set", "path": "reason", "value": "User explicitly prefers pytest fixtures"}
   ],
   "summary": "Uses pytest with fixtures and parametrize"}
]
</memory_effects>

Here's your test code...
"""
        parsed = parse_memory_effects(llm_output)
        assert len(parsed) == 1

        item = parsed[0]
        engine.write_memory(
            memory_type=item['memory_type'],
            memory_id=item['memory_id'],
            event_type=item['event_type'],
            effects=item['effects'],
            summary=item.get('summary'),
            source='test_conversation',
        )

        snap = engine.get_memory('feedback', 'testing-preferences')
        assert snap is not None
        assert snap['data']['framework'] == 'pytest'
        assert snap['data']['patterns'] == ['fixtures', 'parametrize']

    def test_parsed_update_existing_memory(self, engine):
        """LLM 第一次创建，第二次更新 — 完整链路"""
        from domain_memory.parser import parse_memory_effects

        # First conversation: create
        out1 = """
<memory_effects>
[{"memory_type": "user", "memory_id": "profile", "event_type": "Created",
  "effects": [{"op": "set", "path": "role", "value": "frontend dev"},
              {"op": "set", "path": "framework", "value": "React"}],
  "summary": "Frontend dev, React"}]
</memory_effects>
"""
        for item in parse_memory_effects(out1):
            engine.write_memory(**{k: item[k] for k in
                ['memory_type', 'memory_id', 'event_type', 'effects', 'summary']})

        # Second conversation: update
        out2 = """
<memory_effects>
[{"memory_type": "user", "memory_id": "profile", "event_type": "Updated",
  "effects": [{"op": "set", "path": "framework", "value": "Next.js"},
              {"op": "set", "path": "styling", "value": "Tailwind"}],
  "summary": "Frontend dev, Next.js + Tailwind"}]
</memory_effects>
"""
        for item in parse_memory_effects(out2):
            engine.write_memory(**{k: item[k] for k in
                ['memory_type', 'memory_id', 'event_type', 'effects', 'summary']})

        snap = engine.get_memory('user', 'profile')
        assert snap['data']['role'] == 'frontend dev'  # 保留
        assert snap['data']['framework'] == 'Next.js'  # 更新
        assert snap['data']['styling'] == 'Tailwind'    # 新增


# ============================================================
# XV. 性能基准
#     确保在合理数据量下性能可接受
# ============================================================

class TestPerformance:
    """性能基准 — 确保不会在真实使用量下变慢"""

    def test_100_memories_header_generation(self, engine):
        """100 条 memory 时 header 生成仍然快速"""
        import time
        for i in range(100):
            mtype = ['user', 'feedback', 'project', 'reference'][i % 4]
            engine.write_memory(
                memory_type=mtype,
                memory_id=f'item-{i}',
                event_type='Created',
                effects=[{'op': 'set', 'path': 'content', 'value': f'Memory item {i}'}],
                summary=f'Summary of item {i}',
            )

        start = time.perf_counter()
        header = engine.generate_header()
        elapsed = time.perf_counter() - start

        assert elapsed < 1.0  # 应该在 1 秒内完成
        assert len(header) > 0

    def test_rebuild_100_entities_with_10_events_each(self, engine):
        """1000 条事件的 rebuild 性能"""
        import time
        for i in range(100):
            engine.write_memory(
                memory_type='feedback',
                memory_id=f'rule-{i}',
                event_type='Created',
                effects=[{'op': 'set', 'path': 'items', 'value': []}],
                summary=f'Rule {i}',
            )
            for j in range(9):
                engine.write_memory(
                    memory_type='feedback',
                    memory_id=f'rule-{i}',
                    event_type='Updated',
                    effects=[{'op': 'append', 'path': 'items', 'value': f'v{j}'}],
                )

        start = time.perf_counter()
        count = engine.rebuild_snapshots()
        elapsed = time.perf_counter() - start

        assert count == 100
        assert elapsed < 5.0  # 5 秒内完成

        # 验证数据正确
        snap = engine.get_memory('feedback', 'rule-0')
        assert len(snap['data']['items']) == 9

    def test_search_performance_with_many_records(self, engine):
        """100 条记录的搜索性能"""
        import time
        for i in range(100):
            engine.write_memory(
                memory_type='feedback',
                memory_id=f'rule-{i}',
                event_type='Created',
                effects=[
                    {'op': 'set', 'path': 'rule',
                     'value': f'Rule {i}: Always do the right thing in context {i}'},
                ],
                summary=f'Testing rule number {i}',
            )

        start = time.perf_counter()
        results = engine.search_memories('context 42')
        elapsed = time.perf_counter() - start

        assert elapsed < 1.0
        assert len(results) >= 1


# ============================================================
# XVI. 去重和幂等性
#      验证同一 memory 被创建两次的行为
# ============================================================

class TestIdempotency:
    """验证重复操作的行为是否可预测"""

    def test_create_same_id_twice_overwrites(self, engine):
        """同一 memory_id 被 Created 两次 — 第二次覆盖第一次的数据"""
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'v1'}],
            summary='version 1',
        )
        engine.write_memory(
            memory_type='user', memory_id='profile',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'role', 'value': 'v2'}],
            summary='version 2',
        )
        snap = engine.get_memory('user', 'profile')
        assert snap['data']['role'] == 'v2'
        assert snap['summary'] == 'version 2'

        # 两条事件都保留
        history = engine.get_history('user', 'profile')
        assert len(history) == 2

    def test_archive_then_recreate(self, engine):
        """archive 后重新 create — 应该 unarchive"""
        engine.write_memory(
            memory_type='project', memory_id='alpha',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'status', 'value': 'active'}],
            summary='Project Alpha',
        )
        engine.archive_memory('project', 'alpha')

        snap = engine.get_memory('project', 'alpha')
        assert snap['archived'] is True

        # 重新创建 — 应该覆盖 archived 状态
        engine.write_memory(
            memory_type='project', memory_id='alpha',
            event_type='Created',
            effects=[{'op': 'set', 'path': 'status', 'value': 'revived'}],
            summary='Project Alpha revived',
        )
        snap = engine.get_memory('project', 'alpha')
        assert snap['archived'] is False
        assert snap['data']['status'] == 'revived'


# ============================================================
# XVII. Header 中文内容
#       验证中文内容下 header 仍然可控
# ============================================================

class TestHeaderChinese:
    """验证中文场景下 header 生成正确"""

    def test_chinese_memories_in_header(self, engine):
        """中文 memory 正确出现在 header 中"""
        engine.write_memory(
            memory_type='user', memory_id='用户画像',
            event_type='Created',
            effects=[{'op': 'set', 'path': '角色', 'value': '后端工程师'}],
            summary='后端工程师，精通Go和Python',
        )
        engine.write_memory(
            memory_type='feedback', memory_id='代码风格',
            event_type='Created',
            effects=[{'op': 'set', 'path': '规则', 'value': '使用四空格缩进'}],
            summary='代码风格：四空格缩进',
        )
        header = engine.generate_header()
        assert '后端工程师' in header
        assert '四空格缩进' in header

    def test_chinese_header_token_budget(self, engine):
        """中文内容的 token 预算控制"""
        for i in range(30):
            engine.write_memory(
                memory_type='feedback', memory_id=f'规则-{i}',
                event_type='Created',
                effects=[{'op': 'set', 'path': '内容', 'value': f'这是第{i}条非常详细的代码规范' * 5}],
                summary=f'代码规范第{i}条：包含很多详细的要求和说明',
            )
        header = engine.generate_header(max_tokens=200)
        # 中文 ~2 chars/token, 200 tokens ~400 chars, 给 3x 余量
        assert len(header) < 1200
