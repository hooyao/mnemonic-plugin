#!/usr/bin/env python3
"""Hard memory scenarios that differentiate real memory systems from toy demos.

Each test simulates a realistic multi-turn, multi-session pattern that
exposes fundamental weaknesses in agent memory architectures.

Run: python3 -m pytest tests/test_memory_hard_scenarios.py -v
"""

import json
import os
import sys
import time
from typing import Any

import pytest

# Add plugin to path
PLUGIN_DIR = os.path.join(os.path.dirname(__file__), '..')
sys.path.insert(0, PLUGIN_DIR)

from domain_memory.engine import MemoryEngine
from domain_memory.parser import parse_memory_effects


@pytest.fixture
def engine() -> MemoryEngine:  # type: ignore[misc]
    e = MemoryEngine()  # in-memory DB
    yield e  # type: ignore[misc]
    e.close()


# ════════════════════════════════════════════════════════════
# 1. 矛盾覆盖 (Contradiction Resolution)
#    用户先说 A，后说 not-A。系统应该保留最新状态，
#    但审计链应该能回答"什么时候变的"。
# ════════════════════════════════════════════════════════════

class TestContradictionResolution:
    """矛盾信息的处理 — 最常见的真实场景"""

    def test_simple_override(self, engine: MemoryEngine) -> None:
        """Session 1: "我用 vim"  →  Session 5: "我换 neovim 了"
        预期：当前状态是 neovim，但历史能追溯到 vim"""
        engine.write_memory('user', 'editor-pref', 'Created',
            [{'op': 'set', 'path': 'editor', 'value': 'vim'}],
            summary='编辑器偏好：vim', source='session-1')

        engine.write_memory('user', 'editor-pref', 'Updated',
            [{'op': 'set', 'path': 'editor', 'value': 'neovim'}],
            summary='编辑器偏好：neovim（从 vim 迁移）', source='session-5')

        # 当前状态
        mem = engine.get_memory('user', 'editor-pref')
        assert mem is not None
        assert mem['data']['editor'] == 'neovim'

        # 审计链：能回答"什么时候从 vim 换的"
        history = engine.get_history('user', 'editor-pref')
        assert len(history) == 2
        assert history[0]['source'] == 'session-1'
        assert history[1]['source'] == 'session-5'
        # 从 effects 可以重建变化路径
        first_val = history[0]['effects'][0]['value']
        second_val = history[1]['effects'][0]['value']
        assert first_val == 'vim'
        assert second_val == 'neovim'

    def test_partial_contradiction(self, engine: MemoryEngine) -> None:
        """Session 1: "我是前端，用 React + TypeScript"
        Session 3: "React 不用了，换 Vue 了，但 TypeScript 还是用"
        预期：framework=Vue, language=TypeScript（部分更新不丢无关字段）"""
        engine.write_memory('user', 'tech-stack', 'Created',
            [{'op': 'set', 'path': 'role', 'value': 'frontend'},
             {'op': 'set', 'path': 'framework', 'value': 'React'},
             {'op': 'set', 'path': 'language', 'value': 'TypeScript'}],
            summary='前端开发，React + TypeScript', source='s1')

        engine.write_memory('user', 'tech-stack', 'Updated',
            [{'op': 'set', 'path': 'framework', 'value': 'Vue'}],
            summary='前端开发，Vue + TypeScript（从 React 迁移）', source='s3')

        mem = engine.get_memory('user', 'tech-stack')
        assert mem is not None
        assert mem['data']['framework'] == 'Vue'        # 更新了
        assert mem['data']['language'] == 'TypeScript'   # 保留了
        assert mem['data']['role'] == 'frontend'         # 保留了

    def test_list_contradiction_append_then_remove(self, engine: MemoryEngine) -> None:
        """Session 1: "我们团队有 Alice, Bob, Charlie"
        Session 4: "Alice 离职了，Dave 加入了"
        预期：[Bob, Charlie, Dave]"""
        engine.write_memory('project', 'team', 'Created',
            [{'op': 'set', 'path': 'members', 'value': ['Alice', 'Bob', 'Charlie']}],
            summary='团队成员：Alice, Bob, Charlie', source='s1')

        engine.write_memory('project', 'team', 'Updated',
            [{'op': 'remove', 'path': 'members', 'value': 'Alice'},
             {'op': 'append', 'path': 'members', 'value': 'Dave'}],
            summary='团队变更：Alice 离职，Dave 加入', source='s4')

        mem = engine.get_memory('project', 'team')
        assert mem is not None
        assert mem['data']['members'] == ['Bob', 'Charlie', 'Dave']


