#!/usr/bin/env python3
"""Layer 3 tests: memory metadata (priority, polarity, confidence).

Real-world scenarios:
1. Core priority: therapy memories survive compaction
2. Negative polarity: rejected approaches clearly marked
3. Confidence scoring: user-stated vs AI-inferred
4. Header ordering: core first, ephemeral last, rejected tagged
5. Metadata persistence and update

Run: python3 -m pytest tests/test_memory_metadata.py -v
"""

import os
import sys
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from domain_memory.engine import MemoryEngine


@pytest.fixture
def engine() -> MemoryEngine:  # type: ignore[misc]
    e = MemoryEngine()
    yield e  # type: ignore[misc]
    e.close()


class TestPriority:
    """priority: core | normal | ephemeral"""

    def test_default_priority_is_normal(self, engine: MemoryEngine) -> None:
        engine.write_memory('user', 'test', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}], summary='test')
        mem = engine.get_memory('user', 'test')
        assert mem is not None
        assert mem['priority'] == 'normal'

    def test_core_priority_set_on_create(self, engine: MemoryEngine) -> None:
        engine.write_memory('user', 'identity', 'Created',
            [{'op': 'set', 'path': 'name', 'value': 'Alice'}],
            summary='Core identity', priority='core')
        mem = engine.get_memory('user', 'identity')
        assert mem is not None
        assert mem['priority'] == 'core'

    def test_priority_preserved_on_update(self, engine: MemoryEngine) -> None:
        engine.write_memory('user', 'identity', 'Created',
            [{'op': 'set', 'path': 'name', 'value': 'Alice'}],
            summary='Identity', priority='core')
        engine.write_memory('user', 'identity', 'Updated',
            [{'op': 'set', 'path': 'role', 'value': 'engineer'}],
            summary='Identity updated')
        mem = engine.get_memory('user', 'identity')
        assert mem is not None
        assert mem['priority'] == 'core'  # preserved from create
        assert mem['data']['name'] == 'Alice'

    def test_priority_can_be_changed(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'task', 'Created',
            [{'op': 'set', 'path': 'status', 'value': 'active'}],
            summary='Task', priority='normal')
        engine.write_memory('project', 'task', 'Updated',
            [{'op': 'set', 'path': 'status', 'value': 'critical'}],
            summary='Task now critical', priority='core')
        mem = engine.get_memory('project', 'task')
        assert mem is not None
        assert mem['priority'] == 'core'

    def test_header_orders_core_first(self, engine: MemoryEngine) -> None:
        """Core memories appear before normal in header regardless of recency"""
        engine.write_memory('feedback', 'ephemeral-rule', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}],
            summary='临时规则', priority='ephemeral')
        engine.write_memory('feedback', 'normal-rule', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 2}],
            summary='普通规则', priority='normal')
        engine.write_memory('feedback', 'core-rule', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 3}],
            summary='核心规则', priority='core')

        header = engine.generate_header()
        core_pos = header.find('CORE: 核心规则')
        normal_pos = header.find('普通规则')
        ephemeral_pos = header.find('临时规则')

        assert core_pos >= 0, "Core rule not found in header"
        assert normal_pos >= 0, "Normal rule not found in header"
        assert core_pos < normal_pos, "Core should appear before normal"
        assert normal_pos < ephemeral_pos, "Normal should appear before ephemeral"

    def test_therapy_core_memory_scenario(self, engine: MemoryEngine) -> None:
        """心理治疗：核心记忆不可丢失"""
        engine.write_memory('user', 'therapy-progress', 'Created',
            [{'op': 'set', 'path': 'sessions_count', 'value': 32},
             {'op': 'set', 'path': 'breakthroughs', 'value': [
                 '2025-06: 第一次谈论童年',
                 '2025-09: 认知重构成功',
             ]},
             {'op': 'set', 'path': 'coping_strategies', 'value': ['正念呼吸', '情绪日记']}],
            summary='治疗进展：32 次会话，2 次突破', priority='core')

        for i in range(50):
            engine.write_memory('project', f'chat-{i}', 'Created',
                [{'op': 'set', 'path': 'topic', 'value': f'日常对话 {i}'}],
                summary=f'日常对话 {i}', priority='ephemeral')

        header = engine.generate_header(max_tokens=200)
        assert 'CORE: 治疗进展' in header


