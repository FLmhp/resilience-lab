import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "../api/client";
import type { RunEvent, RunState, Verdict } from "../api/types";

export type StreamStatus =
  | "disabled"
  | "connecting"
  | "open"
  | "reconnecting"
  | "ended"
  | "unsupported";

export interface StreamStatePayload {
  run_id: string;
  state: RunState;
  verdict: Verdict | null;
}

export interface StreamCallbacks {
  onEvent: (event: RunEvent, cursor: number) => void;
  onState: (payload: StreamStatePayload) => void;
  onEnd: (payload: StreamStatePayload) => void;
}

export function useRunStream(
  runId: string,
  startCursor: number,
  enabled: boolean,
  callbacks: StreamCallbacks
): { status: StreamStatus; reconnect: () => void; attempt: number } {
  const [status, setStatus] = useState<StreamStatus>("disabled");
  const [attempt, setAttempt] = useState(0);
  const cursorRef = useRef(startCursor);
  cursorRef.current = startCursor;
  const callbacksRef = useRef(callbacks);
  callbacksRef.current = callbacks;

  useEffect(() => {
    if (!enabled) {
      setStatus("disabled");
      return;
    }
    if (typeof EventSource === "undefined") {
      setStatus("unsupported");
      return;
    }

    let closed = false;
    const source = new EventSource(api.streamUrl(runId, cursorRef.current));
    setStatus(attempt === 0 ? "connecting" : "reconnecting");

    source.onopen = () => {
      if (!closed) {
        setStatus("open");
      }
    };
    source.onerror = () => {
      if (!closed) {
        setStatus("reconnecting");
      }
    };

    const parse = (raw: string): unknown => {
      try {
        return JSON.parse(raw) as unknown;
      } catch {
        return null;
      }
    };

    const onRunEvent = (message: MessageEvent<string>) => {
      const event = parse(message.data);
      if (
        event !== null &&
        typeof event === "object" &&
        "event_id" in event &&
        typeof (event as RunEvent).event_id === "string"
      ) {
        const cursorText = message.lastEventId || "0";
        const cursor = Number.parseInt(cursorText, 10);
        callbacksRef.current.onEvent(
          event as RunEvent,
          Number.isFinite(cursor) ? cursor : 0
        );
      }
    };

    const onState = (message: MessageEvent<string>) => {
      const payload = parse(message.data);
      if (
        payload !== null &&
        typeof payload === "object" &&
        "state" in payload
      ) {
        callbacksRef.current.onState(payload as StreamStatePayload);
      }
    };

    const onEnd = (message: MessageEvent<string>) => {
      const payload = parse(message.data);
      if (
        payload !== null &&
        typeof payload === "object" &&
        "state" in payload
      ) {
        callbacksRef.current.onEnd(payload as StreamStatePayload);
      }
      closed = true;
      setStatus("ended");
      source.close();
    };

    source.addEventListener("run_event", onRunEvent as EventListener);
    source.addEventListener("state", onState as EventListener);
    source.addEventListener("end", onEnd as EventListener);

    return () => {
      closed = true;
      source.close();
    };
  }, [attempt, enabled, runId]);

  const reconnect = useCallback(() => {
    setStatus("connecting");
    setAttempt((value) => value + 1);
  }, []);

  return { status, reconnect, attempt };
}
