from __future__ import annotations

import math
import re
from itertools import pairwise
from typing import Any

from lets_go_video_agent.domain.script import (
    ScriptBlock,
    ScriptBrief,
    ScriptOutlineSection,
    ScriptValidationReport,
)
from lets_go_video_agent.domain.skill import SkillContent

CREATIVITY_GUIDANCE = {
    "conservative": "忠实补全：只补足因果、动作和必要台词，不新增支线或关键设定。",
    "balanced": "风格扩写：保留用户核心创意，按 Skill 增加冲突、动作、包袱和完整收束。",
    "creative": "主动再创：把输入当作故事种子，可补充人物任务、意外升级和第二次转折。",
    "exploratory": "自由发散：只锁定核心主题，允许重组情节、增加支线与多次升级，产出更丰富内容。",
}

# 普通中文口语通常明显快于每秒 2 个有效字符。这里把 3.0 作为离线生成目标、
# 2.0 作为模型结果的最低验收线，给停顿、表演和空镜留出余量，同时避免出现
# “一两句话占 40 秒”的假时长。
TARGET_SPOKEN_CHARS_PER_SECOND = 3.0
MIN_SPOKEN_CHARS_PER_SECOND = 2.0

_DIALOGUE_LINE = re.compile(
    r"^(?P<speaker>[A-Za-z][A-Za-z0-9_-]{0,11}|[\u4e00-\u9fff]{1,8})[：:]\s*(?P<body>.+)$"
)
_META_DIALOGUE_PATTERNS = (
    re.compile(r"(?:本版|这一版).{0,12}(?:修改意见|修改要求|修改建议)"),
    re.compile(r"(?:本版|这一版)按.{0,24}(?:处理|改写|调整)"),
    re.compile(r"修改(?:意见|要求|建议)"),
    re.compile(r"按.{0,24}(?:第一人称|表达方式|文案风格|口吻|语气).{0,12}(?:回应|叙述|写)"),
    re.compile(r"(?:按照|根据)(?:你|用户).{0,16}(?:要求|意见|建议)"),
    re.compile(r"(?:这一段|本段).{0,16}(?:再多写|补写|扩写|改写)"),
    re.compile(r"(?:围绕|根据)[“\"].{1,120}[”\"](?:展开|创作|写|，|,)"),
    re.compile(r"(?:把|将)冲突推进到下一步"),
    re.compile(r"(?:口语化|感叹词|设问|自嘲|句式|叙事风格).{0,40}(?:表达|叙述|回应|使用)"),
    re.compile(r"(?:Skill|创意幅度|content_flag|narration_or_dialogue)", re.IGNORECASE),
    re.compile(r"(?:景别|运镜|画面描述|分镜描述)[：:]"),
    re.compile(r"我[（(][^）)]{1,20}[）)]"),
    re.compile(r"^(?:三人|两人|众人)(?:来到|走进|开始|随后|一起)"),
    # v1.1 早期离线回退曾把创意和提纲节点硬塞进固定句式。它们虽然带有人物标签，
    # 本质仍是策划摘要，不是人物此刻真正说出口的话。读取旧草稿时也要触发重写。
    re.compile(r"这件事从.{1,120}开始就有点不对"),
    re.compile(r"你说的是.{1,100}吧？.{0,50}细节"),
    re.compile(
        r"前后顺序捋清楚|第一次试的时候一切都很正常|"
        r"没有马上往前走，而是停下来又确认|反应和他说的话根本对不上|"
        r"表面看是个小意外|一个人看现场，一个人核对|"
        r"刚做到一半就出了新状况|真正重要的不是结果|"
        r"前后两件事不是巧合|照这个线索做最后一次|"
        r"我负责开头这一步|绕了那么大一圈|事实都摆在这儿|"
        r"最有意思的地方，是我们每个人|解释开场那个问题|"
        r"旁边又传来一个声音|情况和刚才正好相反"
    ),
)

_STAGE_DIRECTION_PATTERNS = (
    re.compile(
        r"^(?:[A-Za-z][A-Za-z0-9_-]{0,11}|[\u4e00-\u9fff]{1,8})"
        r"(?:戴上|穿着|走向|来到|站在|坐在|拿起|放下|转身|开始)"
    ),
    re.compile(r"(?:镜头|画面|机位|转场|切到|特写)[：:]?"),
)

_CHINESE_NUMBERS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
    "十一": 11,
    "十二": 12,
}


def spoken_character_count(dialogue: str) -> int:
    """计算真正会被说出的字符数，排除人物标签、标点和空白。"""

    total = 0
    for line in dialogue.splitlines():
        match = _DIALOGUE_LINE.match(line.strip())
        body = match.group("body") if match else line
        total += sum(character.isalnum() for character in body)
    return total


def minimum_spoken_characters(seconds: int) -> int:
    return max(1, math.floor(seconds * MIN_SPOKEN_CHARS_PER_SECOND))


def _normalized_instruction_text(value: str) -> str:
    return re.sub(r"[\W_]+", "", value).casefold()


def _looks_like_instruction_leak(body: str, instruction: str | None) -> bool:
    normalized_body = _normalized_instruction_text(body)
    normalized_instruction = _normalized_instruction_text(instruction or "")
    if len(normalized_body) < 8 or len(normalized_instruction) < 8:
        return False
    if normalized_body == normalized_instruction:
        return True
    shorter = min(len(normalized_body), len(normalized_instruction))
    longer = max(len(normalized_body), len(normalized_instruction))
    return (
        normalized_body in normalized_instruction or normalized_instruction in normalized_body
    ) and shorter / longer >= 0.55