# ════════════════════════════════════════════════════════════
# 2. 隐式反馈 vs 显式反馈
#    用户没有说"记住"，但行为暗示应该持久化。
#    这测试的是 effects 设计是否支持不同来源的反馈。
# ════════════════════════════════════════════════════════════

class TestImplicitFeedback:
    """隐式反馈 — 用户不说"记住"但信息应持久化"""

    def test_behavioral_correction_persists(self, engine: MemoryEngine) -> None:
        """用户说"别加注释"→ 应该作为 feedback 持久化
        下次对话 header 里应该看到这条规则"""
        # LLM 识别出隐式反馈并生成 effects
        llm_output = (
            "好的，以后不加注释了。\n\n"
            "<memory_effects>\n"
            '[{"memory_type":"feedback","memory_id":"code-comments",'
            '"event_type":"Created",'
            '"effects":[{"op":"set","path":"rule","value":"不要给代码加注释"},'
            '{"op":"set","path":"reason","value":"用户明确拒绝，认为代码应自解释"}],'
            '"summary":"禁止：不要给代码加注释"}]\n'
            "</memory_effects>"
        )
        effects = parse_memory_effects(llm_output)
        assert len(effects) == 1

        for item in effects:
            engine.write_memory(
                memory_type=item['memory_type'],
                memory_id=item['memory_id'],
                event_type=item['event_type'],
                effects=item['effects'],
                summary=item.get('summary'),
                source='session-implicit',
            )

        # 下次对话的 header 应该包含这条规则
        header = engine.generate_header()
        assert '注释' in header or 'comments' in header

    def test_multiple_feedback_accumulates(self, engine: MemoryEngine) -> None:
        """多次隐式反馈应该累积，不互相覆盖"""
        engine.write_memory('feedback', 'code-style', 'Created',
            [{'op': 'set', 'path': 'no_comments', 'value': True}],
            summary='不加注释', source='s1')

        engine.write_memory('feedback', 'code-style', 'Updated',
            [{'op': 'set', 'path': 'no_trailing_summary', 'value': True}],
            summary='不加注释；回复末尾不要总结', source='s3')

        engine.write_memory('feedback', 'code-style', 'Updated',
            [{'op': 'set', 'path': 'prefer_functional', 'value': True}],
            summary='不加注释；不总结；偏好函数式', source='s7')

        mem = engine.get_memory('feedback', 'code-style')
        assert mem is not None
        # 三条规则都在
        assert mem['data']['no_comments'] is True
        assert mem['data']['no_trailing_summary'] is True
        assert mem['data']['prefer_functional'] is True


# ════════════════════════════════════════════════════════════
# 3. 时效衰减 (Temporal Staleness)
#    旧信息过时后，应该能被归档或被新信息覆盖。
#    关键：归档后审计链仍在，重新激活也可能。
# ════════════════════════════════════════════════════════════

