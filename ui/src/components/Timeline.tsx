import {
  formatCount,
  formatMicros,
  formatRelativeMicros
} from "../format";
import type { CyclePoint, TimelineModel } from "../events/timeline";
import { toneForMode, toneForState } from "../events/timeline";

function percent(value: number, start: number, duration: number): number {
  if (duration <= 0) {
    return 0;
  }
  return Math.min(100, Math.max(0, ((value - start) / duration) * 100));
}

function CycleStrip({
  cycles,
  startUs,
  durationUs,
  deadlineUs
}: {
  cycles: CyclePoint[];
  startUs: number;
  durationUs: number;
  deadlineUs: number | null;
}) {
  const width = 1000;
  const height = 64;
  const baseline = 56;
  const maxResponse = cycles.reduce(
    (maximum, cycle) =>
      cycle.responseUs !== null && cycle.responseUs > maximum
        ? cycle.responseUs
        : maximum,
    0
  );
  const scale = Math.max(maxResponse, deadlineUs ?? 0, 1) * 1.15;
  const barWidth = Math.max(0.32, (width / Math.max(cycles.length, 1)) * 0.78);
  const deadlineY =
    deadlineUs === null ? null : baseline - (deadlineUs / scale) * 48;

  return (
    <div className="cycle-strip">
      <div className="cycle-strip__axis" aria-hidden="true">
        <span>{formatMicros(Math.round(scale))}</span>
        <span>response time</span>
        <span>0 µs</span>
      </div>
      <svg
        className="cycle-strip__svg"
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={`Control cycle response times, ${cycles.length} cycles, ${formatMicros(deadlineUs)} deadline`}
      >
        <line
          x1="0"
          y1={baseline}
          x2={width}
          y2={baseline}
          className="cycle-strip__baseline"
        />
        {cycles.map((cycle) => {
          if (
            cycle.responseUs === null ||
            cycle.releaseUs === null ||
            cycle.finishUs === null
          ) {
            return null;
          }
          const x = percent(cycle.releaseUs, startUs, durationUs) * 10;
          const barHeight = Math.max(0.6, (cycle.responseUs / scale) * 48);
          const missed =
            cycle.deadlineUs !== null && cycle.finishUs > cycle.deadlineUs;
          return (
            <rect
              key={cycle.cycleIndex}
              x={x}
              y={baseline - barHeight}
              width={barWidth}
              height={barHeight}
              className={missed ? "cycle-bar cycle-bar--miss" : "cycle-bar"}
            >
              <title>
                {`cycle ${cycle.cycleIndex}: ${formatMicros(cycle.responseUs)} response` +
                  (missed ? " · over deadline" : "")}
              </title>
            </rect>
          );
        })}
        {deadlineY !== null ? (
          <>
            <line
              x1="0"
              y1={deadlineY}
              x2={width}
              y2={deadlineY}
              className="cycle-strip__deadline"
            />
          </>
        ) : null}
      </svg>
      <div className="cycle-strip__foot">
        <span>Deadline {formatMicros(deadlineUs)}</span>
        <span>Max observed {formatMicros(maxResponse || null)}</span>
      </div>
    </div>
  );
}

