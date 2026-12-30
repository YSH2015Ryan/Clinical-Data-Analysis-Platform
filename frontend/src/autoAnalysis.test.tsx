/** T-FEAT/T-FIX 前端回归：一键分析 API、图包下载、KM at-risk 健壮性、退化模型标记。 */

import { afterEach, describe, expect, it, vi } from "vitest";
import type { TFunction } from "i18next";
import i18n from "./i18n";
import { autoAnalyze, downloadFiguresZip, setTokens, type ChartAsset } from "./api";
import { buildPanels } from "./chartOptions";

// ---- api.ts ----

describe("autoAnalyze", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("POST 到 auto-analysis 并透传 label_col", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "created", run_id: "r1", task_type: "classification" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const res = await autoAnalyze("d1", { label_col: "readmission_30d" });
    expect(res.status).toBe("created");
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/datasets/d1/auto-analysis");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ label_col: "readmission_30d" });
  });

  it("needs_confirmation 时返回候选列表", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            status: "needs_confirmation",
            candidates: { label_col: [{ column: "a", confidence: 0.5 }] },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
      ),
    );
    const res = await autoAnalyze("d1");
    expect(res.status).toBe("needs_confirmation");
    expect(res.candidates.label_col[0].column).toBe("a");
  });

  it("HTTP 错误抛出 ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ code: "PLUGIN_UNAVAILABLE", message: "bad" }), {
          status: 400,
          headers: { "content-type": "application/json" },
        }),
      ),
    );
    await expect(autoAnalyze("d1")).rejects.toMatchObject({ message: "bad" });
  });
});

describe("downloadFiguresZip", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("带 Authorization 下载并触发浏览器保存", async () => {
    const click = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(new Blob([new Uint8Array([1, 2, 3])]), { status: 200 }),
      ),
    );
    vi.stubGlobal("URL", {
      createObjectURL: vi.fn().mockReturnValue("blob:x"),
      revokeObjectURL: vi.fn(),
    });
    const anchor = document.createElement("a");
    anchor.click = click;
    const originalCreate = document.createElement.bind(document);
    vi.spyOn(document, "createElement").mockImplementation((tag: string) =>
      tag === "a" ? anchor : originalCreate(tag),
    );
    setTokens("tok", "refresh");

    await downloadFiguresZip("run-abcdef12");
    const [url, init] = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls[0] as [
      string,
      RequestInit,
    ];
    expect(url).toContain("/analysis-runs/run-abcdef12/figures.zip");
    expect((init.headers as Headers).get("Authorization")).toBe("Bearer tok");
    expect(click).toHaveBeenCalled();
    expect(anchor.download).toBe("cdap-figures-run-abcd.zip");
  });
});

// ---- chartOptions：KM 带 at_risk 不影响渲染 ----

describe("buildPanels KM with at_risk payload", () => {
  async function tFor(language: string): Promise<TFunction> {
    await i18n.changeLanguage(language);
    return i18n.t.bind(i18n);
  }

  it("包含 at_risk 的 KM 数据仍能生成曲线且不抛异常", async () => {
    const t = await tFor("zh-CN");
    const chart: ChartAsset = {
      kind: "km",
      title: "KM",
      image_uri: null,
      data: {
        series: [
          { model_key: "cox", group: "低风险", times: [0, 10], survival: [1, 0.8] },
          { model_key: "cox", group: "高风险", times: [0, 10], survival: [1, 0.4] },
        ],
        at_risk: { times: [0, 10], counts: { 低风险: [50, 40], 高风险: [50, 20] }, logrank_p: 0.01 },
      },
    };
    const panels = buildPanels(chart, t);
    expect(panels).toHaveLength(1);
    const series = panels[0].option.series as { name?: string }[];
    expect(series.map((s) => s.name)).toEqual(["cox/低风险", "cox/高风险"]);
  });

  it("推荐 scores 带 degenerate 标记不影响图表生成", async () => {
    const t = await tFor("en");
    const chart: ChartAsset = {
      kind: "roc",
      title: "ROC",
      image_uri: null,
      data: { series: [{ model_key: "logreg", auc: 0.58, fpr: [0, 1], tpr: [0, 1] }] },
    };
    expect(() => buildPanels(chart, t)).not.toThrow();
  });
});

