"use client";

import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import type { CSSProperties } from "react";

import {
  createScriptProject,
  deleteScriptDraft,
  generateScriptDraft,
  getScriptExportUrl,
  getScriptProject,
  listScriptProjects,
  listSkills,
  planScriptOutline,
  reviseScriptOutline,
  suggestScriptTitles,
  updateScriptDraft,
  updateScriptOutline,
  updateScriptProjectTitle,
} from "@/lib/api/client";
import type {
  ScriptBrief,
  ScriptDraft,
  ScriptProject,
  ScriptWorkspace,
  Skill,
} from "@/lib/api/types";

interface Props {
  open: boolean;
  onOpenTrace: (traceId: string) => void;
}

const DEFAULT_BRIEF: ScriptBrief = {
  platform: "B站",
  target_duration_seconds: 180,
  goal: "讲清楚主题并让观众获得明确收获",
  audience: "泛兴趣用户",
  tone: "轻松",
  format: "角色对白 + 分镜",
  creativity: "balanced",
  must_include: [],
  avoid: [],
  allow_web_search: false,
  max_tokens: 8000,
  max_cost_usd: 0.08,
};

const CREATIVITY_OPTIONS: Array<{
  value: ScriptBrief["creativity"];
  label: string;
  description: string;
}> = [
  { value: "conservative", label: "忠实补全", description: "只补齐必要细节，严格贴合输入。" },
  { value: "balanced", label: "风格扩写", description: "保持核心想法，按 SKILL 补充冲突与节奏。" },
  { value: "creative", label: "主动再创", description: "加入新情节、动作和反转，不局限于原始描述。" },
  { value: "exploratory", label: "自由发散", description: "允许支线与更大胆设定，最后回收主题。" },
];

const SHOT_OPTIONS = [
  "中景", "近景", "特写", "全景", "远景", "大远景", "大特写", "双人镜头", "过肩镜头", "主观镜头",
];

const CAMERA_OPTIONS = [
  "固定机位", "缓慢推近", "平移跟拍", "缓慢拉远", "横向摇镜", "纵向摇镜", "手持跟拍", "环绕拍摄", "升降镜头", "快速甩镜", "变焦推进",
];

const RECOMMENDED_SHOTS = new Set(["中景", "近景", "特写"]);
const RECOMMENDED_CAMERAS = new Set(["固定机位", "缓慢推近", "平移跟拍"]);

const SCORE_LABELS: Array<[keyof NonNullable<ScriptDraft["validation"]>, string]> = [
  ["goal_coverage", "目标覆盖"],
  ["skill_alignment", "Skill 契合"],
  ["factuality", "事实可靠"],
  ["shootability", "可拍摄性"],
  ["originality", "原创性"],
  ["duration_fit", "时长适配"],
];

function skillLabel(skill: Skill, skills: Skill[]) {
  const duplicates = skills.filter((item) => item.display_name === skill.display_name);
  if (duplicates.length < 2) return skill.display_name;
  const date = new Date(skill.created_at);
  const suffix = Number.isNaN(date.valueOf())
    ? skill.id.slice(0, 6)
    : date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  return `${skill.display_name} · ${suffix}`;
}

function formatTime(seconds: number) {
  const safe = Math.max(0, Math.round(seconds));
  return `${String(Math.floor(safe / 60)).padStart(2, "0")}:${String(safe % 60).padStart(2, "0")}`;
}

function normalizeOutline(outline: ScriptDraft["outline"]) {
  return outline.map((item, index) => ({ ...item, index: index + 1 }));
}

function timingIssues(
  block: ScriptDraft["blocks"][number],
  position: number,
  blocks: ScriptDraft["blocks"],
  targetSeconds: number,
) {
  const issues: string[] = [];
  const previous = blocks[position - 1];
  const next = blocks[position + 1];
  if (!previous && block.start_seconds > 1) {
    issues.push(`开头空档 ${block.start_seconds} 秒`);
  }
  if (previous && block.start_seconds < previous.end_seconds) {
    issues.push(`与上一镜头重叠 ${previous.end_seconds - block.start_seconds} 秒`);
  }
  if (previous && block.start_seconds - previous.end_seconds > 2) {
    issues.push(`与上一镜头空档 ${block.start_seconds - previous.end_seconds} 秒`);
  }
  if (next && block.end_seconds > next.start_seconds) {
    issues.push(`与下一镜头重叠 ${block.end_seconds - next.start_seconds} 秒`);
  }
  if (block.end_seconds > targetSeconds) {
    issues.push(`超出目标时长 ${block.end_seconds - targetSeconds} 秒`);
  }
  if (!next && targetSeconds - block.end_seconds > 2) {
    issues.push(`结尾空档 ${targetSeconds - block.end_seconds} 秒`);
  }
  return issues;
}

