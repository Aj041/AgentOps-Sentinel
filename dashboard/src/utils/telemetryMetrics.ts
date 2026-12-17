/**
 * Dashboard-computed telemetry aggregations for Overview Recharts panels.
 *
 * All numbers computed here are explicitly labelled "Dashboard-computed" so
 * they are never confused with backend-official detector or verification metrics.
 */

import type { TelemetryEvent } from "../api/types";

export const MIN_CHART_SAMPLES = 3;

export interface TimeBucketPoint {
  bucket: string;
  request_count: number;
  p50_ms: number;
  p95_ms: number;
  error_share_pct: number;
  rate_limit_share_pct: number;
  tokens_per_task: number | null;
  cache_hit_rate_pct: number;
  iterations_per_task: number;
  config_version: number;
}

export interface ConfigVersionMarker {
  bucket: string;
  version: number;
}

export interface DashboardTelemetrySummary {
  sampleCount: number;
  hasEnoughData: boolean;
  buckets: TimeBucketPoint[];
  configMarkers: ConfigVersionMarker[];
  overallP50Ms: number | null;
  overallP95Ms: number | null;
  overallErrorSharePct: number | null;
  overallRateLimitSharePct: number | null;
  overallTokensPerTask: number | null;
  overallCacheHitRatePct: number | null;
  overallIterationsPerTask: number | null;
}

function nearestRankPercentile(values: number[], fraction: number): number {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.max(0, Math.ceil(fraction * sorted.length) - 1);
  return Math.round(sorted[idx] * 100) / 100;
}

function minuteBucketLabel(isoTimestamp: string): string {
  // Format "HH:MM" from ISO UTC timestamp (e.g. 2026-12-15T12:03:10Z -> 12:03).
  return isoTimestamp.length >= 16 ? isoTimestamp.slice(11, 16) : isoTimestamp;
}

export function aggregateTelemetryForDashboard(
  events: TelemetryEvent[]
): DashboardTelemetrySummary {
  const sampleCount = events.length;
  if (sampleCount === 0) {
    return {
      sampleCount: 0,
      hasEnoughData: false,
      buckets: [],
      configMarkers: [],
      overallP50Ms: null,
      overallP95Ms: null,
      overallErrorSharePct: null,
      overallRateLimitSharePct: null,
      overallTokensPerTask: null,
      overallCacheHitRatePct: null,
      overallIterationsPerTask: null,
    };
  }

  const ordered = [...events].sort((a, b) => a.timestamp.localeCompare(b.timestamp));
  const grouped = new Map<string, TelemetryEvent[]>();
  for (const ev of ordered) {
    const key = minuteBucketLabel(ev.timestamp);
    const list = grouped.get(key) ?? [];
    list.push(ev);
    grouped.set(key, list);
  }

  const buckets: TimeBucketPoint[] = [];
  const configMarkers: ConfigVersionMarker[] = [];
  let prevVersion: number | null = null;

  for (const [bucket, group] of grouped.entries()) {
    const latencies = group.map((e) => e.latency_ms);
    const errors = group.filter((e) => e.status === "error").length;
    const rateLimits = group.filter(
      (e) => e.status === "error" && e.error_category === "rate_limit"
    ).length;
    const cacheHits = group.filter((e) => e.cache_hit).length;
    const avgIterations =
      Math.round(
        (group.reduce((acc, e) => acc + e.iterations, 0) / group.length) * 100
      ) / 100;

    const allTokensKnown = group.every(
      (e) => e.tokens_in !== null && e.tokens_out !== null
    );
    const tokensPerTask = allTokensKnown
      ? Math.round(
          (group.reduce(
            (acc, e) => acc + (e.tokens_in ?? 0) + (e.tokens_out ?? 0),
            0
          ) /
            group.length) *
            100
        ) / 100
      : null;

    const activeVersion = group[group.length - 1].config_version;
    if (prevVersion === null || activeVersion !== prevVersion) {
      configMarkers.push({ bucket, version: activeVersion });
      prevVersion = activeVersion;
    }

    buckets.push({
      bucket,
      request_count: group.length,
      p50_ms: nearestRankPercentile(latencies, 0.5),
      p95_ms: nearestRankPercentile(latencies, 0.95),
      error_share_pct: Math.round((errors / group.length) * 1000) / 10,
      rate_limit_share_pct: Math.round((rateLimits / group.length) * 1000) / 10,
      tokens_per_task: tokensPerTask,
      cache_hit_rate_pct: Math.round((cacheHits / group.length) * 1000) / 10,
      iterations_per_task: avgIterations,
      config_version: activeVersion,
    });
  }

  const allLatencies = ordered.map((e) => e.latency_ms);
  const allErrors = ordered.filter((e) => e.status === "error").length;
  const allRateLimits = ordered.filter(
    (e) => e.status === "error" && e.error_category === "rate_limit"
  ).length;
  const allCacheHits = ordered.filter((e) => e.cache_hit).length;
  const allTokensKnown = ordered.every(
    (e) => e.tokens_in !== null && e.tokens_out !== null
  );

  return {
    sampleCount,
    hasEnoughData: sampleCount >= MIN_CHART_SAMPLES,
    buckets,
    configMarkers,
    overallP50Ms: nearestRankPercentile(allLatencies, 0.5),
    overallP95Ms: nearestRankPercentile(allLatencies, 0.95),
    overallErrorSharePct: Math.round((allErrors / sampleCount) * 1000) / 10,
    overallRateLimitSharePct: Math.round((allRateLimits / sampleCount) * 1000) / 10,
    overallTokensPerTask: allTokensKnown
      ? Math.round(
          (ordered.reduce(
            (acc, e) => acc + (e.tokens_in ?? 0) + (e.tokens_out ?? 0),
            0
          ) /
            sampleCount) *
            100
        ) / 100
      : null,
    overallCacheHitRatePct: Math.round((allCacheHits / sampleCount) * 1000) / 10,
    overallIterationsPerTask:
      Math.round(
        (ordered.reduce((acc, e) => acc + e.iterations, 0) / sampleCount) * 100
      ) / 100,
  };
}
