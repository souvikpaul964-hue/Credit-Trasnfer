import { FormEvent, useCallback, useEffect, useState } from "react";
import { AuthUser, UserEvent, usersApi } from "../lib/api";
import { Badge, Button, Card, ErrorNote, Field, inputCls, SuccessNote } from "../components/ui";

/**
 * Admin user management (Phase 6): create accounts, toggle approver
 * permission, activate/deactivate, reset passwords, revoke sessions, and
 * view the audit history. All operations are enforced server-side (admin).
 */
export default function Users() {
  const [users, setUsers] = useState<AuthUser[]>([]);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ username: "", password: "", role: "faculty", full_name: "" });
  const [resetDraft, setResetDraft] = useState<Record<number, string>>({});
  const [adminPassword, setAdminPassword] = useState("");
  const [eventsFor, setEventsFor] = useState<number | null>(null);
  const [events, setEvents] = useState<UserEvent[]>([]);

  const load = useCallback(async () => {
    try {
      setUsers(await usersApi.list());
    } catch (ex: any) {
      setErr(ex.message || "Could not load users.");
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const wrap = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setErr("");
    setOk("");
    try {
      await fn();
      setOk(done);
      await load();
    } catch (ex: any) {
      setErr(ex.message || "Operation failed.");
    } finally {
      setBusy(false);
    }
  };

  const create = (e: FormEvent) => {
    e.preventDefault();
    wrap(
      () =>
        usersApi.create({
          username: form.username.trim(),
          password: form.password,
          role: form.role,
          full_name: form.full_name.trim(),
        }),
      "Account created.",
    ).then(() => setForm({ username: "", password: "", role: "faculty", full_name: "" }));
  };

  const toggleEvents = async (id: number) => {
    if (eventsFor === id) {
      setEventsFor(null);
      return;
    }
    try {
      setEvents(await usersApi.events(id));
      setEventsFor(id);
    } catch (ex: any) {
      setErr(ex.message || "Could not load account history.");
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="font-display text-2xl">User Accounts</h1>
        <p className="text-sm text-ink-soft mt-1">
          Create faculty and administrator accounts, manage approver permission,
          and review account audit history. Students can also self-register.
        </p>
      </div>

      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      <Card title="Administrator re-authentication">
        <p className="text-sm text-ink-soft mb-3">
          Password resets and other sensitive actions below require you to
          re-enter your own password first.
        </p>
        <div className="max-w-sm">
          <Field label="Your administrator password">
            <input type="password" className={inputCls} value={adminPassword}
              onChange={(e) => setAdminPassword(e.target.value)} name="admin_current_password" />
          </Field>
        </div>
      </Card>

      <Card title="Create account">
        <form onSubmit={create} className="grid sm:grid-cols-2 gap-4 max-w-3xl">
          <Field label="Full name">
            <input className={inputCls} value={form.full_name} required
              onChange={(e) => setForm({ ...form, full_name: e.target.value })} name="full_name" />
          </Field>
          <Field label="Username">
            <input className={inputCls} value={form.username} required spellCheck={false}
              onChange={(e) => setForm({ ...form, username: e.target.value })} name="username" />
          </Field>
          <Field label="Password" hint="At least 8 characters recommended.">
            <input type="password" className={inputCls} value={form.password} required
              onChange={(e) => setForm({ ...form, password: e.target.value })} name="password" />
          </Field>
          <Field label="Role">
            <select className={inputCls} value={form.role}
              onChange={(e) => setForm({ ...form, role: e.target.value })} name="role">
              <option value="faculty">Faculty</option>
              <option value="student">Student</option>
              <option value="admin">Administrator</option>
            </select>
          </Field>
          <div>
            <Button type="submit" disabled={busy}>Create account</Button>
          </div>
        </form>
      </Card>

      <Card title={`Accounts (${users.length})`}>
        <div className="space-y-4">
          {users.map((u) => (
            <div key={u.id} className="border border-rule rounded-sm p-4">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">{u.full_name}</span>
                <span className="text-sm text-ink-faint">@{u.username}</span>
                <Badge tone={u.role === "admin" ? "wine" : "neutral"}>{u.role}</Badge>
                {u.can_approve && <Badge tone="sage">approver</Badge>}
                {u.is_active === false && <Badge tone="ochre">deactivated</Badge>}
                {u.must_change_password && <Badge tone="ochre">password change required</Badge>}
              </div>
              <div className="flex flex-wrap gap-2 mt-3">
                <Button variant="ghost" disabled={busy}
                  onClick={() => wrap(() => usersApi.setApprover(u.id, !u.can_approve), "Approver permission updated.")}>
                  {u.can_approve ? "Revoke approver" : "Grant approver"}
                </Button>
                <Button variant="ghost" disabled={busy}
                  onClick={() => wrap(() => usersApi.setActive(u.id, !(u.is_active !== false)), "Activation updated.")}>
                  {u.is_active === false ? "Reactivate" : "Deactivate"}
                </Button>
                <Button variant="ghost" disabled={busy}
                  onClick={() => wrap(() => usersApi.revokeSessions(u.id), "Sessions revoked.")}>
                  Revoke sessions
                </Button>
                <Button variant="ghost" onClick={() => toggleEvents(u.id)}>
                  {eventsFor === u.id ? "Hide history" : "History"}
                </Button>
              </div>
              <div className="flex flex-wrap items-end gap-2 mt-3">
                <div className="flex-1 min-w-[220px]">
                  <Field label={`Reset password for ${u.username}`}>
                    <input type="password" className={inputCls}
                      value={resetDraft[u.id] ?? ""}
                      onChange={(e) => setResetDraft({ ...resetDraft, [u.id]: e.target.value })}
                      name={`reset_${u.id}`} />
                  </Field>
                </div>
                <Button variant="ghost" disabled={busy || !(resetDraft[u.id] ?? "").trim() || !adminPassword}
                  onClick={() => wrap(() => usersApi.resetPassword(u.id, resetDraft[u.id], adminPassword), "Temporary password set; the user must change it at next login and old sessions were revoked.")}>
                  Reset password
                </Button>
              </div>
              {eventsFor === u.id && (
                <div className="mt-3 text-sm text-ink-soft">
                  {events.length === 0 ? (
                    <p>No recorded events.</p>
                  ) : (
                    <ul className="space-y-1">
                      {events.map((ev) => (
                        <li key={ev.id}>
                          <span className="mono">{ev.event_type}</span>
                          {ev.created_at ? <> · {new Date(ev.created_at).toLocaleString()}</> : null}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          ))}
          {users.length === 0 && <p className="text-sm text-ink-faint">No accounts yet.</p>}
        </div>
      </Card>
    </div>
  );
}
