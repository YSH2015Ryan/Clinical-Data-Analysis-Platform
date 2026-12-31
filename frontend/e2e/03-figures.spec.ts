/**
 * 主链路 5：图包下载对话框 + PDF 守门 + 文件落盘验证。
 * 图包是 zip，浏览器下载到 test-results；读回文件系统断言内容。
 */
import { expect, test } from "@playwright/test";
import * as fs from "node:fs";
import * as path from "node:path";
import { apiLogin, tmpFile, uploadDataset, casWorkbook } from "./helpers";

test.describe("图包与格式", () => {
  test("下载图包：默认 PNG+SVG；对话框可选 PDF/TIFF/英文", async ({ page, context }, testInfo) => {
    await apiLogin(context);
    const xlsx = tmpFile("临床数据采集表2.xlsx", casWorkbook());
    await uploadDataset(page, xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
    await page.getByRole("button", { name: /一键分析/ }).click();
    await page.getByRole("dialog").getByRole("button", { name: /确认开始分析/ }).click();
    await expect(page).toHaveURL(/\/comparison/, { timeout: 120_000 });

    // 打开图包对话框
    await page.getByRole("button", { name: /下载期刊图包/ }).click();
    const dlg = page.getByRole("dialog");
    await expect(dlg.getByText(/追加格式/)).toBeVisible();
    await expect(dlg.getByText(/PDF 矢量图/)).toBeVisible();
    await expect(dlg.getByText(/TIFF 位图/)).toBeVisible();
    await expect(dlg.getByText(/映射为英文/)).toBeVisible();

    // 勾选 PDF + TIFF + 英文，然后下载
    // antd Checkbox 的原生 input 是 visually-hidden，check() 会超时；点 label 文本切换
    await dlg.getByText(/PDF 矢量图/).click();
    await dlg.getByText(/TIFF 位图/).click();
    await dlg.getByText(/映射为英文/).click();
    const [download] = await Promise.all([
      page.waitForEvent("download", { timeout: 60_000 }),
      dlg.getByRole("button", { name: /下\s*载/ }).click(),
    ]);
    expect(download.suggestedFilename()).toMatch(/^cdap-figures-[0-9a-f]{8}-en\.zip$/);
    const out = testInfo.outputPath("figures-en.zip");
    await download.saveAs(out);
    expect(fs.statSync(out).size).toBeGreaterThan(50_000);

    // 用 Node 直接解析 zip 中央目录（不依赖外部 python）：读每个 local file header 的文件名
    const buf = fs.readFileSync(out);
    const names: string[] = [];
    let off = 0;
    while (off < buf.length - 4) {
      // 中央目录条目签名 0x02014b50：偏移 28 是文件名长度，46 是固定头长度
      if (buf.readUInt32LE(off) === 0x02014b50) {
        const nameLen = buf.readUInt16LE(off + 28);
        names.push(buf.subarray(off + 46, off + 46 + nameLen).toString("utf-8"));
        off += 46 + nameLen + buf.readUInt16LE(off + 30) + buf.readUInt16LE(off + 32);
      } else off++;
    }
    const listing = names.join("\n");
    expect(listing).toMatch(/\.pdf/);
    expect(listing).toMatch(/\.tif/);
    expect(listing).toMatch(/legends\.md/);
    expect(listing).toMatch(/chart_assets\.json/);
    const pngCount = (listing.match(/\.png/g) ?? []).length;
    expect(pngCount).toBeGreaterThanOrEqual(5);
    expect(path.extname(out)).toBe(".zip");
  });

  test("无 Pango 环境下 PDF 报告请求返回 400 而非 500", async ({ page, context, request }) => {
    await apiLogin(context, "secondary");
    const xlsx = tmpFile("临床数据采集表2.xlsx", casWorkbook());
    await uploadDataset(page, xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
    await page.getByRole("button", { name: /一键分析/ }).click();
    await page.getByRole("dialog").getByRole("button", { name: /确认开始分析/ }).click();
    await expect(page).toHaveURL(/\/comparison/, { timeout: 120_000 });
    const runId = page.url().match(/\/runs\/([0-9a-f-]{36})/)![1];

    // token 只存内存（api.ts 的 let accessToken），E2E 走后端直接换一个 token
    const api = process.env.CDAP_API_URL ?? "http://127.0.0.1:8000/api/v1";
    const loginResp = await request.post(`${api}/auth/login`, {
      data: { email: "admin@example.com", password: "LocalTest#2026pass" },
    });
    expect(loginResp.ok()).toBeTruthy();
    const token = (await loginResp.json()).access_token as string;

    const resp = await request.post(`${api}/reports`, {
      data: { run_id: runId, format: "pdf" },
      headers: { Authorization: `Bearer ${token}` },
    });
    // 两种合法结果：400 PDF_UNAVAILABLE（无 Pango）或 202（有 Pango）。绝不能是 5xx。
    expect([202, 400]).toContain(resp.status());
    if (resp.status() === 400) {
      const body = await resp.json();
      expect(body.code).toBe("PDF_UNAVAILABLE");
      expect(body.message).toMatch(/PDF 渲染依赖/);
    }
  });
});
