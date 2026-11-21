import { FormEvent, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, ShieldCheck } from "lucide-react";
import { Link } from "react-router-dom";
import { toast } from "sonner";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { useAuth } from "@/contexts/AuthContext";
import { apiRequest } from "@/lib/api";

type GuestPreview = {
  registrationReference: string;
  status: string;
  paymentStatus: string;
  ticketAccessWillBeRevoked: boolean;
  paymentRecordWillBeRetained: boolean;
  warning: string;
};

type PrivacyRequestStatus = { id: string; requestType: string; status: string; requestedAt: string; resolvedAt: string | null; resolutionNote: string | null };

const PrivacyRequest = () => {
  const { user } = useAuth();
  const [email, setEmail] = useState(user?.email ?? "");
  const [reference, setReference] = useState("");
  const [token, setToken] = useState("");
  const [details, setDetails] = useState("");
  const [requestType, setRequestType] = useState("erasure");
  const [preview, setPreview] = useState<GuestPreview | null>(null);
  const [acknowledge, setAcknowledge] = useState(false);
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [completed, setCompleted] = useState<string | null>(null);
  const [requestStatuses, setRequestStatuses] = useState<PrivacyRequestStatus[]>([]);

  useEffect(() => {
    if (!user) return;
    setEmail((current) => current || user.email || "");
    void apiRequest<PrivacyRequestStatus[]>("/privacy/requests/me").then(setRequestStatuses).catch(() => undefined);
  }, [user]);

  const previewGuest = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy(true);
    try {
      const result = await apiRequest<GuestPreview>("/privacy/guest/preview", {
        method: "POST",
        body: JSON.stringify({ registration_reference: reference.trim(), confirmation_token: token.trim(), email: email.trim() }),
      });
      setPreview(result);
      setCompleted(null);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "We could not verify this guest registration.");
    } finally {
      setBusy(false);
    }
  };

  const eraseGuest = async () => {
    setBusy(true);
    try {
      const result = await apiRequest<{ message: string }>("/privacy/guest/erase", {
        method: "POST",
        body: JSON.stringify({ registration_reference: reference.trim(), confirmation_token: token.trim(), email: email.trim(), confirmation, acknowledge }),
      });
      setCompleted(result.message);
      setPreview(null);
      setConfirmation("");
      setAcknowledge(false);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "We could not erase this guest registration.");
    } finally {
      setBusy(false);
    }
  };

  const submitRequest = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy(true);
    try {
      const result = await apiRequest<{ requestId: string; message: string }>("/privacy/requests", {
        method: "POST",
        body: JSON.stringify({ request_type: requestType, email: email.trim() || null, registration_reference: reference.trim() || null, details: details.trim() || null }),
      });
      setCompleted(`${result.message} Request ID: ${result.requestId}`);
      setDetails("");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "We could not submit your privacy request.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="min-h-screen bg-muted/20 px-4 py-10">
      <div className="mx-auto max-w-3xl space-y-6">
        <div>
          <p className="text-sm font-semibold uppercase tracking-wider text-primary">SportPass India privacy</p>
          <h1 className="mt-2 text-3xl font-extrabold tracking-tight">Manage your personal data</h1>
          <p className="mt-2 text-muted-foreground">Use a private confirmation link to erase a guest registration, or submit a request for review.</p>
        </div>

        {completed && <div className="flex items-start gap-3 rounded-xl border border-emerald-300 bg-emerald-50 p-4 text-sm text-emerald-900"><CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0" /><p>{completed}</p></div>}

        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><ShieldCheck className="h-5 w-5 text-primary" />Erase a guest registration</CardTitle><CardDescription>Use the registration reference, participant email, and private confirmation token from the guest confirmation. Do not share the token.</CardDescription></CardHeader>
          <CardContent>
            <form onSubmit={previewGuest} className="space-y-4">
              <div className="grid gap-4 sm:grid-cols-2"><div className="space-y-2"><Label htmlFor="privacy-email">Participant email</Label><Input id="privacy-email" type="email" value={email} onChange={(event) => setEmail(event.target.value)} required maxLength={320} /></div><div className="space-y-2"><Label htmlFor="privacy-reference">Registration reference</Label><Input id="privacy-reference" value={reference} onChange={(event) => setReference(event.target.value)} required maxLength={160} /></div></div>
              <div className="space-y-2"><Label htmlFor="privacy-token">Private confirmation token</Label><Input id="privacy-token" value={token} onChange={(event) => setToken(event.target.value)} required maxLength={256} autoComplete="off" /></div>
              <Button type="submit" disabled={busy}>{busy ? "Verifying…" : "Review deletion impact"}</Button>
            </form>
            {preview && <div className="mt-5 space-y-4 rounded-xl border border-destructive/30 bg-destructive/5 p-4 text-sm"><div className="flex items-start gap-3"><AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-destructive" /><p className="font-semibold text-destructive">This action cannot be undone.</p></div><p>{preview.warning}</p><ul className="list-disc space-y-1 pl-5 text-muted-foreground"><li>Registration status: {preview.status}</li><li>Payment status: {preview.paymentStatus}</li><li>Payment record retained: {preview.paymentRecordWillBeRetained ? "yes, where required" : "no payment record found"}</li></ul><label className="flex items-start gap-3 leading-6"><input type="checkbox" checked={acknowledge} onChange={(event) => setAcknowledge(event.target.checked)} className="mt-1 h-4 w-4 accent-destructive" /><span>I understand that this revokes the guest ticket and does not automatically cancel or refund a payment.</span></label><div className="space-y-2"><Label htmlFor="privacy-delete-confirmation">Type DELETE to confirm</Label><Input id="privacy-delete-confirmation" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} /></div><Button type="button" variant="destructive" disabled={busy || !acknowledge || confirmation !== "DELETE"} onClick={() => void eraseGuest()}>Erase guest registration data</Button></div>}
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle>Submit another privacy request</CardTitle><CardDescription>For access, correction, consent withdrawal, organizer/admin account erasure, or a grievance. We will verify the request and respond through your contact details.</CardDescription></CardHeader>
          <CardContent><form onSubmit={submitRequest} className="space-y-4"><div className="grid gap-4 sm:grid-cols-2"><div className="space-y-2"><Label htmlFor="privacy-request-type">Request type</Label><select id="privacy-request-type" value={requestType} onChange={(event) => setRequestType(event.target.value)} className="flex h-10 w-full rounded-md border bg-background px-3 text-sm"><option value="erasure">Erasure</option><option value="access">Access my data</option><option value="correction">Correct my data</option><option value="withdrawal">Withdraw consent</option><option value="grievance">Privacy grievance</option></select></div><div className="space-y-2"><Label htmlFor="privacy-request-email">Contact email</Label><Input id="privacy-request-email" type="email" value={email} onChange={(event) => setEmail(event.target.value)} required maxLength={320} /></div></div><div className="space-y-2"><Label htmlFor="privacy-details">Details</Label><Textarea id="privacy-details" value={details} onChange={(event) => setDetails(event.target.value)} placeholder="Tell us what you need us to review." maxLength={4000} rows={5} /></div><Button type="submit" disabled={busy}>{busy ? "Submitting…" : "Submit privacy request"}</Button></form></CardContent>
        </Card>
        <p className="text-sm text-muted-foreground">Read the <Link to="/privacy-policy" className="font-semibold text-primary underline">Privacy Policy</Link>. Never paste a password, OTP, UPI PIN, or bank credential into this form.</p>
        {user && requestStatuses.length > 0 && <Card><CardHeader><CardTitle>Your privacy requests</CardTitle><CardDescription>Keep this page for the request status and resolution note.</CardDescription></CardHeader><CardContent className="space-y-3">{requestStatuses.map((item) => <div key={item.id} className="rounded-lg border p-3 text-sm"><div className="flex flex-wrap justify-between gap-2"><span className="font-semibold capitalize">{item.requestType}</span><span className="rounded-full bg-muted px-2 py-0.5 capitalize">{item.status.replaceAll("_", " ")}</span></div><p className="mt-1 text-xs text-muted-foreground">Submitted {new Date(item.requestedAt).toLocaleString()}</p>{item.resolutionNote && <p className="mt-2 text-muted-foreground">{item.resolutionNote}</p>}</div>)}</CardContent></Card>}
      </div>
    </main>
  );
};

export default PrivacyRequest;
