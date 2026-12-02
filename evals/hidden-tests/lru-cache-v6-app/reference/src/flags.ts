import { LRUCache } from "lru-cache";

/**
 * Feature flags fetched from a remote service. After the TTL the old value is served once more
 * (so a page never waits on the flag service) while the caller refreshes it.
 */
export function createFlagCache(ttlMs = 60_000) {
  const cache = new LRUCache<string, boolean>({ max: 100, ttl: ttlMs, allowStale: true });
  return {
    set(flag: string, enabled: boolean): void {
      cache.set(flag, enabled);
    },
    get(flag: string): boolean | undefined {
      return cache.get(flag);
    },
  };
}
