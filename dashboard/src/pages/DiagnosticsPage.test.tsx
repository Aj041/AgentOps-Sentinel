import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { DiagnosticsPage } from "./DiagnosticsPage";

describe("DiagnosticsPage", () => {
  it("renders 'not available yet' for self-monitoring and usage when endpoints are absent", () => {
    render(
      <DiagnosticsPage
        useFixtures={false}
        dataSource="MOCK"
        healthStatus="ok"
        readyStatus="ready"
        activeConfig={null}
        selfMonitoring={{
          available: false,
          status: "not available yet",
          captured_at: "2026-12-19T14:30:00Z",
          data: null,
        }}
        usageSummary={{
          available: false,
          status: "not available yet",
          captured_at: "2026-12-19T14:30:00Z",
          by_data_source: [],
        }}
        lastUpdatedAt="14:30:00Z"
        error={null}
      />
    );

    expect(screen.getByTestId("diagnostics-capture-time")).toHaveTextContent(
      "2026-12-19T14:30:00Z"
    );
    expect(screen.getByTestId("self-monitoring-card")).toHaveTextContent(
      /not available yet/i
    );
    expect(screen.getByTestId("usage-by-source-card")).toHaveTextContent(
      /not available yet/i
    );
  });

  it("renders populated self-monitoring, usage with unknown cost (never 0), and downloads bundle", async () => {
    const mockDownload = vi.fn().mockResolvedValue({
      status: 200,
      capturedAt: "2026-12-19T14:35:00Z",
      filename: "sentinel-evidence-20261219T143500Z.json",
      payload: { captured_at: "2026-12-19T14:35:00Z", redacted: true },
      error: null,
    });
    // Stub URL.createObjectURL / revokeObjectURL in jsdom
    URL.createObjectURL = vi.fn(() => "blob:test");
    URL.revokeObjectURL = vi.fn();

    render(
      <DiagnosticsPage
        useFixtures={false}
        dataSource="MOCK"
        healthStatus="ok"
        readyStatus="ready"
        activeConfig={null}
        selfMonitoring={{
          available: true,
          status: "ok",
          captured_at: "2026-12-19T14:35:00Z",
          data: {
            detector_loop_last_run: "2026-12-19T14:34:55Z",
            investigation_failures: 1,
            llm_budget_exhausted_count: 0,
            stage_timings_ms: { detect: 14.2, replay: 82.1 },
          },
        }}
        usageSummary={{
          available: true,
          status: "ok",
          captured_at: "2026-12-19T14:35:00Z",
          by_data_source: [
            {
              data_source: "mock",
              llm_calls: 9,
              tokens_in: 1400,
              tokens_out: 450,
              estimated_cost: null,
            },
          ],
        }}
        lastUpdatedAt="14:35:00Z"
        error={null}
        onDownloadBundle={mockDownload}
      />
    );

    expect(screen.getByTestId("self-monitoring-card")).toHaveTextContent(
      "2026-12-19T14:34:55Z"
    );
    expect(screen.getByTestId("self-monitoring-card")).toHaveTextContent("82.1 ms");
    expect(screen.getByTestId("usage-by-source-card")).toHaveTextContent("unknown");
    expect(screen.getByTestId("usage-by-source-card")).not.toHaveTextContent("$0.0000");

    fireEvent.click(screen.getByTestId("download-evidence-btn"));
    await waitFor(() => {
      expect(mockDownload).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId("evidence-download-status")).toHaveTextContent(
        "sentinel-evidence-20261219T143500Z.json"
      );
    });
  });
});
