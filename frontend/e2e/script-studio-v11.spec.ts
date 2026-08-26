import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

import { expect, test } from "@playwright/test";

test("edits a structured outline and keeps the creation modal usable on a short viewport", async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 720 });
  const now = new Date().toISOString();
  const project = {
    id: "11111111-1111-4111-8111-111111111111",
    title: "Zc 海边故事",
    video_title: "本来只是去露营，结果海边的灯越来越近",
    idea: "Zc 和朋友去海边露营，误把求救灯当成烟花",
    source_skill_id: "22222222-2222-4222-8222-222222222222",
    source_skill_version: 1,
    source_skill_name: "Zc 朋友故事",
    brief: {
      platform: "B站",
      target_duration_seconds: 180,
      goal: "讲一个有反转的朋友故事",
      audience: "泛兴趣用户",
      tone: "轻松",
      format: "角色对白 + 分镜",
      creativity: "creative",
      must_include: [],
      avoid: [],
      allow_web_search: false,
      max_tokens: 8000,
      max_cost_usd: 0.08,
    },
    status: "outline_ready",
    created_at: now,
    updated_at: now,
  };
  const workspace = {
    project,
    drafts: [{
      id: "33333333-3333-4333-8333-333333333333",
      project_id: project.id,
      version: 0,
      status: "outline",
      outline: [
        { index: 1, title: "海边集合", purpose: "让 Zc、南山和北海自然登场", estimated_seconds: 35, key_points: ["人物关系", "露营目标"], user_note: "让南山先发现远处的灯" },
        { index: 2, title: "误会升级", purpose: "把求救灯误判为烟花", estimated_seconds: 90, key_points: ["分歧", "行动升级"], user_note: "" },
        { index: 3, title: "发现真相", purpose: "完成营救并回收人物关系", estimated_seconds: 55, key_points: ["反转", "情绪收束"], user_note: "" },
      ],
      blocks: [],
      validation: null,
      change_summary: "结构提案",
      overall_note: "角色必须使用 Zc、南山、北海的真实名字",
      trace_id: "44444444-4444-4444-8444-444444444444",
      usage: { model_calls: 1, tool_calls: 0, input_tokens: 0, output_tokens: 0, estimated_cost_usd: "0", elapsed_ms: 0 },
      created_at: now,
    }, {
      id: "55555555-5555-4555-8555-555555555555",
      project_id: project.id,
      version: 1,
      status: "reviewed",
      outline: [],
      blocks: [
        { index: 1, outline_section_index: 1, title: "抵达海边", purpose: "人物登场", start_seconds: 0, end_seconds: 100, narration_or_dialogue: "Zc：我们终于到海边了！\n南山：先别急，浪比想象中大。", visual_direction: "三人从远处走向海岸。", shot_type: "中景", camera_movement: "平移跟拍", on_screen_text: "海边第一天", content_flag: "creative" },
        { index: 2, outline_section_index: 1, title: "下水前", purpose: "误会开始", start_seconds: 90, end_seconds: 190, narration_or_dialogue: "海哥：我水性可好了。\nZc：那你怎么还套着游泳圈？", visual_direction: "海哥抱紧游泳圈，其他人回头。", shot_type: "双人镜头", camera_movement: "缓慢推近", on_screen_text: "嘴硬现场", content_flag: "creative" },
      ],
      validation: null,
      change_summary: "脚本 1",
      overall_note: "",
      trace_id: "66666666-6666-4666-8666-666666666666",
      usage: { model_calls: 1, tool_calls: 0, input_tokens: 0, output_tokens: 0, estimated_cost_usd: "0", elapsed_ms: 0 },
      created_at: new Date(Date.now() + 1000).toISOString(),
    }],
    agents: [],
    recent_logs: [],
  };
  const skill = {
    id: project.source_skill_id,
    slug: "zc-friends",
    display_name: "Zc 朋友故事",
    description: "固定人物的轻喜剧故事",
    author: "local-user",
    status: "published",
    active_version: 1,
    created_at: now,
    updated_at: now,
  };

  await page.addInitScript(() => localStorage.setItem("lgva-theme", "light"));
  await page.route("**/api/v1/script-projects", async (route) => {
    if (route.request().method() === "GET") {
      await route.fulfill({ contentType: "application/json", json: { items: [project] } });
      return;
    }
    await route.continue();
  });
  await page.route(`**/api/v1/script-projects/${project.id}`, async (route) => {
    if (route.request().method() === "PATCH") {
      const body = route.request().postDataJSON() as { video_title: string };
      await route.fulfill({ contentType: "application/json", json: { ...workspace, project: { ...project, video_title: body.video_title } } });
      return;
    }
    await route.fulfill({ contentType: "application/json", json: workspace });
  });
  await page.route("**/api/v1/skills", (route) =>
    route.fulfill({ contentType: "application/json", json: { items: [skill] } }),
  );
  await page.route("**/api/v1/script-title-suggestions", (route) =>
    route.fulfill({
      contentType: "application/json",
      json: {
        items: ["Zc、南山和北海：那束灯根本不是烟花", "本来只是去露营，结果救了一艘船"],
        references: ["【Zc朋友故事】三个人去露营，半夜却看见一束怪光", "南山说那是烟花，北海却让所有人快跑"],
      },
    }),
  );

  await page.goto("/");
  await page.getByRole("button", { name: "脚本", exact: true }).click();
  await page.getByRole("button", { name: /Zc 海边故事/ }).click();
  await expect(page.getByRole("heading", { name: project.video_title })).toBeVisible();
  await expect(page.getByRole("button", { name: "提纲", exact: true })).toBeVisible();
  await expect(page.locator(".script-version-tabs button:not(.danger)")).toHaveText(["提纲", "脚本 1"]);
  await expect(page.getByText("给整个提纲的修改建议", { exact: true })).toBeVisible();
  await expect(page.getByText("本段内容", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("具体情节（每行一个）", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("【Zc朋友故事】三个人去露营，半夜却看见一束怪光", { exact: true })).toBeVisible();
  await expect(page.getByText(/不是让这|字\/秒|每个要点展开/)).toHaveCount(0);
  await expect(page.getByText(/叙事目的|内容要点/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: /那束灯根本不是烟花/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "按 SKILL 推荐" })).toHaveCount(0);
  await expect.poll(() => page.locator("textarea").evaluateAll(
    (elements) => elements.some((element) => (element as HTMLTextAreaElement).value === "让南山先发现远处的灯"),
  )).toBe(true);

  const outputDirectory = resolve(process.cwd(), "..", "artifacts", "ui");
  await mkdir(outputDirectory, { recursive: true });
  await page.screenshot({ path: resolve(outputDirectory, "script-title-references-light.png"), fullPage: true });

  await page.getByLabel("第 1 段标题").fill("三人抵达海边");
  await page.getByRole("button", { name: /那束灯根本不是烟花/ }).click();
  await expect(page.getByLabel("最终视频标题")).toHaveValue("Zc、南山和北海：那束灯根本不是烟花");
  await expect(page.getByLabel("第 1 段标题")).toHaveValue("三人抵达海边");
  await page.getByRole("button", { name: "＋ 新增一个提纲段落" }).click();
  await expect(page.getByLabel("第 4 段标题")).toHaveValue("新增段落");
  await page.getByRole("button", { name: "上移第 4 段" }).click();
  await expect(page.getByLabel("第 3 段标题")).toHaveValue("新增段落");

  await page.screenshot({ path: resolve(outputDirectory, "script-outline-edit-light.png"), fullPage: true });

  await page.getByRole("button", { name: "切换日夜模式" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.waitForTimeout(250);
  await page.screenshot({ path: resolve(outputDirectory, "script-outline-edit-dark.png"), fullPage: true });
  await page.getByRole("button", { name: "切换日夜模式" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.waitForTimeout(250);

  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "脚本 1" }).click();
  await expect(page.getByText("提纲 01", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/与下一镜头重叠 10 秒/)).toBeVisible();
  await expect(page.getByText(/每行只写|不写创作说明|修改意见/)).toHaveCount(0);
  await expect(page.getByLabel("第 1 段开始时间")).toHaveAttribute("type", "range");
  await page.getByLabel("景别").first().selectOption("特写");
  await page.screenshot({ path: resolve(outputDirectory, "script-draft-timeline-light.png"), fullPage: true });

  page.once("dialog", (dialog) => dialog.accept());
  await page.locator(".script-new-project").click();
  await expect(page.getByRole("heading", { name: "新建脚本项目" })).toBeVisible();
  await expect(page.locator(".script-create-modal").getByLabel("最终视频标题")).toHaveCount(0);
  await page.getByLabel("项目名称").fill("海边露营第二稿");
  await page.getByLabel("创意或粗略思路").fill("Zc 和朋友去海边露营");
  await expect(page.getByRole("button", { name: "主动再创" })).toBeVisible();
  const modalBox = await page.locator(".script-create-modal").boundingBox();
  expect(modalBox).not.toBeNull();
  expect(modalBox!.y).toBeGreaterThanOrEqual(0);
  expect(modalBox!.y + modalBox!.height).toBeLessThanOrEqual(720);
  await expect(page.getByRole("button", { name: "创建并进入提纲" })).toBeVisible();
  await page.screenshot({ path: resolve(outputDirectory, "script-create-short-viewport-light.png"), fullPage: true });

  await page.setViewportSize({ width: 760, height: 900 });
  const narrowModalBox = await page.locator(".script-create-modal").boundingBox();
  expect(narrowModalBox).not.toBeNull();
  expect(narrowModalBox!.x).toBeGreaterThanOrEqual(0);
  expect(narrowModalBox!.x + narrowModalBox!.width).toBeLessThanOrEqual(760);
  expect(narrowModalBox!.y + narrowModalBox!.height).toBeLessThanOrEqual(900);
  await expect(page.getByRole("button", { name: "创建并进入提纲" })).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  const phoneModalBox = await page.locator(".script-create-modal").boundingBox();
  expect(phoneModalBox).not.toBeNull();
  expect(phoneModalBox!.x).toBeGreaterThanOrEqual(0);
  expect(phoneModalBox!.x + phoneModalBox!.width).toBeLessThanOrEqual(390);
  expect(phoneModalBox!.y + phoneModalBox!.height).toBeLessThanOrEqual(844);
  await expect(page.getByRole("button", { name: "创建并进入提纲" })).toBeVisible();
  await page.screenshot({ path: resolve(outputDirectory, "script-create-phone-light.png"), fullPage: true });
});
