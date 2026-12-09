import { useEffect, useMemo, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { ArrowLeft, ArrowRight, CheckCircle2, Clock3, Copy, FileDown, KeyRound, LayoutDashboard, MessageCircle, QrCode, Share2, XCircle } from "lucide-react";

import { Layout } from "@/components/Layout";
import { Button } from "@/components/ui/button";
import { apiRequest, ApiError, API_BASE, downloadGuestTicket, downloadPrivateTicket, resolveCsrfToken, trackApiRequest } from "@/lib/api";
import { formatPaise } from "@/lib/platform-fee";
import { isConfirmationReadRetryableError, isTicketNotReadyError } from "@/lib/registration-ticket";
import { clearCashfreeCheckout } from "@/pages/CashfreeReturn";

const CONFIRMATION_TOKEN_KEY = "sportpass_confirmation_token";
const V2_CONFIRMATION_KEY = "sportpass_v2_confirmation";

interface ConfirmationRegistration {
  confirmationToken?: string;
  claimCode?: string | null;
  v2RegistrationId?: string;
  registrationReference: string;
  amountPaise: number;
  baseAmountPaise?: number;
  platformFeePaise?: number;
  platformFeeBearer?: "ORGANIZER" | "PARTICIPANT";
  participantTotalPaise?: number;
  participantAccountLinked?: boolean;
  v2RegistrationMode?: "account" | "guest";
  status: string;
  checkInStatus?: "checked_in" | "not_checked_in";
  checkedInAt?: string | null;
  paymentStatus: string;
  participant?: { name: string; email?: string | null; phone?: string | null } | null;
  participants?: Array<{ index: number; participant: { name: string; email?: string | null; phone?: string | null } }>;
  participantCount?: number;
  ticket: {
    version: number;
    format: string;
    qrDataUrl?: string;
    qrUrl?: string;
    name?: string | null;
    category?: string | null;
    quantity?: number;
  } | null;
}

interface ConfirmationState extends ConfirmationRegistration {
  event: {
    id?: string;
    name: string;
    date: string;
    location: string;
    whatsappGroupUrl?: string | null;
    address?: string | null;
    description?: string | null;
    organizer?: string;
  };
  paymentSettings: {
    upiId: string;
    payeeName: string;
    instructions: string;
    qrDataUrl?: string;
    upiUri?: string;
  } | null;
  registrations?: ConfirmationRegistration[];
}

const statusDetails: Record<string, { label: string; description: string }> = {
  awaiting_payment: {
    label: "Awaiting payment",
    description: "Your registration is reserved temporarily. Pay the organizer by UPI, then submit your UTR/reference.",
  },
  pending_verification: {
    label: "Pending organizer verification",
    description: "Your payment reference was recorded. The organizer will verify the payment manually.",
  },
  pending_approval: {
    label: "Awaiting organizer approval",
    description: "Your registration request is saved. No payment has been taken. You’ll receive your ticket and QR code by email if the organizer approves it.",
  },
  rejected: {
    label: "Payment not approved",
    description: "The organizer did not approve this payment. Contact the organizer if you think this is incorrect.",
  },
  expired: {
    label: "Registration expired",
    description: "The payment window expired before the organizer could confirm this registration.",
  },
  confirmed: {
    label: "Registration confirmed",
    description: "Your registration is confirmed. Keep this ticket QR ready for event check-in.",
  },
  checked_in: {
    label: "Checked in",
    description: "This registration has been checked in.",
  },
};

const Confirmation = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const storedState = useMemo(() => {
    try {
      const raw = sessionStorage.getItem(V2_CONFIRMATION_KEY);
      return raw ? JSON.parse(raw) as ConfirmationState : null;
    } catch {
      return null;
    }
  }, []);
  const initialState = (location.state as ConfirmationState | null) ?? storedState;
  const [confirmation, setConfirmation] = useState<ConfirmationState | null>(initialState);
  const [token] = useState(() => initialState?.confirmationToken ?? (initialState?.v2RegistrationId ? null : sessionStorage.getItem(CONFIRMATION_TOKEN_KEY)));
  const [loading, setLoading] = useState(Boolean(token));
  const [error, setError] = useState<string | null>(null);
  const [downloadingPdf, setDownloadingPdf] = useState(false);
  const [pdfError, setPdfError] = useState<string | null>(null);
  const [ticketRefresh, setTicketRefresh] = useState(0);
  const [ticketDelayed, setTicketDelayed] = useState(false);
  const [claimCopied, setClaimCopied] = useState(false);
  const [registrationCopied, setRegistrationCopied] = useState(false);
  const [pdfDownloaded, setPdfDownloaded] = useState(false);
  const [shareFeedback, setShareFeedback] = useState<"shared" | "copied" | null>(null);

  useEffect(() => {
    const eventId = confirmation?.event?.id;
    const completed = confirmation?.status === "confirmed"
      || confirmation?.status === "checked_in"
      || confirmation?.paymentStatus === "paid"
      || confirmation?.paymentStatus === "not_required";
    if (eventId && confirmation?.v2RegistrationId && completed) {
      clearCashfreeCheckout(eventId);
    }
  }, [confirmation]);

  useEffect(() => {
    const isV2 = Boolean(initialState?.v2RegistrationId);
    if (!token && !isV2) {
      setLoading(false);
      return;
    }
    if (token) sessionStorage.setItem(CONFIRMATION_TOKEN_KEY, token);
    const controller = new AbortController();
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let ticketAttempts = 0;
    let confirmationAttempts = 0;
    setTicketDelayed(false);
    const loadConfirmation = async () => {
      try {
        if (isV2 && initialState?.v2RegistrationId) {
          // Guest creation returns the authoritative confirmation state in the
          // same response as the credential. If a credential was lost while
          // navigating, do not accidentally make an unauthenticated guest
          // page call the private account route and replace the success page
          // with a misleading generic error. The emailed ticket remains the
          // recovery path while this page is refreshed.
          const isGuestV2 = initialState.v2RegistrationMode === "guest"
            || (!initialState.v2RegistrationMode && Boolean(initialState.claimCode));
          if (!token && isGuestV2) {
            setError(null);
            setLoading(false);
            return;
          }
          const status = token
            ? await apiRequest<{ status: string; paymentStatus: string; registrationReference?: string; registrations?: Array<{ registrationId: string; registrationReference?: string; status: string; paymentStatus: string }> }>(`/guest/registrations/${encodeURIComponent(initialState.v2RegistrationId)}/status`, {
              method: "POST",
              signal: controller.signal,
              body: JSON.stringify({ confirmationToken: token }),
            })
            : await apiRequest<{ status: string; paymentStatus: string; registrationReference?: string; registrations?: Array<{ registrationId: string; registrationReference?: string; status: string; paymentStatus: string }> }>(`/registrations/${encodeURIComponent(initialState.v2RegistrationId)}`, { signal: controller.signal });
          const currentChildren = initialState.registrations?.length ? initialState.registrations : [initialState];
          const childStatuses = status.registrations?.length ? status.registrations : [{ registrationId: initialState.v2RegistrationId, registrationReference: status.registrationReference, status: status.status, paymentStatus: status.paymentStatus }];
          const updatedChildren: ConfirmationRegistration[] = [];
          let missingTicket = false;
          for (const child of currentChildren) {
            const childStatus = childStatuses.find((entry) => entry.registrationId === child.v2RegistrationId) ?? childStatuses[updatedChildren.length];
            let ticket: ConfirmationRegistration["ticket"] = null;
            const childToken = child.confirmationToken || token;
            try {
              const access = childToken
                ? await apiRequest<{ qrDataUrl?: string; qrUrl?: string; status?: string }>(`/guest/registrations/${encodeURIComponent(child.v2RegistrationId ?? initialState.v2RegistrationId)}/ticket`, {
                  method: "POST",
                  signal: controller.signal,
                  body: JSON.stringify({ confirmationToken: childToken }),
                })
                : await apiRequest<{ qrDataUrl?: string; qrUrl?: string; status?: string }>(`/registrations/${encodeURIComponent(child.v2RegistrationId ?? initialState.v2RegistrationId)}/ticket`, { signal: controller.signal });
              const qrDataUrl = access.qrDataUrl ?? access.qrUrl;
              if (qrDataUrl) ticket = { version: 1, format: "png", qrDataUrl, name: child.ticket?.name ?? null, category: child.ticket?.category ?? null };
            } catch (ticketError) {
              if (!isTicketNotReadyError(ticketError) && !isConfirmationReadRetryableError(ticketError)) throw ticketError;
            }
            const childConfirmed = childStatus?.status === "confirmed" || childStatus?.status === "checked_in";
            if (!ticket && childConfirmed) missingTicket = true;
            updatedChildren.push({
              ...child,
              v2RegistrationId: childStatus?.registrationId ?? child.v2RegistrationId,
              registrationReference: childStatus?.registrationReference ?? child.registrationReference,
              status: childStatus?.status ?? child.status,
              paymentStatus: childStatus?.paymentStatus === "free" ? "not_required" : childStatus?.paymentStatus ?? child.paymentStatus,
              ticket: ticket ?? (child.ticket?.qrDataUrl ? child.ticket : null),
            });
          }
          const primaryChild = updatedChildren[0] ?? initialState;
          setConfirmation((current) => current ? {
            ...current,
            ...primaryChild,
            registrationReference: status.registrationReference ?? primaryChild.registrationReference ?? current.registrationReference,
            status: status.status,
            paymentStatus: status.paymentStatus === "free" ? "not_required" : status.paymentStatus,
            registrations: updatedChildren,
          } : current);
          if (missingTicket && status.status === "confirmed" && !controller.signal.aborted) {
            if (ticketAttempts++ < 40) {
              retryTimer = setTimeout(() => void loadConfirmation(), ticketAttempts < 6 ? 2000 : 10000);
            } else {
              setTicketDelayed(true);
            }
          }
          setError(null);
          return;
        }
        const result = await apiRequest<Omit<ConfirmationState, "confirmationToken">>("/registrations/confirmation", {
          method: "POST",
          signal: controller.signal,
          body: JSON.stringify({ confirmation_token: token }),
        });
        setConfirmation((current) => ({
          ...result,
          confirmationToken: token,
          claimCode: result.claimCode ?? current?.claimCode,
          registrations: result.registrations?.map((child, index) => ({
            ...child,
            confirmationToken: child.confirmationToken ?? current?.registrations?.[index]?.confirmationToken,
            claimCode: child.claimCode ?? current?.registrations?.[index]?.claimCode,
          })) ?? current?.registrations,
        }));
        setError(null);
      } catch (loadError) {
        if (isV2 && initialState && isConfirmationReadRetryableError(loadError) && !controller.signal.aborted) {
          // The registration response is already a confirmed server response.
          // Keep it on screen while the status/ticket read catches up instead
          // of showing "Could not load registration" and encouraging a second
          // registration attempt.
          setError(null);
          if (confirmationAttempts++ < 40) {
            retryTimer = setTimeout(() => void loadConfirmation(), confirmationAttempts < 6 ? 2000 : 10000);
          } else {
            setTicketDelayed(true);
          }
          return;
        }
        if (loadError instanceof ApiError && loadError.status === 404) sessionStorage.removeItem(CONFIRMATION_TOKEN_KEY);
        if (!controller.signal.aborted) setError(loadError instanceof Error ? loadError.message : "Could not load this registration");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    };
    void loadConfirmation();
    return () => {
      controller.abort();
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, [initialState, token, ticketRefresh]);

  if (!token && !initialState) return <Navigate to="/" replace />;
  if (loading || !confirmation) return <Layout><div className="py-20 text-center text-muted-foreground">Loading your registration…</div></Layout>;
  if (error) return <Layout><div className="mx-auto max-w-xl px-4 py-20 text-center"><h1 className="mb-3 text-2xl font-bold">Could not load registration</h1><p className="mb-6 text-muted-foreground">{error}</p><Button onClick={() => navigate("/")}>Return to Explore</Button></div></Layout>;

  const details = (confirmation.status === "rejected" && confirmation.amountPaise === 0 ? { label: "Registration request not approved", description: "The organizer did not approve your registration request. No payment was taken. Contact the organizer if you need help." } : statusDetails[confirmation.status]) ?? {
    label: confirmation.status,
    description: "Your registration status is being processed.",
  };
  const isConfirmed = confirmation.status === "confirmed" || confirmation.status === "checked_in";
  const isBatch = (confirmation.registrations?.length ?? 0) > 1;
  const allEntriesConfirmed = isBatch && confirmation.registrations?.every((entry) => entry.status === "confirmed" || entry.status === "checked_in") === true;
  const StatusIcon = confirmation.status === "rejected" || confirmation.status === "expired" ? XCircle : isConfirmed ? CheckCircle2 : Clock3;

  const downloadTicketPdf = async (ticketToken: string | undefined, filename: string) => {
    setDownloadingPdf(true);
    setPdfError(null);
    try {
      // V2 returns an authenticated registration reference rather than the V1
      // confirmation token. Keep the same button and download behavior for
      // participants while using the V2 short-lived S3 URL bridge.
      if (confirmation.v2RegistrationId && ticketToken) {
        await downloadGuestTicket(confirmation.v2RegistrationId, ticketToken, filename);
        setPdfDownloaded(true);
        window.setTimeout(() => setPdfDownloaded(false), 1800);
        return;
      }
      if (!ticketToken) {
        await downloadPrivateTicket(confirmation.v2RegistrationId ?? confirmation.registrationReference, filename);
        setPdfDownloaded(true);
        window.setTimeout(() => setPdfDownloaded(false), 1800);
        return;
      }
      const csrf = await resolveCsrfToken();
      const response = await trackApiRequest(() => fetch(`${API_BASE}/registrations/confirmation/ticket.pdf`, {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          ...(csrf ? { "X-CSRF-Token": csrf } : {}),
        },
        body: JSON.stringify({ confirmation_token: ticketToken }),
      }));
      if (!response.ok) {
        const body = await response.json().catch(() => null) as { detail?: string } | null;
        throw new Error(body?.detail ?? "Could not download the ticket PDF");
      }
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
      setPdfDownloaded(true);
      window.setTimeout(() => setPdfDownloaded(false), 1800);
    } catch (downloadError) {
      setPdfError(downloadError instanceof Error ? downloadError.message : "Could not download the ticket PDF");
    } finally {
      setDownloadingPdf(false);
    }
  };

  const copyClaimCode = async () => {
    if (!confirmation.claimCode) return;
    try {
      await navigator.clipboard.writeText(confirmation.claimCode);
      setClaimCopied(true);
      window.setTimeout(() => setClaimCopied(false), 1800);
    } catch {
      // The code remains visible so it can be copied manually if clipboard access is unavailable.
    }
  };

  const copyRegistrationReference = async () => {
    try {
      await navigator.clipboard.writeText(confirmation.registrationReference);
      setRegistrationCopied(true);
      window.setTimeout(() => setRegistrationCopied(false), 1800);
    } catch {
      // The reference remains visible so it can be copied manually if clipboard access is unavailable.
    }
  };

  const shareConfirmation = async () => {
    const shareText = `${confirmation.event.name} registration: ${confirmation.registrationReference}`;
    try {
      if (navigator.share) {
        await navigator.share({ title: "SportPass registration", text: shareText });
        setShareFeedback("shared");
      } else {
        await navigator.clipboard.writeText(shareText);
        setShareFeedback("copied");
      }
      window.setTimeout(() => setShareFeedback(null), 1800);
    } catch (shareError) {
      if (shareError instanceof DOMException && shareError.name === "AbortError") return;
      try {
        await navigator.clipboard.writeText(shareText);
        setShareFeedback("copied");
        window.setTimeout(() => setShareFeedback(null), 1800);
      } catch {
        // Sharing is optional; the registration reference remains available on the page.
      }
    }
  };

  const participantAccountLinked = confirmation.participantAccountLinked === true;

  return (
    <Layout>
      <div className="confirmation-page mx-auto max-w-4xl px-3 py-6 text-center sm:px-4 sm:py-10">
        <div className={`confirmation-status mx-auto mb-3 flex h-14 w-14 items-center justify-center rounded-full sm:mb-4 sm:h-16 sm:w-16 ${confirmation.status === "rejected" || confirmation.status === "expired" ? "bg-destructive/15" : isConfirmed ? "bg-accent/15" : "bg-primary/15"}`}>
          <StatusIcon className={`h-7 w-7 sm:h-8 sm:w-8 ${confirmation.status === "rejected" || confirmation.status === "expired" ? "text-destructive" : isConfirmed ? "text-accent" : "text-primary"}`} />
        </div>

        <h1 className="confirmation-title mb-1 text-2xl font-extrabold tracking-tight sm:text-3xl">{details.label}</h1>
        <p className="confirmation-description mx-auto mb-5 max-w-2xl text-sm text-muted-foreground sm:mb-7 sm:text-base">{details.description}</p>

        <div className="confirmation-card overflow-hidden rounded-xl border bg-card text-left shadow-sm">
          <div className="confirmation-event-header bg-primary px-4 py-4 sm:px-6 sm:py-5">
            <p className="text-base font-bold text-primary-foreground sm:text-lg">{confirmation.event.name}</p>
            <p className="text-xs text-primary-foreground/80 sm:text-sm">{confirmation.event.date} · {confirmation.event.location}</p>
          </div>

          {isBatch && confirmation.registrations && <div className="border-b bg-muted/30 px-6 py-5"><div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-start"><div><p className="font-semibold">Entries in this order ({confirmation.registrations.length})</p><p className="mt-1 text-sm text-muted-foreground">Each entry has one registration, payment amount, check-in record, and ticket QR.</p></div><div className="text-left sm:text-right"><p className="text-xs uppercase tracking-wide text-muted-foreground">Total amount</p><p className="text-xl font-bold text-primary">₹{(confirmation.amountPaise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</p></div></div><div className="mt-4 space-y-3">{confirmation.registrations.map((entry, index) => { const entryConfirmed = entry.status === "confirmed" || entry.status === "checked_in"; const entryStatus = statusDetails[entry.status]?.label ?? entry.status.replace("_", " "); const entryCheckIn = entry.checkInStatus === "checked_in" ? `Checked in${entry.checkedInAt ? ` · ${new Date(entry.checkedInAt).toLocaleString("en-IN")}` : ""}` : "Not checked in"; const memberNames = entry.participants?.map((member) => member.participant.name).join(" · ") || entry.participant?.name || "Your registration"; return <div key={entry.registrationReference} className="rounded-xl border bg-card p-4"><div className="flex items-start justify-between gap-3"><div><p className="font-semibold">Entry {index + 1}: {memberNames}</p><p className="mt-1 text-xs text-muted-foreground">{entry.ticket?.name ?? "Ticket"}{entry.ticket?.category ? ` · ${entry.ticket.category}` : ""}</p></div><span className={`text-xs font-semibold ${entryConfirmed ? "text-accent" : "text-muted-foreground"}`}>{entryStatus}</span></div><div className="mt-3 grid grid-cols-2 gap-3 border-t pt-3 text-xs sm:grid-cols-5"><div><p className="uppercase tracking-wide text-muted-foreground">Members</p><p className="mt-1 font-medium">{memberNames}</p></div><div><p className="uppercase tracking-wide text-muted-foreground">Registration reference</p><p className="mt-1 break-all font-mono font-medium">{entry.registrationReference}</p></div><div><p className="uppercase tracking-wide text-muted-foreground">Status</p><p className="mt-1 font-medium">{entryStatus}</p></div><div><p className="uppercase tracking-wide text-muted-foreground">Check-in</p><p className="mt-1 font-medium">{entryCheckIn}</p></div><div><p className="uppercase tracking-wide text-muted-foreground">Amount</p><p className="mt-1 font-semibold text-primary">₹{(entry.amountPaise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</p></div></div></div>; })}</div></div>}

          {isBatch && confirmation.registrations?.some((entry) => entry.claimCode) && <div className="border-b bg-amber-50 px-6 py-5 dark:bg-amber-950/20"><div className="flex items-start gap-3"><KeyRound className="mt-0.5 h-5 w-5 shrink-0 text-amber-700 dark:text-amber-300" /><div><p className="font-semibold text-amber-950 dark:text-amber-100">Guest claim codes</p><p className="mt-1 text-sm text-amber-900/80 dark:text-amber-100/80">Use each code with its registration reference in your participant dashboard to link the guest entries.</p><div className="mt-3 space-y-2">{confirmation.registrations.filter((entry) => entry.claimCode).map((entry) => <div key={entry.registrationReference} className="flex flex-wrap items-center gap-2 text-sm"><code className="rounded bg-white px-2 py-1 font-mono font-bold dark:bg-slate-900">{entry.registrationReference}</code><span className="text-muted-foreground">·</span><code className="rounded bg-white px-2 py-1 font-mono font-bold tracking-wider dark:bg-slate-900">{entry.claimCode}</code></div>)}</div></div></div></div>}

          {isBatch && <div className="border-b bg-primary/5 px-6 py-5"><p className="font-semibold">Download your entry tickets</p><p className="mt-1 text-sm text-muted-foreground">Each entry has one QR code. Download all {confirmation.registrations?.length ?? 0} entry tickets together in one PDF.</p>{allEntriesConfirmed ? <Button type="button" size="sm" className={`confirmation-action-button mt-4 gap-2 ${pdfDownloaded ? "confirmation-action-button--success" : ""}`} onClick={() => void downloadTicketPdf(token, "sportpass-tickets.pdf")} disabled={downloadingPdf}><FileDown className="h-4 w-4" /> {downloadingPdf ? "Preparing tickets…" : pdfDownloaded ? "Downloaded" : "Download all tickets PDF"}</Button> : <p className="mt-3 text-xs text-muted-foreground">The combined PDF will be available after every entry is confirmed.</p>}{confirmation.event.whatsappGroupUrl && <Button asChild type="button" size="sm" variant="outline" className="ml-2 mt-4 gap-2"><a href={confirmation.event.whatsappGroupUrl} target="_blank" rel="noreferrer"><MessageCircle className="h-4 w-4" /> Join WhatsApp group</a></Button>}{pdfError && <p className="mt-3 text-sm text-destructive">{pdfError}</p>}</div>}

          <div className="space-y-4 p-4 sm:space-y-5 sm:p-6">
            {!isBatch && <div className="grid grid-cols-1 gap-4 text-sm sm:grid-cols-2 sm:gap-x-8 sm:gap-y-5">
              <div>
                <p className="mb-0.5 text-[11px] uppercase tracking-wide text-muted-foreground sm:mb-1 sm:text-xs">Participant</p>
                <p className="font-semibold">{confirmation.participant?.name ?? "Your registration"}</p>
                {confirmation.participants && confirmation.participants.length > 1 && <p className="mt-1 text-sm text-muted-foreground">Members: {confirmation.participants.map((member) => member.participant.name).join(" · ")}</p>}
              </div>
              <div>
                <p className="mb-0.5 text-[11px] uppercase tracking-wide text-muted-foreground sm:mb-1 sm:text-xs">Registration reference</p>
                <div className="confirmation-reference-row flex flex-wrap items-center gap-2">
                  <p className="font-mono font-semibold">{confirmation.registrationReference}</p>
                  <Button type="button" size="sm" variant="outline" className={`confirmation-copy-button h-8 gap-1.5 px-2.5 ${registrationCopied ? "confirmation-copy-button--copied" : ""}`} onClick={() => void copyRegistrationReference()} aria-label="Copy registration reference">
                    <Copy className="h-3.5 w-3.5" /> {registrationCopied ? "Copied" : "Copy"}
                  </Button>
                </div>
              </div>
              <div>
                <p className="mb-0.5 text-[11px] uppercase tracking-wide text-muted-foreground sm:mb-1 sm:text-xs">Status</p>
                <p className="font-semibold">{details.label}</p>
              </div>
              <div>
                <p className="mb-0.5 text-[11px] uppercase tracking-wide text-muted-foreground sm:mb-1 sm:text-xs">Check-in</p>
                <p className="font-semibold">{confirmation.checkInStatus === "checked_in" ? `Checked in${confirmation.checkedInAt ? ` · ${new Date(confirmation.checkedInAt).toLocaleString("en-IN")}` : ""}` : "Not checked in"}</p>
              </div>
              <div className="sm:col-span-2">
                <p className="mb-0.5 text-[11px] uppercase tracking-wide text-muted-foreground sm:mb-1 sm:text-xs">Amount</p>
                {confirmation.platformFeeBearer === "PARTICIPANT" && (confirmation.platformFeePaise ?? 0) > 0 ? (
                  <div className="mt-1 max-w-sm space-y-1.5">
                    <div className="flex items-center justify-between gap-6 text-xs text-muted-foreground"><span>Registration fee</span><span className="tabular-nums">{formatPaise(confirmation.baseAmountPaise ?? confirmation.amountPaise)}</span></div>
                    <div className="flex items-center justify-between gap-6 text-xs text-muted-foreground"><span>SportPass fee</span><span className="tabular-nums">{formatPaise(confirmation.platformFeePaise ?? 0)}</span></div>
                    <div className="flex items-center justify-between gap-6 border-t pt-1.5"><span className="font-semibold">Total</span><p className="text-lg font-bold tabular-nums text-primary">{formatPaise(confirmation.participantTotalPaise ?? confirmation.amountPaise)}</p></div>
                  </div>
                ) : (
                  <p className="text-lg font-bold text-primary">₹{(confirmation.amountPaise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</p>
                )}
              </div>
            </div>}

            {!isBatch && confirmation.claimCode ? <div className="flex items-start gap-3 rounded-xl border border-amber-300 bg-amber-50 p-4 dark:border-amber-900/60 dark:bg-amber-950/20"><KeyRound className="mt-0.5 h-5 w-5 shrink-0 text-amber-700 dark:text-amber-300" /><div className="min-w-0 flex-1"><p className="font-semibold text-amber-950 dark:text-amber-100">Save your guest claim code</p><p className="mt-1 text-sm text-amber-900/80 dark:text-amber-100/80">Use this code with your registration reference in your participant dashboard to link this guest registration to your account.</p><div className="mt-3 flex flex-wrap items-center gap-2"><code className="rounded-md bg-white px-3 py-2 font-mono text-sm font-bold tracking-wider text-foreground shadow-sm dark:bg-slate-900">{confirmation.claimCode}</code><Button type="button" size="sm" variant="outline" className="gap-2" onClick={() => void copyClaimCode()}><Copy className="h-3.5 w-3.5" /> {claimCopied ? "Copied" : "Copy code"}</Button></div><p className="mt-2 text-xs text-amber-900/70 dark:text-amber-100/70">The code expires after 7 days and can be used once.</p></div></div> : !isBatch && participantAccountLinked ? <div className="flex items-start gap-3 rounded-xl border border-accent/30 bg-accent/5 p-4"><CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-accent" /><div><p className="font-semibold">Saved to your participant account</p><p className="mt-1 text-sm text-muted-foreground">You can access this registration, ticket, and results from your dashboard. No claim code is needed.</p></div></div> : !isBatch && <div className="flex items-start gap-3 rounded-xl border border-sky-200 bg-sky-50 p-4 dark:border-sky-900/60 dark:bg-sky-950/20"><CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-sky-700 dark:text-sky-300" /><div><p className="font-semibold text-sky-950 dark:text-sky-100">Registration saved</p><p className="mt-1 text-sm text-sky-900/80 dark:text-sky-100/80">Keep this confirmation page and your registration reference. Sign in later to link this registration to your participant account.</p></div></div>}

            {["awaiting_payment", "pending_verification"].includes(confirmation.status) && confirmation.paymentSettings && <div className="rounded-xl border border-primary/20 bg-primary/5 p-4">
              <div className="flex items-start gap-3">
                <span className="mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-primary/10 text-primary"><Clock3 className="h-4 w-4" /></span>
                <div className="min-w-0">
                  <p className="text-sm font-bold">Manual UPI payment</p>
                  <p className="mt-1 text-sm text-muted-foreground">Pay {confirmation.paymentSettings.payeeName} at <span className="break-all font-semibold text-foreground">{confirmation.paymentSettings.upiId}</span>.</p>
                  <p className="mt-2 text-xs leading-5 text-muted-foreground">{confirmation.paymentSettings.instructions}</p>
                </div>
              </div>
            </div>}

            {!isBatch && isConfirmed && confirmation.ticket && <div className="confirmation-ticket border-t border-dashed pt-5 text-center">
              <p className="mb-3 flex items-center justify-center gap-2 text-sm font-semibold"><QrCode className="h-4 w-4 text-accent" /> Event ticket QR</p>
              <img src={confirmation.ticket.qrDataUrl} alt="SportPass event ticket QR" className="confirmation-ticket__qr mx-auto h-56 w-56 rounded-lg bg-white p-2" />
              <div className="mt-4 flex flex-wrap justify-center gap-2">
                <Button type="button" size="sm" className={`confirmation-action-button gap-2 ${pdfDownloaded ? "confirmation-action-button--success" : ""}`} onClick={() => void downloadTicketPdf(token, `sportpass-ticket-${confirmation.registrationReference}.pdf`)} disabled={downloadingPdf}>
                  <FileDown className="h-4 w-4" /> {downloadingPdf ? "Preparing PDF…" : pdfDownloaded ? "Downloaded" : "Download ticket PDF"}
                </Button>
                <Button type="button" size="sm" variant="outline" className={`confirmation-action-button gap-2 ${shareFeedback ? "confirmation-action-button--success" : ""}`} onClick={() => void shareConfirmation()}>
                  <Share2 className="h-4 w-4" /> {shareFeedback === "shared" ? "Shared" : shareFeedback === "copied" ? "Copied" : "Share"}
                </Button>
                {confirmation.event.whatsappGroupUrl && <Button asChild type="button" size="sm" variant="outline" className="gap-2"><a href={confirmation.event.whatsappGroupUrl} target="_blank" rel="noreferrer"><MessageCircle className="h-4 w-4" /> Join WhatsApp group</a></Button>}
              </div>
              {pdfError && <p className="mt-3 text-sm text-destructive">{pdfError}</p>}
              <p className="mt-3 text-xs text-muted-foreground">The PDF includes your event, registration, organizer details, and this QR. The QR contains only an opaque ticket credential.</p>
            </div>}

            {isConfirmed && !confirmation.ticket && <div className="border-t border-dashed py-6 text-center text-sm" role="status" aria-live="polite">
              {!ticketDelayed && <span className="mx-auto mb-3 block h-8 w-8 animate-spin rounded-full border-2 border-primary/20 border-t-primary motion-reduce:animate-none" aria-hidden="true" />}
              <p className="font-semibold">{ticketDelayed ? "Your ticket is taking longer than expected" : "Preparing your ticket and QR…"}</p>
              <p className="mt-2 text-muted-foreground">Your registration is confirmed. {ticketDelayed ? "Check again shortly; you do not need to register again." : "Your QR will appear here automatically when it is ready."}</p>
              {ticketDelayed && <Button type="button" size="sm" variant="outline" className="mt-3" onClick={() => setTicketRefresh((value) => value + 1)}>Check again</Button>}
            </div>}
          </div>
        </div>

        <div className="mt-5 flex flex-col-reverse justify-center gap-3 sm:mt-6 sm:flex-row">
          <Button size="lg" variant="outline" className="w-full gap-2 sm:w-auto" onClick={() => navigate(-1)}>
            <ArrowLeft className="h-4 w-4" /> Back
          </Button>
          {isConfirmed && !isBatch && confirmation.event.id && <Button size="lg" variant="outline" className="w-full gap-2 sm:w-auto" onClick={() => navigate(`/event/${encodeURIComponent(confirmation.event.id!)}`)}>
            Register another participant <ArrowRight className="h-4 w-4" />
          </Button>}
          <Button size="lg" variant={isConfirmed ? "default" : "secondary"} className="w-full gap-2 sm:w-auto" onClick={() => navigate("/dashboard")}>
            <LayoutDashboard className="h-4 w-4" /> View dashboard
          </Button>
        </div>
      </div>
    </Layout>
  );
};

export default Confirmation;
