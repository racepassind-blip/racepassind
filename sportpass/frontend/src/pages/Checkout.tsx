import { MAX_TICKETS_PER_TRANSACTION } from "@/lib/registration-limits";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { AlertCircle, ArrowLeft, ArrowRight, CheckCircle2, ChevronDown, Clock3, Copy, Download, Minus, Plus, RefreshCw, Shield, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { Layout } from "@/components/Layout";
import { PaymentTransition } from "@/components/PaymentTransition";
import { Button } from "@/components/ui/button";
import { Drawer, DrawerClose, DrawerContent, DrawerDescription, DrawerFooter, DrawerHeader, DrawerTitle } from "@/components/ui/drawer";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useEvent } from "@/hooks/useEvents";
import { useAuth } from "@/contexts/AuthContext";
import type { AddonDefinition, ParticipantFieldConfig } from "@/data/mockEvents";
import { getSportConfig, meetingPointLabel } from "@/data/sportConfig";
import { ApiError, apiRequest } from "@/lib/api";
import { scrollToTop } from "@/lib/scroll";
import { computeSportPassFeePaise, formatPaise } from "@/lib/platform-fee";
import { launchCashfree } from "@/lib/cashfree";
import { ageOnDate, formatBirthDateRange, matchingAgeCategories, type AgeCategoryRule } from "@/lib/age-categories";
import { CASHFREE_RETURN_EVENT_KEY, CASHFREE_CHECKOUT_PREFIX, clearCashfreeCheckout } from "@/pages/CashfreeReturn";

const CONFIRMATION_TOKEN_KEY = "sportpass_confirmation_token";
const V2_CONFIRMATION_KEY = "sportpass_v2_confirmation";
type ResponseValue = string | boolean;
type CartLine = { ticketId: string; quantity: number };
type RiderDraft = {
  key: string;
  entryKey: string;
  participantIndex: number;
  ticketId: string;
  responses: Record<string, ResponseValue>;
  selections: Record<string, { selected?: string; qty?: number }>;
};

type RegistrationMode = "account" | "guest";
type CashfreeFlowState = "idle" | "preparing" | "confirming";

function hasEventEnded(date: string, endDate?: string | null): boolean {
  const end = endDate || date;
  const todayInIndia = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());
  return todayInIndia > end;
}

function requireDateOfBirthField(fields: ParticipantFieldConfig[], enabled: boolean): ParticipantFieldConfig[] {
  if (!enabled) return fields;
  if (fields.some((field) => field.id === "date_of_birth")) {
    return fields.map((field) => field.id === "date_of_birth" ? { ...field, required: true } : field);
  }
  return [...fields, { id: "date_of_birth", label: "Date of birth", type: "date", required: true, predefined: true, order: fields.length + 1 }];
}

type RegistrationResponse = {
  registrationReference: string;
  confirmationToken: string;
  confirmationTokenExpiresAt?: string | null;
  claimCode?: string | null;
  amountPaise: number;
  baseAmountPaise?: number;
  platformFeePaise?: number;
  platformFeeBearer?: "ORGANIZER" | "PARTICIPANT";
  participantTotalPaise?: number;
  quantity?: number;
  status: string;
  approvalRequired?: boolean;
  paymentStatus: string;
  participant?: { name: string; email?: string | null; phone?: string | null } | null;
  ticket?: { name?: string | null; category?: string | null } | null;
  event: { id?: string; name: string; date: string; location: string };
  paymentSettings: {
    method: string;
    upiId: string;
    payeeName: string;
    instructions: string;
    qrImageUrl: string | null;
    upiUri: string;
    qrDataUrl: string;
    currency: string;
    amountPaise: number;
  } | null;
  paymentCollectionMethod?: "DIRECT_UPI" | "CASHFREE_MANAGED";
  participants?: Array<{ index?: number; participant: { name: string; email?: string | null; phone?: string | null } }>;
  v2RegistrationId?: string;
  v2RegistrationMode?: RegistrationMode;
  registrations?: RegistrationResponse[];
};

type BatchRegistrationResponse = RegistrationResponse & { registrations: RegistrationResponse[] };

type V2RegistrationStatus = {
  registrationId: string;
  registrationReference?: string;
  status: string;
  paymentStatus: string;
  checkoutToken?: string | null;
  checkoutUrl?: string | null;
  paymentProviderEnvironment?: string | null;
  paymentSessionStatus?: "pending" | "ready" | "failed" | string | null;
  paymentSessionFailureCode?: "provider_configuration" | "provider_rejected" | "provider_unavailable" | string | null;
  paymentAttemptStatus?: "failed" | string | null;
  paymentAttemptFailureCode?: "payment_failed" | "user_dropped" | "cancelled" | string | null;
  retryQueued?: boolean;
  retryState?: "queued" | "cooldown" | "limited" | "ready" | "terminal" | string;
  retryAfterSeconds?: number;
  reconcileQueued?: boolean;
  reconcileState?: "queued" | "cooldown" | "limited" | "not_ready" | "terminal" | string;
  reconcileAfterSeconds?: number;
  participantPayablePaise?: number;
  registrations?: Array<{
    registrationId: string;
    registrationReference?: string;
    status: string;
    paymentStatus: string;
    participantPayablePaise?: number;
    eventId?: string;
    ticketId?: string;
  }>;
};

const isV2Api = Boolean(import.meta.env.VITE_API_BASE_URL);
const maxTicketsPerTransaction = MAX_TICKETS_PER_TRANSACTION;
const V2_SESSION_POLL_ATTEMPTS = 6;
// Check quickly while the payment worker is likely to be finishing, then back
// off so a slow provider does not turn the checkout page into a tight loop.
const V2_SESSION_POLL_DELAYS_MS = [500, 1_000, 1_500, 2_500, 4_000, 5_000] as const;

export function v2GatewayStatus(status: V2RegistrationStatus): string {
  if (status.paymentStatus === "captured" || status.status === "confirmed") return "successful";
  if (status.paymentStatus === "needs_review" || status.status === "payment_review") return "paid_needs_review";
  if (status.paymentStatus === "expired" || status.status === "expired") return "expired";
  if (status.paymentStatus === "failed" || status.status === "rejected") return "failed";
  if (status.paymentStatus === "refunded" || status.status === "cancelled") return "refunded";
  if (status.paymentSessionStatus === "failed") return "session_failed";
  if (status.paymentAttemptStatus === "failed") return "failed";
  if (status.checkoutToken) return "awaiting";
  return "session_pending";
}

async function requestV2PaymentReconciliation(currentRegistration: RegistrationResponse): Promise<V2RegistrationStatus> {
  if (!currentRegistration.v2RegistrationId) throw new Error("Registration reference is missing");
  const path = currentRegistration.confirmationToken
    ? `/guest/registrations/${encodeURIComponent(currentRegistration.v2RegistrationId)}/reconcile`
    : `/registrations/${encodeURIComponent(currentRegistration.v2RegistrationId)}/reconcile`;
  return apiRequest<V2RegistrationStatus>(path, {
    method: "POST",
    ...(currentRegistration.confirmationToken
      ? { body: JSON.stringify({ confirmationToken: currentRegistration.confirmationToken }) }
      : {}),
  });
}

const EMERGENCY_RIDER_FIELD_IDS = ["emergency_contact_name", "emergency_contact_phone"] as const;
const FALLBACK_FIELDS: ParticipantFieldConfig[] = [
  { id: "full_name", label: "Full name", type: "text", required: true, predefined: true, order: 1 },
  { id: "email", label: "Email", type: "email", required: true, predefined: true, order: 2 },
  { id: "phone", label: "Phone", type: "phone", required: false, predefined: true, order: 3 },
  { id: "date_of_birth", label: "Date of birth", type: "date", required: false, predefined: true, order: 4 },
  { id: "gender", label: "Gender", type: "select", required: false, predefined: true, order: 5, options: ["Male", "Female", "Other", "Prefer not to say"] },
  { id: "jersey_size", label: "Jersey size", type: "select", required: false, predefined: true, order: 6, options: ["XS", "S", "M", "L", "XL", "XXL"] },
  { id: "team_name", label: "Team name", type: "text", required: false, predefined: true, order: 7 },
];

function readCart(eventId: string | undefined, tierId: string | undefined): CartLine[] {
  if (eventId) {
    try {
      const stored = JSON.parse(sessionStorage.getItem(`sportpass_cart_${eventId}`) ?? "null") as CartLine[] | null;
      if (Array.isArray(stored) && stored.length > 0) return stored.filter((line) => line?.ticketId && line.quantity > 0);
    } catch {
      // Fall back to the legacy single-tier route below.
    }
  }
  return tierId ? [{ ticketId: tierId, quantity: 1 }] : [];
}

function rememberCashfreeCheckout(eventId: string, registration: BatchRegistrationResponse): void {
  sessionStorage.setItem(`${CASHFREE_CHECKOUT_PREFIX}${eventId}`, JSON.stringify(registration));
  sessionStorage.setItem(CASHFREE_RETURN_EVENT_KEY, eventId);
}

/**
 * Downloads a UPI QR data URL as a PNG file.
 * The qrDataUrl from the backend is a base64-encoded SVG. We render it onto a
 * canvas first so the user gets a PNG they can upload into any UPI app.
 */
async function downloadQrAsPng(qrDataUrl: string, filename: string): Promise<void> {
  const size = 512;
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas not supported");
  const img = new Image();
  await new Promise<void>((resolve, reject) => {
    img.onload = () => resolve();
    img.onerror = () => reject(new Error("Could not load QR image"));
    img.src = qrDataUrl;
  });
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, size, size);
  ctx.drawImage(img, 0, 0, size, size);
  canvas.toBlob((blob) => {
    if (!blob) return;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }, "image/png");
}

