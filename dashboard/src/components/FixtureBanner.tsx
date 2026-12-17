export interface FixtureBannerProps {
  visible: boolean;
}

/** Visible banner shown on every fixture-backed screen so sample data is unmistakable. */
export function FixtureBanner({ visible }: FixtureBannerProps) {
  if (!visible) {
    return null;
  }
  return (
    <div
      role="status"
      data-testid="fixture-banner"
      className="mb-6 rounded-md border border-amber-400 bg-amber-50 px-4 py-2.5 text-sm font-medium text-amber-950"
    >
      Fixture data, not live
    </div>
  );
}
