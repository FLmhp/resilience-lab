import type { RunEvent } from "../api/types";

export interface EventEntry {
  cursor: number;
  event: RunEvent;
}

export interface EventState {
  items: EventEntry[];
  byId: Set<string>;
  lastCursor: number;
  truncated: boolean;
}

export type EventAction =
  | {
      type: "load";
      items: EventEntry[];
      cursor: number;
      truncated?: boolean;
    }
  | { type: "add"; item: EventEntry; cursor: number }
  | { type: "reset" };

export const EMPTY_EVENT_STATE: EventState = {
  items: [],
  byId: new Set(),
  lastCursor: 0,
  truncated: false
};

const MAX_RENDERED_EVENTS = 20_000;

/** Deduplicate by the frozen event_id, never by arrival order. */
export function eventsReducer(
  state: EventState,
  action: EventAction
): EventState {
  switch (action.type) {
    case "reset":
      return EMPTY_EVENT_STATE;
    case "load": {
      const byId = new Set<string>();
      const items: EventEntry[] = [];
      for (const entry of action.items) {
        if (!byId.has(entry.event.event_id)) {
          byId.add(entry.event.event_id);
          items.push(entry);
        }
      }
      return {
        items,
        byId,
        lastCursor: Math.max(state.lastCursor, action.cursor),
        truncated: action.truncated === true
      };
    }
    case "add": {
      if (state.byId.has(action.item.event.event_id)) {
        return {
          ...state,
          lastCursor: Math.max(state.lastCursor, action.cursor)
        };
      }
      const overflow = state.items.length >= MAX_RENDERED_EVENTS;
      const items = overflow
        ? state.items.slice(state.items.length - MAX_RENDERED_EVENTS + 1)
        : state.items;
      const byId = new Set(state.byId);
      if (overflow && items.length > 0) {
        const dropped = state.items[0];
        if (dropped) {
          byId.delete(dropped.event.event_id);
        }
      }
      byId.add(action.item.event.event_id);
      return {
        items: [...items, action.item],
        byId,
        lastCursor: Math.max(state.lastCursor, action.cursor),
        truncated: state.truncated || overflow
      };
    }
  }
}
