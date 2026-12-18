/** Keeps the newest status: an answer to a request is dropped when a status was applied after it was sent. */
export function latest() {
  let applied = 0;
  return {
    /** Apply a status that is current now, such as a pushed event. */
    apply(use: () => void): void {
      applied += 1;
      use();
    },
    /**
     * Ask for a status and offer the answer to `use` only if nothing newer was applied meanwhile. `use` returns
     * whether it applied the answer; a refused answer leaves other requests in flight alone.
     */
    async request<T>(ask: () => Promise<T>, use: (value: T) => boolean): Promise<void> {
      const seen = applied;
      const value = await ask();
      if (applied !== seen) return;
      if (use(value)) applied += 1;
    },
  };
}
