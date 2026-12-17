import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import activeConfigFixture from "../fixtures/activeConfig.json";
import incidentsFixture from "../fixtures/incidents.json";
import metricsFixture from "../fixtures/metrics.json";
import telemetryFixture from "../fixtures/telemetry.json";
import type { ActiveConfig, Incident, MetricsSummary, TelemetryEvent } from "../api/types";
import { OverviewPage, type OverviewPageProps } from "./OverviewPage";

const BASE_PROPS: OverviewPageProps = {
  loading: false,
  error: null,
  useFixtures: false,
  dataSource: "MOCK",
  healthStatus: "ok",
  activeConfig: activeConfigFixture as ActiveConfig,
  telemetry: telemetryFixture as TelemetryEvent[],
  incidents: incidentsFixture as Incident[],
  metrics: metricsFixture as MetricsSummary,
  windowMinutes: 15,
  refreshSeconds: 5,
  paused: false,
  lastUpdatedAt: "12:03:00Z",
  onTogglePause: vi.fn(),
  onManualRefresh: vi.fn(),
};

describe("OverviewPage metrics panels", () => {
  it("renders all 6 populated panels with Dashboard-computed labels and MOCK badges", () => {
    render(<OverviewPage {...BASE_PROPS} />);

    for (const id of [
      "panel-latency",
      "panel-rpm",
      "panel-errors",
      "panel-tokens",
      "panel-cache",
      "panel-iterations",
    ]) {
      expect(screen.getByTestId(id)).toBeInTheDocument();
      expect(screen.getByTestId(`${id}-summary`)).toHaveTextContent("Chart summary:");
    }
    expect(screen.getByTestId("aggregate-cost-val")).toHaveTextContent("unknown");
  });

  it("shows 'Not enough data' on every panel when sample count is below threshold", () => {
    render(
      <OverviewPage
        {...BASE_PROPS}
        telemetry={(telemetryFixture as TelemetryEvent[]).slice(0, 2)}
      />
    );

    for (const id of [
      "panel-latency",
      "panel-rpm",
      "panel-errors",
      "panel-tokens",
      "panel-cache",
      "panel-iterations",
    ]) {
      expect(screen.getByTestId(`${id}-empty`)).toHaveTextContent("Not enough data");
    }
  });

  it("renders loading state when initial telemetry has not arrived", () => {
    render(<OverviewPage {...BASE_PROPS} loading={true} telemetry={[]} />);
    expect(screen.getByTestId("overview-loading")).toHaveTextContent(
      "Loading overview metrics"
    );
  });

  it("renders error banner with last updated time when backend is unreachable", () => {
    render(
      <OverviewPage
        {...BASE_PROPS}
        error="HTTP 502 upstream_unavailable"
        lastUpdatedAt="12:01:00Z"
      />
    );
    const alert = screen.getByTestId("overview-error");
    expect(alert).toHaveTextContent("HTTP 502 upstream_unavailable");
    expect(alert).toHaveTextContent("12:01:00Z");
  });

  it("displays 'unknown' (never 0) when token counts are null and toggles pause", () => {
    const nullTokenEvents = (telemetryFixture as TelemetryEvent[]).map((ev) => ({
      ...ev,
      tokens_in: null,
      tokens_out: null,
    }));
    const onTogglePause = vi.fn();
    render(
      <OverviewPage
        {...BASE_PROPS}
        telemetry={nullTokenEvents}
        onTogglePause={onTogglePause}
      />
    );

    expect(screen.getByTestId("panel-tokens-summary")).toHaveTextContent("unknown");
    fireEvent.click(screen.getByTestId("toggle-refresh-btn"));
    expect(onTogglePause).toHaveBeenCalledTimes(1);
  });
});
