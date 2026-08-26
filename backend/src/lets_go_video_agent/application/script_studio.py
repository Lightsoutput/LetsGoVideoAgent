from __future__ import annotations

import json
import re
from decimal import Decimal
from uuid import UUID, uuid4

from lets_go_video_agent.agents.catalog import agent_trace_attributes, get_agent
from lets_go_video_agent.agents.harness.engine import BudgetLedger
from lets_go_video_agent.agents.harness.models import RunBudget
from lets_go_video_agent.agents.roles.script_agents import (
    ScriptBriefPlanner,
    ScriptReviewer,
    ScriptWriter,
    resolve_skill_characters,
)
from lets_go_video_agent.application.errors import ApplicationError, NotFoundError
from lets_go_video_agent.application.ports import AppStore
from lets_go_video_agent.domain.common import ModelUsage, utc_now
from lets_go_video_agent.domain.observability import TraceEvent, TraceEventType
from lets_go_video_agent.domain.script import (
    ScriptAgentSnapshot,
    ScriptBlock,
    ScriptBrief,
    ScriptDraft,
    ScriptDraftStatus,
    ScriptOutlineSection,
    ScriptProject,
    ScriptProjectStatus,
    ScriptWorkspace,
)
from lets_go_video_agent.domain.skill import SkillStatus, SkillVersion


class ScriptStudioError(ApplicationError):
    code = "script_studio_error"
    status_code = 422


