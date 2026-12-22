import { useEffect, useState } from "react";
import { Link } from "react-router";
import { LanguageBadges } from "../../components/LanguageChips";
import { useAuth } from "../../auth/AuthContext";
import { apiFetch } from "../../lib/api";
import { formatPhone, type BusinessSummary } from "../../lib/types";

export function ReceptionistHome() {
  const { user } = useAuth();
  const [businesses, setBusinesses] = useState<BusinessSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    apiFetch<BusinessSummary[]>("/api/receptionist/businesses")
      .then(setBusinesses)
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load businesses"));
  }, []);

  return (
    <div>
      <h1 className="text-2xl font-semibold">Receptionist dashboard</h1>
      <p className="mt-1 flex flex-wrap items-center gap-2 text-sm text-slate-500">
        You speak: <LanguageBadges codes={user?.languages ?? []} />
      </p>

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      )}

      <h2 className="mt-6 text-lg font-semibold">Your businesses</h2>
      {businesses === null ? (
        <p className="mt-3 text-slate-500">Loading…</p>
      ) : businesses.length === 0 ? (
        <p className="mt-3 rounded-lg border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500">
          No businesses assigned yet. A Guptagu admin will assign you to businesses that match your languages.
        </p>
      ) : (
        <ul className="mt-3 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {businesses.map((b) => (
            <li key={b.id}>
              <Link to={`/receptionist/businesses/${b.id}`} className="card block p-5 transition hover:border-indigo-300 hover:shadow">
                <div className="font-semibold">{b.name}</div>
                <div className="mt-1 text-xs text-slate-500">{b.phone_numbers.map((p) => formatPhone(p.e164)).join(" · ")}</div>
                <div className="mt-3">
                  <LanguageBadges codes={b.customer_languages} highlight={user?.languages ?? []} />
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