class TestTemporalStaleness:
    """时效性 — 信息过期后如何处理"""

    def test_project_context_obsolescence(self, engine: MemoryEngine) -> None:
        """3 月在做 Project Alpha → 6 月换到 Project Beta
        Alpha 应该归档，Beta 成为活跃"""
        engine.write_memory('project', 'current-work', 'Created',
            [{'op': 'set', 'path': 'project', 'value': 'Alpha'},
             {'op': 'set', 'path': 'started', 'value': '2026-03'}],
            summary='当前项目：Alpha', source='march-session')

        # 6 月：项目切换
        engine.archive_memory('project', 'current-work', source='june-session')
        engine.write_memory('project', 'current-work-beta', 'Created',
            [{'op': 'set', 'path': 'project', 'value': 'Beta'},
             {'op': 'set', 'path': 'started', 'value': '2026-06'}],
            summary='当前项目：Beta', source='june-session')

        # Header 不应提 Alpha
        header = engine.generate_header()
        assert 'Alpha' not in header
        assert 'Beta' in header

        # 但 Alpha 的审计链还在
        old = engine.get_memory('project', 'current-work')
        assert old is not None
        assert old['archived'] is True

    def test_archived_then_revived(self, engine: MemoryEngine) -> None:
        """归档的项目重新激活 — 模拟"又回去做 Alpha 了" """
        engine.write_memory('project', 'alpha', 'Created',
            [{'op': 'set', 'path': 'status', 'value': 'active'}],
            summary='Project Alpha', source='s1')
        engine.archive_memory('project', 'alpha', source='s5')

        # 重新激活
        engine.write_memory('project', 'alpha', 'Updated',
            [{'op': 'set', 'path': 'status', 'value': 'resumed'},
             {'op': 'set', 'path': 'resumed_at', 'value': '2026-09'}],
            summary='Project Alpha 重新启动', source='s10')

        mem = engine.get_memory('project', 'alpha')
        assert mem is not None
        assert mem['archived'] is False
        assert mem['data']['status'] == 'resumed'

        # 事件链完整：Created → Archived → Updated(resumed)
        history = engine.get_history('project', 'alpha')
        assert len(history) == 3
        assert [h['event_type'] for h in history] == ['Created', 'Archived', 'Updated']


# ════════════════════════════════════════════════════════════
# 4. 粒度冲突 (Granularity Conflicts)
#    全局偏好 vs 项目/场景级偏好
#    关键：同一 path 不同 scope 的记忆不能互相污染
# ════════════════════════════════════════════════════════════

class TestGranularityConflicts:
    """全局 vs 局部偏好冲突"""

    def test_global_vs_project_preference(self, engine: MemoryEngine) -> None:
        """全局：喜欢 Python。当前项目：必须用 Go。
        两条记忆应共存，header 都显示"""
        engine.write_memory('user', 'global-prefs', 'Created',
            [{'op': 'set', 'path': 'favorite_lang', 'value': 'Python'}],
            summary='全局偏好：Python', source='s1')

        engine.write_memory('project', 'backend-rewrite', 'Created',
            [{'op': 'set', 'path': 'language', 'value': 'Go'},
             {'op': 'set', 'path': 'reason', 'value': '团队规范要求'}],
            summary='后端重写项目：必须用 Go', source='s1')

        header = engine.generate_header()
        # 两条都在 — 由 LLM 在对话中判断优先级
        assert 'Python' in header
        assert 'Go' in header

    def test_temporary_override_pattern(self, engine: MemoryEngine) -> None:
        """全局：写测试用 pytest。临时：这个 PR 跳过测试。
        临时规则应该是独立记忆，可以独立归档"""
        engine.write_memory('feedback', 'testing-rule', 'Created',
            [{'op': 'set', 'path': 'framework', 'value': 'pytest'},
             {'op': 'set', 'path': 'always_write_tests', 'value': True}],
            summary='始终用 pytest 写测试', source='s1')

        engine.write_memory('feedback', 'testing-temp-skip', 'Created',
            [{'op': 'set', 'path': 'skip_tests', 'value': True},
             {'op': 'set', 'path': 'scope', 'value': 'PR-1234'},
             {'op': 'set', 'path': 'reason', 'value': '紧急热修复'}],
            summary='临时：PR-1234 跳过测试（紧急热修复）', source='s5')

        # PR 合并后归档临时规则
        engine.archive_memory('feedback', 'testing-temp-skip', source='s6')

        # 全局规则不受影响
        mem = engine.get_memory('feedback', 'testing-rule')
        assert mem is not None
        assert mem['data']['always_write_tests'] is True
        assert mem['archived'] is False

        # 临时规则已归档
        temp = engine.get_memory('feedback', 'testing-temp-skip')
        assert temp is not None
        assert temp['archived'] is True


