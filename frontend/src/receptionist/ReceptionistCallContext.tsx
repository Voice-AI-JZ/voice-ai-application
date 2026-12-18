import { LiveKitRoom, RoomAudioRenderer, useConnectionState, useLocalParticipant } from "@livekit/components-react";
import { ConnectionState } from "livekit-client";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { ApiError, apiFetch } from "../lib/api";
import { useRealtimeEvent } from "../realtime/useRealtimeEvent";

export interface TranscriptEntry {
  seq: number;
  speaker: "customer" | "agent" | "receptionist" | "system";
  text: string;
  language: string | null;
  created_at: string;
}

export interface CallContextData {
  call_id: string;
  business_id: string;
  business_name: string;
  state: string;
  handoff_id: string | null;
  room_name: string;
  customer_phone_number: string;
  preferred_language: string | null;
  customer_name: string | null;
  customer_email: string | null;
  customer_phone: string | null;
  customer_concern: string | null;
  handoff_reason: string | null;
  started_at: string;
  transcript: TranscriptEntry[];
}

export interface Offer {
  call_id: string;
  handoff_id: string;
  business_id: string;
  business_name: string;
  preferred_language: string | null;
  customer_concern: string | null;
  reason: string | null;
  customer_phone_number?: string | null;
  offer_expires_at: string | null;
}

export type CallStatus = "joining" | "connecting" | "live" | "ended";

export interface ActiveCall {
  callId: string;
  handoffId: string;
  businessId: string;
  serverUrl: string;
  participantToken: string;
  context: CallContextData;
  status: CallStatus;
  liveSince: number | null;
  endedReason: string | null;
}

export interface CallCtx {
  offer: Offer | null;
  active: ActiveCall | null;
  notice: string | null;
  muted: boolean;
  accept: () => Promise<void>;
  decline: () => Promise<void>;
  endCall: () => Promise<void>;
  toggleMute: () => void;
  dismiss: () => void;
  refreshContext: () => Promise<void>;
}

/** Exported so tests can render call UI with a stubbed state. */
export const ReceptionistCallCtx = createContext<CallCtx | null>(null);
const Ctx = ReceptionistCallCtx;

export function useReceptionistCall(): CallCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useReceptionistCall must be used inside ReceptionistCallProvider");
  return ctx;
}

interface CurrentCallResponse {
  call: CallContextData | null;
  participantToken?: string;
  serverUrl?: string;
  offer?: Offer;
}

