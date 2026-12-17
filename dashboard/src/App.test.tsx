import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import App from "./App";

describe("AgentOps Sentinel Dashboard Shell", () => {
  it("renders the FIXTURE data source badge and fixture banner on Overview", async () => {
    render(<App />);

    const badges = await screen.findAllByTestId("data-source-badge");
    expect(badges[0]).toHaveTextContent("FIXTURE");

    const banner = await screen.findByTestId("fixture-banner");
    expect(banner).toHaveTextContent("Fixture data, not live");

    const summary = await screen.findByTestId("panel-latency-summary");
    expect(summary).toHaveTextContent("4 events shown");
  });

  it("navigates to Config and shows active config version and JSON", async () => {
    render(<App />);
    await screen.findByTestId("fixture-banner");

    fireEvent.click(screen.getByRole("button", { name: "Config" }));

    await waitFor(() => {
      expect(screen.getByTestId("config-version-badge")).toHaveTextContent(
        "Version 1"
      );
    });
    expect(screen.getByTestId("active-config-json")).toHaveTextContent(
      '"applied_by": "bootstrap"'
    );
    expect(screen.getByTestId("fixture-banner")).toHaveTextContent(
      "Fixture data, not live"
    );
  });
});
