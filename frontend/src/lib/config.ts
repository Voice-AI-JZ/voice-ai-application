/**
 * Where the API and the WebSocket live.
 *
 * Deployed (Kubernetes): the frontend and the API share one origin behind the load balancer (`/api`, `/ws`, `/webhooks`
 * go to FastAPI, everything else to this SPA), so the built bundle uses relative URLs and needs no per-environment
 * build. Non-secret runtime settings come from `/runtime-config.js` (a ConfigMap in the cluster; `public/` default
 * locally), which sets `window.__VOICEAI_CONFIG__` before the bundle runs.
 *
 * Local development: `.env.development` points the Vite dev server at the API on another port.
 */
export interface RuntimeConfig {
  /** Absolute API origin; empty or absent = same origin. */
  apiBaseUrl?: string;
  /** Absolute WebSocket origin (ws:// or wss://); absent = derived from the API origin or the page. */
  wsBaseUrl?: string;
  /** Environment label shown nowhere sensitive (dev, qa, staging, production). */
  environment?: string;
  /** Release identifier of the deployed frontend image. */
  release?: string;
}

declare global {
  interface Window {
    __VOICEAI_CONFIG__?: RuntimeConfig;
  }
}

const env = import.meta.env;

function trimSlash(url: string): string {
  return url.replace(/\/$/, "");
}

/** Pure resolution logic, exported for tests. */
export function resolveUrls(
  runtime: RuntimeConfig,
  buildEnv: { VITE_API_BASE_URL?: string; VITE_WS_BASE_URL?: string },
  location: { protocol: string; host: string },
): { apiBaseUrl: string; wsBaseUrl: string } {
  const apiBaseUrl = trimSlash(runtime.apiBaseUrl || buildEnv.VITE_API_BASE_URL || "");
  const explicitWs = runtime.wsBaseUrl || buildEnv.VITE_WS_BASE_URL;
  let wsBaseUrl: string;
  if (explicitWs) wsBaseUrl = explicitWs;
  else if (apiBaseUrl) wsBaseUrl = apiBaseUrl.replace(/^http/, "ws");
  else wsBaseUrl = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}`;
  return { apiBaseUrl, wsBaseUrl: trimSlash(wsBaseUrl) };
}

export const RUNTIME_CONFIG: RuntimeConfig = (typeof window !== "undefined" && window.__VOICEAI_CONFIG__) || {};

const resolved = resolveUrls(
  RUNTIME_CONFIG,
  { VITE_API_BASE_URL: env.VITE_API_BASE_URL, VITE_WS_BASE_URL: env.VITE_WS_BASE_URL },
  typeof window !== "undefined" ? window.location : { protocol: "http:", host: "localhost" },
);

/** API origin; "" means same origin (requests go to `/api/...` on the page's host). */
export const API_BASE_URL: string = resolved.apiBaseUrl;

/** WebSocket origin, e.g. `wss://app.example.com`. */
export const WS_BASE_URL: string = resolved.wsBaseUrl;