export function ReceptionistCallProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const [offer, setOffer] = useState<Offer | null>(null);
  const [active, setActive] = useState<ActiveCall | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [muted, setMuted] = useState(false);
  const activeRef = useRef<ActiveCall | null>(null);
  activeRef.current = active;

  // Recover an open offer or an active call after a page reload, and re-sync after a WebSocket reconnect (offers,
  // acceptances and endings published while the socket was down are not replayed).
  const recover = useCallback(async (resumed: boolean) => {
    let res: CurrentCallResponse;
    try {
      res = await apiFetch<CurrentCallResponse>("/api/receptionist/current-call");
    } catch {
      return;
    }
    const call = res.call;
    if (call && res.participantToken && res.serverUrl) {
      const live = call.state === "human_active";
      setOffer((current) => (current && current.call_id === call.call_id ? null : current));
      setActive((current) =>
        current && current.callId === call.call_id && current.status !== "ended"
          ? { ...current, status: live ? "live" : current.status, liveSince: live ? (current.liveSince ?? Date.now()) : current.liveSince }
          : {
              callId: call.call_id,
              handoffId: call.handoff_id ?? "",
              businessId: call.business_id,
              serverUrl: res.serverUrl!,
              participantToken: res.participantToken!,
              context: call,
              status: live ? "live" : "joining",
              liveSince: live ? Date.now() : null,
              endedReason: null,
            },
      );
    } else if (res.offer) {
      setOffer(res.offer);
    } else if (resumed) {
      // Nothing open on the server any more: whatever we still show ended while we were offline.
      setOffer(null);
      setActive((current) =>
        current && current.status !== "ended"
          ? { ...current, status: "ended", endedReason: "The call ended while the connection was interrupted." }
          : current,
      );
    }
  }, []);

  useEffect(() => {
    void recover(false);
  }, [recover]);

  useRealtimeEvent("connection.resumed", () => void recover(true));

  useRealtimeEvent("handoff.offered", (event) => {
    if (activeRef.current && activeRef.current.status !== "ended") return;
    setOffer(event as unknown as Offer);
  });

  useRealtimeEvent("handoff.cancelled", (event) => {
    setOffer((current) => {
      if (current && current.call_id === event.call_id) {
        setNotice("The call was taken by someone else or the offer expired.");
        return null;
      }
      return current;
    });
  });

  useRealtimeEvent("call.human_active", (event) => {
    setActive((current) =>
      current && current.callId === event.call_id ? { ...current, status: "live", liveSince: Date.now() } : current,
    );
  });

  useRealtimeEvent("call.ended", (event) => {
    setOffer((current) => (current && current.call_id === event.call_id ? null : current));
    setActive((current) =>
      current && current.callId === event.call_id && current.status !== "ended"
        ? { ...current, status: "ended", endedReason: event.reason === "completed_by_receptionist" ? "You ended the call." : "The caller hung up." }
        : current,
    );
  });

  const accept = useCallback(async () => {
    if (!offer) return;
    try {
      const res = await apiFetch<{ roomName: string; serverUrl: string; participantToken: string; context: CallContextData }>(
        `/api/calls/${offer.call_id}/accept`,
        { body: { handoff_id: offer.handoff_id } },
      );
      setActive({
        callId: offer.call_id,
        handoffId: offer.handoff_id,
        businessId: offer.business_id,
        serverUrl: res.serverUrl,
        participantToken: res.participantToken,
        context: res.context,
        status: "joining",
        liveSince: null,
        endedReason: null,
      });
      setMuted(false);
      setOffer(null);
      navigate(`/receptionist/businesses/${offer.business_id}?call=${offer.call_id}`);
    } catch (err) {
      setOffer(null);
      setNotice(err instanceof ApiError ? err.message : "Could not accept the call");
    }
  }, [offer, navigate]);

  const decline = useCallback(async () => {
    if (!offer) return;
    const current = offer;
    setOffer(null);
    try {
      await apiFetch(`/api/calls/${current.call_id}/decline`, { body: { handoff_id: current.handoff_id } });
    } catch {
      /* the offer may already have expired */
    }
  }, [offer]);

  const endCall = useCallback(async () => {
    const current = activeRef.current;
    if (!current) return;
    try {
      await apiFetch(`/api/calls/${current.callId}/complete`, { method: "POST" });
    } finally {
      setActive({ ...current, status: "ended", endedReason: "You ended the call." });
    }
  }, []);

  const refreshContext = useCallback(async () => {
    const current = activeRef.current;
    if (!current) return;
    const context = await apiFetch<CallContextData>(`/api/calls/${current.callId}/context`);
    setActive((a) => (a && a.callId === current.callId ? { ...a, context } : a));
  }, []);

  const value = useMemo<CallCtx>(
    () => ({
      offer,
      active,
      notice,
      muted,
      accept,
      decline,
      endCall,
      toggleMute: () => setMuted((m) => !m),
      dismiss: () => {
        setNotice(null);
        setActive((a) => (a && a.status === "ended" ? null : a));
      },
      refreshContext,
    }),
    [offer, active, notice, muted, accept, decline, endCall, refreshContext],
  );

  return (
    <Ctx.Provider value={value}>
      {active && active.status !== "ended" && (
        <LiveKitRoom serverUrl={active.serverUrl} token={active.participantToken} connect audio={false} video={false}>
          <RoomAudioRenderer />
          <CallController active={active} muted={muted} onStatus={(status) => setActive((a) => (a ? { ...a, status } : a))} />
        </LiveKitRoom>
      )}
      {children}
    </Ctx.Provider>
  );
}

/** Lives inside the LiveKit room: reports readiness once connected and opens the microphone when live. */
function CallController({
  active,
  muted,
  onStatus,
}: {
  active: ActiveCall;
  muted: boolean;
  onStatus: (status: CallStatus) => void;
}) {
  const connection = useConnectionState();
  const { localParticipant } = useLocalParticipant();
  const reported = useRef(false);

  useEffect(() => {
    if (connection !== ConnectionState.Connected || reported.current || active.status !== "joining") return;
    reported.current = true;
    (async () => {
      // The server verifies we are really in the room; it can take a moment to see us.
      for (let attempt = 0; attempt < 6; attempt++) {
        try {
          await apiFetch(`/api/calls/${active.callId}/receptionist-ready`, { body: { handoff_id: active.handoffId } });
          onStatus("connecting");
          return;
        } catch (err) {
          if (!(err instanceof ApiError) || err.status !== 409) break;
          await new Promise((r) => setTimeout(r, 500 * (attempt + 1)));
        }
      }
      reported.current = false;
    })();
  }, [connection, active.callId, active.handoffId, active.status, onStatus]);

  // The microphone stays closed until the AI has stopped (call.human_active).
  useEffect(() => {
    if (connection !== ConnectionState.Connected) return;
    void localParticipant.setMicrophoneEnabled(active.status === "live" && !muted);
  }, [connection, active.status, muted, localParticipant]);

  return null;
}
