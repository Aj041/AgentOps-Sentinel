import { FixtureBanner } from "../components/FixtureBanner";

export interface PlaceholderPageProps {
  title: string;
  description: string;
  useFixtures: boolean;
  loading: boolean;
  error: string | null;
  itemCount?: number;
}

/** Read-only placeholder screen for sections scheduled in Phases 2B-5B. */
export function PlaceholderPage({
  title,
  description,
  useFixtures,
  loading,
  error,
  itemCount,
}: PlaceholderPageProps) {
  if (loading) {
    return <p className="text-sm text-slate-600">Loading {title.toLowerCase()}...</p>;
  }
  if (error) {
    return (
      <div role="alert" className="rounded-md border border-red-300 bg-red-50 p-4 text-sm text-red-900">
        Failed to load {title.toLowerCase()}: {error}
      </div>
    );
  }

  return (
    <section aria-labelledby="placeholder-heading">
      <FixtureBanner visible={useFixtures} />
      <h2 id="placeholder-heading" className="text-xl font-semibold text-slate-900">
        {title}
      </h2>
      <div className="mt-4 rounded-lg border border-dashed border-slate-300 bg-white p-6">
        <p className="text-sm text-slate-700">{description}</p>
        {itemCount !== undefined && (
          <p className="mt-2 text-xs text-slate-600">
            Loaded records: {itemCount}
          </p>
        )}
      </div>
    </section>
  );
}
