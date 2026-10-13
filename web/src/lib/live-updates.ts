/**
 * Live plan updates without manual reloads.
 *
 * The backend streams `revision` events over Server-Sent Events
 * (`GET /api/events`): the current revision on connect, then one per settled
 * plan change. Whenever the newest revision differs from the one the UI shows,
 * the controller asks `apply` to refetch — at most one fetch in flight plus one
 * pending, and a failed fetch keeps the current data and is retried by a poll.
 *
 * While the stream is down (server restart, proxy trouble, no EventSource) the
 * controller polls `GET /api/trip/revision` instead: frequently while the tab is
 * visible, rarely while hidden, and immediately when the tab becomes visible
 * again or the network comes back. A stream the browser gave up on is reopened.
 */

import type { PlanRevision } from "./types";

/** Connection state shown to the user. */
export type LiveStatus = "connecting" | "live" | "polling" | "offline";

/** The subset of the browser EventSource API the controller relies on. */
export interface EventSourceLike {
  readonly readyState: number;
  addEventListener(type: string, listener: (event: Event) => void): void;
  close(): void;
}

/** Side effects the controller needs; injectable for tests. */
export interface LiveUpdateEnvironment {
  /** Opens the event stream; omit when EventSource is unavailable. */
  openStream?: (url: string) => EventSourceLike;
  /** Reads the current revision (`GET /api/trip/revision`). */
  fetchRevision: () => Promise<PlanRevision>;
  /** Revision the UI currently shows, or null when unknown. */
  appliedRevision: () => string | null;
  /** Brings the UI to `target`; rejects to keep the current data. */
  apply: (target: PlanRevision) => Promise<void>;
  /** Receives every connection-state change. */
  onStatus: (status: LiveStatus) => void;
  /** Whether the page is visible; defaults to always visible. */
  isVisible?: () => boolean;
  /** Subscribes `wake` to "check now" triggers; returns the unsubscriber. */
  onWake?: (wake: () => void) => () => void;
}

/** Timing and endpoint knobs. */
export interface LiveUpdateOptions {
  eventsUrl: string;
  visiblePollMs: number;
  hiddenPollMs: number;
  reopenStreamMs: number;
}

export const DEFAULT_LIVE_UPDATE_OPTIONS: LiveUpdateOptions = {
  eventsUrl: "/api/events",
  visiblePollMs: 3000,
  hiddenPollMs: 15000,
  reopenStreamMs: 10000,
};

/** `EventSource.CLOSED`: the browser will not reconnect by itself. */
const STREAM_CLOSED = 2;

/** Parse one `revision` event payload; null when malformed. */
export function parseRevision(data: unknown): PlanRevision | null {
  if (typeof data !== "string") return null;
  try {
    const value: unknown = JSON.parse(data);
    if (typeof value !== "object" || value === null) return null;
    const { revision, snapshot } = value as Record<string, unknown>;
    if (typeof revision !== "string" || revision.length === 0) return null;
    if (snapshot !== null && typeof snapshot !== "string") return null;
    return { revision, snapshot };
  } catch {
    return null;
  }
}

/**
 * Keep the UI on the newest plan revision until the returned stop function runs.
 *
 * @param env Side effects (stream, fetches, store access, visibility).
 * @param options Timing and endpoint knobs.
 * @returns A function that closes the stream and cancels every timer.
 */
