import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Link, useParams } from "react-router";
import { BookingModal, type BookingFormValues } from "../../components/BookingModal";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { LanguageBadges } from "../../components/LanguageChips";
import { SlotList } from "../../components/SlotList";
import { ApiError, apiFetch } from "../../lib/api";
import { formatDateHeading, formatPhone, type BusinessDetail, type SlotView } from "../../lib/types";
import { useRealtimeEvent } from "../../realtime/useRealtimeEvent";

interface Props {
  /** Extra panels (knowledge search, live call) rendered in the left column. */
  children?: ReactNode;
  bookingDefaults?: Partial<BookingFormValues>;
  callId?: string | null;
}

export function BusinessWorkspace({ children, bookingDefaults, callId }: Props) {
  const { businessId } = useParams<{ businessId: string }>();
  const [business, setBusiness] = useState<BusinessDetail | null>(null);
  const [slots, setSlots] = useState<SlotView[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [toBook, setToBook] = useState<SlotView | null>(null);
  const [toUnbook, setToUnbook] = useState<SlotView | null>(null);

  const reloadSlots = useCallback(async () => {
    if (!businessId) return;
    setSlots(await apiFetch<SlotView[]>(`/api/receptionist/businesses/${businessId}/slots`));
  }, [businessId]);

  useEffect(() => {
    if (!businessId) return;
    setError(null);
    Promise.all([apiFetch<BusinessDetail>(`/api/receptionist/businesses/${businessId}`), reloadSlots()])
      .then(([b]) => setBusiness(b))
      .catch((err) => setError(err instanceof ApiError ? err.message : "Failed to load business"));
  }, [businessId, reloadSlots]);

  useRealtimeEvent("slot.updated", (event) => {
    if (event.business_id === businessId) void reloadSlots();
  });
  useRealtimeEvent("connection.resumed", () => void reloadSlots().catch(() => {}));

  async function book(values: BookingFormValues) {
    if (!toBook || !businessId) return;
    await apiFetch(`/api/receptionist/businesses/${businessId}/slots/${toBook.id}/booking`, {
      body: { ...values, call_id: callId ?? undefined },
    });
    setToBook(null);
    await reloadSlots();
  }

  async function unbook() {
    const slot = toUnbook;
    setToUnbook(null);
    if (!slot || !businessId) return;
    try {
      await apiFetch(`/api/receptionist/businesses/${businessId}/slots/${slot.id}/booking`, { method: "DELETE" });
      await reloadSlots();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not unbook");
    }
  }

  if (error && !business) {
    return (
      <div>
        <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
        <Link to="/receptionist" className="mt-4 inline-block text-sm text-indigo-600 hover:underline">
          ← Back to your businesses
        </Link>
      </div>
    );
  }
  if (!business) return <p className="text-slate-500">Loading…</p>;

  return (
    <div>
      <Link to="/receptionist" className="text-sm text-indigo-600 hover:underline">
        ← Your businesses
      </Link>
      <div className="mt-2 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">{business.name}</h1>
          <p className="text-sm text-slate-500">{business.phone_numbers.map((p) => formatPhone(p.e164)).join(" · ")}</p>
        </div>
        <LanguageBadges codes={business.customer_languages} />
      </div>

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      )}

      <div className="mt-6 grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="space-y-6">
          {children}
          <section className="card p-5 text-sm" aria-label="Business information">
            <h2 className="text-base font-semibold">Business information</h2>
            <dl className="mt-3 space-y-3">
              <InfoRow label="About">{business.description}</InfoRow>
              <InfoRow label="Opening hours">{business.opening_hours}</InfoRow>
              <InfoRow label="Services">{business.services}</InfoRow>
              <InfoRow label="Address">{business.address}</InfoRow>
            </dl>
          </section>
        </div>

        <section aria-label="Appointment slots">
          <h2 className="mb-3 text-base font-semibold">Appointment slots</h2>
          <SlotList
            slots={slots}
            emptyText="The business has not published any upcoming slots."
            renderActions={(slot) =>
              slot.status === "available" ? (
                <button type="button" className="btn-primary px-3 py-1 text-xs" onClick={() => setToBook(slot)}>
                  Book
                </button>
              ) : (
                <button type="button" className="btn-secondary px-3 py-1 text-xs" onClick={() => setToUnbook(slot)}>
                  Unbook
                </button>
              )
            }
          />
        </section>
      </div>

      <BookingModal slot={toBook} initial={bookingDefaults} onSubmit={book} onClose={() => setToBook(null)} />
      <ConfirmDialog
        open={toUnbook !== null}
        title="Unbook this appointment?"
        message={
          toUnbook
            ? `${toUnbook.booking?.customer_name ?? ""} — ${formatDateHeading(toUnbook.date)}, ${toUnbook.start_time}–${toUnbook.end_time}`
            : undefined
        }
        onConfirm={() => void unbook()}
        onCancel={() => setToUnbook(null)}
      />
    </div>
  );
}

function InfoRow({ label, children }: { label: string; children: ReactNode }) {
  if (!children) return null;
  return (
    <div>
      <dt className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</dt>
      <dd className="mt-0.5 whitespace-pre-line text-slate-700">{children}</dd>
    </div>
  );
}
