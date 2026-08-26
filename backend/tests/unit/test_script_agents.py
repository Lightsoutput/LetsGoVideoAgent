import re
from itertools import pairwise

import pytest

from lets_go_video_agent.agents.roles.script_agents import (
    ScriptBriefPlanner,
    ScriptReviewer,
    ScriptWriter,
    minimum_spoken_characters,
    resolve_skill_characters,
    spoken_character_count,
)
from lets_go_video_agent.agents.roles.skill_builder import SkillBuilderAgent, SkillSampleProfile
from lets_go_video_agent.application.script_studio import ScriptStudioError, ScriptStudioService
from lets_go_video_agent.domain.script import ScriptBlock, ScriptBrief
from lets_go_video_agent.domain.skill import (
    Skill,
    SkillStatus,
    SkillValidationReport,
    SkillVersion,
)
from lets_go_video_agent.fixtures import DEMO_VIDEO_ID
from lets_go_video_agent.infrastructure.memory import InMemoryStore


def story_skill_content():
    _, _, content, _ = SkillBuilderAgent._fallback(
        samples=[SkillSampleProfile(video_id=str(DEMO_VIDEO_ID), title="Zc 的朋友日常")],
        user_goal="提炼固定人物、故事推进和口语规律",
        display_name="人物故事",
    )
    content.category_profile.recurring_characters = ["Zc", "海哥", "南山"]
    content.category_profile.character_relationships = ["Zc、海哥、南山是固定朋友组合"]
    content.category_essence.visual_signature = ["人物动作与环境反应交替出现"]
    return content


def story_brief(duration: int = 180) -> ScriptBrief:
    return ScriptBrief(
        target_duration_seconds=duration,
        goal="讲一个有反转的朋友故事",
        audience="泛兴趣用户",
        tone="轻松自然",
        format="角色对白 + 分镜",
        creativity="balanced",
    )


def test_character_resolution_replaces_every_generic_friend_reference() -> None:
    resolved, roster = resolve_skill_characters(
        "Zc和朋友去海边，朋友不会游泳，Zc决定教朋友游泳",
        story_skill_content(),
    )

    assert roster == ["Zc", "海哥", "南山"]
    assert "朋友" not in resolved
    assert resolved.count("海哥、南山") == 3


def test_dialogue_sanitizer_removes_style_plot_and_revision_metadata() -> None:
    failed_output = """Zc：围绕“Zc和海哥、南山去海边玩”，三人来到海边并开始学游泳。
海哥：按第一人称“我”叙述，口语化极强，带感叹词、自嘲的表达方式回应，并把冲突推进到下一步。
Zc：原本以为事情到这里结束，没想到海浪突然又大了起来。
Zc：本版按修改意见处理：太短了，再加长一点。"""

    cleaned = ScriptWriter._dialogue_text(
        failed_output,
        story_skill_content(),
        "Zc和海哥、南山去海边玩",
        instruction="太短了，再加长一点",
    )

    assert cleaned == ""


def test_dialogue_sanitizer_keeps_natural_short_lines_and_rejects_hidden_metadata() -> None:
    skill = story_skill_content()
    natural = ScriptWriter._dialogue_text(
        "Zc：这一版我已经调整好了，咱们现在下水吧。\n南山：好。\nZc：海哥看着我干嘛？",
        skill,
        "Zc和南山去海边",
        instruction="让结尾更好一点",
    )

    assert natural == (
        "Zc：这一版我已经调整好了，咱们现在下水吧。\n"
        "南山：好。\n"
        "Zc：海哥看着我干嘛？"
    )
    for invalid in (
        "编剧：我们现在下水吧。",
        "Zc：按照你刚才说的要求，我把这一段再多写一些。",
        "Zc：Zc戴上泳镜，海哥站在旁边看着他。",
    ):
        assert ScriptWriter._dialogue_text(
            invalid,
            skill,
            "Zc和海哥、南山去海边",
            instruction="让这一段再多写一些",
        ) == ""


def test_fallback_generates_dense_natural_multishot_dialogue() -> None:
    skill = story_skill_content()
    brief = story_brief()
    idea, _ = resolve_skill_characters(
        "Zc和朋友去海边玩，朋友不会游泳，Zc决定教朋友游泳",
        skill,
    )
    outline = ScriptBriefPlanner._fallback(idea, brief, skill)

    blocks = ScriptWriter._fallback(idea, brief, outline, skill, "太短了，再加长一点")

    assert len(blocks) > len(outline)
    assert blocks[0].start_seconds == 0
    assert blocks[-1].end_seconds == brief.target_duration_seconds
    assert all(
        current.start_seconds == previous.end_seconds for previous, current in pairwise(blocks)
    )
    assert {item.outline_section_index for item in blocks} == {item.index for item in outline}
    for block in blocks:
        assert spoken_character_count(block.narration_or_dialogue) >= minimum_spoken_characters(
            block.end_seconds - block.start_seconds
        )
        assert "太短了" not in block.narration_or_dialogue
        assert "修改意见" not in block.narration_or_dialogue
        assert "表达方式回应" not in block.narration_or_dialogue
        assert "这件事从" not in block.narration_or_dialogue
        assert "你说的是" not in block.narration_or_dialogue
        assert all(
            re.fullmatch(r"(?:[A-Za-z][A-Za-z0-9_-]{0,11}|[\u4e00-\u9fff]{1,8})：\S.+", line)
            for line in block.narration_or_dialogue.splitlines()
        )
    complete_dialogue = "\n".join(item.narration_or_dialogue for item in blocks)
    assert "你抱着泳圈站那么远干什么" in complete_dialogue
    assert "我说的是我特别喜欢看别人游，没说我自己会" in complete_dialogue
    assert "固定人物" not in complete_dialogue
    assert "剧情" not in complete_dialogue


