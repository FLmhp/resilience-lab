import type { RunEvent } from "../api/types";

export const SERVICES = [
  "sensor",
  "fusion",
  "control",
  "supervisor"
] as const;

export type ServiceName = (typeof SERVICES)[number];

export interface Segment {
  startUs: number;
  endUs: number;
  state: string;
  generation: number | null;
}

export interface ServiceLane {
  service: ServiceName;
  segments: Segment[];
  state: string;
  generations: number[];
}

export interface Marker {
  atUs: number;
  kind: string;
  label: string;
  tone: "fault" | "cleared" | "recovery" | "pending";
}

export interface ModeInterval {
  startUs: number;
  endUs: number;
  mode: string;
}

export interface FallbackInterval {
  startUs: number;
  endUs: number;
  label: string;
}

export interface CyclePoint {
  cycleIndex: number;
  releaseUs: number | null;
  finishUs: number | null;
  responseUs: number | null;
  deadlineUs: number | null;
  outputMode: string;
  outputValid: boolean | null;
}

export interface TimelineModel {
  startUs: number | null;
  durationUs: number | null;
  observedEndUs: number | null;
  missingStart: boolean;
  lanes: ServiceLane[];
  markers: Marker[];
  modeIntervals: ModeInterval[];
  fallbackIntervals: FallbackInterval[];
  cycles: CyclePoint[];
  deadlineResponseUs: number | null;
  missCount: number;
  maxResponseUs: number | null;
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function asBoolean(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function stateAfter(event: RunEvent): string | null {
  switch (event.kind) {
    case "PROCESS_STARTED":
      return "RUNNING";
    case "PROCESS_EXITED":
      return "EXITED";
    case "HEALTH_CHANGED":
      return asString(event.data.state);
    case "RECOVERY_STARTED":
      return "RESTARTING";
    case "RECOVERY_STABLE":
      return "RUNNING";
    case "RECOVERY_FAILED":
      return "LATCHED_FAILED";
    case "HEARTBEAT":
      return asString(event.data.state);
    default:
      return null;
  }
}

function isService(value: string): value is ServiceName {
  return (SERVICES as readonly string[]).includes(value);
}

function markerFor(event: RunEvent): Marker | null {
  const type = asString(event.data.type) ?? "fault";
  const target = asString(event.data.target) ?? "target";
  const service = asString(event.data.service) ?? "service";
  const generation = asNumber(event.data.generation);
  const suffix = generation === null ? "" : ` gen ${generation}`;
  switch (event.kind) {
    case "FAULT_REQUESTED":
      return {
        atUs: event.mono_us,
        kind: event.kind,
        label: `${type} requested → ${target}`,
        tone: "pending"
      };
    case "FAULT_APPLIED":
      return {
        atUs: event.mono_us,
        kind: event.kind,
        label: `${type} applied → ${target}`,
        tone: "fault"
      };
    case "FAULT_CLEARED":
      return {
        atUs: event.mono_us,
        kind: event.kind,
        label: `${type} cleared`,
        tone: "cleared"
      };
    case "RECOVERY_STARTED":
      return {
        atUs: event.mono_us,
        kind: event.kind,
        label: `recovery started · ${service}${suffix}`,
        tone: "pending"
      };
    case "RECOVERY_STABLE":
      return {
        atUs: event.mono_us,
        kind: event.kind,
        label: `recovery stable · ${service}${suffix}`,
        tone: "recovery"
      };
    case "RECOVERY_FAILED":
      return {
        atUs: event.mono_us,
        kind: event.kind,
        label: `recovery failed · ${service}${suffix}`,
        tone: "fault"
      };
    default:
      return null;
  }
}

export function buildTimeline(events: RunEvent[]): TimelineModel {
  const ordered = [...events].sort((left, right) => {
    if (left.mono_us !== right.mono_us) {
      return left.mono_us - right.mono_us;
    }
    return left.event_id.localeCompare(right.event_id);
  });

  const startEvent = ordered.find((event) => event.kind === "RUN_START");
  const startUs = startEvent ? asNumber(startEvent.data.start_us) : null;
  const durationUs = startEvent ? asNumber(startEvent.data.duration_us) : null;
  const endUs =
    startUs !== null && durationUs !== null ? startUs + durationUs : null;
  const lastEventUs = ordered.length > 0 ? ordered[ordered.length - 1].mono_us : null;
  const observedEndUs =
    endUs !== null && lastEventUs !== null
      ? Math.min(endUs, Math.max(lastEventUs, startUs ?? lastEventUs))
      : lastEventUs;

  const laneByService = new Map<
    ServiceName,
    { segments: Segment[]; generations: Set<number>; state: string | null }
  >();
  for (const service of SERVICES) {
    laneByService.set(service, {
      segments: [],
      generations: new Set<number>(),
      state: null
    });
  }

  for (const event of ordered) {
    const serviceRaw = asString(event.data.service);
    if (serviceRaw === null || !isService(serviceRaw)) {
      continue;
    }
    const lane = laneByService.get(serviceRaw);
    if (!lane) {
      continue;
    }
    const generation = asNumber(event.data.generation);
    if (generation !== null) {
      lane.generations.add(generation);
    }
    const nextState = stateAfter(event);
    if (nextState === null) {
      continue;
    }
    if (lane.state === nextState) {
      continue;
    }
    if (lane.state !== null && lane.segments.length > 0) {
      const last = lane.segments[lane.segments.length - 1];
      if (last) {
        last.endUs = event.mono_us;
      }
    }
    lane.state = nextState;
    lane.segments.push({
      startUs: event.mono_us,
      endUs: observedEndUs ?? event.mono_us,
      state: nextState,
      generation
    });
  }

  const lanes: ServiceLane[] = SERVICES.map((service) => {
    const lane = laneByService.get(service);
    const segments = lane ? lane.segments : [];
    for (const segment of segments) {
      if (segment.endUs < segment.startUs) {
        segment.endUs = segment.startUs;
      }
    }
    return {
      service,
      segments,
      state:
        segments.length > 0
          ? (segments[segments.length - 1]?.state ?? "UNKNOWN")
          : "NO EVIDENCE",
      generations: lane ? [...lane.generations].sort((a, b) => a - b) : []
    };
  });

  const markers: Marker[] = [];
  for (const event of ordered) {
    const marker = markerFor(event);
    if (marker) {
      markers.push(marker);
    }
  }

  const modeIntervals: ModeInterval[] = [];
  let currentMode: ModeInterval | null = null;
  for (const event of ordered) {
    if (event.kind !== "CONTROL_CYCLE") {
      continue;
    }
    const mode = asString(event.data.output_mode) ?? "UNKNOWN";
    const release = asNumber(event.data.release_us) ?? event.mono_us;
    if (currentMode === null) {
      currentMode = { startUs: release, endUs: release, mode };
      continue;
    }
    if (currentMode.mode !== mode) {
      currentMode.endUs = release;
      modeIntervals.push(currentMode);
      currentMode = { startUs: release, endUs: release, mode };
    } else {
      currentMode.endUs = release;
    }
  }
  if (currentMode !== null) {
    currentMode.endUs = observedEndUs ?? currentMode.endUs;
    modeIntervals.push(currentMode);
  }

  const openFallbacks = new Map<string, FallbackInterval>();
  const fallbackIntervals: FallbackInterval[] = [];
  for (const event of ordered) {
    if (event.kind !== "FALLBACK_ENTER" && event.kind !== "FALLBACK_EXIT") {
      continue;
    }
    const service = asString(event.data.service) ?? "controller";
    if (event.kind === "FALLBACK_ENTER") {
      if (!openFallbacks.has(service)) {
        openFallbacks.set(service, {
          startUs: event.mono_us,
          endUs: observedEndUs ?? event.mono_us,
          label: asString(event.data.reason) ?? service
        });
      }
    } else {
      const open = openFallbacks.get(service);
      if (open) {
        open.endUs = event.mono_us;
        fallbackIntervals.push(open);
        openFallbacks.delete(service);
      }
    }
  }
  for (const open of openFallbacks.values()) {
    fallbackIntervals.push(open);
  }

  const byCycle = new Map<number, CyclePoint>();
  for (const event of ordered) {
    if (event.kind !== "CONTROL_CYCLE") {
      continue;
    }
    const cycleIndex = asNumber(event.data.cycle_index);
    if (cycleIndex === null || byCycle.has(cycleIndex)) {
      continue;
    }
    const releaseUs = asNumber(event.data.release_us);
    const finishUs = asNumber(event.data.finish_us);
    const responseUs =
      releaseUs !== null && finishUs !== null && finishUs >= releaseUs
        ? finishUs - releaseUs
        : null;
    byCycle.set(cycleIndex, {
      cycleIndex,
      releaseUs,
      finishUs,
      responseUs,
      deadlineUs: asNumber(event.data.deadline_us),
      outputMode: asString(event.data.output_mode) ?? "UNKNOWN",
      outputValid: asBoolean(event.data.output_valid)
    });
  }
  const cycles = [...byCycle.values()].sort(
    (left, right) => left.cycleIndex - right.cycleIndex
  );

  let deadlineResponseUs: number | null = null;
  let missCount = 0;
  let maxResponseUs: number | null = null;
  const firstDeadline = cycles.find((cycle) => cycle.deadlineUs !== null);
  if (
    firstDeadline &&
    firstDeadline.deadlineUs !== null &&
    firstDeadline.releaseUs !== null
  ) {
    deadlineResponseUs = firstDeadline.deadlineUs - firstDeadline.releaseUs;
  }
  for (const cycle of cycles) {
    if (
      cycle.finishUs !== null &&
      cycle.deadlineUs !== null &&
      cycle.finishUs > cycle.deadlineUs
    ) {
      missCount += 1;
    }
    if (
      cycle.responseUs !== null &&
      (maxResponseUs === null || cycle.responseUs > maxResponseUs)
    ) {
      maxResponseUs = cycle.responseUs;
    }
  }

  return {
    startUs,
    durationUs,
    observedEndUs,
    missingStart: startEvent === undefined || startUs === null,
    lanes,
    markers,
    modeIntervals,
    fallbackIntervals,
    cycles,
    deadlineResponseUs,
    missCount,
    maxResponseUs
  };
}

export function toneForState(state: string): string {
  switch (state) {
    case "RUNNING":
      return "ok";
    case "STARTING":
    case "RESTARTING":
      return "warn";
    case "EXITED":
    case "LATCHED_FAILED":
      return "fail";
    default:
      return "muted";
  }
}

export function toneForMode(mode: string): string {
  switch (mode) {
    case "NORMAL":
      return "ok";
    case "DEGRADED":
      return "warn";
    case "UNAVAILABLE":
      return "fail";
    default:
      return "muted";
  }
}
