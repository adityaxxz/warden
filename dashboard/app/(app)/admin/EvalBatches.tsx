"use client";

import { useState } from "react";

import { Card, buttonPrimary, buttonSecondary } from "@/components/ui";
import { apiFetch } from "@/lib/client";
import { when } from "@/lib/format";
import type { EvalBatch, RetryEstimate } from "@/lib/types";

// Rule 2.3.2: nothing spends quota without an estimate and an explicit confirm.
export function EvalBatches({ batches, perDay }: { batches: EvalBatch[]; perDay: number }) {
  const [estimate, setEstimate] = useState<RetryEstimate | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function retry(batch: string, confirm: boolean) {
    setBusy(true);
    setMessage(null);
    const newBatch = estimate?.new_batch ?? `${batch}-retry`.slice(0, 40);
    const res = await apiFetch<RetryEstimate>(`/admin/evals/batches/${batch}/retry`, {
      method: "POST",
      body: { new_batch: newBatch, confirm },
    });
    setBusy(false);
    if (!res.ok || !res.data) {
      setMessage(res.detail);
      setEstimate(null);
      return;
    }
    if (res.data.confirm_needed) setEstimate(res.data);
    else {
      setEstimate(null);
      setMessage(`Queued ${res.data.queued} episodes as batch ${res.data.new_batch}. Merge them in the report with --batch ${batch},${res.data.new_batch}.`);
    }
  }

  return (
    <Card>
      <h2 className="text-lg font-semibold">Eval batches</h2>
      <p className="mt-1 text-sm text-muted">
        Days left assume the eval pool&apos;s {perDay.toLocaleString("en")} requests a day. New batches launch from the CLI
        (<code className="font-mono">warden.evals.cli launch</code>): the scenarios live in the repository, not on the server.
      </p>
      {message ? <p role="status" className="mt-3 text-sm font-semibold">{message}</p> : null}
      {estimate ? (
        <div role="alertdialog" aria-label="Confirm the retry" className="mt-3 rounded-md border border-amber-ink bg-amber-ground p-3 text-sm">
          <p>
            Run <strong>{estimate.episodes}</strong> errored episodes of <span className="font-mono">{estimate.batch}</span> again as{" "}
            <span className="font-mono">{estimate.new_batch}</span>: about{" "}
            <strong>{estimate.estimated_requests.toLocaleString("en")} Gemini requests</strong> from the eval pool.
          </p>
          <div className="mt-3 flex gap-3">
            <button type="button" className={buttonPrimary} disabled={busy} onClick={() => void retry(estimate.batch, true)}>Confirm and queue</button>
            <button type="button" className={buttonSecondary} disabled={busy} onClick={() => setEstimate(null)}>Cancel</button>
          </div>
        </div>
      ) : null}
      {batches.length === 0 ? (
        <p className="mt-3 text-sm text-muted">No eval batches yet.</p>
      ) : (
        <div className="mt-3 relative overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-line text-muted">
                <th scope="col" className="py-2 pr-4 font-semibold">Batch</th>
                <th scope="col" className="py-2 pr-4 font-semibold">Progress</th>
                <th scope="col" className="py-2 pr-4 font-semibold">Errors</th>
                <th scope="col" className="py-2 pr-4 font-semibold">Requests/episode</th>
                <th scope="col" className="py-2 pr-4 font-semibold">Left</th>
                <th scope="col" className="py-2 font-semibold"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {batches.map((b) => {
                const finished = b.done + b.error;
                const left = b.queued + b.running;
                return (
                  <tr key={b.batch} className="border-b border-line">
                    <td className="py-2 pr-4">
                      <span className="font-mono">{b.batch}</span>
                      <span className="block text-xs text-muted">started {when(b.started_at)}</span>
                    </td>
                    <td className="py-2 pr-4 font-mono">
                      {finished} / {b.episodes}
                      {b.running ? <span className="ml-2 text-xs text-muted">{b.running} running</span> : null}
                    </td>
                    <td className="py-2 pr-4 font-mono">{b.error}</td>
                    <td className="py-2 pr-4 font-mono">{b.requests_per_episode ?? "n/a"}</td>
                    <td className="py-2 pr-4 font-mono">
                      {left ? `${left} episodes · ~${b.days_left} days` : "done"}
                    </td>
                    <td className="py-2">
                      {b.error > 0 ? (
                        <button type="button" className={buttonSecondary} disabled={busy} onClick={() => void retry(b.batch, false)}>
                          Retry errored
                        </button>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
