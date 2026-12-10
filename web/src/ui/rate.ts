// What the page does when endbotd refuses a request for its rate. No DOM here, so it is tested by itself.

/** How often a refused request is asked again before the refusal is shown. */
export const RATE_RETRIES = 3;
// endbotd counts a session's requests by the second, so the next try waits until that second is over.
const RATE_WAIT_MS = 1_000;
// Requests refused together are asked again a little apart, so they do not arrive as one burst again.
const RATE_SPREAD_MS = 300;

/**
 * endbotd allows a session a number of requests each second and refuses the rest before anything is done with
 * them. A page that opens asks for several things at once, so a refused request is asked again a second later
 * instead of showing "too many attempts" where its answer belongs. Any other answer is returned as it is.
 */
export async function askAgainWhenRateLimited<T extends { code?: string }>(ask: () => Promise<T>): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    const answer = await ask();
    if (answer?.code !== "rate_limited" || attempt >= RATE_RETRIES) return answer;
    await new Promise((resolve) => setTimeout(resolve, RATE_WAIT_MS + Math.random() * RATE_SPREAD_MS));
  }
}
