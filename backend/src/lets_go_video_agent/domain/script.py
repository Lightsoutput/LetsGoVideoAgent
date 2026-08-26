from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from lets_go_video_agent.domain.common import DomainModel, ModelUsage, utc_now
from lets_go_video_agent.domain.observability import TraceEvent


class ScriptProjectStatus(StrEnum):
    BRIEF = "brief"
    OUTLINE_READY = "outline_ready"
    DRAFT_READY = "draft_ready"


class ScriptDraftStatus(StrEnum):
    OUTLINE = "outline"
    REVIEWED = "reviewed"
    NEEDS_ATTENTION = "needs_attention"


class ScriptBrief(DomainModel):
    platform: str = Field(default="B站", max_length=80)
    target_duration_seconds: int = Field(default=180, ge=15, le=3600)
    goal: str = Field(default="讲清楚一个有价值的主题", max_length=300)
    audience: str = Field(default="泛兴趣用户", max_length=120)
    tone: str = Field(default="轻松", max_length=80)
    format: str = Field(default="单人口播", max_length=80)
    creativity: str = Field(
        default="balanced", pattern="^(conservative|balanced|creative|exploratory)$"
    )
    must_include: list[str] = Field(default_factory=list, max_length=20)
    avoid: list[str] = Field(default_factory=list, max_length=20)
    allow_web_search: bool = False
    max_tokens: int = Field(default=8000, ge=1000, le=20000)
    max_cost_usd: float = Field(default=0.08, ge=0, le=1)


class ScriptOutlineSection(DomainModel):
    index: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=160)
    purpose: str = Field(min_length=1, max_length=500)
    estimated_seconds: int = Field(ge=1, le=1800)
    key_points: list[str] = Field(default_factory=list, max_length=12)
    user_note: str = Field(default="", max_length=1_000)


class ScriptBlock(DomainModel):
    index: int = Field(ge=1)
    # 一个提纲章节可以拆成多个可独立调整时长、景别和运镜的镜头块。
    outline_section_index: int = Field(default=1, ge=1)
    title: str = Field(min_length=1, max_length=160)
    purpose: str = Field(min_length=1, max_length=500)
    start_seconds: int = Field(ge=0)
    end_seconds: int = Field(gt=0)
    narration_or_dialogue: str = Field(min_length=1, max_length=6000)
    visual_direction: str = Field(min_length=1, max_length=2000)
    shot_type: str = Field(default="中景", max_length=120)
    camera_movement: str = Field(default="固定机位", max_length=200)
    on_screen_text: str = Field(default="", max_length=500)
    content_flag: str = Field(default="creative", pattern="^(creative|sourced|verify)$")

    @model_validator(mode="after")
    def validate_time_range(self) -> ScriptBlock:
        if self.end_seconds <= self.start_seconds:
            raise ValueError("end_seconds 必须大于 start_seconds")
        return self


class ScriptValidationReport(DomainModel):
    overall_score: int = Field(ge=0, le=100)
    goal_coverage: int = Field(ge=0, le=100)
    skill_alignment: int = Field(ge=0, le=100)
    factuality: int = Field(ge=0, le=100)
    shootability: int = Field(ge=0, le=100)
    originality: int = Field(ge=0, le=100)
    duration_fit: int = Field(ge=0, le=100)
    passed: bool
    hard_errors: list[str] = Field(default_factory=list, max_length=20)
    warnings: list[str] = Field(default_factory=list, max_length=20)
    strengths: list[str] = Field(default_factory=list, max_length=20)


class ScriptDraft(DomainModel):
    id: UUID = Field(default_factory=uuid4)
    project_id: UUID
    # 0 专用于结构提案；正式脚本从 1 开始。旧数据仍可能以 1 保存提纲，UI 会按类型显示。
    version: int = Field(ge=0)
    status: ScriptDraftStatus
    outline: list[ScriptOutlineSection] = Field(default_factory=list, max_length=24)
    blocks: list[ScriptBlock] = Field(default_factory=list, max_length=40)
    validation: ScriptValidationReport | None = None
    change_summary: str = Field(default="初始结构提案", max_length=1000)
    overall_note: str = Field(default="", max_length=2_000)
    trace_id: UUID = Field(default_factory=uuid4)
    usage: ModelUsage = Field(default_factory=ModelUsage)
    created_at: datetime = Field(default_factory=utc_now)


class ScriptProject(DomainModel):
    id: UUID = Field(default_factory=uuid4)
    title: str = Field(min_length=1, max_length=160)
    video_title: str = Field(default="", max_length=160)
    idea: str = Field(min_length=2, max_length=3000)
    source_skill_id: UUID
    source_skill_version: int = Field(ge=1)
    source_skill_name: str = Field(min_length=1, max_length=160)
    brief: ScriptBrief = Field(default_factory=ScriptBrief)
    status: ScriptProjectStatus = ScriptProjectStatus.BRIEF
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class ScriptAgentSnapshot(DomainModel):
    id: str
    number: str
    name: str
    role: str
    avatar: str
    status: str = "idle"
    progress: float = Field(default=0, ge=0, le=1)
    message: str = "等待任务"
    model: str | None = None


class ScriptWorkspace(DomainModel):
    project: ScriptProject
    drafts: list[ScriptDraft] = Field(default_factory=list)
    agents: list[ScriptAgentSnapshot] = Field(default_factory=list)
    recent_logs: list[TraceEvent] = Field(default_factory=list)