def test_legacy_summary_shaped_dialogue_is_rewritten_as_spoken_lines() -> None:
    skill = story_skill_content()
    outline = ScriptBriefPlanner._fallback(
        "Zc和海哥、南山在海边玩，有人不会游泳",
        story_brief(),
        skill,
    )

    repaired = ScriptWriter.normalize_or_repair_dialogue(
        text=(
            "Zc：先等一下，这件事从Zc和海哥、南山在海边玩开始就有点不对。\n"
            "海哥：你说的是大家来到海边吧？可那个细节不一样。"
        ),
        skill=skill,
        idea="Zc和海哥、南山在海边玩，有人不会游泳",
        section=outline[0],
        block_index=1,
        duration=20,
        creativity="creative",
    )

    assert "这件事从" not in repaired
    assert "你说的是" not in repaired
    assert "Zc：海哥，你抱着泳圈站那么远干什么？过来啊。" in repaired
    assert all("：" in line for line in repaired.splitlines())


@pytest.mark.asyncio
async def test_planner_revise_applies_notes_without_copying_them() -> None:
    skill = story_skill_content()
    brief = story_brief()
    outline = ScriptBriefPlanner._fallback("Zc和海哥、南山去海边学游泳", brief, skill)
    outline[0].user_note = "冲突更早出现"
    original_purpose = outline[0].purpose

    revised = await ScriptBriefPlanner().revise(
        idea="Zc和海哥、南山去海边学游泳",
        brief=brief,
        outline=outline,
        skill=skill,
        trace_id="test-trace",
        instruction="角色关系要落到具体台词",
    )

    serialized = "\n".join(
        value
        for item in revised
        for value in [item.title, item.purpose, *item.key_points, item.user_note]
    )
    assert revised[0].purpose != original_purpose
    assert all(not item.user_note for item in revised)
    assert "冲突更早出现" not in serialized
    assert "角色关系要落到具体台词" not in serialized
    assert "Zc、海哥、南山" in serialized
    assert sum(item.estimated_seconds for item in revised) == brief.target_duration_seconds


@pytest.mark.asyncio
async def test_planner_revise_targets_only_the_named_section() -> None:
    skill = story_skill_content()
    brief = story_brief()
    outline = ScriptBriefPlanner._fallback("Zc和海哥、南山去海边学游泳", brief, skill)
    original_seconds = [item.estimated_seconds for item in outline]
    original_first_points = list(outline[0].key_points)

    revised = await ScriptBriefPlanner().revise(
        idea="Zc和海哥、南山去海边学游泳",
        brief=brief,
        outline=outline,
        skill=skill,
        trace_id="test-targeted-revision",
        instruction="第二段太短，加长一点",
    )

    assert revised[1].estimated_seconds > original_seconds[1]
    assert revised[0].key_points == original_first_points
    assert len(revised[1].key_points) > len(outline[1].key_points)
    assert sum(item.estimated_seconds for item in revised) == brief.target_duration_seconds


def test_duration_fitting_always_preserves_exact_target() -> None:
    sections = [
        ScriptBriefPlanner._fallback("测试", story_brief(180), story_skill_content())[0]
        .model_copy(update={"index": index, "estimated_seconds": 1000 if index == 1 else 1})
        for index in range(1, 13)
    ]

    ScriptBriefPlanner._fit_duration(sections, 15)

    assert sum(item.estimated_seconds for item in sections) == 15
    assert all(item.estimated_seconds >= 1 for item in sections)


def test_reviewer_rejects_fake_duration_and_broken_timeline() -> None:
    skill = story_skill_content()
    brief = story_brief()
    blocks = [
        ScriptBlock(
            index=1,
            outline_section_index=1,
            title="开场",
            purpose="建立问题",
            start_seconds=5,
            end_seconds=100,
            narration_or_dialogue="Zc：走吧。",
            visual_direction="人物走进画面",
        ),
        ScriptBlock(
            index=2,
            outline_section_index=1,
            title="继续",
            purpose="推进问题",
            start_seconds=90,
            end_seconds=190,
            narration_or_dialogue="南山：好。",
            visual_direction="切人物反应",
        ),
    ]

    report = ScriptReviewer().review(brief=brief, blocks=blocks, skill=skill)

    assert not report.passed
    assert any("空档" in item for item in report.hard_errors)
    assert any("重叠" in item for item in report.hard_errors)
    assert any("超过目标时长" in item for item in report.hard_errors)
    assert any("对白字数不足" in item for item in report.hard_errors)


