import type { LRUCache } from "lru-cache";

type AnyCache = LRUCache<string, {}>;

/** Operator actions from the admin console. */
export function flushAll(caches: AnyCache[]): void {
  for (const cache of caches) {
    cache.clear();
  }
}

export function evict(cache: AnyCache, key: string): void {
  cache.delete(key);
}

/** Nightly job: drop expired entries so memory is returned. */
export function maintenance(caches: AnyCache[]): void {
  for (const cache of caches) {
    cache.purgeStale();
  }
}
