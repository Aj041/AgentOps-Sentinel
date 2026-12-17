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
  refreshSeconds: number;
  defaultWindowMinutes: number;
}

export function getDashboardEnvConfig(): DashboardEnvConfig {
  const rawBaseUrl = import.meta.env.VITE_API_BASE_URL ?? "";
  const rawFixtures = import.meta.env.VITE_USE_FIXTURES;
  const useFixtures =
    rawFixtures === undefined ? true : String(rawFixtures).toLowerCase() !== "false";

  const parsedRefresh = Number(import.meta.env.VITE_REFRESH_SECONDS ?? "5");
  const refreshSeconds =
    Number.isFinite(parsedRefresh) && parsedRefresh >= 1 ? parsedRefresh : 5;

  const parsedWindow = Number(import.meta.env.VITE_DEFAULT_WINDOW_MINUTES ?? "15");
  const defaultWindowMinutes =
    Number.isFinite(parsedWindow) && parsedWindow >= 1 ? parsedWindow : 15;

  return {
    apiBaseUrl: String(rawBaseUrl).replace(/\/+$/, ""),
    useFixtures,
    refreshSeconds,
    defaultWindowMinutes,
  };
}
