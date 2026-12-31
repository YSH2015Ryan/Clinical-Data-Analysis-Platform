/**
 * T-Gate3：AnalysisWizardPage 单页确认模式组件测试。
 * 覆盖逻辑分支而非主流程（主流程由 Playwright E2E 覆盖）：
 *  - 草稿就绪后展示默认值，提交 payload 组装正确（最新 dataset_version_id / task / config / models）
 *  - 草稿端点失败 → 回退逐步向导（不白屏）
 *  - 识别失败（task_type=null）→ 回退逐步向导
 *  - 提交返回业务错误 → message.error 展示后端文案，不跳转
 *  - 结局列不在数据集列里 → 提交按钮禁用 + 错误 Alert
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";

vi.mock("./api", async (importOriginal) => {
  // 保留 DEFAULT_STEP_PARAMS 等常量（PreprocessPanel 用到），只覆盖网络函数
  const actual = await importOriginal<typeof import("./api")>();
  return {
    ...actual,
    createRun: vi.fn(),
    detectTask: vi.fn(),
    getAnalysisDraft: vi.fn(),
    getDataset: vi.fn(),
    getResearchTemplates: vi.fn().mockResolvedValue({ templates: [] }),
    listDatasetVersions: vi.fn(),
    listDatasets: vi.fn().mockResolvedValue({ items: [], next_cursor: null }),
    listModels: vi.fn(),
    recommendPreprocess: vi.fn(),
    getToken: () => "tok",
  };
});

import * as api from "./api";
import AnalysisWizardPage from "./pages/AnalysisWizardPage";

const mockedDraft = vi.mocked(api.getAnalysisDraft);
const mockedDataset = vi.mocked(api.getDataset);
const mockedModels = vi.mocked(api.listModels);
const mockedVersions = vi.mocked(api.listDatasetVersions);
const mockedCreate = vi.mocked(api.createRun);

const CONFIG: api.PreprocessConfig = {
  target: { label_col: "label" },
  steps: [{ type: "missing", params: { default: "median" } }],
  validation: { strategy: "stratified_kfold", n_splits: 5, seed: 42 },
};

const DETECTION: api.TaskDetectionResult = {
  recommended_task: "classification",
  confidence: 0.92,
  reason: "label 列为二分类",
  candidates: { label_col: [{ column: "label", confidence: 0.95 }] },
  user_override: null,
};

function datasetFixture(columns = ["age", "label"]): api.DatasetDetail {
  return {
    id: "ds1",
    name: "synthetic.xlsx",
    status: "VALIDATED",
    encoding: "utf-8",
    preview: { columns, rows: [], total_rows: 10 },
    column_profile: columns.map((c) => ({
      name: c,
      inferred_type: c === "label" ? "category" : "number",
      semantic: null,
      missing_rate: 0,
      unique: c === "label" ? 2 : 10,
    })),
  };
}

function modelsFixture(): api.ModelPlugin[] {
  return [
    {
      key: "logistic",
      name: "Logistic Regression",
      version: "1",
      task_types: ["classification"],
      capability: {},
      enabled: true,
      tier: "standard",
      role: "基线·可解释",
    },
    {
      key: "rf",
      name: "Random Forest",
      version: "1",
      task_types: ["classification"],
      capability: {},
      enabled: true,
      tier: "standard",
      role: "强模型",
    },
  ];
}

function renderAt(url: string) {
  const App = (): ReactNode => (
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/projects/:projectId/analysis" element={<AnalysisWizardPage />} />
        <Route path="/runs/:id" element={<div data-testid="run-page">run</div>} />
      </Routes>
    </MemoryRouter>
  );
  return render(<App />);
}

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

beforeEach(() => {
  vi.clearAllMocks();
  mockedDraft.mockResolvedValue({
    task_type: "classification",
    task_detection: DETECTION,
    preprocess_config: CONFIG,
    standard_models: ["logistic", "rf"],
  });
  mockedDataset.mockResolvedValue(datasetFixture());
  mockedModels.mockResolvedValue(modelsFixture());
  mockedVersions.mockResolvedValue([
    {
      id: "dv-2",
      dataset_id: "ds1",
      version_no: 2,
      transform_log: [],
      created_at: "2026-12-31T00:00:00Z",
    },
    {
      id: "dv-1",
      dataset_id: "ds1",
      version_no: 1,
      transform_log: [],
      created_at: "2026-12-30T00:00:00Z",
    },
  ]);
});

describe("AnalysisWizardPage · 单页确认模式", () => {
  it("草稿就绪：展示识别说明 + 预处理步骤 + 标准模型（带角色标签），提交用最新版本 id", async () => {
    mockedCreate.mockResolvedValue({ id: "run-1", status: "PENDING", task_type: "classification", created_at: "" });
    renderAt("/projects/p1/analysis?dataset=ds1");

    await waitFor(() => expect(screen.getByText(/label 列为二分类/)).toBeTruthy(), { timeout: 4000 });
    await waitFor(() => expect(screen.getByRole("button", { name: /confirm and start|确认并开始分析/i })).toBeTruthy());
    // 识别说明
    expect(screen.getByText(/label 列为二分类/)).toBeTruthy();
    // 预处理步骤 Tag
    expect(screen.getByText("missing")).toBeTruthy();
    // 标准模型（勾选）+ 角色标签
    expect(screen.getByText("Logistic Regression")).toBeTruthy();
    expect(screen.getByText("基线·可解释")).toBeTruthy();
    expect(screen.getByText("强模型")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /confirm and start|确认并开始分析/i }));
    await waitFor(() => expect(mockedCreate).toHaveBeenCalledTimes(1));
    expect(mockedVersions).toHaveBeenCalledWith("ds1");
    const body = mockedCreate.mock.calls[0][0];
    expect(body.dataset_version_id).toBe("dv-2"); // 服务端按 version_no 降序，取第一个
    expect(body.task_type).toBe("classification");
    expect(body.preprocess_config).toEqual(CONFIG);
    expect(body.selected_models.sort()).toEqual(["logistic", "rf"]);
    // 提交成功后跳转运行监控
    await waitFor(() => expect(screen.getByTestId("run-page")).toBeTruthy());
  });

  it("草稿端点失败 → 回退逐步向导（显示步骤条，不白屏）", async () => {
    mockedDraft.mockRejectedValue(new Error("draft boom") as never);
    renderAt("/projects/p1/analysis?dataset=ds1");
    // 逐步向导 Step 1 有「下一步」按钮；单页模式没有
    await waitFor(() => expect(screen.getByRole("button", { name: /next|下一步/i })).toBeTruthy());
    expect(screen.queryByRole("button", { name: /confirm and start|确认并开始分析/i })).toBeNull();
  });

  it("草稿可用但识别失败（task_type=null）→ 警告提示 + 引导进入逐步向导，不显示单页提交", async () => {
    mockedDraft.mockResolvedValue({
      task_type: null,
      task_detection: null,
      preprocess_config: CONFIG,
      standard_models: [],
    });
    renderAt("/projects/p1/analysis?dataset=ds1");
    // 先看到解释性警告（不是白屏、也不是直接静默切向导）
    await waitFor(() => expect(screen.getByText(/未能自动识别任务类型|Could not detect the task type/)).toBeTruthy());
    expect(screen.queryByRole("button", { name: /confirm and start|确认并开始分析/i })).toBeNull();
    expect(mockedCreate).not.toHaveBeenCalled();
    // 点击后才切到逐步向导
    fireEvent.click(screen.getByRole("button", { name: /进入逐步向导|Open guided wizard/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: /next|下一步/i })).toBeTruthy());
  });

  it("提交返回业务错误 → message.error 展示后端文案，不跳转", async () => {
    mockedCreate.mockRejectedValue({
      code: "TASK_NOT_SUPPORTED",
      message: "该任务类型暂不支持",
    } as never);
    renderAt("/projects/p1/analysis?dataset=ds1");
    await waitFor(() => expect(screen.getByRole("button", { name: /confirm and start|确认并开始分析/i })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: /confirm and start|确认并开始分析/i }));
    await waitFor(() => expect(screen.getByText("该任务类型暂不支持")).toBeTruthy());
    expect(screen.queryByTestId("run-page")).toBeNull();
  });

  it("结局列不在数据集列中 → 提交禁用并显示校验错误", async () => {
    mockedDataset.mockResolvedValue(datasetFixture(["age", "other"]));
    renderAt("/projects/p1/analysis?dataset=ds1");
    await waitFor(() => expect(screen.getByRole("button", { name: /confirm and start|确认并开始分析/i })).toBeTruthy());
    const btn = await waitFor(() => screen.getByRole("button", { name: /confirm and start|确认并开始分析/i }));
    await waitFor(() => expect(btn.hasAttribute("disabled")).toBe(true));
    expect(mockedCreate).not.toHaveBeenCalled();
  });
});
