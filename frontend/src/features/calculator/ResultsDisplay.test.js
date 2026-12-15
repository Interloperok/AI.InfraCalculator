import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import ResultsDisplay from "./ResultsDisplay";
import { downloadReport } from "../../services/api";

jest.mock("../../services/api", () => ({
  downloadReport: jest.fn(),
}));

jest.mock("recharts", () => {
  const React = require("react");
  return {
    PieChart: ({ children }) => <div data-testid="pie-chart">{children}</div>,
    Pie: ({ children }) => <div data-testid="pie">{children}</div>,
    Cell: () => <span data-testid="pie-cell" />,
    ResponsiveContainer: ({ children }) => <div data-testid="responsive">{children}</div>,
    Tooltip: () => <div data-testid="chart-tooltip" />,
  };
});

const baseResults = {
  instance_total_mem_gb: 640,
  model_mem_gb: 128,
  kv_free_per_instance_tp_gb: 384,
  cost_estimate_usd: 125000,
  Ssim_concurrent_sessions: 560,
  TS_session_context: 8192,
  servers_final: 12,
  servers_by_memory: 10,
  servers_by_compute: 12,
  sessions_per_server: 112,
  instances_per_server_tp: 2,
  S_TP_z: 56,
  th_server_comp: 3.8,
  th_prefill: 3210,
  th_decode: 980,
  gpus_per_server: 8,
  gpus_per_instance: 1,
  gpus_per_instance_tp: 2,
  total_gpu_count: 96,
  ttft_analyt: 0.92,
  ttft_sla_target: 1.0,
  ttft_sla_pass: true,
  e2e_latency_analyt: 1.8,
  e2e_latency_sla_target: 2.0,
  e2e_latency_sla_pass: true,
  sla_passed: true,
  sla_recommendations: [],
  T_tokens_per_request: 1600,
  SL_sequence_length: 4000,
  kv_per_session_gb: 3.9,
  kv_free_per_instance_gb: 220,
  Kbatch_tokens_per_batch: 9.3,
  S_TP_base: 1,
  gpu_tflops_used: 312,
  Fcount_model_tflops: 65.5,
  FPS_flops_per_token: 31300,
  Tdec_tokens: 400,
  Cmodel_rps: 1.9,
};

