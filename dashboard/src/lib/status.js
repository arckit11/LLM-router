// What the dashboard can currently say about its data source, so that demo or
// missing data is never mistaken for the real thing.

const LIVE = { mode: 'live' };

let status = LIVE;
let failures = new Map(); // endpoint -> message, for HTTP errors
const listeners = new Set();

function publish(next) {
  if (next.mode === status.mode && next.detail === status.detail) return;
  status = next;
  listeners.forEach((listener) => listener());
}

function current() {
  const [detail] = failures.values();
  return detail ? { mode: 'error', detail } : LIVE;
}

export function reportSuccess(endpoint) {
  failures.delete(endpoint);
  publish(current());
}

export function reportHttpError(endpoint, message) {
  failures.set(endpoint, message);
  publish(current());
}

export function reportUnreachable(demo) {
  failures = new Map();
  publish({ mode: demo ? 'demo' : 'unreachable' });
}

export function reportUnauthorized() {
  publish({ mode: 'unauthorized' });
}

export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export const getStatus = () => status;
export const getServerStatus = () => LIVE;
