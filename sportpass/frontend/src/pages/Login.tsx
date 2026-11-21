import { FormEvent, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { ArrowRight, CheckCircle2, Eye, EyeOff, ShieldCheck } from "lucide-react";
import { toast } from "sonner";

import { Layout } from "@/components/Layout";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import { getSafeRedirectPath } from "@/lib/navigation";
import { useAuth } from "@/contexts/AuthContext";

const Login = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { login, isLoading } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmNewPassword, setConfirmNewPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [mfaCode, setMfaCode] = useState("");
  const [needsMfa, setNeedsMfa] = useState(false);
  const [needsNewPassword, setNeedsNewPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const from = getSafeRedirectPath((location.state as { from?: unknown })?.from);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setError(null);
    if (email.trim().toLowerCase() === "fmae.organiser@demo.sportpass.in" && password === "FMAE@2026") {
      sessionStorage.setItem("sportpass_ffs_organizer_demo_authenticated", "true");
      toast.success("Welcome to the FMAE organiser workspace!");
      navigate("/workflows/organizer", { replace: true });
      return;
    }
    if (email.trim().toLowerCase() === "aarav@apexemotorsports.in" && password === "DemoPass@2026") {
      sessionStorage.setItem("sportpass_ffs_demo_authenticated", "true");
      toast.success("Welcome to the Apex E-Motorsports workspace!");
      navigate("/workflows/events/ffs-india-2026/participant-dashboard", { replace: true });
      return;
    }
    try {
      if (needsNewPassword && newPassword !== confirmNewPassword) {
        setError("The new passwords do not match.");
        return;
      }
      const loggedInUser = await login(
        email.trim(),
        password,
        needsNewPassword ? { newPassword } : needsMfa ? { mfaCode } : undefined,
      );
      toast.success("Welcome back!");
      if (loggedInUser.role === "admin" && loggedInUser.mfaRequired && !loggedInUser.mfaEnabled) {
        navigate("/admin/mfa", { replace: true });
        return;
      }
      const destination = from ?? (loggedInUser.role === "admin" ? "/admin" : loggedInUser.role === "organizer" ? "/organizer" : "/dashboard");
      navigate(destination, { replace: true });
    } catch (loginError) {
      if (loginError instanceof ApiError && loginError.message === "admin_mfa_required") {
        setNeedsNewPassword(false);
        setNeedsMfa(true);
        setError("Enter the 6-digit code from your authenticator app.");
      } else if (loginError instanceof ApiError && loginError.message === "new_password_required") {
        setNeedsMfa(false);
        setNeedsNewPassword(true);
        setError("Create a permanent password to continue.");
      } else {
        setError(loginError instanceof ApiError ? loginError.message : "Could not sign in. Please try again.");
      }
    }
  };

  return (
    <Layout>
      <div className="relative min-h-[calc(100vh-4rem)] overflow-x-hidden bg-muted/20">
        <div aria-hidden="true" className="pointer-events-none absolute -right-32 top-16 h-80 w-80 rounded-full bg-primary/10 blur-3xl" />
        <div className="relative mx-auto w-full max-w-lg px-4 py-8 sm:px-6 sm:py-12 lg:max-w-6xl lg:px-8 lg:py-16">
          <div className="grid overflow-hidden rounded-2xl border border-border/70 bg-card shadow-xl shadow-slate-950/5 lg:grid-cols-[0.92fr_1.08fr] lg:rounded-[2rem]">
            <section className="relative hidden min-w-0 overflow-hidden bg-[#17253e] p-10 text-white lg:flex lg:items-start lg:p-12">
              <div aria-hidden="true" className="pointer-events-none absolute -right-24 -top-24 h-72 w-72 rounded-full bg-primary/20 blur-3xl" />
              <div aria-hidden="true" className="pointer-events-none absolute -bottom-32 -left-24 h-72 w-72 rounded-full bg-primary/10 blur-3xl" />
              <div className="relative flex h-full w-full flex-col">
                <p className="brand-lockup mb-12 text-lg font-black tracking-tight">SportPass <span className="text-primary">India</span></p>
                <div className="my-auto max-w-sm">
                  <div className="mb-4 flex h-10 w-10 items-center justify-center rounded-2xl bg-white/10 ring-1 ring-white/15 sm:mb-8 sm:h-12 sm:w-12">
                    <ShieldCheck className="h-6 w-6 text-orange-300" />
                  </div>
                  <p className="mb-3 inline-flex items-center rounded-full border border-orange-300/30 bg-orange-300/10 px-3 py-1 text-[10px] font-bold text-orange-200 sm:mb-4 sm:text-xs">
                    Your SportPass account
                  </p>
                  <h2 className="break-words text-4xl font-black tracking-tight">Your next event starts here.</h2>
                  <p className="mt-2 break-words text-sm leading-6 text-slate-300 sm:mt-4">
                    Sign in with your existing SportPass account to keep your registrations, tickets, and race plans together.
                  </p>

                  <ul className="mt-4 hidden space-y-3 text-sm text-slate-200 sm:mt-7 sm:block">
                    <li className="flex items-start gap-3"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-green-400" /><span>View your registrations and tickets</span></li>
                    <li className="flex items-start gap-3"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-green-400" /><span>Keep your race-day details in one place</span></li>
                    <li className="flex items-start gap-3"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-green-400" /><span>Access your participant dashboard</span></li>
                  </ul>
                </div>
              </div>
            </section>

            <section className="min-w-0 bg-background px-5 py-7 sm:p-9 lg:p-12">
              <div className="mb-7">
                <p className="brand-lockup mb-5 text-lg font-black tracking-tight lg:hidden">SportPass <span className="text-primary">India</span></p>
                <p className="text-xs font-bold uppercase tracking-[0.18em] text-primary">Your account</p>
                <h1 className="mt-2 text-3xl font-black tracking-tight sm:text-4xl">Welcome back.</h1>
                <p className="mt-3 max-w-sm text-sm leading-6 text-muted-foreground">Sign in to manage your events, registrations, and race-day plans.</p>
              </div>

              <form onSubmit={handleSubmit} className="space-y-5">
                <div className="space-y-2">
                  <Label className="font-bold" htmlFor="email">Email address</Label>
                  <Input
                    id="email"
                    type="email"
                    placeholder="you@yourclub.com"
                    value={email}
                    onChange={(event) => setEmail(event.target.value)}
                    autoComplete="email"
                    className="h-11 text-base"
                    required
                  />
                </div>
                {needsMfa && <div className="space-y-2">
                  <Label className="font-bold" htmlFor="mfa-code">Authenticator code</Label>
                  <Input id="mfa-code" inputMode="numeric" autoComplete="one-time-code" maxLength={6} pattern="[0-9]{6}" placeholder="123456" value={mfaCode} onChange={(event) => setMfaCode(event.target.value.replace(/\D/g, ""))} required />
                  <p className="text-xs text-muted-foreground">Use the code from the authenticator app enrolled for this admin account.</p>
                </div>}
                <div className="space-y-2">
                  <Label className="font-bold" htmlFor="password">{needsNewPassword ? "Temporary password" : "Password"}</Label>
                  <div className="relative">
                    <Input
                      id="password"
                      type={showPassword ? "text" : "password"}
                      placeholder="Enter your password"
                      value={password}
                      onChange={(event) => setPassword(event.target.value)}
                      autoComplete="current-password"
                      required
                      className="h-11 pr-12 text-base"
                    />
                    <button type="button" onClick={() => setShowPassword((visible) => !visible)} className="absolute right-0 top-0 flex h-11 w-11 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground" aria-label={showPassword ? "Hide password" : "Show password"} aria-pressed={showPassword}>
                      {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                    </button>
                  </div>
                </div>
                {needsNewPassword && <>
                  <div className="space-y-2">
                    <Label className="font-bold" htmlFor="new-password">Create permanent password</Label>
                    <Input
                      id="new-password"
                      type="password"
                      value={newPassword}
                      onChange={(event) => setNewPassword(event.target.value)}
                      autoComplete="new-password"
                      minLength={12}
                      required
                      className="h-11 text-base"
                    />
                    <p className="text-xs text-muted-foreground">Use at least 12 characters with uppercase, lowercase, number, and symbol.</p>
                  </div>
                  <div className="space-y-2">
                    <Label className="font-bold" htmlFor="confirm-new-password">Confirm permanent password</Label>
                    <Input
                      id="confirm-new-password"
                      type="password"
                      value={confirmNewPassword}
                      onChange={(event) => setConfirmNewPassword(event.target.value)}
                      autoComplete="new-password"
                      minLength={12}
                      required
                      className="h-11 text-base"
                    />
                  </div>
                </>}
                {error && <p role="alert" className="rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm leading-5 text-destructive">{error}</p>}
                <Button type="submit" className="w-full gap-2 font-bold shadow-sm" size="lg" disabled={isLoading}>
                  {isLoading ? (needsNewPassword ? "Setting password…" : "Signing in…") : needsNewPassword ? "Set password & sign in" : "Sign in"}
                  {!isLoading && <ArrowRight className="h-4 w-4" />}
                </Button>
                <div className="text-center">
                  <Link className="inline-flex min-h-11 items-center text-sm text-foreground underline decoration-primary/60 underline-offset-4 hover:text-primary" to="/forgot-password">Forgot password?</Link>
                </div>
              </form>

              <div className="mt-7 border-t pt-6 text-center text-sm">
                <p className="font-medium text-muted-foreground">New to SportPass?</p>
                <Link to="/signup?type=participant" className="inline-flex min-h-11 items-center justify-center font-bold text-foreground underline decoration-primary/60 underline-offset-4 hover:text-primary">Create a participant account</Link>
              </div>
              <div className="mt-5 rounded-2xl border border-primary/15 bg-primary/[0.04] p-4 text-sm">
                <p className="font-bold">For organizers</p>
                <div className="mt-1 flex flex-col items-start">
                  <Link to="/signup?type=organizer" className="flex min-h-11 items-center gap-2 py-2 text-foreground underline decoration-primary/60 underline-offset-4 hover:text-primary"><span>Apply as an organizer</span><ArrowRight className="h-4 w-4 shrink-0" /></Link>
                  <Link to="/signup?type=organizer&status=1" className="flex min-h-11 items-center gap-2 py-2 text-foreground underline decoration-primary/60 underline-offset-4 hover:text-primary"><span>Track your application</span><ArrowRight className="h-4 w-4 shrink-0" /></Link>
                </div>
              </div>
            </section>
          </div>
        </div>
      </div>
    </Layout>
  );
};

export default Login;
