import { LRUCache } from "lru-cache";

/** Resolved addresses, each kept for the TTL its DNS record carried. */
export function createDnsCache() {
  const cache = new LRUCache<string, string>({ max: 500 });
  return {
    remember(host: string, address: string, ttlSeconds: number): void {
      cache.set(host, address, { ttl: ttlSeconds * 1000 });
    },
    lookup(host: string): string | undefined {
      return cache.get(host);
    },
  };
}
