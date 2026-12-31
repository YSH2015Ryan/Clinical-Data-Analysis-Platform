/**
 * 主链路 3 & 4：报告生成 → 预览 → 内容与图表。
 *  预测报告（HTML）：结构化摘要 + 性能表 + 图表 img 齐全
 *  组间比较报告：研究设计/Table 1/SMD/结局表/亚组表 + 图表
 * 图表"中文可读"无法 OCR，退而验证：img 数量 ≥ 预期、base64 可解码为合法 PNG 且尺寸 ≥ 300dpi 规格像素。
 */
import { expect, test, type Page } from "@playwright/test";
import { apiLogin, casWorkbook, flatCsv, tmpFile, uploadDataset } from "./helpers";

async function runOneClickToComparison(page: Page, file: string, mime: string): Promise<string> {
  const dsId = await uploadDataset(page, file, mime);
  await page.getByRole("button", { name: /一键分析/ }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible({ timeout: 15_000 });
  await dialog.getByRole("button", { name: /确认开始分析/ }).click();
  await expect(page).toHaveURL(/\/comparison/, { timeout: 120_000 });
  return dsId;
}

async function openFirstHtmlPreview(page: Page, runId: string) {
  await page.goto(`/runs/${runId}/reports`);
  // run 完成时已自动生成一份 HTML 报告（P1-4）
  await expect(page.getByText("已就绪").first()).toBeVisible({ timeout: 60_000 });
  await page.getByRole("button", { name: /预\s*览/ }).first().click();
  const dialog = page.getByRole("dialog", { name: /报告预览/ });
  await expect(dialog).toBeVisible();
  return dialog.frameLocator("iframe");
}

async function expectChartsReadable(frame: ReturnType<Page["frameLocator"]>, minImgs: number) {
  const imgs = frame.locator("img.chart");
  expect(await imgs.count()).toBeGreaterThanOrEqual(minImgs);
  // 抽样前 3 张：解码 base64，断言 PNG 签名 + 最小像素尺寸。注意：报告内嵌图由 chart_png 以
  // dpi=110 渲染（HTML 预览用，~660px），期刊级 300dpi 由图包提供，不在此断言。
  const srcs = await imgs.evaluateAll((els) =>
    els.slice(0, 3).map((e) => (e as HTMLImageElement).src),
  );
  for (const src of srcs) {
    expect(src.startsWith("data:image/png;base64,")).toBeTruthy();
    const b64 = src.split(",")[1];
    const buf = Buffer.from(b64, "base64");
    expect(buf.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))).toBeTruthy();
    const w = buf.readUInt32BE(16);
    expect(w).toBeGreaterThanOrEqual(500);
  }
}

test.describe("报告生成", () => {
  test("预测报告：结构化摘要 + 性能表 + 图表", async ({ page, context }) => {
    await apiLogin(context);
    const csv = tmpFile("flat.csv", flatCsv());
    await runOneClickToComparison(page, csv, "text/csv");
    const runId = page.url().match(/\/runs\/([0-9a-f-]{36})/)![1];

    const frame = await openFirstHtmlPreview(page, runId);
    await expect(frame.getByRole("heading", { name: "临床数据分析报告" })).toBeVisible();
    // 结构化摘要四要素（模板里是 <span class="abs-label">目的：</span>，精确文本匹配）
    for (const label of ["目的：", "方法：", "结果：", "结论："]) {
      await expect(frame.locator("span.abs-label", { hasText: label })).toBeVisible();
    }
    await expect(frame.getByRole("heading", { name: /5\. 模型性能/ })).toBeVisible();
    await expect(frame.getByText(/仅供科研参考/).first()).toBeVisible();
    await expectChartsReadable(frame, 3);
  });

  test("组间比较报告：设计/Table1/SMD/结局/亚组 + 图表", async ({ page, context }) => {
    await apiLogin(context, "secondary");
    const xlsx = tmpFile("临床数据采集表2.xlsx", casWorkbook());
    await runOneClickToComparison(
      page,
      xlsx,
      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    );
    const runId = page.url().match(/\/runs\/([0-9a-f-]{36})/)![1];

    const frame = await openFirstHtmlPreview(page, runId);
    await expect(frame.getByText("组间比较 / 对照研究").first()).toBeVisible();
    await expect(frame.getByRole("heading", { name: /研究设计与研究对象/ })).toBeVisible();
    await expect(frame.getByRole("heading", { name: /基线特征与组间均衡性/ })).toBeVisible();
    await expect(frame.getByText(/标准化均数差/)).toBeVisible();
    await expect(frame.getByRole("heading", { name: /结局比较/ })).toBeVisible();
    await expect(frame.getByText(/Bonferroni–Holm/)).toBeVisible();
    await expect(frame.getByRole("heading", { name: /局限性/ })).toBeVisible();
    await expect(frame.getByText(/观察性组间比较设计/)).toBeVisible();
    // 预测任务专属章节不应出现
    await expect(frame.getByRole("heading", { name: /模型性能/ })).toHaveCount(0);
    await expectChartsReadable(frame, 4);
  });
});
