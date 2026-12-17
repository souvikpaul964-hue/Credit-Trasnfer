import { FormEvent, useState } from "react";
import { GraduationCap, Lock, User as UserIcon } from "lucide-react";
import { authApi, AuthUser } from "../lib/api";
import { Button, ErrorNote, Field, inputCls } from "../components/ui";

/**
 * Student self-signup (public). The server forces role=student — this page
 * can never create faculty/admin accounts. On success the session cookie is
 * set and the shell takes over.
 */
export default function Register({
  onLogin,
}: {
  onLogin: (user: AuthUser) => void;
}) {
  const [fullName, setFullName] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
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
      const res = await authApi.register({
        username: username.trim(),
        password,
        full_name: fullName.trim(),
      });
      onLogin(res.user);
    } catch (ex: any) {
      setErr(ex.message || "Could not create your account. Please try again.");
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
          <h1 className="font-display text-xl mb-1">Create your student account</h1>
          <p className="text-sm text-ink-soft mb-5">
            Free for students. After signing up you can upload your marksheet
            and check your credit transfer result.
          </p>

          {err && <ErrorNote message={err} />}

          <Field label="Full name" hint="Example: Asha Rahman">
            <input
              className={inputCls}
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              autoComplete="name"
              name="full_name"
              required
            />
          </Field>
          <Field label="Username" hint="Letters, numbers, dots or underscore. Example: asha.rahman">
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

          <Button type="submit" disabled={busy}>
            {busy ? "Creating account…" : "Create student account"}
          </Button>

          <div className="mt-4 space-y-1 text-sm">
            <p>
              Already have an account?{" "}
              <a href="/" className="text-wine font-semibold hover:underline">
                Sign in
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
            Decision support only — not an official credit approval. The university
            office confirms every transfer.
          </p>
        </form>
      </div>
    </div>
  );
}