# ════════════════════════════════════════════════════════════
# 5. 级联失效 (Cascade Invalidation)
#    一个大决策导致多个关联记忆过期。
#    我们的系统没有自动级联 — 测试手动级联的可行性。
# ════════════════════════════════════════════════════════════

class TestCascadeInvalidation:
    """大决策导致多个记忆过期的场景"""

    def test_arch_decision_invalidates_related(self, engine: MemoryEngine) -> None:
        """决定从 REST 迁移到 gRPC → API 规范、测试策略、部署流程全部过期"""
        # 建立关联记忆
        engine.write_memory('project', 'api-spec', 'Created',
            [{'op': 'set', 'path': 'protocol', 'value': 'REST'},
             {'op': 'set', 'path': 'format', 'value': 'JSON'}],
            summary='API 规范：REST + JSON', source='s1')

        engine.write_memory('project', 'test-strategy', 'Created',
            [{'op': 'set', 'path': 'api_tests', 'value': 'httpx + pytest'},
             {'op': 'set', 'path': 'mock_server', 'value': 'respx'}],
            summary='API 测试：httpx + respx', source='s1')

        engine.write_memory('project', 'deploy-flow', 'Created',
            [{'op': 'set', 'path': 'lb', 'value': 'nginx'},
             {'op': 'set', 'path': 'protocol', 'value': 'HTTP/1.1'}],
            summary='部署：nginx + HTTP/1.1', source='s1')

        # 大决策：迁移到 gRPC
        # 手动级联更新（LLM 应该识别出需要更新哪些）
        engine.write_memory('project', 'api-spec', 'Updated',
            [{'op': 'set', 'path': 'protocol', 'value': 'gRPC'},
             {'op': 'set', 'path': 'format', 'value': 'protobuf'}],
            summary='API 规范：gRPC + protobuf（从 REST 迁移）', source='s10')

        engine.write_memory('project', 'test-strategy', 'Updated',
            [{'op': 'set', 'path': 'api_tests', 'value': 'grpcio-testing'},
             {'op': 'delete', 'path': 'mock_server'}],
            summary='API 测试：grpcio-testing（REST 工具已弃用）', source='s10')

        engine.write_memory('project', 'deploy-flow', 'Updated',
            [{'op': 'set', 'path': 'lb', 'value': 'envoy'},
             {'op': 'set', 'path': 'protocol', 'value': 'HTTP/2'}],
            summary='部署：envoy + HTTP/2（适配 gRPC）', source='s10')

        # 验证所有关联记忆都更新了
        api = engine.get_memory('project', 'api-spec')
        test = engine.get_memory('project', 'test-strategy')
        deploy = engine.get_memory('project', 'deploy-flow')

        assert api is not None and api['data']['protocol'] == 'gRPC'
        assert test is not None and test['data']['api_tests'] == 'grpcio-testing'
        assert 'mock_server' not in (test['data'] if test else {})
        assert deploy is not None and deploy['data']['lb'] == 'envoy'

        # 审计链能追溯：每个记忆都有 2 个事件
        for mid in ['api-spec', 'test-strategy', 'deploy-flow']:
            h = engine.get_history('project', mid)
            assert len(h) == 2, f"{mid} should have 2 events"


# ════════════════════════════════════════════════════════════
# 6. 多实体关系 (Multi-Entity Relationships)
#    "Alice from platform team decided we use gRPC"
#    涉及人 + 团队 + 决策 + 理由的关联存储
# ════════════════════════════════════════════════════════════

