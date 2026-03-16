#!/usr/bin/env python3
"""Layer 2 tests: memory links / relationship graph.

Tests use the 5 real-world scenarios from research:
1. Bicycle build (part-of)
2. Novel writing (killed-by, character relationships)
3. Sales pipeline (sequence-next, temporal state)
4. Coding decisions (supersedes, negative knowledge)
5. Education DAG (depends-on)

Run: python3 -m pytest tests/test_memory_links.py -v
"""

import os
import sys
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from domain_memory.engine import MemoryEngine
from domain_memory.parser import parse_memory_effects


@pytest.fixture
def engine() -> MemoryEngine:  # type: ignore[misc]
    e = MemoryEngine()
    yield e  # type: ignore[misc]
    e.close()


class TestBicycleBuild:
    """场景1：攒自行车 — part-of 关系 + 完备性查询"""

    def test_parts_linked_to_project(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'bicycle', 'Created',
            [{'op': 'set', 'path': 'goal', 'value': '组装公路自行车'}],
            summary='攒公路自行车')

        parts = ['shimano-groupset', 'wheels', 'brakes', 'saddle', 'pedals']
        for p in parts:
            engine.write_memory('project', p, 'Created',
                [{'op': 'set', 'path': 'status', 'value': 'acquired'},
                 {'op': 'link', 'path': 'part-of',
                  'value': {'memory_type': 'project', 'memory_id': 'bicycle'}}],
                summary=f'{p} for bicycle')

        links = engine.get_links_to('project', 'bicycle', relation='part-of')
        assert len(links) == 5
        linked_ids = {l['source_id'] for l in links}
        assert linked_ids == set(parts)

    def test_get_all_parts_via_linked_memories(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'bicycle', 'Created',
            [{'op': 'set', 'path': 'goal', 'value': '组装公路自行车'}],
            summary='攒公路自行车')

        for p in ['frame', 'wheels', 'brakes']:
            engine.write_memory('project', p, 'Created',
                [{'op': 'set', 'path': 'component', 'value': p},
                 {'op': 'link', 'path': 'part-of',
                  'value': {'memory_type': 'project', 'memory_id': 'bicycle'}}],
                summary=f'{p}')

        related = engine.get_linked_memories('project', 'bicycle')
        assert len(related) == 3
        ids = {m['memory_id'] for m in related}
        assert ids == {'frame', 'wheels', 'brakes'}

    def test_header_shows_link_annotations(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'bicycle', 'Created',
            [{'op': 'set', 'path': 'goal', 'value': '组装'}],
            summary='自行车项目')

        engine.write_memory('project', 'wheels', 'Created',
            [{'op': 'set', 'path': 'status', 'value': 'bought'},
             {'op': 'link', 'path': 'part-of',
              'value': {'memory_type': 'project', 'memory_id': 'bicycle'}}],
            summary='轮组已购')

        header = engine.generate_header()
        assert 'part-of→bicycle' in header

    def test_archive_part_cleans_links(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'bicycle', 'Created',
            [{'op': 'set', 'path': 'goal', 'value': '组装'}], summary='bike')
        engine.write_memory('project', 'old-wheels', 'Created',
            [{'op': 'link', 'path': 'part-of',
              'value': {'memory_type': 'project', 'memory_id': 'bicycle'}}],
            summary='old wheels')

        assert len(engine.get_links_to('project', 'bicycle')) == 1
        engine.archive_memory('project', 'old-wheels')
        assert len(engine.get_links_to('project', 'bicycle')) == 0


