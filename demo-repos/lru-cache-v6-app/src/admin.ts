import type LRU from "lru-cache";

type AnyCache = LRU<string, unknown>;

/** Operator actions from the admin console. */
export function flushAll(caches: AnyCache[]): void {
  for (const cache of caches) {
    cache.reset();
  }
}

export function evict(cache: AnyCache, key: string): void {
  cache.del(key);
}

/** Nightly job: drop expired entries so memory is returned. */
export function maintenance(caches: AnyCache[]): void {
  for (const cache of caches) {
    cache.prune();
  }
}