export function Timeline({
  model,
  eventsCount
}: {
  model: TimelineModel;
  eventsCount: number;
}) {
  const { startUs, durationUs } = model;

  if (model.missingStart) {
    return (
      <div className="state state--empty" role="status">
        <strong>Waiting for RUN_START</strong>
        <p className="state__text">
          The relative time axis needs the target&apos;s RUN_START{" "}
          <code>start_us</code> and <code>duration_us</code>.{" "}
          {formatCount(eventsCount)} protocol events were received; no axis or
          intervals are invented.
        </p>
      </div>
    );
  }
  if (
    startUs === null ||
    durationUs === null ||
    !Number.isFinite(startUs) ||
    !Number.isFinite(durationUs) ||
    durationUs <= 0
  ) {
    return (
      <div className="state state--empty" role="status">
        <strong>RUN_START has no usable duration</strong>
        <p className="state__text">
          Duration {formatMicros(durationUs)} cannot define a time axis.
        </p>
      </div>
    );
  }

  const ticks = [0, 0.25, 0.5, 0.75, 1];
  const markers = model.markers;

  return (
    <div className="timeline">
      <div className="timeline__topline">
        <span className="mono">Target mono_us − RUN_START.start_us</span>
        <span className="muted">
          {formatCount(model.cycles.length)} control cycles ·{" "}
          {formatCount(model.missCount)} over deadline · evidence through{" "}
          {formatRelativeMicros(model.observedEndUs, startUs)}
        </span>
      </div>

      <div className="timeline__axis" aria-hidden="true">
        {ticks.map((tick) => (
          <span
            key={tick}
            style={{ left: `${tick * 100}%` }}
            className={tick === 0 ? "is-start" : tick === 1 ? "is-end" : ""}
          >
            {formatMicros(Math.round(tick * durationUs))}
          </span>
        ))}
      </div>

      <div
        className={`timeline__markers${markers.length === 0 ? " timeline__markers--empty" : ""}`}
        aria-label="Fault and recovery markers"
      >
        {markers.length === 0 ? (
          <span className="muted timeline__markers-empty">
            No fault or recovery markers in this event slice.
          </span>
        ) : null}
        {markers.map((marker, index) => {
          const at = percent(marker.atUs, startUs, durationUs);
          return (
            <span
              key={`${marker.kind}-${marker.atUs}-${index}`}
              className={`tl-marker tl-marker--${marker.tone}${at > 50 ? " tl-marker--flip" : ""}`}
              style={{ left: `${at}%`, top: `${(index % 4) * 20}px` }}
              title={`${marker.kind} @ ${formatRelativeMicros(marker.atUs, startUs)}`}
            >
              <span className="tl-marker__line" aria-hidden="true" />
              <span className="tl-marker__label">{marker.label}</span>
            </span>
          );
        })}
      </div>

      <div className="timeline__lanes">
        {model.lanes.map((lane) => (
          <div className="tl-lane" key={lane.service}>
            <div className="tl-lane__label">
              <span className="tl-lane__name">{lane.service}</span>
              <span className={`tl-state tl-state--${toneForState(lane.state)}`}>
                {lane.state}
              </span>
              <span className="tl-lane__gen mono">
                {lane.generations.length > 0
                  ? lane.generations.map((generation) => `gen ${generation}`).join(" · ")
                  : "no generation"}
              </span>
            </div>
            <div className="tl-lane__track">
              {lane.segments.length === 0 ? (
                <span className="tl-lane__no-evidence">no process events</span>
              ) : null}
              {lane.segments.map((segment, index) => {
                const left = percent(segment.startUs, startUs, durationUs);
                const right = percent(segment.endUs, startUs, durationUs);
                return (
                  <span
                    key={`${lane.service}-${segment.startUs}-${index}`}
                    className={`tl-segment tl-segment--${toneForState(segment.state)}`}
                    style={{
                      left: `${left}%`,
                      width: `${Math.max(right - left, 0.35)}%`
                    }}
                    title={`${lane.service} ${segment.state}${
                      segment.generation === null
                        ? ""
                        : ` · gen ${segment.generation}`
                    } · ${formatRelativeMicros(segment.startUs, startUs)}`}
                  >
                    {right - left > 9 ? (
                      <span>{segment.generation === null ? segment.state : `gen ${segment.generation}`}</span>
                    ) : null}
                  </span>
                );
              })}
            </div>
          </div>
        ))}

        <div className="tl-lane">
          <div className="tl-lane__label">
            <span className="tl-lane__name">control output</span>
            <span className="tl-lane__gen mono">CONTROL_CYCLE</span>
          </div>
          <div className="tl-lane__track">
            {model.modeIntervals.length === 0 ? (
              <span className="tl-lane__no-evidence">no control cycles</span>
            ) : null}
            {model.modeIntervals.map((interval, index) => {
              const left = percent(interval.startUs, startUs, durationUs);
              const right = percent(interval.endUs, startUs, durationUs);
              return (
                <span
                  key={`${interval.mode}-${interval.startUs}-${index}`}
                  className={`tl-segment tl-segment--${toneForMode(interval.mode)}`}
                  style={{
                    left: `${left}%`,
                    width: `${Math.max(right - left, 0.35)}%`
                  }}
                  title={`${interval.mode} · ${formatRelativeMicros(interval.startUs, startUs)}`}
                >
                  {right - left > 8 ? <span>{interval.mode}</span> : null}
                </span>
              );
            })}
          </div>
        </div>

        {model.fallbackIntervals.length > 0 ? (
          <div className="tl-lane">
            <div className="tl-lane__label">
              <span className="tl-lane__name">fallback</span>
              <span className="tl-lane__gen mono">FALLBACK_*</span>
            </div>
            <div className="tl-lane__track">
              {model.fallbackIntervals.map((interval, index) => {
                const left = percent(interval.startUs, startUs, durationUs);
                const right = percent(interval.endUs, startUs, durationUs);
                return (
                  <span
                    key={`${interval.startUs}-${index}`}
                    className="tl-segment tl-segment--warn"
                    style={{
                      left: `${left}%`,
                      width: `${Math.max(right - left, 0.35)}%`
                    }}
                    title={`fallback ${interval.label} · ${formatRelativeMicros(interval.startUs, startUs)}`}
                  >
                    {right - left > 8 ? <span>fallback</span> : null}
                  </span>
                );
              })}
            </div>
          </div>
        ) : null}
      </div>

      <div className="timeline__cycles">
        <div className="timeline__section-title">
          <h3>Cycle response time</h3>
          <span className="muted">
            finish_us − release_us · one bar per real cycle · no interpolation
          </span>
        </div>
        {model.cycles.length === 0 ? (
          <div className="state state--empty">
            <strong>No CONTROL_CYCLE events yet</strong>
            <p className="state__text">
              The strip appears only after the host relays real control cycles.
            </p>
          </div>
        ) : (
          <CycleStrip
            cycles={model.cycles}
            startUs={startUs}
            durationUs={durationUs}
            deadlineUs={model.deadlineResponseUs}
          />
        )}
      </div>

      <div className="timeline__legend" aria-label="Timeline legend">
        <span className="legend__item">
          <span className="swatch swatch--ok" /> running / NORMAL
        </span>
        <span className="legend__item">
          <span className="swatch swatch--warn" /> restarting / DEGRADED
        </span>
        <span className="legend__item">
          <span className="swatch swatch--fail" /> exited / UNAVAILABLE
        </span>
        <span className="legend__item">
          <span className="swatch swatch--muted" /> no evidence
        </span>
        <span className="legend__item">
          <span className="swatch swatch--marker" /> fault / recovery marker
        </span>
      </div>
    </div>
  );
}
