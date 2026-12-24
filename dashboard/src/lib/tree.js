// Arrange a trace's spans as a call tree with positions on a shared time axis.

// `created_at` is when a call finished, so it started `latency_ms` before.
const endOf = (span) => new Date(span.created_at || span.timestamp).getTime();
const startOf = (span) => endOf(span) - (span.latency_ms || 0);

export function layoutTrace(spans) {
  if (spans.length === 0) return { rows: [], duration: 0, startedAt: null };

  const byId = new Map(spans.map((span) => [span.span_id, span]));
  const children = new Map();
  const roots = [];
  for (const span of spans) {
    // A span whose parent hasn't arrived (yet) is shown at the top level.
    if (span.parent_span_id && byId.has(span.parent_span_id)) {
      if (!children.has(span.parent_span_id)) children.set(span.parent_span_id, []);
      children.get(span.parent_span_id).push(span);
    } else {
      roots.push(span);
    }
  }

  const startedAt = Math.min(...spans.map(startOf));
  const duration = Math.max(...spans.map(endOf)) - startedAt;
  const scale = Math.max(duration, 1);
  const byStart = (a, b) => startOf(a) - startOf(b);

  const rows = [];
  const seen = new Set();
  const visit = (span, depth) => {
    if (seen.has(span)) return;
    seen.add(span);
    rows.push({
      span,
      depth,
      left: ((startOf(span) - startedAt) / scale) * 100,
      width: ((span.latency_ms || 0) / scale) * 100,
    });
    (children.get(span.span_id) || []).sort(byStart).forEach((child) => visit(child, depth + 1));
  };
  roots.sort(byStart).forEach((root) => visit(root, 0));
  return { rows, duration, startedAt };
}
