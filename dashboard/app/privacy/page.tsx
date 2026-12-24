import Link from "next/link";

import { ThemeToggle } from "@/components/ThemeToggle";

export const metadata = { title: "Privacy · Warden" };

export default function Privacy() {
  return (
    <main className="mx-auto max-w-2xl px-4 py-12">
      <span className="flex items-center gap-4">
          <Link href="/" className="text-sm text-accent underline">Back to Warden</Link>
          <ThemeToggle />
        </span>
      <h1 className="mt-4 text-3xl font-semibold">Privacy</h1>
      <div className="mt-6 space-y-4 text-muted">
        <p>Warden is a beta. This page says what it stores and where code goes.</p>
        <h2 className="text-lg font-semibold text-ink">What Warden stores</h2>
        <ul className="list-disc space-y-1 pl-5">
          <li>Your GitHub user ID, login and avatar URL, from the sign-in.</li>
          <li>A hash of each session ID (never the session itself, never a GitHub token).</li>
          <li>The installations and repositories the Warden app can see, and which you enabled.</li>
          <li>For each job: the files it changed, its audit log (tool calls, policy decisions, results) and approvals.</li>
        </ul>
        <h2 className="text-lg font-semibold text-ink">Where code goes</h2>
        <p>
          Only public repositories can be enabled. To fix a job, parts of the repository are sent to
          an AI model provider (Google Gemini), whose terms may allow prompts to be used for training.
          Code runs in an isolated E2B sandbox that receives no secrets.
        </p>
        <h2 className="text-lg font-semibold text-ink">Deleting your data</h2>
        <p>
          Settings has &quot;Delete account&quot;. Uninstalling the Warden app on GitHub removes the
          installation&apos;s repositories and job history.
        </p>
      </div>
    </main>
  );
}