class TestPolarity:
    """polarity: positive | negative"""

    def test_default_polarity_is_positive(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'decision', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}], summary='test')
        mem = engine.get_memory('project', 'decision')
        assert mem is not None
        assert mem['polarity'] == 'positive'

    def test_negative_polarity_for_rejected(self, engine: MemoryEngine) -> None:
        """编码助手：被拒方案标记为 negative"""
        engine.write_memory('project', 'svg-approach', 'Created',
            [{'op': 'set', 'path': 'approach', 'value': 'SVG rendering'},
             {'op': 'set', 'path': 'rejected_reason', 'value': '无法表达音符语义'}],
            summary='SVG 方案（已拒绝）', polarity='negative')

        mem = engine.get_memory('project', 'svg-approach')
        assert mem is not None
        assert mem['polarity'] == 'negative'

    def test_header_marks_rejected(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'good-choice', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}],
            summary='MusicXML 方案', polarity='positive')
        engine.write_memory('project', 'bad-choice', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 2}],
            summary='SVG 方案', polarity='negative')

        header = engine.generate_header()
        assert 'REJECTED: SVG 方案' in header
        assert 'MusicXML 方案' in header
        assert 'REJECTED' not in header.replace('REJECTED: SVG 方案', 'SVG 方案')

    def test_cursor_re_suggestion_prevention(self, engine: MemoryEngine) -> None:
        """Cursor 场景：SVG 被拒后不应再建议"""
        engine.write_memory('project', 'decision-svg', 'Created',
            [{'op': 'set', 'path': 'approach', 'value': 'SVG'},
             {'op': 'set', 'path': 'status', 'value': 'rejected'},
             {'op': 'set', 'path': 'reason', 'value': '无语义表达能力'}],
            summary='SVG 音乐渲染方案（拒绝：无语义）',
            polarity='negative')
        engine.write_memory('project', 'decision-musicxml', 'Created',
            [{'op': 'set', 'path': 'approach', 'value': 'MusicXML'},
             {'op': 'set', 'path': 'status', 'value': 'approved'},
             {'op': 'link', 'path': 'supersedes',
              'value': {'memory_type': 'project', 'memory_id': 'decision-svg'}}],
            summary='MusicXML 方案（替代 SVG）', polarity='positive')

        header = engine.generate_header()
        assert 'REJECTED' in header
        assert 'SVG' in header
        assert 'MusicXML' in header


