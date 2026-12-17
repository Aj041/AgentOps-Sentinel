import type { ActiveConfig } from "../api/types";
import { FixtureBanner } from "../components/FixtureBanner";

export interface ConfigPageProps {
  loading: boolean;
  error: string | null;
  useFixtures: boolean;
  activeConfig: ActiveConfig | null;
}

/** Phase 1B Config page: read-only active version metadata and JSON snapshot. */
export function ConfigPage({
  loading,
  error,
  useFixtures,
  activeConfig,
}: ConfigPageProps) {
  if (loading) {
    return <p className="text-sm text-slate-600">Loading active configuration...</p>;
  }
  if (error) {
    return (
      <div role="alert" className="rounded-md border border-red-300 bg-red-50 p-4 text-sm text-red-900">
        Failed to load configuration: {error}
      </div>
    );
  }
  if (!activeConfig) {
    return (
      <section aria-labelledby="config-heading">
        <FixtureBanner visible={useFixtures} />
        <h2 id="config-heading" className="text-xl font-semibold text-slate-900">
          Config
        </h2>
        <p className="mt-4 text-sm text-slate-600">No active configuration found.</p>
      </section>
    );
  }

  return (
    <section aria-labelledby="config-heading">
      <FixtureBanner visible={useFixtures} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="config-heading" className="text-xl font-semibold text-slate-900">
          Active Configuration
        </h2>
        <span
          data-testid="config-version-badge"
          className="rounded-md border border-indigo-200 bg-indigo-50 px-3 py-1 text-sm font-semibold text-indigo-900"
        >
          Version {activeConfig.version}
        </span>
      </div>

      <p className="mt-2 text-sm text-slate-700">
        Applied by: <strong>{activeConfig.applied_by}</strong> | Parent version:{" "}
        <strong>
          {activeConfig.parent_version === null ? "none (bootstrap)" : activeConfig.parent_version}
        </strong>
      </p>

      <pre
        data-testid="active-config-json"
        className="mt-4 overflow-x-auto rounded-lg border border-slate-200 bg-slate-900 p-4 text-xs text-slate-100"
      >
        {JSON.stringify(activeConfig, null, 2)}
      </pre>
    </section>
  );
}