class TestMultiEntityRelationships:
    """跨实体关联的记忆"""

    def test_decision_with_attribution(self, engine: MemoryEngine) -> None:
        """决策带归因：谁做的、什么时候、为什么"""
        engine.write_memory('project', 'arch-decisions', 'Created',
            [{'op': 'set', 'path': 'decisions', 'value': []}],
            summary='架构决策记录', source='s1')

        engine.write_memory('project', 'arch-decisions', 'Updated',
            [{'op': 'append', 'path': 'decisions', 'value': {
                'date': '2026-03-10',
                'decision': '使用 gRPC',
                'decided_by': 'Alice (Platform Lead)',
                'reason': '跨服务性能需求',
                'status': 'approved',
            }}],
            summary='架构决策：gRPC（Alice 批准）', source='s5')

        engine.write_memory('project', 'arch-decisions', 'Updated',
            [{'op': 'append', 'path': 'decisions', 'value': {
                'date': '2026-03-15',
                'decision': '用 PostgreSQL 替换 MongoDB',
                'decided_by': 'Bob (Data Lead)',
                'reason': '事务一致性需求',
                'status': 'approved',
            }}],
            summary='架构决策：PostgreSQL 替换 MongoDB（Bob 批准）', source='s8')

        mem = engine.get_memory('project', 'arch-decisions')
        assert mem is not None
        decisions = mem['data']['decisions']
        assert len(decisions) == 2
        assert decisions[0]['decided_by'] == 'Alice (Platform Lead)'
        assert decisions[1]['decision'] == '用 PostgreSQL 替换 MongoDB'

    def test_person_role_change(self, engine: MemoryEngine) -> None:
        """人的角色变化：Alice 从 IC 升为 lead"""
        engine.write_memory('project', 'team-alice', 'Created',
            [{'op': 'set', 'path': 'name', 'value': 'Alice'},
             {'op': 'set', 'path': 'role', 'value': 'Senior Engineer'},
             {'op': 'set', 'path': 'team', 'value': 'Platform'}],
            summary='Alice: Platform 团队高级工程师', source='s1')

        engine.write_memory('project', 'team-alice', 'Updated',
            [{'op': 'set', 'path': 'role', 'value': 'Tech Lead'},
             {'op': 'set', 'path': 'promoted_at', 'value': '2026-06'}],
            summary='Alice: Platform Tech Lead（6月晋升）', source='s20')

        mem = engine.get_memory('project', 'team-alice')
        assert mem is not None
        assert mem['data']['role'] == 'Tech Lead'
        assert mem['data']['name'] == 'Alice'  # 不变
        assert mem['data']['team'] == 'Platform'  # 不变


# ════════════════════════════════════════════════════════════
# 7. 检索噪声 (Retrieval Noise / Header Budget)
#    50 条记忆时 header 是否还能在 token 预算内
#    且最相关的排在前面
# ════════════════════════════════════════════════════════════

class TestRetrievalNoise:
    """大量记忆下的 header 质量"""

    def test_header_stays_within_budget(self, engine: MemoryEngine) -> None:
        """50 条记忆，header 必须在 500 token 预算内"""
        for i in range(50):
            mtype = ['user', 'feedback', 'project', 'reference'][i % 4]
            engine.write_memory(mtype, f'item-{i}', 'Created',
                [{'op': 'set', 'path': 'data', 'value': f'Content {i} ' * 20}],
                summary=f'Summary of item {i} with enough text to be realistic',
                source=f'session-{i}')

        header = engine.generate_header(max_tokens=500)
        # 500 tokens ≈ 2000 chars (English) or 1000 chars (CJK)
        assert len(header) < 2500, f"Header too long: {len(header)} chars"
        assert len(header) > 0, "Header should not be empty"

    def test_recent_memories_prioritized(self, engine: MemoryEngine) -> None:
        """最近更新的记忆应该排在前面"""
        # 写入旧记忆
        engine.write_memory('user', 'old-pref', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 'old'}],
            summary='旧偏好', source='s1')

        # 写入更多记忆填充
        for i in range(10):
            engine.write_memory('feedback', f'rule-{i}', 'Created',
                [{'op': 'set', 'path': 'x', 'value': f'{i}'}],
                summary=f'规则 {i}', source=f's{i+2}')

        # 最后写入新记忆
        engine.write_memory('user', 'new-pref', 'Created',
            [{'op': 'set', 'path': 'x', 'value': 'new'}],
            summary='最新偏好', source='s99')

        header = engine.generate_header(max_tokens=100)
        # 在极小预算下，最新的应该出现
        # (header 按 type 分组，user 类型优先)
        assert '最新偏好' in header

    def test_archived_dont_pollute_header(self, engine: MemoryEngine) -> None:
        """50 条中 40 条归档 → header 只显示 10 条活跃的"""
        for i in range(50):
            engine.write_memory('feedback', f'rule-{i}', 'Created',
                [{'op': 'set', 'path': 'x', 'value': f'{i}'}],
                summary=f'Rule {i}', source=f's{i}')

        # 归档 40 条
        for i in range(40):
            engine.archive_memory('feedback', f'rule-{i}', source='cleanup')

        active = engine.list_memories()
        assert len(active) == 10

        header = engine.generate_header()
        # 只有 rule-40 到 rule-49 应该出现
        assert 'Rule 40' in header
        assert 'Rule 0' not in header


