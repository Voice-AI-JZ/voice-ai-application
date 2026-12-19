import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useAuth } from "../auth/AuthContext";
import { apiFetch } from "../lib/api";
import { WS_BASE_URL } from "../lib/config";
import { RealtimeContext, type RealtimeEvent, type RealtimeHandler, type RealtimeStatus } from "./RealtimeContext";

const HEARTBEAT_MS = 15_000;
const MAX_BACKOFF_MS = 30_000;

/**
 * Delay before reconnect attempt `attempt` (0-based): exponential, capped, with "equal jitter" (half fixed, half
 * random) so that every browser disconnected by the same API rollout does not reconnect in the same instant.
 */
export function reconnectDelay(attempt: number, random: () => number = Math.random): number {
  const ceiling = Math.min(MAX_BACKOFF_MS, 1000 * 2 ** attempt);
  return Math.round(ceiling / 2 + random() * (ceiling / 2));
}

/**
 * One authenticated WebSocket per signed-in business owner or receptionist.
 * Obtains a single-use ticket, heartbeats every 15 s and reconnects with jittered exponential backoff. Pub/sub
 * events sent while the socket was down are not replayed, so after a reconnect it dispatches `connection.resumed`
 * and subscribers re-fetch their state from the API.
 */
export function RealtimeProvider({ children }: { children: ReactNode }) {
  const { user, token } = useAuth();
  const [status, setStatus] = useState<RealtimeStatus>("offline");
  const handlers = useRef(new Map<string, Set<RealtimeHandler>>());

  const subscribe = useCallback((type: string, handler: RealtimeHandler) => {
    const set = handlers.current.get(type) ?? new Set<RealtimeHandler>();
    set.add(handler);
    handlers.current.set(type, set);
    return () => {
      set.delete(handler);
    };
  }, []);

  const enabled = Boolean(token && user && (user.role === "business" || user.role === "receptionist"));

  useEffect(() => {
    if (!enabled) {
      setStatus("offline");
      return;
    }
    let socket: WebSocket | null = null;
    let heartbeat: ReturnType<typeof setInterval> | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let attempt = 0;
    let stopped = false;
    let wasReady = false; // a previous socket reached connection.ready: the next ready is a resume

    const dispatch = (event: RealtimeEvent) => {
      for (const key of [event.type, "*"]) {
        handlers.current.get(key)?.forEach((h) => {
          try {
            h(event);
          } catch (err) {
            console.error("realtime handler failed", err);
          }
        });
      }
    };

    const scheduleReconnect = () => {
      if (stopped) return;
      const delay = reconnectDelay(attempt);
      attempt += 1;
      retryTimer = setTimeout(connect, delay);
    };

    async function connect() {
      if (stopped) return;
      setStatus("connecting");
      let ticket: string;
      try {
        ({ ticket } = await apiFetch<{ ticket: string }>("/api/realtime/ticket", { method: "POST" }));
      } catch {
        setStatus("offline");
        scheduleReconnect();
        return;
      }
      if (stopped) return;
      socket = new WebSocket(`${WS_BASE_URL}/ws?ticket=${encodeURIComponent(ticket)}`);
      socket.onopen = () => {
        heartbeat = setInterval(() => {
          if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: "heartbeat" }));
        }, HEARTBEAT_MS);
      };
      socket.onmessage = (msg) => {
        let event: RealtimeEvent;
        try {
          event = JSON.parse(msg.data as string);
        } catch {
          return;
        }
        if (event.type === "connection.ready") {
          attempt = 0;
          setStatus("online");
        }
        dispatch(event);
        if (event.type === "connection.ready") {
          if (wasReady) dispatch({ type: "connection.resumed" });
          wasReady = true;
        }
      };
      socket.onclose = () => {
        clearInterval(heartbeat);
        socket = null;
        setStatus("offline");
        dispatch({ type: "connection.closed" });
        scheduleReconnect();
      };
    }

    void connect();
    return () => {
      stopped = true;
      clearTimeout(retryTimer);
      clearInterval(heartbeat);
      socket?.close(1000);
    };
  }, [enabled, token]);

  const value = useMemo(() => ({ status, subscribe }), [status, subscribe]);
  return <RealtimeContext.Provider value={value}>{children}</RealtimeContext.Provider>;
}

export function ConnectionIndicator({ status }: { status: RealtimeStatus }) {
  const label = status === "online" ? "Online" : status === "connecting" ? "Connecting…" : "Offline";
  const color = status === "online" ? "bg-emerald-500" : status === "connecting" ? "bg-amber-400" : "bg-slate-400";
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-100 px-2.5 py-1 text-xs font-medium text-slate-700" data-testid="connection-indicator">
      <span className={`h-2 w-2 rounded-full ${color}`} aria-hidden="true" />
      {label}
    </span>
  );
}