export function ScriptStudio({ open, onOpenTrace }: Props) {
  const [projects, setProjects] = useState<ScriptProject[]>([]);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [workspace, setWorkspace] = useState<ScriptWorkspace | null>(null);
  const [selectedVersion, setSelectedVersion] = useState<number | null>(null);
  const [title, setTitle] = useState("");
  const [videoTitle, setVideoTitle] = useState("");
  const [titleSuggestions, setTitleSuggestions] = useState<string[]>([]);
  const [titleReferences, setTitleReferences] = useState<string[]>([]);
  const [titleBusy, setTitleBusy] = useState(false);
  const [idea, setIdea] = useState("");
  const [skillId, setSkillId] = useState("");
  const [brief, setBrief] = useState<ScriptBrief>(DEFAULT_BRIEF);
  const [instruction, setInstruction] = useState("");
  const [outlineEdits, setOutlineEdits] = useState<ScriptDraft["outline"]>([]);
  const [overallNote, setOverallNote] = useState("");
  const [blockEdits, setBlockEdits] = useState<ScriptDraft["blocks"]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showCreate, setShowCreate] = useState(false);

  const refreshList = useCallback(async () => {
    const [projectItems, skillItems] = await Promise.all([listScriptProjects(), listSkills()]);
    setProjects(projectItems);
    const published = skillItems.filter((item) => item.status === "published" && item.active_version);
    setSkills(published);
    setSkillId((current) => current || published[0]?.id || "");
  }, []);

  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(() => {
      refreshList().catch((reason: unknown) => {
        setError(reason instanceof Error ? reason.message : "脚本工作区加载失败");
      });
    }, 0);
    return () => window.clearTimeout(timer);
  }, [open, refreshList]);

  const currentDraft = useMemo(() => {
    if (!workspace?.drafts.length) return null;
    return workspace.drafts.find((item) => item.version === selectedVersion) ?? workspace.drafts[0];
  }, [selectedVersion, workspace]);

  const suggestionProjectId = currentDraft?.status === "outline" ? workspace?.project.id : null;
  const suggestionSkillId = currentDraft?.status === "outline" ? workspace?.project.source_skill_id : null;
  const suggestionSkillVersion = currentDraft?.status === "outline" ? workspace?.project.source_skill_version : null;
  const suggestionIdea = currentDraft?.status === "outline" ? workspace?.project.idea : null;

  const timelineMax = useMemo(() => Math.max(
    workspace?.project.brief.target_duration_seconds ?? 1,
    ...blockEdits.map((block) => block.end_seconds),
  ), [blockEdits, workspace?.project.brief.target_duration_seconds]);

  const hasUnsavedChanges = useMemo(() => {
    if (!currentDraft) return false;
    if (currentDraft.status === "outline") {
      return JSON.stringify(outlineEdits) !== JSON.stringify(currentDraft.outline)
        || overallNote !== (currentDraft.overall_note ?? "");
    }
    return JSON.stringify(blockEdits) !== JSON.stringify(currentDraft.blocks);
  }, [blockEdits, currentDraft, outlineEdits, overallNote]);

  const scriptNumbers = useMemo(() => {
    const result = new Map<number, number>();
    workspace?.drafts
      .filter((draft) => draft.blocks.length > 0)
      .sort((left, right) => left.created_at.localeCompare(right.created_at))
      .forEach((draft, index) => result.set(draft.version, index + 1));
    return result;
  }, [workspace]);

  const orderedDrafts = useMemo(() => [...(workspace?.drafts ?? [])].sort((left, right) => {
    if (left.status === "outline") return right.status === "outline" ? 0 : -1;
    if (right.status === "outline") return 1;
    return (scriptNumbers.get(left.version) ?? left.version)
      - (scriptNumbers.get(right.version) ?? right.version);
  }), [scriptNumbers, workspace?.drafts]);

  const hasPendingOutlineNotes = useMemo(() => (
    overallNote.trim().length > 0 || outlineEdits.some((section) => section.user_note?.trim())
  ), [outlineEdits, overallNote]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setOutlineEdits(
        currentDraft?.outline.map((item) => ({ ...item, key_points: [...item.key_points] })) ?? [],
      );
      setBlockEdits(currentDraft?.blocks.map((item) => ({ ...item })) ?? []);
      setOverallNote(currentDraft?.overall_note ?? "");
    }, 0);
    return () => window.clearTimeout(timer);
  }, [currentDraft]);

  useEffect(() => {
    const timer = window.setTimeout(() => setVideoTitle(workspace?.project.video_title ?? ""), 0);
    return () => window.clearTimeout(timer);
  }, [workspace?.project.id, workspace?.project.video_title]);

  useEffect(() => {
    if (!suggestionProjectId || !suggestionSkillId || !suggestionSkillVersion || !suggestionIdea) return;
    let canceled = false;
    const timer = window.setTimeout(() => {
      setTitleSuggestions([]);
      setTitleReferences([]);
      setTitleBusy(true);
      suggestScriptTitles({
        skillId: suggestionSkillId,
        skillVersion: suggestionSkillVersion,
        projectId: suggestionProjectId,
        idea: suggestionIdea,
      }).then((result) => {
        if (!canceled) {
          setTitleSuggestions(result.items);
          setTitleReferences(result.references);
        }
      }).catch((reason: unknown) => {
        if (!canceled) setError(reason instanceof Error ? reason.message : "标题参考加载失败");
      }).finally(() => {
        if (!canceled) setTitleBusy(false);
      });
    }, 0);
    return () => { canceled = true; window.clearTimeout(timer); };
  }, [suggestionIdea, suggestionProjectId, suggestionSkillId, suggestionSkillVersion]);

  useEffect(() => {
    const guard = (event: BeforeUnloadEvent) => {
      if (!hasUnsavedChanges) return;
      event.preventDefault();
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [hasUnsavedChanges]);

  async function run(
    action: () => Promise<ScriptWorkspace>,
    selectResult?: (next: ScriptWorkspace) => number | null,
  ) {
    setBusy(true);
    setError(null);
    try {
      const next = await action();
      setWorkspace(next);
      setSelectedVersion(selectResult
        ? selectResult(next)
        : next.drafts.find((draft) => draft.version === selectedVersion)?.version
          ?? next.drafts[0]?.version
          ?? null);
      setProjects((items) => [next.project, ...items.filter((item) => item.id !== next.project.id)]);
      return next;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "操作失败");
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function openProject(projectId: string) {
    if (workspace?.project.id !== projectId && hasUnsavedChanges && !window.confirm("当前修改还没有保存，确定切换项目吗？")) return;
    setTitleSuggestions([]);
    setTitleReferences([]);
    await run(() => getScriptProject(projectId));
    setShowCreate(false);
  }

  function selectDraft(version: number) {
    if (version === selectedVersion) return;
    if (hasUnsavedChanges && !window.confirm("当前修改还没有保存，确定切换版本吗？")) return;
    setSelectedVersion(version);
  }

  function openCreateModal() {
    if (hasUnsavedChanges && !window.confirm("当前修改还没有保存，确定新建项目吗？")) return;
    setShowCreate(true);
  }

  async function createProject() {
    const selectedSkill = skills.find((item) => item.id === skillId);
    if (!selectedSkill || !title.trim() || !idea.trim()) return;
    const created = await run(() => createScriptProject({
      title: title.trim(),
      videoTitle: title.trim(),
      idea: idea.trim(),
      skillId,
      skillVersion: selectedSkill.active_version ?? undefined,
      brief,
    }));
    if (created) {
      setShowCreate(false);
      setTitle("");
      setTitleSuggestions([]);
      setTitleReferences([]);
      setIdea("");
    }
  }

  function updateOutlineItem(position: number, value: Partial<ScriptDraft["outline"][number]>) {
    setOutlineEdits((items) => items.map((item) => (
      item.index === position + 1 ? { ...item, ...value } : item
    )));
  }

  function moveOutlineItem(position: number, direction: -1 | 1) {
    setOutlineEdits((items) => {
      const target = position + direction;
      if (target < 0 || target >= items.length) return items;
      const next = [...items];
      [next[position], next[target]] = [next[target], next[position]];
      return normalizeOutline(next);
    });
  }

  function removeOutlineItem(position: number) {
    setOutlineEdits((items) => normalizeOutline(items.filter((_, index) => index !== position)));
  }

  function addOutlineItem() {
    setOutlineEdits((items) => normalizeOutline([...items, {
      index: items.length + 1,
      title: "新增段落",
      purpose: "补充这一段要发生的内容",
      estimated_seconds: 20,
      key_points: ["补充核心事件"],
      user_note: "",
    }]));
  }

  function updateBlockItem(index: number, value: Partial<ScriptDraft["blocks"][number]>) {
    setBlockEdits((items) => items.map((item) => (
      item.index === index ? { ...item, ...value } : item
    )));
  }

  async function saveOutline(andGenerate: boolean) {
    if (!workspace) return;
    const normalized = normalizeOutline(outlineEdits).map((section) => ({
      ...section,
      title: section.title.trim(),
      purpose: section.purpose.trim(),
      key_points: section.key_points.map((point) => point.trim()).filter(Boolean),
    }));
    if (!normalized.length || normalized.some((section) => !section.title || !section.purpose)) {
      setError("每个提纲段落都需要标题和本段内容");
      return;
    }
    const totalSeconds = normalized.reduce((total, section) => total + section.estimated_seconds, 0);
    if (totalSeconds !== workspace.project.brief.target_duration_seconds) {
      setError(`提纲总时长需要等于 ${workspace.project.brief.target_duration_seconds} 秒，当前为 ${totalSeconds} 秒`);
      return;
    }
    if (andGenerate && hasPendingOutlineNotes) {
      setError("还有未应用的批注：请先让 Agent 按建议重写，或清空批注后再确认生成");
      return;
    }
    await run(async () => {
      const saved = await updateScriptOutline(workspace.project.id, normalized, overallNote);
      if (!andGenerate) return saved;
      return generateScriptDraft(workspace.project.id);
    }, andGenerate
      ? (next) => next.drafts.find((draft) => draft.blocks.length > 0)?.version ?? null
      : undefined);
  }

  async function reviseOutlineWithAgent() {
    if (!workspace) return;
    const normalized = normalizeOutline(outlineEdits);
    const totalSeconds = normalized.reduce((total, section) => total + section.estimated_seconds, 0);
    if (totalSeconds !== workspace.project.brief.target_duration_seconds) {
      setError(`提纲总时长需要等于 ${workspace.project.brief.target_duration_seconds} 秒，当前为 ${totalSeconds} 秒`);
      return;
    }
    await run(async () => {
      await updateScriptOutline(workspace.project.id, normalized, overallNote);
      return reviseScriptOutline(workspace.project.id, "");
    });
  }

  async function saveVideoTitle(nextTitle = videoTitle) {
    if (!workspace || !nextTitle.trim()) return;
    const projectId = workspace.project.id;
    setVideoTitle(nextTitle);
    setBusy(true);
    setError(null);
    try {
      const next = await updateScriptProjectTitle(projectId, nextTitle.trim());
      setWorkspace((current) => current?.project.id === projectId
        ? { ...current, project: next.project }
        : current);
      setProjects((items) => [next.project, ...items.filter((item) => item.id !== next.project.id)]);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "标题保存失败");
    } finally {
      setBusy(false);
    }
  }

  async function removeCurrentDraft() {
    if (!workspace || !currentDraft) return;
    const label = currentDraft.status === "outline"
      ? "当前提纲"
      : `脚本 ${scriptNumbers.get(currentDraft.version) ?? currentDraft.version}`;
    if (!window.confirm(`只删除${label}？项目和其他脚本版本会保留。`)) return;
    await run(() => deleteScriptDraft(workspace.project.id, currentDraft.version));
  }

  const flowStage = !currentDraft ? 1 : currentDraft.status === "outline" ? 2 : 3;

  if (!open) return null;

  return (
    <section className="script-studio" aria-label="脚本工作区">
      {error && <div className="script-error" role="alert">{error}</div>}

      <div className={`script-studio-grid ${workspace ? "" : "is-empty"}`}>
        <aside className="script-project-rail">
          <div className="script-rail-title"><span>项目</span><b>{projects.length}</b></div>
          <button className="script-new-project" onClick={openCreateModal} type="button">＋ 新建脚本</button>
          {projects.map((project) => (
            <button
              className={workspace?.project.id === project.id ? "active" : ""}
              key={project.id}
              onClick={() => void openProject(project.id)}
              type="button"
            >
              <small>{project.source_skill_name}</small>
              <strong>{project.title}</strong>
              <span>{project.video_title || project.idea}</span>
              <i>{project.status === "draft_ready" ? "已有成稿" : project.status === "outline_ready" ? "提纲待确认" : "等待规划"}</i>
            </button>
          ))}
          {!projects.length && <p className="script-empty-tip">还没有脚本项目。</p>}
        </aside>

        <main className="script-editor">
          {!workspace ? (
            <div className="script-welcome">
              <h2>从一句想法开始</h2>
              <p>先修改提纲，再生成对白、分镜和运镜。</p>
              <button className="primary-button" onClick={openCreateModal} type="button">新建脚本</button>
            </div>
          ) : (
            <>
              <div className="script-editor-head">
                <div>
                  <span>{workspace.project.title} · {workspace.project.source_skill_name}</span>
                  <h2>{workspace.project.video_title || workspace.project.title}</h2>
                  <p>{workspace.project.idea}</p>
                </div>
                {workspace.drafts.length > 0 && (
                  <div className="script-version-tabs">
                    {orderedDrafts.map((draft) => (
                      <button
                        className={currentDraft?.version === draft.version ? "active" : ""}
                        key={draft.id}
                        onClick={() => selectDraft(draft.version)}
                        type="button"
                      >
                        {draft.status === "outline" ? "提纲" : `脚本 ${scriptNumbers.get(draft.version) ?? draft.version}`}
                      </button>
                    ))}
                    <button className="danger" disabled={busy} onClick={() => void removeCurrentDraft()} type="button">删除当前</button>
                  </div>
                )}
              </div>

              <ol className="script-flow-steps" aria-label="脚本创作进度">
                {["创意设定", "提纲确认", "脚本细化"].map((label, index) => {
                  const step = index + 1;
                  return (
                    <li className={step === flowStage ? "active" : step < flowStage ? "done" : ""} key={label}>
                      <span>{step < flowStage ? "✓" : step}</span><b>{label}</b>
                    </li>
                  );
                })}
              </ol>

              {!currentDraft && (
                <div className="script-next-step">
                  <span>1</span>
                  <div><strong>生成提纲</strong><p>Agent 会结合人物、标题规律、受众和创意幅度规划结构。</p></div>
                  <button className="primary-button" disabled={busy} onClick={() => void run(() => planScriptOutline(workspace.project.id))} type="button">{busy ? "规划中…" : "生成提纲"}</button>
                </div>
              )}

              {currentDraft?.status === "outline" && (
                <div className="script-outline editable">
                  <section className="script-title-reference" aria-labelledby="script-title-reference-heading">
                    <header>
                      <div><span>参考来源</span><h3 id="script-title-reference-heading">视频标题</h3><p>先看这个 Skill 使用的原视频标题，再选择同格式建议或自行修改。</p></div>
                      {titleBusy && <i aria-live="polite">正在读取参考标题…</i>}
                    </header>
                    {titleReferences.length > 0 && <div className="script-title-originals"><b>原视频标题</b><ol>{titleReferences.map((item) => <li key={item}>{item}</li>)}</ol></div>}
                    <div className="script-title-editor">
                      <input aria-label="最终视频标题" maxLength={160} onChange={(event) => setVideoTitle(event.target.value)} value={videoTitle} />
                      <button className="secondary-button" disabled={busy || !videoTitle.trim()} onClick={() => void saveVideoTitle()} type="button">保存标题</button>
                    </div>
                    <div className="script-title-suggestions" aria-live="polite"><b>同格式建议</b>
                      {titleSuggestions.map((item) => (
                        <button className={videoTitle === item ? "active" : ""} disabled={busy} key={item} onClick={() => void saveVideoTitle(item)} type="button">
                          <span>参考</span>{item}
                        </button>
                      ))}
                      {!titleBusy && !titleSuggestions.length && <p>暂时无法生成建议，可以直接编辑上方标题。</p>}
                    </div>
                  </section>

                  <div className="section-heading script-outline-heading">
                    <div><span>结构编辑</span><h3>分段提纲</h3><p>每一段要发生什么，都可以直接修改。</p></div>
                    <b>{outlineEdits.reduce((total, section) => total + section.estimated_seconds, 0)} / {workspace.project.brief.target_duration_seconds} 秒</b>
                  </div>
                  {outlineEdits.map((section, position) => {
                    return (
                      <article key={`${currentDraft.id}-${section.index}`}>
                        <header className="script-outline-card-head">
                          <div className="script-outline-index"><span>{String(section.index).padStart(2, "0")}</span><small>段落</small></div>
                          <div className="script-outline-metrics">
                            <label><span>参考时长</span><input aria-label={`第 ${section.index} 段参考时长`} min={1} onChange={(event) => updateOutlineItem(position, { estimated_seconds: Number(event.target.value) })} type="number" value={section.estimated_seconds} /><b>秒</b></label>
                          </div>
                          <div className="script-outline-order-actions">
                            <button aria-label={`上移第 ${section.index} 段`} disabled={position === 0} onClick={() => moveOutlineItem(position, -1)} type="button">↑</button>
                            <button aria-label={`下移第 ${section.index} 段`} disabled={position === outlineEdits.length - 1} onClick={() => moveOutlineItem(position, 1)} type="button">↓</button>
                            <button aria-label={`删除第 ${section.index} 段`} className="danger" disabled={outlineEdits.length === 1} onClick={() => removeOutlineItem(position)} type="button">删除</button>
                          </div>
                        </header>
                        <div className="script-outline-fields">
                          <label><span>段落标题</span><input aria-label={`第 ${section.index} 段标题`} className="script-inline-title" onChange={(event) => updateOutlineItem(position, { title: event.target.value })} value={section.title} /></label>
                          <div className="script-outline-field-grid">
                            <label><span>本段内容</span><textarea aria-label={`第 ${section.index} 段内容`} onChange={(event) => updateOutlineItem(position, { purpose: event.target.value })} rows={3} value={section.purpose} /></label>
                            <label><span>具体情节（每行一个）</span><textarea aria-label={`第 ${section.index} 段情节`} onChange={(event) => updateOutlineItem(position, { key_points: event.target.value.split("\n") })} placeholder="人物做了什么\n发生了什么变化\n这一段如何结束" rows={3} value={section.key_points.join("\n")} /></label>
                          </div>
                          <label className="script-section-note-label"><span>本段批注 <i>可选</i></span><textarea className="script-section-note" onChange={(event) => updateOutlineItem(position, { user_note: event.target.value })} placeholder="例如：让南山先误解；不要在这里揭晓真相……" rows={2} value={section.user_note ?? ""} /></label>
                        </div>
                      </article>
                    );
                  })}
                  <button className="script-add-outline" onClick={addOutlineItem} type="button">＋ 新增一个提纲段落</button>
                  <label className="script-overall-note"><span>给整个提纲的修改建议</span><textarea onChange={(event) => setOverallNote(event.target.value)} placeholder="例如：整体冲突再强一些，让南山先误解北海，结尾再回收……" rows={3} value={overallNote} /><small>你可以先直接修改上面的正文，也可以让 Agent 根据本段批注和这里的建议重写整个提纲。</small></label>
                  <div className="script-confirm-bar">
                    <p><strong>先把结构改到可拍</strong><span>保存只更新提纲；确认后才会创建脚本 1。</span></p>
                    <div><button className="secondary-button" disabled={busy} onClick={() => void saveOutline(false)} type="button">保存直接修改</button><button className="secondary-button agent-revise-button" disabled={busy || !hasPendingOutlineNotes} onClick={() => void reviseOutlineWithAgent()} type="button">让 Agent 按建议重写</button><button className="primary-button" disabled={busy} onClick={() => void saveOutline(true)} type="button">{busy ? "处理中…" : "确认并生成脚本"}</button></div>
                  </div>
                </div>
              )}

              {currentDraft && currentDraft.blocks.length > 0 && (
                <div className="script-block-list editable">
                  {blockEdits.map((block, position) => {
                    const issues = timingIssues(block, position, blockEdits, workspace.project.brief.target_duration_seconds);
                    const previousEnd = blockEdits[position - 1]?.end_seconds ?? 0;
                    const nextStart = blockEdits[position + 1]?.start_seconds ?? timelineMax;
                    const startMinimum = previousEnd < block.end_seconds ? previousEnd : 0;
                    const endMaximum = nextStart > block.start_seconds ? nextStart : timelineMax;
                    return (
                    <Fragment key={block.index}>
                      {block.outline_section_index && block.outline_section_index !== blockEdits[position - 1]?.outline_section_index && (
                        <div className="script-shot-group-label"><span>提纲 {String(block.outline_section_index).padStart(2, "0")}</span><i /> <b>以下镜头共同完成这一段内容</b></div>
                      )}
                    <article>
                      <header><span>{String(block.index).padStart(2, "0")}</span><div><small>{block.outline_section_index ? `提纲 ${String(block.outline_section_index).padStart(2, "0")} · 镜头 ${String(block.index).padStart(2, "0")}` : `镜头 ${String(block.index).padStart(2, "0")}`}</small><input className="script-inline-title" onChange={(event) => updateBlockItem(block.index, { title: event.target.value })} value={block.title} /><textarea onChange={(event) => updateBlockItem(block.index, { purpose: event.target.value })} rows={1} value={block.purpose} /></div><i>{block.content_flag === "creative" ? "创意内容" : block.content_flag === "verify" ? "待核验" : "有来源"}</i></header>
                      <div className={`script-time-editor ${issues.length ? "has-warning" : ""}`}>
                        <div className="script-time-summary"><b>段落时间</b><span>{formatTime(block.start_seconds)} → {formatTime(block.end_seconds)}</span><i>共 {Math.max(1, block.end_seconds - block.start_seconds)} 秒</i></div>
                        <div
                          className="script-time-overview"
                          style={{
                            "--segment-start": `${(block.start_seconds / timelineMax) * 100}%`,
                            "--segment-width": `${((block.end_seconds - block.start_seconds) / timelineMax) * 100}%`,
                          } as CSSProperties}
                        >
                          <i /><span>本段</span>
                          <small className="start">00:00</small><small className="end">{formatTime(timelineMax)}</small>
                        </div>
                        <div className="script-time-sliders">
                          <label><span>拖动入点 <b>{formatTime(block.start_seconds)}</b></span><input aria-label={`第 ${block.index} 段开始时间`} max={Math.max(0, block.end_seconds - 1)} min={startMinimum} onChange={(event) => updateBlockItem(block.index, { start_seconds: Math.max(startMinimum, Math.min(Number(event.target.value), block.end_seconds - 1)) })} step={1} type="range" value={block.start_seconds} /></label>
                          <label><span>拖动出点 <b>{formatTime(block.end_seconds)}</b></span><input aria-label={`第 ${block.index} 段结束时间`} max={endMaximum} min={Math.min(endMaximum, block.start_seconds + 1)} onChange={(event) => updateBlockItem(block.index, { end_seconds: Math.min(endMaximum, Math.max(Number(event.target.value), block.start_seconds + 1)) })} step={1} type="range" value={block.end_seconds} /></label>
                        </div>
                        {issues.length > 0 && <p className="script-time-warning" role="status">{issues.join("；")}。拖动入点或出点即可修正。</p>}
                      </div>
                      <label className="script-track narration"><b>角色对白</b><textarea onChange={(event) => updateBlockItem(block.index, { narration_or_dialogue: event.target.value })} placeholder={"Zc：海哥，你不是说自己水性特别好吗？\n海哥：我说的是在泳池里！这浪也太大了吧！"} rows={6} value={block.narration_or_dialogue} /></label>
                      <label className="script-track visual"><b>画面 / 分镜</b><textarea onChange={(event) => updateBlockItem(block.index, { visual_direction: event.target.value })} rows={4} value={block.visual_direction} /></label>
                      <div className="script-shot-grid">
                        <label><span>景别</span><select onChange={(event) => updateBlockItem(block.index, { shot_type: event.target.value })} value={block.shot_type}>{!SHOT_OPTIONS.includes(block.shot_type) && <option value={block.shot_type}>{block.shot_type}</option>}{SHOT_OPTIONS.map((item) => <option key={item} value={item}>{RECOMMENDED_SHOTS.has(item) ? `推荐 · ${item}` : item}</option>)}</select></label>
                        <label><span>运镜</span><select onChange={(event) => updateBlockItem(block.index, { camera_movement: event.target.value })} value={block.camera_movement}>{!CAMERA_OPTIONS.includes(block.camera_movement) && <option value={block.camera_movement}>{block.camera_movement}</option>}{CAMERA_OPTIONS.map((item) => <option key={item} value={item}>{RECOMMENDED_CAMERAS.has(item) ? `推荐 · ${item}` : item}</option>)}</select></label>
                      </div>
                      <label className="script-on-screen"><b>屏幕文字</b><input onChange={(event) => updateBlockItem(block.index, { on_screen_text: event.target.value })} value={block.on_screen_text} /></label>
                    </article>
                    </Fragment>
                    );
                  })}
                  <div className="script-draft-actions"><button className="secondary-button" disabled={busy} onClick={() => void run(() => updateScriptDraft(workspace.project.id, currentDraft.version, blockEdits))} type="button">保存当前脚本</button></div>
                  <div className="script-revision-box">
                    <textarea onChange={(event) => setInstruction(event.target.value)} placeholder="写下整体修改要求，将生成一个新的脚本版本……" rows={3} value={instruction} />
                    <button className="primary-button" disabled={busy || instruction.trim().length < 2} onClick={() => void run(() => generateScriptDraft(workspace.project.id, instruction), (next) => next.drafts.find((draft) => draft.blocks.length > 0)?.version ?? null)} type="button">生成新脚本版本</button>
                  </div>
                </div>
              )}
            </>
          )}
        </main>

        <aside className="script-inspector">
          {workspace ? (
            <>
              <section className="script-config-card">
                <h3>配置</h3>
                <dl><div><dt>平台</dt><dd>{workspace.project.brief.platform}</dd></div><div><dt>时长</dt><dd>{workspace.project.brief.target_duration_seconds}s</dd></div><div><dt>受众</dt><dd>{workspace.project.brief.audience}</dd></div><div><dt>创意</dt><dd>{CREATIVITY_OPTIONS.find((item) => item.value === workspace.project.brief.creativity)?.label}</dd></div></dl>
              </section>
              {currentDraft?.validation && (
                <section className="script-score-card">
                  <div className="score-ring" style={{ "--score": `${currentDraft.validation.overall_score * 3.6}deg` } as CSSProperties}><span>{currentDraft.validation.overall_score}</span><small>综合分</small></div>
                  <h3>{currentDraft.validation.passed ? "评估通过" : "需要关注"}</h3>
                  {SCORE_LABELS.map(([key, label]) => {
                    const value = currentDraft.validation?.[key];
                    if (typeof value !== "number") return null;
                    return <div className="score-row" key={key}><span>{label}</span><i><b style={{ width: `${value}%` }} /></i><strong>{value}</strong></div>;
                  })}
                  {currentDraft.validation.warnings.map((item) => <p className="score-warning" key={item}>{item}</p>)}
                  {currentDraft.validation.hard_errors.map((item) => <p className="score-error" key={item}>{item}</p>)}
                </section>
              )}
              <section className="script-agent-card">
                <div className="section-heading"><div><h3>Agent 过程</h3></div>{currentDraft && <button onClick={() => onOpenTrace(currentDraft.trace_id)} type="button">查看运行 ↗</button>}</div>
                {workspace.agents.map((agent, index) => (
                  <div className={`script-agent ${agent.status}`} key={agent.id}>
                    <b>{agent.avatar}</b><span><strong>{agent.name}</strong><p>{agent.message}</p></span>{index < workspace.agents.length - 1 && <i />}
                  </div>
                ))}
              </section>
              {currentDraft?.blocks.length ? <div className="script-export"><a href={getScriptExportUrl(workspace.project.id, currentDraft.version, "markdown")}>导出 Markdown</a><a href={getScriptExportUrl(workspace.project.id, currentDraft.version, "json")}>导出 JSON</a></div> : null}
            </>
          ) : null}
        </aside>
      </div>

      {showCreate && (
        <div className="import-modal-backdrop script-create-backdrop" onMouseDown={() => setShowCreate(false)} role="presentation">
          <form className="script-create-modal" onSubmit={(event) => { event.preventDefault(); void createProject(); }} onMouseDown={(event) => event.stopPropagation()}>
            <header><div><span>步骤 1 / 3 · 创意设定</span><h2>新建脚本项目</h2><p>这里只确定创作方向；标题会在提纲页由 SKILL 自动给出多个参考。</p></div><button aria-label="关闭新建脚本" className="modal-close" onClick={() => setShowCreate(false)} type="button">×</button></header>
            <div className="script-create-body">
              {!skills.length && <div className="script-empty-warning">请先发布一个 SKILL。</div>}
              <label><span>项目名称 <i>用于内部管理</i></span><input autoFocus maxLength={160} onChange={(event) => setTitle(event.target.value)} placeholder="例如：夏日海边故事" value={title} /></label>
              <label><span>已发布 SKILL</span><select onChange={(event) => setSkillId(event.target.value)} value={skillId}>{skills.map((skill) => <option key={skill.id} value={skill.id}>{skillLabel(skill, skills)} · v{skill.active_version}</option>)}</select></label>
              <label><span>创意或粗略思路 <i>不需要把 SKILL 已知人物重复写全</i></span><textarea maxLength={3000} onChange={(event) => setIdea(event.target.value)} placeholder="例如：Zc 和朋友在海边玩，有人不会游泳，教游泳时发生一系列趣事……" rows={4} value={idea} /></label>
              <div className="script-form-grid">
                <label><span>发布平台</span><select onChange={(event) => setBrief((value) => ({ ...value, platform: event.target.value }))} value={brief.platform}><option>B站</option><option>抖音</option><option>小红书</option><option>YouTube</option></select></label>
                <label><span>目标时长</span><select onChange={(event) => setBrief((value) => ({ ...value, target_duration_seconds: Number(event.target.value) }))} value={brief.target_duration_seconds}><option value={60}>60 秒</option><option value={180}>3 分钟</option><option value={300}>5 分钟</option><option value={600}>10 分钟</option></select></label>
                <label><span>受众</span><select onChange={(event) => setBrief((value) => ({ ...value, audience: event.target.value }))} value={brief.audience}><option>泛兴趣用户</option><option>新手</option><option>进阶用户</option><option>专业观众</option></select></label>
              </div>
              <fieldset className="script-creativity"><legend>创意幅度</legend><div>{CREATIVITY_OPTIONS.map((item) => <button className={brief.creativity === item.value ? "active" : ""} key={item.value} onClick={() => setBrief((value) => ({ ...value, creativity: item.value }))} type="button"><strong>{item.label}</strong><span>{item.description}</span></button>)}</div></fieldset>
            </div>
            <footer><span>下一步：让 Agent 生成可直接修改的分段提纲</span><button className="primary-button" disabled={busy || !skills.length || !title.trim() || idea.trim().length < 2} type="submit">{busy ? "创建中…" : "创建并进入提纲"}</button></footer>
          </form>
        </div>
      )}
    </section>
  );
}