# ════════════════════════════════════════════════════════════
# 8. 身份演变 (Identity Evolution)
#    用户角色随时间变化：初级 → 高级，IC → 管理者
#    旧的身份标签可能误导 LLM 的回答风格
# ════════════════════════════════════════════════════════════

class TestIdentityEvolution:
    """用户身份随时间演变"""

    def test_role_promotion(self, engine: MemoryEngine) -> None:
        """初级 → 高级：summary 应该反映最新身份"""
        engine.write_memory('user', 'profile', 'Created',
            [{'op': 'set', 'path': 'role', 'value': 'junior developer'},
             {'op': 'set', 'path': 'experience', 'value': '1 year'}],
            summary='初级开发者，1年经验', source='2025-01')

        engine.write_memory('user', 'profile', 'Updated',
            [{'op': 'set', 'path': 'role', 'value': 'senior developer'},
             {'op': 'set', 'path': 'experience', 'value': '3 years'},
             {'op': 'set', 'path': 'promoted_at', 'value': '2026-01'}],
            summary='高级开发者，3年经验（2026年1月晋升）', source='2026-01')

        # Header 应该显示"高级"不是"初级"
        header = engine.generate_header()
        assert '高级' in header
        assert '初级' not in header

        # 但历史能追溯
        h = engine.get_history('user', 'profile')
        assert h[0]['effects'][0]['value'] == 'junior developer'

    def test_career_pivot(self, engine: MemoryEngine) -> None:
        """从 IC 转管理 → 旧的技术偏好可能不再相关"""
        engine.write_memory('user', 'career', 'Created',
            [{'op': 'set', 'path': 'track', 'value': 'IC'},
             {'op': 'set', 'path': 'focus', 'value': 'Rust systems programming'}],
            summary='IC 路线：Rust 系统编程', source='s1')

        engine.write_memory('user', 'career', 'Updated',
            [{'op': 'set', 'path': 'track', 'value': 'Management'},
             {'op': 'set', 'path': 'focus', 'value': 'Team building and delivery'},
             {'op': 'delete', 'path': 'tech_focus'}],
            summary='管理路线：团队建设与交付', source='s50')

        mem = engine.get_memory('user', 'career')
        assert mem is not None
        assert mem['data']['track'] == 'Management'
        header = engine.generate_header()
        assert '管理' in header or 'Management' in header


# ════════════════════════════════════════════════════════════
# 9. 跨会话上下文线索 (Cross-Session Threading)
#    用户说"之前那个 bug"→ 需要从记忆中找到
#    测试搜索和关键词匹配能力
# ════════════════════════════════════════════════════════════

