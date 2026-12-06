import { vi } from "vitest";

export type FetchHandler = (
  url: string,
  init?: RequestInit
) => Response | Promise<Response>;

export function stubFetch(handler: FetchHandler) {
  const mock = vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
    Promise.resolve(handler(String(input), init))
  );
  vi.stubGlobal("fetch", mock);
  return mock;
}

export class FakeEventSource {
  static instances: FakeEventSource[] = [];

  readonly url: string;
  readyState = 0;
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  private listeners = new Map<string, Set<(event: MessageEvent) => void>>();

  constructor(url: string | URL) {
    this.url = String(url);
    FakeEventSource.instances.push(this);
  }

  addEventListener(
    type: string,
    listener: EventListenerOrEventListenerObject
  ): void {
    const set = this.listeners.get(type) ?? new Set();
    set.add(listener as (event: MessageEvent) => void);
    this.listeners.set(type, set);
  }

  removeEventListener(
    type: string,
    listener: EventListenerOrEventListenerObject
  ): void {
    this.listeners.get(type)?.delete(listener as (event: MessageEvent) => void);
  }

  close(): void {
    this.readyState = 2;
  }

  open(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  fail(): void {
    this.onerror?.(new Event("error"));
  }

  emit(type: string, payload: unknown, lastEventId = ""): void {
    const message = new MessageEvent(type, {
      data: typeof payload === "string" ? payload : JSON.stringify(payload),
      lastEventId
    });
    for (const listener of this.listeners.get(type) ?? []) {
      listener(message);
    }
  }

  static reset(): void {
    FakeEventSource.instances = [];
  }
}
