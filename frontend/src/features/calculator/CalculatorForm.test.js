import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import CalculatorForm, { parseSafetensorsParamsBillions } from "./CalculatorForm";

// The catalog probes fired on mount never settle here: the tests do not need
// their data and a pending promise cannot trigger a state update after the
// test has finished. Plain functions rather than jest.fn(): CRA's jest config
// resets mock implementations before every test.
const pending = () => new Promise(() => {});
jest.mock("../../services/api", () => ({
  getGPUs: pending,
  getLLMs: pending,
  probeHuggingFace: pending,
}));

// FLD-SZ-14: N_kv has no default, so tests that submit supply it explicitly.
const renderForm = ({ appliedConfig, ...props } = {}) => {
  const onSubmit = jest.fn();
  render(
    <CalculatorForm
      onSubmit={onSubmit}
      loading={false}
      autoMode={false}
      setAutoMode={jest.fn()}
      optimizeMode="min_servers"
      setOptimizeMode={jest.fn()}
      gpuFilter={null}
      onOpenGpuFilter={jest.fn()}
      onOpenGpuPicker={jest.fn()}
      gpuPickerResult={null}
      onClearGpuPickerResult={jest.fn()}
      appliedConfig={appliedConfig === null ? null : { num_kv_heads: 8, ...appliedConfig }}
      onAppliedConfigConsumed={jest.fn()}
      {...props}
    />,
  );
  return { onSubmit };
};

const submit = () => fireEvent.click(screen.getByRole("button", { name: /Calculate/i }));

describe("parseSafetensorsParamsBillions", () => {
  const fp8Buckets = { BF16: 636948480, F8_E4M3: 29896998912 };

  it("uses the total instead of the first dtype bucket", () => {
    expect(parseSafetensorsParamsBillions({ parameters: fp8Buckets, total: 30533947392 })).toBe(
      30.5,
    );
  });

  it("sums the buckets when no total is reported", () => {
    expect(parseSafetensorsParamsBillions({ parameters: fp8Buckets })).toBe(30.5);
  });

  it("keeps working for single-dtype checkpoints", () => {
    expect(parseSafetensorsParamsBillions({ parameters: { BF16: 30532122624 } })).toBe(30.5);
  });

  it("returns null without a usable count", () => {
    expect(parseSafetensorsParamsBillions(undefined)).toBeNull();
    expect(parseSafetensorsParamsBillions({})).toBeNull();
    expect(parseSafetensorsParamsBillions({ parameters: { BF16: "n/a" } })).toBeNull();
  });
});

describe("CalculatorForm GPUs per server", () => {
  it("submits any count between 1 and 8", () => {
    const { onSubmit } = renderForm();

    fireEvent.change(screen.getByLabelText(/GPUs per Server/i), { target: { value: "3" } });
    submit();

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0].gpus_per_server).toBe(3);
    expect(onSubmit.mock.calls[0][0].tp_multiplier_Z).toBe(1);
  });

  it("keeps an applied odd count while TP still snaps to its allowed degrees", () => {
    const { onSubmit } = renderForm({
      appliedConfig: { gpus_per_server: 5, tp_multiplier_Z: 3 },
    });

    submit();

    expect(onSubmit.mock.calls[0][0].gpus_per_server).toBe(5);
    expect(onSubmit.mock.calls[0][0].tp_multiplier_Z).toBe(2);
  });

  it("blocks submit when the count is emptied", () => {
    const { onSubmit } = renderForm();

    fireEvent.change(screen.getByLabelText(/GPUs per Server/i), { target: { value: "" } });
    submit();

    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText(/GPUs per Server must be at least 1/i)).toBeInTheDocument();
  });
});

describe("CalculatorForm model parameters", () => {
  it("blocks submit when active parameters exceed total parameters", () => {
    const { onSubmit } = renderForm();

    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    fireEvent.click(screen.getByRole("button", { name: /Model Architecture/i }));
    fireEvent.change(screen.getByLabelText(/Parameters \(active, MoE\)/i), {
      target: { value: "3" },
    });
    fireEvent.change(screen.getByLabelText(/Parameters \(total\)/i), {
      target: { value: "0.6" },
    });
    submit();

    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText(/Active parameters \(MoE\) cannot exceed/i)).toBeInTheDocument();
  });
});

describe("CalculatorForm advanced sections", () => {
  it("expands the agentic section without a height cap", () => {
    renderForm();

    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    fireEvent.click(screen.getByRole("button", { name: /App Architecture pattern/i }));

    // The clipping bug lived in the wrapper's classes, so the assertion has to
    // look at the wrapper element itself.
    // eslint-disable-next-line testing-library/no-node-access
    const body = screen.getByText("Prefix cache hit (η_cache)").closest(".grid");
    expect(body).toHaveClass("grid-rows-[1fr]");
    expect(body.className).not.toMatch(/max-h-/);
    expect(screen.getByText("Effective values applied to sizing")).toBeInTheDocument();
  });
});

