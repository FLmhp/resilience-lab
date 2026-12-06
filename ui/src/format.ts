const decimalFormatter = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 20
});

export function formatMicros(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return `${decimalFormatter.format(value)} µs`;
}

export function formatRelativeMicros(
  monoUs: number | null | undefined,
  startUs: number | null | undefined
): string {
  if (monoUs === null || monoUs === undefined || !Number.isFinite(monoUs)) {
    return "—";
  }
  if (startUs === null || startUs === undefined || !Number.isFinite(startUs)) {
    return `${formatMicros(monoUs)} (absolute)`;
  }
  const delta = monoUs - startUs;
  const sign = delta < 0 ? "−" : "+";
  return `${sign}${formatMicros(Math.abs(delta))}`;
}

export function formatScalar(value: unknown): string {
  if (value === null || value === undefined || value === "") {
    return "—";
  }
  if (typeof value === "number") {
    return String(value);
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  return String(value);
}

export function formatTimestamp(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(
    date.getDate()
  )} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(
    date.getSeconds()
  )}`;
}

export function formatDateTimeTitle(value: string | null | undefined): string {
  return value || "not recorded";
}

export function shortHash(hash: string | null | undefined, length = 12): string {
  if (!hash) {
    return "—";
  }
  return hash.length <= length ? hash : `${hash.slice(0, length)}…`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) {
    return "—";
  }
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KiB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return decimalFormatter.format(value);
}

export function formatRange(
  min: string | number | null | undefined,
  max: string | number | null | undefined
): string {
  if (
    min === null ||
    min === undefined ||
    max === null ||
    max === undefined
  ) {
    return "—";
  }
  return `${formatScalar(min)} – ${formatScalar(max)}`;
}