def test_reviewer_cannot_average_away_severe_duration_or_density_failures() -> None:
    skill = story_skill_content()
    brief = story_brief()
    short = ScriptBlock(
        index=1,
        title="过短",
        purpose="测试欠时长",
        start_seconds=0,
        end_seconds=30,
        narration_or_dialogue="Zc：" + "这段内容可以正常说完" * 10,
        visual_direction="人物持续讲述",
    )
    dense = short.model_copy(
        update={
            "title": "过密",
            "end_seconds": 180,
            "narration_or_dialogue": "Zc：" + "这段台词明显太密无法说完" * 120,
        }
    )

    short_report = ScriptReviewer().review(brief=brief, blocks=[short], skill=skill)
    dense_report = ScriptReviewer().review(brief=brief, blocks=[dense], skill=skill)

    assert not short_report.passed
    assert any("明显短于" in item for item in short_report.hard_errors)
    assert not dense_report.passed
    assert any("密度过高" in item for item in dense_report.hard_errors)


@pytest.mark.asyncio
async def test_service_can_revise_saved_outline_and_update_video_title() -> None:
    store = InMemoryStore()
    content = story_skill_content()
    skill = Skill(
        slug="character-story",
        display_name="人物故事 Skill",
        description="固定人物故事写作规则",
        status=SkillStatus.PUBLISHED,
        active_version=1,
    )
    version = SkillVersion(
        skill_id=skill.id,
        version=1,
        status=SkillStatus.PUBLISHED,
        content=content,
        user_goal="提炼人物故事",
        validation=SkillValidationReport(valid=True),
    )
    await store.upsert_skill(skill)
    await store.add_skill_version(version)
    service = ScriptStudioService(
        store=store,
        planner=ScriptBriefPlanner(),
        writer=ScriptWriter(),
        reviewer=ScriptReviewer(),
    )
    workspace = await service.create(
        title="海边故事项目",
        video_title="暂定标题",
        idea="Zc和朋友去海边学游泳",
        skill_id=skill.id,
        skill_version=1,
        brief=story_brief(),
    )
    workspace = await service.plan_outline(workspace.project.id)
    outline = workspace.drafts[0].outline
    outline[0].user_note = "冲突更早出现"
    await service.update_outline(
        workspace.project.id,
        outline=outline,
        overall_note="人物关系要落到具体台词",
    )

    revised = await service.revise_outline(workspace.project.id)
    renamed = await service.update_video_title(workspace.project.id, "海浪一来，谁先慌了？")

    assert revised.drafts[0].outline[0].purpose == "直接呈现核心冲突，让人物在本段内作出第一次选择"
    assert not revised.drafts[0].overall_note
    assert all(not item.user_note for item in revised.drafts[0].outline)
    assert renamed.project.video_title == "海浪一来，谁先慌了？"

    drafted = await service.generate_draft(workspace.project.id)
    script = next(item for item in drafted.drafts if item.blocks)
    script.blocks[0].narration_or_dialogue = (
        "Zc：围绕“Zc和朋友去海边”展开故事。\n"
        "海哥：按第一人称口语化的表达方式回应。"
    )
    await store.add_script_draft(script)

    repaired = await service.get(workspace.project.id)
    repaired_dialogue = next(item for item in repaired.drafts if item.blocks).blocks[
        0
    ].narration_or_dialogue
    assert "围绕“" not in repaired_dialogue
    assert "表达方式" not in repaired_dialogue
    assert all("：" in line for line in repaired_dialogue.splitlines())


@pytest.mark.asyncio
async def test_service_requires_notes_to_be_applied_before_draft_generation() -> None:
    store = InMemoryStore()
    content = story_skill_content()
    skill = Skill(
        slug="pending-notes",
        display_name="待处理批注 Skill",
        description="验证批注不会进入对白",
        status=SkillStatus.PUBLISHED,
        active_version=1,
    )
    await store.upsert_skill(skill)
    await store.add_skill_version(
        SkillVersion(
            skill_id=skill.id,
            version=1,
            status=SkillStatus.PUBLISHED,
            content=content,
            user_goal="验证批注隔离",
            validation=SkillValidationReport(valid=True),
        )
    )
    service = ScriptStudioService(
        store=store,
        planner=ScriptBriefPlanner(),
        writer=ScriptWriter(),
        reviewer=ScriptReviewer(),
    )
    workspace = await service.create(
        title="批注隔离",
        video_title="批注隔离",
        idea="Zc和朋友去海边",
        skill_id=skill.id,
        skill_version=1,
        brief=story_brief(),
    )
    workspace = await service.plan_outline(workspace.project.id)
    outline = workspace.drafts[0].outline
    outline[0].user_note = "这一段再多写一些"
    await service.update_outline(workspace.project.id, outline=outline, overall_note="")

    with pytest.raises(ScriptStudioError, match="未应用的批注"):
        await service.generate_draft(workspace.project.id)