describe("CalculatorForm reasoning tokens", () => {
  const openTokens = () => {
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    fireEvent.click(screen.getByRole("button", { name: /Token Budget/i }));
  };

  it("sends reasoning off and MRT 0 by default (no 4096 default)", () => {
    const { onSubmit } = renderForm();
    submit();
    const payload = onSubmit.mock.calls[0][0];
    expect(payload.reasoning_enabled).toBe(false);
    expect(payload.reasoning_tokens_MRT).toBe(0);
    expect(payload).not.toHaveProperty("reasoning_limit_tokens");
  });

  it("presets without reasoning keep MRT at 0", () => {
    const { onSubmit } = renderForm();
    fireEvent.click(screen.getByText("7B / 2K users"));
    submit();
    expect(onSubmit.mock.calls[0][0].reasoning_tokens_MRT).toBe(0);
    expect(onSubmit.mock.calls[0][0].reasoning_enabled).toBe(false);
  });

  it("requires a limit when reasoning is on, then sends it with the 50 % note", () => {
    const { onSubmit } = renderForm();
    openTokens();
    fireEvent.click(screen.getByRole("radio", { name: "On" }));
    submit();
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText(/set the reasoning token limit/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/Reasoning limit/i), { target: { value: "4096" } });
    expect(screen.getByTestId("reasoning-mrt-note")).toHaveTextContent(
      "assumption: 50 % of the 4,096 limit",
    );
    submit();
    const payload = onSubmit.mock.calls[0][0];
    expect(payload.reasoning_enabled).toBe(true);
    expect(payload.reasoning_limit_tokens).toBe(4096);
    expect(payload).not.toHaveProperty("reasoning_measured_tokens");
  });

  it("sends the measured average when given", () => {
    const { onSubmit } = renderForm({
      appliedConfig: { reasoning_enabled: true, reasoning_limit_tokens: 4096 },
    });
    openTokens();
    fireEvent.change(screen.getByLabelText(/Measured average MRT/i), {
      target: { value: "900" },
    });
    expect(screen.getByTestId("reasoning-mrt-note")).toHaveTextContent("MRT = 900 (measured)");
    submit();
    expect(onSubmit.mock.calls[0][0].reasoning_measured_tokens).toBe(900);
  });
});

describe("Agentic presets: CoT-SC uses parallel branches", () => {
  const openAgentic = () => {
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    fireEvent.click(screen.getByRole("button", { name: /App Architecture pattern/i }));
  };

  it("sends P_par = 1 by default", () => {
    const { onSubmit } = renderForm();
    submit();
    expect(onSubmit.mock.calls[0][0].parallel_branches_P).toBe(1);
  });

  it("CoT-SC sets P_par = 5 and K_calls = 1 instead of K_calls = 5", () => {
    const { onSubmit } = renderForm();
    openAgentic();
    fireEvent.click(screen.getByRole("button", { name: /CoT-SC/ }));
    submit();
    const payload = onSubmit.mock.calls[0][0];
    expect(payload.parallel_branches_P).toBe(5);
    expect(payload.k_calls).toBe(1);
  });

  it("switching to another preset resets P_par", () => {
    const { onSubmit } = renderForm();
    openAgentic();
    fireEvent.click(screen.getByRole("button", { name: /CoT-SC/ }));
    fireEvent.click(screen.getByRole("button", { name: /ReAct agent/ }));
    submit();
    const payload = onSubmit.mock.calls[0][0];
    expect(payload.parallel_branches_P).toBe(1);
    expect(payload.k_calls).toBe(5);
  });
});

describe("CalculatorForm calibration defaults", () => {
  it("submits the dense row of methodologyDefaults.json", () => {
    // before: η_pf 0.2, η_dec 0.15, C 8 hard-coded in the form
    const defaults = require("../../data/methodologyDefaults.json").profiles.dense.values;
    const { onSubmit } = renderForm();
    submit();
    const payload = onSubmit.mock.calls[0][0];
    expect(payload.eta_prefill).toBe(defaults.eta_prefill);
    expect(payload.eta_decode).toBe(defaults.eta_decode);
    expect(payload.saturation_coeff_C).toBe(defaults.saturation_coeff_C);
    expect(payload).not.toHaveProperty("sla_reserve_justification");
  });
});

describe("CalculatorForm required physical inputs", () => {
  it("blocks submit without N_kv instead of silently using 32", () => {
    const { onSubmit } = renderForm({ appliedConfig: null });
    submit();
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText(/Enter the number of KV heads/i)).toBeInTheDocument();
  });

  it("sends N_kv once it is set", () => {
    const { onSubmit } = renderForm();
    submit();
    expect(onSubmit.mock.calls[0][0].num_kv_heads).toBe(8);
  });

  it("drops an empty BW_GPU and warns about incomplete data in manual mode", () => {
    const { onSubmit } = renderForm();
    fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
    fireEvent.click(screen.getByRole("button", { name: /Compute/i }));
    expect(screen.getByTestId("bw-missing-hint")).toBeInTheDocument();
    submit();
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty("bw_gpu_gbs");
  });

  it("sends BW_GPU entered manually", () => {
    const { onSubmit } = renderForm({ appliedConfig: { bw_gpu_gbs: 3350 } });
    submit();
    expect(onSubmit.mock.calls[0][0].bw_gpu_gbs).toBe(3350);
  });

  it.each([
    ["32B / 100K users", 1935],
    ["7B / 2K users", 1935],
    ["70B / 10K users", 2039],
  ])("preset %s fills BW_GPU from the GPU catalog (%d GB/s)", (preset, bw) => {
    const { onSubmit } = renderForm({ appliedConfig: null });
    fireEvent.click(screen.getByText(preset));
    submit();
    expect(onSubmit.mock.calls[0][0].bw_gpu_gbs).toBe(bw);
  });
});
