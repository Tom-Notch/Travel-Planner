import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  type EventSourceLike,
  type LiveStatus,
  type LiveUpdateEnvironment,
  parseRevision,
  startLiveUpdates,
} from "./live-updates";
import type { PlanRevision } from "./types";

const OPTIONS = {
  eventsUrl: "/api/events",
  visiblePollMs: 1000,
  hiddenPollMs: 5000,
  reopenStreamMs: 2000,
};

/** Minimal EventSource double the test drives by hand. */
class FakeStream implements EventSourceLike {
  readyState = 0;
  closed = false;
  private listeners = new Map<string, ((event: Event) => void)[]>();

  addEventListener(type: string, listener: (event: Event) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  emit(type: string, data?: unknown): void {
    const event = new MessageEvent(type, { data });
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }

  open(): void {
    this.readyState = 1;
    this.emit("open");
  }

  revision(value: PlanRevision): void {
    this.emit("revision", JSON.stringify(value));
  }
}

function rev(revision: string, snapshot: string | null = "trip"): PlanRevision {
  return { revision, snapshot };
}

interface Harness {
  env: LiveUpdateEnvironment;
  streams: FakeStream[];
  statuses: LiveStatus[];
  applied: { value: string | null };
  apply: ReturnType<typeof vi.fn>;
  fetchRevision: ReturnType<typeof vi.fn>;
}

function harness(
  options: { withStream?: boolean; initial?: string | null } = {},
): Harness {
  const streams: FakeStream[] = [];
  const statuses: LiveStatus[] = [];
  const applied = { value: options.initial ?? "r1" };
  const apply = vi.fn(async (target: PlanRevision) => {
    applied.value = target.revision;
  });
  const fetchRevision = vi.fn(async () => rev(applied.value ?? "r1"));
  const env: LiveUpdateEnvironment = {
    openStream:
      options.withStream === false
        ? undefined
        : () => {
            const stream = new FakeStream();
            streams.push(stream);
            return stream;
          },
    fetchRevision,
    appliedRevision: () => applied.value,
    apply,
    onStatus: (status) => statuses.push(status),
  };
  return { env, streams, statuses, applied, apply, fetchRevision };
}

/** Let pending promise callbacks run without advancing timers. */
async function settle(): Promise<void> {
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
}

describe("startLiveUpdates", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("applies a newer streamed revision and ignores the one already shown", async () => {
    const h = harness();
    const stop = startLiveUpdates(h.env, OPTIONS);
    const stream = h.streams[0];
    stream.open();
    stream.revision(rev("r1"));
    await settle();
    expect(h.apply).not.toHaveBeenCalled();

    stream.revision(rev("r2"));
    await settle();
    expect(h.apply).toHaveBeenCalledTimes(1);
    expect(h.applied.value).toBe("r2");
    expect(h.statuses).toEqual(["connecting", "live"]);
    stop();
  });

  it("coalesces revisions that arrive during a fetch into one follow-up fetch", async () => {
    const h = harness();
    let release: () => void = () => undefined;
    h.apply.mockImplementationOnce(
      (target: PlanRevision) =>
        new Promise<void>((resolve) => {
          release = () => {
            h.applied.value = target.revision;
            resolve();
          };
        }),
    );
    const stop = startLiveUpdates(h.env, OPTIONS);
    const stream = h.streams[0];
    stream.open();
    stream.revision(rev("r2"));
    stream.revision(rev("r3"));
    stream.revision(rev("r4"));
    await settle();
    expect(h.apply).toHaveBeenCalledTimes(1);

    release();
    await settle();
    expect(h.apply).toHaveBeenCalledTimes(2);
    expect(h.apply.mock.calls[1][0]).toEqual(rev("r4"));
    expect(h.applied.value).toBe("r4");
    stop();
  });

  it("keeps the data on a failed fetch and retries through a poll", async () => {
    const h = harness();
    h.apply.mockRejectedValueOnce(new Error("503"));
    h.fetchRevision.mockResolvedValue(rev("r2"));
    const stop = startLiveUpdates(h.env, OPTIONS);
    const stream = h.streams[0];
    stream.open();
    stream.revision(rev("r2"));
    await settle();
    expect(h.applied.value).toBe("r1");

    await vi.advanceTimersByTimeAsync(OPTIONS.visiblePollMs);
    expect(h.fetchRevision).toHaveBeenCalledTimes(1);
    expect(h.applied.value).toBe("r2");
    expect(h.statuses).toEqual(["connecting", "live"]);
    stop();
  });

  it("polls while the stream is down and stops once it reopens", async () => {
    const h = harness();
    h.fetchRevision.mockResolvedValue(rev("r2"));
    const stop = startLiveUpdates(h.env, OPTIONS);
    const stream = h.streams[0];
    stream.open();
    stream.emit("error");
    expect(h.statuses.at(-1)).toBe("connecting");

    await vi.advanceTimersByTimeAsync(OPTIONS.visiblePollMs);
    expect(h.fetchRevision).toHaveBeenCalledTimes(1);
    expect(h.applied.value).toBe("r2");
    expect(h.statuses.at(-1)).toBe("polling");

    stream.open();
    expect(h.statuses.at(-1)).toBe("live");
    await vi.advanceTimersByTimeAsync(OPTIONS.visiblePollMs * 5);
    expect(h.fetchRevision).toHaveBeenCalledTimes(1);
    stop();
  });

  it("reopens a stream the browser closed", async () => {
    const h = harness();
    const stop = startLiveUpdates(h.env, OPTIONS);
    const first = h.streams[0];
    first.readyState = 2;
    first.emit("error");
    expect(first.closed).toBe(true);

    await vi.advanceTimersByTimeAsync(OPTIONS.reopenStreamMs);
    expect(h.streams).toHaveLength(2);
    h.streams[1].open();
    expect(h.statuses.at(-1)).toBe("live");
    stop();
  });

  it("polls right away without EventSource and reports offline on errors", async () => {
    const h = harness({ withStream: false });
    h.fetchRevision.mockRejectedValueOnce(new Error("down"));
    h.fetchRevision.mockResolvedValueOnce(rev("r2"));
    const stop = startLiveUpdates(h.env, OPTIONS);
    await settle();
    expect(h.fetchRevision).toHaveBeenCalledTimes(1);
    expect(h.statuses.at(-1)).toBe("offline");

    await vi.advanceTimersByTimeAsync(OPTIONS.visiblePollMs);
    expect(h.applied.value).toBe("r2");
    expect(h.statuses.at(-1)).toBe("polling");
    stop();
  });

  it("polls rarely while hidden and immediately on wake", async () => {
    const h = harness({ withStream: false });
    let visible = false;
    let wake: () => void = () => undefined;
    h.env.isVisible = () => visible;
    h.env.onWake = (callback) => {
      wake = callback;
      return () => undefined;
    };
    const stop = startLiveUpdates(h.env, OPTIONS);
    await settle();
    expect(h.fetchRevision).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(OPTIONS.visiblePollMs);
    expect(h.fetchRevision).toHaveBeenCalledTimes(1);

    visible = true;
    wake();
    await settle();
    expect(h.fetchRevision).toHaveBeenCalledTimes(2);
    stop();
  });

  it("stops every timer and closes the stream", async () => {
    const h = harness();
    const stop = startLiveUpdates(h.env, OPTIONS);
    stop();
    expect(h.streams[0].closed).toBe(true);
    await vi.advanceTimersByTimeAsync(OPTIONS.hiddenPollMs * 4);
    expect(h.fetchRevision).not.toHaveBeenCalled();
    h.streams[0].revision(rev("r9"));
    await settle();
    expect(h.apply).not.toHaveBeenCalled();
  });
});

describe("parseRevision", () => {
  it("accepts the server payload", () => {
    expect(parseRevision('{"revision":"abc","snapshot":null}')).toEqual({
      revision: "abc",
      snapshot: null,
    });
    expect(parseRevision('{"revision":"abc","snapshot":"trip"}')).toEqual(
      rev("abc"),
    );
  });

  it("rejects malformed payloads", () => {
    expect(parseRevision("not json")).toBeNull();
    expect(parseRevision('{"snapshot":"trip"}')).toBeNull();
    expect(parseRevision('{"revision":"","snapshot":"trip"}')).toBeNull();
    expect(parseRevision('{"revision":"a","snapshot":3}')).toBeNull();
    expect(parseRevision(42)).toBeNull();
  });
});
