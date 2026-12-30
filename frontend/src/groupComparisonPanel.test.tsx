/** T-FEAT：组间比较面板渲染回归。 */

import { render, screen, waitFor } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import type { ChartAsset, GroupComparisonPayload } from "./api";

vi.mock("./components/ChartPanel", () => ({
  default: () => <div data-testid="chart-panel" />,
}));

beforeAll(() => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn().mockImplementation((q: string) => ({
      matches: false,
      media: q,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  );
});

const gc: GroupComparisonPayload = {
  design: "group_comparison",
  group_col: "入组分组(TRA/TFA)",
  group_levels: ["TRA", "TFA"],
  n_total: 92,
  baseline_cols: ["年龄", "性别"],
  warnings: ["亚组分析为探索性"],
  outcomes: [
    {
      column: "术后首次下床时间(h)",
      kind: "continuous",
      primary: true,
      n_used: 92,
      group_stats: {
        TRA: { n: 28, median: 3.5, q1: 3, q3: 4 },
        TFA: { n: 64, median: 24, q1: 24, q3: 26 },
      },
      test: "Mann-Whitney U",
      statistic: 10,
      p_value: 1e-14,
      p_adjusted: 5e-14,
      correction: "holm",
      effect: { measure: "rank-biserial r", value: -1, ci_lower: -1, ci_upper: -0.98, label: "r=-1.00" },
      adjusted: {
        measure: "调整后 β",
        effect: 21.27,
        ci_lower: 20.31,
        ci_upper: 22.22,
        p_value: 1e-20,
        confounders: ["年龄", "性别", "BMI"],
        n_used: 92,
        label: "调整后 β=21.27",
      },
      adjusted_note: null,
    },
  ],
  subgroup: [
    {
      variable: "性别",
      levels: [
        { level: "男", n: 80, effect: 20.1, ci_lower: 19, ci_upper: 21, p_value: 0.001 },
        { level: "女", n: 12, effect: null, note: "样本不足" },
      ],
      interaction_p: 0.31,
    },
  ],
  smd: [
    { variable: "年龄", smd: -0.22, imbalanced: true },
    { variable: "性别", smd: 0.05, imbalanced: false },
  ],
};

const charts: ChartAsset[] = [
  { kind: "love_plot", title: "基线均衡性", data: { rows: gc.smd }, image_uri: null },
];

describe("GroupComparisonPanel", () => {
  it("渲染结局比较表、调整效应、SMD 与亚组", async () => {
    const { default: GroupComparisonPanel } = await import("./pages/GroupComparisonPanel");
    render(<GroupComparisonPanel gc={gc} charts={charts} />);
    await waitFor(() => expect(screen.getAllByText("术后首次下床时间(h)").length).toBeGreaterThan(0));
    expect(screen.getByText(/调整后 β=21\.27/)).toBeTruthy();
    expect(screen.getByText(/3\.50/)).toBeTruthy();
    expect(screen.getByText("年龄")).toBeTruthy();
    expect(screen.getByText("-0.220")).toBeTruthy(); // SMD 值（不依赖语言）
    expect(screen.getByText("0.050")).toBeTruthy();
    expect(screen.getByText("样本不足")).toBeTruthy();
    expect(screen.getAllByText(/亚组分析为探索性|exploratory|hypothesis generation/i).length).toBeGreaterThan(0);
    expect(screen.getAllByTestId("chart-panel").length).toBeGreaterThan(0);
  }, 15000);
});
