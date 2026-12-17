import { FormEvent, useEffect, useState } from "react";
import { GraduationCap, Lock, User as UserIcon } from "lucide-react";
import { authApi, AuthUser, SystemStatus, api } from "../lib/api";
import { Button, ErrorNote, Field, inputCls } from "../components/ui";

export default function Login({
  onLogin,
}: {
  onLogin: (user: AuthUser) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<SystemStatus | null>(null);

  useEffect(() => {
    api
      .get<SystemStatus>("/system/status")
      .then(setStatus)
      .catch(() => setStatus(null));
  }, []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr("");
    setBusy(true);
    try {
      const res = await authApi.login(username.trim(), password);
      onLogin(res.user);
    } catch (ex: any) {
      setErr(ex.message || "Sign-in failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-ink px-4">
      <div className="w-full max-w-md">
        <div className="flex items-center gap-3 mb-6 px-1">
          <GraduationCap className="w-8 h-8 text-ochre-soft" />
          <div>
            <p className="font-display text-2xl text-paper leading-tight">
              Academic Recovery
            </p>
            <p className="text-[11px] uppercase tracking-[0.18em] text-paper/50">
              Credit transfer decision support
            </p>
          </div>
        </div>

        <form
          onSubmit={submit}
          className="card rounded-sm p-6"
        >
          <h1 className="font-display text-xl mb-1">Sign in</h1>
          <p className="text-sm text-ink-soft mb-5">
            Server-enforced access: students see their own applications,
            reviewers see assigned cases, administrators see everything.
          </p>

          {err && <ErrorNote message={err} />}

          <Field label="Username">
            <div className="relative">
              <UserIcon className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-ink-faint" />
              <input
                className={inputCls + " pl-9"}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                autoComplete="username"
                required
              />
            </div>
          </Field>
          <Field label="Password">
            <div className="relative">
              <Lock className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-ink-faint" />
              <input
                type="password"
                className={inputCls + " pl-9"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
                required
              />
            </div>
          </Field>

          <Button type="submit" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </Button>

          <div className="mt-4 space-y-1 text-sm">
            <p>
              New student?{" "}
              <a href="/register" className="text-wine font-semibold hover:underline">
                Create student account
              </a>
            </p>
            <p>
              Just want a quick idea first?{" "}
              <a href="/check" className="text-wine font-semibold hover:underline">
                Check eligibility without account
              </a>
            </p>
          </div>

          <p className="text-xs text-ink-faint mt-4 leading-relaxed">
            {status?.demo_data_notice
              ? "Demo data notice: " + status.demo_data_notice
              : "Decision support only — not an official credit approval system."}
          </p>
        </form>
      </div>
    </div>
  );
}
