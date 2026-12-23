/**
 * LendFlow API client.
 * All calls proxy through Next.js rewrites -> FastAPI backend.
 * Falls back gracefully if backend is unavailable.
 */

const API_BASE = '/api/backend';

export async function apiPost(path, body, extraHeaders = {}) {
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...extraHeaders },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(`API error: ${res.status}`);
    return await res.json();
  } catch (err) {
    console.warn(`[LendFlow API] POST ${path} failed:`, err.message);
    return null;
  }
}

export async function apiGet(path) {
  try {
    const res = await fetch(`${API_BASE}${path}`);
    if (!res.ok) throw new Error(`API error: ${res.status}`);
    return await res.json();
  } catch (err) {
    console.warn(`[LendFlow API] GET ${path} failed:`, err.message);
    return null;
  }
}

/** Error with the HTTP status preserved for callers that need recovery logic. */
export class ApiError extends Error {
  constructor(status, message, options) {
    super(message, options);
    this.name = 'ApiError';
    this.status = status;
  }
}

/**
 * GET variant for flows that must distinguish a missing resource (404) from a
 * transient network/server failure. Existing apiGet callers keep their
 * null-on-error behavior; this variant throws ApiError instead.
 */
export async function apiGetOrThrow(path) {
  let res;
  try {
    res = await fetch(`${API_BASE}${path}`);
  } catch (err) {
    throw new ApiError(0, `Network error during GET ${path}: ${err.message}`, { cause: err });
  }

  if (!res.ok) {
    throw new ApiError(res.status, `API error: ${res.status}`);
  }
  return res.json();
}

export async function apiUpload(path, file, fields = {}) {
  try {
    const formData = new FormData();
    formData.append('file', file);
    Object.entries(fields).forEach(([k, v]) => formData.append(k, v));

    const res = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      body: formData,
    });
    if (!res.ok) throw new Error(`Upload error: ${res.status}`);
    return await res.json();
  } catch (err) {
    console.warn(`[LendFlow API] Upload ${path} failed:`, err.message);
    return null;
  }
}

/**
 * WebSocket client with automatic reconnection.
 * Connects directly to the backend (Next.js rewrites don't support WS upgrade).
 *
 * URL resolution order:
 * 1. NEXT_PUBLIC_WS_BASE env var (explicit override)
 * 2. NEXT_PUBLIC_BACKEND_URL converted to ws:// (if it's not localhost)
 * 3. Browser origin (for K8s ingress — browser uses the same host as HTTP)
 * 4. localhost:8000 fallback (local dev only)
 */
