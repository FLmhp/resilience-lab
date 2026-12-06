import { useEffect, useMemo, useState } from "react";

import type {
  CausalGraph,
  CausalNode,
  CausalityResponse,
  DataMode,
  DiagnosisResponse,
  EdgeBasis,
  LlmClaim,
  LlmDiagnosisEnvelope,
  RunIntegrity
} from "../api/types";
import { formatCount, formatTimestamp, shortHash } from "../format";
import { ApiErrorNotice } from "./Notices";
import {
  Badge,
  DataModeBadge
} from "./Badges";
import type { Tone } from "./Badges";
import { EmptyState, LoadingState, Panel, TableScroll } from "./Layout";

export function IntegrityBadge({ status }: { status: string | undefined }) {
  if (status === "COMPLETE") {
    return <Badge tone="pass" icon="check" label="INTEGRITY COMPLETE" />;
  }
  if (status === "INCOMPLETE") {
    return <Badge tone="invalid" icon="alert" label="INCOMPLETE" />;
  }
  return <Badge tone="neutral" icon="dash" label="INTEGRITY UNKNOWN" />;
}

export function basisTone(basis: EdgeBasis): Tone {
  switch (basis) {
    case "confirmed":
      return "pass";
    case "rule_inferred":
      return "warn";
    default:
      return "neutral";
  }
}

export function basisLabel(basis: EdgeBasis): string {
  switch (basis) {
    case "confirmed":
      return "CONFIRMED";
    case "rule_inferred":
      return "RULE INFERRED";
    default:
      return "TEMPORAL ONLY";
  }
}

function edgeStroke(basis: EdgeBasis): string {
  switch (basis) {
    case "confirmed":
      return "var(--pass)";
    case "rule_inferred":
      return "var(--warn)";
    default:
      return "var(--ink-muted)";
  }
}

