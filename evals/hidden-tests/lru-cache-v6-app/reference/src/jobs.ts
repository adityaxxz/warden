import { LRUCache } from "lru-cache";

/** Webhook deliveries can arrive twice; remember the job IDs already seen. */
export function createDeduper() {
  const seen = new LRUCache<string, true>({ max: 100_000 });
  return {
    isDuplicate(jobId: string): boolean {
      if (seen.has(jobId)) {
        return true;
      }
      seen.set(jobId, true);
      return false;
    },
  };
}
