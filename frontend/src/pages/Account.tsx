import { FormEvent, useState } from "react";
import { authApi, AuthUser } from "../lib/api";
import { Button, Card, ErrorNote, Field, inputCls, SuccessNote } from "../components/ui";

/** Account page (Phase 6): identity summary + self-service password change. */
export default function Account({ user }: { user: AuthUser }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr("");
    setOk("");
    if (next.length < 8) {
      setErr("New password must be at least 8 characters.");
      return;
    }
    if (next !== confirm) {
      setErr("Passwords do not match. Please type the same password in both boxes.");
      return;
    }
    setBusy(true);
    try {
      await authApi.changePassword(current, next);
      setCurrent("");
      setNext("");
      setConfirm("");
      setOk("Password changed. Other signed-in sessions were signed out.");
    } catch (ex: any) {
      setErr(ex.message || "Could not change your password. Check your current password and try again.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-display text-2xl">My Account</h1>
        <p className="text-sm text-ink-soft mt-1">
          Signed in as <strong>{user.full_name}</strong> ({user.username}) · role: {user.role}
          {user.can_approve ? " · authorized approver" : ""}
        </p>
      </div>

      <Card title="Change password">
        <form onSubmit={submit} className="max-w-md space-y-0">
          {err && <ErrorNote message={err} />}
          {ok && <SuccessNote message={ok} />}
          <Field label="Current password">
            <input
              type="password"
              className={inputCls}
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              autoComplete="current-password"
              name="current_password"
              required
            />
          </Field>
          <Field label="New password" hint="At least 8 characters.">
            <input
              type="password"
              className={inputCls}
              value={next}
              onChange={(e) => setNext(e.target.value)}
              autoComplete="new-password"
              name="new_password"
              required
            />
          </Field>
          <Field label="Repeat new password">
            <input
              type="password"
              className={inputCls}
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password"
              name="confirm_new_password"
              required
            />
          </Field>
          <Button type="submit" disabled={busy}>
            {busy ? "Changing…" : "Change password"}
          </Button>
        </form>
      </Card>
    </div>
  );
}