export function IntegrityPanel({
  integrity,
  error,
  loading,
  dataMode,
  stale = false
}: {
  integrity: RunIntegrity | null;
  error: unknown;
  loading: boolean;
  dataMode: DataMode | string | null | undefined;
  stale?: boolean;
}) {
  return (
    <Panel
      title="Data integrity"
      aside={
        <span className="indicator-row">
          <DataModeBadge mode={dataMode} stale={stale} />
          <IntegrityBadge status={integrity?.status} />
        </span>
      }
    >
      {loading && integrity === null ? (
        <LoadingState label="Checking stored evidence integrity…" />
      ) : null}
      {error && integrity === null ? (
        <>
          <ApiErrorNotice error={error} />
          <p className="muted small">
            Integrity is shown as unknown rather than inferred from a missing
            endpoint.
          </p>
        </>
      ) : null}
      {integrity === null && !loading && !error ? (
        <EmptyState title="Integrity status unavailable">
          The host did not return an integrity document. Nothing is inferred.
        </EmptyState>
      ) : null}
      {integrity ? (
        <>
          {!integrity.complete ? (
            <div className="integrity-alert" role="alert">
              <div className="integrity-alert__head">
                <Badge tone="invalid" icon="alert" label="INCOMPLETE EVIDENCE" />
                <span className="mono small">{integrity.status}</span>
              </div>
              <p>
                The host marked this run&apos;s stored evidence as incomplete.
                Do not use its metrics as a clean acceptance result.
              </p>
              <p className="muted small">
                {integrity.warnings.length} warning
                {integrity.warnings.length === 1 ? "" : "s"} · truncated{" "}
                {String(integrity.truncated)} · missing sequence numbers{" "}
                {formatCount(integrity.sequence.missing_total)} · dropped records{" "}
                {formatCount(integrity.dropped_records.total)}
              </p>
            </div>
          ) : null}
          <div className="facts-grid facts-grid--wide">
            <div>
              <span className="fact__label">Status</span>
              <IntegrityBadge status={integrity.status} />
            </div>
            <div>
              <span className="fact__label">Verifier</span>
              <span className="mono">
                {integrity.verifier.name} · host {integrity.verifier.host_version}
              </span>
            </div>
            <div>
              <span className="fact__label">Truth scope</span>
              <span className="mono">{integrity.verification_scope}</span>
            </div>
            <div>
              <span className="fact__label">Events</span>
              <span className="mono">
                {formatCount(integrity.events.count)} stored ·{" "}
                {formatCount(integrity.events.recorded_count)} recorded ·{" "}
                {integrity.events.sha256_matches === null
                  ? "hash not recorded"
                  : integrity.events.sha256_matches
                    ? "SHA-256 matches"
                    : "SHA-256 MISMATCH"}
              </span>
            </div>
            <div>
              <span className="fact__label">Sequence gaps</span>
              <span className="mono">
                {formatCount(integrity.sequence.gap_count)} groups ·{" "}
                {formatCount(integrity.sequence.missing_total)} missing ·{" "}
                {formatCount(integrity.sequence.duplicate_total)} duplicate
              </span>
            </div>
            <div>
              <span className="fact__label">Dropped records</span>
              <span className="mono">
                {formatCount(integrity.dropped_records.total)} total ·{" "}
                {formatCount(integrity.dropped_records.notification_total)}{" "}
                notified ·{" "}
                {formatCount(integrity.dropped_records.source_summary_total)}{" "}
                summary
              </span>
            </div>
            <div>
              <span className="fact__label">Truncated</span>
              <span className="mono">{String(integrity.truncated)}</span>
            </div>
            <div>
              <span className="fact__label">Report</span>
              <span className="mono">
                {integrity.report.available
                  ? `${integrity.report.verdict} · ${
                      integrity.report.sha256_matches === null
                        ? "hash not recorded"
                        : integrity.report.sha256_matches
                          ? "SHA-256 matches"
                          : "SHA-256 MISMATCH"
                    }`
                  : "not available"}
              </span>
            </div>
            <div>
              <span className="fact__label">Generated</span>
              <span className="mono">{formatTimestamp(integrity.generated_at)}</span>
            </div>
          </div>

          {integrity.warnings.length > 0 ? (
            <div className="subsection">
              <h3>Warnings</h3>
              <ul className="reason-list">
                {integrity.warnings.map((warning, index) => (
                  <li key={`${warning.code}-${index}`}>
                    <Badge tone="warn" label={warning.code} />{" "}
                    <span className="mono">{warning.message}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <p className="muted small">
              No integrity warnings were recorded for this stored run.
            </p>
          )}

          {integrity.sequence.gaps.length > 0 ? (
            <div className="subsection">
              <h3>Sequence gaps</h3>
              <TableScroll label="Integrity sequence gaps">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">source</th>
                      <th scope="col">generation</th>
                      <th scope="col">missing</th>
                      <th scope="col">ranges</th>
                    </tr>
                  </thead>
                  <tbody>
                    {integrity.sequence.gaps.map((gap) => (
                      <tr key={`${gap.source_id}-${gap.generation}`}>
                        <td className="mono">{gap.source_id}</td>
                        <td className="mono">{gap.generation}</td>
                        <td className="mono">{formatCount(gap.missing_count)}</td>
                        <td className="mono small">
                          {gap.missing_ranges
                            .map((range) =>
                              range.start === range.end
                                ? String(range.start)
                                : `${range.start}–${range.end}`
                            )
                            .join(", ")}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableScroll>
            </div>
          ) : null}

          {integrity.dropped_records.notifications.length > 0 ? (
            <div className="subsection">
              <h3>Dropped-record notifications</h3>
              <TableScroll label="Dropped record notifications">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">event</th>
                      <th scope="col">source</th>
                      <th scope="col">count</th>
                      <th scope="col">reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {integrity.dropped_records.notifications.map((item) => (
                      <tr key={item.event_id}>
                        <td className="mono small">{item.event_id}</td>
                        <td className="mono">{item.source_id}</td>
                        <td className="mono">{formatCount(item.count)}</td>
                        <td className="mono small">{item.reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableScroll>
            </div>
          ) : null}
        </>
      ) : null}
    </Panel>
  );
}

const KIND_ORDER = [
  "service",
  "thread",
  "ipc_request",
  "fault_event",
  "deadline_violation",
  "fallback_event",
  "restart_event",
  "recovery_event"
];

const BULK_KINDS: Record<string, true> = {
  thread: true,
  ipc_request: true
};

const BASIS_RANK: Record<string, number> = {
  temporal_only: 0,
  rule_inferred: 1,
  confirmed: 2
};

interface LayoutNode {
  node: CausalNode;
  x: number;
  y: number;
}

function layoutNodes(graph: CausalGraph): {
  nodes: LayoutNode[];
  width: number;
  height: number;
  hidden: number;
} {
  const priority = new Map(KIND_ORDER.map((kind, index) => [kind, index]));
  const sorted = [...graph.nodes].sort((left, right) => {
    const kindDelta =
      (priority.get(left.kind) ?? KIND_ORDER.length) -
      (priority.get(right.kind) ?? KIND_ORDER.length);
    return kindDelta || left.node_id.localeCompare(right.node_id);
  });
  const important = sorted.filter((node) => !BULK_KINDS[node.kind]);
  const bulk = sorted.filter((node) => BULK_KINDS[node.kind]);
  const visible = [...important.slice(0, 40), ...bulk.slice(0, 16)];
  const groups = new Map<string, CausalNode[]>();
  for (const node of visible) {
    const group = groups.get(node.kind) ?? [];
    group.push(node);
    groups.set(node.kind, group);
  }
  const columns = [...groups.keys()].sort(
    (left, right) =>
      (priority.get(left) ?? KIND_ORDER.length) -
      (priority.get(right) ?? KIND_ORDER.length)
  );
  const columnWidth = 156;
  const rowHeight = 30;
  const maxRowsPerColumn = 8;
  const positions: LayoutNode[] = [];
  let column = 0;
  let maxRows = 0;
  columns.forEach((kind) => {
    const nodes = groups.get(kind) ?? [];
    const subcolumns = Math.max(1, Math.ceil(nodes.length / maxRowsPerColumn));
    nodes.forEach((node, index) => {
      const subcolumn = Math.floor(index / maxRowsPerColumn);
      const row = index % maxRowsPerColumn;
      maxRows = Math.max(maxRows, row + 1);
      positions.push({
        node,
        x: 14 + (column + subcolumn) * columnWidth,
        y: 28 + row * rowHeight
      });
    });
    column += subcolumns;
  });
  return {
    nodes: positions,
    width: Math.max(360, column * columnWidth + 20),
    height: Math.max(200, maxRows * rowHeight + 48),
    hidden: Math.max(0, graph.nodes.length - visible.length)
  };
}

function EvidenceIds({ ids }: { ids: string[] }) {
  if (ids.length === 0) {
    return <span className="muted small">No direct event citation.</span>;
  }
  return (
    <ul className="evidence-id-list">
      {ids.map((id) => (
        <li key={id} className="mono small">
          {id}
        </li>
      ))}
    </ul>
  );
}

export function CausalityPanel({
  causality,
  error,
  loading,
  dataMode,
  stale = false
}: {
  causality: CausalityResponse | null;
  error: unknown;
  loading: boolean;
  dataMode: DataMode | string | null | undefined;
  stale?: boolean;
}) {
  const graph = causality?.graph ?? null;
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [selectedNode, setSelectedNode] = useState<string | null>(null);

  useEffect(() => {
    setSelectedEdge(null);
    setSelectedNode(null);
  }, [graph?.run_id]);

  const layout = useMemo(
    () => (graph ? layoutNodes(graph) : null),
    [graph]
  );
  const visibleIds = useMemo(
    () => new Set((layout?.nodes ?? []).map((item) => item.node.node_id)),
    [layout]
  );
  const bulkVisibleIds = useMemo(
    () =>
      new Set(
        (layout?.nodes ?? [])
          .filter((item) => BULK_KINDS[item.node.kind])
          .map((item) => item.node.node_id)
      ),
    [layout]
  );
  const renderedEdges = useMemo(() => {
    const candidate = (graph?.edges ?? []).filter(
      (item) =>
        visibleIds.has(item.source) &&
        visibleIds.has(item.target) &&
        !(bulkVisibleIds.has(item.source) && bulkVisibleIds.has(item.target))
    );
    return [...candidate]
      .sort(
        (left, right) =>
          (BASIS_RANK[left.basis] ?? 3) - (BASIS_RANK[right.basis] ?? 3) ||
          left.edge_id.localeCompare(right.edge_id)
      )
      .slice(0, 160);
  }, [graph, layout, visibleIds, bulkVisibleIds]);
  const edgeIndex = useMemo(
    () => new Map((graph?.edges ?? []).map((edge) => [edge.edge_id, edge])),
    [graph]
  );
  const nodeIndex = useMemo(
    () => new Map((graph?.nodes ?? []).map((node) => [node.node_id, node])),
    [graph]
  );
  const edge = selectedEdge ? edgeIndex.get(selectedEdge) ?? null : null;
  const node = selectedNode ? nodeIndex.get(selectedNode) ?? null : null;

  return (
    <Panel
      title="Fault dependency graph"
      aside={
        <span className="indicator-row">
          <DataModeBadge mode={dataMode} stale={stale} />
          <Badge
            tone={
              graph?.integrity === "complete"
                ? "pass"
                : graph?.integrity === "incomplete"
                  ? "invalid"
                  : "neutral"
            }
            label={`GRAPH ${(graph?.integrity ?? "unknown").toUpperCase()}`}
          />
        </span>
      }
    >
      {loading && causality === null ? (
        <LoadingState label="Building the host-side dependency graph…" />
      ) : null}
      {error && causality === null ? <ApiErrorNotice error={error} /> : null}
      {!loading && !error && causality === null ? (
        <EmptyState title="No dependency graph">
          The host did not return a graph for this run.
        </EmptyState>
      ) : null}
      {causality && graph ? (
        <>
          <div className="facts-grid facts-grid--wide">
            <div>
              <span className="fact__label">Nodes / edges</span>
              <span className="mono">
                {formatCount(graph.summary.node_count)} /{" "}
                {formatCount(graph.summary.edge_count)}
              </span>
            </div>
            <div>
              <span className="fact__label">Confirmed</span>
              <Badge
                tone="pass"
                label={formatCount(graph.summary.counts_by_basis.confirmed ?? 0)}
              />
            </div>
            <div>
              <span className="fact__label">Rule inferred</span>
              <Badge
                tone="warn"
                label={formatCount(
                  graph.summary.counts_by_basis.rule_inferred ?? 0
                )}
              />
            </div>
            <div>
              <span className="fact__label">Temporal only</span>
              <Badge
                tone="neutral"
                label={formatCount(
                  graph.summary.counts_by_basis.temporal_only ?? 0
                )}
              />
            </div>
            <div>
              <span className="fact__label">Warnings</span>
              <span className="mono">
                {formatCount(graph.warnings.length)}
              </span>
            </div>
          </div>

          <div className="graph-legend" aria-label="Edge basis legend">
            <span>
              <span className="legend-line legend-line--confirmed" /> confirmed
            </span>
            <span>
              <span className="legend-line legend-line--rule_inferred" /> rule
              inferred
            </span>
            <span>
              <span className="legend-line legend-line--temporal_only" /> temporal
              only
            </span>
          </div>

          {layout ? (
            <div className="graph-canvas">
              <svg
                className="dependency-graph"
                viewBox={`0 0 ${layout.width} ${layout.height}`}
                role="img"
                aria-label="Fault dependency graph; select an edge in the table for evidence"
              >
                {renderedEdges.map((item) => {
                    const source = layout.nodes.find(
                      (candidate) => candidate.node.node_id === item.source
                    );
                    const target = layout.nodes.find(
                      (candidate) => candidate.node.node_id === item.target
                    );
                    if (!source || !target) {
                      return null;
                    }
                    const selected = item.edge_id === selectedEdge;
                    return (
                      <g key={`svg-${item.edge_id}`}>
                        <line
                          x1={source.x + 62}
                          y1={source.y + 10}
                          x2={target.x + 2}
                          y2={target.y + 10}
                          stroke={edgeStroke(item.basis)}
                          strokeWidth={selected ? 3.5 : 1.3}
                          strokeDasharray={
                            item.basis === "temporal_only" ? "4 3" : undefined
                          }
                          opacity={selected ? 1 : 0.55}
                        />
                        <circle
                          cx={target.x + 2}
                          cy={target.y + 10}
                          r={2.4}
                          fill={edgeStroke(item.basis)}
                          opacity={selected ? 1 : 0.7}
                        />
                      </g>
                    );
                  })}
                {layout.nodes.map((item) => {
                  const selected = item.node.node_id === selectedNode;
                  return (
                    <g
                      key={item.node.node_id}
                      role="button"
                      tabIndex={0}
                      className="graph-node"
                      onClick={() => {
                        setSelectedNode(item.node.node_id);
                        setSelectedEdge(null);
                      }}
                      onKeyDown={(event) => {
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          setSelectedNode(item.node.node_id);
                          setSelectedEdge(null);
                        }
                      }}
                    >
                      <title>
                        {item.node.label} · {item.node.kind}
                      </title>
                      <rect
                        x={item.x}
                        y={item.y}
                        width={124}
                        height={22}
                        rx={2}
                        className={selected ? "graph-node__box is-selected" : "graph-node__box"}
                      />
                      <text x={item.x + 6} y={item.y + 14} className="graph-node__text">
                        {item.node.label.length > 18
                          ? `${item.node.label.slice(0, 17)}…`
                          : item.node.label}
                      </text>
                    </g>
                  );
                })}
              </svg>
              <p className="muted small">
                Layout groups nodes by kind and does not encode time or metric
                magnitude.{" "}
                {layout.hidden > 0
                  ? `Showing ${layout.nodes.length} of ${graph.nodes.length} nodes. `
                  : "All nodes are shown. "}
                The diagram shows {renderedEdges.length} of{" "}
                {graph.edges.length} edges, prioritized by basis; the table
                below lists all edges.
              </p>
            </div>
          ) : null}

          <div className="subsection">
            <h3>Selected evidence</h3>
            {edge ? (
              <div className="graph-selection">
                <div className="indicator-row">
                  <Badge tone={basisTone(edge.basis)} label={basisLabel(edge.basis)} />
                  <span className="mono small">{edge.edge_id}</span>
                </div>
                <p>
                  <strong>
                    {edge.source} → {edge.target}
                  </strong>{" "}
                  · {edge.relation} · confidence {edge.confidence}
                </p>
                {edge.rule ? (
                  <p className="muted small">rule: {edge.rule}</p>
                ) : null}
                <p>{edge.rationale}</p>
                <EvidenceIds ids={edge.evidence.map((item) => item.event_id)} />
              </div>
            ) : node ? (
              <div className="graph-selection">
                <div className="indicator-row">
                  <Badge tone="info" label={node.kind.toUpperCase()} />
                  <span className="mono small">{node.node_id}</span>
                </div>
                <p>
                  <strong>{node.label}</strong>
                  {node.service ? ` · service ${node.service}` : ""}
                  {node.generation !== null
                    ? ` · generation ${node.generation}`
                    : ""}
                </p>
                <EvidenceIds ids={node.event_ids} />
              </div>
            ) : (
              <p className="muted small">
                Select a node in the diagram or an edge row to show its cited
                event IDs. Temporal-only edges are never presented as proven
                causality.
              </p>
            )}
          </div>

          <div className="subsection">
            <h3>Edges</h3>
            <TableScroll label="Dependency graph edges">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col">source → target</th>
                    <th scope="col">relation</th>
                    <th scope="col">basis</th>
                    <th scope="col">confidence</th>
                    <th scope="col">evidence</th>
                  </tr>
                </thead>
                <tbody>
                  {graph.edges.slice(0, 200).map((item) => (
                    <tr
                      key={item.edge_id}
                      className={item.edge_id === selectedEdge ? "is-selected" : ""}
                      onClick={() => {
                        setSelectedEdge(item.edge_id);
                        setSelectedNode(null);
                      }}
                    >
                      <td className="mono small">
                        <button
                          type="button"
                          className="link-button"
                          onClick={() => {
                            setSelectedEdge(item.edge_id);
                            setSelectedNode(null);
                          }}
                        >
                          {shortHash(item.source, 26)} → {shortHash(item.target, 26)}
                        </button>
                      </td>
                      <td className="mono small">{item.relation}</td>
                      <td>
                        <Badge tone={basisTone(item.basis)} label={basisLabel(item.basis)} />
                      </td>
                      <td className="mono small">{item.confidence}</td>
                      <td className="mono small">
                        {item.evidence.length > 0
                          ? item.evidence.map((ref) => ref.event_id).join(", ")
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableScroll>
            {graph.edges.length > 200 ? (
              <p className="muted small">
                Showing the first 200 of {formatCount(graph.edges.length)} edges.
                The API keeps the full deterministic graph.
              </p>
            ) : null}
          </div>

          {graph.warnings.length > 0 ? (
            <div className="subsection">
              <h3>Graph warnings</h3>
              <ul className="reason-list">
                {graph.warnings.map((warning, index) => (
                  <li key={`${warning.code}-${index}`}>
                    <Badge tone="warn" label={warning.code} />{" "}
                    <span className="mono small">{warning.message}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      ) : null}
    </Panel>
  );
}

export function DiagnosisPanel({
  diagnosis,
  error,
  loading,
  dataMode,
  stale = false
}: {
  diagnosis: DiagnosisResponse | null;
  error: unknown;
  loading: boolean;
  dataMode: DataMode | string | null | undefined;
  stale?: boolean;
}) {
  const value = diagnosis?.diagnosis ?? null;
  const provenance = value?.provenance ?? "";
  const llm = provenance.startsWith("llm:");
  return (
    <Panel
      title="Diagnosis"
      aside={
        <span className="indicator-row">
          <DataModeBadge mode={dataMode} stale={stale} />
          <Badge tone="warn" label="ADVISORY" />
          {value ? (
            <Badge
              tone={llm ? "pass" : "info"}
              label={llm ? `LLM · ${provenance.slice(4)}` : "RULE BASED"}
            />
          ) : null}
        </span>
      }
    >
      {loading && diagnosis === null ? (
        <LoadingState label="Reading advisory diagnosis…" />
      ) : null}
      {error && diagnosis === null ? <ApiErrorNotice error={error} /> : null}
      {!loading && !error && diagnosis === null ? (
        <EmptyState title="No diagnosis available">
          The host did not return a diagnosis document. Nothing is inferred.
        </EmptyState>
      ) : null}
      {diagnosis && value ? (
        <>
          <div className="diagnosis-grid">
            <div>
              <span className="fact__label">Provenance</span>
              <Badge
                tone={llm ? "pass" : "info"}
                label={llm ? provenance.toUpperCase() : "RULE_BASED"}
              />
            </div>
            <div>
              <span className="fact__label">Confidence</span>
              <span className="mono">
                {value.confidence.level} ({value.confidence.score})
              </span>
            </div>
            <div>
              <span className="fact__label">Provider</span>
              <span className="mono">
                {diagnosis.provider.external_enabled
                  ? "explicit external"
                  : "disabled · rule-based only"}
              </span>
            </div>
            <div>
              <span className="fact__label">Affected components</span>
              <span className="mono">
                {value.affected_components.join(", ") || "—"}
              </span>
            </div>
          </div>
          {value.provider_error ? (
            <p className="muted small">
              Provider fallback: <span className="mono">{value.provider_error}</span>
            </p>
          ) : null}
          <div className="subsection">
            <h3>Probable root cause</h3>
            <p>{value.probable_root_cause}</p>
            <h3>Recovery explanation</h3>
            <p>{value.recovery_explanation}</p>
          </div>
          <div className="subsection">
            <h3>Supporting evidence</h3>
            {value.supporting_evidence.length === 0 ? (
              <p className="muted small">No cited events.</p>
            ) : (
              <TableScroll label="Diagnosis evidence references">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th scope="col">event_id</th>
                      <th scope="col">source</th>
                      <th scope="col">kind</th>
                      <th scope="col">seq</th>
                    </tr>
                  </thead>
                  <tbody>
                    {value.supporting_evidence.map((item) => (
                      <tr key={item.event_id}>
                        <td className="mono small">{item.event_id}</td>
                        <td className="mono small">
                          {String(item.source_id ?? "—")}
                        </td>
                        <td className="mono small">{String(item.kind ?? "—")}</td>
                        <td className="mono small">
                          {item.seq === undefined ? "—" : String(item.seq)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableScroll>
            )}
          </div>
          {value.uncertainty.length > 0 ? (
            <div className="subsection">
              <h3>Uncertainty</h3>
              <ul className="reason-list">
                {value.uncertainty.map((item, index) => (
                  <li key={`${item}-${index}`}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {value.limitations.length > 0 ? (
            <div className="subsection">
              <h3>Limitations</h3>
              <ul className="reason-list">
                {value.limitations.map((item, index) => (
                  <li key={`${item}-${index}`}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {value.recommended_actions.length > 0 ? (
            <div className="subsection">
              <h3>Recommended actions</h3>
              <ul className="reason-list">
                {value.recommended_actions.map((item, index) => (
                  <li key={`${item}-${index}`}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      ) : null}
    </Panel>
  );
}

function claimStatusTone(status: string): Tone {
  if (status === "verified") {
    return "pass";
  }
  if (status === "partially_verified") {
    return "warn";
  }
  return "invalid";
}

function claimStatusLabel(status: string): string {
  if (status === "verified") {
    return "CITATIONS VERIFIED";
  }
  if (status === "partially_verified") {
    return "PARTIAL CITATIONS";
  }
  return "UNVERIFIED";
}

function LlmClaimBlock({
  title,
  claim
}: {
  title: string;
  claim: LlmClaim;
}) {
  return (
    <div className="subsection">
      <h3>
        {title}{" "}
        <Badge tone={claimStatusTone(claim.status)} label={claimStatusLabel(claim.status)} />
      </h3>
      <p>{claim.text}</p>
      {claim.event_ids.length === 0 ? (
        <p className="muted small">No event ids cited for this claim.</p>
      ) : (
        <ul className="evidence-id-list mono small">
          {claim.event_ids.map((eventId) => {
            const unknown = claim.unverified_event_ids.includes(eventId);
            return (
              <li key={eventId}>
                {eventId}{" "}
                <Badge
                  tone={unknown ? "invalid" : "pass"}
                  label={unknown ? "UNKNOWN ID" : "VERIFIED"}
                />
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function LlmDiagnosisPanel({
  llm,
  dataMode,
  stale = false
}: {
  llm: LlmDiagnosisEnvelope | null | undefined;
  dataMode: DataMode | string | null | undefined;
  stale?: boolean;
}) {
  if (!llm || (!llm.enabled && llm.status !== "llm_unavailable")) {
    return null;
  }
  const value = llm.diagnosis ?? null;
  const check = llm.validation?.citation_check;
  return (
    <Panel
      title="LLM diagnosis"
      aside={
        <span className="indicator-row">
          <DataModeBadge mode={dataMode} stale={stale} />
          <Badge tone="warn" label="ADVISORY" />
          <Badge tone={llm.available ? "pass" : "invalid"} label="LLM" />
          {llm.model ? <span className="mono small">{llm.model}</span> : null}
        </span>
      }
      >
      {!llm.available ? (
        <>
          <p className="muted small">
            LLM diagnosis is unavailable for this request. The rule-based
            diagnosis remains authoritative.
          </p>
          <div className="diagnosis-grid">
            <div>
              <span className="fact__label">Status</span>
              <span className="mono">{llm.status}</span>
            </div>
            <div>
              <span className="fact__label">Reason</span>
              <span className="mono small">
                {llm.reason ?? "no reason was recorded"}
              </span>
            </div>
            {llm.code ? (
              <div>
                <span className="fact__label">Code</span>
                <span className="mono">{llm.code}</span>
              </div>
            ) : null}
          </div>
        </>
      ) : null}
      {llm.available && value ? (
        <>
          <div className="diagnosis-grid">
            <div>
              <span className="fact__label">Provider</span>
              <span className="mono">{llm.provider}</span>
            </div>
            <div>
              <span className="fact__label">Model</span>
              <span className="mono">{llm.model ?? "—"}</span>
            </div>
            <div>
              <span className="fact__label">Response id</span>
              <span className="mono small">{llm.response_id ?? "—"}</span>
            </div>
            <div>
              <span className="fact__label">Confidence</span>
              <span className="mono">
                {value.confidence.level} ({value.confidence.score})
                {value.confidence.capped ? (
                  <>
                    {" "}
                    <Badge tone="warn" label="CAPPED" />
                  </>
                ) : null}
              </span>
            </div>
            <div>
              <span className="fact__label">Tokens</span>
              <span className="mono small">
                prompt {llm.usage?.prompt_tokens ?? "—"} · completion{" "}
                {llm.usage?.completion_tokens ?? "—"} · total{" "}
                {llm.usage?.total_tokens ?? "—"}
              </span>
            </div>
            <div>
              <span className="fact__label">Latency</span>
              <span className="mono small">
                {llm.latency_ms === null || llm.latency_ms === undefined
                  ? "—"
                  : `${llm.latency_ms} ms`}
              </span>
            </div>
            <div>
              <span className="fact__label">Prompt SHA-256</span>
              <span className="mono small">
                {llm.prompt_sha256 ? shortHash(llm.prompt_sha256, 20) : "—"}
              </span>
            </div>
            <div>
              <span className="fact__label">Citations</span>
              <span className="mono small">
                {check?.verified_event_ids ?? 0} verified ·{" "}
                {check?.unverified_event_ids ?? 0} unknown
              </span>
            </div>
          </div>
          {value.confidence.capped && value.confidence.cap_reason ? (
            <p className="muted small">
              Confidence capped: {value.confidence.cap_reason}
            </p>
          ) : null}
          <LlmClaimBlock title="Probable root cause" claim={value.root_cause} />
          <LlmClaimBlock
            title="Recovery explanation"
            claim={value.recovery_explanation}
          />
          {value.claims.length > 0 ? (
            <div className="subsection">
              <h3>Claims</h3>
              {value.claims.map((claim, index) => (
                <LlmClaimBlock
                  key={`${claim.text}-${index}`}
                  title={`Claim ${index + 1}`}
                  claim={claim}
                />
              ))}
            </div>
          ) : null}
          {value.affected_components.length > 0 ? (
            <div className="subsection">
              <h3>Affected components</h3>
              <p className="mono small">
                {value.affected_components.join(", ")}
              </p>
            </div>
          ) : null}
          {value.recommended_actions.length > 0 ? (
            <div className="subsection">
              <h3>Recommended actions</h3>
              <ul className="reason-list">
                {value.recommended_actions.map((item, index) => (
                  <li key={`${item}-${index}`}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {value.uncertainty.length > 0 ? (
            <div className="subsection">
              <h3>Uncertainty</h3>
              <ul className="reason-list">
                {value.uncertainty.map((item, index) => (
                  <li key={`${item}-${index}`}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {value.missing_evidence.length > 0 ? (
            <div className="subsection">
              <h3>Missing evidence</h3>
              <ul className="reason-list">
                {value.missing_evidence.map((item, index) => (
                  <li key={`${item}-${index}`}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {check && (check.rejected_event_ids?.length ?? 0) > 0 ? (
            <div className="subsection">
              <h3>Rejected citations</h3>
              <p className="muted small">
                These ids were cited by the model but do not exist in this
                run&apos;s stored event stream.
              </p>
              <ul className="evidence-id-list mono small">
                {check.rejected_event_ids?.map((eventId) => (
                  <li key={eventId}>{eventId}</li>
                ))}
              </ul>
            </div>
          ) : null}
          <p className="muted small">
            Advisory model output only. It runs outside the control path,
            cannot start runs or inject faults, and never changes the stored
            verdict. The rule-based diagnosis above remains authoritative.
          </p>
        </>
      ) : null}
    </Panel>
  );
}

export function DiagnosisPanels({
  diagnosis,
  error,
  loading,
  dataMode,
  stale = false
}: {
  diagnosis: DiagnosisResponse | null;
  error: unknown;
  loading: boolean;
  dataMode: DataMode | string | null | undefined;
  stale?: boolean;
}) {
  const llm = diagnosis?.llm_diagnosis ?? null;
  const showLlm = Boolean(
    llm && (llm.enabled || llm.status === "llm_unavailable")
  );
  return (
    <div className={showLlm ? "diagnosis-panels" : undefined}>
      <DiagnosisPanel
        diagnosis={diagnosis}
        error={error}
        loading={loading}
        dataMode={dataMode}
        stale={stale}
      />
      {showLlm ? (
        <LlmDiagnosisPanel llm={llm} dataMode={dataMode} stale={stale} />
      ) : null}
    </div>
  );
}
