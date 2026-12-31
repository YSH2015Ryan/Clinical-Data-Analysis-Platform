/**
 * E2E 共用夹具：合成数据集、登录、上传、等待校验。
 *
 * 数据集 1（扁平 CSV）：预测任务对照组。
 * 数据集 2（真实布局 Excel）：复刻临床采集表——两级合并表头、带单位字符串、
 *   空尾列、分组列 + 连续结局 → 应自动识别为组间比较。
 */
import { expect, type Page } from "@playwright/test";
import * as XLSX from "xlsx";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

export const EMAIL = "admin@example.com";
export const PASSWORD = "LocalTest#2026pass";
/** 第二个 E2E 账号：分摊登录限流（5 次/5 分钟/账号）。不存在时 apiLogin 会回退到主账号。 */
export const EMAIL2 = "e2e2@example.com";

export const API = process.env.CDAP_API_URL ?? "http://127.0.0.1:8000/api/v1";

/**
 * 通过 API 登录并把会话 cookie 注入当前 context（不点 UI，不计入 UI 测试时间）。
 *
 * 为什么不复用 storageState：后端 refresh 走 token rotation（每次刷新作废旧 refresh
 * token），state.json 里的 token 在第一条测试用过后就失效，后续测试会 401 → 跳登录页。
 * 每条测试自己 API 登录一次最稳；限流由两个账号分摊 + globalSetup 预清。
 */
export async function apiLogin(
  context: import("@playwright/test").BrowserContext,
  account: "primary" | "secondary" = "primary",
): Promise<void> {
  const email = account === "secondary" ? EMAIL2 : EMAIL;
  // 用 Playwright 的 request context 发登录：它解析 Set-Cookie，再把 cookies 复制进浏览器 context
  const { request } = await import("@playwright/test");
  const reqCtx = await request.newContext();
  try {
    let resp = await reqCtx.post(`${API}/auth/login`, { data: { email, password: PASSWORD } });
    if (resp.status() === 401 || resp.status() === 400) {
      resp = await reqCtx.post(`${API}/auth/login`, { data: { email: EMAIL, password: PASSWORD } });
    }
    if (!resp.ok()) throw new Error(`apiLogin failed: HTTP ${resp.status()} ${await resp.text()}`);
    const cookies = await reqCtx.storageState();
    const session = cookies.cookies.filter((c) => c.name.startsWith("cdap_"));
    if (session.length === 0) throw new Error("apiLogin: no cdap_* cookies set");
    await context.addCookies(
      session.map((c) => ({
        name: c.name,
        value: c.value,
        domain: "localhost",
        path: c.path,
        expires: c.expires,
        httpOnly: c.httpOnly,
        secure: c.secure,
        sameSite: c.sameSite as "Lax" | "Strict" | "None",
      })),
    );
  } finally {
    await reqCtx.dispose();
  }
}

/** 通过 UI 登录并断言到达项目页（只用于覆盖登录页本身的测试）。 */
export async function login(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByRole("textbox", { name: /邮箱|Email/ }).fill(EMAIL);
  await page.getByRole("textbox", { name: /密码|Password/ }).fill(PASSWORD);
  await page.getByRole("button", { name: /登\s*录|Sign in/ }).click();
  await expect(page).toHaveURL(/\/projects/, { timeout: 20_000 });
}

export function tmpFile(name: string, bytes: Buffer | string): string {
  const p = path.join(os.tmpdir(), `cdap-e2e-${Date.now()}-${name}`);
  fs.writeFileSync(p, bytes);
  return p;
}

/** 扁平 CSV：年龄/CRP → 30 天再入院（二分类）。 */
export function flatCsv(n = 160): string {
  let seed = 42;
  const rnd = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 0xffffffff;
  };
  const norm = () => {
    const u = 1 - rnd();
    const v = rnd();
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
  };
  const rows = ["age,crp,readmission_30d"];
  for (let i = 0; i < n; i++) {
    const age = 60 + norm() * 10;
    const crp = Math.exp(2 + norm());
    const logit = -3 + 0.04 * (age - 60) + 0.15 * crp;
    const p = 1 / (1 + Math.exp(-logit));
    rows.push(`${age.toFixed(1)},${crp.toFixed(2)},${rnd() < p ? 1 : 0}`);
  }
  return rows.join("\n");
}