const Checkout = () => {
  const { eventId, tierId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const { user, isParticipant, isInitialized } = useAuth();
  const { data: event, isLoading, isError } = useEvent(eventId);
  const participantLabel = getSportConfig(event?.category).participant_label;
  const steps = ["Tickets", `${participantLabel} details`, event?.paymentCollectionMethod === "CASHFREE_MANAGED" ? "Online Payment" : "UPI Payment"];
  const paymentLinkToken = new URLSearchParams(location.search).get("confirmation_token");
  const [waitlistToken] = useState(() => paymentLinkToken ? null : new URLSearchParams((location.hash ?? "").slice(1)).get("waitlist") || sessionStorage.getItem(`sportpass_waitlist_token_${eventId}`));
  const [offer, setOffer] = useState<{ email: string; name: string; expiresAt: string; waivePayment: boolean } | null>(null);
  const [offerError, setOfferError] = useState("");
  const [offerLoading, setOfferLoading] = useState(Boolean(waitlistToken));
  const [paymentLinkLoading, setPaymentLinkLoading] = useState(Boolean(paymentLinkToken));
  const [cart, setCart] = useState<CartLine[]>(() => waitlistToken ? [] : readCart(eventId, tierId));
  const [riders, setRiders] = useState<RiderDraft[]>([]);
  const [activeRiderIndex, setActiveRiderIndex] = useState(0);
  const [currentStep, setCurrentStep] = useState(0);
  const [loading, setLoading] = useState(false);
  const [validationAttempted, setValidationAttempted] = useState(false);
  const [registration, setRegistration] = useState<BatchRegistrationResponse | null>(null);
  const [utrReference, setUtrReference] = useState("");
  const [registrationMode, setRegistrationMode] = useState<RegistrationMode | null>(null);
  const [qrDownloaded, setQrDownloaded] = useState(false);
  const [priceSheetOpen, setPriceSheetOpen] = useState(false);
  const [gatewayStatus, setGatewayStatus] = useState<string | null>(null);
  const [cashfreeFlowState, setCashfreeFlowState] = useState<CashfreeFlowState>("idle");
  const paymentCheckRef = useRef(false);
  const [paymentCheckError, setPaymentCheckError] = useState(false);
  const [missingPaymentSession, setMissingPaymentSession] = useState(false);
  // Keep the same key when the participant retries after a network/server
  // failure. A new key could create a second booking if the first request was
  // committed but its response did not reach the browser.
  const registrationRequestKeyRef = useRef<string | null>(null);
  const cashfreeLaunchRef = useRef(false);
  const cashfreeAutoLaunchRef = useRef<string | null>(null);
  const confirmationNavigationRef = useRef<string | null>(null);
  const sessionAutoResumeRef = useRef<string | null>(null);
  const [sessionPollRun, setSessionPollRun] = useState(0);
  const [sessionPollTimedOut, setSessionPollTimedOut] = useState(false);
  const [confirmationWaitTimedOut, setConfirmationWaitTimedOut] = useState(false);
  const [sessionRetryAfterSeconds, setSessionRetryAfterSeconds] = useState(0);

  useEffect(() => {
    if (sessionRetryAfterSeconds <= 0) return;
    const timer = window.setInterval(() => {
      setSessionRetryAfterSeconds((seconds) => Math.max(0, seconds - 1));
    }, 1_000);
    return () => window.clearInterval(timer);
  }, [sessionRetryAfterSeconds]);

  useEffect(() => {
    if (cashfreeFlowState !== "confirming" || gatewayStatus !== "verification_pending") {
      setConfirmationWaitTimedOut(false);
      return;
    }
    const timer = window.setTimeout(() => setConfirmationWaitTimedOut(true), 20_000);
    return () => window.clearTimeout(timer);
  }, [cashfreeFlowState, gatewayStatus]);

  useEffect(() => {
    if (!waitlistToken || !eventId) return;
    let cancelled = false;
    if (sessionStorage.getItem(`sportpass_waitlist_token_${eventId}`) !== waitlistToken) {
      sessionStorage.removeItem(`sportpass_waitlist_booking_${eventId}`);
    }
    sessionStorage.setItem(`sportpass_waitlist_token_${eventId}`, waitlistToken);
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    const saved = sessionStorage.getItem(`sportpass_waitlist_booking_${eventId}`);
    if (saved) {
      try { setRegistration(JSON.parse(saved)); setCurrentStep(2); setOfferLoading(false); return; } catch { /* Reload the invitation. */ }
    }
    void apiRequest<{ eventId: string; ticketId: string; email: string; name: string; expiresAt: string; waivePayment: boolean; registration?: BatchRegistrationResponse }>("/waitlist/offer", {
      method: "POST", body: JSON.stringify({ token: waitlistToken }),
    }).then((result) => {
      if (cancelled) return;
      if (result.eventId !== eventId) throw new Error("This invitation belongs to another event.");
      if (result.registration) {
        setRegistration(result.registration);
        setCurrentStep(2);
        if (result.registration.paymentCollectionMethod === "CASHFREE_MANAGED") sessionStorage.setItem(`sportpass_cashfree_checkout_${eventId}`, JSON.stringify(result.registration));
        return;
      }
      setOffer(result);
      setCart([{ ticketId: result.ticketId, quantity: 1 }]);
    }).catch((error) => { if (!cancelled) setOfferError(error instanceof Error ? error.message : "Unable to load invitation"); })
      .finally(() => { if (!cancelled) setOfferLoading(false); });
    return () => { cancelled = true; };
  }, [waitlistToken, eventId]);

  // A payment link sent by the organizer reopens the saved registration. It
  // must not create a second registration or ask the participant to re-enter
  // their details; the confirmation token is the payment link credential.
  useEffect(() => {
    if (!paymentLinkToken || !eventId) return;
    if (isV2Api) {
      try {
        if (JSON.parse(sessionStorage.getItem(`sportpass_cashfree_checkout_${eventId}`) ?? "null")?.v2RegistrationId) {
          setPaymentLinkLoading(false);
          return;
        }
      } catch { /* The restore effect handles invalid saved data. */ }
    }
    let cancelled = false;
    void apiRequest<BatchRegistrationResponse>("/registrations/confirmation", {
      method: "POST",
      body: JSON.stringify({ confirmation_token: paymentLinkToken }),
    }).then((result) => {
      if (cancelled) return;
      if (result.event?.id && result.event.id !== eventId) throw new Error("This payment link belongs to another event.");
      const restored = { ...result, confirmationToken: paymentLinkToken, registrations: result.registrations?.length ? result.registrations : [result] };
      setRegistration(restored);
      if (restored.paymentCollectionMethod === "CASHFREE_MANAGED" && eventId) {
        rememberCashfreeCheckout(eventId, restored);
        setGatewayStatus("verification_pending");
      }
      setCurrentStep(2);
    }).catch((error) => {
      if (!cancelled) setOfferError(error instanceof Error ? error.message : "This payment link is no longer valid.");
    }).finally(() => {
      if (!cancelled) setPaymentLinkLoading(false);
    });
    return () => { cancelled = true; };
  }, [paymentLinkToken, eventId]);

  useEffect(() => {
    if (!eventId) return;
    try {
      const saved = sessionStorage.getItem(`sportpass_cashfree_checkout_${eventId}`);
      const savedRegistration = saved ? JSON.parse(saved) as BatchRegistrationResponse : null;
      const isReturn = new URLSearchParams(location.search).has("cashfree_return");
      if (isV2Api && savedRegistration?.v2RegistrationId) {
        // A confirmed booking is kept separately for the confirmation page.
        // Do not let that old payment session hijack a later visit to the
        // event and skip the participant form.
        let savedConfirmation: { event?: { id?: string }; v2RegistrationId?: string; status?: string; paymentStatus?: string } | null = null;
        try {
          savedConfirmation = JSON.parse(sessionStorage.getItem(V2_CONFIRMATION_KEY) ?? "null");
        } catch {
          savedConfirmation = null;
        }
        const savedIsConfirmed = savedConfirmation?.event?.id === eventId
          && savedConfirmation.v2RegistrationId === savedRegistration.v2RegistrationId
          && (savedConfirmation.status === "confirmed" || savedConfirmation.status === "checked_in" || savedConfirmation.paymentStatus === "paid");
        if (!isReturn && savedIsConfirmed) {
          clearCashfreeCheckout(eventId);
          return;
        }
        if (!savedRegistration.confirmationToken && !isInitialized) return;
        setRegistration(savedRegistration);
        setCurrentStep(2);
        setCashfreeFlowState(isReturn ? "confirming" : "preparing");
        // A return from the provider must check money state before offering a retry.
        if (isReturn && (savedRegistration.confirmationToken || user)) {
          cashfreeAutoLaunchRef.current = savedRegistration.v2RegistrationId;
          // Cashfree's browser return is only a signal. Ask the backend to
          // query Cashfree's signed server API and let the normal capture
          // event path confirm the booking.
          void requestV2PaymentReconciliation(savedRegistration)
            .then((result) => {
              const next = v2GatewayStatus(result);
              setGatewayStatus(["awaiting", "session_pending", "session_failed"].includes(next) ? "verification_pending" : next);
              setSessionPollRun((run) => run + 1);
            })
            .catch(() => { setGatewayStatus("verification_pending"); setPaymentCheckError(true); });
        }
        setGatewayStatus(isReturn ? "verification_pending" : "session_pending");
        return;
      }
      if (!isReturn) return;
      const confirmationToken = paymentLinkToken || savedRegistration?.confirmationToken;
      if (!confirmationToken) { setMissingPaymentSession(true); return; }
      if (savedRegistration) setRegistration(savedRegistration);
      setCurrentStep(2);
      setCashfreeFlowState(isReturn ? "confirming" : "idle");
      setGatewayStatus("verification_pending");
      void apiRequest<{ status: string }>("/registrations/cashfree/status", {
        method: "POST", body: JSON.stringify({ confirmation_token: confirmationToken }),
      }).then(({ status }) => setGatewayStatus(status)).catch(() => setGatewayStatus("verification_pending"));
    } catch { setMissingPaymentSession(true); }
  }, [eventId, location.search, paymentLinkToken, isInitialized, user?.id]);

  useEffect(() => {
    if (isV2Api && registration?.v2RegistrationId) return;
    if (!registration?.confirmationToken || !["pending", "verification_pending", "awaiting"].includes(gatewayStatus || "")) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    let attempts = 0;
    const poll = async () => {
      try {
        const result = await apiRequest<{ status: string }>("/registrations/cashfree/status", {
          method: "POST", body: JSON.stringify({ confirmation_token: registration.confirmationToken }),
        });
        if (!cancelled) setGatewayStatus(result.status);
      } catch { /* Keep the last known state; a timeout is not payment failure. */ }
      if (!cancelled && ++attempts < 12) timer = setTimeout(poll, 10000);
    };
    timer = setTimeout(poll, 5000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [registration?.confirmationToken, registration?.v2RegistrationId, gatewayStatus]);

  useEffect(() => {
    const currentRegistration = registration;
    if (!isV2Api || !currentRegistration?.v2RegistrationId || !["session_pending", "awaiting", "verification_pending"].includes(gatewayStatus || "")) return;
    if (!currentRegistration.confirmationToken && (!isInitialized || !user)) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let attempts = 0;
    setSessionPollTimedOut(false);
    const poll = async () => {
      if (cancelled) return;
      if (document.visibilityState === "hidden") {
        timer = setTimeout(poll, 5_000);
        return;
      }
      attempts += 1;
      try {
        if (paymentCheckRef.current) { timer = setTimeout(poll, 1000); return; }
        const current = await loadV2Status(currentRegistration);
        const rawStatus = v2GatewayStatus(current);
        const returning = new URLSearchParams(location.search).has("cashfree_return");
        const next = returning && ["awaiting", "session_pending", "session_failed"].includes(rawStatus) ? "verification_pending" : rawStatus;
        if (cancelled) return;
        setPaymentCheckError(false);
        setGatewayStatus(next);
        if (next === "successful") {
          setCashfreeFlowState("confirming");
          return;
        }
        if (next === "verification_pending") setCashfreeFlowState("confirming");
        else if (next === "session_pending") setCashfreeFlowState("preparing");
        else setCashfreeFlowState("idle");
        if (!["session_pending", "awaiting", "verification_pending"].includes(next)) return;
        if (next === "awaiting" && current.checkoutToken && cashfreeAutoLaunchRef.current !== currentRegistration.v2RegistrationId && !cashfreeLaunchRef.current) {
          cashfreeAutoLaunchRef.current = currentRegistration.v2RegistrationId;
          try {
            const result = await launchV2CheckoutOnce(current);
            if (result && !result.redirect && !cancelled) {
              const refreshed = await loadV2Status(currentRegistration);
              if (!cancelled) {
                const refreshedStatus = v2GatewayStatus(refreshed);
                setGatewayStatus(refreshedStatus);
                setCashfreeFlowState(refreshedStatus === "successful" ? "confirming" : "idle");
              }
            }
          } catch (error) {
            if (!cancelled) toast.error(error instanceof Error ? error.message : "Could not open Cashfree checkout");
          }
        }
      } catch {
        if (!cancelled) setPaymentCheckError(true);
        // A status timeout is unknown state, not a payment failure. Continue
        // the bounded poll so a delayed worker can still open Cashfree.
      }
      if (!cancelled && attempts < V2_SESSION_POLL_ATTEMPTS) {
        timer = setTimeout(
          poll,
          V2_SESSION_POLL_DELAYS_MS[Math.min(attempts, V2_SESSION_POLL_DELAYS_MS.length - 1)],
        );
      } else if (!cancelled) {
        if (new URLSearchParams(location.search).has("cashfree_return")) {
          setSessionPollTimedOut(true);
          return;
        }
        const registrationId = currentRegistration.v2RegistrationId;
        if (registrationId && sessionAutoResumeRef.current !== registrationId) {
          sessionAutoResumeRef.current = registrationId;
          try {
            const resumed = await resumeV2PaymentSession(currentRegistration);
            if (cancelled) return;
            const resumedStatus = v2GatewayStatus(resumed);
            setGatewayStatus(resumedStatus);
            setCashfreeFlowState(resumedStatus === "successful" ? "confirming" : resumedStatus === "session_pending" ? "preparing" : "idle");
            setSessionRetryAfterSeconds(Math.max(0, resumed.retryAfterSeconds ?? 0));
            setSessionPollTimedOut(false);
            if (resumedStatus === "awaiting" && resumed.checkoutToken && cashfreeAutoLaunchRef.current !== registrationId && !cashfreeLaunchRef.current) {
              cashfreeAutoLaunchRef.current = registrationId;
              try {
                await launchV2CheckoutOnce(resumed);
              } catch (error) {
                if (!cancelled) toast.error(error instanceof Error ? error.message : "Could not open Cashfree checkout");
              }
            } else if (resumedStatus === "session_pending") {
              attempts = 0;
              timer = setTimeout(poll, V2_SESSION_POLL_DELAYS_MS[0]);
            } else if (resumedStatus === "awaiting") {
              setSessionPollTimedOut(true);
            } else if (!cancelled) {
              setCashfreeFlowState("idle");
              setSessionPollTimedOut(true);
            }
          } catch {
            if (!cancelled) {
              setCashfreeFlowState("idle");
              setSessionPollTimedOut(true);
            }
          }
        } else {
          setCashfreeFlowState("idle");
          setSessionPollTimedOut(true);
        }
      }
    };
    timer = setTimeout(poll, V2_SESSION_POLL_DELAYS_MS[0]);
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
  }, [registration, gatewayStatus, sessionPollRun, isInitialized, user?.id]);

  useEffect(() => {
    if (gatewayStatus !== "successful" || !registration) return;
    const confirmationKey = registration.v2RegistrationId || registration.confirmationToken;
    if (!confirmationKey || confirmationNavigationRef.current === confirmationKey) return;
    confirmationNavigationRef.current = confirmationKey;
    setCashfreeFlowState("confirming");
    void openVerifiedConfirmation();
  }, [gatewayStatus, registration?.v2RegistrationId, registration?.confirmationToken]);

  const [responsibilityAcknowledged, setResponsibilityAcknowledged] = useState(false);
  const [waiverAccepted, setWaiverAccepted] = useState(false);
  const [guardianConsentAccepted, setGuardianConsentAccepted] = useState(false);
  const [guardianName, setGuardianName] = useState("");
  const [guardianRelationship, setGuardianRelationship] = useState("");
  const [guardianEmail, setGuardianEmail] = useState("");
  const [guardianPhone, setGuardianPhone] = useState("");
  // Waiver appears only when the organizer enabled it for this event, and must
  // be accepted before the registration (and any payment) is created.
  const waiverEnabled = Boolean(event?.waiver?.enabled);
  const waiverBlocksContinue = waiverEnabled && !waiverAccepted;

  // Pickup points are per participant: the organizer offers a set of locations
  // and each participant selects one. The selection is stored in that
  // participant's responses under PICKUP_POINT_FIELD_ID.
  const PICKUP_POINT_FIELD_ID = "pickup_point_id";
  const pickupEnabled = Boolean(event?.pickupPoints?.enabled);
  const pickupRequired = pickupEnabled && Boolean(event?.pickupPoints?.required);
  const pickupPoints = (pickupEnabled ? event?.pickupPoints?.points ?? [] : []) as Array<{ id: string; name: string; description?: string; address?: string }>;
  const meetingLabel = meetingPointLabel(event?.category);
  const pickupField: ParticipantFieldConfig = {
    id: PICKUP_POINT_FIELD_ID,
    label: meetingLabel,
    type: "select",
    required: pickupRequired,
    predefined: true,
    order: 10001,
    options: pickupPoints.map((point) => point.id),
  };

  // Advancing a checkout step (or switching participant) can leave mobile users
  // scrolled at the bottom of the previous section. Reset to the top so the new
  // step's heading is visible.
  useEffect(() => {
    scrollToTop();
  }, [currentStep, activeRiderIndex]);

  const checkoutReturnPath = `${location.pathname}${location.search}`;
  const effectiveRegistrationMode = isParticipant ? "account" : registrationMode;
  const ageCategories = useMemo<AgeCategoryRule[]>(() => {
    const seen = new Set<string>();
    return (event?.tiers ?? []).flatMap((tier) => {
      if (!tier.categoryName || (tier.ageMin == null && tier.ageMax == null)) return [];
      const key = tier.categoryId ?? tier.categoryName;
      if (seen.has(key)) return [];
      seen.add(key);
      return [{ name: tier.categoryName, categoryId: tier.categoryId, ageMin: tier.ageMin, ageMax: tier.ageMax }];
    });
  }, [event]);
  const hasAgeCategories = ageCategories.length > 0;
  const fields = useMemo(() => {
    let configured = event?.fieldConfig?.fields?.length
      ? [...event.fieldConfig.fields].sort((a, b) => a.order - b.order) : FALLBACK_FIELDS;
    if (event?.approvalRequired) {
      configured = configured.some((field) => field.id === "email")
        ? configured.map((field) => field.id === "email" ? { ...field, required: true } : field)
        : [...configured, { id: "email", label: "Email", type: "email", required: true, predefined: true, order: configured.length + 1 }];
    }
    const withDateOfBirth = requireDateOfBirthField(configured, Boolean(event?.allowUnder18 || hasAgeCategories));
    if (event?.paymentCollectionMethod !== "CASHFREE_MANAGED") return withDateOfBirth;
    if (withDateOfBirth.some((field) => field.id === "phone")) {
      return withDateOfBirth.map((field) => field.id === "phone" ? { ...field, required: true } : field);
    }
    return [...withDateOfBirth, { id: "phone", label: "Phone", type: "phone" as const,
      required: true, predefined: true, order: configured.length + 1 }];
  }, [event, hasAgeCategories]);
  // Team two-section config (present only for team-format events)
  const mainRegistrantFields = useMemo(
    () => event?.fieldConfig?.main_registrant_fields ? requireDateOfBirthField([...event.fieldConfig.main_registrant_fields].sort((a, b) => a.order - b.order), Boolean(event.allowUnder18 || hasAgeCategories)) : [],
    [event, hasAgeCategories],
  );
  const teamParticipantFields = useMemo(
    () => event?.fieldConfig?.participant_fields ? requireDateOfBirthField([...event.fieldConfig.participant_fields].sort((a, b) => a.order - b.order), Boolean(event.allowUnder18 || hasAgeCategories)) : [],
    [event, hasAgeCategories],
  );
  const addons = useMemo(() => event?.addonConfig?.addons ?? [], [event]);
  const selectedTiers = useMemo(() => (event?.tiers ?? []).filter((tier) => cart.some((line) => line.ticketId === tier.id)), [cart, event]);
  const freeWaitlistTicket = Boolean(offer && !offer.waivePayment && selectedTiers.length === 1 && selectedTiers[0]?.price === 0);
  const tierById = useMemo(() => new Map((event?.tiers ?? []).map((tier) => [tier.id, tier])), [event]);
  const isTeamTier = (ticketId: string | undefined) => ticketId != null && tierById.get(ticketId)?.entryType === "team";
  // For a given rider, resolve the field list to render (team-aware)
  const fieldsForRider = (rider: RiderDraft): ParticipantFieldConfig[] => {
    if (!isTeamTier(rider.ticketId)) return fields;
    return rider.participantIndex === 0 ? [...mainRegistrantFields, ...teamParticipantFields] : teamParticipantFields;
  };
  const entryGroups = useMemo(() => {
    const groups = new Map<string, RiderDraft[]>();
    riders.forEach((rider) => groups.set(rider.entryKey, [...(groups.get(rider.entryKey) ?? []), rider]));
    return [...groups.values()];
  }, [riders]);
  const totalTickets = entryGroups.length;
  const totalParticipants = riders.length;
  const entryBasePaise = useMemo(() => entryGroups.map((group) => {
    const entry = group[0];
    const tier = event?.tiers.find((candidate) => candidate.id === entry?.ticketId);
    const addonTotal = addons.reduce((addonSum, addon) => {
      const selection = entry?.selections[addon.id];
      if (!selection) return addonSum;
      return addonSum + addon.price_paise * (addon.type === "quantity" ? (selection.qty ?? 0) : selection.selected ? 1 : 0);
    }, 0);
    return (tier?.price ?? 0) * 100 + addonTotal;
  }), [addons, entryGroups, event]);
  const totalPaise = useMemo(() => offer?.waivePayment ? 0 : entryBasePaise.reduce((sum, value) => sum + value, 0), [entryBasePaise, offer?.waivePayment]);

  const selectedAddonLines = useMemo(() => {
    const lines = new Map<string, { key: string; label: string; quantity: number; amountPaise: number }>();
    entryGroups.forEach((group) => {
      const entry = group[0];
      addons.forEach((addon) => {
        const selection = entry?.selections[addon.id];
        if (!selection) return;
        const quantity = addon.type === "quantity" ? (selection.qty ?? 0) : selection.selected ? 1 : 0;
        const amountPaise = addon.price_paise * quantity;
        if (quantity <= 0 || amountPaise <= 0) return;
        const optionLabel = selection.selected ? ` · ${selection.selected}` : "";
        const key = `${addon.id}:${selection.selected ?? ""}`;
        const current = lines.get(key);
        if (current) {
          current.quantity += quantity;
          current.amountPaise += amountPaise;
        } else {
          lines.set(key, { key, label: `${addon.name}${optionLabel}`, quantity, amountPaise });
        }
      });
    });
    return [...lines.values()];
  }, [addons, entryGroups]);

  // SportPass fee preview (one entry = one paid registration).
  const feeConfig = {
    percentageBasisPoints: event?.sportPassFeePercentageBasisPoints ?? 400,
    minimumFeePaise: event?.sportPassFeeMinimumPaise ?? 2000,
    maximumFeePaise: event?.sportPassFeeMaximumPaise ?? 6000,
  };
  const participantBearsFee = event?.platformFeeBearer === "PARTICIPANT";
  const sportPassFeePaise = useMemo(
    () => offer?.waivePayment ? 0 : entryBasePaise.reduce((sum, base) => sum + computeSportPassFeePaise(base, feeConfig), 0),
    [entryBasePaise, feeConfig.percentageBasisPoints, feeConfig.minimumFeePaise, feeConfig.maximumFeePaise, offer?.waivePayment],
  );
  const participantTotalPreviewPaise = totalPaise + (participantBearsFee ? sportPassFeePaise : 0);

  useEffect(() => {
    if (!event || riders.length > 0) return;
    const nextRiders: RiderDraft[] = [];
    cart.forEach((line, lineIndex) => {
      const tier = event.tiers.find((candidate) => candidate.id === line.ticketId);
      // For team tiers, start with the minimum required members; participants can add more.
      const initialMembers = tier?.entryType === "team" ? (tier.teamSizeMin ?? 1) : (tier?.participantsPerEntry ?? 1);
      for (let entryIndex = 0; entryIndex < line.quantity; entryIndex += 1) {
        const entryKey = `${lineIndex}-${line.ticketId}-entry-${entryIndex}`;
        for (let participantIndex = 0; participantIndex < initialMembers; participantIndex += 1) {
          const responses: Record<string, ResponseValue> = offer ? { full_name: offer.name, email: offer.email } : {};
          nextRiders.push({ key: `${entryKey}-member-${participantIndex}`, entryKey, participantIndex, ticketId: line.ticketId, responses, selections: {} });
        }
      }
    });
    setRiders(nextRiders);
  }, [cart, event, riders.length, offer]);

  // Signed-in participants should not have to retype their account details.
  // Only prefill the first entry/member; teammates and additional entries
  // still need to be entered explicitly by the person placing the order.
  useEffect(() => {
    if (!isParticipant || !user || riders.length === 0) return;
    const firstRider = riders[0];
    const firstFields = fieldsForRider(firstRider);
    const accountValues: Record<string, string | undefined> = {
      full_name: user.name,
      name: user.name,
      email: user.email,
      phone: user.phone,
      captain_name: user.name,
      captain_email: user.email,
      captain_phone: user.phone,
    };
    const autofill = Object.fromEntries(
      firstFields
        .map((field) => [field.id, accountValues[field.id]] as const)
        .filter(([, value]) => Boolean(value)),
    );
    if (Object.keys(autofill).length === 0) return;
    setRiders((previous) => previous.map((rider, index) => index === 0
      ? { ...rider, responses: { ...autofill, ...rider.responses } }
      : rider));
  // Run once when the initial rider draft becomes available.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isParticipant, user, riders.length, fields.length, mainRegistrantFields.length, teamParticipantFields.length]);

  // Auto-fill captain fields from team info for the first member
  const updateResponse = (riderKey: string, field: ParticipantFieldConfig, value: ResponseValue) => {
    setRiders((previous) => {
      const updatedRiders = previous.map((rider) => {
        if (rider.key !== riderKey) return rider;
        const responses = { ...rider.responses };
        if (value === "") delete responses[field.id];
        else responses[field.id] = value;
        return { ...rider, responses };
      });

      // For team events, auto-fill captain fields to the first member
      const firstRider = updatedRiders[0];
      if (firstRider) {
        const firstTier = event?.tiers.find((tier) => tier.id === firstRider.ticketId);
        if (firstTier?.entryType === "team") {
          // Group by entry to find riders in the same entry
          const entryMap = new Map<string, RiderDraft[]>();
          updatedRiders.forEach((r) => {
            const entry = entryMap.get(r.entryKey) || [];
            entry.push(r);
            entryMap.set(r.entryKey, entry);
          });

          const firstEntryKey = firstRider.entryKey;
          const entryRiders = entryMap.get(firstEntryKey) || [];
          const firstRiderInEntry = entryRiders.find((r) => r.participantIndex === 0);

          if (firstRiderInEntry) {
            const captainName = firstRiderInEntry.responses["captain_name"];
            const captainEmail = firstRiderInEntry.responses["captain_email"];
            const captainPhone = firstRiderInEntry.responses["captain_phone"];

            // Find the first member (participantIndex 0) and update their fields
            const firstMemberIndex = updatedRiders.findIndex(
              (r) => r.entryKey === firstEntryKey && r.participantIndex === 0
            );

            if (firstMemberIndex !== -1) {
              const updatedFirstMember = { ...updatedRiders[firstMemberIndex] };
              if (captainName && !updatedFirstMember.responses["full_name"]) {
                updatedFirstMember.responses["full_name"] = captainName;
              }
              if (captainEmail && !updatedFirstMember.responses["email"]) {
                updatedFirstMember.responses["email"] = captainEmail;
              }
              if (captainPhone && !updatedFirstMember.responses["phone"]) {
                updatedFirstMember.responses["phone"] = captainPhone;
              }
              updatedRiders[firstMemberIndex] = updatedFirstMember;

              // Auto-fill team_name for all members in the entry
              const teamName = firstRiderInEntry.responses["team_name"];
              if (teamName) {
                entryRiders.forEach((rider) => {
                  if (!rider.responses["team_name"]) {
                    const riderIndex = updatedRiders.findIndex((r) => r.key === rider.key);
                    if (riderIndex !== -1) {
                      updatedRiders[riderIndex] = { ...rider, responses: { ...rider.responses, team_name: teamName } };
                    }
                  }
                });
              }
            }
          }
        }
      }

      return updatedRiders;
    });
  };

  const membersInEntry = (entryKey: string) => riders.filter((rider) => rider.entryKey === entryKey);

  const addTeamMember = (entryKey: string, ticketId: string) => {
    const existing = membersInEntry(entryKey);
    const tier = tierById.get(ticketId);
    const max = tier?.teamSizeMax ?? existing.length;
    if (existing.length >= max) {
      toast.error(`This team can have at most ${max} members.`);
      return;
    }
    const nextIndex = existing.length;
    const primarySelections = existing[0]?.selections ?? {};
    setRiders((previous) => [
      ...previous,
      { key: `${entryKey}-member-${nextIndex}-${crypto.randomUUID().slice(0, 8)}`, entryKey, participantIndex: nextIndex, ticketId, responses: {}, selections: { ...primarySelections } },
    ]);
  };

  const removeTeamMember = (riderKey: string) => {
    setRiders((previous) => {
      const target = previous.find((rider) => rider.key === riderKey);
      if (!target) return previous;
      const tier = tierById.get(target.ticketId);
      const min = tier?.teamSizeMin ?? 1;
      const entryMembers = previous.filter((rider) => rider.entryKey === target.entryKey);
      if (entryMembers.length <= min) {
        toast.error(`This team must have at least ${min} members.`);
        return previous;
      }
      // Remove the target, then re-index remaining members within the entry
      const remaining = previous.filter((rider) => rider.key !== riderKey);
      let idx = 0;
      return remaining.map((rider) => {
        if (rider.entryKey !== target.entryKey) return rider;
        return { ...rider, participantIndex: idx++ };
      });
    });
    // Keep active index in bounds
    setActiveRiderIndex((current) => Math.max(0, current - (riders.findIndex((r) => r.key === riderKey) <= current ? 1 : 0)));
  };

  const updateAddon = (riderKey: string, addon: AddonDefinition, value: string) => {
    setRiders((previous) => {
      const target = previous.find((rider) => rider.key === riderKey);
      if (!target) return previous;
      const selections = { ...target.selections };
      if (addon.type === "quantity") {
        const qty = Math.max(0, Number(value) || 0);
        if (qty === 0) delete selections[addon.id];
        else selections[addon.id] = { qty };
      } else if (!value) delete selections[addon.id];
      else selections[addon.id] = { selected: value };
      return previous.map((rider) => rider.entryKey === target.entryKey ? { ...rider, selections } : rider);
    });
  };

  const CONTACT_FIELD_IDS = ["email", "phone", "captain_email", "captain_phone"];
  const riderReady = (rider: RiderDraft) => {
    const isEntryPrimary = rider.participantIndex === 0;
    const riderFields = fieldsForRider(rider);
    const fieldsReady = riderFields.every((field) => {
      const isSharedContact = CONTACT_FIELD_IDS.includes(field.id);
      if (!field.required || (isSharedContact && !isEntryPrimary)) return true;
      const value = rider.responses[field.id];
      return value !== undefined && String(value).trim() !== "";
    });
    const sharedContactReady = !isEntryPrimary || CONTACT_FIELD_IDS.some((fieldId) => {
      const value = rider.responses[fieldId];
      return value !== undefined && String(value).trim() !== "";
    });
    const addonsReady = addons.every((addon) => {
      if (!addon.required) return true;
      const selection = rider.selections[addon.id];
      return addon.type === "quantity"
        ? (selection?.qty ?? 0) >= 1
        : Boolean(selection?.selected);
    });
    // Pickup selection is per participant: every participant must choose one
    // when pickup points are enabled and required.
    const pickupReady = !pickupRequired || (() => {
      const value = rider.responses[PICKUP_POINT_FIELD_ID];
      return value !== undefined && String(value).trim() !== "";
    })();
    return fieldsReady && sharedContactReady && addonsReady && pickupReady;
  };
  const participantReady = riders.length > 0 && riders.every(riderReady);
  const requiredFieldMissing = (rider: RiderDraft, field: ParticipantFieldConfig) =>
    field.required && !(CONTACT_FIELD_IDS.includes(field.id) && rider.participantIndex > 0)
    && (rider.responses[field.id] === undefined || String(rider.responses[field.id]).trim() === "");
  const remainingFields = riders.reduce((count, rider) => count + fieldsForRider(rider).filter((field) => requiredFieldMissing(rider, field)).length, 0);
  const completedRiders = riders.filter(riderReady).length;
  const minorRiderKeys = useMemo(() => new Set(
    event?.allowUnder18
      ? riders.filter((rider) => {
        const dateOfBirth = rider.responses.date_of_birth;
        return typeof dateOfBirth === "string" && ageOnDate(dateOfBirth, event.date) !== null && ageOnDate(dateOfBirth, event.date)! < 18;
      }).map((rider) => rider.key)
      : [],
  ), [event, riders]);
  const guardianConsentRequired = minorRiderKeys.size > 0;
  const guardianContactReady = Boolean(guardianEmail.trim() || guardianPhone.trim());
  const guardianDeclarationReady = Boolean(
    guardianConsentAccepted
    && guardianName.trim()
    && guardianRelationship.trim()
    && guardianContactReady,
  );
  const guardianConsentBlocksContinue = guardianConsentRequired && !guardianDeclarationReady;
  const activeRider = riders[activeRiderIndex] ?? riders[0];
  const activeTier = event?.tiers.find((tier) => tier.id === activeRider?.ticketId);
  const activeIsTeam = isTeamTier(activeRider?.ticketId);
  const activeFields = activeRider ? fieldsForRider(activeRider) : fields;
  const identityFields = activeFields.filter((field) => field.id === "full_name");
  const contactFields = activeFields.filter((field) => CONTACT_FIELD_IDS.includes(field.id));
  const emergencyFields = activeFields.filter((field) => EMERGENCY_RIDER_FIELD_IDS.includes(field.id as typeof EMERGENCY_RIDER_FIELD_IDS[number]));
  const teamInfoFields = activeFields.filter((field) => field.id === "team_name" || field.id === "captain_name");
  const otherFields = activeFields.filter((field) => !identityFields.includes(field) && !contactFields.includes(field) && !emergencyFields.includes(field) && !teamInfoFields.includes(field));

  const scrollToCheckoutTarget = (selector: string, riderIndex?: number) => {
    if (riderIndex !== undefined && riderIndex !== activeRiderIndex) setActiveRiderIndex(riderIndex);
    window.setTimeout(() => {
      const target = document.querySelector<HTMLElement>(selector);
      if (!target) return;
      target.scrollIntoView({ behavior: "smooth", block: "center" });
      target.querySelector<HTMLElement>("input, button, select, textarea, [tabindex]:not([tabindex='-1'])")?.focus({ preventScroll: true });
    }, riderIndex !== undefined && riderIndex !== activeRiderIndex ? 80 : 0);
  };

  const focusFirstIncompleteRider = (riderIndexes = riders.map((_, index) => index)) => {
    setValidationAttempted(true);
    for (const riderIndex of riderIndexes) {
      const rider = riders[riderIndex];
      if (!rider) continue;
      const isEntryPrimary = rider.participantIndex === 0;
      const riderFields = fieldsForRider(rider);
      const missingField = riderFields.find((field) => {
        const isSharedContact = CONTACT_FIELD_IDS.includes(field.id);
        if (!field.required || (isSharedContact && !isEntryPrimary)) return false;
        const value = rider.responses[field.id];
        return value === undefined || String(value).trim() === "";
      });
      if (missingField) {
        scrollToCheckoutTarget(`[data-checkout-field="${rider.key}:${missingField.id}"]`, riderIndex);
        return true;
      }
      if (isEntryPrimary && !CONTACT_FIELD_IDS.some((fieldId) => {
        const value = rider.responses[fieldId];
        return value !== undefined && String(value).trim() !== "";
      })) {
        const contactField = riderFields.find((field) => CONTACT_FIELD_IDS.includes(field.id));
        if (contactField) {
          scrollToCheckoutTarget(`[data-checkout-field="${rider.key}:${contactField.id}"]`, riderIndex);
          return true;
        }
      }
      if (pickupRequired && (!rider.responses[PICKUP_POINT_FIELD_ID] || String(rider.responses[PICKUP_POINT_FIELD_ID]).trim() === "")) {
        scrollToCheckoutTarget(`[data-checkout-field="${rider.key}:${PICKUP_POINT_FIELD_ID}"]`, riderIndex);
        return true;
      }
      const missingAddon = addons.find((addon) => {
        if (!addon.required) return false;
        const selection = rider.selections[addon.id];
        return addon.type === "quantity" ? (selection?.qty ?? 0) < 1 : !selection?.selected;
      });
      if (missingAddon) {
        scrollToCheckoutTarget(`[data-checkout-addon="${rider.key}:${missingAddon.id}"]`, riderIndex);
        return true;
      }
    }
    return false;
  };

  const focusBookingRequirement = () => {
    if (totalPaise > 0 && !responsibilityAcknowledged) {
      scrollToCheckoutTarget('[data-checkout-requirement="responsibility"]');
      return true;
    }
    if (waiverEnabled && !waiverAccepted) {
      scrollToCheckoutTarget('[data-checkout-requirement="waiver"]');
      return true;
    }
    if (guardianConsentRequired && !guardianDeclarationReady) {
      scrollToCheckoutTarget('[data-checkout-requirement="guardian"]');
      return true;
    }
    return false;
  };

  if (missingPaymentSession) return (
    <Layout><main className="mx-auto max-w-2xl px-4 py-12"><div role="alert" className="rounded-xl border border-amber-300 bg-amber-50 p-6 text-amber-950">
      <h1 className="text-xl font-semibold">We could not restore this checkout</h1>
      <p className="mt-3">Do not pay again if money was debited. Verification continues automatically, and confirmed tickets will be emailed to your booking contact.</p>
      <p className="mt-3 text-sm">Check your registrations or contact SportPass support with your event name and payment reference. Never share an OTP or card details.</p>
      <Button className="mt-5" onClick={() => navigate("/dashboard/registrations")}>View my registrations</Button>
    </div></main></Layout>
  );
  if (offerError) return (
    <Layout>
      <main className="mx-auto max-w-2xl px-4 py-12 sm:py-20">
        <div role="alert" className="rounded-2xl border border-amber-300 bg-amber-50 p-6 text-amber-950 shadow-sm sm:p-8">
          <div className="flex items-start gap-3">
            <AlertCircle className="mt-0.5 h-6 w-6 shrink-0 text-amber-700" aria-hidden="true" />
            <div>
              <h1 className="text-xl font-semibold">
                {paymentLinkToken ? "This private booking link is no longer active" : "We could not open this booking"}
              </h1>
              <p className="mt-3 leading-6">
                {paymentLinkToken
                  ? "The link may have been replaced after checkout was resumed. If you already paid, do not pay again—check your registrations for the confirmed ticket."
                  : offerError}
              </p>
              {paymentLinkToken && <p className="mt-3 text-sm leading-5 text-amber-900/80">Private links are rotated for security when a booking is resumed.</p>}
              <div className="mt-6 flex flex-wrap gap-3">
                {user && isParticipant ? (
                  <Button onClick={() => navigate("/dashboard/registrations")}>View my registrations</Button>
                ) : (
                  <Button onClick={() => navigate("/login", { state: { from: location.pathname + location.search } })}>Sign in to continue</Button>
                )}
                <Button variant="outline" onClick={() => navigate("/")}>Back to events</Button>
              </div>
            </div>
          </div>
        </div>
      </main>
    </Layout>
  );
  if (isLoading || offerLoading || paymentLinkLoading) return <Layout><div className="py-20 text-center text-muted-foreground">Loading {paymentLinkToken ? "payment link" : "registration"}…</div></Layout>;
  if (isError || !event || (selectedTiers.length === 0 && !registration)) return <Layout><div className="py-20 text-center text-muted-foreground">Event or ticket selection not found.</div></Layout>;
  const eventEnded = Boolean(event.eventEnded) || hasEventEnded(event.date, event.endDate);
  if (eventEnded && !registration) return <Layout><div className="mx-auto max-w-2xl px-4 py-20 text-center"><h1 className="text-2xl font-extrabold">Event ended</h1><p className="mt-3 text-muted-foreground">This event has finished, so new registrations are no longer accepted.</p><Button className="mt-6" onClick={() => navigate(`/event/${event.id}`)}>Back to event</Button></div></Layout>;
  if (event.registrationStatus === "closed" && !registration) return <Layout><div className="mx-auto max-w-2xl px-4 py-20 text-center"><h1 className="text-2xl font-extrabold">Registration is closed</h1><p className="mt-3 text-muted-foreground">The organizer is not accepting new responses for {event.title}.</p><Button className="mt-6" onClick={() => navigate(`/event/${event.id}`)}>Back to event</Button></div></Layout>;

  if (cart.reduce((sum, line) => sum + line.quantity, 0) > maxTicketsPerTransaction) return <Layout><div className="mx-auto max-w-2xl px-4 py-20 text-center"><h1 className="text-2xl font-extrabold">Checkout limit reached</h1><p className="mt-3 text-muted-foreground">You can register up to {maxTicketsPerTransaction} tickets in one checkout.</p><Button className="mt-6" onClick={() => navigate(`/event/${event.id}`)}>Change ticket selection</Button></div></Layout>;

  const createRegistration = async () => {
    setValidationAttempted(true);
    if (!participantReady) {
      focusFirstIncompleteRider();
      toast.error(`Complete all required ${participantLabel.toLowerCase()} fields before continuing.`);
      return;
    }
    if (focusBookingRequirement()) {
      if (totalPaise > 0 && !responsibilityAcknowledged) {
        toast.error("Please review and acknowledge the booking details before continuing.");
      } else if (waiverEnabled && !waiverAccepted) {
        toast.error("Please read and accept the Waiver & Declaration before continuing.");
      } else {
        toast.error("Complete the parent or guardian declaration before continuing.");
      }
      return;
    }
    if (!eventId) {
      toast.error("This checkout is missing the event details. Please restart from the event page.");
      return;
    }
    if (!effectiveRegistrationMode) {
      toast.error("Choose whether to use a participant account or continue as a guest.");
      return;
    }
    setLoading(true);
    try {
      const idempotencyKey = registrationRequestKeyRef.current ?? crypto.randomUUID();
      registrationRequestKeyRef.current = idempotencyKey;
      if (isV2Api) {
        const v2Result = await apiRequest<{
          registrationId: string;
          registrationReference?: string;
          confirmationToken?: string | null;
          claimCode?: string | null;
          status: string;
          paymentStatus: string;
          participantPayablePaise: number;
          currency: string;
          registrations?: Array<{
            registrationId: string;
            registrationReference?: string;
            confirmationToken?: string | null;
            claimCode?: string | null;
            status: string;
            paymentStatus: string;
            participantPayablePaise: number;
            currency: string;
          }>;
        }>(`${isParticipant && user ? "/events" : "/guest/events"}/${encodeURIComponent(eventId)}/registrations/batch`, {
          method: "POST",
          headers: { "Idempotency-Key": idempotencyKey },
          body: JSON.stringify({
            entries: entryGroups.map((group) => {
              const primary = group[0];
              return {
                ticketId: primary.ticketId,
                participants: group.map(({ responses }, memberIndex) => ({
                  responses: {
                    ...responses,
                    ...(memberIndex === 0 && waiverEnabled ? { waiver_accepted: true } : {}),
                  },
                })),
                selections: primary.selections,
              };
            }),
          }),
        });
        const childResults = v2Result.registrations?.length ? v2Result.registrations : [v2Result];
        const children: RegistrationResponse[] = entryGroups.map((group, index) => {
          const primary = group[0];
          const riderName = String(primary.responses.full_name ?? primary.responses.name ?? "").trim();
          const riderEmail = String(primary.responses.email ?? "").trim().toLowerCase();
          const riderPhone = String(primary.responses.phone ?? "").replace(/\D/g, "");
          const childResult = childResults[index] ?? v2Result;
          const tier = tierById.get(primary.ticketId);
          return {
            registrationReference: childResult.registrationReference ?? childResult.registrationId,
            confirmationToken: childResult.confirmationToken ?? "",
            claimCode: childResult.claimCode ?? null,
            amountPaise: childResult.participantPayablePaise,
            participantTotalPaise: childResult.participantPayablePaise,
            status: childResult.status,
            paymentStatus: childResult.paymentStatus === "free" ? "not_required" : childResult.paymentStatus,
            participant: { name: riderName, email: riderEmail, phone: riderPhone },
            participants: group.map(({ responses }) => ({ participant: { name: String(responses.full_name ?? responses.name ?? "").trim(), email: typeof responses.email === "string" ? responses.email : null, phone: typeof responses.phone === "string" ? responses.phone : null } })),
            ticket: tier ? { name: tier.name, category: tier.categoryName ?? null } : null,
            event: { id: event.id, name: event.title, date: event.date, location: event.location },
            paymentSettings: null,
            paymentCollectionMethod: v2Result.participantPayablePaise > 0 ? "CASHFREE_MANAGED" : undefined,
            v2RegistrationId: childResult.registrationId,
            v2RegistrationMode: isParticipant && user ? "account" : "guest",
          };
        });
        const mapped: BatchRegistrationResponse = { ...children[0], registrations: children, participantTotalPaise: v2Result.participantPayablePaise, amountPaise: v2Result.participantPayablePaise, paymentCollectionMethod: v2Result.participantPayablePaise > 0 ? "CASHFREE_MANAGED" : undefined, v2RegistrationId: v2Result.registrationId };
        registrationRequestKeyRef.current = null;
        sessionStorage.setItem(V2_CONFIRMATION_KEY, JSON.stringify(mapped));
        if (v2Result.participantPayablePaise > 0) rememberCashfreeCheckout(eventId, mapped);
        if (mapped.confirmationToken) sessionStorage.setItem(CONFIRMATION_TOKEN_KEY, mapped.confirmationToken);
        setRegistration(mapped);
        if (v2Result.participantPayablePaise === 0) {
          toast.success("Registration confirmed.");
          navigate("/confirmation", { state: mapped });
        } else {
          setCashfreeFlowState("preparing");
          setGatewayStatus("session_pending");
          setCurrentStep(2);
        }
        return;
      }
      const result = await apiRequest<BatchRegistrationResponse>("/registrations/batch", {
        method: "POST",
        headers: { "Idempotency-Key": idempotencyKey },
        body: JSON.stringify({
          event_id: eventId,
          waitlist_token: waitlistToken || undefined,
          attribution: (() => {
            try {
              const raw = sessionStorage.getItem("sportpass_utm");
              return raw ? JSON.parse(raw) : undefined;
            } catch {
              return undefined;
            }
          })(),
          entries: entryGroups.map((group) => {
            const primaryResponses = group[0].responses;
            // Main-registrant-only fields live on the captain (index 0). They must
            // not be sent on other members, whose rows are validated against the
            // per-member field list only.
            const MAIN_REGISTRANT_ONLY_IDS = ["team_name", "captain_name", "captain_email", "captain_phone"];
            return {
              ticket_id: group[0].ticketId,
              email: (primaryResponses.email ?? primaryResponses.captain_email) as string | undefined,
              phone: (primaryResponses.phone ?? primaryResponses.captain_phone) as string | undefined,
              participants: group.map(({ responses }, memberIndex) => ({
                // Strip the plain shared-contact keys for everyone; keep captain_* on the captain only.
                // For non-captain members, also strip main-registrant-only fields (e.g. team_name).
                // Waiver acceptance is entry-level: send it on the primary registrant only.
                responses: Object.fromEntries(
                  Object.entries({
                    ...responses,
                    ...(memberIndex === 0 && waiverEnabled ? { waiver_accepted: true } : {}),
                    ...(minorRiderKeys.has(group[memberIndex]?.key) && guardianDeclarationReady ? {
                      guardian_consent_accepted: true,
                      guardian_name: guardianName.trim(),
                      guardian_relationship: guardianRelationship.trim(),
                      guardian_email: guardianEmail.trim() || undefined,
                      guardian_phone: guardianPhone.trim() || undefined,
                    } : {}),
                  }).filter(([fieldId]) => {
                    if (fieldId === "email" || fieldId === "phone") return false;
                    if (memberIndex > 0 && MAIN_REGISTRANT_ONLY_IDS.includes(fieldId)) return false;
                    return true;
                  }),
                ),
              })),
              selections: group[0].selections,
            };
          }),
        }),
      });
      registrationRequestKeyRef.current = null;
      setRegistration(result);
      if (waitlistToken) sessionStorage.setItem(`sportpass_waitlist_booking_${eventId}`, JSON.stringify(result));
      if (result.paymentCollectionMethod === "CASHFREE_MANAGED" && eventId) {
        rememberCashfreeCheckout(eventId, result);
      }
      if (result.confirmationToken) sessionStorage.setItem(CONFIRMATION_TOKEN_KEY, result.confirmationToken);
      const allFree = result.registrations.every((child) => child.paymentStatus === "not_required");
      const awaitingApproval = result.registrations.every((child) => child.status === "pending_approval");
      if (awaitingApproval) {
        toast.success("Registration request submitted for organizer approval.");
        navigate("/confirmation", { state: result });
        return;
      }
      if (allFree) {
        toast.success(`All ${participantLabel.toLowerCase()} registrations confirmed.`);
        navigate("/confirmation", { state: result });
        return;
      }
      setCurrentStep(2);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Registration failed");
    } finally {
      setLoading(false);
    }
  };

  const submitUtr = async () => {
    if (!registration?.confirmationToken) return;
    setLoading(true);
    try {
      const result = await apiRequest<BatchRegistrationResponse>("/registrations/payment-reference", {
        method: "POST",
        body: JSON.stringify({ confirmation_token: registration.confirmationToken, utr_reference: utrReference || null }),
      });
      const childTokens = registration.registrations.map((child, index) => ({
        ...result.registrations[index],
        confirmationToken: child.confirmationToken,
        claimCode: child.claimCode,
      }));
      toast.success(utrReference.trim() ? `Reference submitted for all ${participantLabel.toLowerCase()}s. The organizer will verify your payment.` : "Registration saved. Pay by UPI and submit your reference when ready.");
      navigate("/confirmation", { state: { ...result, registrations: childTokens } });
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not submit payment reference");
    } finally {
      setLoading(false);
    }
  };

  const loadV2Status = async (currentRegistration: RegistrationResponse): Promise<V2RegistrationStatus> => {
    if (!currentRegistration.v2RegistrationId) throw new Error("Registration reference is missing");
    if (currentRegistration.confirmationToken) {
      return apiRequest<V2RegistrationStatus>(`/guest/registrations/${encodeURIComponent(currentRegistration.v2RegistrationId)}/status`, {
        method: "POST",
        body: JSON.stringify({ confirmationToken: currentRegistration.confirmationToken }),
      });
    }
    return apiRequest<V2RegistrationStatus>(`/registrations/${encodeURIComponent(currentRegistration.v2RegistrationId)}`);
  };

  const resumeV2PaymentSession = async (currentRegistration: RegistrationResponse): Promise<V2RegistrationStatus> => {
    if (!currentRegistration.v2RegistrationId) throw new Error("Registration reference is missing");
    const path = currentRegistration.confirmationToken
      ? `/guest/registrations/${encodeURIComponent(currentRegistration.v2RegistrationId)}/resume`
      : `/registrations/${encodeURIComponent(currentRegistration.v2RegistrationId)}/resume`;
    return apiRequest<V2RegistrationStatus>(path, {
      method: "POST",
      ...(currentRegistration.confirmationToken
        ? { body: JSON.stringify({ confirmationToken: currentRegistration.confirmationToken }) }
        : {}),
    });
  };

  const launchV2CheckoutOnce = async (session: V2RegistrationStatus) => {
    if (!session.checkoutToken || cashfreeLaunchRef.current) return null;
    cashfreeLaunchRef.current = true;
    setCashfreeFlowState("preparing");
    try {
      const result = await launchCashfree(
        session.checkoutToken,
        session.paymentProviderEnvironment === "production" ? "production" : "sandbox",
      );
      if (result.error) {
        cashfreeLaunchRef.current = false;
        throw new Error(result.error.message || "Could not open Cashfree checkout");
      }
      if (!result.redirect) cashfreeLaunchRef.current = false;
      return result;
    } catch (error) {
      cashfreeLaunchRef.current = false;
      throw error;
    }
  };

  const payWithCashfree = async () => {
    if (!registration?.confirmationToken && !registration?.v2RegistrationId) return;
    setLoading(true);
    try {
      if (isV2Api && registration.v2RegistrationId) {
        setCashfreeFlowState("preparing");
        setSessionPollTimedOut(false);
        let current = await loadV2Status(registration);
        let currentStatus = v2GatewayStatus(current);
        setGatewayStatus(currentStatus);
        if (currentStatus === "successful") {
          setCashfreeFlowState("confirming");
          return;
        }
        const failedAttemptCanRetry = currentStatus === "failed" && Boolean(current.checkoutToken);
        if (currentStatus !== "awaiting" && !failedAttemptCanRetry) {
          if (!["session_pending", "session_failed"].includes(currentStatus)) {
            setCashfreeFlowState("idle");
            return;
          }
          current = await resumeV2PaymentSession(registration);
          currentStatus = v2GatewayStatus(current);
          setGatewayStatus(currentStatus);
          setSessionRetryAfterSeconds(Math.max(0, current.retryAfterSeconds ?? 0));
          setSessionPollRun((run) => run + 1);
          if (currentStatus !== "awaiting") {
            setCashfreeFlowState(currentStatus === "session_pending" ? "preparing" : "idle");
            const wait = Math.max(1, current.retryAfterSeconds ?? 15);
            toast(current.retryState === "limited"
              ? "Retry limit reached for now. Please wait before trying again; your registration is saved."
              : `Your registration is saved. The payment session will be retried in about ${wait} seconds. Do not register again.`);
            return;
          }
        }
        if (!current.checkoutToken) throw new Error("Payment session is not ready yet");
        setSessionRetryAfterSeconds(0);
        cashfreeAutoLaunchRef.current = registration.v2RegistrationId;
        const result = await launchV2CheckoutOnce(current);
        if (!result) return;
        if (!result.redirect) {
          const status = await loadV2Status(registration);
          const nextStatus = v2GatewayStatus(status);
          setGatewayStatus(nextStatus);
          setCashfreeFlowState(nextStatus === "successful" ? "confirming" : "idle");
        }
        return;
      }
      const current = await apiRequest<{ status: string }>("/registrations/cashfree/status", {
        method: "POST", body: JSON.stringify({ confirmation_token: registration.confirmationToken }),
      });
      if (!["awaiting", "not_attempted", "failed", "user_dropped"].includes(current.status)) {
        setGatewayStatus(current.status);
        return;
      }
      const session = await apiRequest<{ status: string; paymentSessionId?: string; environment?: "sandbox" | "production" }>("/registrations/cashfree/session", {
        method: "POST", body: JSON.stringify({ confirmation_token: registration.confirmationToken }),
      });
      if (session.status === "paid") { setGatewayStatus("successful"); return; }
      if (session.status !== "awaiting") { setGatewayStatus(session.status); return; }
      if (!session.paymentSessionId || !session.environment) throw new Error("Cashfree session was not created");
      setCashfreeFlowState("preparing");
      const result = await launchCashfree(session.paymentSessionId, session.environment);
      if (result.error) throw new Error(result.error.message || "Payment did not complete");
      if (!result.redirect) {
        const status = await apiRequest<{ status: string }>("/registrations/cashfree/status", {
          method: "POST", body: JSON.stringify({ confirmation_token: registration.confirmationToken }),
        });
        setGatewayStatus(status.status);
      }
    } catch (error) {
      setCashfreeFlowState("idle");
      if (error instanceof ApiError && error.status >= 500) {
        setGatewayStatus("verification_pending");
        toast.error("Cashfree is temporarily unavailable. Do not pay again; we will keep checking your payment.");
      } else {
        toast.error(error instanceof Error ? error.message : "Could not open online payment");
      }
    }
    finally { setLoading(false); }
  };

  const refreshCashfreeStatus = async () => {
    if (!registration?.confirmationToken && !registration?.v2RegistrationId) return;
    if (paymentCheckRef.current) return;
    paymentCheckRef.current = true;
    setLoading(true);
    try {
      if (isV2Api && registration.v2RegistrationId) {
        try { await requestV2PaymentReconciliation(registration); } catch { /* Still read authoritative state. */ }
        const result = await loadV2Status(registration);
        const rawStatus = v2GatewayStatus(result);
        const status = new URLSearchParams(location.search).has("cashfree_return") && ["awaiting", "session_pending", "session_failed"].includes(rawStatus) ? "verification_pending" : rawStatus;
        setPaymentCheckError(false);
        setSessionPollRun((run) => run + 1);
        confirmationNavigationRef.current = null;
        setGatewayStatus(status);
        if (status === "successful" && gatewayStatus === "successful") void openVerifiedConfirmation();
        if (status === "successful") setCashfreeFlowState("confirming");
        return;
      }
      const result = await apiRequest<{ status: string }>("/registrations/cashfree/status", {
        method: "POST", body: JSON.stringify({ confirmation_token: registration.confirmationToken }),
      });
      setGatewayStatus(result.status);
      if (result.status === "successful") setCashfreeFlowState("confirming");
    } catch (error) {
      // A status lookup timeout is an unknown payment result, never a failed
      // payment. Keep the user on the safe path and let webhook/recovery
      // reconciliation finish the order without inviting a second charge.
      setGatewayStatus("verification_pending");
      setCashfreeFlowState("confirming");
      setPaymentCheckError(true);
      toast.error("We could not reach the payment provider. Do not pay again yet; please check again shortly.");
    }
    finally { paymentCheckRef.current = false; setLoading(false); }
  };

  const openVerifiedConfirmation = async () => {
    if (!registration?.confirmationToken && !registration?.v2RegistrationId) return;
    setLoading(true);
    try {
      if (isV2Api && registration.v2RegistrationId) {
        const fresh = await loadV2Status(registration);
        if (v2GatewayStatus(fresh) !== "successful") {
          confirmationNavigationRef.current = null;
          setGatewayStatus(v2GatewayStatus(fresh));
          setCashfreeFlowState(v2GatewayStatus(fresh) === "verification_pending" ? "confirming" : "idle");
          toast.error("Payment is not confirmed yet. Do not pay again.");
          return;
        }
        const freshChildren = fresh.registrations?.length ? fresh.registrations : [{ registrationId: fresh.registrationId, registrationReference: fresh.registrationReference, status: fresh.status, paymentStatus: fresh.paymentStatus }];
        const confirmedChildren = registration.registrations.map((child, index) => {
          const status = freshChildren[index];
          return {
            ...child,
            status: status?.status ?? "confirmed",
            paymentStatus: status?.paymentStatus === "free" ? "not_required" : status?.paymentStatus === "captured" ? "paid" : child.paymentStatus,
            v2RegistrationId: status?.registrationId ?? child.v2RegistrationId,
            registrationReference: status?.registrationReference ?? child.registrationReference,
          };
        });
        const confirmed = { ...registration, ...confirmedChildren[0], registrations: confirmedChildren, participantTotalPaise: registration.participantTotalPaise ?? fresh.participantPayablePaise, amountPaise: registration.amountPaise ?? fresh.participantPayablePaise };
        sessionStorage.setItem(V2_CONFIRMATION_KEY, JSON.stringify(confirmed));
        if (eventId) clearCashfreeCheckout(eventId);
        navigate("/confirmation", { state: confirmed });
        return;
      }
      const fresh = await apiRequest<BatchRegistrationResponse>("/registrations/confirmation", {
        method: "POST", body: JSON.stringify({ confirmation_token: registration.confirmationToken }),
      });
      navigate("/confirmation", { state: {
        ...fresh, confirmationToken: registration.confirmationToken, claimCode: registration.claimCode,
        registrations: fresh.registrations.map((child) => {
          const saved = registration.registrations.find((item) => item.registrationReference === child.registrationReference);
          return { ...child, confirmationToken: saved?.confirmationToken, claimCode: saved?.claimCode };
        }),
      } });
    } catch (error) {
      confirmationNavigationRef.current = null;
      if (isV2Api && registration.v2RegistrationId) { setPaymentCheckError(true); setGatewayStatus("verification_pending"); }
      toast.error(error instanceof Error ? error.message : "Could not load confirmed registration");
    }
    finally { setLoading(false); }
  };

  // Once submitted, the authoritative amount the participant pays is the UPI amount
  // (participant total incl. fee when they bear it). Fall back to the preview otherwise.
  const chargedPaise = registration?.paymentSettings?.amountPaise
    ?? registration?.participantTotalPaise
    ?? registration?.amountPaise
    ?? participantTotalPreviewPaise;
  const savedEntries = registration?.registrations?.length ? registration.registrations : registration ? [registration] : [];
  const registrationName = registration?.participant?.name ?? registration?.registrations?.[0]?.participant?.name;
  const entryCount = registration ? savedEntries.length : totalTickets;
  const paymentRequired = (registration ? chargedPaise : totalPaise) > 0;
  const isV2CashfreeCheckout = Boolean(isV2Api && registration?.paymentCollectionMethod === "CASHFREE_MANAGED" && registration.v2RegistrationId);
  const isConnectingToCashfree = isV2CashfreeCheckout
    && cashfreeFlowState === "preparing"
    && !sessionPollTimedOut
    && ["session_pending", "awaiting"].includes(gatewayStatus || "");
  const isConnectingRecovery = isV2CashfreeCheckout
    && cashfreeFlowState === "idle"
    && sessionPollTimedOut
    && ["session_pending", "awaiting"].includes(gatewayStatus || "");
  const isConfirmingCashfree = isV2CashfreeCheckout
    && cashfreeFlowState === "confirming"
    && ["verification_pending", "successful"].includes(gatewayStatus || "");
  const progressLabels = paymentRequired ? ["Tickets", "Details", "Payment"] : ["Tickets", "Details"];
  const stepHeading = registration
    ? registration.paymentCollectionMethod === "CASHFREE_MANAGED" ? "Complete secure payment" : "Pay by UPI"
    : currentStep === 0 ? "Review your booking" : `${participantLabel} details`;
  const stepDescription = registration
    ? "Your registration is saved. Complete this payment step to finish your booking."
    : currentStep === 0 ? "Confirm your ticket selection, then add the details needed for the event."
      : `Add the required details for each ${participantLabel.toLowerCase()} in this booking.`;

  if (isV2CashfreeCheckout && !registration.confirmationToken && !user) return <PaymentTransition confirming timedOut title="Sign in to check your payment" message="Your booking is saved. Sign in again to check this payment. Do not pay again." actionLabel="Sign in to continue" onAction={() => navigate("/login", { state: { from: location.pathname + location.search } })} />;

  if (isConnectingToCashfree || isConnectingRecovery || isConfirmingCashfree) return <PaymentTransition title={paymentCheckError ? "Unable to check payment status" : undefined} message={paymentCheckError ? "We could not retrieve your payment status. Your booking is saved. Do not pay again; try checking shortly." : undefined} confirming={isConfirmingCashfree} timedOut={paymentCheckError || isConnectingRecovery || (isConfirmingCashfree && confirmationWaitTimedOut)} loading={loading} onAction={() => void (isConfirmingCashfree ? refreshCashfreeStatus() : payWithCashfree())} />;

  const copySportPassId = async () => {
    const reference = registration?.registrations[0]?.registrationReference ?? registration?.registrationReference;
    if (reference) {
      await navigator.clipboard.writeText(`SportPass ${reference}`);
      toast.success("SportPass ID copied for your UPI message");
    }
  };
  const ageSuggestion = (rider: RiderDraft, dateOfBirth: ResponseValue | undefined) => {
    if (!event || typeof dateOfBirth !== "string" || !dateOfBirth || !hasAgeCategories) return null;
    if (ageOnDate(dateOfBirth, event.date) === null) return <p role="status" className="text-sm text-destructive">Enter a valid date of birth that is not in the future.</p>;
    const matches = matchingAgeCategories(dateOfBirth, event.date, ageCategories);
    if (matches.length === 0) {
      return <p role="status" className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-950">This DOB does not match any configured age category. Please check the date or choose a different event entry.</p>;
    }
    const selectedTier = tierById.get(rider.ticketId);
    const selectedCategory = selectedTier?.categoryName ?? selectedTier?.name;
    const selectedCategoryMatches = matches.some((category) => (
      selectedTier?.categoryId && category.categoryId
        ? selectedTier.categoryId === category.categoryId
        : selectedCategory === category.name
    ));
    return <p role="status" className={`rounded-md border px-3 py-2 text-xs leading-5 ${selectedCategoryMatches ? "border-emerald-200 bg-emerald-50 text-emerald-950" : "border-sky-200 bg-sky-50 text-sky-950"}`}>
      <strong>{selectedCategoryMatches ? "Selected entry matches your age:" : "Matching age categories:"}</strong> {matches.map((category) => category.name).join(", ")}
      {!selectedCategoryMatches && selectedCategory && <span className="block mt-0.5 text-sky-900/80">You selected {selectedCategory}. {selectedTier?.ageMin != null || selectedTier?.ageMax != null ? "This entry does not match your age. Return to the event to choose a matching entry." : "This entry has no configured age limit."}</span>}
      <span className={`block mt-0.5 ${selectedCategoryMatches ? "text-emerald-900/75" : "text-sky-900/75"}`}>Eligible DOB: {matches.map((category) => formatBirthDateRange(event.date, category)).join(" · ")}</span>
    </p>;
  };

  const fieldInput = (rider: RiderDraft, field: ParticipantFieldConfig) => {
    const value = rider.responses[field.id];
    const input = field.type === "select" || field.type === "dropdown" || field.type === "yes_no"
      ? (() => {
        const options = field.type === "yes_no" ? ["Yes", "No"] : field.options ?? [];
        const selectValue = value === undefined ? "" : field.type === "yes_no" ? value === true ? "Yes" : "No" : String(value);
        return <Select value={selectValue} onValueChange={(next) => updateResponse(rider.key, field, field.type === "yes_no" ? next === "Yes" : next)}><SelectTrigger><SelectValue placeholder="Select an option" /></SelectTrigger><SelectContent>{options.map((option) => <SelectItem key={option} value={option}>{option}</SelectItem>)}</SelectContent></Select>;
      })()
      : <Input type={field.type === "email" ? "email" : field.type === "date" ? "date" : field.type === "number" ? "number" : "text"} value={value === undefined ? "" : String(value)} onChange={(e) => updateResponse(rider.key, field, e.target.value)} placeholder={field.type === "phone" ? "+91 98765 43210" : undefined} />;
    if (field.id === "date_of_birth") return <div className="min-w-0 space-y-2 [&_input]:h-12 [&_input]:min-w-0 [&_input]:max-w-full [&_input]:text-base">{input}{ageSuggestion(rider, value)}</div>;
    return input;
  };
  const renderFieldGrid = (rider: RiderDraft, groupFields: ParticipantFieldConfig[]) => groupFields.length > 0 && <div className="grid gap-3 sm:grid-cols-2 sm:gap-4">{groupFields.map((field) => {
    const missing = validationAttempted && requiredFieldMissing(rider, field);
    return <div key={field.id} data-checkout-field={`${rider.key}:${field.id}`} className={`space-y-2 sm:space-y-1.5 ${missing ? "[&_input]:border-destructive [&_button]:border-destructive" : ""} ${field.id === "full_name" || field.id.startsWith("custom_") ? "sm:col-span-2" : ""}`}><Label>{field.label}{field.required ? " *" : ""}</Label>{fieldInput(rider, field)}{missing && <p role="alert" className="text-xs text-destructive">Please complete {field.label.toLowerCase()}.</p>}</div>;
  })}</div>;

  const guardianDeclaration = guardianConsentRequired && (
    <div data-checkout-requirement="guardian" className="overflow-hidden rounded-2xl border border-primary/30 bg-primary/[0.03] shadow-sm">
      <div className="flex gap-3 border-b px-5 py-4">
        <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary"><Shield className="h-5 w-5" /></span>
        <div>
          <p className="font-bold">Parent or guardian declaration</p>
          <p className="mt-0.5 text-sm text-muted-foreground">This booking includes a participant under 18. A parent or legal guardian must complete these details.</p>
        </div>
      </div>
      <div className="grid gap-4 p-5 sm:grid-cols-2">
        <div className="space-y-2"><Label htmlFor="guardian-name">Parent or guardian full name *</Label><Input id="guardian-name" value={guardianName} onChange={(e) => setGuardianName(e.target.value)} autoComplete="name" /></div>
        <div className="space-y-2"><Label htmlFor="guardian-relationship">Relationship to participant *</Label><Input id="guardian-relationship" value={guardianRelationship} onChange={(e) => setGuardianRelationship(e.target.value)} placeholder="Parent, legal guardian…" /></div>
        <div className="space-y-2"><Label htmlFor="guardian-email">Parent or guardian email</Label><Input id="guardian-email" type="email" value={guardianEmail} onChange={(e) => setGuardianEmail(e.target.value)} autoComplete="email" /></div>
        <div className="space-y-2"><Label htmlFor="guardian-phone">Parent or guardian phone</Label><Input id="guardian-phone" type="tel" value={guardianPhone} onChange={(e) => setGuardianPhone(e.target.value)} placeholder="+91 98765 43210" autoComplete="tel" /></div>
      </div>
      <label className={`mx-5 mb-5 flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition-colors ${guardianConsentAccepted ? "border-emerald-300 bg-emerald-50" : "border-slate-200 bg-white hover:border-primary/40 hover:bg-primary/[0.03]"}`}>
        <input aria-label="I confirm I am 18 or older and the parent or legal guardian of every participant under 18." type="checkbox" checked={guardianConsentAccepted} onChange={(e) => setGuardianConsentAccepted(e.target.checked)} className="mt-0.5 h-5 w-5 shrink-0 rounded border-slate-300 accent-emerald-600" />
        <span><span className="block text-sm font-semibold">I confirm I am 18 or older and the parent or legal guardian of every participant under 18.</span><span className="mt-1 block text-xs leading-5 text-muted-foreground">I consent to SportPass and the organizer processing the child’s registration details for this event.</span></span>
      </label>
    </div>
  );

  // Team-specific view: show all participants in a table/grid with all fields together per member
  const teamParticipantsView = () => {
    const entryKeys = Array.from(new Set(riders.map((r) => r.entryKey)));
    const firstRider = riders[0];
    const firstTier = firstRider ? event?.tiers.find((tier) => tier.id === firstRider.ticketId) : undefined;
    const minMembers = firstTier?.teamSizeMin ?? 1;
    const maxMembers = firstTier?.teamSizeMax ?? 50;

    return (
      <div className="space-y-6">
        {entryKeys.map((entryKey, entryIdx) => {
          const entryRiders = riders.filter((r) => r.entryKey === entryKey).sort((a, b) => a.participantIndex - b.participantIndex);
          const entryRider = entryRiders[0];
          const fields = fieldsForRider(entryRider);

          // Group fields by type
          // Team info fields (collected once): team_name, captain_name
          const teamInfoFieldIds = ["team_name", "captain_name"];
          const teamInfoFields = fields.filter((f) => teamInfoFieldIds.includes(f.id));
          const contactFields = fields.filter((f) => CONTACT_FIELD_IDS.includes(f.id));
          // Per-member fields: everything that is NOT team info and NOT contact
          const memberFields = fields.filter((f) => !teamInfoFieldIds.includes(f.id) && !CONTACT_FIELD_IDS.includes(f.id));
          const allOtherFields: ParticipantFieldConfig[] = [];

          return (
            <div key={entryKey} className="overflow-hidden rounded-2xl border-2 border-primary/30 bg-card shadow-sm">
              <div className="flex items-start justify-between gap-4 bg-primary/5 px-5 py-4 sm:px-6">
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wider text-primary">
                    Entry {entryIdx + 1} · {entryRiders.length} member{entryRiders.length !== 1 ? "s" : ""}
                  </p>
                  <h3 className="mt-1 text-xl font-bold">{firstTier?.name}</h3>
                </div>
                <div className="flex flex-col items-end gap-2 sm:flex-row sm:items-center">
                  <p className="whitespace-nowrap text-lg font-bold text-primary">₹{firstTier?.price.toLocaleString("en-IN")}</p>
                </div>
              </div>
              <div className="space-y-5 p-3 sm:space-y-6 sm:p-6">
                {/* Team information (collected once per entry) */}
                {teamInfoFields.length > 0 && (
                  <section className="space-y-4 border-b pb-6">
                    <div>
                      <h4 className="font-bold">Team information</h4>
                      <p className="text-sm text-muted-foreground">Collected once for the whole team.</p>
                    </div>
                    {renderFieldGrid(entryRider, teamInfoFields)}
                  </section>
                )}

                {/* Captain contact (collected once per entry) - now after team info */}
                {contactFields.length > 0 && (
                  <section className="space-y-4 border-b pb-6">
                    <div>
                      <h4 className="font-bold">Captain contact</h4>
                      <p className="text-sm text-muted-foreground">One email or phone number is used for this entire team.</p>
                    </div>
                    {renderFieldGrid(entryRider, contactFields)}
                  </section>
                )}

                {/* All member details in a single row per member */}
                <section className="space-y-4 border-b pb-6">
                  <div className="flex items-center justify-between">
                    <div>
                      <h4 className="font-bold">Member details</h4>
                      <p className="text-sm text-muted-foreground">Use the person who will participate in this event.</p>
                    </div>
                    <div className="flex gap-2">
                      {entryRiders.length > minMembers && (
                        <Button type="button" variant="outline" size="sm" onClick={() => removeTeamMember(entryRiders[entryRiders.length - 1].key)}>
                          <Trash2 className="mr-1 h-4 w-4" /> Remove last
                        </Button>
                      )}
                      {entryRiders.length < maxMembers && (
                        <Button type="button" variant="outline" size="sm" onClick={() => addTeamMember(entryKey, firstRider?.ticketId || "")}>
                          <Plus className="mr-1 h-4 w-4" /> Add member
                        </Button>
                      )}
                    </div>
                  </div>
                  <div className="space-y-3">
                    {entryRiders.map((rider, idx) => {
                      const memberFieldsGroup = memberFields.concat(allOtherFields).sort((a, b) => a.order - b.order);
                      return (
                        <div key={rider.key} className="overflow-hidden rounded-xl border bg-secondary/20 shadow-sm">
                          <div className="border-b bg-muted/30 px-4 py-2">
                            <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                              Member {rider.participantIndex + 1}
                            </span>
                            {!riderReady(rider) && <span className="ml-2 text-xs text-amber-600">Incomplete</span>}
                          </div>
                          <div className="p-4">
                            {renderFieldGrid(rider, memberFieldsGroup)}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>

                {/* Other fields (if any remain) */}
                {allOtherFields.length > 0 && entryRiders.some((r) => otherFields.some((f) => r.responses[f.id] !== undefined)) && (
                  <section className="space-y-4">
                    <div>
                      <h4 className="font-bold">Event details</h4>
                      <p className="text-sm text-muted-foreground">These details can be different for every participant.</p>
                    </div>
                    <div className="space-y-4">
                      {entryRiders.map((rider) => (
                        <div key={rider.key} className="overflow-hidden rounded-xl border bg-secondary/20 shadow-sm">
                          <div className="border-b bg-muted/30 px-4 py-2">
                            <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Member {rider.participantIndex + 1} details</span>
                          </div>
                          <div className="p-4">
                            {renderFieldGrid(rider, allOtherFields)}
                          </div>
                        </div>
                      ))}
                    </div>
                  </section>
                )}
              </div>
            </div>
          );
        })}
      </div>
    );
  };

  const usesParticipantWizard = selectedTiers[0]?.entryType !== "team";
  const participantNavigator = () => (
    <nav aria-label="Participants" className="space-y-4">
      <div className="flex items-center justify-between text-sm">
        <span className="font-semibold">Participants</span>
        <span className="text-muted-foreground">{completedRiders}/{totalParticipants} complete</span>
      </div>
      <div className="max-h-[50vh] space-y-4 overflow-y-auto overscroll-contain pr-1">
        {entryGroups.map((group, entryIndex) => (
          <div key={group[0].entryKey} className="space-y-1">
            <p className="px-2 text-xs font-medium text-muted-foreground">Entry {entryIndex + 1} · {tierById.get(group[0].ticketId)?.name}</p>
            {group.map((rider) => {
              const index = riders.findIndex((item) => item.key === rider.key);
              const active = index === activeRiderIndex;
              const name = String(rider.responses.full_name ?? "").trim();
              const complete = riderReady(rider);
              return (
                <button key={rider.key} type="button" aria-current={active ? "step" : undefined}
                  onClick={(event) => {
                    setActiveRiderIndex(index);
                    event.currentTarget.closest("details")?.removeAttribute("open");
                  }}
                  className={`flex w-full items-center gap-3 rounded-lg border-l-4 px-3 py-3 text-left text-sm transition-colors ${active ? "border-primary bg-primary/10" : "border-transparent hover:bg-muted"}`}>
                  <span className="text-xs tabular-nums text-muted-foreground">{index + 1}</span>
                  <span className="min-w-0 flex-1">
                    <span className={`block break-words font-medium ${active ? "text-primary" : ""}`}>{name || "Add participant name"}</span>
                    <span className="mt-0.5 block text-xs text-muted-foreground">{group.length > 1 ? `Player ${rider.participantIndex + 1} · ` : ""}{active ? "Editing" : complete ? "Complete" : "Needs details"}</span>
                  </span>
                  {complete && <CheckCircle2 aria-label="Complete" className="h-4 w-4 shrink-0 text-accent" />}
                </button>
              );
            })}
          </div>
        ))}
      </div>
    </nav>
  );

  return (
    <Layout hideSupportButton focusedCheckout>
      <div className={`checkout-page mx-auto max-w-7xl px-3 py-4 sm:px-6 sm:py-7 lg:px-10 ${currentStep === 0 ? "checkout-page--review" : ""}`}>
        <div className="mb-2 flex items-center justify-between sm:mb-4">
          <button onClick={() => (currentStep === 1 && usesParticipantWizard && activeRiderIndex > 0 ? setActiveRiderIndex(activeRiderIndex - 1) : currentStep > 0 && !registration ? setCurrentStep(currentStep - 1) : navigate(`/event/${event.id}`))} className="inline-flex min-h-8 items-center gap-1 text-sm text-muted-foreground transition-colors hover:text-foreground"><ArrowLeft className="h-4 w-4" /> <span className="sm:hidden">Back</span><span className="hidden sm:inline">{currentStep > 0 && !registration ? "Previous step" : "Back to event"}</span></button>
          <span className="text-xs font-semibold text-primary sm:hidden">Step {Math.min(currentStep + 1, progressLabels.length)} of {progressLabels.length}</span>
        </div>
        {event.approvalRequired && <div role="status" className="mb-4 rounded-xl border border-blue-200 bg-blue-50 p-4 text-sm leading-6 text-blue-950"><p className="font-semibold">Your registration needs organizer approval</p><p>Submit your details for review. No payment is required. We’ll email your ticket and QR code after the organizer approves your request.</p></div>}
        <header className="checkout-header mb-3">
          <p className="hidden text-xs font-semibold text-primary sm:block">Step {Math.min(currentStep + 1, progressLabels.length)} of {progressLabels.length}</p>
          <h1 className="mt-1 text-2xl font-extrabold tracking-tight sm:text-3xl">{stepHeading}</h1>
          <p className="mt-2 hidden text-sm text-muted-foreground sm:block">{stepDescription}</p>
          <div className={`checkout-mobile-event-card mt-4 items-center gap-3 rounded-2xl border border-primary/10 bg-card p-3 sm:hidden ${currentStep === 0 ? "hidden" : "flex"}`}>
            <img src={event.image} alt="" className="h-14 w-14 shrink-0 rounded-xl object-cover" />
            <div className="min-w-0"><p className="truncate text-sm font-bold">{event.title}</p><p className="mt-1 truncate text-xs text-muted-foreground">{event.date} · {event.location}</p></div>
          </div>
          {offer && !registration && <div role="status" className="mt-4 overflow-hidden rounded-lg border border-orange-200 bg-orange-50 sm:mt-5">
            <div className="flex items-start gap-3 border-b border-orange-200/70 px-4 py-4 sm:px-5">
              <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-orange-500 text-white sm:h-9 sm:w-9"><Clock3 className="h-4 w-4 sm:h-5 sm:w-5" /></span>
              <div className="min-w-0"><p className="font-bold text-orange-950">Your place is reserved</p><p className="mt-1 text-sm leading-5 text-orange-900/80">Complete the participant details before the reservation expires.</p></div>
            </div>
            <div className="grid gap-3 px-4 py-3.5 text-sm sm:grid-cols-2 sm:px-5 sm:py-4">
              <div><p className="text-xs font-semibold uppercase tracking-wide text-orange-900/60">Reservation expires</p><p className="mt-1 font-bold text-orange-950">{new Date(offer.expiresAt).toLocaleString()}</p></div>
              <div><p className="text-xs font-semibold uppercase tracking-wide text-orange-900/60">Payment</p><p className="mt-1 font-bold text-orange-950">{offer.waivePayment ? "Waived by the organizer" : freeWaitlistTicket ? "No ticket payment needed" : "Pay after details are submitted"}</p></div>
            </div>
          </div>}
          <details className={currentStep === 0 ? "hidden" : "mt-2 hidden text-sm sm:block"}>
            <summary className="cursor-pointer py-2 text-muted-foreground">{entryCount} {entryCount === 1 ? "entry" : "entries"} · View booking</summary>
            <div className="mt-1 rounded-lg border bg-card p-3">
              <p className="break-words font-medium">{event.title}</p>
              <p className="mt-1 text-xs text-muted-foreground">{event.date}{registration ? ` · ${entryCount} ${entryCount === 1 ? "ticket" : "tickets"}` : ""}</p>
            </div>
          </details>
        </header>
        <nav aria-label="Checkout progress" className="checkout-progress mb-4">
          <ol className="flex gap-3">
            {progressLabels.map((label, index) => (
              <li key={label} aria-current={index === currentStep ? "step" : undefined} className="checkout-progress__item min-w-0 flex-1">
                <div className={`checkout-progress__bar h-1 rounded-full ${index <= currentStep ? "bg-primary" : "bg-secondary"}`} />
                <span className={`mt-1.5 block text-xs ${index === currentStep ? "font-bold text-foreground" : "text-muted-foreground"}`}>{index < currentStep ? "✓ " : ""}{label}</span>
              </li>
            ))}
          </ol>
        </nav>

        <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_300px]">
          <main className="checkout-main min-w-0">
            {currentStep === 1 && <div className="sticky top-16 z-10 mb-3 rounded-lg border bg-card/95 px-3 py-2 shadow-sm backdrop-blur">
              <div className="flex items-center justify-between gap-3 text-sm"><span className="truncate font-semibold">{String(activeRider?.responses.full_name || `Participant ${activeRiderIndex + 1}`)}</span><span className="shrink-0 text-xs text-muted-foreground">{completedRiders}/{totalParticipants} complete</span></div>
              <p className="mt-0.5 truncate text-xs text-muted-foreground" aria-live="polite">{remainingFields > 0 ? `${remainingFields} required ${remainingFields === 1 ? "field" : "fields"} remaining` : participantReady ? "Details complete — review the declarations below." : "Complete the remaining contact, pickup or add-on selections."}</p>
            </div>}
            {currentStep === 1 && usesParticipantWizard && totalParticipants > 1 && <details className="mb-5 rounded-xl border bg-card p-4 lg:hidden">
              <summary className="cursor-pointer text-sm font-semibold">Participant {activeRiderIndex + 1} of {totalParticipants} · Change</summary>
              <div className="mt-4">{participantNavigator()}</div>
            </details>}

            {currentStep === 0 && <section className="checkout-step-panel space-y-5">
              <h2 className="sr-only">Your selection</h2>
              <div className="overflow-hidden rounded-2xl border bg-card">
                <div className="flex items-start gap-3 border-b p-4">
                  <img src={event.image} alt="" className="h-16 w-14 shrink-0 rounded-lg object-cover" />
                  <div className="min-w-0"><h2 className="text-sm font-bold leading-5">{event.title}</h2><p className="mt-1 text-xs leading-5 text-muted-foreground">{new Date(event.date + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })} · {event.location}</p></div>
                </div>
                <div className="divide-y px-4">{selectedTiers.map((tier) => {
                  const quantity = cart.find((line) => line.ticketId === tier.id)?.quantity ?? 0;
                  return <div key={tier.id} className="flex items-start justify-between gap-3 py-4"><div className="min-w-0"><p className="text-sm font-semibold">{quantity} × {tier.name}</p><p className="mt-1 text-xs leading-5 text-muted-foreground">{tier.description}</p></div><div className="shrink-0 text-right"><p className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Ticket fee</p><p className="text-sm font-semibold tabular-nums">{formatPaise(tier.price * quantity * 100)}</p></div></div>;
                })}</div>
                <div className="checkout-review-fees space-y-2 border-t px-4 py-3 text-sm">
                  <div className="flex items-center justify-between gap-3 text-muted-foreground"><span>Registration fee</span><span className="tabular-nums">{formatPaise(totalPaise)}</span></div>
                  {participantBearsFee && sportPassFeePaise > 0 && <div className="flex items-center justify-between gap-3 text-muted-foreground"><span>SportPass fee</span><span className="tabular-nums">{formatPaise(sportPassFeePaise)}</span></div>}
                  <div className="flex items-center justify-between gap-3 border-t pt-2 font-bold"><span>Total to pay</span><span className="tabular-nums text-primary">{formatPaise(participantTotalPreviewPaise)}</span></div>
                </div>
                <div className="flex items-center justify-between border-t px-4 py-3 text-xs text-muted-foreground"><span>QR ticket after confirmation</span><button type="button" className="min-h-8 font-semibold text-primary" onClick={() => navigate(`/event/${event.id}`)}>Edit selection</button></div>
              </div>
              <div className="px-1 text-sm">
                {!isInitialized ? <p className="text-muted-foreground">Checking your account…</p> : isParticipant ? <p className="text-muted-foreground">Tickets will be saved to your account.</p> : <><p className="font-medium">Continue as a guest</p><p className="mt-1 text-xs leading-5 text-muted-foreground">You’ll receive a private code to save your booking.</p>{!user && <div className="mt-2 flex gap-4"><button type="button" className="min-h-10 text-sm font-semibold text-primary" onClick={() => navigate("/login", { state: { from: checkoutReturnPath } })}>Sign in instead</button><button type="button" className="min-h-10 text-sm text-muted-foreground underline" onClick={() => navigate("/signup?type=participant", { state: { from: checkoutReturnPath } })}>Create account</button></div>}</>}
              </div>
              <Button onClick={() => { if (!isParticipant) setRegistrationMode("guest"); setCurrentStep(1); }} disabled={!isInitialized} size="lg" className="checkout-continue-button h-12 w-full">{isParticipant ? "Continue to details" : "Continue as guest"}<ArrowRight className="ml-2 h-4 w-4" /></Button>
            </section>}

            {currentStep === 1 && activeRider && (() => {
              // For team events with team entryType, show simplified team view
              const firstRider = riders[0];
              const firstTier = firstRider ? event?.tiers.find((tier) => tier.id === firstRider.ticketId) : undefined;
              const isTeamEvent = firstTier?.entryType === "team";

              if (isTeamEvent) {
                return (
                  <section className="checkout-step-panel space-y-5">
                    <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-end">
                      <div>
                        <h2 className="text-xl font-bold">{participantLabel} details</h2>
                        <p className="mt-1 text-sm text-muted-foreground">Complete all participant details below.</p>
                      </div>
                      <p className="text-sm font-medium text-muted-foreground">{completedRiders} of {totalParticipants} complete</p>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-secondary">
                      <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${totalParticipants ? (completedRiders / totalParticipants) * 100 : 0}%` }} />
                    </div>
                    <div className="flex items-center gap-2 rounded-lg border border-primary/20 bg-primary/[0.06] px-3 py-2 text-xs sm:hidden" role="status">
                      <ChevronDown className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
                      <span>Scroll down to complete all required fields</span>
                    </div>
                    {teamParticipantsView()}
                    {guardianDeclaration}
                    {waiverEnabled && <div data-checkout-requirement="waiver" className="rounded-2xl border border-border bg-card p-5"><h3 className="font-bold text-card-foreground">{event.waiver?.title || "Waiver & Declaration"}</h3><p className="mt-3 max-h-64 overflow-y-auto whitespace-pre-wrap text-sm leading-6 text-muted-foreground">{event.waiver?.text}</p><label className={`mt-4 flex cursor-pointer items-start gap-3 rounded-xl border p-4 text-sm font-semibold transition-colors ${waiverAccepted ? "border-emerald-300 bg-emerald-50 text-emerald-950 dark:border-emerald-400/70 dark:bg-emerald-950/40 dark:text-emerald-100" : "border-border bg-muted/30 text-foreground hover:bg-muted/50"}`}><input aria-label="I have read and agree to the Waiver & Declaration." type="checkbox" checked={waiverAccepted} onChange={(e) => setWaiverAccepted(e.target.checked)} className="mt-0.5 h-5 w-5 accent-emerald-600" /><span>I have read and agree to the above Waiver &amp; Declaration.</span></label></div>}
                    {totalPaise > 0 && <div data-checkout-requirement="responsibility" className="overflow-hidden rounded-2xl border border-orange-200 bg-orange-50 shadow-sm dark:border-orange-400/30 dark:bg-orange-950/30"><div className="border-b border-orange-200/70 px-5 py-4 dark:border-orange-400/20"><p className="font-bold text-card-foreground">About this booking</p><p className="mt-1 text-sm text-muted-foreground">Please review who is responsible for your event experience.</p></div><div className="space-y-3 px-5 py-4 text-sm leading-6 text-muted-foreground"><p>This event is organized and conducted by <span className="font-semibold text-card-foreground">{event.organizer}</span>. SportPass India provides the registration, ticketing and event-management platform.</p><p>The organizer is responsible for the event’s conduct, venue, permissions, safety, cancellations and refunds under the displayed refund policy.</p></div><label className={`m-4 mt-0 flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition-colors ${responsibilityAcknowledged ? "border-emerald-300 bg-emerald-50 text-emerald-950 dark:border-emerald-400/70 dark:bg-emerald-950/40 dark:text-emerald-100" : "border-border bg-card/60 text-foreground hover:border-orange-300 hover:bg-orange-100/40"}`}><input aria-label="I have reviewed the event, organizer and refund details." type="checkbox" checked={responsibilityAcknowledged} onChange={(e) => setResponsibilityAcknowledged(e.target.checked)} className="mt-0.5 h-5 w-5 shrink-0 rounded border-border accent-emerald-600" /><span><span className="block text-sm font-semibold">I have reviewed the event, organizer and refund details.</span><span className="mt-1 block text-xs leading-5 text-muted-foreground">Required before continuing to payment.</span></span></label></div>}
                    <div className="checkout-details-action sticky bottom-0 z-20 -mx-3 flex flex-col-reverse gap-2 bg-background/95 px-3 pt-2 pb-[max(0.5rem,env(safe-area-inset-bottom))] backdrop-blur sm:static sm:mx-0 sm:flex-row sm:justify-between sm:bg-transparent sm:p-0 sm:backdrop-blur-none">
                      <button type="button" className="flex min-h-11 items-center justify-between text-sm sm:hidden" onClick={() => setPriceSheetOpen(true)}><span>Total {formatPaise(participantTotalPreviewPaise)}</span><span className="text-primary">View breakdown</span></button>
                      <Button type="button" className="hidden sm:inline-flex" variant="outline" onClick={() => setCurrentStep(0)}>
                        <ArrowLeft className="mr-2 h-4 w-4" /> Previous
                      </Button>
                      <Button type="button" onClick={createRegistration} disabled={loading}>
                        {loading ? "Submitting…" : event.approvalRequired ? "Submit for organizer approval" : totalPaise === 0 ? "Complete free registrations" : "Continue to payment"}
                        <ArrowRight className="ml-2 h-4 w-4" />
                      </Button>
                    </div>
                    {!participantReady && (
                      <p className="text-right text-sm text-muted-foreground">Complete the required {participantLabel.toLowerCase()} fields for every {participantLabel.toLowerCase()} before continuing.</p>
                    )}
                  </section>
                );
              }

              // Original step-by-step wizard for individual events
              return (
                <section className="checkout-step-panel space-y-5">
                  {totalParticipants > 1 && <p className="text-xs text-muted-foreground">{completedRiders} of {totalParticipants} complete</p>}
                  <div className="flex items-center gap-2 rounded-lg border border-primary/20 bg-primary/[0.06] px-3 py-2 text-xs sm:hidden" role="status">
                    <ChevronDown className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
                    <span>Scroll down to complete all required fields</span>
                  </div>
                  <div className="overflow-hidden rounded-xl border bg-card">
                    <div className="flex items-start justify-between gap-3 border-b bg-muted/20 px-4 py-3 sm:px-6 sm:py-4">
                      <div>
                        {totalParticipants > 1 && <p className="text-xs font-semibold text-primary">{participantLabel} {activeRiderIndex + 1} of {totalParticipants}</p>}
                        <h3 className="text-sm font-bold sm:text-xl">{activeTier?.name}</h3>
                        <p className="mt-1 hidden text-sm text-muted-foreground sm:block">{activeTier?.description}</p>
                      </div>
                      <div className="flex flex-col items-end gap-2 sm:flex-row sm:items-center">
                        <p className="whitespace-nowrap text-lg font-bold text-primary">₹{activeTier?.price.toLocaleString("en-IN")}</p>
                      </div>
                    </div>
                    <div className="space-y-4 p-4 sm:space-y-5 sm:p-6">
                      {activeIsTeam && activeRider.participantIndex === 0 && teamInfoFields.length > 0 && (
                        <section className="space-y-4">
                          <div>
                            <h4 className="font-bold">Team information</h4>
                            <p className="text-sm text-muted-foreground">Collected once for the whole team.</p>
                          </div>
                          {renderFieldGrid(activeRider, teamInfoFields)}
                        </section>
                      )}
                      <section className="space-y-4">
                        {activeIsTeam && <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Member {activeRider.participantIndex + 1}</div>}
                        <h4 className="sr-only">{activeIsTeam ? "Member details" : "Participant identity"}</h4>
                        {renderFieldGrid(activeRider, identityFields)}
                      </section>
                      {activeRider.participantIndex === 0 && contactFields.length > 0 && (
                        <section className="space-y-3 sm:space-y-4 sm:border-t sm:pt-6">
                          <div className="hidden sm:block">
                            <h4 className="font-bold">{activeIsTeam ? "Captain contact" : "Entry contact"}</h4>
                            <p className="text-sm text-muted-foreground">One email or phone number is used for this entire {activeIsTeam ? "team" : "entry"}.</p>
                          </div>
                          {renderFieldGrid(activeRider, contactFields)}
                        </section>
                      )}
                      {otherFields.length > 0 && (
                        <section className="space-y-3 border-t pt-4 sm:space-y-4 sm:pt-6">
                          <div>
                            <h4 className="font-bold">Event details</h4>
                            <p className="hidden text-sm text-muted-foreground sm:block">These details can be different for every participant.</p>
                          </div>
                          {renderFieldGrid(activeRider, otherFields)}
                        </section>
                      )}
                      {emergencyFields.length > 0 && !emergencyFields.some((field) => field.required) && (
                        <details key={`emergency-${activeRider.key}`} className="group border-t pt-4 sm:hidden">
                          <summary className="cursor-pointer text-sm font-semibold">Emergency contact <span className="font-normal text-muted-foreground">(optional)</span></summary>
                          <div className="mt-3">{renderFieldGrid(activeRider, emergencyFields)}</div>
                        </details>
                      )}
                      {emergencyFields.length > 0 && (
                        <section className={`${emergencyFields.some((field) => field.required) ? "" : "hidden sm:block "}space-y-3 border-t pt-4 sm:space-y-4 sm:pt-6`}>
                          <div>
                            <h4 className="font-bold">Emergency contact</h4>
                            <p className="hidden text-sm text-muted-foreground sm:block">Who should we contact if this {participantLabel.toLowerCase()} needs help?</p>
                          </div>
                          {renderFieldGrid(activeRider, emergencyFields)}
                        </section>
                      )}
                      {pickupEnabled && pickupPoints.length > 0 && (
                        <section className="space-y-3 border-t pt-4 sm:space-y-4 sm:pt-6">
                          <div className="hidden sm:block">
                            <h4 className="font-bold">{meetingLabel}</h4>
                            <p className="text-sm text-muted-foreground">Choose the {meetingLabel.toLowerCase()} for this {participantLabel.toLowerCase()}.</p>
                          </div>
                          <div data-checkout-field={`${activeRider.key}:${PICKUP_POINT_FIELD_ID}`} className="space-y-2">
                            <Label>{meetingLabel}{pickupRequired ? " *" : ""}</Label>
                            <Select
                              value={activeRider.responses[PICKUP_POINT_FIELD_ID] === undefined ? "" : String(activeRider.responses[PICKUP_POINT_FIELD_ID])}
                              onValueChange={(value) => updateResponse(activeRider.key, pickupField, value)}
                            >
                              <SelectTrigger>
                                <SelectValue placeholder={`Select a ${meetingLabel.toLowerCase()}`} />
                              </SelectTrigger>
                              <SelectContent>
                                {pickupPoints.map((point) => (
                                  <SelectItem key={point.id} value={point.id}>{point.name}</SelectItem>
                                ))}
                              </SelectContent>
                            </Select>
                          </div>
                        </section>
                      )}
                      {addons.length > 0 && (
                        <section className="space-y-4 border-t pt-6">
                          <div>
                            <h4 className="font-bold">Add-ons for this entry</h4>
                            <p className="text-sm text-muted-foreground">Add-ons are optional and saved once for this entry. Leave the quantity at 0 if you do not need one.</p>
                          </div>
                          <div className="grid gap-4 sm:grid-cols-2">
                            {addons.map((addon) => {
                              const addonQuantity = activeRider.selections[addon.id]?.qty ?? 0;
                              const minQuantity = addon.required ? 1 : 0;
                              const maxQuantity = addon.max_qty ?? Number.POSITIVE_INFINITY;
                              return (
                              <div key={addon.id} data-checkout-addon={`${activeRider.key}:${addon.id}`} className="space-y-2">
                                <Label>
                                  {addon.name}
                                  {addon.required ? " *" : ""}
                                  {addon.price_paise > 0 && <span className="text-muted-foreground">(+₹{(addon.price_paise / 100).toFixed(2)}{addon.type === "quantity" ? " each" : ""})</span>}
                                </Label>
                                {addon.description && <p className="text-xs leading-5 text-muted-foreground">{addon.description}</p>}
                                {addon.type === "quantity" ? (
                                  <div className="flex h-11 w-fit items-center rounded-lg border bg-background">
                                    <Button
                                      type="button"
                                      variant="ghost"
                                      size="icon"
                                      className="h-10 w-10 rounded-r-none"
                                      aria-label={`Remove one ${addon.name}`}
                                      disabled={addonQuantity <= minQuantity}
                                      onClick={() => updateAddon(activeRider.key, addon, String(addonQuantity - 1))}
                                    >
                                      <Minus className="h-4 w-4" />
                                    </Button>
                                    <span aria-live="polite" className="w-10 text-center text-sm font-semibold tabular-nums">{addonQuantity}</span>
                                    <Button
                                      type="button"
                                      variant="ghost"
                                      size="icon"
                                      className="h-10 w-10 rounded-l-none"
                                      aria-label={`Add one ${addon.name}`}
                                      disabled={addonQuantity >= maxQuantity}
                                      onClick={() => updateAddon(activeRider.key, addon, String(addonQuantity + 1))}
                                    >
                                      <Plus className="h-4 w-4" />
                                    </Button>
                                  </div>
                                ) : (
                                  <Select value={activeRider.selections[addon.id]?.selected ?? ""} onValueChange={(value) => updateAddon(activeRider.key, addon, value)}>
                                    <SelectTrigger>
                                      <SelectValue placeholder="Select an option" />
                                    </SelectTrigger>
                                    <SelectContent>
                                      {(addon.options ?? []).map((option) => (
                                        <SelectItem key={option} value={option}>
                                          {option}
                                        </SelectItem>
                                      ))}
                                    </SelectContent>
                                  </Select>
                                )}
                              </div>
                              );
                            })}
                          </div>
                        </section>
                      )}
                    </div>
                  </div>
                  {activeIsTeam && (() => {
                    const entryMembers = riders.filter((r) => r.entryKey === activeRider.entryKey);
                    const tier = tierById.get(activeRider.ticketId);
                    const min = tier?.teamSizeMin ?? 1;
                    const max = tier?.teamSizeMax ?? entryMembers.length;
                    return (
                      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dashed p-4">
                        <p className="text-sm text-muted-foreground">{entryMembers.length} member{entryMembers.length !== 1 ? "s" : ""} added (min {min}, max {max})</p>
                        <div className="flex gap-2">
                          {entryMembers.length > min && <Button type="button" variant="outline" size="sm" onClick={() => removeTeamMember(activeRider.key)}>Remove this member</Button>}
                          {entryMembers.length < max && <Button type="button" variant="outline" size="sm" onClick={() => addTeamMember(activeRider.entryKey, activeRider.ticketId)}><Plus className="mr-1 h-4 w-4" /> Add member</Button>}
                        </div>
                      </div>
                    );
                  })()}
                  {activeRiderIndex === totalParticipants - 1 && guardianDeclaration}
                  {activeRiderIndex === totalParticipants - 1 && waiverEnabled && <div data-checkout-requirement="waiver" className="overflow-hidden rounded-2xl border border-border bg-card shadow-sm">
                    <div className="flex gap-3 border-b px-5 py-4"><span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-primary/10 text-primary"><Shield className="h-5 w-5" /></span><div><p className="font-bold">{event.waiver?.title || "Waiver & Declaration"}</p><p className="mt-0.5 text-sm text-muted-foreground">Please read and accept before continuing.</p></div></div>
                    <div className="max-h-64 overflow-y-auto whitespace-pre-wrap px-5 py-4 text-sm leading-6 text-muted-foreground">{event.waiver?.text}</div>
                    <label className={`m-4 mt-0 flex cursor-pointer items-start gap-3 rounded-xl border p-4 text-sm font-semibold transition-colors ${waiverAccepted ? "border-emerald-300 bg-emerald-50 text-emerald-950 dark:border-emerald-400/70 dark:bg-emerald-950/40 dark:text-emerald-100" : "border-border bg-muted/30 text-foreground hover:border-primary/40 hover:bg-muted/50"}`}><input aria-label="I have read and agree to the Waiver & Declaration." type="checkbox" checked={waiverAccepted} onChange={(e) => setWaiverAccepted(e.target.checked)} className="mt-0.5 h-5 w-5 shrink-0 rounded border-border accent-emerald-600" /><span>I have read and agree to the above Waiver &amp; Declaration.</span></label>
                  </div>}
                  {activeRiderIndex === totalParticipants - 1 && totalPaise > 0 && <div data-checkout-requirement="responsibility" className="overflow-hidden rounded-2xl border border-orange-200 bg-gradient-to-br from-orange-50 via-white to-white shadow-sm dark:border-orange-400/30 dark:from-orange-950/40 dark:via-card dark:to-card">
                    <div className="flex gap-3 border-b border-orange-100 px-5 py-4 dark:border-orange-400/20"><span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-orange-100 text-orange-700 dark:bg-orange-400/15 dark:text-orange-300"><Shield className="h-5 w-5" /></span><div><p className="font-bold text-card-foreground">About this booking</p><p className="mt-0.5 text-sm text-muted-foreground">Please review who is responsible for your event experience.</p></div></div>
                    <div className="space-y-3 px-5 py-4 text-sm leading-6 text-muted-foreground"><p>This event is organized and conducted by <span className="font-semibold text-card-foreground">{event.organizer}</span>. SportPass India provides the registration, ticketing and event-management platform.</p><p>The organizer is responsible for the event’s conduct, venue, permissions, safety, cancellations and refunds under the displayed refund policy.</p>{event.paymentSettings?.method === "DIRECT_UPI" && <p>The registration amount is paid directly to <span className="font-semibold text-card-foreground">{event.paymentSettings.payeeName || event.organizer}</span> and is not held by SportPass India.</p>}</div>
                    <label className={`m-4 mt-0 flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition-colors ${responsibilityAcknowledged ? "border-emerald-300 bg-emerald-50 text-emerald-950 dark:border-emerald-400/70 dark:bg-emerald-950/40 dark:text-emerald-100" : "border-border bg-muted/30 text-foreground hover:border-orange-300 hover:bg-muted/50"}`}><input aria-label="I have reviewed the event, organizer and refund details." type="checkbox" checked={responsibilityAcknowledged} onChange={(e) => setResponsibilityAcknowledged(e.target.checked)} className="mt-0.5 h-5 w-5 shrink-0 rounded border-border accent-emerald-600" /><span><span className="block text-sm font-semibold">I have reviewed the event, organizer and refund details.</span><span className="mt-1 block text-xs leading-5 text-muted-foreground">Required before continuing to payment.</span></span></label>
                  </div>}
                  <p className="text-xs leading-5 text-muted-foreground">By continuing, you agree to the SportPass India <Link to="/terms-of-service" target="_blank" className="font-semibold text-primary underline underline-offset-2">Terms of Service</Link> and acknowledge the <Link to="/privacy-policy" target="_blank" className="font-semibold text-primary underline underline-offset-2">Privacy Policy</Link>. If you register another person, you confirm that you are authorized to provide their information.</p>
                  <div className="checkout-details-action sticky bottom-0 z-20 -mx-3 flex flex-col-reverse gap-2 bg-background/95 px-3 pt-2 pb-[max(0.5rem,env(safe-area-inset-bottom))] backdrop-blur sm:static sm:mx-0 sm:flex-row sm:items-center sm:justify-between sm:bg-transparent sm:p-0 sm:backdrop-blur-none">
                    <button type="button" className="checkout-details-total flex w-full items-center justify-between gap-4 border-t pt-2 text-left sm:hidden" onClick={() => setPriceSheetOpen(true)} aria-label={`View price breakdown for ${formatPaise(participantTotalPreviewPaise)}`}><div><p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Total</p><p className="text-lg font-extrabold tabular-nums text-primary">{formatPaise(participantTotalPreviewPaise)}</p></div><span className="text-xs font-medium text-primary">View breakdown</span></button>
                    <Button type="button" className="hidden sm:inline-flex" variant="outline" onClick={() => activeRiderIndex > 0 ? setActiveRiderIndex(activeRiderIndex - 1) : setCurrentStep(0)}><ArrowLeft className="mr-2 h-4 w-4" /> Previous</Button>
                    {activeRiderIndex < totalParticipants - 1 ? <Button type="button" onClick={() => { if (!riderReady(activeRider)) { focusFirstIncompleteRider([activeRiderIndex]); toast.error(`Complete the required ${participantLabel.toLowerCase()} fields for this ${participantLabel.toLowerCase()}.`); return; } setActiveRiderIndex(activeRiderIndex + 1); }}>Save {participantLabel.toLowerCase()} & continue<ArrowRight className="ml-2 h-4 w-4" /></Button> : <Button type="button" className="sm:min-w-52" onClick={createRegistration} disabled={loading}>{loading ? "Creating registrations…" : event.approvalRequired ? "Submit for organizer approval" : totalPaise === 0 ? "Complete free registrations" : "Continue to payment"}<ArrowRight className="ml-2 h-4 w-4" /></Button>}
                  </div>
                  {!participantReady && activeRiderIndex === totalParticipants - 1 && (
                    <p className="text-right text-sm text-muted-foreground">Complete the required {participantLabel.toLowerCase()} fields for every {participantLabel.toLowerCase()} before continuing.</p>
                  )}
                </section>
              );
            })()}

            {currentStep === 2 && registration && registration.paymentCollectionMethod === "CASHFREE_MANAGED" && (
              <section className="checkout-step-panel overflow-hidden rounded-lg border bg-card">
                <div className="border-b bg-orange-50 px-5 py-5 sm:px-6">
                  <div className="flex items-start justify-between gap-4">
                    <div className="flex min-w-0 items-start gap-3">
                      <span className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-orange-100 text-orange-700"><Shield className="h-5 w-5" /></span>
                      <div className="min-w-0"><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">Secure checkout</p><h2 className="mt-1 text-2xl font-bold tracking-tight">Pay securely with Cashfree</h2><p className="mt-2 text-sm text-muted-foreground">{registration.registrations.length} {registration.registrations.length === 1 ? "entry" : "entries"} · <span className="font-semibold text-foreground">{formatPaise(registration.participantTotalPaise ?? registration.amountPaise)}</span></p></div>
                    </div>
                    <span className="hidden shrink-0 rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-700 sm:inline-flex sm:items-center sm:gap-1.5"><Shield className="h-3.5 w-3.5" /> Secure payment</span>
                  </div>
                </div>
                <div className="space-y-5 p-5 sm:p-6">
                  {registrationName && <div className="rounded-xl border border-orange-200 bg-orange-50 px-4 py-3 text-sm text-orange-950"><p className="text-xs font-semibold uppercase tracking-wide text-orange-700">Registration for</p><p className="mt-1 text-base font-bold">{registrationName}</p><p className="mt-1 text-xs text-orange-800">Check this name before you pay.</p></div>}
                  {isConnectingToCashfree && <div role="status" aria-live="polite" className="rounded-2xl border border-orange-200 bg-orange-50/70 p-5 text-orange-950"><p className="flex items-center gap-2 font-semibold"><RefreshCw className="h-5 w-5 animate-spin text-primary" /> Connecting to secure payment</p><p className="mt-2 text-sm leading-6 text-orange-900">We’re securely preparing Cashfree and will open it automatically. Keep this tab open.</p>{sessionRetryAfterSeconds > 0 && <p className="mt-2 text-sm font-medium text-orange-800">We’ll retry safely in about {sessionRetryAfterSeconds} seconds if needed.</p>}</div>}
                  {isConfirmingCashfree && <div role="status" aria-live="polite" className="rounded-2xl border border-sky-200 bg-sky-50 p-5 text-sky-950"><p className="flex items-center gap-2 font-semibold"><RefreshCw className="h-5 w-5 animate-spin text-sky-700" /> Confirming payment with Cashfree</p><p className="mt-2 text-sm leading-6 text-sky-900">We received you back from Cashfree. We’re verifying the payment and preparing your registration QR. Keep this page open and do not pay again.</p></div>}
                  {gatewayStatus === "successful" && !isConfirmingCashfree && <div role="status" className="rounded-2xl border border-emerald-200 bg-emerald-50 p-5 text-emerald-950"><p className="flex items-center gap-2 font-semibold"><CheckCircle2 className="h-5 w-5 text-emerald-600" /> Payment successful</p><p className="mt-1 text-sm leading-6 text-emerald-800">Payment is verified and your registration is confirmed.</p></div>}
                  {gatewayStatus === "paid_needs_review" && <div role="status" className="rounded-2xl border border-amber-200 bg-amber-50 p-5 text-amber-950"><p className="font-semibold">Payment received — verification required</p><p className="mt-1 text-sm leading-6 text-amber-800">Do not pay again. SportPass is reviewing the payment and will update this registration.</p></div>}
                  {gatewayStatus === "refund_pending" && <p role="status" className="rounded-2xl border border-amber-200 bg-amber-50 p-5 leading-6">This booking could not be confirmed. Your full refund request is queued for manual processing; we will email you when Cashfree confirms it.</p>}
                  {gatewayStatus === "refund_needs_review" && <p role="status" className="rounded-2xl border border-amber-200 bg-amber-50 p-5 leading-6">The refund has not completed. SportPass is reviewing the provider response. Contact support with your booking reference if needed.</p>}
                  {gatewayStatus === "refunded" && <p role="status" className="rounded-2xl border border-emerald-200 bg-emerald-50 p-5 leading-6">Cashfree has confirmed a full refund for this unconfirmed booking. Your bank may take additional time to show the credit.</p>}
                  {gatewayStatus === "pending" && <div role="status" className="rounded-2xl border border-amber-200 bg-amber-50 p-5 text-amber-950"><p className="font-semibold">Payment is processing</p><p className="mt-1 text-sm leading-6 text-amber-800">The bank has not provided a final result yet. Do not retry payment. Check the status again shortly.</p></div>}
                  {gatewayStatus === "failed" && <div role="alert" className="rounded-2xl border border-red-200 bg-red-50 p-5 text-red-950"><div className="flex items-start gap-3"><span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-red-100 text-red-700"><AlertCircle className="h-5 w-5" /></span><div><p className="text-lg font-bold">Payment wasn’t completed</p><p className="mt-1 text-sm leading-6 text-red-800">Cashfree confirmed that this attempt did not complete. Your registration is still saved, and no ticket is issued until payment is verified.</p></div></div><div className="mt-5 grid gap-3 border-t border-red-200/80 pt-4 text-sm sm:grid-cols-3"><div><p className="font-semibold text-red-950">1. Check your bank</p><p className="mt-1 text-red-800/80">If you see a debit, don’t pay again yet.</p></div><div><p className="font-semibold text-red-950">2. Check status</p><p className="mt-1 text-red-800/80">Confirm whether Cashfree received the payment.</p></div><div><p className="font-semibold text-red-950">3. Retry safely</p><p className="mt-1 text-red-800/80">Retry this saved payment session when ready.</p></div></div></div>}
                  {gatewayStatus === "session_failed" && <div role="alert" className="rounded-2xl border border-red-200 bg-red-50 p-5 text-red-950"><div className="flex items-start gap-3"><span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-red-100 text-red-700"><AlertCircle className="h-5 w-5" /></span><div><p className="text-lg font-bold">Secure checkout is not ready</p><p className="mt-1 text-sm leading-6 text-red-800">Your registration is saved, but Cashfree could not prepare the payment session. Do not register again. Retry this session from here; if it keeps failing, contact SportPass support with your registration reference.</p></div></div></div>}
                  {gatewayStatus === "user_dropped" && <div role="status" className="rounded-2xl border border-blue-200 bg-blue-50 p-5 text-blue-950"><p className="font-semibold">Payment was not completed</p><p className="mt-1 text-sm leading-6 text-blue-800">The Cashfree payment window was closed or authentication was not completed. Your registration is still reserved and you can try again.</p></div>}
                  {gatewayStatus === "expired" && <p role="status" className="rounded-2xl border p-5 leading-6">This payment session expired and the ticket hold was released. Return to the event page to start a new registration.</p>}
                  {gatewayStatus === "verification_pending" && !isConfirmingCashfree && <div role="status" className="rounded-2xl border border-amber-200 bg-amber-50 p-5 text-amber-950"><p className="font-semibold">Your registration is saved — do not register again</p><p className="mt-1 text-sm leading-6 text-amber-900">Cashfree has not returned a final result yet. Your place remains reserved while we verify this payment.</p><ul className="mt-3 list-disc space-y-1 pl-5 text-sm leading-6 text-amber-900"><li>If your bank shows a debit, do not pay again. Tap <strong>Check payment status</strong> after a few minutes.</li><li>If your bank shows no debit, wait for Cashfree to report a failed attempt, then retry from this page.</li></ul><p className="mt-3 text-sm leading-6 text-amber-900">If the status still does not update, contact SportPass support with this registration reference.</p></div>}
                  {!isConnectingToCashfree && !isConfirmingCashfree && (!gatewayStatus || ["awaiting", "not_attempted", "session_pending"].includes(gatewayStatus)) ? <p role="status" className="rounded-xl bg-muted/50 p-4 text-sm leading-6 text-muted-foreground">{sessionPollTimedOut ? "Payment setup is taking longer than expected. Your registration is saved and we are still recovering the payment handoff. Retry this payment session when available; do not register again." : sessionRetryAfterSeconds > 0 ? `A safe payment-session retry is queued. You can retry again in about ${sessionRetryAfterSeconds} seconds; do not register again.` : gatewayStatus === "session_pending" ? "Your secure payment session is being prepared. We will keep checking automatically for about 30 seconds, then recover it safely if needed." : "Your registration remains pending until Cashfree confirms payment. Keep this page open while you complete the payment."}</p> : null}
                  <div className="flex flex-col gap-3 border-t pt-5 sm:flex-row sm:flex-wrap sm:items-center">
                    {!isConnectingToCashfree && !isConfirmingCashfree && ["", "awaiting", "not_attempted", "session_pending", "session_failed", "failed", "user_dropped"].includes(gatewayStatus || "") && <Button className="sm:order-1" onClick={() => void payWithCashfree()} disabled={loading || (["session_pending", "session_failed"].includes(gatewayStatus || "") && sessionRetryAfterSeconds > 0)}>{loading ? "Checking…" : sessionPollTimedOut || gatewayStatus === "session_failed" ? "Retry payment session" : gatewayStatus === "session_pending" ? "Check payment session" : gatewayStatus === "failed" || gatewayStatus === "user_dropped" ? "Try payment again" : "Pay online"}<ArrowRight className="ml-2 h-4 w-4" /></Button>}
                    {!isConnectingToCashfree && ["awaiting", "pending", "session_pending", "session_failed", "failed", "user_dropped", "verification_pending", "paid_needs_review", "refund_pending", "refund_needs_review"].includes(gatewayStatus || "") && <Button className="sm:order-2" variant="outline" onClick={() => void refreshCashfreeStatus()} disabled={loading}><RefreshCw className={`mr-2 h-4 w-4 ${loading ? "animate-spin" : ""}`} /> Check payment status</Button>}
                    {gatewayStatus === "successful" && <Button onClick={() => void openVerifiedConfirmation()} disabled={loading}>View registration <ArrowRight className="ml-2 h-4 w-4" /></Button>}
                    {registration.confirmationToken && <Button className="sm:order-3" variant="ghost" onClick={async () => {
                      try {
                        const link = new URL(`/checkout/${eventId}`, window.location.origin);
                        link.searchParams.set("confirmation_token", registration.confirmationToken);
                        await navigator.clipboard.writeText(link.toString());
                        toast.success("Private booking link copied. Save it to return to this booking; do not share it publicly.");
                      } catch { toast.error("Could not copy the booking link. Please keep this page open."); }
                    }}><Copy className="mr-2 h-4 w-4" /> Save private booking link</Button>}
                  </div>
                  <p className="flex items-center gap-2 text-xs text-muted-foreground"><Shield className="h-3.5 w-3.5 text-primary" /> Never share your private booking link publicly.</p>
                </div>
              </section>
            )}
            {currentStep === 2 && registration && registration.paymentCollectionMethod !== "CASHFREE_MANAGED" && (
              <section className="checkout-step-panel checkout-payment-step space-y-5">
                {registrationName && <div className="checkout-payment-registration flex items-start gap-3 rounded-2xl border border-primary/20 bg-gradient-to-r from-primary/[0.08] via-white to-amber-50/60 px-4 py-4 text-sm text-foreground shadow-sm sm:px-5"><span className="mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-full bg-primary text-primary-foreground"><CheckCircle2 className="h-4 w-4" /></span><div><p className="text-xs font-semibold uppercase tracking-[0.14em] text-primary">Registration for</p><p className="mt-1 text-lg font-bold text-foreground">{registrationName}</p><p className="mt-0.5 text-xs text-muted-foreground">Check this name before you pay.</p></div></div>}
                <div className="checkout-payment-total flex flex-col gap-3 rounded-2xl border border-orange-200 bg-gradient-to-br from-orange-50 via-white to-white px-5 py-4 shadow-sm sm:flex-row sm:items-center sm:justify-between sm:px-6"><div><p className="text-xs font-semibold uppercase tracking-[0.14em] text-orange-700">Total to pay</p><p className="checkout-payment-total__description mt-1 text-sm text-muted-foreground">Pay this exact amount to the organizer.</p></div><p className="text-3xl font-extrabold tabular-nums text-primary">{formatPaise(chargedPaise)}</p></div>
                <details className="checkout-payment-breakdown rounded-xl border bg-card p-4">
                  <summary className="cursor-pointer text-sm font-semibold">View fee breakdown</summary>
                  <div className="mt-3 space-y-2 text-sm">
                    <p className="break-words text-xs text-muted-foreground">{registration.registrations.map((child) => child.registrationReference).join(" · ")}</p>
                    {registration.platformFeeBearer === "PARTICIPANT" && (registration.platformFeePaise ?? 0) > 0 && <>
                      <div className="flex justify-between gap-3"><span>Registration fee</span><span>{formatPaise(registration.baseAmountPaise ?? 0)}</span></div>
                      <div className="flex justify-between gap-3"><span>SportPass fee</span><span>{formatPaise(registration.platformFeePaise ?? 0)}</span></div>
                    </>}
                    <div className="flex justify-between gap-3 border-t pt-2 font-bold"><span>Total to pay</span><span>{formatPaise(chargedPaise)}</span></div>
                  </div>
                </details>
                {registration.paymentSettings && <div className="checkout-upi-card overflow-hidden rounded-2xl border border-orange-200 bg-gradient-to-br from-orange-50/80 via-white to-white shadow-sm">
                  <div className="border-b border-orange-100 px-5 py-4 sm:px-6"><div className="flex items-center gap-3"><span className="grid h-9 w-9 place-items-center rounded-full bg-orange-100 text-sm font-bold text-orange-700">1</span><div><p className="font-bold text-slate-950">Pay by UPI</p><p className="checkout-upi-card__description mt-0.5 text-sm text-muted-foreground">Copy the ID or scan the QR, then pay the exact amount.</p></div></div></div>
                  <div className="checkout-upi-content grid gap-5 p-4 sm:p-5 lg:grid-cols-[minmax(0,1fr)_240px] lg:items-start">
                    <div className="space-y-4">
                      <div className="rounded-xl border border-orange-200 bg-white p-4"><div className="flex flex-wrap items-start justify-between gap-3"><div className="min-w-0"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Payment ID</p><p className="mt-1 break-all font-mono text-base font-bold text-slate-950">SportPass {registration.registrations[0]?.registrationReference ?? registration.registrationReference}</p></div><Button type="button" variant="outline" size="sm" className="shrink-0" onClick={() => void copySportPassId()}><Copy className="mr-2 h-4 w-4" /> Copy ID</Button></div><p className="mt-3 text-xs leading-5 text-muted-foreground">This ID is included in the QR. If your UPI app leaves the message blank, paste it before paying.</p></div>
                      <div className="rounded-xl border border-slate-200 bg-white p-4"><p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Payment instructions</p><p className="mt-2 text-sm leading-6 text-slate-700">{registration.paymentSettings.instructions}</p><p className="mt-3 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-xs leading-5 text-sky-950">Payment goes directly to the organizer. Your registration is confirmed after the organizer verifies it.</p></div>
                    </div>
                    <div className="checkout-upi-qr flex flex-col items-center gap-3 rounded-xl border border-slate-200 bg-white p-4"><p className="self-stretch text-xs font-semibold uppercase tracking-wide text-muted-foreground">Scan to pay</p><img src={registration.paymentSettings.qrDataUrl} alt="SportPass UPI payment QR" className="h-44 w-44" /><p className="text-center text-sm text-slate-600">Scan to pay <span className="font-bold text-slate-950">{formatPaise(chargedPaise)}</span> with your SportPass ID.</p><Button type="button" variant="outline" size="sm" className="w-full gap-2 border-blue-300 bg-white text-blue-900 hover:bg-blue-50 dark:border-blue-800 dark:bg-transparent dark:text-blue-100" onClick={() => void downloadQrAsPng(registration.paymentSettings!.qrDataUrl, `sportpass-payment-qr-${registration.registrations[0]?.registrationReference ?? "order"}.png`).then(() => setQrDownloaded(true)).catch(() => toast.error("Could not download QR image"))}><Download className="h-4 w-4" /> Download QR</Button>{qrDownloaded && <p className="flex items-center gap-1 text-center text-xs font-medium text-green-700 dark:text-green-400"><CheckCircle2 className="h-4 w-4 shrink-0" /> QR saved</p>}</div>
                  </div>
                  <div className="checkout-upi-submit border-t border-orange-100 bg-white/70 p-4 sm:p-5"><Label className="text-sm font-semibold">2. Add payment reference <span className="font-normal text-muted-foreground">(optional, but helps verification)</span></Label><div className="mt-3 grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto]"><Input className="h-11 bg-white" value={utrReference} onChange={(e) => setUtrReference(e.target.value)} placeholder="Enter your UTR / transaction reference" /><Button onClick={submitUtr} disabled={loading} size="lg" className="h-11 sm:min-w-56">{loading ? "Saving…" : "Submit reference & continue"}<ArrowRight className="ml-2 h-4 w-4" /></Button></div><p className="mt-2 text-xs leading-5 text-muted-foreground">One reference will be submitted for the complete {participantLabel.toLowerCase()} group.</p></div>
                </div>}
                <p className="flex items-center justify-center gap-2 text-xs text-muted-foreground"><Shield className="h-3.5 w-3.5 text-primary" /> Do not enter card details on SportPass.</p>
              </section>
            )}
          </main>

          <aside className={`min-w-0 lg:col-span-1 ${currentStep === 0 ? "checkout-review-summary" : ""}`}>
            <div className="space-y-4 rounded-xl border bg-card p-4 lg:sticky lg:top-24 lg:max-h-[calc(100dvh-7rem)] lg:overflow-y-auto">
              <div>
                <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Order summary</p>
                <p className="mt-1 line-clamp-3 text-base font-bold leading-6">{event.title}</p>
                <div className="mt-3 flex items-end justify-between gap-3"><span className="text-sm text-muted-foreground">{entryCount} {entryCount === 1 ? "entry" : "entries"} · Total</span><span className="text-xl font-extrabold tabular-nums text-primary">{formatPaise(registration ? chargedPaise : participantTotalPreviewPaise)}</span></div>
              </div>
              <details className="border-t pt-3">
                <summary className="cursor-pointer text-sm font-medium">Ticket and pricing details</summary>
                <div className="mt-3 space-y-3">
                  {registration ? savedEntries.map((saved) => <div key={saved.registrationReference} className="flex items-start justify-between gap-3 text-sm"><span>{saved.ticket?.name ?? "Registration"}{saved.ticket?.category ? ` · ${saved.ticket.category}` : ""}</span><span className="shrink-0 font-semibold">{formatPaise(saved.amountPaise ?? 0)}</span></div>) : selectedTiers.map((tier) => {
                    const quantity = cart.find((line) => line.ticketId === tier.id)?.quantity ?? 0;
                    return <div key={tier.id} className="flex items-start justify-between gap-3 text-sm"><span>{tier.name} × {quantity}</span><span className="shrink-0 font-semibold">{formatPaise(tier.price * quantity * 100)}</span></div>;
                  })}
                  {selectedAddonLines.map((addon) => <div key={addon.key} className="flex justify-between text-sm text-muted-foreground"><span>{addon.label} × {addon.quantity}</span><span>{formatPaise(addon.amountPaise)}</span></div>)}
                  {participantBearsFee && sportPassFeePaise > 0 && <div className="flex justify-between text-sm text-muted-foreground"><span>SportPass Fee</span><span>{formatPaise(sportPassFeePaise)}</span></div>}
                </div>
              </details>
              {currentStep === 1 && usesParticipantWizard && <div className="hidden border-t pt-4 lg:block">{participantNavigator()}</div>}
              <p className="border-t pt-3 text-xs leading-5 text-muted-foreground">Each entry receives one event ticket and check-in QR.</p>
            </div>
          </aside>
        </div>
        <Drawer open={priceSheetOpen} onOpenChange={setPriceSheetOpen}>
          <DrawerContent className="checkout-price-sheet max-h-[82dvh]">
            <DrawerHeader className="border-b border-primary/10 px-5 pb-4 pt-5 text-left">
              <DrawerTitle className="text-xl font-extrabold">Why {formatPaise(participantTotalPreviewPaise)}?</DrawerTitle>
              <DrawerDescription>Here is the full price for this booking.</DrawerDescription>
            </DrawerHeader>
            <div className="overflow-y-auto px-5 py-4">
              <div className="space-y-3 rounded-2xl border border-primary/10 bg-primary/[0.03] p-4 text-sm">
                {selectedTiers.map((tier) => {
                  const quantity = cart.find((line) => line.ticketId === tier.id)?.quantity ?? 0;
                  const amountPaise = tier.price * quantity * 100;
                  return <div key={tier.id} className="flex items-start justify-between gap-4"><span>{tier.name} × {quantity}</span><span className="shrink-0 font-semibold tabular-nums">{offer?.waivePayment ? "Waived" : formatPaise(amountPaise)}</span></div>;
                })}
                {selectedAddonLines.map((addon) => <div key={addon.key} className="flex items-start justify-between gap-4 text-muted-foreground"><span>{addon.label} × {addon.quantity}</span><span className="shrink-0 tabular-nums">{offer?.waivePayment ? "Waived" : formatPaise(addon.amountPaise)}</span></div>)}
                {participantBearsFee && sportPassFeePaise > 0 && <div className="flex items-start justify-between gap-4 text-muted-foreground"><span>SportPass fee</span><span className="shrink-0 tabular-nums">{formatPaise(sportPassFeePaise)}</span></div>}
                <div className="flex items-center justify-between gap-4 border-t border-primary/10 pt-3 font-bold"><span>Total to pay</span><span className="text-lg tabular-nums text-primary">{formatPaise(participantTotalPreviewPaise)}</span></div>
              </div>
              <p className="mt-3 text-xs leading-5 text-muted-foreground">The SportPass fee covers the registration and event-management platform. The event fee and add-ons go to the organizer.</p>
            </div>
            <DrawerFooter className="border-t border-primary/10 px-5 pb-[max(1rem,env(safe-area-inset-bottom))] pt-3">
              <DrawerClose asChild><Button type="button" variant="outline" className="h-11 w-full">Close</Button></DrawerClose>
            </DrawerFooter>
          </DrawerContent>
        </Drawer>
        {currentStep === 0 && <div className="checkout-mobile-dock fixed inset-x-0 bottom-0 z-40 border-t border-primary/15 bg-card/95 px-4 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] shadow-[0_-8px_30px_rgba(0,0,0,0.1)] backdrop-blur sm:hidden"><div className="mx-auto flex max-w-7xl items-center gap-3"><button type="button" className="min-w-0 flex-1 text-left" onClick={() => setPriceSheetOpen(true)} aria-label={`View price breakdown for ${formatPaise(participantTotalPreviewPaise)}`}><p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Total to pay</p><p className="text-lg font-bold tabular-nums">{formatPaise(participantTotalPreviewPaise)}</p>{participantBearsFee && sportPassFeePaise > 0 && <p className="text-[10px] text-muted-foreground">Includes {formatPaise(sportPassFeePaise)} SportPass fee</p>}</button><Button onClick={() => { if (!isParticipant) setRegistrationMode("guest"); setCurrentStep(1); }} disabled={!isInitialized} size="lg" className="checkout-mobile-dock__button h-11 shrink-0 px-5">{isParticipant ? "Continue" : "Continue as guest"} <ArrowRight className="ml-1 h-4 w-4" /></Button></div></div>}
      </div>
    </Layout>
  );
};

export default Checkout;