class ScriptStudioService:
    """A13–A15 的有界脚本工作流；每次自动执行最多经过一次 Reviewer。"""

    def __init__(
        self,
        *,
        store: AppStore,
        planner: ScriptBriefPlanner,
        writer: ScriptWriter,
        reviewer: ScriptReviewer,
        hard_max_tokens: int = 12_000,
        hard_max_cost_usd: float = 0.10,
    ) -> None:
        self._store = store
        self._planner = planner
        self._writer = writer
        self._reviewer = reviewer
        self._hard_max_tokens = hard_max_tokens
        self._hard_max_cost_usd = hard_max_cost_usd

    async def list_projects(self) -> list[ScriptProject]:
        return list(await self._store.list_script_projects())

    async def suggest_titles(
        self,
        *,
        skill_id: UUID,
        idea: str,
        skill_version: int | None = None,
        project_id: UUID | None = None,
    ) -> list[str]:
        version = await self._published_skill_version(skill_id, skill_version)
        resolved_idea, roster = resolve_skill_characters(idea, version.content)
        seed = re.sub(r"\s+", "", resolved_idea).strip("，。！？!?；;：:")[:44]
        sample_titles = await self._title_references(version)
        outline_titles: list[str] = []
        if project_id is not None:
            project = await self._require_project(project_id)
            if project.source_skill_id != skill_id:
                raise ScriptStudioError("标题建议项目与 Skill 不匹配")
            drafts = list(await self._store.list_script_drafts(project.id))
            outline_drafts = [item for item in drafts if item.outline]
            if outline_drafts:
                outline = max(outline_drafts, key=lambda item: item.created_at).outline
                outline_titles = [item.title.strip() for item in outline if item.title.strip()]
        prefixes = [
            match.group(0)
            for title in sample_titles
            if (match := re.match(r"^(?:【[^】]{1,24}】|\[[^\]]{1,24}\])", title))
        ]
        series_prefix = prefixes[0] if prefixes else ""
        category = version.content.category_profile.category_name.strip()
        cast_names = "、".join(roster[:3])
        story_turn = "，".join(outline_titles[:2]) if outline_titles else seed
        topics = [
            seed,
            f"{cast_names}：{story_turn}" if cast_names else story_turn,
            f"{story_turn}，结果和想象中完全不同",
            f"{cast_names}遇上{outline_titles[-1]}" if cast_names and outline_titles else "",
            f"{category}｜{story_turn}" if category else "",
        ]
        candidates: list[str] = []
        for index, topic in enumerate(topics):
            if not topic:
                continue
            reference = sample_titles[index % len(sample_titles)] if sample_titles else ""
            candidates.append(self._apply_title_style(reference, topic, series_prefix))
        result: list[str] = []
        for candidate in candidates:
            value = candidate.strip(" ｜·")[:80]
            if value and value not in result:
                result.append(value)
        return result[:5]

    async def title_references(
        self,
        *,
        skill_id: UUID,
        skill_version: int | None = None,
    ) -> list[str]:
        version = await self._published_skill_version(skill_id, skill_version)
        return await self._title_references(version)

    async def _title_references(self, version: SkillVersion) -> list[str]:
        result: list[str] = []
        for video_id in version.sample_video_ids[:12]:
            video = await self._store.get(video_id)
            if video and video.title and video.title.strip() not in result:
                result.append(video.title.strip())
        for pattern in version.content.category_profile.title_patterns:
            matched = re.match(r"^样本标题结构参考[：:]\s*(.+)$", pattern.strip())
            if matched and matched.group(1).strip() not in result:
                result.append(matched.group(1).strip())
        return result[:12]

    @staticmethod
    def _apply_title_style(reference: str, topic: str, default_prefix: str) -> str:
        prefix_match = re.match(r"^(?:【[^】]{1,24}】|\[[^\]]{1,24}\])", reference)
        prefix = prefix_match.group(0) if prefix_match else default_prefix
        body = reference[len(prefix) :] if prefix and reference.startswith(prefix) else reference
        separator = next((item for item in ("：", "｜", "|", "·") if item in body), "")
        if reference.endswith(("？", "?")):
            suffix = "？"
        elif reference.endswith(("！", "!")):
            suffix = "！"
        else:
            suffix = ""
        if separator:
            left = body.split(separator, 1)[0].strip()
            styled = f"{prefix}{left}{separator}{topic}" if left else f"{prefix}{topic}"
        else:
            styled = f"{prefix}{topic}"
        target_length = max(18, min(72, len(reference) + 10)) if reference else 54
        return styled.strip(" ｜·")[:target_length].rstrip("，。！？!?") + suffix

    async def delete(self, project_id: UUID) -> None:
        await self._require_project(project_id)
        await self._store.delete_script_project(project_id)

    async def create(
        self,
        *,
        title: str,
        video_title: str,
        idea: str,
        skill_id: UUID,
        skill_version: int | None,
        brief: ScriptBrief,
    ) -> ScriptWorkspace:
        version = await self._published_skill_version(skill_id, skill_version)
        skill = await self._store.get_skill(skill_id)
        assert skill is not None
        # 用户和 Skill 只能收紧系统上限。当前 Skill 尚无单独预算字段，因此取系统与用户交集。
        brief.max_tokens = min(brief.max_tokens, self._hard_max_tokens)
        brief.max_cost_usd = min(brief.max_cost_usd, self._hard_max_cost_usd)
        project = ScriptProject(
            title=title,
            video_title=video_title,
            idea=idea,
            source_skill_id=skill.id,
            source_skill_version=version.version,
            source_skill_name=skill.display_name,
            brief=brief,
        )
        await self._store.upsert_script_project(project)
        return await self.get(project.id)

    async def get(self, project_id: UUID) -> ScriptWorkspace:
        project = await self._require_project(project_id)
        drafts = list(await self._store.list_script_drafts(project_id))
        if any(draft.blocks for draft in drafts):
            await self._repair_legacy_dialogue(project, drafts)
        trace_id = drafts[-1].trace_id if drafts else None
        logs = list(await self._store.list_trace_events(trace_id))[-30:] if trace_id else []
        all_logs: list[TraceEvent] = []
        for draft in sorted(drafts, key=lambda item: item.version):
            all_logs.extend(await self._store.list_trace_events(draft.trace_id))
        return ScriptWorkspace(
            project=project,
            drafts=sorted(drafts, key=lambda item: item.version, reverse=True),
            agents=self._agent_snapshots(all_logs),
            recent_logs=logs,
        )

    async def update_video_title(self, project_id: UUID, video_title: str) -> ScriptWorkspace:
        project = await self._require_project(project_id)
        normalized = video_title.strip()
        if not normalized:
            raise ScriptStudioError("视频标题不能为空")
        if len(normalized) > 160:
            raise ScriptStudioError("视频标题不能超过 160 个字符")
        project.video_title = normalized
        project.updated_at = utc_now()
        await self._store.upsert_script_project(project)
        return await self.get(project.id)

    async def plan_outline(self, project_id: UUID) -> ScriptWorkspace:
        project = await self._require_project(project_id)
        existing = list(await self._store.list_script_drafts(project.id))
        skill_version = await self._published_skill_version(
            project.source_skill_id, project.source_skill_version
        )
        trace_id = uuid4()
        await self._trace(
            trace_id,
            1,
            TraceEventType.WORKFLOW_STARTED,
            "workflow_coordinator",
            "开始 Script Studio 结构规划",
            project.id,
            "running",
        )
        await self._trace(
            trace_id,
            2,
            TraceEventType.SKILL_LOADED,
            "script_brief_planner",
            f"装载 {project.source_skill_name} v{project.source_skill_version}",
            project.id,
            "completed",
        )
        await self._trace(
            trace_id,
            3,
            TraceEventType.AGENT_STARTED,
            "script_brief_planner",
            "正在把一句创意整理为受众、目标和结构",
            project.id,
            "running",
        )
        await self._reserve_model_budget(project, self._planner.uses_model, output_tokens=1_800)
        outline = await self._planner.plan(
            idea=project.idea,
            brief=project.brief,
            skill=skill_version.content,
            trace_id=str(trace_id),
        )
        await self._trace(
            trace_id,
            4,
            TraceEventType.AGENT_COMPLETED,
            "script_brief_planner",
            f"结构提案完成，共 {len(outline)} 段",
            project.id,
            "completed",
        )
        draft = ScriptDraft(
            project_id=project.id,
            version=(
                max(
                    (item.version for item in existing if item.status is ScriptDraftStatus.OUTLINE),
                    default=0,
                )
                if any(item.status is ScriptDraftStatus.OUTLINE for item in existing)
                else 0
            ),
            status=ScriptDraftStatus.OUTLINE,
            outline=outline,
            trace_id=trace_id,
            usage=ModelUsage(model_calls=1 if self._planner.uses_model else 0),
        )
        project.status = ScriptProjectStatus.OUTLINE_READY
        project.updated_at = utc_now()
        await self._store.add_script_draft(draft)
        await self._store.upsert_script_project(project)
        await self._trace(
            trace_id,
            5,
            TraceEventType.WORKFLOW_COMPLETED,
            "workflow_coordinator",
            "结构已就绪，等待用户确认后生成完整脚本",
            project.id,
            "completed",
        )
        return await self.get(project.id)

    async def update_outline(
        self,
        project_id: UUID,
        *,
        outline: list[ScriptOutlineSection],
        overall_note: str,
    ) -> ScriptWorkspace:
        project = await self._require_project(project_id)
        drafts = list(await self._store.list_script_drafts(project.id))
        candidates = [item for item in drafts if item.status is ScriptDraftStatus.OUTLINE]
        if not candidates:
            raise ScriptStudioError("当前项目没有可编辑的结构提案")
        total_seconds = sum(item.estimated_seconds for item in outline)
        if total_seconds != project.brief.target_duration_seconds:
            raise ScriptStudioError(
                f"提纲总时长需为 {project.brief.target_duration_seconds} 秒，"
                f"当前为 {total_seconds} 秒"
            )
        draft = max(candidates, key=lambda item: item.created_at)
        normalized = [
            item.model_copy(update={"index": index}) for index, item in enumerate(outline, 1)
        ]
        draft.outline = normalized
        draft.overall_note = overall_note.strip()
        draft.change_summary = "用户已编辑结构并补充逐段批注"
        await self._store.add_script_draft(draft)
        project.status = ScriptProjectStatus.OUTLINE_READY
        project.updated_at = utc_now()
        await self._store.upsert_script_project(project)
        return await self.get(project.id)

    async def revise_outline(
        self,
        project_id: UUID,
        *,
        instruction: str | None = None,
    ) -> ScriptWorkspace:
        """让 A13 把已保存的逐段批注与整体建议真正应用到当前提纲。"""

        project = await self._require_project(project_id)
        drafts = list(await self._store.list_script_drafts(project.id))
        candidates = [item for item in drafts if item.status is ScriptDraftStatus.OUTLINE]
        if not candidates:
            raise ScriptStudioError("当前项目没有可改写的结构提案")
        draft = max(candidates, key=lambda item: item.created_at)
        constraint_values: list[str] = []
        for value in (draft.overall_note, instruction or ""):
            normalized = value.strip()
            if normalized and normalized not in constraint_values:
                constraint_values.append(normalized)
        constraints = "；".join(constraint_values)
        has_section_notes = any(item.user_note.strip() for item in draft.outline)
        if not constraints and not has_section_notes:
            raise ScriptStudioError("请先填写整体建议或逐段批注")

        skill_version = await self._published_skill_version(
            project.source_skill_id, project.source_skill_version
        )
        trace_id = uuid4()
        await self._trace(
            trace_id,
            1,
            TraceEventType.WORKFLOW_STARTED,
            "workflow_coordinator",
            "开始按用户建议改写结构提案",
            project.id,
            "running",
        )
        await self._trace(
            trace_id,
            2,
            TraceEventType.AGENT_STARTED,
            "script_brief_planner",
            "正在应用整体建议与逐段批注",
            project.id,
            "running",
        )
        await self._reserve_model_budget(project, self._planner.uses_model, output_tokens=2_200)
        revised = await self._planner.revise(
            idea=project.idea,
            brief=project.brief,
            outline=draft.outline,
            skill=skill_version.content,
            trace_id=str(trace_id),
            instruction=constraints or None,
        )
        if self._outline_content(draft.outline) == self._outline_content(revised):
            raise ScriptStudioError("Agent 没有对提纲作出实质修改，批注已保留，请补充更具体的要求")
        generated_text = re.sub(
            r"[\W_]+",
            "",
            "\n".join(
                value
                for item in revised
                for value in (item.title, item.purpose, *item.key_points)
            ),
        ).casefold()
        note_values = [*constraint_values, *(item.user_note for item in draft.outline)]
        for note in note_values:
            normalized_note = re.sub(r"[\W_]+", "", note).casefold()
            if len(normalized_note) >= 6 and normalized_note in generated_text:
                raise ScriptStudioError("Agent 仍在复述批注原文，批注已保留，请换一种具体说法")
        await self._trace(
            trace_id,
            3,
            TraceEventType.AGENT_COMPLETED,
            "script_brief_planner",
            f"已改写 {len(revised)} 个提纲章节",
            project.id,
            "completed",
        )
        draft.outline = [item.model_copy(update={"user_note": ""}) for item in revised]
        draft.overall_note = ""
        draft.change_summary = (constraints or "已应用逐段批注改写结构")[:1000]
        draft.trace_id = trace_id
        draft.usage = ModelUsage(model_calls=1 if self._planner.uses_model else 0)
        await self._store.add_script_draft(draft)
        project.status = ScriptProjectStatus.OUTLINE_READY
        project.updated_at = utc_now()
        await self._store.upsert_script_project(project)
        await self._trace(
            trace_id,
            4,
            TraceEventType.WORKFLOW_COMPLETED,
            "workflow_coordinator",
            "结构改写完成，等待用户确认",
            project.id,
            "completed",
        )
        return await self.get(project.id)

    async def update_draft(
        self,
        project_id: UUID,
        version: int,
        *,
        blocks: list[ScriptBlock],
    ) -> ScriptWorkspace:
        project = await self._require_project(project_id)
        draft = await self._store.get_script_draft(project.id, version)
        if draft is None or not draft.blocks:
            raise ScriptStudioError("未找到可编辑的完整脚本版本")
        skill_version = await self._published_skill_version(
            project.source_skill_id, project.source_skill_version
        )
        normalized = [
            item.model_copy(update={"index": index}) for index, item in enumerate(blocks, 1)
        ]
        outline_indexes = {item.index for item in draft.outline}
        if outline_indexes and any(
            item.outline_section_index not in outline_indexes for item in normalized
        ):
            raise ScriptStudioError("存在无法对应当前提纲章节的镜头")
        draft.blocks = normalized
        draft.validation = self._reviewer.review(
            brief=project.brief, blocks=normalized, skill=skill_version.content
        )
        draft.status = (
            ScriptDraftStatus.REVIEWED
            if draft.validation.passed
            else ScriptDraftStatus.NEEDS_ATTENTION
        )
        draft.change_summary = "用户直接修改口播、分镜与运镜"
        await self._store.add_script_draft(draft)
        project.updated_at = utc_now()
        await self._store.upsert_script_project(project)
        return await self.get(project.id)

    async def delete_draft(self, project_id: UUID, version: int) -> ScriptWorkspace:
        project = await self._require_project(project_id)
        draft = await self._store.get_script_draft(project.id, version)
        if draft is None:
            raise NotFoundError(f"未找到脚本产物版本 {version}")
        await self._store.delete_script_draft(project.id, version)
        remaining = list(await self._store.list_script_drafts(project.id))
        if any(item.blocks for item in remaining):
            project.status = ScriptProjectStatus.DRAFT_READY
        elif any(item.status is ScriptDraftStatus.OUTLINE for item in remaining):
            project.status = ScriptProjectStatus.OUTLINE_READY
        else:
            project.status = ScriptProjectStatus.BRIEF
        project.updated_at = utc_now()
        await self._store.upsert_script_project(project)
        return await self.get(project.id)

    async def generate_draft(
        self, project_id: UUID, *, instruction: str | None = None
    ) -> ScriptWorkspace:
        project = await self._require_project(project_id)
        existing = list(await self._store.list_script_drafts(project.id))
        if not existing:
            raise ScriptStudioError("请先生成结构提案")
        outline_drafts = [item for item in existing if item.status is ScriptDraftStatus.OUTLINE]
        script_drafts = [item for item in existing if item.blocks]
        if instruction and script_drafts:
            source = max(script_drafts, key=lambda item: item.created_at)
        elif outline_drafts:
            source = max(outline_drafts, key=lambda item: item.created_at)
        elif script_drafts:
            source = max(script_drafts, key=lambda item: item.created_at)
        else:
            raise ScriptStudioError("请先生成结构提案")
        if source.status is ScriptDraftStatus.OUTLINE and (
            source.overall_note.strip() or any(item.user_note.strip() for item in source.outline)
        ):
            raise ScriptStudioError("提纲还有未应用的批注，请先让 A13 按建议重写，或清空批注")
        skill_version = await self._published_skill_version(
            project.source_skill_id, project.source_skill_version
        )
        trace_id = uuid4()
        next_version = max((item.version for item in existing), default=0) + 1
        await self._trace(
            trace_id,
            1,
            TraceEventType.WORKFLOW_STARTED,
            "workflow_coordinator",
            f"开始生成脚本 v{next_version}",
            project.id,
            "running",
        )
        await self._trace(
            trace_id,
            2,
            TraceEventType.SKILL_LOADED,
            "script_writer",
            f"注入固定 Skill 版本 v{project.source_skill_version}",
            project.id,
            "completed",
        )
        await self._trace(
            trace_id,
            3,
            TraceEventType.AGENT_STARTED,
            "script_writer",
            "正在生成口播、屏幕文字与分镜建议",
            project.id,
            "running",
        )
        await self._reserve_model_budget(project, self._writer.uses_model, output_tokens=5_000)
        blocks = await self._writer.write(
            idea=project.idea,
            brief=project.brief,
            outline=source.outline,
            skill=skill_version.content,
            trace_id=str(trace_id),
            instruction=instruction or source.overall_note or None,
        )
        await self._trace(
            trace_id,
            4,
            TraceEventType.AGENT_COMPLETED,
            "script_writer",
            f"完成 {len(blocks)} 个脚本段落",
            project.id,
            "completed",
        )
        await self._trace(
            trace_id,
            5,
            TraceEventType.AGENT_STARTED,
            "script_reviewer",
            "正在检查 Skill 契合度、事实、原创性和可拍摄性",
            project.id,
            "running",
        )
        report = self._reviewer.review(
            brief=project.brief, blocks=blocks, skill=skill_version.content
        )
        await self._trace(
            trace_id,
            6,
            TraceEventType.AGENT_COMPLETED,
            "script_reviewer",
            f"评估完成：{report.overall_score} 分",
            project.id,
            "completed" if report.passed else "attention",
        )
        draft = ScriptDraft(
            project_id=project.id,
            version=next_version,
            status=(
                ScriptDraftStatus.REVIEWED if report.passed else ScriptDraftStatus.NEEDS_ATTENTION
            ),
            outline=source.outline,
            blocks=blocks,
            validation=report,
            change_summary=instruction or source.overall_note or "依据已确认结构生成完整脚本",
            trace_id=trace_id,
            usage=ModelUsage(model_calls=1 if self._writer.uses_model else 0),
        )
        project.status = ScriptProjectStatus.DRAFT_READY
        project.updated_at = utc_now()
        await self._store.add_script_draft(draft)
        await self._store.upsert_script_project(project)
        await self._trace(
            trace_id,
            7,
            TraceEventType.WORKFLOW_COMPLETED,
            "workflow_coordinator",
            "脚本与评估报告已版本化保存",
            project.id,
            "completed",
        )
        return await self.get(project.id)

    async def export(self, project_id: UUID, version: int, format: str) -> tuple[str, str, str]:
        project = await self._require_project(project_id)
        draft = await self._store.get_script_draft(project.id, version)
        if draft is None:
            raise NotFoundError(f"未找到脚本版本 v{version}")
        if format == "json":
            return (
                json.dumps(
                    {
                        "project": project.model_dump(mode="json"),
                        "draft": draft.model_dump(mode="json"),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                "application/json",
                f"script-{project.id}-v{version}.json",
            )
        lines = [
            f"# {project.video_title or project.title} · 脚本 {version}",
            "",
            f"> 项目: {project.title}",
            f"> Skill: {project.source_skill_name} v{project.source_skill_version}",
            f"> 创意: {project.idea}",
            "",
        ]
        for block in draft.blocks:
            lines.extend(
                [
                    f"## {block.index}. {block.title} "
                    f"({block.start_seconds}s–{block.end_seconds}s)",
                    "",
                    f"**目的**：{block.purpose}",
                    "",
                    f"**口播/对白**：{block.narration_or_dialogue}",
                    "",
                    f"**画面**：{block.visual_direction}",
                    "",
                    f"**景别**：{block.shot_type}",
                    "",
                    f"**运镜**：{block.camera_movement}",
                    "",
                    f"**屏幕文字**：{block.on_screen_text}",
                    "",
                ]
            )
        return (
            "\n".join(lines),
            "text/markdown; charset=utf-8",
            f"script-{project.id}-v{version}.md",
        )

    async def _published_skill_version(self, skill_id: UUID, version: int | None) -> SkillVersion:
        skill = await self._store.get_skill(skill_id)
        if skill is None:
            raise NotFoundError(f"未找到 Skill: {skill_id}")
        target = version or skill.active_version
        if skill.status is not SkillStatus.PUBLISHED or target is None:
            raise ScriptStudioError("Script Studio 只能使用已发布 Skill")
        item = await self._store.get_skill_version(skill_id, target)
        if item is None or item.status is not SkillStatus.PUBLISHED:
            raise ScriptStudioError(f"Skill v{target} 尚未发布")
        return item

    async def _reserve_model_budget(
        self,
        project: ScriptProject,
        uses_model: bool,
        *,
        output_tokens: int,
    ) -> None:
        """复用 Harness 的并发安全预算账本，在外部模型请求前完成预留。"""

        if not uses_model:
            return
        ledger = BudgetLedger(
            RunBudget(
                max_steps=2,
                max_tool_calls=1,
                max_model_calls=1,
                max_tokens=project.brief.max_tokens,
                max_cost_usd=Decimal(str(project.brief.max_cost_usd)),
                deadline_seconds=90,
            )
        )
        reserved_output = min(output_tokens, max(500, project.brief.max_tokens // 2))
        reserved_input = min(
            max(300, len(project.idea) // 2),
            project.brief.max_tokens - reserved_output,
        )
        await ledger.reserve_model(
            estimated_input_tokens=reserved_input,
            estimated_output_tokens=reserved_output,
            estimated_cost_usd=Decimal("0"),
        )

    async def _require_project(self, project_id: UUID) -> ScriptProject:
        project = await self._store.get_script_project(project_id)
        if project is None:
            raise NotFoundError(f"未找到脚本项目: {project_id}")
        return project

    async def _repair_legacy_dialogue(
        self,
        project: ScriptProject,
        drafts: list[ScriptDraft],
    ) -> None:
        skill_version = await self._published_skill_version(
            project.source_skill_id,
            project.source_skill_version,
        )
        for draft in drafts:
            if not draft.blocks:
                continue
            changed = False
            section_by_index = {item.index: item for item in draft.outline}
            forbidden_texts = [
                value
                for value in (draft.overall_note, *(item.user_note for item in draft.outline))
                if value.strip()
            ]
            for block in draft.blocks:
                duration = block.end_seconds - block.start_seconds
                section = section_by_index.get(block.outline_section_index) or ScriptOutlineSection(
                    index=max(1, block.outline_section_index),
                    title=block.title,
                    purpose=block.purpose,
                    estimated_seconds=max(1, min(1800, duration)),
                    key_points=[block.title, block.purpose],
                )
                repaired = self._writer.normalize_or_repair_dialogue(
                    text=block.narration_or_dialogue,
                    skill=skill_version.content,
                    idea=project.idea,
                    section=section,
                    block_index=block.index,
                    duration=duration,
                    creativity=project.brief.creativity,
                    forbidden_texts=forbidden_texts,
                )
                if repaired != block.narration_or_dialogue:
                    block.narration_or_dialogue = repaired
                    changed = True
            if changed:
                draft.validation = self._reviewer.review(
                    brief=project.brief,
                    blocks=draft.blocks,
                    skill=skill_version.content,
                )
                draft.status = (
                    ScriptDraftStatus.REVIEWED
                    if draft.validation.passed
                    else ScriptDraftStatus.NEEDS_ATTENTION
                )
                await self._store.add_script_draft(draft)

    @staticmethod
    def _outline_content(outline: list[ScriptOutlineSection]) -> list[tuple[object, ...]]:
        return [
            (
                item.title.strip(),
                item.purpose.strip(),
                item.estimated_seconds,
                tuple(point.strip() for point in item.key_points if point.strip()),
            )
            for item in outline
        ]

    @staticmethod
    def _agent_snapshots(logs: list[TraceEvent]) -> list[ScriptAgentSnapshot]:
        result: list[ScriptAgentSnapshot] = []
        for agent_id in ("script_brief_planner", "script_writer", "script_reviewer"):
            agent = get_agent(agent_id)
            events = [item for item in logs if item.agent_id == agent_id]
            latest = events[-1] if events else None
            completed = any(item.event_type is TraceEventType.AGENT_COMPLETED for item in events)
            result.append(
                ScriptAgentSnapshot(
                    id=agent.id,
                    number=agent.number,
                    name=agent.name,
                    role=agent.role,
                    avatar=agent.avatar,
                    status="completed" if completed else "idle",
                    progress=1 if completed else 0,
                    message=latest.summary if latest else "等待任务",
                    model="确定性量表" if agent_id == "script_reviewer" else "DeepSeek",
                )
            )
        return result

    async def _trace(
        self,
        trace_id: UUID,
        sequence: int,
        event_type: TraceEventType,
        agent_id: str,
        summary: str,
        project_id: UUID,
        status: str,
    ) -> None:
        await self._store.append_trace_event(
            TraceEvent(
                trace_id=trace_id,
                sequence=sequence,
                event_type=event_type,
                name=agent_id,
                status=status,
                summary=summary,
                task_id=project_id,
                agent_id=agent_id,
                attributes={"phase": "Script Studio", **agent_trace_attributes(agent_id)},
            )
        )