/** 真实布局 Excel：两级表头 + 'xx岁' + 空尾列 + 分组 + 连续结局。 */
export function casWorkbook(n = 120): Buffer {
  let seed = 7;
  const rnd = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 0xffffffff;
  };
  const norm = () => {
    const u = 1 - rnd();
    const v = rnd();
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
  };
  const pick = <T,>(arr: T[]): T => arr[Math.floor(rnd() * arr.length)];

  const nCols = 30;
  const groupRow: (string | null)[] = Array(nCols).fill(null);
  for (const [i, name] of [
    [0, "序号"],
    [10, "基础疾病"],
    [17, "术前评估"],
    [21, "术中资料"],
    [25, "术后康复"],
    [28, "术后并发症"],
  ] as const)
    groupRow[i] = name;
  const header = [
    "序号", "入院日期", "手术日期", "出院日期", "入组分组\n(TRA/TFA)", "性别\n", "年龄\n", "BMI\n(kg/m²)",
    "吸烟史\n", "饮酒史\n", "高血压\n", "糖尿病\n", "高脂血症\n", "冠心病\n", "房颤\n", "既往脑卒中史\n",
    "头颈动脉狭窄程度\n(轻度/中度/重度)", "病变侧别\n(左/右/双侧)", "术前Barthel指数", "术前抗血小板药\n(是/否)",
    "手术时长\n(min)", "支架数量\n(枚)", "使用保护伞\n(是/否)", "术中并发症\n(有/无，注明)",
    "术后首次下床时间\n(h)", "术后住院天数\n(d)", "总住院天数\n(d)", "出院时Barthel指数", null, null,
  ];
  const rows: (string | number | null)[][] = [groupRow, header];
  for (let i = 0; i < n; i++) {
    const arm = pick(["TRA", "TFA"]);
    const adm = new Date(Date.UTC(2026, 0, 1 + i));
    const fmt = (d: Date) => d.toISOString().slice(0, 10);
    const op = new Date(adm.getTime() + 3 * 86400_000);
    const dis = new Date(op.getTime() + 5 * 86400_000);
    const r: (string | number | null)[] = Array(nCols).fill(null);
    r[0] = i + 1;
    r[1] = fmt(adm);
    r[2] = fmt(op);
    r[3] = fmt(dis);
    r[4] = arm;
    r[5] = pick(["男", "女"]);
    r[6] = `${Math.round(66 + norm() * 9)}岁`;
    r[7] = +(24 + norm() * 3).toFixed(2);
    for (let j = 8; j <= 15; j++) r[j] = pick(["是", "否"]);
    r[16] = pick(["轻度", "中度", "重度"]);
    r[17] = pick(["左", "右", "双侧"]);
    r[18] = pick([80, 90, 95, 100]);
    r[19] = pick(["是", "否"]);
    r[20] = Math.round(85 + norm() * 20);
    r[21] = pick([0, 1, 2]);
    r[22] = pick(["是", "否"]);
    r[23] = rnd() < 0.08 ? "有" : "无"; // 少量并发症，让二分类结局森林图也能生成
    r[24] = +(arm === "TRA" ? 3.5 + norm() : 24 + norm()).toFixed(1);
    r[25] = Math.max(1, Math.round(arm === "TRA" ? 3.5 + norm() : 4.5 + norm()));
    r[26] = (r[25] as number) + 3;
    r[27] = pick([85, 90, 95, 100]);
    rows.push(r);
  }
  const ws = XLSX.utils.aoa_to_sheet(rows);
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, ws, "病例数据采集表");
  return XLSX.write(wb, { type: "buffer", bookType: "xlsx" }) as Buffer;
}

/** 新建项目 → 上传 → 等待校验完成 → 返回数据集 id。
 *  选择器基于真实 UI 结构（2026-12-31 用 Playwright snapshot 核对）。 */
export async function uploadDataset(
  page: Page,
  file: string,
  mime: string,
): Promise<string> {
  await page.goto("/projects");
  await page.getByRole("button", { name: "新建项目" }).click();
  const dialog = page.getByRole("dialog", { name: "新建项目" });
  await dialog.getByRole("textbox", { name: /项目名称/ }).fill(`E2E ${Date.now()}`);
  await dialog.getByRole("button", { name: /创\s*建/ }).click();
  await expect(dialog).toBeHidden({ timeout: 10_000 });
  // 新建后自动进入项目详情（若未跳转则点击首行）
  if (!page.url().match(/\/projects\/[0-9a-f-]{36}/)) {
    await page.locator("tbody tr").first().click();
  }
  await expect(page).toHaveURL(/\/projects\/[0-9a-f-]{36}/);
  await page.locator('input[type="file"]').first().setInputFiles({ name: path.basename(file), mimeType: mime, buffer: fs.readFileSync(file) });
  // 等待列表出现"已校验"（worker 异步校验）
  await expect(page.getByText("已校验").first()).toBeVisible({ timeout: 90_000 });
  await page.getByText("已校验").first().click();
  await expect(page).toHaveURL(/\/datasets\//);
  return page.url().split("/datasets/")[1].split(/[?#]/)[0];
}