class TestCrossSessionThreading:
    """跨会话的上下文关联"""

    def test_search_finds_old_context(self, engine: MemoryEngine) -> None:
        """Session 3 记录了一个 bug。Session 10 搜索"那个 auth bug" """
        engine.write_memory('project', 'bug-auth-race', 'Created',
            [{'op': 'set', 'path': 'type', 'value': 'race condition'},
             {'op': 'set', 'path': 'component', 'value': 'auth middleware'},
             {'op': 'set', 'path': 'status', 'value': 'investigating'},
             {'op': 'set', 'path': 'found_in', 'value': 'session-3'}],
            summary='Bug: auth middleware 竞态条件', source='s3')

        engine.write_memory('project', 'bug-payment-timeout', 'Created',
            [{'op': 'set', 'path': 'type', 'value': 'timeout'},
             {'op': 'set', 'path': 'component', 'value': 'payment gateway'}],
            summary='Bug: payment gateway 超时', source='s5')

        # 搜索 "auth"
        results = engine.search_memories('auth')
        assert len(results) == 1
        assert results[0]['memory_id'] == 'bug-auth-race'

        # 搜索 "竞态" (中文关键词)
        results = engine.search_memories('竞态')
        assert len(results) == 1

    def test_search_in_snapshot_data(self, engine: MemoryEngine) -> None:
        """搜索不仅匹配 summary，还匹配 snapshot_data 内部字段"""
        engine.write_memory('reference', 'api-docs', 'Created',
            [{'op': 'set', 'path': 'url', 'value': 'https://api.example.com/docs'},
             {'op': 'set', 'path': 'auth_method', 'value': 'Bearer token'},
             {'op': 'set', 'path': 'rate_limit', 'value': '100 req/min'}],
            summary='外部 API 文档链接', source='s1')

        # 搜索 snapshot_data 里的值
        results = engine.search_memories('Bearer')
        assert len(results) == 1
        assert results[0]['memory_id'] == 'api-docs'

        results = engine.search_memories('rate_limit')
        assert len(results) == 1


# ════════════════════════════════════════════════════════════
# 10. 灾难恢复 + 数据完整性
#     Snapshot 损坏后能否从 event log 完全恢复？
#     复杂 effects 链重放后数据一致吗？
# ════════════════════════════════════════════════════════════

class TestDisasterRecovery:
    """灾难恢复 — snapshot 损坏后的重建"""

    def test_complex_lifecycle_rebuild(self, engine: MemoryEngine) -> None:
        """模拟完整生命周期后重建：
        create → append x3 → remove → update → archive → revive → update
        重建后数据应与重建前完全一致"""
        engine.write_memory('project', 'lifecycle', 'Created',
            [{'op': 'set', 'path': 'tags', 'value': []},
             {'op': 'set', 'path': 'name', 'value': 'TestProject'}],
            summary='test', source='s1')

        for tag in ['python', 'fastapi', 'grpc']:
            engine.write_memory('project', 'lifecycle', 'Updated',
                [{'op': 'append', 'path': 'tags', 'value': tag}],
                source=f's-add-{tag}')

        engine.write_memory('project', 'lifecycle', 'Updated',
            [{'op': 'remove', 'path': 'tags', 'value': 'fastapi'}],
            source='s-remove')

        engine.write_memory('project', 'lifecycle', 'Updated',
            [{'op': 'set', 'path': 'status', 'value': 'paused'}],
            source='s-pause')

        engine.archive_memory('project', 'lifecycle', source='s-archive')

        engine.write_memory('project', 'lifecycle', 'Updated',
            [{'op': 'set', 'path': 'status', 'value': 'active'},
             {'op': 'append', 'path': 'tags', 'value': 'grpc-web'}],
            summary='TestProject resumed', source='s-revive')

        # 记录重建前状态
        pre = engine.get_memory('project', 'lifecycle')
        assert pre is not None
        pre_data = pre['data']

        # 重建
        engine.rebuild_snapshots()

        # 验证
        post = engine.get_memory('project', 'lifecycle')
        assert post is not None
        assert post['data'] == pre_data
        assert post['data']['tags'] == ['python', 'grpc', 'grpc-web']
        assert post['data']['status'] == 'active'
        assert post['data']['name'] == 'TestProject'
        # revive 后应该不再 archived
        assert post['archived'] is False

    def test_rebuild_with_interleaved_entities(self, engine: MemoryEngine) -> None:
        """多个实体交错写入后重建"""
        # 交错写入 3 个不同实体
        engine.write_memory('user', 'a', 'Created',
            [{'op': 'set', 'path': 'v', 'value': 1}], summary='A', source='s1')
        engine.write_memory('feedback', 'b', 'Created',
            [{'op': 'set', 'path': 'v', 'value': 2}], summary='B', source='s1')
        engine.write_memory('user', 'a', 'Updated',
            [{'op': 'set', 'path': 'v', 'value': 10}], source='s2')
        engine.write_memory('project', 'c', 'Created',
            [{'op': 'set', 'path': 'v', 'value': 3}], summary='C', source='s2')
        engine.write_memory('feedback', 'b', 'Updated',
            [{'op': 'set', 'path': 'v', 'value': 20}], source='s3')

        pre = {
            'a': engine.get_memory('user', 'a'),
            'b': engine.get_memory('feedback', 'b'),
            'c': engine.get_memory('project', 'c'),
        }

        engine.rebuild_snapshots()

        post_a = engine.get_memory('user', 'a')
        post_b = engine.get_memory('feedback', 'b')
        post_c = engine.get_memory('project', 'c')

        assert post_a is not None and post_a['data'] == pre['a']['data']  # type: ignore
        assert post_b is not None and post_b['data'] == pre['b']['data']  # type: ignore
        assert post_c is not None and post_c['data'] == pre['c']['data']  # type: ignore


