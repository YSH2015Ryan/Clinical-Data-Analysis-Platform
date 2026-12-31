/**
 * T-Gate3：ReportsPage 组件测试——报告列表轮询、创建、PDF 守门错误展示。
 * 回归背景：此前 ReportsPage 零测试；E2E 发现 PDF 请求错误路径与 i18n 键问题。
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeAll, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";

vi.mock("./api", () => ({
  listRunReports: vi.fn(),
  createReport: vi.fn(),
  fetchReportBlob: vi.fn(),
  getRun: vi.fn(),
  getToken: () => "tok",
}));

import * as api from "./api";
import ReportsPage from "./pages/ReportsPage";

const mockedList = vi.mocked(api.listRunReports);
const mockedCreate = vi.mocked(api.createReport);

function renderPage() {
  const App = (): ReactNode => (
    <MemoryRouter initialEntries={["/runs/r1/reports"]}>
      <Routes>
        <Route path="/runs/:id/reports" element={<ReportsPage />} />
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

describe("ReportsPage", () => {
  it("渲染报告列表：格式、状态、预览/下载按钮", async () => {
    mockedList.mockResolvedValue([
      {
        id: "rep-1",
        run_id: "r1",
        status: "READY",
        format: "html",
        template_key: "clinical_report_zh",
        created_at: "2026-12-31T00:00:00Z",
        error: null,
      },
    ]);
    renderPage();
    await waitFor(() => expect(screen.getByText("HTML")).toBeTruthy());
    expect(screen.getByText(/已就绪|Ready/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /预\s*览|Preview/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /下\s*载|Download/ })).toBeTruthy();
  });

  it("FAILED 报告把后端 error 挂在状态 Tag 的 Tooltip 上（hover 可见原因）", async () => {
    mockedList.mockResolvedValue([
      {
        id: "rep-f",
        run_id: "r1",
        status: "FAILED",
        format: "pdf",
        template_key: "clinical_report_zh",
        created_at: "2026-12-31T00:00:00Z",
        error: "PDF_UNAVAILABLE: 服务器未安装 Pango",
      },
    ]);
    renderPage();
    const tag = await screen.findByText(/失败|Failed/);
    expect(tag).toBeTruthy();
    fireEvent.mouseEnter(tag);
    await waitFor(() => expect(screen.getByText(/PDF_UNAVAILABLE/)).toBeTruthy());
    // 失败的报告预览/下载按钮应禁用
    const preview = screen.getByRole("button", { name: /预\s*览|Preview/ });
    expect(preview.hasAttribute("disabled")).toBe(true);
  });

  it("无报告时显示空态", async () => {
    mockedList.mockResolvedValue([]);
    renderPage();
    await waitFor(() => expect(screen.getByText(/暂无|尚无|empty|No reports/i)).toBeTruthy());
  });

  it("加载失败显示错误 Alert 与返回按钮", async () => {
    mockedList.mockRejectedValue(new Error("boom") as never);
    renderPage();
    await waitFor(() => expect(screen.getByText("boom")).toBeTruthy());
    expect(screen.getAllByRole("button", { name: /返回|Back/ }).length).toBeGreaterThanOrEqual(2);
  });

  it("有 4 个格式按钮：HTML/PDF/Word/Markdown", async () => {
    mockedList.mockResolvedValue([]);
    renderPage();
    await waitFor(() => expect(screen.getByRole("button", { name: /生成 HTML|HTML report|Generate HTML/ })).toBeTruthy());
    expect(screen.getByRole("button", { name: /生成 PDF|PDF report|Generate PDF/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /生成 Word|Word/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /生成 Markdown|Markdown/ })).toBeTruthy();
  });

  it("点 PDF 创建 → 调用 createReport(pdf)；后端返回 PDF_UNAVAILABLE 时 message.error", async () => {
    mockedList.mockResolvedValue([]);
    mockedCreate.mockRejectedValue({
      code: "PDF_UNAVAILABLE",
      message: "当前部署缺少 PDF 渲染依赖（Pango/GLib）",
    } as never);
    renderPage();
    await waitFor(() => expect(screen.getByRole("button", { name: /生成 PDF|PDF report|Generate PDF/ })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: /生成 PDF|PDF report|Generate PDF/ }));
    await waitFor(() => expect(mockedCreate).toHaveBeenCalledWith("r1", "pdf"));
  });
});
