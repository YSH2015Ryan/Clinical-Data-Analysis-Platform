/** ComparisonPage 回归：退化模型警示 + 图包按钮可用性（mock api）。 */

import { render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeAll, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({
  asGroupComparison: () => null, // 预测任务：非组间比较
  getRun: vi.fn().mockResolvedValue({
    id: "r1",
    status: "COMPLETED",
    task_type: "classification",
    created_at: "2026-01-01T00:00:00Z",
    integrity: null,
    exploratory_mode: false,
    error: null,
    task_detection: null,
  }),
  getComparison: vi.fn().mockResolvedValue({
    table: [
      {
        model_key: "logreg",
        status: "SUCCESS",
        metrics: {
          auc: { mean: 0.58, std: 0.05 },
          recall: { mean: 0, std: 0 },
          precision: { mean: 0, std: 0 },
          brier: { mean: 0.1, std: 0.01 },
        },
        error: null,
        duration_ms: 10,
      },
    ],
    ranking: ["logreg"],
    recommendation: {
      ranking: ["logreg"],
      top: [
        {
          model_key: "logreg",
          rank: 1,
          reason: "在默认阈值 0.5 下对全部样本预测阴性（敏感度=0，精确率=0）",
        },
      ],
      primary_metric: "auc",
      formula: "",
      scores: [{ model_key: "logreg", score: 0.4, components: {}, degenerate: true }],
      degenerate_models: ["logreg"],
      // 回归：退化模型同时出现在 top 与 not_recommended 中，曾导致 React key 重复
      not_recommended: [{ model_key: "logreg", reason: "全预测阴性" }],
    },
    charts: [],
  }),
  downloadRunManifest: vi.fn(),
  downloadFiguresZip: vi.fn().mockResolvedValue(undefined),
  iterateRun: vi.fn(),
  rerunModel: vi.fn(),
}));

const matchMedia = vi.fn().mockImplementation((q: string) => ({
  matches: false,
  media: q,
  onchange: null,
  addListener: vi.fn(),
  removeListener: vi.fn(),
  addEventListener: vi.fn(),
  removeEventListener: vi.fn(),
  dispatchEvent: vi.fn(),
}));

beforeAll(() => {
  vi.stubGlobal("matchMedia", matchMedia);
  vi.stubGlobal("getComputedStyle", window.getComputedStyle);
});

describe("ComparisonPage", () => {
  it("渲染性能表并展示退化模型的推荐理由", async () => {
    const { default: ComparisonPage } = await import("./pages/ComparisonPage");
    const App = (): ReactNode => (
      <MemoryRouter initialEntries={["/runs/r1/comparison"]}>
        <Routes>
          <Route path="/runs/:id/comparison" element={<ComparisonPage />} />
        </Routes>
      </MemoryRouter>
    );
    render(<App />);
    await waitFor(() => expect(screen.getAllByText("logreg").length).toBeGreaterThan(0), {
      timeout: 8000,
    });
    expect(screen.getByText(/全部样本预测阴性/)).toBeTruthy();
  }, 15000);

  it("COMPLETED 状态下图包按钮可用", async () => {
    const { default: ComparisonPage } = await import("./pages/ComparisonPage");
    const App = (): ReactNode => (
      <MemoryRouter initialEntries={["/runs/r1/comparison"]}>
        <Routes>
          <Route path="/runs/:id/comparison" element={<ComparisonPage />} />
        </Routes>
      </MemoryRouter>
    );
    render(<App />);
    await waitFor(() => expect(screen.getAllByText("logreg").length).toBeGreaterThan(0), {
      timeout: 8000,
    });
    const btn = screen.getByRole("button", { name: /下载期刊图包|Download figure package/ });
    expect(btn).not.toBeDisabled();
  }, 15000);
});
