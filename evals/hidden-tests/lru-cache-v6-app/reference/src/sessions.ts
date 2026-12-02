import { LRUCache } from "lru-cache";

export interface Session {
  user: string;
  createdAt: number;
}

/** Login sessions keyed by token; they expire after `ttlMs` (default 30 minutes). */
export function createSessionStore(ttlMs = 30 * 60 * 1000) {
  const cache = new LRUCache<string, Session>({ max: 10_000, ttl: ttlMs });
  return {
    cache,
    create(token: string, user: string): void {
      cache.set(token, { user, createdAt: Date.now() });
    },
    get(token: string): Session | undefined {
      return cache.get(token);
    },
    logout(token: string): void {
      cache.delete(token);
    },
    activeCount(): number {
      return cache.size;
    },
    tokensFor(user: string): string[] {
      return [...cache.keys()].filter((token) => cache.peek(token)?.user === user);
    },
  };
}

export type SessionStore = ReturnType<typeof createSessionStore>;
