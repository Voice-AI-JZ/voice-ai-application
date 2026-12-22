import { useState, type FormEvent } from "react";
import { useAuth } from "../../auth/AuthContext";
import { ApiError, apiFetch } from "../../lib/api";

export function ChangePasswordPage() {
  const { user, login } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const mismatch = confirm.length > 0 && confirm !== next;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    if (next !== confirm) {
      setError("The new passwords do not match");
      return;
    }
    setBusy(true);
    try {
      await apiFetch("/api/me/password", { body: { current_password: current, new_password: next } });
      // The change revokes every older token (including ours), so sign in again with the new password.
      if (user) await login("receptionist", user.email, next);
      setDone(true);
      setCurrent("");
      setNext("");
      setConfirm("");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not change password");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="max-w-md">
      <h1 className="text-2xl font-semibold">Change password</h1>
      <p className="mt-1 text-sm text-slate-500">
        Your email, name and languages are managed by the Guptagu admin. You can change your password here.
      </p>
      {done ? (
        <div className="mt-6 rounded-lg bg-emerald-50 p-4 text-sm text-emerald-800" role="status">
          Password changed. You are still signed in here; all other sessions were signed out.
        </div>
      ) : (
        <form className="card mt-6 space-y-4 p-5" onSubmit={submit}>
          <div>
            <label className="label" htmlFor="pw-current">
              Current password
            </label>
            <input
              id="pw-current"
              type="password"
              className="input"
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              required
            />
          </div>
          <div>
            <label className="label" htmlFor="pw-new">
              New password
            </label>
            <input
              id="pw-new"
              type="password"
              className="input"
              autoComplete="new-password"
              value={next}
              onChange={(e) => setNext(e.target.value)}
              required
            />
            <p className="mt-1 text-xs text-slate-500">At least 8 characters with a letter and a digit.</p>
          </div>
          <div>
            <label className="label" htmlFor="pw-confirm">
              Confirm new password
            </label>
            <input
              id="pw-confirm"
              type="password"
              className="input"
              autoComplete="new-password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              aria-invalid={mismatch}
              required
            />
            {mismatch && <p className="mt-1 text-xs text-rose-600">Passwords do not match</p>}
          </div>
          {error && (
            <p role="alert" className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
              {error}
            </p>
          )}
          <button type="submit" className="btn-primary w-full" disabled={busy || mismatch}>
            Change password
          </button>
        </form>
      )}
    </div>
  );
}