def _referenced_outline_indexes(
    instruction: str,
    outline: list[ScriptOutlineSection],
) -> set[int]:
    indexes: set[int] = set()
    section_pattern = r"第\s*([0-9]{1,2}|[一二两三四五六七八九十]{1,3})\s*(?:段|节|章|章节)"
    for raw in re.findall(section_pattern, instruction):
        value = int(raw) if raw.isdigit() else _CHINESE_NUMBERS.get(raw)
        if value is not None and any(item.index == value for item in outline):
            indexes.add(value)
    for item in outline:
        if item.title and item.title in instruction:
            indexes.add(item.index)
    if not indexes and "开场" in instruction and outline:
        indexes.add(outline[0].index)
    has_ending_reference = any(
        marker in instruction for marker in ("结尾", "收尾", "最后一段")
    )
    if not indexes and has_ending_reference and outline:
        indexes.add(outline[-1].index)
    return indexes


def extract_skill_characters(skill: SkillContent) -> list[str]:
    """优先读取 Skill 明确人物；兼容旧 Skill 中写在类别精髓里的角色关系。"""

    result: list[str] = []
    blocked = {
        "固定人物",
        "人物关系",
        "讲述者",
        "主角",
        "朋友",
        "两个朋友",
        "角色",
        "故事",
        "视频",
        "观众",
        "内容",
        "事件",
        "第一人称",
    }

    def add(value: str) -> None:
        name = value.strip(" ，。；：:（）()[]【】‘’“”·-")
        if not name or len(name) > 12 or name in blocked or name in result:
            return
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,11}|[\u4e00-\u9fff]{2,6}", name):
            return
        result.append(name)

    for name in skill.category_profile.recurring_characters:
        add(name)
    texts = [
        *skill.category_profile.character_relationships,
        *skill.category_essence.content_core,
        *skill.category_essence.storytelling_engine,
    ]
    for text in texts:
        for value in re.findall(
            r"[（(]([A-Za-z][A-Za-z0-9_-]{0,11}|[\u4e00-\u9fff]{2,6})[）)]", text
        ):
            add(value)
        for segment in re.findall(r"——([^。；]+)", text):
            names = segment.split("，", 1)[0]
            for value in re.split(r"、|和|与|/", names):
                add(value)
    for term in skill.terminology:
        if any(marker in term.meaning for marker in ("人物", "角色", "朋友", "讲述者")):
            add(term.term)
    return result[:8]


def resolve_skill_characters(idea: str, skill: SkillContent) -> tuple[str, list[str]]:
    roster = extract_skill_characters(skill)
    resolved = idea
    if "朋友" in resolved:
        candidates = [name for name in roster if name.casefold() not in resolved.casefold()]
        if not candidates and len(roster) > 1:
            # 全员已经在创意中出现时，“朋友”通常指主角之外的固定搭档。
            candidates = roster[1:]
        if candidates:
            replacement = "、".join(candidates[:2])
            # 同一创意可能多次使用泛称（例如“朋友不会游泳，教朋友游”），
            # 必须全部落到同一组已知人物，不能只替换第一次。
            resolved = resolved.replace("朋友们", replacement).replace("朋友", replacement)
    return resolved, roster


