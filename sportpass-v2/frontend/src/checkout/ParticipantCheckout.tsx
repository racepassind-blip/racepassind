import { useEffect, useState, type FormEvent } from "react";
import {
  createRegistration,
  loadPublicEvent,
  loadRegistrationStatus,
  loadTicketAccess,
  type PublicEvent,
  type RegistrationStatus,
  type TicketAccess,
} from "../api/client";
import { openCashfreeCheckout } from "../payments/cashfree";

export function ParticipantCheckout({ eventId, authenticated, defaultEmail, onSignIn }: { eventId: string; authenticated: boolean; defaultEmail?: string | null; onSignIn: () => void }) {
  const [event, setEvent] = useState<PublicEvent | null>(null);
  const [registration, setRegistration] = useState<RegistrationStatus | null>(null);
  const [ticket, setTicket] = useState<TicketAccess | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [paymentBusy, setPaymentBusy] = useState(false);
  const [form, setForm] = useState({ fullName: "", email: defaultEmail ?? "", phone: "", dateOfBirth: "", consentVersion: "v1" });

  useEffect(() => {
    setForm((current) => ({ ...current, email: current.email || defaultEmail || "" }));
  }, [defaultEmail]);

  useEffect(() => {
    let cancelled = false;
    void loadPublicEvent(eventId).then((value) => { if (!cancelled) setEvent(value); }).catch((reason: Error) => { if (!cancelled) setError(reason.message); });
    return () => { cancelled = true; };
  }, [eventId]);

  useEffect(() => {
    if (!registration || registration.status === "confirmed" || registration.status === "cancelled") return;
    let cancelled = false;
    let timer: number | undefined;
    let attempts = 0;
    const poll = async () => {
      if (cancelled || attempts >= 24) return;
      attempts += 1;
      try {
        const value = await loadRegistrationStatus(registration.registrationId);
        if (cancelled) return;
        setRegistration(value);
        if (value.status !== "confirmed" && value.status !== "cancelled") timer = window.setTimeout(poll, 2500);
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "Unable to refresh payment status");
      }
    };
    timer = window.setTimeout(poll, 1000);
    return () => { cancelled = true; if (timer !== undefined) window.clearTimeout(timer); };
  }, [registration?.registrationId, registration?.status]);

  useEffect(() => {
    if (!registration || registration.status !== "confirmed") {
      setTicket(null);
      return;
    }
    let cancelled = false;
    let timer: number | undefined;
    let attempts = 0;
    const poll = async () => {
      if (cancelled || attempts >= 12) return;
      attempts += 1;
      try {
        const value = await loadTicketAccess(registration.registrationId);
        if (!cancelled) setTicket(value);
      } catch {
        if (!cancelled) timer = window.setTimeout(poll, 1500);
      }
    };
    void poll();
    return () => { cancelled = true; if (timer !== undefined) window.clearTimeout(timer); };
  }, [registration?.registrationId, registration?.status]);

  const update = (field: keyof typeof form, value: string) => setForm((current) => ({ ...current, [field]: value }));
  const submit = async (formEvent: FormEvent) => {
    formEvent.preventDefault();
    if (!authenticated) { onSignIn(); return; }
    setBusy(true);
    setError("");
    try {
      const result = await createRegistration(eventId, event?.ticket.ticketId ?? "", {
        fullName: form.fullName.trim(),
        email: form.email.trim().toLowerCase(),
        phone: form.phone.trim(),
        dateOfBirth: form.dateOfBirth || undefined,
        consentVersion: form.consentVersion,
      });
      setRegistration(await loadRegistrationStatus(result.registrationId));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to create registration");
    } finally {
      setBusy(false);
    }
  };

  const pay = async () => {
    if (!registration?.checkoutToken) return;
    setPaymentBusy(true);
    setError("");
    try {
      await openCashfreeCheckout(registration.checkoutToken, registration.paymentProviderEnvironment);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to open payment checkout");
    } finally {
      setPaymentBusy(false);
    }
  };

  if (!event) return <div className="auth-card"><p className="eyebrow">EVENT</p><h1>{error || "Loading event…"}</h1></div>;
  if (registration) return <CheckoutState event={event} registration={registration} ticket={ticket} onPay={() => void pay()} paymentBusy={paymentBusy} error={error} />;

  return <div className="auth-card checkout-card"><p className="eyebrow">{event.sport.toUpperCase()} EVENT</p><h1>{event.name}</h1><p className="muted">{formatDate(event.startsAtEpoch)} · {event.ticket.name}</p><div className="price-box"><span>Entry</span><strong>₹{event.ticket.pricePaise / 100}</strong><span>SportPass fee</span><strong>₹{event.pricing.sportpassFeePaise / 100}</strong><span>You pay</span><strong>₹{event.pricing.participantPayablePaise / 100}</strong></div>{!event.registrationOpen && <p className="error">Registration is currently closed.</p>}<form onSubmit={submit}><Field label="Full name" value={form.fullName} onChange={(value) => update("fullName", value)} /><Field label="Email" type="email" value={form.email} onChange={(value) => update("email", value)} /><Field label="Phone (10 digits)" type="tel" value={form.phone} onChange={(value) => update("phone", value)} /><Field label="Date of birth (optional)" type="date" required={false} value={form.dateOfBirth} onChange={(value) => update("dateOfBirth", value)} /><label className="consent"><input required type="checkbox" /> I agree to the event terms and consent to registration data processing.</label><button type="submit" disabled={busy || !event.registrationOpen}>{authenticated ? (busy ? "Reserving…" : "Register now") : "Sign in to register"}</button></form>{error && <p className="error">{error}</p>}<button className="link" onClick={onSignIn}>{authenticated ? "Use another account" : "Already have an account? Sign in"}</button></div>;
}

function CheckoutState({ event, registration, ticket, onPay, paymentBusy, error }: { event: PublicEvent; registration: RegistrationStatus; ticket: TicketAccess | null; onPay: () => void; paymentBusy: boolean; error: string }) {
  const confirmed = registration.status === "confirmed";
  return <div className="auth-card checkout-card"><p className="eyebrow">REGISTRATION {confirmed ? "CONFIRMED" : "IN PROGRESS"}</p><h1>{confirmed ? "You’re in." : registration.paymentStatus === "pending" ? "Payment pending" : "Registration received"}</h1><p className="muted">{event.name} · Order {registration.orderId}</p><div className="status-box"><span>Registration</span><strong>{registration.status}</strong><span>Payment</span><strong>{registration.paymentStatus}</strong><span>Amount</span><strong>₹{registration.participantPayablePaise / 100}</strong></div>{!confirmed && registration.paymentStatus === "pending" && <><p className="muted">Complete payment in the secure Cashfree checkout. This page will refresh the authoritative order status.</p>{registration.checkoutToken ? <button onClick={onPay} disabled={paymentBusy}>{paymentBusy ? "Opening payment…" : "Pay now"}</button> : <p className="muted">Preparing the payment session…</p>}</>}{confirmed && <><p className="success">Your registration is confirmed.</p>{ticket ? <button onClick={() => window.open(ticket.downloadUrl, "_blank", "noopener,noreferrer")}>Download ticket</button> : <p className="muted">Preparing your secure PDF ticket…</p>}</>}{error && <p className="error">{error}</p>}</div>;
}

function Field({ label, type = "text", required = true, value, onChange }: { label: string; type?: string; required?: boolean; value: string; onChange: (value: string) => void }) {
  return <label>{label}<input required={required} type={type} value={value} onChange={(event) => onChange(event.target.value)} /></label>;
}

function formatDate(epoch: number): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(epoch * 1000));
}
