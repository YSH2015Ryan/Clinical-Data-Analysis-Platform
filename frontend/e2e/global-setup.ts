/**
 * E2E 前置：① 后端必须可达且就绪（readyz 三组件 ok），不可达则整组失败——E2E 不应
 * 静默跳过让 CI 假绿；② 清一次登录限流（5 次/5 分钟/账号）。
 */
import type { FullConfig } from "@playwright/test";

const API = process.env.CDAP_API_URL ?? "http://127.0.0.1:8000/api/v1";

/** 找 redis-cli：REDIS_CLI 环境变量 > PATH > winget 安装目录。找不到返回 null。 */
async function resolveRedisCli(): Promise<string | null> {
  if (process.env.REDIS_CLI) return process.env.REDIS_CLI;
  const { execFileSync } = await import("node:child_process");
  try {
    execFileSync("redis-cli", ["--version"], { stdio: "ignore" });
    return "redis-cli";
  } catch {
    /* not on PATH */
  }
  if (process.platform === "win32" && process.env.LOCALAPPDATA) {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const candidate = path.join(
      process.env.LOCALAPPDATA,
      "Microsoft",
      "WinGet",
      "Packages",
      "taizod1024.redis-windows-fork_Microsoft.Winget.Source_8vekyb3d8bbwe",
      "redis-cli.exe",
    );
    return fs.existsSync(candidate) ? candidate : null;
  }
  return null;
}

/**
 * 清登录限流 key（cdap:login:*）。找不到 redis-cli / 无权限时静默跳过——
 * 这只是让测试更稳，不是被测对象。默认按本地开发 Redis 配置。
 */
async function clearLoginRateLimit(): Promise<void> {
  const url = process.env.CDAP_REDIS_URL ?? "redis://:dev_redis_password@localhost:6379/0";
  try {
    const cli = await resolveRedisCli();
    if (!cli) return;
    const { execFileSync } = await import("node:child_process");
    const u = new URL(url);
    const auth = u.password ? ["-a", decodeURIComponent(u.password), "--no-auth-warning"] : [];
    const keys = execFileSync(cli, [...auth, "--scan", "--pattern", "cdap:login:*"], {
      encoding: "utf-8",
    })
      .split("\n")
      .filter(Boolean);
    for (const k of keys) execFileSync(cli, [...auth, "DEL", k], { stdio: "ignore" });
  } catch {
    /* ignore */
  }
}

export default async function globalSetup(_config: FullConfig): Promise<void> {
  let lastErr = "";
  for (let i = 0; i < 10; i++) {
    try {
      const r = await fetch(`${API}/readyz`);
      if (r.ok) {
        const body = (await r.json()) as { components?: Record<string, string> };
        const bad = Object.entries(body.components ?? {}).filter(([, v]) => v !== "ok");
        if (bad.length === 0) {
          await clearLoginRateLimit();
          return;
        }
        lastErr = `components not ready: ${JSON.stringify(bad)}`;
      } else {
        lastErr = `readyz HTTP ${r.status}`;
      }
    } catch (e) {
      lastErr = String(e);
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  throw new Error(
    `[e2e] backend not ready at ${API}: ${lastErr}\n` +
      "Start the stack first: backend/run_windows.py (or uvicorn) + celery worker + postgres + redis.",
  );
}