# ════════════════════════════════════════════════════════════
# 11. LLM 输出鲁棒性 (Real-World LLM Output Patterns)
#     LLM 实际输出的各种奇怪格式
# ════════════════════════════════════════════════════════════

class TestRealWorldLLMOutput:
    """LLM 在野外的真实输出模式"""

    def test_effects_block_with_markdown_around(self) -> None:
        """Claude 经常在 memory_effects 前后加 markdown"""
        output = """好的，我记住了您的偏好。

以下是已保存的信息：

<memory_effects>
[{"memory_type":"user","memory_id":"prefs","event_type":"Created",
  "effects":[{"op":"set","path":"theme","value":"dark"}],
  "summary":"偏好深色主题"}]
</memory_effects>

如需修改，请随时告诉我。"""
        results = parse_memory_effects(output)
        assert len(results) == 1
        assert results[0]['effects'][0]['value'] == 'dark'

    def test_effects_with_chinese_values(self) -> None:
        """中文值在 JSON 中可能被 ensure_ascii 编码"""
        output = (
            '<memory_effects>\n'
            '[{"memory_type":"user","memory_id":"lang",'
            '"event_type":"Created",'
            '"effects":[{"op":"set","path":"preference",'
            '"value":"\\u7b80\\u4f53\\u4e2d\\u6587"}],'
            '"summary":"\\u8bed\\u8a00\\u504f\\u597d"}]\n'
            '</memory_effects>'
        )
        results = parse_memory_effects(output)
        assert len(results) == 1
        assert results[0]['effects'][0]['value'] == '简体中文'

    def test_effects_with_extra_fields_ignored(self) -> None:
        """LLM 输出了额外字段 — 不应该崩溃"""
        output = """<memory_effects>
[{"memory_type":"user","memory_id":"test","event_type":"Created",
  "effects":[{"op":"set","path":"x","value":1}],
  "summary":"test",
  "confidence":0.95,
  "reasoning":"user explicitly stated",
  "extra_nested":{"a":1}}]
</memory_effects>"""
        results = parse_memory_effects(output)
        assert len(results) == 1
        # 额外字段被保留但不影响核心逻辑
        assert results[0]['memory_id'] == 'test'

    def test_mixed_valid_and_invalid_in_one_block(self) -> None:
        """一个 block 里混合了有效和无效条目"""
        output = """<memory_effects>
[
  {"memory_type":"user","memory_id":"good","event_type":"Created",
   "effects":[{"op":"set","path":"x","value":1}],"summary":"ok"},
  {"memory_type":"user","memory_id":"bad-no-effects","event_type":"Created",
   "summary":"missing effects field"},
  {"memory_type":"user","memory_id":"bad-effects-not-list","event_type":"Created",
   "effects":"not a list","summary":"bad"},
  {"memory_type":"feedback","memory_id":"also-good","event_type":"Created",
   "effects":[{"op":"set","path":"y","value":2}],"summary":"ok2"}
]
</memory_effects>"""
        results = parse_memory_effects(output)
        # 只保留有效的 2 条
        assert len(results) == 2
        ids = [r['memory_id'] for r in results]
        assert 'good' in ids
        assert 'also-good' in ids