function deriveWsBase() {
  // Explicit WS base takes priority
  if (process.env.NEXT_PUBLIC_WS_BASE) return process.env.NEXT_PUBLIC_WS_BASE;

  const backendUrl = process.env.NEXT_PUBLIC_BACKEND_URL;

  // If backend URL is non-localhost (e.g., Docker Compose hostname), use it directly
  if (backendUrl && !backendUrl.includes('localhost') && !backendUrl.includes('127.0.0.1')) {
    return backendUrl.replace(/^http/, 'ws').replace(/\/$/, '') + '/api';
  }

  if (typeof window !== 'undefined') {
    const isLocalDev = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1';
    if (isLocalDev) {
      // Local dev: connect directly to backend (next dev doesn't proxy WS)
      return 'ws://localhost:8000/api';
    }
    // K8s / deployed: route WS through the custom server (server.mjs)
    // which proxies /api/backend/* WS upgrades to the backend sidecar
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}/api/backend`;
  }

  return 'ws://localhost:8000/api';
}
const WS_BASE = deriveWsBase();

export function apiWebSocket(path, { onMessage, onError, onClose, reconnect = true, maxRetries = 5 } = {}) {
  let ws = null;
  let retries = 0;
  let closed = false;
  let pingInterval = null;

  function connect() {
    if (closed) return;

    try {
      ws = new WebSocket(`${WS_BASE}${path}`);
    } catch (err) {
      console.warn('[LendFlow WS] Failed to create WebSocket:', err.message);
      if (onError) onError(err);
      return;
    }

    ws.onopen = () => {
      console.info(`[LendFlow WS] Connected: ${path}`);
      retries = 0;
      // Clear any stale interval from prior connection
      if (pingInterval) clearInterval(pingInterval);
      // Keepalive ping every 30s
      pingInterval = setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send('ping');
        }
      }, 30000);
    };

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data.type === 'pong') return; // Ignore keepalive responses
        if (data.type === 'error') {
          console.warn('[LendFlow WS] Server error:', data.message);
          if (onError) onError(new Error(data.message));
          return;
        }
        if (onMessage) onMessage(data);
      } catch (err) {
        console.warn('[LendFlow WS] Parse error:', err);
      }
    };

    ws.onclose = (event) => {
      if (pingInterval) clearInterval(pingInterval);
      pingInterval = null;

      if (closed) return;
      console.info(`[LendFlow WS] Closed (code ${event.code}): ${path}`);
      if (onClose) onClose(event);

      // Reconnect with exponential backoff
      if (reconnect && retries < maxRetries && event.code !== 1000) {
        retries++;
        const delay = Math.min(1000 * Math.pow(2, retries - 1), 30000);
        console.info(`[LendFlow WS] Reconnecting in ${delay}ms (attempt ${retries}/${maxRetries})`);
        setTimeout(connect, delay);
      }
    };

    ws.onerror = (err) => {
      console.warn('[LendFlow WS] Connection error:', err);
      // onclose will fire after this
    };
  }

  connect();

  // Return a handle for cleanup
  return {
    close() {
      closed = true;
      if (pingInterval) clearInterval(pingInterval);
      if (ws && ws.readyState !== WebSocket.CLOSED) {
        ws.close(1000);
      }
    },
    send(msg) {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(typeof msg === 'string' ? msg : JSON.stringify(msg));
      }
    },
  };
}

/**
 * Server-Sent Events client.
 *
 * Signature (new):   apiSSE(path, onEvent, { onConnect, onError, onClose, maxRetries, autoCloseOn })
 * Signature (legacy): apiSSE(path, onEvent, onErrorFn, { maxRetries })
 *
 * - `autoCloseOn` is the list of event `type` values that cause the stream to close
 *   after delivery. Defaults to ['complete', 'error']. NOTE: `hitl_waiting` is NOT
 *   in the default list — the activity stream must stay open through HITL so the
 *   Activity Log continues to receive events while the officer is reviewing.
 * - `onConnect` is called once when the first event (any event) arrives.
 * - `onClose` is called when the stream gives up retrying.
 */
export function apiSSE(path, onEvent, onErrorOrOpts, legacyOpts = {}) {
  const isOptsObj = onErrorOrOpts && typeof onErrorOrOpts === 'object';
  const onError = typeof onErrorOrOpts === 'function' ? onErrorOrOpts : (isOptsObj ? onErrorOrOpts.onError : null);
  const onConnect = isOptsObj ? onErrorOrOpts.onConnect : null;
  const onClose = isOptsObj ? onErrorOrOpts.onClose : null;
  const maxRetries = (isOptsObj ? onErrorOrOpts.maxRetries : null) ?? legacyOpts.maxRetries ?? 5;
  const autoCloseOn = new Set(
    (isOptsObj && onErrorOrOpts.autoCloseOn) || ['complete', 'error']
  );

  const url = `${API_BASE}${path}`;
  let source = null;
  let lastEventId = null;
  let retries = 0;
  let closed = false;
  let connected = false;

  function connect() {
    if (closed) return;
    const connectUrl = lastEventId ? `${url}${url.includes('?') ? '&' : '?'}after=${encodeURIComponent(lastEventId)}` : url;
    source = new EventSource(connectUrl);

    source.onopen = () => {
      // Reset retry count on successful open; onConnect fires on first message below
      retries = 0;
    };

    source.onmessage = (event) => {
      retries = 0;
      if (event.lastEventId) lastEventId = event.lastEventId;
      if (!connected) {
        connected = true;
        if (onConnect) { try { onConnect(); } catch (_) {} }
      }
      try {
        const data = JSON.parse(event.data);
        onEvent(data);
        if (data?.type && autoCloseOn.has(data.type)) {
          closed = true;
          source.close();
        }
      } catch (err) {
        console.warn('[LendFlow SSE] Parse error:', err);
      }
    };

    source.onerror = (err) => {
      console.warn('[LendFlow SSE] Connection error:', err);
      const readyState = source.readyState;
      source.close();
      if (closed) { if (onClose) onClose(); return; }
      // readyState CLOSED before our close() means the connection was rejected or dropped;
      // surface the error but also retry (the activity stream needs to survive transient
      // failures like a brief backend restart). Only give up after maxRetries.
      if (onError) { try { onError(err); } catch (_) {} }
      if (retries < maxRetries) {
        retries++;
        // Longer backoff when the server actively closed — likely 4xx or cold backend.
        const base = readyState === EventSource.CLOSED ? 2000 : 1000;
        const delay = Math.min(base * Math.pow(2, retries - 1), 15000);
        console.info(`[LendFlow SSE] Reconnecting in ${delay}ms (attempt ${retries}/${maxRetries})`);
        setTimeout(connect, delay);
      } else {
        closed = true;
        if (onClose) { try { onClose(); } catch (_) {} }
      }
    };
  }

  connect();

  return {
    close() {
      closed = true;
      if (source) source.close();
    },
  };
}
