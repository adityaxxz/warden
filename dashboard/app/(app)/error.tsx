"use client";

import { buttonPrimary } from "@/components/ui";

// Route-level error boundary: most often Warden's API is unreachable (deploy in progress).
export default function AppError({ reset }: { error: Error; reset: () => void }) {
  return (
    <div role="alert" className="rounded-lg border border-line bg-card p-6">
      <h1 className="text-xl font-semibold">Warden&apos;s API did not answer</h1>
      <p className="mt-2 text-muted">It may be restarting after a deploy. Your jobs keep running and nothing is lost.</p>
      <button type="button" className={`${buttonPrimary} mt-4`} onClick={reset}>Try again</button>
    </div>
  );
}
