import { describe, expect, it } from "vitest";
import { latest } from "../src/ui/latest";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe("latest status", () => {
  it("applies an answer when nothing newer came", async () => {
    const order = latest();
    let status = "";
    await order.request(async () => "answer", (value) => ((status = value), true));
    expect(status).toBe("answer");
  });

  it("drops an older answer that arrives after a pushed status", async () => {
    const order = latest();
    let status = "";
    const answer = deferred<string>();
    const asked = order.request(() => answer.promise, (value) => ((status = value), true));
    order.apply(() => (status = "pushed"));
    answer.resolve("old");
    await asked;
    expect(status).toBe("pushed");
  });

  it("drops an earlier request's answer that arrives after a later one's", async () => {
    const order = latest();
    let status = "";
    const first = deferred<string>();
    const second = deferred<string>();
    const one = order.request(() => first.promise, (value) => ((status = value), true));
    const two = order.request(() => second.promise, (value) => ((status = value), true));
    second.resolve("new");
    await two;
    first.resolve("old");
    await one;
    expect(status).toBe("new");
  });

  it("keeps other requests in flight when an answer is refused", async () => {
    const order = latest();
    let status = "";
    const first = deferred<string>();
    const one = order.request(() => first.promise, (value) => ((status = value), true));
    await order.request(async () => "refused", () => false);
    first.resolve("answer");
    await one;
    expect(status).toBe("answer");
  });
});