class ScriptBriefPlanner:
    name = "script_brief_planner"
    version = "1.1.0"

    def __init__(self, llm: Any | None = None) -> None:
        self._llm = llm

    @property
    def uses_model(self) -> bool:
        return self._llm is not None

    async def plan(
        self,
        *,
        idea: str,
        brief: ScriptBrief,
        skill: SkillContent,
        trace_id: str,
    ) -> list[ScriptOutlineSection]:
        resolved_idea, roster = resolve_skill_characters(idea, skill)
        creativity_rule = CREATIVITY_GUIDANCE[brief.creativity]
        if self._llm is not None:
            payload = await self._llm.complete_json(
                system=(
                    "你是视频脚本策划 Agent A13。只输出 JSON。把创意整理成可拍摄的结构，"
                    "不得照抄样本，不得把创作内容伪装成事实。返回 outline 数组，每项含 "
                    "title、purpose、estimated_seconds、key_points。必须把 Skill 中的固定人物"
                    "和关系落实到结构中，用户写‘朋友’等泛称时主动解析为具体角色。"
                    "key_points 必须是具体事件、动作、信息或人物反应，不能写‘按某种风格表达’"
                    "之类的创作说明；每 8 至 12 秒至少安排一个可展开的内容节点，避免空挂时长。"
                ),
                user=(
                    f"原始创意：{idea}\nSkill 消歧后的创意：{resolved_idea}\n"
                    f"固定人物：{'、'.join(roster) or '未提炼'}\n创意幅度：{creativity_rule}\n"
                    f"平台/时长/目标/受众/语气：{brief.model_dump_json()}\n"
                    f"已发布 Skill 约束：{skill.text_instructions('script_planning')}"
                )[:16000],
                purpose="script_outline",
                trace_id=trace_id,
                agent_id=self.name,
                max_tokens=min(1800, max(500, brief.max_tokens // 2)),
            )
            parsed = self._parse_outline(payload, brief.target_duration_seconds)
            if parsed:
                return parsed
        return self._fallback(resolved_idea, brief, skill)

    async def revise(
        self,
        *,
        idea: str,
        brief: ScriptBrief,
        outline: list[ScriptOutlineSection],
        skill: SkillContent,
        trace_id: str,
        instruction: str | None = None,
    ) -> list[ScriptOutlineSection]:
        """把整体建议和逐段批注真正应用到结构，而不是只保存一段备注。"""

        resolved_idea, roster = resolve_skill_characters(idea, skill)
        if self._llm is not None:
            payload = await self._llm.complete_json(
                system=(
                    "你是视频脚本策划 Agent A13，正在改写已有提纲。只输出 JSON outline。"
                    "逐段 user_note 和整体修改要求只是改写约束，禁止原样复制到 title、purpose 或"
                    "key_points。必须实际改动情节节点、人物行动、信息顺序或时长分配；改写后"
                    "user_note 不需要返回。每 8 至 12 秒至少一个具体内容节点，总时长保持不变。"
                ),
                user=(
                    f"创意：{resolved_idea}\n固定人物：{'、'.join(roster) or '未提炼'}\n"
                    f"原提纲：{[item.model_dump() for item in outline]}\n"
                    f"整体修改要求：{instruction or '无'}\n"
                    f"创意幅度：{CREATIVITY_GUIDANCE[brief.creativity]}\n"
                    f"Skill：{skill.text_instructions('script_planning')}"
                )[:20000],
                purpose="script_outline_revision",
                trace_id=trace_id,
                agent_id=self.name,
                max_tokens=min(2200, max(700, brief.max_tokens // 2)),
            )
            parsed = self._parse_outline(payload, brief.target_duration_seconds)
            constraints = [instruction or "", *(item.user_note for item in outline)]
            if parsed and self._revision_is_acceptable(outline, parsed, constraints):
                return parsed
        revised = self._fallback_revision(
            idea=resolved_idea,
            brief=brief,
            outline=outline,
            roster=roster,
            instruction=instruction,
        )
        return revised

    @staticmethod
    def _parse_outline(payload: dict[str, Any], duration: int) -> list[ScriptOutlineSection]:
        raw = payload.get("outline")
        if not isinstance(raw, list):
            return []
        result: list[ScriptOutlineSection] = []
        for index, item in enumerate(raw[:12], 1):
            if not isinstance(item, dict):
                continue
            try:
                result.append(
                    ScriptOutlineSection(
                        index=index,
                        title=str(item.get("title") or f"第 {index} 段"),
                        purpose=str(item.get("purpose") or "推进主题"),
                        estimated_seconds=max(1, int(item.get("estimated_seconds") or 1)),
                        key_points=[str(value) for value in item.get("key_points", [])][:12],
                    )
                )
            except (TypeError, ValueError):
                continue
        if result:
            ScriptBriefPlanner._fit_duration(result, duration)
            ScriptBriefPlanner._ensure_outline_density(result)
        return result

    @staticmethod
    def _fallback(idea: str, brief: ScriptBrief, skill: SkillContent) -> list[ScriptOutlineSection]:
        roster = extract_skill_characters(skill)
        cast = "、".join(roster[:3]) or "主要人物"
        compact_idea = re.sub(r"\s+", "", idea).strip("，。！？!?；;")[:100]
        sections = [
            ScriptOutlineSection(
                index=1,
                title="异常开场",
                purpose="先露出最反常的结果，再留下观众必须追问的问题",
                estimated_seconds=12,
                key_points=[compact_idea, "直接呈现异常结果", "人物用一句话抛出核心疑问"],
            ),
            ScriptOutlineSection(
                index=2,
                title="人物与目标",
                purpose="交代人物为什么来到这里，以及每个人对这件事的不同判断",
                estimated_seconds=24,
                key_points=[f"{cast}明确各自目标", "交代地点与必要前因", "用对话呈现人物分歧"],
            ),
            ScriptOutlineSection(
                index=3,
                title="第一次尝试",
                purpose="让人物采取第一个具体行动，并立即得到能够继续推进的反馈",
                estimated_seconds=34,
                key_points=["人物提出可执行办法", "完成第一次尝试", "结果与预期出现偏差"],
            ),
            ScriptOutlineSection(
                index=4,
                title="阻碍升级",
                purpose="把第一次偏差转化成更明确的矛盾，让人物必须重新选择",
                estimated_seconds=40,
                key_points=["新线索推翻原判断", "人物互相质疑并核对细节", "第二次行动付出代价"],
            ),
            ScriptOutlineSection(
                index=5,
                title="结果反转",
                purpose="揭示前面细节的真正含义，并让人物关系发生可见变化",
                estimated_seconds=42,
                key_points=["关键细节完成回收", "真相或结果出现", f"{cast}给出不同反应"],
            ),
            ScriptOutlineSection(
                index=6,
                title="收束与余味",
                purpose="回扣开场的问题，用人物最后一句反应留下情绪或笑点",
                estimated_seconds=28,
                key_points=["回答开场疑问", "交代事件余波", "以人物反应完成结尾"],
            ),
        ]
        if brief.creativity in {"creative", "exploratory"}:
            sections.insert(
                -1,
                ScriptOutlineSection(
                    index=6,
                    title="意外升级",
                    purpose="在看似解决时引入第二个具体意外，让人物再次作出选择",
                    estimated_seconds=28,
                    key_points=[
                        "旧问题刚解决就出现新状况",
                        "人物选择与第一次形成反差",
                        "支线回到主线",
                    ],
                ),
            )
        if brief.creativity == "exploratory":
            sections.insert(
                -1,
                ScriptOutlineSection(
                    index=len(sections),
                    title="支线回收",
                    purpose="让新增支线与核心冲突汇合，形成更完整的再创内容",
                    estimated_seconds=24,
                    key_points=[
                        "支线人物带回关键线索",
                        "主线和支线在同一行动中汇合",
                        "为最终反转补足因果",
                    ],
                ),
            )
        # 短视频不强行保留过多章节，避免 15 秒内容被切成一堆空卡片。
        if brief.target_duration_seconds <= 60:
            sections = [sections[0], sections[1], sections[3], sections[-1]]
        elif brief.target_duration_seconds <= 120:
            sections = [sections[0], sections[1], sections[2], sections[4], sections[-1]]
        for index, section in enumerate(sections, 1):
            section.index = index
        ScriptBriefPlanner._fit_duration(sections, brief.target_duration_seconds)
        ScriptBriefPlanner._ensure_outline_density(sections)
        return sections

    @staticmethod
    def _fallback_revision(
        *,
        idea: str,
        brief: ScriptBrief,
        outline: list[ScriptOutlineSection],
        roster: list[str],
        instruction: str | None,
    ) -> list[ScriptOutlineSection]:
        cast = "、".join(roster[:3]) or "人物"
        overall = (instruction or "").strip()
        targeted_indexes = _referenced_outline_indexes(overall, outline)
        revised: list[ScriptOutlineSection] = []
        for index, original in enumerate(outline, 1):
            item = original.model_copy(deep=True)
            overall_for_item = (
                overall if not targeted_indexes or item.index in targeted_indexes else ""
            )
            constraint = "；".join(
                value for value in (overall_for_item, item.user_note.strip()) if value
            )
            points = list(item.key_points)
            if any(marker in constraint for marker in ("更早", "开场", "提前", "冲突")):
                item.purpose = "直接呈现核心冲突，让人物在本段内作出第一次选择"
                points.insert(0, f"{cast}立刻面对“{idea[:60]}”带来的具体问题")
            if any(marker in constraint for marker in ("人物", "角色", "台词", "关系")):
                points.append(f"由{cast}通过一问一答表达不同立场，并用行动作出回应")
            if any(marker in constraint for marker in ("太短", "加长", "展开", "详细", "丰富")):
                item.estimated_seconds = round(item.estimated_seconds * 1.25)
                points.extend(["补充一次行动前的犹豫", "让行动结果引出新的具体信息"])
            if any(marker in constraint for marker in ("精简", "缩短", "删掉")):
                item.estimated_seconds = max(1, round(item.estimated_seconds * 0.75))
                points = points[: max(2, len(points) - 1)]
            if constraint and points == item.key_points:
                # 离线模式无法理解任意自然语言，但仍把抽象批注落实成可拍的动作与结果，
                # 不把批注原文伪装成提纲内容。
                points.extend(["增加一个能改变人物判断的可见动作", "明确本段行动造成的结果"])
            item.index = index
            item.key_points = list(dict.fromkeys(point for point in points if point))[:12]
            item.user_note = ""
            revised.append(item)
        if revised:
            ScriptBriefPlanner._fit_duration(revised, brief.target_duration_seconds)
            ScriptBriefPlanner._ensure_outline_density(revised)
        return revised

    @staticmethod
    def _revision_is_acceptable(
        before: list[ScriptOutlineSection],
        after: list[ScriptOutlineSection],
        constraints: list[str],
    ) -> bool:
        def content(items: list[ScriptOutlineSection]) -> list[tuple[object, ...]]:
            return [
                (
                    item.title.strip(),
                    item.purpose.strip(),
                    item.estimated_seconds,
                    tuple(point.strip() for point in item.key_points if point.strip()),
                )
                for item in items
            ]

        if content(before) == content(after):
            return False
        generated_text = _normalized_instruction_text(
            "\n".join(
                value
                for item in after
                for value in (item.title, item.purpose, *item.key_points)
            )
        )
        for constraint in constraints:
            normalized = _normalized_instruction_text(constraint)
            if len(normalized) >= 6 and normalized in generated_text:
                return False
        return True

    @staticmethod
    def _ensure_outline_density(sections: list[ScriptOutlineSection]) -> None:
        additions = (
            "人物做出一个可见动作",
            "另一人物给出不同反应",
            "行动产生新的具体结果",
            "用前面细节推动下一步选择",
            "本段结尾留下可衔接的问题",
        )
        for section in sections:
            required = min(12, max(2, math.ceil(section.estimated_seconds / 12)))
            points = list(
                dict.fromkeys(value.strip() for value in section.key_points if value.strip())
            )
            cursor = 0
            while len(points) < required:
                candidate = additions[cursor % len(additions)]
                if candidate in points:
                    candidate = f"{section.title}：{candidate}"
                points.append(candidate)
                cursor += 1
            section.key_points = points[:12]

    @staticmethod
    def _fit_duration(sections: list[ScriptOutlineSection], target: int) -> None:
        if not sections:
            return
        if target < len(sections):
            raise ValueError("目标时长不足以为每个提纲章节分配至少 1 秒")
        weights = [max(1, item.estimated_seconds) for item in sections]
        remaining = target - len(sections)
        total_weight = sum(weights)
        exact_extras = [remaining * weight / total_weight for weight in weights]
        extras = [math.floor(value) for value in exact_extras]
        undistributed = remaining - sum(extras)
        order = sorted(
            range(len(sections)),
            key=lambda index: exact_extras[index] - extras[index],
            reverse=True,
        )
        for index in order[:undistributed]:
            extras[index] += 1
        for item, extra in zip(sections, extras, strict=True):
            item.estimated_seconds = 1 + extra


class ScriptWriter:
    name = "script_writer"
    version = "1.1.0"

    def __init__(self, llm: Any | None = None) -> None:
        self._llm = llm

    @property
    def uses_model(self) -> bool:
        return self._llm is not None

    @staticmethod
    def normalize_or_repair_dialogue(
        *,
        text: str,
        skill: SkillContent,
        idea: str,
        section: ScriptOutlineSection,
        block_index: int,
        duration: int,
        creativity: str,
        forbidden_texts: list[str] | None = None,
    ) -> str:
        resolved_idea, roster = resolve_skill_characters(idea, skill)
        constraints = forbidden_texts or []
        existing_lines = [line.strip() for line in text.splitlines() if line.strip()]
        existing_is_clean = bool(existing_lines)
        for line in existing_lines:
            match = _DIALOGUE_LINE.match(line)
            if match is None:
                existing_is_clean = False
                break
            body = match.group("body").strip()
            if (
                any(pattern.search(body) for pattern in _META_DIALOGUE_PATTERNS)
                or any(pattern.search(body) for pattern in _STAGE_DIRECTION_PATTERNS)
                or any(_looks_like_instruction_leak(body, value) for value in constraints)
            ):
                existing_is_clean = False
                break
        if existing_is_clean:
            return "\n".join(existing_lines)
        cleaned = ScriptWriter._dialogue_text(
            text,
            skill,
            resolved_idea,
            forbidden_texts=forbidden_texts,
        )
        if cleaned:
            return cleaned
        return ScriptWriter._natural_dialogue(
            idea=resolved_idea,
            section=section,
            roster=roster or ["旁白"],
            shot_number=1,
            global_index=max(0, block_index - 1),
            target_chars=max(3, round(duration * TARGET_SPOKEN_CHARS_PER_SECOND)),
            creative=creativity in {"creative", "exploratory"},
        )

    async def write(
        self,
        *,
        idea: str,
        brief: ScriptBrief,
        outline: list[ScriptOutlineSection],
        skill: SkillContent,
        trace_id: str,
        instruction: str | None = None,
    ) -> list[ScriptBlock]:
        resolved_idea, roster = resolve_skill_characters(idea, skill)
        creativity_rule = CREATIVITY_GUIDANCE[brief.creativity]
        if self._llm is not None:
            shot_plan = self._shot_counts(outline)
            density_plan = {
                item.index: round(item.estimated_seconds * TARGET_SPOKEN_CHARS_PER_SECOND)
                for item in outline
            }
            payload = await self._llm.complete_json(
                system=(
                    "你是视频脚本写作 Agent A14。只输出 JSON blocks。每个 block 必须包含 "
                    "outline_section_index、title、purpose、"
                    "narration_or_dialogue、visual_direction、shot_type、camera_movement、"
                    "on_screen_text、content_flag。narration_or_dialogue 必须逐行写成"
                    "“角色名：角色真正说出口的自然台词”，不能写剧情梗概、人物设定、创作说明、"
                    "Skill 风格说明或修改意见；修改意见只约束改写，绝不能出现在台词里。"
                    "正确示例是‘Zc：海哥，你先别急着下水。’；错误示例包括‘Zc：按第一人称"
                    "口语化表达’、‘Zc：围绕这个主题展开’、‘Zc：本版已按建议修改’以及任何"
                    "人物动作或剧本说明。每一行冒号后只能是该人物此刻真正说出口的话。"
                    "一个提纲章节可拆成多个连续镜头 block。visual_direction 写可拍摄画面，"
                    "shot_type 写景别，"
                    "camera_movement 写机位和运镜。"
                    "content_flag 只能是 creative、sourced、verify。不要模仿具体创作者原话。"
                    "必须使用 Skill 中已经识别出的具体人物，不能把已知人物退化成‘朋友’。"
                    "中文对白按约每秒 3 个有效字符写足，不能用一两句话虚占几十秒。"
                ),
                user=(
                    f"原始创意：{idea}\nSkill 消歧后的创意：{resolved_idea}\n"
                    f"固定人物：{'、'.join(roster) or '未提炼'}\n创意幅度：{creativity_rule}\n"
                    f"配置：{brief.model_dump_json()}\n结构："
                    f"{[item.model_dump() for item in outline]}\n"
                    f"各章节建议镜头数：{shot_plan}\n各章节最低目标口语字符：{density_plan}\n"
                    f"Skill：{skill.text_instructions('script_writing')}\n"
                    f"修改要求（只能作为约束，不得写进台词）：{instruction or '无'}"
                )[:24000],
                purpose="script_draft",
                trace_id=trace_id,
                agent_id=self.name,
                max_tokens=min(5000, max(500, brief.max_tokens // 2)),
            )
            parsed = self._parse_blocks(
                payload,
                outline,
                skill,
                resolved_idea,
                instruction=instruction,
                forbidden_texts=[
                    value
                    for value in (instruction or "", *(item.user_note for item in outline))
                    if value.strip()
                ],
            )
            if parsed:
                return parsed
        return self._fallback(resolved_idea, brief, outline, skill, instruction)

    @staticmethod
    def _parse_blocks(
        payload: dict[str, Any],
        outline: list[ScriptOutlineSection],
        skill: SkillContent,
        idea: str,
        instruction: str | None = None,
        forbidden_texts: list[str] | None = None,
    ) -> list[ScriptBlock]:
        raw = payload.get("blocks")
        if not isinstance(raw, list) or not raw:
            return []
        grouped: dict[int, list[dict[str, Any]]] = {item.index: [] for item in outline}
        for position, item in enumerate(raw[:40]):
            if not isinstance(item, dict):
                continue
            try:
                section_index = int(
                    item.get("outline_section_index") or min(position + 1, len(outline))
                )
            except (TypeError, ValueError):
                continue
            if section_index in grouped and len(grouped[section_index]) < 4:
                grouped[section_index].append(item)

        expected = ScriptWriter._shot_counts(outline)
        if any(len(grouped[item.index]) < expected[item.index] for item in outline):
            # 模型若让一个镜头虚占过长章节，直接回退到确定性的多镜头生成。
            return []

        blocks: list[ScriptBlock] = []
        cursor = 0
        for section in outline:
            items = grouped[section.index]
            durations = ScriptWriter._allocate_seconds(section.estimated_seconds, len(items))
            section_start = len(blocks)
            for shot_number, (item, duration) in enumerate(zip(items, durations, strict=True), 1):
                dialogue = ScriptWriter._dialogue_text(
                    str(item.get("narration_or_dialogue") or ""),
                    skill,
                    idea,
                    instruction=instruction,
                    forbidden_texts=forbidden_texts,
                )
                if not dialogue:
                    return []
                try:
                    blocks.append(
                        ScriptBlock(
                            index=len(blocks) + 1,
                            outline_section_index=section.index,
                            title=str(item.get("title") or f"{section.title} · 镜头 {shot_number}"),
                            purpose=str(item.get("purpose") or section.purpose),
                            start_seconds=cursor,
                            end_seconds=cursor + duration,
                            narration_or_dialogue=dialogue,
                            visual_direction=str(
                                item.get("visual_direction") or "使用与台词互补的主体动作和环境细节"
                            ),
                            shot_type=str(item.get("shot_type") or "中景"),
                            camera_movement=str(
                                item.get("camera_movement") or "固定机位，轻微推近"
                            ),
                            on_screen_text=str(item.get("on_screen_text") or ""),
                            content_flag=str(item.get("content_flag") or "creative"),
                        )
                    )
                except (TypeError, ValueError):
                    return []
                cursor += duration
            section_dialogue = "\n".join(
                block.narration_or_dialogue for block in blocks[section_start:]
            )
            if spoken_character_count(section_dialogue) < minimum_spoken_characters(
                section.estimated_seconds
            ):
                return []
        return blocks

    @staticmethod
    def _dialogue_text(
        text: str,
        skill: SkillContent,
        idea: str,
        *,
        instruction: str | None = None,
        forbidden_texts: list[str] | None = None,
    ) -> str:
        roster = extract_skill_characters(skill)
        speaker = next((name for name in roster if name.casefold() in idea.casefold()), None)
        default_speaker = speaker or (roster[0] if roster else "旁白")
        candidates = [name for name in roster if name.casefold() not in idea.casefold()]
        if not candidates and len(roster) > 1:
            candidates = roster[1:]
        friend_replacement = "、".join(candidates[:2]) if candidates else default_speaker
        speaker_lookup = {name.casefold(): name for name in roster}
        allowed_speakers = {**speaker_lookup, "旁白": "旁白", "画外音": "画外音", "解说": "解说"}
        constraints = [instruction or "", *(forbidden_texts or [])]
        # 兼容模型把多个人物台词塞进同一行的情况，先按下一个人物标签断行。
        prepared = re.sub(
            r"\s+(?=(?:[A-Za-z][A-Za-z0-9_-]{0,11}|[\u4e00-\u9fff]{1,8})[：:])",
            "\n",
            text,
        )
        result: list[str] = []
        for raw_line in prepared.splitlines():
            line = raw_line.strip(" -\t")
            if not line:
                continue
            match = _DIALOGUE_LINE.match(line)
            if match is None:
                return ""
            raw_speaker = match.group("speaker")
            if raw_speaker in {"朋友", "朋友们"}:
                line_speaker = candidates[0] if candidates else default_speaker
            else:
                line_speaker = allowed_speakers.get(raw_speaker.casefold(), "")
            if not line_speaker:
                return ""
            body = match.group("body").strip()
            body = body.replace("朋友们", friend_replacement).replace("朋友", friend_replacement)
            body = re.sub(r"^[（(\[].{0,30}[）)\]]\s*", "", body).strip()
            if not body or body == "待补充":
                return ""
            if any(_looks_like_instruction_leak(body, value) for value in constraints):
                return ""
            if any(pattern.search(body) for pattern in _META_DIALOGUE_PATTERNS):
                return ""
            if any(pattern.search(body) for pattern in _STAGE_DIRECTION_PATTERNS):
                return ""
            result.append(f"{line_speaker}：{body}")
        return "\n".join(result)

    @staticmethod
    def _shot_counts(outline: list[ScriptOutlineSection]) -> dict[int, int]:
        counts = {item.index: 1 for item in outline}
        remaining = max(0, 40 - len(outline))
        for item in outline:
            extra = min(3, max(0, math.ceil(item.estimated_seconds / 30) - 1), remaining)
            counts[item.index] += extra
            remaining -= extra
        return counts

    @staticmethod
    def _allocate_seconds(total: int, count: int) -> list[int]:
        base, remainder = divmod(total, count)
        return [base + (1 if index < remainder else 0) for index in range(count)]

    @staticmethod
    def _fallback(
        idea: str,
        brief: ScriptBrief,
        outline: list[ScriptOutlineSection],
        skill: SkillContent,
        instruction: str | None,
    ) -> list[ScriptBlock]:
        visual = skill.category_essence.visual_signature or skill.visual_focus
        roster = extract_skill_characters(skill) or ["旁白"]
        cursor = 0
        blocks: list[ScriptBlock] = []
        shot_counts = ScriptWriter._shot_counts(outline)
        shot_types = ("人物特写", "双人中景", "过肩镜头", "环境全景", "反应近景", "手部特写")
        movements = (
            "固定机位，台词转折处轻推",
            "缓慢横移，跟随说话人切换主体",
            "手持轻跟，动作发生时保持人物居中",
            "先给环境全景，再切人物反应",
            "从过肩位缓慢推近",
            "关键细节处快速切特写",
        )
        for section in outline:
            count = shot_counts[section.index]
            durations = ScriptWriter._allocate_seconds(section.estimated_seconds, count)
            for shot_number, duration in enumerate(durations, 1):
                target_rate = TARGET_SPOKEN_CHARS_PER_SECOND
                if instruction and any(
                    marker in instruction for marker in ("太短", "加长", "展开", "详细", "丰富")
                ):
                    target_rate = 3.5
                elif instruction and any(marker in instruction for marker in ("精简", "缩短")):
                    target_rate = 2.4
                target_chars = min(5_200, max(3, round(duration * target_rate)))
                text = ScriptWriter._natural_dialogue(
                    idea=idea,
                    section=section,
                    roster=roster,
                    shot_number=shot_number,
                    global_index=len(blocks),
                    target_chars=target_chars,
                    creative=brief.creativity in {"creative", "exploratory"},
                )
                visual_hint = (
                    visual[len(blocks) % len(visual)]
                    if visual
                    else "人物动作与环境细节交替呈现，画面不复述台词"
                )
                blocks.append(
                    ScriptBlock(
                        index=len(blocks) + 1,
                        outline_section_index=section.index,
                        title=f"{section.title} · 镜头 {shot_number}",
                        purpose=section.purpose,
                        start_seconds=cursor,
                        end_seconds=cursor + duration,
                        narration_or_dialogue=text,
                        visual_direction=visual_hint,
                        shot_type=shot_types[len(blocks) % len(shot_types)],
                        camera_movement=movements[len(blocks) % len(movements)],
                        on_screen_text=(
                            section.key_points[(shot_number - 1) % len(section.key_points)][:36]
                            if section.key_points
                            else section.title
                        ),
                        content_flag="creative",
                    )
                )
                cursor += duration
        return blocks

    @staticmethod
    def _natural_dialogue(
        *,
        idea: str,
        section: ScriptOutlineSection,
        roster: list[str],
        shot_number: int,
        global_index: int,
        target_chars: int,
        creative: bool,
    ) -> str:
        topic = re.sub(r"\s+", "", idea).strip("，。！？!?；;")[:64]
        lead = roster[0]
        friend = roster[1] if len(roster) > 1 else lead
        third = roster[2] if len(roster) > 2 else friend
        if any(marker in topic for marker in ("游泳", "海边", "下水", "泳圈")):
            # 离线/Mock 模式也必须交付可以直接表演的台词。这里不复述创意或写剧情摘要，
            # 而是把已识别的固定人物放进一个完整的问答—尝试—反转对话链。
            turns = [
                (lead, f"{friend}，你抱着泳圈站那么远干什么？过来啊。"),
                (friend, "我先看看浪，今天这个水好像有点深。"),
                (third, "你刚才在路上还说自己水性特别好，现在怎么不动了？"),
                (friend, "我说的是我特别喜欢看别人游，没说我自己会。"),
                (lead, "等一下，所以你是真的不会游泳？"),
                (friend, "会一点，准确地说，我会在浅水里站着。"),
                (third, "那不叫会游泳，那叫泡脚。"),
                (lead, "行了，先别笑他。你抓住我的手，我们从呼吸开始。"),
                (friend, "能不能从不呛水开始？我对这个要求比较高。"),
                (third, "我有个办法，只要下水前先憋一大口气——"),
                (lead, f"{third}，你的偏方先收起来，别把他教得更紧张。"),
                (friend, "我已经听见偏方两个字了，现在更不敢下去了。"),
                (lead, "看着我，脸碰到水就慢慢吐气，抬头再吸气。"),
                (friend, "慢慢吐是多慢？能不能给个具体数字？"),
                (third, "你现在说话这么利索，说明气肯定够用。"),
                (lead, "别抬杠。来，一、二、三，低头。"),
                (friend, "等会儿！刚才那个三是不是数得太快了？"),
                (lead, "你连水都没碰到，先把眼睛睁开。"),
                (third, "他抓你的胳膊比抓救生圈还紧，我觉得你比较危险。"),
                (friend, "我这是尊重教练，绝对不是害怕。"),
                (lead, "好，手松一点，腿往后伸，我托着你。"),
                (friend, "你确定托住了吧？我怎么感觉脚已经没底了？"),
                (lead, "托住了。现在轻轻打腿，别像跟海水吵架一样。"),
                (third, "对，水花都打到岸上了，人还在原地。"),
                (friend, "至少说明我的腿有力量，只是方向不太明确。"),
                (lead, "这次好多了，你先别急着抬头，再往前一点。"),
                (friend, "我好像真的动了！你们看见没有？"),
                (third, "看见了，你游了半米，然后把自己吓站起来了。"),
                (friend, "半米也是历史性突破，麻烦尊重一下新纪录。"),
                (lead, "再来一次，这回我只扶一下，你自己保持平衡。"),
                (friend, "你说只扶一下的时候，为什么已经往后退了？"),
                (third, "因为他发现你现在游得比跑得快，怕你追上来。"),
                (lead, "别听他的，继续看前面，你已经会换气了。"),
                (friend, "原来没那么可怕，我刚才到底在岸上磨蹭什么？"),
                (third, "大概是在给这半米的纪录做心理建设。"),
                (friend, f"{third}，你笑得这么开心，下一位就你来。"),
                (third, "我负责理论指导就行，实践部分还是交给专业人士。"),
                (lead, "谁也别跑，今天既然来了，就一起把基础动作学会。"),
            ]
        else:
            turns = [
                (lead, "先等等，你刚才说的和我看到的好像不是一回事。"),
                (friend, "我也觉得不对，要不我们先从最开始那一步查？"),
                (third, "别急着猜，谁先把当时发生的事完整说一遍。"),
                (lead, "好，我来。前面都很正常，变化就是从这里开始的。"),
                (friend, "那我明白了，我们一直盯着结果，反而漏掉了前面的原因。"),
                (third, "先试一次就知道了，情况不对我们马上停。"),
                (lead, "行，我负责第一步，你们两个帮我看着旁边。"),
                (friend, "等等，刚才这里是不是动了一下？"),
                (third, "我也看见了，这说明我们的方向没有错。"),
                (lead, "那就继续，不过这次慢一点，别再漏掉细节。"),
                (friend, "果然又出现了，而且比刚才更明显。"),
                (third, "现在不用猜了，前后两件事就是连在一起的。"),
                (lead, "再做最后一次，如果结果一样，我们就能确认。"),
                (friend, "来吧，我准备好了。"),
                (third, "这次对了，问题果然一直藏在最不起眼的地方。"),
                (lead, "难怪我们刚开始谁都没发现，原来答案就在眼前。"),
            ]
        if creative:
            turns.extend(
                [
                    (friend, "你先别急着高兴，我怎么觉得事情还没结束？"),
                    (third, "你这句话一说出来，我突然有种不太好的预感。"),
                    (lead, "行，先把眼前这一步做好，真有变化我们再一起处理。"),
                ]
            )
        lines: list[str] = []
        cursor = global_index
        cycle = 0
        while spoken_character_count("\n".join(lines)) < target_chars:
            speaker, body = turns[(cursor + cycle) % len(turns)]
            if cycle >= len(turns):
                ordinal = cycle // len(turns) + 2
                body = (
                    f"我们再确认第{ordinal}次，这回谁发现不对就立刻说，别一个人硬撑。"
                )
            lines.append(f"{speaker}：{body}")
            cycle += 1
            if len("\n".join(lines)) >= 5_800:
                break
        return "\n".join(lines)


class ScriptReviewer:
    name = "script_reviewer"
    version = "1.1.0"

    def review(
        self,
        *,
        brief: ScriptBrief,
        blocks: list[ScriptBlock],
        skill: SkillContent,
    ) -> ScriptValidationReport:
        hard_errors: list[str] = []
        warnings: list[str] = []
        if not blocks:
            hard_errors.append("脚本没有可评估段落")
        if any(item.content_flag == "verify" for item in blocks) and not brief.allow_web_search:
            warnings.append("存在待核验事实，但本次未启用联网核验")
        if any(not item.visual_direction.strip() for item in blocks):
            hard_errors.append("存在缺少画面建议的段落")
        ordered = sorted(blocks, key=lambda item: (item.start_seconds, item.end_seconds))
        if blocks != ordered:
            hard_errors.append("脚本块没有按开始时间排序")
        if ordered and ordered[0].start_seconds > 1:
            hard_errors.append("时间轴开头存在明显空档")
        for previous, current in pairwise(ordered):
            if current.start_seconds < previous.end_seconds:
                hard_errors.append("脚本块时间范围发生重叠")
                break
            if current.start_seconds - previous.end_seconds > 2:
                hard_errors.append("脚本块之间存在超过 2 秒的空档")
                break
        actual = max((item.end_seconds for item in blocks), default=0)
        if actual > brief.target_duration_seconds + 1:
            hard_errors.append("脚本时间轴超过目标时长")
        missing_tail = brief.target_duration_seconds - actual
        if missing_tail > max(2, round(brief.target_duration_seconds * 0.15)):
            hard_errors.append("脚本时间轴明显短于目标时长")
        elif missing_tail > 2:
            warnings.append("时间轴结尾仍有未覆盖时长")
        duration_delta = abs(actual - brief.target_duration_seconds)
        timeline_fit = max(
            0, 100 - math.floor(duration_delta * 100 / max(1, brief.target_duration_seconds))
        )
        spoken_chars = sum(spoken_character_count(item.narration_or_dialogue) for item in blocks)
        occupied_seconds = sum(item.end_seconds - item.start_seconds for item in blocks)
        expected_chars = max(1, round(occupied_seconds * TARGET_SPOKEN_CHARS_PER_SECOND))
        density_ratio = spoken_chars / expected_chars
        density_fit = max(0, 100 - round(abs(1 - density_ratio) * 100))
        duration_fit = round(timeline_fit * 0.55 + density_fit * 0.45)
        if spoken_chars < minimum_spoken_characters(occupied_seconds):
            hard_errors.append("对白字数不足以支撑当前时间轴，请补充台词或缩短镜头")
        elif density_ratio > 1.75:
            hard_errors.append("对白密度过高，实际口播无法在标注时长内完成")
        elif density_ratio > 1.35:
            warnings.append("对白偏密，建议朗读后调整镜头时长")
        skill_signals = (
            skill.category_essence.content_core
            + skill.category_essence.narration_copywriting
            + skill.category_essence.visual_signature
        )
        skill_alignment = 88 if skill_signals else 62
        shootability = 92 if all(item.visual_direction for item in blocks) else 45
        factuality = 92 if all(item.content_flag != "verify" for item in blocks) else 70
        originality = 92
        goal_coverage = 90 if blocks and all(item.purpose for item in blocks) else 55
        scores = [
            goal_coverage,
            skill_alignment,
            factuality,
            shootability,
            originality,
            duration_fit,
        ]
        overall = round(sum(scores) / len(scores))
        if timeline_fit < 85:
            warnings.append("时间轴覆盖与目标时长偏差超过 15%")
        if density_fit < 75:
            warnings.append("对白字数与标注时长不匹配")
        return ScriptValidationReport(
            overall_score=overall,
            goal_coverage=goal_coverage,
            skill_alignment=skill_alignment,
            factuality=factuality,
            shootability=shootability,
            originality=originality,
            duration_fit=duration_fit,
            passed=(
                not hard_errors
                and overall >= 75
                and timeline_fit >= 85
                and density_fit >= 65
            ),
            hard_errors=hard_errors,
            warnings=warnings,
            strengths=["段落职责清晰", "口播与画面分轨表达", "保留 Skill 版本与运行 Trace"],
        )
