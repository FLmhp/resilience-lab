export type Route =
  | { name: "runs" }
  | { name: "scenarios" }
  | { name: "compare"; comparisonId: string | null }
  | { name: "capabilities" }
  | { name: "batches" }
  | { name: "benchmarks" }
  | { name: "run"; runId: string }
  | { name: "report"; runId: string }
  | { name: "not-found"; path: string };

const UUID_PATH =
  /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

export function parseRoute(hash: string): Route {
  const raw = hash.replace(/^#/, "") || "/runs";
  const path = raw.split("?")[0] || "/runs";
  const parts = path.split("/").filter(Boolean);

  if (parts.length === 0) {
    return { name: "runs" };
  }
  if (parts.length === 1 && parts[0] === "runs") {
    return { name: "runs" };
  }
  if (parts.length === 1 && parts[0] === "scenarios") {
    return { name: "scenarios" };
  }
  if (parts.length === 1 && parts[0] === "capabilities") {
    return { name: "capabilities" };
  }
  if (parts.length === 1 && parts[0] === "batches") {
    return { name: "batches" };
  }
  if (parts.length === 1 && parts[0] === "benchmarks") {
    return { name: "benchmarks" };
  }
  if (parts.length === 2 && parts[0] === "runs") {
    return UUID_PATH.test(parts[1] ?? "")
      ? { name: "run", runId: parts[1]! }
      : { name: "not-found", path };
  }
  if (parts.length === 2 && parts[0] === "reports") {
    return UUID_PATH.test(parts[1] ?? "")
      ? { name: "report", runId: parts[1]! }
      : { name: "not-found", path };
  }
  if (parts.length === 1 && parts[0] === "compare") {
    return { name: "compare", comparisonId: null };
  }
  if (parts.length === 2 && parts[0] === "compare") {
    return UUID_PATH.test(parts[1] ?? "")
      ? { name: "compare", comparisonId: parts[1]! }
      : { name: "not-found", path };
  }
  return { name: "not-found", path };
}

export function hrefForRoute(route: Route): string {
  switch (route.name) {
    case "runs":
      return "#/runs";
    case "scenarios":
      return "#/scenarios";
    case "capabilities":
      return "#/capabilities";
    case "batches":
      return "#/batches";
    case "benchmarks":
      return "#/benchmarks";
    case "run":
      return `#/runs/${route.runId}`;
    case "report":
      return `#/reports/${route.runId}`;
    case "compare":
      return route.comparisonId
        ? `#/compare/${route.comparisonId}`
        : "#/compare";
    case "not-found":
      return `#${route.path}`;
  }
}

export function navigate(route: Route): void {
  window.location.hash = hrefForRoute(route);
}
