import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import auditsFixture from "../fixtures/audits.json";
import incidentsFixture from "../fixtures/incidents.json";
import verificationsFixture from "../fixtures/verifications.json";
import type { AuditEntry, Incident, VerificationReport } from "../api/types";
import { VerificationAuditSection } from "./VerificationAuditSection";

const allIncidents = incidentsFixture as Incident[];
const verifications = verificationsFixture as Record<string, VerificationReport>;
const audits = auditsFixture as AuditEntry[];

const resolvedIncident = allIncidents.find((i) => i.state === "RESOLVED")!;
const rolledBackIncident = allIncidents.find((i) => i.state === "ROLLED_BACK")!;
const verifyingIncident = allIncidents.find((i) => i.state === "VERIFYING")!;

describe("VerificationAuditSection", () => {
  it("renders PASS verification on RESOLVED incident with immutable-history note and no manual rollback button", () => {
    render(
      <VerificationAuditSection
        incident={resolvedIncident}
        verificationReport={verifications["pass_resolved"]}
        auditEntries={audits}
      />
    );
    expect(screen.getByTestId("verification-verdict-badge")).toHaveTextContent("PASS");
    expect(screen.getByTestId("terminal-state-banner")).toHaveTextContent("RESOLVED");
    expect(screen.getByTestId("immutable-history-note")).toHaveTextContent("immutable");
    expect(screen.queryByTestId("manual-rollback-btn")).not.toBeInTheDocument();
  });

  it("renders FAIL + Rollback Details showing failed version, restored content, and new version", () => {
    render(
      <VerificationAuditSection
        incident={rolledBackIncident}
        verificationReport={verifications["fail_rolled_back"]}
        auditEntries={audits}
      />
    );
    expect(screen.getByTestId("verification-verdict-badge")).toHaveTextContent("FAIL");
    expect(screen.getByTestId("rollback-failed-ver")).toHaveTextContent("v2");
    expect(screen.getByTestId("rollback-new-ver")).toHaveTextContent("v3");
    expect(screen.getByTestId("rollback-restored-json")).toHaveTextContent('"enabled": false');
    expect(screen.queryByTestId("manual-rollback-btn")).not.toBeInTheDocument();
  });

  it("renders INCONCLUSIVE without ever showing 'success'", () => {
    render(
      <VerificationAuditSection
        incident={rolledBackIncident}
        verificationReport={verifications["inconclusive"]}
        auditEntries={audits}
      />
    );
    expect(screen.getByTestId("verification-verdict-badge")).toHaveTextContent(
      "INCONCLUSIVE"
    );
    expect(screen.getByTestId("inconclusive-warning")).toHaveTextContent("inconclusive");
    expect(screen.getByTestId("verification-card").textContent?.toLowerCase()).not.toContain(
      "success"
    );
  });

  it("renders workload_shift_suspected flag and rollback details", () => {
    render(
      <VerificationAuditSection
        incident={rolledBackIncident}
        verificationReport={verifications["workload_shift_rollback"]}
        auditEntries={audits}
      />
    );
    expect(screen.getByTestId("workload-shift-flag")).toHaveTextContent(
      "Workload shift suspected"
    );
    expect(screen.getByTestId("rollback-details-card")).toHaveTextContent(
      "workload_shift_cache_hit_collapse"
    );
  });

  it("renders VERIFYING progress, manual rollback confirmation dialog, and audit kind filter", async () => {
    const mockRollback = vi.fn().mockResolvedValue({
      status: 202,
      body: { status: "rollback_requested" },
    });
    render(
      <VerificationAuditSection
        incident={verifyingIncident}
        verificationReport={verifications["verifying_in_progress"]}
        auditEntries={audits}
        onManualRollback={mockRollback}
      />
    );

    expect(screen.getByTestId("verification-sample-progress")).toHaveTextContent(
      "22 / 50"
    );
    expect(screen.getByTestId("verification-sample-progress")).toHaveTextContent("75s");

    fireEvent.click(screen.getByTestId("manual-rollback-btn"));
    expect(screen.getByTestId("manual-rollback-dialog")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("confirm-manual-rollback-btn"));
    await waitFor(() => {
      expect(mockRollback).toHaveBeenCalledTimes(1);
    });

    // Audit kind filter narrows rows cleanly.
    fireEvent.change(screen.getByTestId("audit-kind-filter"), {
      target: { value: "rollback" },
    });
    expect(screen.getByTestId("audit-history-section")).toHaveTextContent(
      "Automatic rollback created v3"
    );
    expect(screen.getByTestId("audit-history-section")).not.toHaveTextContent(
      "p95 latency exceeded"
    );
  });
});
