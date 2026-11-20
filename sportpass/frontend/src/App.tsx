import { useEffect, useState, type FormEvent } from "react";
import { loadOrganizations, loadProfile, type OrganizationMembership, type UserProfile } from "./api/client";
import { isConfigured, type MfaSetup } from "./auth/cognito";
import { useAuth } from "./auth/AuthProvider";
import { ParticipantCheckout } from "./checkout/ParticipantCheckout";
import { OrganizerWorkspace } from "./events/OrganizerWorkspace";
import { PublicSite, SiteChrome } from "./public/PublicSite";
import { TicketPage } from "./tickets/TicketPage";

type Mode = "signin" | "signup" | "verify" | "forgot" | "reset";

export default function App() {
  const auth = useAuth();
  const [mode, setMode] = useState<Mode>("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [code, setCode] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [organizations, setOrganizations] = useState<OrganizationMembership[]>([]);
  const [authRequested, setAuthRequested] = useState(false);
  const [pathname, setPathname] = useState(window.location.pathname);
  const routeEventId = eventIdFromPath(pathname);
  const routeRegistrationId = registrationIdFromPath(pathname);
  const publicEventId = authRequested || routeRegistrationId ? null : routeEventId;

  const navigate = (nextPath: string) => {
    if (window.location.pathname !== nextPath) window.history.pushState({}, "", nextPath);
    setPathname(nextPath);
  };

  const requestSignIn = () => {
    setAuthRequested(true);
    navigate("/login");
  };

  const signOutAndHome = async () => {
    await auth.signOut();
    setAuthRequested(false);
    navigate("/");
  };

  useEffect(() => {
    const onPopState = () => setPathname(window.location.pathname);
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  useEffect(() => {
    if (!auth.session) {
      setProfile(null);
      setOrganizations([]);
      return;
    }
    void loadProfile()
      .then(setProfile)
      .catch((reason: Error) => {
        setProfile(null);
        setError(reason.message);
        if (reason.message === "Sign in is required") void auth.signOut();
      });
    void loadOrganizations()
      .then(setOrganizations)
      .catch((reason: Error) => {
        setOrganizations([]);
        setError(reason.message);
        if (reason.message === "Sign in is required") void auth.signOut();
      });
  }, [auth.session, auth.signOut]);

  useEffect(() => {
    if (auth.session && (authRequested || pathname === "/login")) {
      setAuthRequested(false);
      if (window.location.pathname === "/login") {
        window.history.replaceState({}, "", "/");
        setPathname("/");
      }
    }
  }, [auth.session, authRequested, pathname]);

  const run = async (operation: () => Promise<void>, onSuccess: (value: string) => void, onError: (value: string) => void) => {
    setError("");
    setMessage("");
    try { await operation(); onSuccess("Done"); } catch (reason) { onError(reason instanceof Error ? reason.message : "Request failed"); }
  };

  if (!isConfigured()) {
    return <Shell><Notice title="Configure the SportPass web client">Set VITE_COGNITO_REGION, VITE_COGNITO_USER_POOL_CLIENT_ID, and VITE_API_BASE_URL before starting the frontend.</Notice></Shell>;
  }
  if (publicEventId) {
    return <SiteChrome authenticated={Boolean(auth.session)} displayName={profile?.displayName} onNavigate={navigate} onSignIn={requestSignIn} onAccount={() => navigate("/account")} onSignOut={signOutAndHome}><ParticipantCheckout eventId={publicEventId} authenticated={Boolean(auth.session)} defaultEmail={profile?.email} onSignIn={() => setAuthRequested(true)} /></SiteChrome>;
  }
  if (routeRegistrationId && !authRequested) {
    return <SiteChrome authenticated={Boolean(auth.session)} displayName={profile?.displayName} onNavigate={navigate} onSignIn={requestSignIn} onAccount={() => navigate("/account")} onSignOut={signOutAndHome}><TicketPage registrationId={routeRegistrationId} authenticated={Boolean(auth.session)} onSignIn={() => setAuthRequested(true)} /></SiteChrome>;
  }
  if (auth.session && pathname === "/account") {
    return <SiteChrome authenticated displayName={profile?.displayName} onNavigate={navigate} onSignIn={requestSignIn} onAccount={() => navigate("/account")} onSignOut={signOutAndHome}><Account profile={profile} organizations={organizations} mfaSetup={auth.mfaSetup} onReload={() => { void loadProfile().then(setProfile).catch((reason: Error) => setError(reason.message)); void loadOrganizations().then(setOrganizations).catch((reason: Error) => setError(reason.message)); }} onSignOut={signOutAndHome} onStartMfa={auth.startMfaEnrollment} onCompleteMfa={auth.completeMfaEnrollment} error={error} /></SiteChrome>;
  }
  if (auth.session && pathname !== "/login") {
    return <PublicSite path={pathname} authenticated displayName={profile?.displayName} onNavigate={navigate} onSignIn={requestSignIn} onAccount={() => navigate("/account")} onSignOut={signOutAndHome} />;
  }
  if (auth.challenge) {
    return <Shell><AuthForm title="Verify your sign-in" onSubmit={async (event) => { event.preventDefault(); await run(() => auth.respondToMfa(code), setMessage, setError); }} submitLabel="Verify MFA code" message={message} error={error}><Field label="MFA code" value={code} onChange={setCode} /></AuthForm></Shell>;
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (mode === "signin") await run(() => auth.signIn(email, password), setMessage, setError);
    if (mode === "signup") await run(() => auth.signUp(email, password, displayName).then(() => setMode("verify")), setMessage, setError);
    if (mode === "verify") await run(() => auth.confirmSignUp(email, code).then(() => setMode("signin")), setMessage, setError);
    if (mode === "forgot") await run(() => auth.forgotPassword(email).then(() => setMode("reset")), setMessage, setError);
    if (mode === "reset") await run(() => auth.confirmForgotPassword(email, code, password).then(() => setMode("signin")), setMessage, setError);
  };

  if (!authRequested && pathname !== "/login") {
    return <PublicSite path={pathname} authenticated={false} onNavigate={navigate} onSignIn={requestSignIn} onAccount={() => requestSignIn()} onSignOut={signOutAndHome} />;
  }

  return <Shell>
    <div className="auth-card">
      <p className="eyebrow">SPORTPASS</p>
      <h1>{mode === "signup" ? "Create your account" : mode === "verify" ? "Verify your email" : mode === "forgot" ? "Recover access" : mode === "reset" ? "Set a new password" : "Welcome back"}</h1>
      <p className="muted">Secure event registration, tickets, and payment recovery.</p>
      <form onSubmit={submit}>
        {mode === "signup" && <Field label="Display name" value={displayName} onChange={setDisplayName} />}
        {(mode !== "verify" && mode !== "reset") && <Field label="Email" type="email" value={email} onChange={setEmail} />}
        {(mode === "signin" || mode === "signup" || mode === "reset") && <Field label="Password" type="password" value={password} onChange={setPassword} />}
        {(mode === "verify" || mode === "reset") && <Field label="Verification code" value={code} onChange={setCode} />}
        <button type="submit">{mode === "signin" ? "Sign in" : mode === "signup" ? "Create account" : mode === "verify" ? "Verify email" : mode === "forgot" ? "Send recovery code" : "Update password"}</button>
      </form>
      {message && <p className="success">{message}</p>}
      {error && <p className="error">{error}</p>}
      <div className="auth-links">
        {mode === "signin" && <><button className="link" onClick={() => setMode("signup")}>Create account</button><button className="link" onClick={() => setMode("forgot")}>Forgot password?</button></>}
        {mode !== "signin" && <button className="link" onClick={() => setMode("signin")}>Back to sign in</button>}
      </div>
    </div>
  </Shell>;
}

function Shell({ children }: { children: React.ReactNode }) { return <main className="page"><div className="glow" />{children}</main>; }
function Notice({ title, children }: { title: string; children: React.ReactNode }) { return <div className="auth-card"><p className="eyebrow">SPORTPASS</p><h1>{title}</h1><p className="muted">{children}</p></div>; }
function AuthForm({ title, onSubmit, submitLabel, message, error, children }: { title: string; onSubmit: (event: FormEvent) => void; submitLabel: string; message: string; error: string; children: React.ReactNode }) { return <div className="auth-card"><p className="eyebrow">SPORTPASS</p><h1>{title}</h1><form onSubmit={onSubmit}>{children}<button type="submit">{submitLabel}</button></form>{message && <p className="success">{message}</p>}{error && <p className="error">{error}</p>}</div>; }
function Field({ label, type = "text", value, onChange }: { label: string; type?: string; value: string; onChange: (value: string) => void }) { return <label>{label}<input required type={type} value={value} onChange={(event) => onChange(event.target.value)} /></label>; }
function Account({ profile, organizations, mfaSetup, onReload, onSignOut, onStartMfa, onCompleteMfa, error }: { profile: UserProfile | null; organizations: OrganizationMembership[]; mfaSetup: MfaSetup | null; onReload: () => void; onSignOut: () => Promise<void>; onStartMfa: () => Promise<void>; onCompleteMfa: (code: string) => Promise<void>; error: string }) {
  const [mfaCode, setMfaCode] = useState("");
  const [mfaError, setMfaError] = useState("");
  const [mfaMessage, setMfaMessage] = useState("");
  const [mfaBusy, setMfaBusy] = useState(false);

  const startMfa = async () => {
    setMfaBusy(true);
    setMfaError("");
    setMfaMessage("");
    try {
      await onStartMfa();
      setMfaMessage("Scan or manually enter the secret in your authenticator app.");
    } catch (reason) {
      setMfaError(reason instanceof Error ? reason.message : "Unable to start MFA setup");
    } finally {
      setMfaBusy(false);
    }
  };

  const finishMfa = async (event: FormEvent) => {
    event.preventDefault();
    setMfaBusy(true);
    setMfaError("");
    try {
      await onCompleteMfa(mfaCode);
      setMfaCode("");
      setMfaMessage("Authenticator MFA is enabled for this account.");
    } catch (reason) {
      setMfaError(reason instanceof Error ? reason.message : "Unable to enable MFA");
    } finally {
      setMfaBusy(false);
    }
  };

  return <div className="account-card"><p className="eyebrow">SIGNED IN</p><h1>{profile?.displayName ?? "Your account"}</h1><p className="muted">{profile?.email ?? "Loading profile…"}</p>{profile && <div className="profile-grid"><span>Email verified</span><strong>{profile.emailVerified ? "Yes" : "No"}</strong><span>Roles</span><strong>{profile.roles.join(", ") || "participant"}</strong><span>Locale</span><strong>{profile.locale}</strong></div>}<section className="panel"><p className="eyebrow">ORGANIZATION ACCESS</p>{organizations.length ? <ul className="organization-list">{organizations.map((organization) => <li key={organization.organizationId}><strong>{organization.organizationId}</strong><span>{organization.role} · {organization.status}</span></li>)}</ul> : <p className="muted">No organizer organization has been assigned yet.</p>}</section><OrganizerWorkspace organizations={organizations} /><section className="panel"><p className="eyebrow">ACCOUNT SECURITY</p>{mfaSetup ? <><p className="muted">Enter this secret into your authenticator app:</p><code className="secret">{mfaSetup.secretCode}</code><form onSubmit={finishMfa}><Field label="Authenticator code" value={mfaCode} onChange={setMfaCode} /><button type="submit" disabled={mfaBusy}>{mfaBusy ? "Verifying…" : "Enable MFA"}</button></form></> : <button onClick={() => void startMfa()} disabled={mfaBusy}>{mfaBusy ? "Preparing…" : "Set up authenticator MFA"}</button>}{mfaMessage && <p className="success">{mfaMessage}</p>}{mfaError && <p className="error">{mfaError}</p>}</section>{error && <p className="error">{error}</p>}<div className="actions"><button onClick={onReload}>Refresh profile</button><button className="secondary" onClick={() => void onSignOut()}>Sign out</button></div></div>;
}

function eventIdFromPath(pathname: string): string | null {
  const match = pathname.match(/^\/events\/([^/]+)$/);
  return match ? decodeURIComponent(match[1]) : null;
}

function registrationIdFromPath(pathname: string): string | null {
  const match = pathname.match(/^\/registrations\/([^/]+)$/);
  return match ? decodeURIComponent(match[1]) : null;
}
