import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import incidentTimelinesFixture from "../fixtures/incidentTimelines.json";
import incidentsFixture from "../fixtures/incidents.json";
import type { Incident, IncidentState, IncidentTimelineEntry } from "../api/types";
import { IncidentDetailPage } from "./IncidentDetailPage";
import { IncidentsPage } from "./IncidentsPage";

const ALL_10_STATUSES: IncidentState[] = [
  "DETECTED",
  "INVESTIGATING",
  "PROPOSED",
  "REPLAYED",
  "REJECTED",
  "AWAITING_APPROVAL",
  "APPLIED",
  "VERIFYING",
  "RESOLVED",
  "ROLLED_BACK",
];

describe("IncidentsPage & IncidentDetailPage", () => {
  it("renders all 10 lifecycle statuses with distinct chips and filters cleanly", () => {
    const onSelect = vi.fn();
    render(
      <IncidentsPage
        loading={false}
        error={null}
        useFixtures={true}
        dataSource="FIXTURE"
        incidents={incidentsFixture as Incident[]}
        refreshSeconds={5}
        paused={false}
        lastUpdatedAt="00:10:00Z"
        onTogglePause={vi.fn()}
        onManualRefresh={vi.fn()}
        onSelectIncident={onSelect}
      />
    );

    for (const status of ALL_10_STATUSES) {
      expect(screen.getByTestId(`status-chip-${status}`)).toHaveTextContent(status);
    }

    // Filter to ROLLED_BACK -> only 1 row remains.
    fireEvent.change(screen.getByTestId("incident-status-filter"), {
      target: { value: "ROLLED_BACK" },
    });
    expect(screen.getByTestId("status-chip-ROLLED_BACK")).toBeInTheDocument();
    expect(screen.queryByTestId("status-chip-DETECTED")).not.toBeInTheDocument();

    // Filter to REVIEW_REQUIRED (not in fixture) -> empty state renders.
    fireEvent.change(screen.getByTestId("incident-status-filter"), {
      target: { value: "REVIEW_REQUIRED" },
    });
    expect(screen.getByTestId("incidents-empty")).toHaveTextContent(
      "No incidents match"
    );
  });

  it("renders IncidentDetailPage with lifecycle stepper, null-evidence 'unknown' values, expand toggle, and transitions", () => {
    const nullEvidenceIncident = (incidentsFixture as Incident[]).find(
      (inc) => inc.state === "AWAITING_APPROVAL"
    )!;
    const timelines = incidentTimelinesFixture as Record<
      string,
      IncidentTimelineEntry[]
    >;

    render(
      <IncidentDetailPage
        incident={nullEvidenceIncident}
        timeline={timelines[nullEvidenceIncident.incident_id] ?? []}
        loadingTimeline={false}
        error={null}
        useFixtures={true}
        dataSource="FIXTURE"
        onBack={vi.fn()}
      />
    );

    expect(screen.getByTestId("lifecycle-stepper")).toHaveTextContent(
      "AWAITING_APPROVAL"
    );
    expect(screen.getByTestId("evidence-section")).toHaveTextContent("unknown");
    expect(screen.getByTestId("transitions-section")).toHaveTextContent(
      "replay-engine"
    );

    // Long summary has an Expand button that toggles to Collapse.
    const expandBtn = screen.getByRole("button", { name: "Expand" });
    fireEvent.click(expandBtn);
    expect(screen.getByRole("button", { name: "Collapse" })).toBeInTheDocument();
  });
});
