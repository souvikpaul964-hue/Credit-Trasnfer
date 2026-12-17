import { FormEvent, useState } from "react";
import { GraduationCap, Lock, User as UserIcon } from "lucide-react";
import { authApi, AuthUser } from "../lib/api";
import { Button, ErrorNote, Field, inputCls } from "../components/ui";

/**
 * First-Time Setup (Phase 6): shown only when the installation has zero
 * user accounts. The server enforces eligibility (empty users table),
 * authorization (configured setup token, or a loopback connection), and
 * one-time completion — this page simply collects the initial administrator
 * and institution name. No default credentials exist anywhere.
 */
export default function FirstSetup({
  onLogin,
}: {
  onLogin: (user: AuthUser) => void;
}) {
  const [institution, setInstitution] = useState("");
  const [fullName, setFullName] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [setupToken, setSetupToken] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr("");
    if (password.length < 8) {
      setErr("Password must be at least 8 characters. Please choose a longer password.");
      return;
    }
    if (password !== confirm) {
      setErr("Passwords do not match. Please type the same password in both boxes.");
      return;
    }
    setBusy(true);
    try {
      const res = await authApi.setup({
        username: username.trim(),
        password,
        full_name: fullName.trim(),
        institution_name: institution.trim(),
        setup_token: setupToken.trim() || undefined,
      });
      onLogin(res.user);
    } catch (ex: any) {
      setErr(
        ex.message ||
          "Setup could not be completed. If setup says it is not authorized, open it from the machine running the application (or provide the setup token).",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-ink px-4 py-10">
      <div className="w-full max-w-md">
        <div className="flex items-center gap-3 mb-6 px-1">
          <GraduationCap className="w-8 h-8 text-ochre-soft" aria-hidden />
          <div>
            <p className="font-display text-2xl text-paper leading-tight">Academic Recovery</p>
            <p className="text-[11px] uppercase tracking-[0.18em] text-paper/50">
              Credit transfer decision support
            </p>
          </div>
        </div>

        <form onSubmit={submit} className="card rounded-sm p-6">
          <h1 className="font-display text-xl mb-1">Welcome — set up your institution</h1>
          <p className="text-sm text-ink-soft mb-5">
            This installation has no accounts yet. Create the first
            administrator account to continue. This page closes permanently
            once setup is complete.
          </p>

          {err && <ErrorNote message={err} />}

          <Field label="Institution name" hint="Example: Brainware University">
            <input
              className={inputCls}
              value={institution}
              onChange={(e) => setInstitution(e.target.value)}
              name="institution_name"
              required
            />
          </Field>
          <Field label="Administrator name">
            <input
              className={inputCls}
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              autoComplete="name"
              name="full_name"
              required
            />
          </Field>
          <Field label="Username" hint="Letters, numbers, dots or underscore.">
            <div className="relative">
              <UserIcon className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-ink-faint" aria-hidden />
              <input
                className={inputCls + " pl-9"}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                autoComplete="username"
                name="username"
                spellCheck={false}
                required
              />
            </div>
          </Field>
          <Field label="Password" hint="At least 8 characters.">
            <div className="relative">
              <Lock className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-ink-faint" aria-hidden />
              <input
                type="password"
                className={inputCls + " pl-9"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="new-password"
                name="password"
                required
              />
            </div>
          </Field>
          <Field label="Repeat password">
            <div className="relative">
              <Lock className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-ink-faint" aria-hidden />
              <input
                type="password"
                className={inputCls + " pl-9"}
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                autoComplete="new-password"
                name="confirm_password"
                required
              />
            </div>
          </Field>
          <Field
            label="Setup token (if required)"
            hint="Leave blank when opening setup on the same machine that runs the application."
          >
            <input
              className={inputCls}
              value={setupToken}
              onChange={(e) => setSetupToken(e.target.value)}
              name="setup_token"
              spellCheck={false}
            />
          </Field>

          <Button type="submit" disabled={busy}>
            {busy ? "Creating administrator…" : "Create administrator account"}
          </Button>

          <p className="text-xs text-ink-faint mt-4 leading-relaxed">
            There is no default password. Keep your password safe — recovery
            is handled by an authorized administrator.
          </p>
        </form>
      </div>
    </div>
  );
}
