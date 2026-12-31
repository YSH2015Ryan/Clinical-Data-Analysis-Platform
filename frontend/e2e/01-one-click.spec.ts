/**
 * 主链路 1 & 2：上传 → 一键分析（确认模式）→ 结果页。
 *   flat.spec:   扁平 CSV → 预测任务（classification）
 *   group.spec:  真实布局 Excel → 自动识别组间比较
 * 两者都断言"确认前不创建 run、确认后才跳转"——这是 T-FIX 确认模式的核心契约。
 */
import { expect, test } from "@playwright/test";
import { apiLogin, casWorkbook, flatCsv, tmpFile, uploadDataset } from "./helpers";

test.describe("一键分析 · 确认模式", () => {
  test("扁平 CSV → 预测任务：先确认再创建", async ({ page, context }) => {
    await apiLogin(context);
    const csv = tmpFile("flat.csv", flatCsv());
    const dsId = await uploadDataset(page, csv, "text/csv");

    await page.getByRole("button", { name: /一键分析/ }).click();
    // 确认对话框出现，且 URL 未跳转（未创建 run）
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible({ timeout: 15_000 });
    expect(page.url()).toContain(`/datasets/${dsId}`);
    await expect(dialog.getByText(/识别为预测建模任务/)).toBeVisible();
    // 结局列清单里有自动识别的 readmission_30d
    await expect(dialog.getByRole("listitem").filter({ hasText: "readmission_30d" })).toBeVisible();
    await expect(dialog.getByRole("button", { name: /确认开始分析/ })).toBeVisible();

    await dialog.getByRole("button", { name: /确认开始分析/ }).click();
    await expect(page).toHaveURL(/\/runs\/[0-9a-f-]{36}/, { timeout: 30_000 });
    // 等待 run 完成 → 自动跳比较页 → 性能表出现
    await expect(page).toHaveURL(/\/comparison/, { timeout: 120_000 });
    await expect(page.getByText(/排名与推荐理由|Top1/).first()).toBeVisible({ timeout: 30_000 });
  });

  test("真实布局 Excel → 自动识别组间比较 → 结果面板", async ({ page, context }) => {
    await apiLogin(context, "secondary");
    const xlsx = tmpFile("临床数据采集表2.xlsx", casWorkbook());
    const dsId = await uploadDataset(page, xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");

    await page.getByRole("button", { name: /一键分析/ }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible({ timeout: 15_000 });
    // 识别为组间比较，分组列、分组水平、n 都要显示（不能是空的）
    await expect(dialog.getByText(/识别为组间比较 \/ 对照研究/)).toBeVisible();
    const banner = await dialog.getByText(/识别为组间比较 \/ 对照研究/).textContent();
    expect(banner).toContain("入组分组(TRA/TFA)");
    expect(banner).toMatch(/TRA/);
    expect(banner).toMatch(/TFA/);
    expect(banner).toMatch(/n = 92|n = 1\d\d/); // n 不为空
    // 主要结局在结局列清单里
    await expect(dialog.getByText("术后首次下床时间(h)").first()).toBeVisible();

    await dialog.getByRole("button", { name: /确认开始分析/ }).click();
    await expect(page).toHaveURL(/\/comparison/, { timeout: 120_000 });
    // 组间比较专用面板（而非预测任务的 Tabs）
    await expect(page.getByText("各结局组间比较")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText("基线均衡性（标准化均数差）")).toBeVisible();
    await expect(page.getByText(/调整后/).first()).toBeVisible();
    // 不应出现预测任务专属的"模型详情" tab
    await expect(page.getByRole("tab", { name: "模型详情" })).toHaveCount(0);
  });
});
