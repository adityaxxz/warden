import type LRU from "lru-cache";

export interface CacheStats {
  entries: number;
  capacity: number;
}

/** Numbers for the /metrics page. */
export function describeCache(cache: LRU<string, unknown>): CacheStats {
  return { entries: cache.length, capacity: cache.max };
}
