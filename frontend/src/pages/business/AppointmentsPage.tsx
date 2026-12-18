import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { SlotList } from "../../components/SlotList";
import { ApiError, apiFetch } from "../../lib/api";
import { formatDateHeading, type SlotView } from "../../lib/types";
import { useRealtimeEvent } from "../../realtime/useRealtimeEvent";

function todayIso(): string {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

export function AppointmentsPage() {
  const [slots, setSlots] = useState<SlotView[]>([]);
  const [date, setDate] = useState(todayIso());
  const [start, setStart] = useState("09:00");
  const [end, setEnd] = useState("09:30");
  const [error, setError] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<SlotView | null>(null);

  const reload = useCallback(async () => {
    try {
      setSlots(await apiFetch<SlotView[]>("/api/business/slots"));
    } catch (err) {
      setListError(err instanceof Error ? err.message : "Failed to load slots");
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  // Bookings made by receptionists or the AI show up without a reload.
  useRealtimeEvent("slot.updated", () => void reload());
  // Events missed while the socket was down (e.g. during an API rollout) are not replayed: re-fetch.
  useRealtimeEvent("connection.resumed", () => void reload());

  async function addSlot(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await apiFetch("/api/business/slots", { body: { date, start_time: start, end_time: end } });
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not create slot");
    } finally {
      setBusy(false);
    }
  }

  async function confirmDelete() {
    const slot = pendingDelete;
    setPendingDelete(null);
    if (!slot) return;
    setListError(null);
    try {
      await apiFetch(`/api/business/slots/${slot.id}`, { method: "DELETE" });
      await reload();
    } catch (err) {
      setListError(err instanceof ApiError ? err.message : "Could not delete slot");
    }
  }

  const booked = slots.filter((s) => s.status === "booked");

  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_22rem]">
      <div>
        <h1 className="text-2xl font-semibold">Appointment slots</h1>
        <p className="mt-1 text-sm text-slate-500">Times are in your business timezone.</p>

        <form onSubmit={addSlot} className="card mt-5 flex flex-wrap items-end gap-3 p-4" aria-label="New slot">
          <div>
            <label className="label" htmlFor="slot-date">
              Date
            </label>
            <input id="slot-date" type="date" className="input" min={todayIso()} value={date} onChange={(e) => setDate(e.target.value)} required />
          </div>
          <div>
            <label className="label" htmlFor="slot-start">
              Start
            </label>
            <input id="slot-start" type="time" className="input" value={start} onChange={(e) => setStart(e.target.value)} required />
          </div>
          <div>
            <label className="label" htmlFor="slot-end">
              End
            </label>
            <input id="slot-end" type="time" className="input" value={end} onChange={(e) => setEnd(e.target.value)} required />
          </div>
          <button type="submit" className="btn-primary" disabled={busy}>
            Add slot
          </button>
          {error && (
            <p role="alert" className="w-full rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
              {error}
            </p>
          )}
        </form>

        {listError && (
          <p role="alert" className="mt-4 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
            {listError}
          </p>
        )}

        <div className="mt-6">
          <SlotList
            slots={slots}
            renderActions={(slot) => (
              <button
                type="button"
                className="flex h-8 w-8 items-center justify-center rounded-full text-lg text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                aria-label={`Delete slot ${slot.date} ${slot.start_time}`}
                onClick={() => setPendingDelete(slot)}
              >
                ×
              </button>
            )}
          />
        </div>
      </div>

      <aside>
        <h2 className="text-lg font-semibold">Upcoming appointments</h2>
        {booked.length === 0 ? (
          <p className="mt-3 text-sm text-slate-500">No appointments booked yet.</p>
        ) : (
          <ul className="mt-3 space-y-3" aria-label="Upcoming appointments">
            {booked.map((slot) => (
              <li key={slot.id} className="card p-4 text-sm">
                <div className="font-medium">
                  {formatDateHeading(slot.date)}, {slot.start_time}–{slot.end_time}
                </div>
                <div className="mt-1 text-slate-700">{slot.booking?.customer_name}</div>
                <div className="text-slate-500">{slot.booking?.customer_email}</div>
                <div className="text-slate-500">{slot.booking?.customer_phone}</div>
                <div className="mt-1 text-xs text-slate-400">Booked by {slot.booking?.booked_by_name ?? "receptionist"}</div>
              </li>
            ))}
          </ul>
        )}
      </aside>

      <ConfirmDialog
        open={pendingDelete !== null}
        title="Delete this slot?"
        message={pendingDelete ? `${formatDateHeading(pendingDelete.date)}, ${pendingDelete.start_time}–${pendingDelete.end_time}` : undefined}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setPendingDelete(null)}
      />
    </div>
  );
}