export function startLiveUpdates(
  env: LiveUpdateEnvironment,
  options: LiveUpdateOptions = DEFAULT_LIVE_UPDATE_OPTIONS,
): () => void {
  const isVisible = env.isVisible ?? (() => true);
  let stopped = false;
  let latest: PlanRevision | null = null;
  let inFlight = false;
  let stream: EventSourceLike | null = null;
  let streamOpen = false;
  let pollTimer: ReturnType<typeof setTimeout> | null = null;
  let reopenTimer: ReturnType<typeof setTimeout> | null = null;
  let status: LiveStatus | null = null;

  const report = (next: LiveStatus): void => {
    if (stopped || next === status) return;
    status = next;
    env.onStatus(next);
  };

  const cancelPoll = (): void => {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  };

  const schedulePoll = (evenWhileLive = false): void => {
    if (stopped || pollTimer !== null) return;
    if (streamOpen && !evenWhileLive) return;
    const delay = isVisible() ? options.visiblePollMs : options.hiddenPollMs;
    pollTimer = setTimeout(() => {
      pollTimer = null;
      void poll();
    }, delay);
  };

  const drain = async (): Promise<void> => {
    if (stopped || inFlight) return;
    const target = latest;
    if (target === null || target.revision === env.appliedRevision()) return;
    inFlight = true;
    let failed = false;
    try {
      await env.apply(target);
    } catch {
      failed = true;
    } finally {
      inFlight = false;
    }
    if (stopped) return;
    if (failed) {
      // Keep the current data; a poll re-reads the revision and retries.
      schedulePoll(true);
      return;
    }
    if (latest !== null && latest.revision !== env.appliedRevision()) {
      void drain();
    }
  };

  const consider = (revision: PlanRevision): void => {
    latest = revision;
    void drain();
  };

  async function poll(): Promise<void> {
    if (stopped) return;
    try {
      const revision = await env.fetchRevision();
      if (stopped) return;
      if (!streamOpen) report("polling");
      consider(revision);
    } catch {
      if (!streamOpen) report("offline");
    }
    schedulePoll();
  }

  const openStream = (): void => {
    if (stopped || env.openStream === undefined || stream !== null) return;
    let source: EventSourceLike;
    try {
      source = env.openStream(options.eventsUrl);
    } catch {
      schedulePoll();
      return;
    }
    stream = source;
    source.addEventListener("open", () => {
      if (stream !== source) return;
      streamOpen = true;
      cancelPoll();
      report("live");
    });
    source.addEventListener("revision", (event: Event) => {
      if (stream !== source) return;
      const revision = parseRevision((event as MessageEvent<unknown>).data);
      if (revision !== null) consider(revision);
    });
    source.addEventListener("error", () => {
      if (stream !== source) return;
      streamOpen = false;
      if (status === "live") report("connecting");
      schedulePoll();
      if (source.readyState === STREAM_CLOSED) {
        source.close();
        stream = null;
        if (reopenTimer === null) {
          reopenTimer = setTimeout(() => {
            reopenTimer = null;
            openStream();
          }, options.reopenStreamMs);
        }
      }
    });
  };

  const wake = (): void => {
    if (stopped) return;
    if (stream === null) {
      if (reopenTimer !== null) {
        clearTimeout(reopenTimer);
        reopenTimer = null;
      }
      openStream();
    }
    if (!streamOpen) {
      cancelPoll();
      void poll();
    }
  };

  report("connecting");
  const unsubscribeWake = env.onWake?.(wake) ?? (() => undefined);
  if (env.openStream === undefined) {
    void poll();
  } else {
    openStream();
    // Safety net if the stream never opens (e.g. a buffering proxy).
    schedulePoll();
  }

  return () => {
    stopped = true;
    unsubscribeWake();
    cancelPoll();
    if (reopenTimer !== null) clearTimeout(reopenTimer);
    stream?.close();
    stream = null;
  };
}

/**
 * Browser wiring: real EventSource, page visibility and `online` events.
 *
 * @param env Store-facing callbacks.
 * @returns A full environment for `startLiveUpdates`.
 */
export function browserEnvironment(
  env: Pick<
    LiveUpdateEnvironment,
    "fetchRevision" | "appliedRevision" | "apply" | "onStatus"
  >,
): LiveUpdateEnvironment {
  const hasEventSource = typeof EventSource !== "undefined";
  return {
    ...env,
    openStream: hasEventSource ? (url) => new EventSource(url) : undefined,
    isVisible: () =>
      typeof document === "undefined" || document.visibilityState !== "hidden",
    onWake: (wake) => {
      const onVisibility = (): void => {
        if (document.visibilityState === "visible") wake();
      };
      document.addEventListener("visibilitychange", onVisibility);
      window.addEventListener("online", wake);
      return () => {
        document.removeEventListener("visibilitychange", onVisibility);
        window.removeEventListener("online", wake);
      };
    },
  };
}
