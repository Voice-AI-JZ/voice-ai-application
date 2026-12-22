import { useCallback, useEffect, useState, type FormEvent } from "react";
import { LanguageChips } from "../../components/LanguageChips";
import { ApiError, apiFetch } from "../../lib/api";
import { formatPhone, type BusinessProfile, type PhoneNumber } from "../../lib/types";

export function SettingsPage() {
  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_24rem]">
      <ProfileForm />
      <PhoneNumbers />
    </div>
  );
}

function ProfileForm() {
  const [profile, setProfile] = useState<BusinessProfile | null>(null);
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    apiFetch<BusinessProfile>("/api/business/profile")
      .then(setProfile)
      .catch((err) => setMessage({ kind: "error", text: err instanceof Error ? err.message : "Failed to load" }));
  }, []);

  if (!profile) return <p className="text-slate-500">Loading profile…</p>;

  function update<K extends keyof BusinessProfile>(key: K, value: BusinessProfile[K]) {
    setProfile((p) => (p ? { ...p, [key]: value } : p));
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!profile) return;
    setBusy(true);
    setMessage(null);
    try {
      const { id: _id, timezone: _tz, ...body } = profile;
      setProfile(await apiFetch<BusinessProfile>("/api/business/profile", { method: "PUT", body }));
      setMessage({ kind: "ok", text: "Profile saved" });
    } catch (err) {
      setMessage({ kind: "error", text: err instanceof ApiError ? err.message : "Could not save" });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card space-y-4 p-5" onSubmit={save} aria-label="Business profile">
      <div>
        <h1 className="text-xl font-semibold">Business profile</h1>
        <p className="text-sm text-slate-500">The AI receptionist and your human receptionists use this information.</p>
      </div>
      <div>
        <label className="label" htmlFor="bp-name">
          Business name
        </label>
        <input id="bp-name" className="input" value={profile.name} onChange={(e) => update("name", e.target.value)} />
      </div>
      <div>
        <label className="label" htmlFor="bp-description">
          Description
        </label>
        <textarea id="bp-description" rows={3} className="input" value={profile.description} onChange={(e) => update("description", e.target.value)} />
      </div>
      <div>
        <label className="label" htmlFor="bp-address">
          Address
        </label>
        <input id="bp-address" className="input" value={profile.address} onChange={(e) => update("address", e.target.value)} />
      </div>
      <div>
        <label className="label" htmlFor="bp-hours">
          Opening hours
        </label>
        <textarea id="bp-hours" rows={2} className="input" value={profile.opening_hours} onChange={(e) => update("opening_hours", e.target.value)} />
      </div>
      <div>
        <label className="label" htmlFor="bp-services">
          Services
        </label>
        <textarea id="bp-services" rows={3} className="input" value={profile.services} onChange={(e) => update("services", e.target.value)} />
      </div>
      <LanguageChips label="Languages your customers speak" value={profile.customer_languages} onChange={(v) => update("customer_languages", v)} />
      <p className="text-xs text-slate-500">Timezone: {profile.timezone}</p>
      {message && (
        <p
          role={message.kind === "error" ? "alert" : "status"}
          className={`rounded-lg px-3 py-2 text-sm ${message.kind === "error" ? "bg-rose-50 text-rose-700" : "bg-emerald-50 text-emerald-700"}`}
        >
          {message.text}
        </p>
      )}
      <button type="submit" className="btn-primary" disabled={busy}>
        Save profile
      </button>
    </form>
  );
}

function PhoneNumbers() {
  const [numbers, setNumbers] = useState<PhoneNumber[]>([]);
  const [e164, setE164] = useState("");
  const [label, setLabel] = useState("");
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    setNumbers(await apiFetch<PhoneNumber[]>("/api/business/phone-numbers"));
  }, []);

  useEffect(() => {
    reload().catch((err) => setError(err instanceof Error ? err.message : "Failed to load"));
  }, [reload]);

  async function add(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await apiFetch("/api/business/phone-numbers", { body: { e164, label } });
      setE164("");
      setLabel("");
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not add number");
    }
  }

  async function remove(id: string) {
    setError(null);
    try {
      await apiFetch(`/api/business/phone-numbers/${id}`, { method: "DELETE" });
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not remove number");
    }
  }

  return (
    <section className="card h-fit space-y-4 p-5" aria-label="Phone numbers">
      <div>
        <h2 className="text-lg font-semibold">Phone numbers</h2>
        <p className="text-sm text-slate-500">Calls to these numbers are answered for your business.</p>
      </div>
      <ul className="divide-y divide-slate-100 rounded-lg border border-slate-100">
        {numbers.map((n) => (
          <li key={n.id} className="flex items-center justify-between px-3 py-2 text-sm">
            <span>
              <span className="font-mono">{formatPhone(n.e164)}</span>
              {n.label && <span className="ml-2 text-slate-500">{n.label}</span>}
            </span>
            <button type="button" className="text-xs text-rose-600 hover:underline" onClick={() => void remove(n.id!)}>
              Remove
            </button>
          </li>
        ))}
      </ul>
      <form onSubmit={add} className="space-y-3" aria-label="Add phone number">
        <div>
          <label className="label" htmlFor="pn-number">
            Number
          </label>
          <input id="pn-number" className="input" placeholder="+44 20 7946 0123" value={e164} onChange={(e) => setE164(e.target.value)} required />
        </div>
        <div>
          <label className="label" htmlFor="pn-label">
            Label
          </label>
          <input id="pn-label" className="input" placeholder="e.g. Main line" value={label} onChange={(e) => setLabel(e.target.value)} />
        </div>
        {error && (
          <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
            {error}
          </p>
        )}
        <button type="submit" className="btn-primary w-full">
          Add number
        </button>
      </form>
    </section>
  );
}