class TestConfidence:
    """confidence: 0.0 ~ 1.0"""

    def test_default_confidence_is_1(self, engine: MemoryEngine) -> None:
        engine.write_memory('user', 'fact', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}], summary='test')
        mem = engine.get_memory('user', 'fact')
        assert mem is not None
        assert mem['confidence'] == 1.0

    def test_low_confidence_for_inference(self, engine: MemoryEngine) -> None:
        """AI 推断出用户是高级开发者（未明确说明）"""
        engine.write_memory('user', 'inferred-level', 'Created',
            [{'op': 'set', 'path': 'level', 'value': 'senior'},
             {'op': 'set', 'path': 'basis', 'value': '代码审查风格推断'}],
            summary='推断：高级开发者', confidence=0.4)

        mem = engine.get_memory('user', 'inferred-level')
        assert mem is not None
        assert mem['confidence'] == 0.4

    def test_low_confidence_tagged_in_header(self, engine: MemoryEngine) -> None:
        engine.write_memory('user', 'stated-fact', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}],
            summary='用户明确说的', confidence=1.0)
        engine.write_memory('user', 'inferred-fact', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 2}],
            summary='AI 推断的', confidence=0.3)

        header = engine.generate_header()
        assert 'LOW-CONF: AI 推断的' in header
        # 高 confidence 的不应被标记
        assert 'LOW-CONF' not in header.replace('LOW-CONF: AI 推断的', 'AI 推断的')

    def test_confidence_preserved_on_update(self, engine: MemoryEngine) -> None:
        engine.write_memory('user', 'guess', 'Created',
            [{'op': 'set', 'path': 'lang', 'value': 'Python'}],
            summary='guess', confidence=0.3)
        engine.write_memory('user', 'guess', 'Updated',
            [{'op': 'set', 'path': 'confirmed', 'value': True}],
            summary='confirmed')
        mem = engine.get_memory('user', 'guess')
        assert mem is not None
        assert mem['confidence'] == 0.3  # preserved

    def test_confidence_upgrade(self, engine: MemoryEngine) -> None:
        """AI 推断 → 用户确认 → confidence 提升"""
        engine.write_memory('user', 'skill', 'Created',
            [{'op': 'set', 'path': 'lang', 'value': 'Rust'}],
            summary='推断会 Rust', confidence=0.3)

        engine.write_memory('user', 'skill', 'Updated',
            [{'op': 'set', 'path': 'confirmed', 'value': True}],
            summary='确认会 Rust', confidence=1.0)

        mem = engine.get_memory('user', 'skill')
        assert mem is not None
        assert mem['confidence'] == 1.0


class TestCombinedMetadata:
    """组合测试：priority + polarity + confidence 同时工作"""

    def test_core_negative_in_header(self, engine: MemoryEngine) -> None:
        """核心的否定知识：绝对禁止的操作"""
        engine.write_memory('feedback', 'never-do-this', 'Created',
            [{'op': 'set', 'path': 'rule', 'value': '永远不要 DROP TABLE'}],
            summary='禁令：不可 DROP TABLE',
            priority='core', polarity='negative', confidence=1.0)

        header = engine.generate_header()
        assert 'REJECTED|CORE: 禁令' in header

    def test_full_metadata_in_get_memory(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'full-meta', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}],
            summary='full metadata test',
            priority='core', polarity='negative', confidence=0.8)

        mem = engine.get_memory('project', 'full-meta')
        assert mem is not None
        assert mem['priority'] == 'core'
        assert mem['polarity'] == 'negative'
        assert mem['confidence'] == 0.8

    def test_metadata_via_effects_format(self, engine: MemoryEngine) -> None:
        """LLM output 中的元数据字段透传"""
        from domain_memory.parser import parse_memory_effects

        llm_output = '''<memory_effects>
[{"memory_type":"project","memory_id":"rejected-svn",
  "event_type":"Created",
  "effects":[{"op":"set","path":"tool","value":"SVN"}],
  "summary":"SVN rejected: too slow",
  "priority":"normal",
  "polarity":"negative",
  "confidence":1.0}]
</memory_effects>'''

        parsed = parse_memory_effects(llm_output)
        assert len(parsed) == 1
        item = parsed[0]

        engine.write_memory(
            memory_type=item['memory_type'],
            memory_id=item['memory_id'],
            event_type=item['event_type'],
            effects=item['effects'],
            summary=item.get('summary'),
            priority=item.get('priority'),
            polarity=item.get('polarity'),
            confidence=item.get('confidence'),
        )

        mem = engine.get_memory('project', 'rejected-svn')
        assert mem is not None
        assert mem['polarity'] == 'negative'

    def test_rebuild_resets_metadata_to_defaults(self, engine: MemoryEngine) -> None:
        """rebuild 后元数据恢复为默认值（已知限制，同 summary）"""
        engine.write_memory('user', 'meta-test', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}],
            summary='test', priority='core', polarity='negative', confidence=0.5)

        engine.rebuild_snapshots()

        mem = engine.get_memory('user', 'meta-test')
        assert mem is not None
        assert mem['data'] == {'x': 1}  # data preserved
        assert mem['priority'] == 'normal'  # reset to default
        assert mem['polarity'] == 'positive'  # reset to default
        assert mem['confidence'] == 1.0  # reset to default
