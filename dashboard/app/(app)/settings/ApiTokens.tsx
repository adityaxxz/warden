"use client";

import { useEffect, useState } from "react";

import { Card, buttonPrimary, buttonSecondary } from "@/components/ui";
import { apiFetch } from "@/lib/client";
import { PUBLIC_API_URL } from "@/lib/config";
import { when } from "@/lib/format";

type Token = { id: number; name: string; prefix: string; created_at: string; last_used_at: string | null };

export const MCP_URL = `${PUBLIC_API_URL}/mcp/`;

export function ApiTokens() {
  const [tokens, setTokens] = useState<Token[] | null>(null);
  const [name, setName] = useState("");
  const [fresh, setFresh] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    const res = await apiFetch<{ tokens: Token[] }>("/me/tokens");
    if (res.ok && res.data) setTokens(res.data.tokens);
    else setError(res.detail);
  }

  useEffect(() => {
    let live = true;
    void apiFetch<{ tokens: Token[] }>("/me/tokens").then((res) => {
      if (!live) return;
      if (res.ok && res.data) setTokens(res.data.tokens);
      else setError(res.detail);
    });
    return () => {
      live = false;
    };
  }, []);

  async function create() {
    setBusy(true);
    setError(null);
    const res = await apiFetch<Token & { token: string }>("/me/tokens", { method: "POST", body: { name: name.trim() } });
    setBusy(false);
    if (!res.ok || !res.data) {
      setError(res.detail);
      return;
    }
    setFresh(res.data.token);
    setName("");
    await load();
  }

  async function revoke(id: number) {
    setBusy(true);
    setError(null);
    const res = await apiFetch<null>(`/me/tokens/${id}`, { method: "DELETE" });
    setBusy(false);
    if (!res.ok) setError(res.detail);
    await load();
  }

  return (
    <Card>
      <h2 className="text-lg font-semibold">API tokens for MCP clients</h2>
      <p className="mt-2 text-sm text-muted">
        Connect Claude, Cursor or any MCP client to see your jobs, check progress, and approve or reject
        from the chat. A token sees exactly what you see here, and approving still needs write access
        to the repository. Server URL: <span className="font-mono text-ink">{MCP_URL}</span>
      </p>

      {fresh ? (
        <div role="status" className="mt-4 rounded-md border border-line bg-ground p-3 text-sm">
          <p className="font-semibold">Copy your token now: it is shown only once.</p>
          <p className="mt-2 break-all font-mono" data-testid="new-token">{fresh}</p>
          <div className="mt-3 flex gap-3">
            <button type="button" className={buttonSecondary} onClick={() => void navigator.clipboard.writeText(fresh)}>Copy</button>
            <button type="button" className={buttonSecondary} onClick={() => setFresh(null)}>Done</button>
          </div>
        </div>
      ) : null}

      {error ? <p role="alert" className="mt-3 text-sm font-semibold text-red-ink">{error}</p> : null}

      <form
        className="mt-4 flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          void create();
        }}
      >
        <label className="text-sm">
          <span className="block text-muted">Token name</span>
          <input
            className="mt-1 w-56 rounded-md border border-line bg-card px-3 py-2"
            value={name}
            maxLength={60}
            placeholder="Claude on my laptop"
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <button type="submit" className={buttonPrimary} disabled={busy || !name.trim()}>Create token</button>
      </form>

      {tokens && tokens.length > 0 ? (
        <ul className="mt-4 divide-y divide-line text-sm">
          {tokens.map((t) => (
            <li key={t.id} className="flex flex-wrap items-center justify-between gap-3 py-2">
              <span>
                <strong>{t.name}</strong> <span className="font-mono text-muted">{t.prefix}…</span>
                <span className="ml-2 text-muted">
                  created {when(t.created_at)}, {t.last_used_at ? `last used ${when(t.last_used_at)}` : "never used"}
                </span>
              </span>
              <button type="button" className={buttonSecondary} disabled={busy} onClick={() => void revoke(t.id)}>Revoke</button>
            </li>
          ))}
        </ul>
      ) : tokens ? (
        <p className="mt-4 text-sm text-muted">No tokens yet.</p>
      ) : null}
    </Card>
  );
}
