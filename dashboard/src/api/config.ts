/**
 * Public frontend runtime configuration.
 *
 * SECURITY RULE: Never store secrets, API keys, or auth credentials in VITE_*
 * variables. Vite statically replaces import.meta.env.VITE_* into the public
 * JavaScript bundle served to every browser. Privileged calls must be routed
 * through a server-side proxy that injects credentials from server env vars.
 */

export interface DashboardEnvConfig {
  apiBaseUrl: string;
  useFixtures: boolean;
}

export function getDashboardEnvConfig(): DashboardEnvConfig {
  const rawBaseUrl = import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000";
  const rawFixtures = import.meta.env.VITE_USE_FIXTURES;
  const useFixtures =
    rawFixtures === undefined ? true : String(rawFixtures).toLowerCase() !== "false";

  return {
    apiBaseUrl: String(rawBaseUrl).replace(/\/+$/, ""),
    useFixtures,
  };
}
