import { LRUCache } from "lru-cache";

export interface CachedResponse {
  status: number;
  body: string;
}

/** HTTP response cache with a byte budget: the least recently used bodies are evicted first. */
export function createResponseCache(maxBytes = 1_000_000) {
  const cache = new LRUCache<string, CachedResponse>({
    maxSize: maxBytes,
    sizeCalculation: (response) => Math.max(1, response.body.length),
  });
  return {
    cache,
    put(url: string, response: CachedResponse): void {
      cache.set(url, response);
    },
    get(url: string): CachedResponse | undefined {
      return cache.get(url);
    },
    purge(): void {
      cache.clear();
    },
  };
}
