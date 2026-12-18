import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import activeConfigFixture from "../fixtures/activeConfig.json";
import incidentsFixture from "../fixtures/incidents.json";
import replaysFixture from "../fixtures/replays.json";
import type { ActiveConfig, Incident, ReplayReport } from "../api/types";
import { ReplayReportSection } from "./ReplayReportSection";

const replays = replaysFixture as Record<string, ReplayReport>;
const baseIncident = (incidentsFixture as Incident[])[0];
const activeCfg = activeConfigFixture as ActiveConfig;

describe("ReplayReportSection", () => {
  it("renders a PASSED report with MOCK badge, controlled-test banner, and comparison charts", () => {
    render(
      <ReplayReportSection
        report={replays["passed_repeated_cache"]}
        incident={baseIncident}
        activeConfig={activeCfg}
      />
    );

    expect(screen.getByTestId("replay-controlled-banner")).toHaveTextContent(
      "Replay is a controlled test on recorded inputs, not live traffic."
    );
    expect(screen.getByTestId("replay-verdict-chip")).toHaveTextContent("PASSED");
    expect(screen.getByTestId("data-source-badge")).toHaveTextContent("MOCK");
    expect(screen.getByTestId("replay-chart-p95_latency_ms")).toBeInTheDocument();
    expect(screen.getByTestId("replay-checks-table")).toHaveTextContent("target: >= 30%");
  });

  it("renders a REJECTED report with reason first, visible failed checks, and 'No change applied'", () => {
    render(
      <ReplayReportSection
        report={replays["rejected_unique_cache"]}
        incident={baseIncident}
        activeConfig={activeCfg}
      />
    );

    expect(screen.getByTestId("replay-verdict-chip")).toHaveTextContent("REJECTED");
    const callout = screen.getByTestId("replay-rejected-callout");
    expect(callout).toHaveTextContent("cache_ineffective_for_workload");
    expect(callout).toHaveTextContent("cache_hit_rate");
    expect(screen.getByTestId("replay-config-change-status")).toHaveTextContent(
      "No change applied"
    );
    expect(screen.getByTestId("replay-checks-table")).toHaveTextContent("✕ FAIL");
  });

  it("renders unknown usage as 'not evaluable' / 'unknown' with fail-closed notice", () => {
    render(
      <ReplayReportSection
        report={replays["unknown_usage_fail_closed"]}
        incident={baseIncident}
        activeConfig={activeCfg}
      />
    );

    expect(screen.getByTestId("replay-verdict-chip")).toHaveTextContent("REJECTED");
    expect(screen.getByTestId("replay-fail-closed-note")).toHaveTextContent(
      "Policy fails closed"
    );
    expect(screen.getByTestId("replay-checks-table")).toHaveTextContent(
      "not evaluable"
    );
  });

  it("renders insufficient sample count report clearly", () => {
    render(
      <ReplayReportSection
        report={replays["insufficient_samples"]}
        incident={baseIncident}
        activeConfig={activeCfg}
      />
    );

    expect(screen.getByTestId("replay-verdict-chip")).toHaveTextContent("REJECTED");
    expect(screen.getByTestId("replay-rejected-callout")).toHaveTextContent(
      "insufficient_samples"
    );
    expect(screen.getByTestId("replay-checks-table")).toHaveTextContent(
      "minimum_sample_count"
    );
  });
});
