import type { LRUCache } from "lru-cache";

export interface CacheStats {
  entries: number;
  capacity: number;
}

/** Numbers for the /metrics page. */
export function describeCache<V extends {}>(cache: LRUCache<string, V>): CacheStats {
  return { entries: cache.size, capacity: cache.max };
}
