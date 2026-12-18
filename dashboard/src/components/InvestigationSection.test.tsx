import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import activeConfigFixture from "../fixtures/activeConfig.json";
import investigationsFixture from "../fixtures/investigations.json";
import type { ActiveConfig, InvestigationReport } from "../api/types";
import { InvestigationSection } from "./InvestigationSection";

const reports = investigationsFixture as Record<string, InvestigationReport>;

describe("InvestigationSection", () => {
  it("renders proposal with evidence, MOCK badge, 3-call counter, diff, and no Apply button", () => {
    const report = reports["55555555-5555-4555-8555-555555555503"];
    render(
      <InvestigationSection
        report={report}
        activeConfig={activeConfigFixture as ActiveConfig}
      />
    );

    expect(screen.getByTestId("investigator-provider-badge")).toHaveTextContent(
      "LLM: MOCK"
    );
    expect(screen.getByTestId("llm-calls-counter")).toHaveTextContent("of 3");
    expect(screen.getByTestId("validation-outcome")).toHaveTextContent(
      "not available yet"
    );
    expect(screen.getByTestId("proposal-not-applied-note")).toHaveTextContent(
      "Proposed, not applied. Nothing changes until replay passes and a human approves."
    );
    expect(screen.getByTestId("config-diff-table")).toHaveTextContent(
      "retry.max_attempts"
    );
    // Unchanged keys are collapsed by default and can be toggled open.
    fireEvent.click(screen.getByRole("button", { name: "Show unchanged keys" }));
    expect(
      screen.getByRole("button", { name: "Hide unchanged keys" })
    ).toBeInTheDocument();

    // Must never show an Apply button at Phase 3.
    expect(screen.queryByRole("button", { name: /apply/i })).not.toBeInTheDocument();
  });

  it("handles missing optional fields, unknown root cause, and null tokens gracefully", () => {
    const report = reports["55555555-5555-4555-8555-555555555506"];
    render(
      <InvestigationSection
        report={report}
        activeConfig={activeConfigFixture as ActiveConfig}
      />
    );

    expect(screen.getByTestId("proposal-root-cause")).toHaveTextContent("unknown");
    expect(screen.getByTestId("llm-tokens-counter")).toHaveTextContent("unknown");
  });
});