describe("ResultsDisplay", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("renders loading state", () => {
    render(<ResultsDisplay results={null} loading error={null} inputData={null} />);

    expect(screen.getByText("Calculating server requirements...")).toBeInTheDocument();
  });

  it("renders warning and empty states", () => {
    const { rerender } = render(
      <ResultsDisplay results={null} loading={false} error="Sizing warning" inputData={null} />,
    );
    expect(screen.getByText("Sizing warning")).toBeInTheDocument();

    rerender(<ResultsDisplay results={null} loading={false} error={null} inputData={null} />);
    expect(screen.getByText("No results yet")).toBeInTheDocument();
  });

  it("renders detailed results, switches tabs, and downloads report", async () => {
    downloadReport.mockResolvedValueOnce({ success: true });
    const inputData = { params_billions: 70 };

    render(
      <ResultsDisplay results={baseResults} loading={false} error={null} inputData={inputData} />,
    );

    expect(screen.getByText("Calculation Results")).toBeInTheDocument();
    expect(screen.getByText("Servers")).toBeInTheDocument();
    expect(screen.getByText(/96 GPUs/i)).toBeInTheDocument(); // total_gpu_count
    expect(screen.getByText("SLA Validation")).toBeInTheDocument();
    expect(screen.getByTestId("pie-chart")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Compute Path" }));
    expect(screen.getByText("Server Throughput (Th_server)")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Download Excel Report/i }));
    await waitFor(() => expect(downloadReport).toHaveBeenCalledWith(inputData));
  });

  it("shows backend message when report generation returns error payload", async () => {
    downloadReport.mockResolvedValueOnce({ error: "Template is missing" });

    render(
      <ResultsDisplay
        results={{ ...baseResults, sla_passed: false, sla_recommendations: ["Increase TP"] }}
        loading={false}
        error={null}
        inputData={{ params_billions: 13 }}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Download Excel Report/i }));
    expect(await screen.findByText("Template is missing")).toBeInTheDocument();

    fireEvent.click(screen.getByTitle("SLA notifications"));
    expect(screen.getByText("SLA Notifications")).toBeInTheDocument();
    expect(screen.getByText("Increase TP")).toBeInTheDocument();
  });

  it("handles report download exceptions", async () => {
    downloadReport.mockRejectedValueOnce(new Error("Network down"));

    render(
      <ResultsDisplay results={baseResults} loading={false} error={null} inputData={{ p: 1 }} />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Download Excel Report/i }));
    expect(await screen.findByText("Network down")).toBeInTheDocument();
  });
  it("shows the MRT source and the 25/50/100 % sensitivity", () => {
    render(
      <ResultsDisplay
        results={{
          ...baseResults,
          mrt_effective: 2048,
          mrt_source: "assumption_half_limit",
          mrt_note: "MRT = 2 048 (допущение: 50 % лимита 4 096, без замера)",
          mrt_sensitivity: { 25: 25, 50: 34, 100: 1 },
          mrt_sensitivity_status: { 25: "ok", 50: "ok", 100: "sla_unreachable" },
        }}
        loading={false}
        error={null}
        inputData={null}
      />,
    );
    expect(screen.getByTestId("mrt-note")).toHaveTextContent("50 % лимита");
    expect(screen.getByTestId("mrt-sensitivity")).toHaveTextContent(
      "25 / 34 / 1 (SLA unreachable)",
    );
  });

  it("hides the MRT block when reasoning is off", () => {
    render(
      <ResultsDisplay
        results={{ ...baseResults, mrt_source: "off", mrt_note: "MRT = 0" }}
        loading={false}
        error={null}
        inputData={null}
      />,
    );
    expect(screen.queryByTestId("mrt-note")).not.toBeInTheDocument();
  });

  it("states a missing SLA target instead of an empty notification bell", () => {
    render(
      <ResultsDisplay
        results={{
          ...baseResults,
          ttft_sla_target: null,
          e2e_latency_sla_target: null,
          ttft_sla_pass: null,
          e2e_latency_sla_pass: null,
          sla_passed: null,
        }}
        loading={false}
        error={null}
        inputData={{}}
      />,
    );
    expect(screen.getByTestId("sla-not-set")).toHaveTextContent("SLA not set, not checked");
    expect(screen.queryByTitle("SLA notifications")).not.toBeInTheDocument();
    expect(screen.getAllByText(/0\.92/).length).toBeGreaterThan(0);
  });

  it("shows user RPM, LLM RPM, BS_real bound, η_TP and default fields", () => {
    render(
      <ResultsDisplay
        results={{
          ...baseResults,
          peak_user_rpm: 150,
          peak_rpm: 750,
          BS_real: 42,
          eta_tp_note: "η_TP = 0,8 (допущение: NVLink)",
          calibration_profile_used: "dense",
          calibration_source: "Е.5, ряд dense",
          calibration_coefficients: { eta_prefill: 0.167 },
          calibration_overrides: ["eta_prefill"],
          methodology_default_fields: ["SP — системный промпт, токенов = 1000"],
        }}
        loading={false}
        error={null}
        inputData={{}}
      />,
    );
    const block = screen.getByTestId("assumptions");
    expect(block).toHaveTextContent("User requests, RPM150");
    expect(block).toHaveTextContent("Model calls, LLM RPM750");
    expect(block).toHaveTextContent("BS_real — calls in work42.00");
    expect(block).toHaveTextContent("η_TP = 0,8");
    expect(block).toHaveTextContent("set explicitly: eta_prefill");
    expect(screen.getByTestId("default-fields")).toHaveTextContent("SP — системный промпт");
    expect(screen.getByText("Peak LLM RPM")).toBeInTheDocument();
  });

  it("flags incomplete data and blocks the SLA verdict", () => {
    const results = {
      ...baseResults,
      sizing_status: "incomplete_data",
      missing_inputs: ["bw_gpu_gbs"],
      sla_passed: null,
      sla_check_blocked: true,
      input_warnings: ["MoE: P_total used as upper bound"],
    };
    render(<ResultsDisplay results={results} loading={false} error={null} inputData={null} />);

    expect(screen.getByTestId("sizing-status-banner")).toHaveTextContent(
      "Incomplete data, not for budget",
    );
    expect(screen.getByTestId("sizing-status-banner")).toHaveTextContent(
      "GPU memory bandwidth (BW_GPU)",
    );
    expect(screen.getByTestId("sizing-status-banner")).not.toHaveTextContent("bw_gpu_gbs");
    expect(screen.getByTestId("sla-blocked-badge")).toHaveTextContent("SLA not checked");
    expect(screen.getByTestId("input-warnings")).toHaveTextContent("P_total used as upper bound");
  });

  it("shows no status banner for ok results", () => {
    render(
      <ResultsDisplay
        results={{ ...baseResults, sizing_status: "ok" }}
        loading={false}
        error={null}
        inputData={null}
      />,
    );
    expect(screen.queryByTestId("sizing-status-banner")).not.toBeInTheDocument();
    expect(screen.queryByTestId("sla-blocked-badge")).not.toBeInTheDocument();
  });
  it("shows the limit batch, constraint and both states without internal codes", () => {
    const state = {
      load_label: "calc",
      is_upper_bound: true,
      bs_real: 9,
      rho_pf: 0.1723,
      ttft: 0.6886,
      e2e_load: 30.3522,
      q: 0.9864,
    };
    const results = {
      ...baseResults,
      sizing_status: "result_sensitive",
      status_flags: ["result_sensitive", "low_instance_memory"],
      delta: 0.0812,
      b_lim: 9.6092,
      b_lim_constraint: "session_rate",
      servers_cap: 34,
      servers_unconstrained: null,
      state_calc: state,
      state_nom: { ...state, load_label: "nom", is_upper_bound: false, q: null },
    };
    render(<ResultsDisplay results={results} loading={false} error={null} inputData={null} />);

    const banner = screen.getByTestId("sizing-status-banner");
    expect(banner).toHaveTextContent("Result is sensitive to inputs");
    expect(banner).toHaveTextContent("0.08");
    expect(screen.getByTestId("sizing-status-extra")).toHaveTextContent("Low memory per instance");
    expect(banner).not.toHaveTextContent(/[A-Z]{2,}-[A-Z]{2,}|§/);

    fireEvent.click(screen.getByRole("button", { name: "Compute Path" }));
    const block = screen.getByTestId("batch-limit-block");
    expect(block).toHaveTextContent("9.609");
    expect(block).toHaveTextContent("Session request rate");
    expect(block).toHaveTextContent("Servers by session flow");
    expect(screen.getByTestId("batch-state-calc")).toHaveTextContent("upper bound");
    expect(screen.getByTestId("batch-state-nom")).toHaveTextContent("not applicable");
  });

  it("renders a dash when the compute server count is not available", () => {
    render(
      <ResultsDisplay
        results={{ ...baseResults, servers_by_compute: null }}
        loading={false}
        error={null}
        inputData={null}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Compute Path" }));
    expect(screen.getByTestId("servers-by-compute")).toHaveTextContent("—");
  });
});
