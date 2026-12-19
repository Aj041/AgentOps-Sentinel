import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import activeConfigFixture from "../fixtures/activeConfig.json";
import incidentsFixture from "../fixtures/incidents.json";
import investigationsFixture from "../fixtures/investigations.json";
import replaysFixture from "../fixtures/replays.json";
import type {
  ActiveConfig,
  Incident,
  IncidentState,
  InvestigationReport,
  ReplayReport,
} from "../api/types";
import { ApprovalControlsSection } from "./ApprovalControlsSection";

const allIncidents = incidentsFixture as Incident[];
const awaitingIncident = allIncidents.find((i) => i.state === "AWAITING_APPROVAL")!;
const invReport = (investigationsFixture as Record<string, InvestigationReport>)[
  "55555555-5555-4555-8555-555555555506"
];
const repReport = (replaysFixture as Record<string, ReplayReport>)[
  "passed_repeated_cache"
];
const activeCfg = activeConfigFixture as ActiveConfig;

const NON_APPROVABLE_STATES: IncidentState[] = [
  "DETECTED",
  "INVESTIGATING",
  "PROPOSED",
  "REPLAYED",
  "REJECTED",
  "APPLIED",
  "VERIFYING",
  "RESOLVED",
  "ROLLED_BACK",
];

describe("ApprovalControlsSection", () => {
  it.each(NON_APPROVABLE_STATES)(
    "renders zero approval buttons when incident state is %s",
    (state) => {
      const inc: Incident = { ...awaitingIncident, state };
      render(
        <ApprovalControlsSection
          incident={inc}
          investigationReport={invReport}
          replayReport={repReport}
          activeConfig={activeCfg}
          dataSource="MOCK"
        />
      );
      expect(screen.getByTestId("approval-unavailable")).toBeInTheDocument();
      expect(screen.queryByTestId("open-approve-dialog-btn")).not.toBeInTheDocument();
      expect(screen.queryByTestId("reject-btn")).not.toBeInTheDocument();
    }
  );

  it("keeps Approve disabled until checkbox is ticked, then completes two-step Approve -> Apply", async () => {
    const mockApprove = vi.fn().mockResolvedValue({
      status: 200,
      body: { status: "approved_pending_apply" },
    });
    const mockApply = vi.fn().mockResolvedValue({
      status: 201,
      body: { applied_version: 2 },
    });

    render(
      <ApprovalControlsSection
        incident={awaitingIncident}
        investigationReport={invReport}
        replayReport={repReport}
        activeConfig={activeCfg}
        dataSource="MOCK"
        onSubmitApproval={mockApprove}
        onApplyApproved={mockApply}
      />
    );

    const approveBtn = screen.getByTestId("open-approve-dialog-btn");
    expect(approveBtn).toBeDisabled();

    fireEvent.click(screen.getByTestId("review-checkbox"));
    expect(approveBtn).toBeEnabled();

    fireEvent.click(approveBtn);
    const confirmSubmit = screen.getByTestId("confirm-approve-submit-btn");
    expect(confirmSubmit).toBeDisabled();

    fireEvent.change(screen.getByTestId("confirm-type-input"), {
      target: { value: awaitingIncident.category },
    });
    expect(confirmSubmit).toBeEnabled();

    fireEvent.click(confirmSubmit);
    await waitFor(() => {
      expect(screen.getByTestId("apply-step-panel")).toBeInTheDocument();
    });
    expect(mockApprove).toHaveBeenCalledTimes(1);

    // Step 2: explicit Apply
    fireEvent.click(screen.getByTestId("open-apply-confirm-btn"));
    fireEvent.click(screen.getByTestId("confirm-apply-submit-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("apply-success-banner")).toHaveTextContent("v2");
    });
    expect(mockApply).toHaveBeenCalledTimes(1);
  });

  it("shows clear stale-reload message on HTTP 409", async () => {
    const staleApprove = vi.fn().mockResolvedValue({
      status: 409,
      body: { detail: "stale_version" },
    });

    render(
      <ApprovalControlsSection
        incident={awaitingIncident}
        investigationReport={invReport}
        replayReport={repReport}
        activeConfig={activeCfg}
        dataSource="MOCK"
        onSubmitApproval={staleApprove}
      />
    );

    fireEvent.click(screen.getByTestId("review-checkbox"));
    fireEvent.click(screen.getByTestId("open-approve-dialog-btn"));
    fireEvent.change(screen.getByTestId("confirm-type-input"), {
      target: { value: awaitingIncident.category },
    });
    fireEvent.click(screen.getByTestId("confirm-approve-submit-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("approval-error")).toHaveTextContent(
        "This changed since you opened it; reload and review again"
      );
    });
  });

  it("prevents double submit on rapid double-click", async () => {
    const deferred: { resolve?: (v: { status: number; body: Record<string, unknown> }) => void } = {};
    const slowApprove = vi.fn().mockImplementation(
      () =>
        new Promise((resolve) => {
          deferred.resolve = resolve;
        })
    );

    render(
      <ApprovalControlsSection
        incident={awaitingIncident}
        investigationReport={invReport}
        replayReport={repReport}
        activeConfig={activeCfg}
        dataSource="MOCK"
        onSubmitApproval={slowApprove}
      />
    );

    fireEvent.click(screen.getByTestId("review-checkbox"));
    fireEvent.click(screen.getByTestId("open-approve-dialog-btn"));
    fireEvent.change(screen.getByTestId("confirm-type-input"), {
      target: { value: awaitingIncident.category },
    });

    const submitBtn = screen.getByTestId("confirm-approve-submit-btn");
    fireEvent.click(submitBtn);
    fireEvent.click(submitBtn);
    expect(slowApprove).toHaveBeenCalledTimes(1);

    deferred.resolve?.({ status: 200, body: { status: "approved_pending_apply" } });
    await waitFor(() => {
      expect(screen.getByTestId("apply-step-panel")).toBeInTheDocument();
    });
  });
});
