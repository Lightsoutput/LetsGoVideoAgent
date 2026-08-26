import { chromium } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

const videoId = process.argv[2];
if (!videoId) {
  throw new Error("Usage: node scripts/capture-readme.mjs <video-id>");
}

const browser = await chromium.launch({ channel: "msedge", headless: true });
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const outputDirectory = resolve("../docs/assets/screenshots");
await mkdir(outputDirectory, { recursive: true });

try {
  await page.goto("http://127.0.0.1:3000", { waitUntil: "domcontentloaded", timeout: 20_000 });
  const videoSelect = page.locator(".header-video-tools select");
  await videoSelect.waitFor({ timeout: 15_000 });
  await videoSelect.selectOption(videoId);
  await page.waitForTimeout(2_000);
  await page.screenshot({ path: resolve(outputDirectory, "zc-video-workbench.png"), fullPage: false });

  await page.getByRole("button", { name: "Agent 运行观测" }).click();
  await page.getByLabel("Agent 运行观测").waitFor({ timeout: 10_000 });
  const traceTab = page.getByRole("button", { name: /状态机与 Trace/ });
  if (await traceTab.count()) {
    await traceTab.click();
    await page.waitForTimeout(1_000);
  }
  await page.screenshot({ path: resolve(outputDirectory, "zc-agent-observability.png"), fullPage: false });

  await page.getByRole("button", { name: "Skill Studio" }).click();
  await page.getByLabel("Skill Studio").waitFor({ timeout: 10_000 });
  await page.waitForTimeout(1_000);
  await page.screenshot({ path: resolve(outputDirectory, "zc-skill-studio.png"), fullPage: false });
} finally {
  await browser.close();
}
