import { describe, expect, it } from "vitest";
import { enResources, zhCNResources } from "./resources";

function flatten(value: unknown, prefix = ""): Record<string, string> {
  if (typeof value === "string") return { [prefix]: value };
  if (typeof value !== "object" || value === null) {
    throw new TypeError(`Invalid translation at ${prefix}`);
  }
  return Object.entries(value).reduce<Record<string, string>>(
    (result, [key, child]) => Object.assign(result, flatten(child, prefix ? `${prefix}.${key}` : key)),
    {},
  );
}

function interpolationVariables(value: string): string[] {
  return [...value.matchAll(/{{\s*([^,}\s]+)[^}]*}}/g)].map((match) => match[1]).sort();
}

const zhCN = flatten(zhCNResources);
const en = flatten(enResources);

describe("translation resources", () => {
  it("keeps identical key hierarchies in both languages", () => {
    expect(Object.keys(en).sort()).toEqual(Object.keys(zhCN).sort());
  });

  it("contains no empty translations", () => {
    for (const value of [...Object.values(zhCN), ...Object.values(en)]) {
      expect(value.trim()).not.toBe("");
    }
  });

  it("keeps interpolation variables consistent", () => {
    for (const key of Object.keys(zhCN)) {
      expect(interpolationVariables(en[key]), key).toEqual(interpolationVariables(zhCN[key]));
    }
  });

  /**
   * 静态键检查：源码里每个字面量 t("ns.key") / t("ns.key", {...}) 都必须存在于资源中。
   * 回归背景：图包对话框用了 t("figpkg.title") 但键定义在 comparison.figpkg.*，
   * 浏览器里显示原始键名——单元测试当时抓不到，直到 E2E 才暴露。
   * 动态键（模板字符串）不在此检查范围。
   */
  it("every literal t() key in source exists in resources", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    // vitest 从 frontend/ 启动，源码根目录是 src/
    const roots = [path.resolve(process.cwd(), "src")];
    const files: string[] = [];
    const walk = (dir: string) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const p = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          if (entry.name === "node_modules" || entry.name === "e2e") continue;
          walk(p);
        } else if (/\.(ts|tsx)$/.test(entry.name) && !/\.test\.(ts|tsx)$/.test(entry.name)) {
          files.push(p);
        }
      }
    };
    roots.forEach(walk);
    const keyRe = /\bt\(\s*(["'])([^"']+)\1/g;
    const missing: string[] = [];
    for (const file of files) {
      const src = fs.readFileSync(file, "utf-8");
      for (const m of src.matchAll(keyRe)) {
        const key = m[2];
        if (!(key in zhCN)) missing.push(`${path.relative(roots[0], file)} → "${key}"`);
      }
    }
    expect(missing, `源码引用了不存在的 i18n 键:\n${missing.join("\n")}`).toEqual([]);
  });
});