class TestNovelWriting:
    """场景2：小说写作 — 角色关系图 + 状态约束"""

    def test_character_relationships(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'char-marcus', 'Created',
            [{'op': 'set', 'path': 'name', 'value': 'Marcus'},
             {'op': 'set', 'path': 'status', 'value': 'alive'}],
            summary='Marcus: protagonist')

        engine.write_memory('project', 'char-elena', 'Created',
            [{'op': 'set', 'path': 'name', 'value': 'Elena'},
             {'op': 'set', 'path': 'status', 'value': 'alive'},
             {'op': 'link', 'path': 'sibling-of',
              'value': {'memory_type': 'project', 'memory_id': 'char-marcus'}}],
            summary='Elena: Marcus的sister')

        links = engine.get_links_from('project', 'char-elena')
        assert len(links) == 1
        assert links[0]['relation'] == 'sibling-of'
        assert links[0]['target_id'] == 'char-marcus'

    def test_killed_by_link(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'char-villain', 'Created',
            [{'op': 'set', 'path': 'name', 'value': 'Dark Lord'}],
            summary='反派')
        engine.write_memory('project', 'char-victim', 'Created',
            [{'op': 'set', 'path': 'name', 'value': 'Mentor'},
             {'op': 'set', 'path': 'status', 'value': 'alive'}],
            summary='导师')

        engine.write_memory('project', 'char-victim', 'Updated',
            [{'op': 'set', 'path': 'status', 'value': 'dead'},
             {'op': 'set', 'path': 'death_chapter', 'value': 3},
             {'op': 'link', 'path': 'killed-by',
              'value': {'memory_type': 'project', 'memory_id': 'char-villain'}}],
            summary='导师在第3章被反派杀死')

        mem = engine.get_memory('project', 'char-victim')
        assert mem is not None
        assert mem['data']['status'] == 'dead'

        links = engine.get_links_from('project', 'char-victim', 'killed-by')
        assert len(links) == 1
        assert links[0]['target_id'] == 'char-villain'

    def test_depth_2_traversal(self, engine: MemoryEngine) -> None:
        """A mentors B, B mentors C → from A, depth=2 should find C"""
        for name in ['char-a', 'char-b', 'char-c']:
            engine.write_memory('project', name, 'Created',
                [{'op': 'set', 'path': 'name', 'value': name}],
                summary=name)

        engine.add_link('project', 'char-a', 'project', 'char-b', 'mentors')
        engine.add_link('project', 'char-b', 'project', 'char-c', 'mentors')

        depth1 = engine.get_linked_memories('project', 'char-a', depth=1)
        assert len(depth1) == 1
        assert depth1[0]['memory_id'] == 'char-b'

        depth2 = engine.get_linked_memories('project', 'char-a', depth=2)
        assert len(depth2) == 2
        ids = {m['memory_id'] for m in depth2}
        assert ids == {'char-b', 'char-c'}


class TestSalesPipeline:
    """场景3：销售管线 — 时态状态链"""

    def test_prospect_to_customer_chain(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'acme-prospect', 'Created',
            [{'op': 'set', 'path': 'stage', 'value': 'prospect'},
             {'op': 'set', 'path': 'company', 'value': 'Acme Corp'}],
            summary='Acme Corp: 潜在客户', source='jan')

        engine.write_memory('project', 'acme-meeting', 'Created',
            [{'op': 'set', 'path': 'type', 'value': 'CTO meeting'},
             {'op': 'set', 'path': 'date', 'value': '2026-02'},
             {'op': 'link', 'path': 'sequence-next',
              'value': {'memory_type': 'project', 'memory_id': 'acme-prospect'}}],
            summary='Acme: CTO 会面', source='feb')

        engine.write_memory('project', 'acme-contract', 'Created',
            [{'op': 'set', 'path': 'stage', 'value': 'signed'},
             {'op': 'set', 'path': 'value', 'value': 50000},
             {'op': 'link', 'path': 'sequence-next',
              'value': {'memory_type': 'project', 'memory_id': 'acme-meeting'}}],
            summary='Acme: 签约 $50K', source='apr')

        chain = engine.get_linked_memories('project', 'acme-contract', depth=2)
        assert len(chain) == 2
        ids = {m['memory_id'] for m in chain}
        assert 'acme-meeting' in ids
        assert 'acme-prospect' in ids


class TestCodingDecisions:
    """场景4：编码决策 — supersedes（否定知识）"""

    def test_decision_supersedes_rejected(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'decision-svg', 'Created',
            [{'op': 'set', 'path': 'approach', 'value': 'SVG'},
             {'op': 'set', 'path': 'status', 'value': 'rejected'},
             {'op': 'set', 'path': 'reason', 'value': '无法表达音符语义'}],
            summary='SVG 方案被拒（无语义表达）')

        engine.write_memory('project', 'decision-musicxml', 'Created',
            [{'op': 'set', 'path': 'approach', 'value': 'MusicXML'},
             {'op': 'set', 'path': 'status', 'value': 'approved'},
             {'op': 'link', 'path': 'supersedes',
              'value': {'memory_type': 'project', 'memory_id': 'decision-svg'}}],
            summary='MusicXML 方案通过（替代 SVG）')

        links = engine.get_links_from('project', 'decision-musicxml', 'supersedes')
        assert len(links) == 1
        assert links[0]['target_id'] == 'decision-svg'

        superseded = engine.get_memory('project', 'decision-svg')
        assert superseded is not None
        assert superseded['data']['status'] == 'rejected'

    def test_unlink_when_decision_reverted(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'old-api', 'Created',
            [{'op': 'set', 'path': 'api', 'value': 'REST'}], summary='REST API')
        engine.write_memory('project', 'new-api', 'Created',
            [{'op': 'set', 'path': 'api', 'value': 'gRPC'},
             {'op': 'link', 'path': 'supersedes',
              'value': {'memory_type': 'project', 'memory_id': 'old-api'}}],
            summary='gRPC replaces REST')

        assert len(engine.get_links_from('project', 'new-api')) == 1

        engine.write_memory('project', 'new-api', 'Updated',
            [{'op': 'set', 'path': 'api', 'value': 'REST'},
             {'op': 'set', 'path': 'note', 'value': 'reverted to REST'},
             {'op': 'unlink', 'path': 'supersedes',
              'value': {'memory_type': 'project', 'memory_id': 'old-api'}}],
            summary='Reverted to REST')

        assert len(engine.get_links_from('project', 'new-api')) == 0


class TestEducationDAG:
    """场景5：教育知识图谱 — depends-on DAG"""

    def test_prerequisite_chain(self, engine: MemoryEngine) -> None:
        topics = [
            ('multiplication', []),
            ('factoring', ['multiplication']),
            ('equations', ['multiplication']),
            ('algebra', ['factoring', 'equations']),
            ('calculus', ['algebra']),
        ]
        for topic, deps in topics:
            effects: list[dict[str, Any]] = [
                {'op': 'set', 'path': 'mastered', 'value': False},
            ]
            for dep in deps:
                effects.append({
                    'op': 'link', 'path': 'depends-on',
                    'value': {'memory_type': 'reference', 'memory_id': dep},
                })
            engine.write_memory('reference', topic, 'Created',
                effects, summary=f'Topic: {topic}')

        calc_deps = engine.get_links_from('reference', 'calculus', 'depends-on')
        assert len(calc_deps) == 1
        assert calc_deps[0]['target_id'] == 'algebra'

        algebra_deps = engine.get_links_from('reference', 'algebra', 'depends-on')
        assert len(algebra_deps) == 2
        dep_ids = {d['target_id'] for d in algebra_deps}
        assert dep_ids == {'factoring', 'equations'}

    def test_full_prerequisite_tree(self, engine: MemoryEngine) -> None:
        for t in ['mult', 'factor', 'eq', 'algebra', 'calc']:
            engine.write_memory('reference', t, 'Created',
                [{'op': 'set', 'path': 'topic', 'value': t}], summary=t)

        engine.add_link('reference', 'factor', 'reference', 'mult', 'depends-on')
        engine.add_link('reference', 'eq', 'reference', 'mult', 'depends-on')
        engine.add_link('reference', 'algebra', 'reference', 'factor', 'depends-on')
        engine.add_link('reference', 'algebra', 'reference', 'eq', 'depends-on')
        engine.add_link('reference', 'calc', 'reference', 'algebra', 'depends-on')

        all_prereqs = engine.get_linked_memories('reference', 'calc', depth=3)
        ids = {m['memory_id'] for m in all_prereqs}
        assert ids == {'algebra', 'factor', 'eq', 'mult'}


class TestRebuildWithLinks:
    """重建测试：links 从 event log 正确恢复"""

    def test_rebuild_preserves_links(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'parent', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 1}], summary='parent')
        engine.write_memory('project', 'child', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 2},
             {'op': 'link', 'path': 'part-of',
              'value': {'memory_type': 'project', 'memory_id': 'parent'}}],
            summary='child')

        links_before = engine.get_links_from('project', 'child')
        assert len(links_before) == 1

        engine.rebuild_snapshots()

        links_after = engine.get_links_from('project', 'child')
        assert len(links_after) == 1
        assert links_after[0]['relation'] == 'part-of'
        assert links_after[0]['target_id'] == 'parent'

    def test_rebuild_with_unlink(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'a', 'Created',
            [{'op': 'set', 'path': 'v', 'value': 1},
             {'op': 'link', 'path': 'rel',
              'value': {'memory_type': 'project', 'memory_id': 'b'}}],
            summary='a')
        engine.write_memory('project', 'b', 'Created',
            [{'op': 'set', 'path': 'v', 'value': 2}], summary='b')
        engine.write_memory('project', 'a', 'Updated',
            [{'op': 'unlink', 'path': 'rel',
              'value': {'memory_type': 'project', 'memory_id': 'b'}}])

        assert len(engine.get_links_from('project', 'a')) == 0

        engine.rebuild_snapshots()

        assert len(engine.get_links_from('project', 'a')) == 0


class TestLLMEffectsIntegration:
    """LLM output → parser → engine with link effects"""

    def test_parsed_link_effects(self, engine: MemoryEngine) -> None:
        engine.write_memory('project', 'bicycle', 'Created',
            [{'op': 'set', 'path': 'goal', 'value': 'build bike'}],
            summary='bike project')

        llm_output = '''Got it, recording the wheel purchase.

<memory_effects>
[{"memory_type":"project","memory_id":"wheels","event_type":"Created",
  "effects":[
    {"op":"set","path":"component","value":"Fulcrum Racing 5"},
    {"op":"set","path":"price","value":800},
    {"op":"link","path":"part-of","value":{"memory_type":"project","memory_id":"bicycle"}}
  ],
  "summary":"Fulcrum Racing 5 wheels for bicycle build"}]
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
        )

        links = engine.get_links_from('project', 'wheels', 'part-of')
        assert len(links) == 1
        assert links[0]['target_id'] == 'bicycle'

        mem = engine.get_memory('project', 'wheels')
        assert mem is not None
        assert mem['data']['component'] == 'Fulcrum Racing 5'
        assert mem['data']['price'] == 800
