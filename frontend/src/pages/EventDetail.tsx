import { MAX_TICKETS_PER_TRANSACTION } from "@/lib/registration-limits";
import { useMemo, useState } from "react";
import { useParams, useNavigate, Link } from "react-router-dom";
import { Layout } from "@/components/Layout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { getSportConfig } from "@/data/sportConfig";
import { computeSportPassFeePaise, formatPaise } from "@/lib/platform-fee";
import { useEvent, usePublicEventAnnouncements, usePublicEventResults } from "@/hooks/useEvents";
import { usePublicNumberList } from "@/hooks/useAllocations";
import { usePublicRaceResults } from "@/hooks/useRaceTimeResults";
import { apiRequest } from "@/lib/api";
import { createWhatsAppUrl, WHATSAPP_MESSAGES } from "@/lib/whatsapp";
import { formatBirthDateRange } from "@/lib/age-categories";
import { getDirectionsUrl } from "@/lib/location";
import { EventNavigation } from "@/components/EventNavigation";
import { AgeCategoryHelper } from "@/components/AgeCategoryHelper";
import { EventLoading } from "@/components/EventLoading";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { groupRegistrationTiers, REGISTRATION_CATEGORY_COLLAPSE_THRESHOLD } from "@/lib/registrationCategories";
import {
  Calendar,
  MapPin,
  ArrowLeft,
  ArrowRight,
  Trophy,
  Clock,
  User,
  Tag,
  Minus,
  Plus,
  ShieldCheck,
  Info,
  FileText,
  Check,
  Bell,
} from "lucide-react";

function WhatsAppIcon({ className }: { className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      fill="currentColor"
      className={className}
      aria-hidden="true"
    >
      <path d="M16 0C7.163 0 0 7.163 0 16c0 2.833.738 5.494 2.031 7.8L0 32l8.418-2.007A15.934 15.934 0 0016 32c8.837 0 16-7.163 16-16S24.837 0 16 0zm0 29.333a13.267 13.267 0 01-6.771-1.853l-.485-.29-5.013 1.196 1.25-4.883-.317-.5A13.24 13.24 0 012.667 16C2.667 8.636 8.636 2.667 16 2.667S29.333 8.636 29.333 16 23.364 29.333 16 29.333zm7.27-9.927c-.398-.2-2.358-1.163-2.723-1.296-.364-.133-.63-.2-.896.2-.265.4-1.03 1.296-1.262 1.562-.232.267-.465.3-.863.1-.398-.2-1.682-.62-3.203-1.978-1.184-1.057-1.983-2.362-2.216-2.762-.232-.4-.025-.616.175-.815.18-.178.398-.465.597-.697.2-.233.265-.4.398-.666.133-.267.066-.5-.033-.7-.1-.2-.896-2.162-1.228-2.96-.323-.778-.651-.672-.896-.684-.232-.012-.498-.015-.764-.015s-.697.1-.996.483C9.07 11.17 8 12.333 8 14.128s1.163 3.594 1.329 3.843c.165.25 2.29 3.497 5.546 4.904 3.256 1.408 3.256.938 3.843.879.587-.058 1.892-.773 2.158-1.52.265-.747.265-1.387.185-1.52-.08-.133-.315-.2-.713-.4z" />
    </svg>
  );
}

function parseEventDate(value: string): Date {
  return new Date(`${value}T00:00:00`);
}

function eventDayNumber(start: string, current: string): number {
  const toUtcDay = (value: string) => {
    const [year, month, day] = value.split("-").map(Number);
    return Date.UTC(year, month - 1, day);
  };
  return Math.floor((toUtcDay(current) - toUtcDay(start)) / 86_400_000) + 1;
}

function formatEventDateRange(start: string, end?: string | null, includeWeekday = false): string {
  const options: Intl.DateTimeFormatOptions = {
    ...(includeWeekday ? { weekday: "long" as const } : {}),
    month: "long",
    day: "numeric",
    year: "numeric",
  };
  const startLabel = parseEventDate(start).toLocaleDateString("en-IN", options);
  if (!end || end === start) return startLabel;
  return `${startLabel} – ${parseEventDate(end).toLocaleDateString("en-IN", options)}`;
}

function hasEventEnded(date: string, endDate?: string | null): boolean {
  const end = endDate || date;
  const todayInIndia = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());
  return todayInIndia > end;
}

const EventDetail = () => {
  const { id } = useParams();
  const navigate = useNavigate();
  const { data: event, isLoading, isError } = useEvent(id);
  const [quantities, setQuantities] = useState<Record<string, number>>({});
  const [selectedCategoryKey, setSelectedCategoryKey] = useState("");
  const [waitlistName, setWaitlistName] = useState("");
  const [waitlistEmail, setWaitlistEmail] = useState("");
  const [waitlistTicket, setWaitlistTicket] = useState("");
  const [waitlistMessage, setWaitlistMessage] = useState("");
  const [waitlistError, setWaitlistError] = useState(false);
  const [waitlistResult, setWaitlistResult] = useState<{ position: number; status: string } | null>(null);
  const [joiningWaitlist, setJoiningWaitlist] = useState(false);
  const eventSportConfig = getSportConfig(event?.category);
  const publicNumbers = usePublicNumberList(id ?? "", Boolean(event) && eventSportConfig.numberEnabled && Boolean(event?.operationalFeatures?.bibNumbersEnabled));
  const publicMatchResults = usePublicEventResults(id, Boolean(event) && eventSportConfig.result_type === "match_score" && Boolean(event?.operationalFeatures?.resultsEnabled));
  const publicRaceResults = usePublicRaceResults(id, Boolean(event) && eventSportConfig.result_type === "race_time" && Boolean(event?.operationalFeatures?.resultsEnabled));
  const publicAnnouncements = usePublicEventAnnouncements(id, Boolean(event));
  const registrationCategories = useMemo(() => groupRegistrationTiers(event?.tiers ?? []), [event?.tiers]);

  if (isLoading) {
    return (
      <Layout>
        <EventLoading />
      </Layout>
    );
  }

  if (isError || !event) {
    return (
      <Layout>
        <div className="mx-auto max-w-7xl px-4 py-20 text-center">
          <p className="text-muted-foreground">Event not found.</p>
        </div>
      </Layout>
    );
  }

  const registrationClosed = event.registrationStatus === "closed";
  const eventEnded = Boolean(event.eventEnded) || hasEventEnded(event.date, event.endDate);
  const registrationUnavailable = eventEnded || registrationClosed;
  const compactRegistrationPicker = registrationCategories.length > REGISTRATION_CATEGORY_COLLAPSE_THRESHOLD;
  const activeCategoryKey = registrationCategories.some((category) => category.key === selectedCategoryKey)
    ? selectedCategoryKey
    : registrationCategories[0]?.key ?? "";
  const activeRegistrationCategory = registrationCategories.find((category) => category.key === activeCategoryKey);
  const visibleRegistrationTiers = compactRegistrationPicker
    ? activeRegistrationCategory?.tiers ?? []
    : event.tiers;
  const allTiersSoldOut = event.tiers.length > 0 && event.tiers.every((tier) => tier.available <= 0);
  const waitlistAvailable = event.waitlistEnabled && event.waitlistOpen && !registrationUnavailable;
  // Team categories: only one team entry can be registered at a time.
  const tierMaxQty = (tier?: { entryType?: string; available: number }) =>
    tier?.entryType === "team" ? Math.min(tier.available, 1) : Math.min(tier?.available ?? 0, 10);
  const updateQty = (tierId: string, delta: number) => {
    if (registrationUnavailable) return;
    setQuantities((prev) => {
      const tier = event.tiers.find((t) => t.id === tierId);
      const current = prev[tierId] || 0;
      const otherTickets = Object.values(prev).reduce((sum, quantity) => sum + quantity, 0) - current;
      const next = Math.max(0, Math.min(current + delta, tierMaxQty(tier), MAX_TICKETS_PER_TRANSACTION - otherTickets));
      return { ...prev, [tierId]: next };
    });
  };

  const totalPrice = event.tiers.reduce(
    (sum, tier) => sum + (quantities[tier.id] || 0) * tier.price,
    0
  );
  const totalTickets = Object.values(quantities).reduce((a, b) => a + b, 0);
  const joinWaitlist = async () => {
    if (joiningWaitlist || !waitlistName.trim() || !waitlistEmail.trim()) return;
    setJoiningWaitlist(true);
    setWaitlistMessage("");
    setWaitlistError(false);
    try {
      const result = await apiRequest<{ position: number; status: string }>("/waitlist", {
        method: "POST",
        body: JSON.stringify({ event_id: event.id, ticket_id: waitlistTicket || event.tiers[0]?.id, name: waitlistName.trim(), email: waitlistEmail.trim() }),
      });
      setWaitlistResult(result);
      setWaitlistName("");
      setWaitlistEmail("");
      setWaitlistTicket("");
    } catch (error) {
      setWaitlistError(true);
      setWaitlistMessage(error instanceof Error ? error.message : "Unable to join the waiting list.");
    } finally {
      setJoiningWaitlist(false);
    }
  };

  // SportPass fee preview. When the participant bears the fee, it is added per
  // paid registration (one ticket unit = one registration). Free entries (₹0) never accrue a fee.
  const feeConfig = {
    percentageBasisPoints: event.sportPassFeePercentageBasisPoints ?? 400,
    minimumFeePaise: event.sportPassFeeMinimumPaise ?? 2000,
    maximumFeePaise: event.sportPassFeeMaximumPaise ?? 6000,
  };
  const participantBearsFee = event.platformFeeBearer === "PARTICIPANT";
  const sportPassFeePaise = event.tiers.reduce((sum, tier) => {
    const qty = quantities[tier.id] || 0;
    if (qty === 0) return sum;
    return sum + qty * computeSportPassFeePaise(tier.price * 100, feeConfig);
  }, 0);
  const baseTotalPaise = totalPrice * 100;
  const participantTotalPaise = baseTotalPaise + (participantBearsFee ? sportPassFeePaise : 0);

  const locationParts = [
    event.locationDetails?.name ?? event.location,
    event.locationDetails?.address,
    event.locationDetails?.city,
    event.locationDetails?.state,
    event.locationDetails?.country,
  ].filter((part, index, parts): part is string => Boolean(part) && parts.indexOf(part) === index);
  const fullLocation = locationParts.join(", ") || event.location;
  const directionsUrl = getDirectionsUrl(event.locationDetails, fullLocation);
  const scheduleDays = [...new Set((event.schedule ?? []).map((item) => item.date || event.date))].sort();

  const details = [
    { icon: Calendar, label: event.endDate ? "Dates" : "Date", value: formatEventDateRange(event.date, event.endDate, true) },
    { icon: MapPin, label: "Location", value: fullLocation },
    { icon: User, label: "Organizer", value: event.organizer },
    { icon: Tag, label: "Category", value: event.category },
    { icon: Trophy, label: "Distance", value: event.distance },
    // Participants Limit hidden for now — it reflects a per-event default that
    // can be misleading on the public page.
    // { icon: Users, label: "Participants Limit", value: `${event.maxParticipants.toLocaleString()} max` },
  ];

  // Check if bib numbers are enabled for this sport
  const hasNumberAllocation = eventSportConfig.numberEnabled && Boolean(event.operationalFeatures?.bibNumbersEnabled);
  const numberLabel = eventSportConfig.numberLabel || "Bib Number";
  const sportMessage = eventSportConfig.message;
  const hasPublishedNumbers = hasNumberAllocation && (publicNumbers.data?.entries.length ?? 0) > 0;
  const hasPublishedResults = Boolean(event.operationalFeatures?.resultsEnabled) && (eventSportConfig.result_type === "race_time"
    ? publicRaceResults.data?.resultSetStatus === "published"
    : eventSportConfig.result_type === "match_score" && Boolean(publicMatchResults.data?.matches.some((match) => match.status === "completed")));

  const continueToRegistration = () => {
    if (registrationUnavailable || totalTickets === 0 || totalTickets > MAX_TICKETS_PER_TRANSACTION) return;
    const cart = Object.entries(quantities).filter(([, quantity]) => quantity > 0).map(([ticketId, quantity]) => ({ ticketId, quantity }));
    sessionStorage.setItem(`sportpass_cart_${event.id}`, JSON.stringify(cart));
    navigate(`/checkout/${event.id}`);
  };

  return (
    <Layout raisedSupportButton={!registrationUnavailable}>
      <section className="event-detail-hero relative overflow-hidden sm:min-h-[390px] md:h-[460px] md:min-h-0">
        <img
          src={event.image}
          alt={event.title}
          className="event-detail-hero__image absolute inset-0 h-full w-full object-cover"
        />
        <div className="absolute inset-0 bg-gradient-to-t from-black/95 via-black/55 to-black/30" />
        <div className="event-detail-hero__content relative mx-auto flex h-full max-w-7xl flex-col justify-between gap-4 px-3 pb-5 pt-3 sm:gap-8 sm:px-6 sm:pb-12 sm:pt-6 lg:px-8">
          <Link to="/events" className="flex w-fit items-center gap-2 rounded-full border border-white/30 bg-black/30 px-3 py-2 text-sm font-medium text-white backdrop-blur-sm transition-colors hover:bg-black/45">
            <ArrowLeft className="h-4 w-4" /> Back to events
          </Link>
          <div className="max-w-4xl">
            <div className="mb-3 flex flex-wrap items-center gap-2 sm:mb-4">
              <Badge className="border-0 bg-white text-foreground hover:bg-white capitalize">{event.category}</Badge>
              <span className={`rounded-full px-3 py-1 text-xs font-bold ${registrationUnavailable ? "bg-amber-100 text-amber-950" : "bg-emerald-100 text-emerald-950"}`}>
                {eventEnded ? "Event ended" : registrationClosed ? "Registration closed" : waitlistAvailable && allTiersSoldOut ? "Waitlist open" : allTiersSoldOut ? "Sold out" : "Registration open"}
              </span>
            </div>
            <h1 className="max-w-3xl break-words text-2xl font-extrabold leading-tight tracking-tight text-white drop-shadow-sm sm:text-4xl md:text-5xl">{event.title}</h1>
            <div className="mt-4 flex flex-wrap gap-x-5 gap-y-2 text-sm font-medium text-white/90 sm:text-base">
              <span className="flex items-center gap-2"><Calendar className="h-4 w-4" />{formatEventDateRange(event.date, event.endDate)}</span>
              {directionsUrl ? <a href={directionsUrl} target="_blank" rel="noopener noreferrer" className="flex items-center gap-2 underline-offset-4 hover:underline"><MapPin className="h-4 w-4" />{event.location}</a> : <span className="flex items-center gap-2"><MapPin className="h-4 w-4" />{event.location}</span>}
            </div>
          </div>
        </div>
      </section>

      <div className="event-detail-body relative mx-auto -mt-5 max-w-7xl px-3 pb-32 sm:-mt-6 sm:px-6 lg:px-8 lg:pb-14">
        <div className="event-detail-meta mb-4 hidden grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border shadow-sm sm:mb-8 sm:grid sm:rounded-xl lg:grid-cols-4">
          {details.slice(0, 4).map((item) => (
            <div key={item.label} className="flex items-start gap-2 bg-card p-3 sm:gap-3 sm:p-5">
              <span className="hidden h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary sm:flex"><item.icon className="h-4 w-4" /></span>
              <div className="min-w-0"><p className="text-xs font-medium text-muted-foreground">{item.label}</p><p className="mt-1 break-words text-sm font-semibold capitalize leading-5">{item.value}</p></div>
            </div>
          ))}
        </div>

        <div className="event-detail-content grid grid-cols-1 gap-8 lg:grid-cols-[minmax(0,1fr)_380px] lg:items-start">
          <EventNavigation className="event-detail-hub order-1 lg:order-first lg:col-span-2" eventId={event.id} operationalFeatures={event.operationalFeatures} />
          <div className="event-detail-copy order-2 min-w-0 space-y-6 sm:space-y-8 lg:order-none">
            <section id="about" className="event-detail-section overflow-hidden rounded-xl border bg-card">
              <div className="p-5 sm:p-6">
                <div><p className="text-xs font-bold uppercase tracking-[0.14em] text-primary">Event overview</p><h2 className="mt-1 text-2xl font-bold">About the event</h2></div>
                <p className="mt-5 whitespace-pre-line leading-7 text-muted-foreground">{event.description}</p>
                <div className="mt-6 grid gap-3 sm:grid-cols-2">
                  <div className="flex items-start gap-3 rounded-xl bg-muted/45 p-4"><MapPin className="mt-0.5 h-5 w-5 shrink-0 text-primary" /><div className="min-w-0"><p className="text-xs font-medium text-muted-foreground">Venue</p><p className="mt-1 text-sm font-semibold leading-5">{fullLocation}</p>{directionsUrl && <a href={directionsUrl} target="_blank" rel="noopener noreferrer" className="mt-3 inline-flex items-center gap-1.5 text-sm font-bold text-primary underline-offset-4 hover:underline"><MapPin className="h-4 w-4" />Get directions<ArrowRight className="h-3.5 w-3.5" /></a>}</div></div>
                  {event.distance && <div className="flex items-start gap-3 rounded-xl bg-muted/45 p-4"><Trophy className="mt-0.5 h-5 w-5 shrink-0 text-primary" /><div><p className="text-xs font-medium text-muted-foreground">Categories / distance</p><p className="mt-1 text-sm font-semibold leading-5">{event.distance}</p></div></div>}
                </div>
              </div>
              {sportMessage && <div className="flex items-start gap-3 border-t bg-primary/[0.035] px-5 py-4 sm:px-6"><Info className="mt-0.5 h-5 w-5 shrink-0 text-primary" /><p className="text-sm leading-6 text-muted-foreground">{sportMessage}</p></div>}
            </section>

            {/* Schedule */}
            <section className="event-detail-section">
              <h2 className="mb-4 flex items-center gap-2 text-xl font-bold">
                <Clock className="h-5 w-5 text-primary" /> Event Schedule
              </h2>
              <div className="rounded-lg border bg-card p-4 sm:p-5">
                {event.schedule?.length ? <div className="space-y-6">{scheduleDays.map((date) => {
                  const items = event.schedule!.filter((item) => (item.date || event.date) === date).sort((left, right) => left.time.localeCompare(right.time));
                  return <div key={date}>
                    <div className="mb-2 flex items-center gap-3"><div className="rounded-lg bg-primary/10 px-3 py-2 text-center"><p className="text-[10px] font-bold uppercase tracking-wider text-primary">Day {eventDayNumber(event.date, date)}</p><p className="text-sm font-bold">{parseEventDate(date).toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })}</p></div><div className="h-px flex-1 bg-border" /></div>
                    <div className="space-y-0">{items.map((item, itemIndex) => <div key={`${date}-${item.time}-${itemIndex}`} className="group flex items-start gap-4 py-3"><div className="flex flex-col items-center"><div className="h-3 w-3 rounded-full border-2 border-primary bg-card group-first:bg-primary" />{itemIndex < items.length - 1 && <div className="min-h-[20px] h-full w-px bg-border" />}</div><div className="-mt-1 flex items-center gap-3"><span className="w-14 font-mono text-sm font-semibold text-primary">{item.time}</span><span className="text-sm text-muted-foreground">{item.label}</span></div></div>)}</div>
                  </div>;
                })}</div> : <p className="text-sm text-muted-foreground">The event schedule will be announced by the organizer.</p>}
              </div>
            </section>

            {/* Rules */}
            <section className="event-detail-section">
              <h2 className="text-xl font-bold mb-4 flex items-center gap-2">
                <ShieldCheck className="h-5 w-5 text-primary" /> Rules & Regulations
              </h2>
              <div className="rounded-lg border bg-card p-4 sm:p-5">
                {event.rules?.length ? <ul className="space-y-3">
                  {event.rules.map((rule, i) => (
                    <li key={i} className="flex items-start gap-3 text-sm text-muted-foreground">
                      <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary/10 text-xs font-bold text-primary">
                        {i + 1}
                      </span>
                      <span>{rule}</span>
                    </li>
                  ))}
                </ul> : <p className="text-sm text-muted-foreground">No rules have been published by the organizer yet.</p>}
              </div>
            </section>

            {/* Refund Policy — only shown when refund_policy_enabled */}
            {event.refundPolicyEnabled && (
              <section className="event-detail-section">
                <h2 className="text-xl font-bold mb-4 flex items-center gap-2">
                  <ShieldCheck className="h-5 w-5 text-primary" /> Refund Policy
                </h2>
                <div className="rounded-lg border bg-card p-4 space-y-3 text-sm text-muted-foreground sm:p-5">
                  {event.refundPolicyType === "full_refund" && event.refundCutoffAt && (
                    <p>Refunds are available until <span className="font-semibold text-foreground">{new Date(event.refundCutoffAt).toLocaleDateString("en-IN", { day: "numeric", month: "long", year: "numeric" })}</span>.</p>
                  )}
                  {event.refundPolicyType === "partial_refund" && (
                    <p>A partial refund of <span className="font-semibold text-foreground">{event.refundPercentage ?? 100}%</span> of the registration fee is available{event.refundCutoffAt ? ` until ${new Date(event.refundCutoffAt).toLocaleDateString("en-IN", { day: "numeric", month: "long", year: "numeric" })}` : ""}.</p>
                  )}
                  {event.refundPolicyType === "organizer_approval" && (
                    <p>Refund requests are subject to organizer approval. Submit your request and the organizer will review it.</p>
                  )}
                  {event.refundPolicyType === "no_refund" && (
                    <p className="text-amber-700 font-medium">No refunds are available after registration.</p>
                  )}
                  {event.refundPolicyType !== "no_refund" && (
                    <p><span className="font-semibold text-foreground">SportPass convenience fee</span> is {event.platformFeeRefundable ? "refundable" : "non-refundable"}.</p>
                  )}
                  {event.refundPolicyText && (
                    <p className="border-t pt-3 whitespace-pre-line">{event.refundPolicyText}</p>
                  )}
                </div>
              </section>
            )}

            <section className="event-detail-section rounded-lg border bg-card p-4 sm:p-6">
              <div className="flex items-start gap-3"><Info className="mt-0.5 h-5 w-5 shrink-0 text-primary" /><div className="min-w-0 flex-1"><h2 className="text-lg font-bold">Organizer Information</h2><dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2"><div><dt className="text-muted-foreground">Organized by</dt><dd className="mt-1 font-semibold">{event.organizerInfo?.name ?? event.organizer}</dd></div><div><dt className="text-muted-foreground">Payment recipient</dt><dd className="mt-1 font-semibold">{event.paymentSettings?.payeeName || event.organizerInfo?.name || event.organizer}</dd></div><div><dt className="text-muted-foreground">Refund responsibility</dt><dd className="mt-1 font-semibold">Organizer</dd></div><div><dt className="text-muted-foreground">Refund policy</dt><dd className="mt-1 font-semibold text-primary">{event.refundPolicyEnabled ? "View policy above" : "No policy published"}</dd></div></dl><button type="button" className="mt-4 text-sm font-semibold text-primary hover:underline" onClick={() => window.alert("Please contact SportPass support to report this event.")}>Report this event</button></div></div>
            </section>

            {/* WhatsApp Support CTA */}
            <section className="event-detail-section">
              <div className="rounded-lg border border-[#25D366]/20 bg-[#25D366]/5 p-4 sm:p-5">
                <div className="flex items-start gap-3">
                  <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[#25D366] text-white">
                    <WhatsAppIcon className="h-5 w-5" />
                  </div>
                  <div className="flex-1">
                    <h3 className="font-bold text-sm">Need help? Chat with SportPass</h3>
                    <p className="mt-1 text-sm text-muted-foreground mb-3">
                      Have questions about {event.title}? We're here to help via WhatsApp.
                    </p>
                    <a
                      href={createWhatsAppUrl(WHATSAPP_MESSAGES.eventSupport(event.title))}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center justify-center gap-2 rounded-lg bg-[#25D366] px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-[#20bd5a] focus:outline-none focus:ring-2 focus:ring-[#25D366] focus:ring-offset-2"
                    >
                      <WhatsAppIcon className="h-4 w-4" />
                      Chat on WhatsApp
                    </a>
                  </div>
                </div>
              </div>
            </section>
          </div>

          <aside id="registration" className="event-detail-registration order-first min-w-0 scroll-mt-24 lg:order-none lg:sticky lg:top-24">
            <div className="event-detail-registration-panel overflow-hidden rounded-xl border border-primary/15 bg-card shadow-lg shadow-primary/5">
              <div className="event-detail-registration-header border-b bg-primary/[0.025] p-5">
                <div className="flex items-start justify-between gap-3"><div><p className="text-xs font-bold uppercase tracking-[0.14em] text-primary">Registration</p><h2 className="mt-1 text-xl font-bold">Choose your entry</h2></div><span className="rounded-full bg-muted px-3 py-1 text-xs font-semibold text-muted-foreground">{event.participants.toLocaleString()} registered</span></div>
                <p className="mt-2 hidden text-sm text-muted-foreground sm:block">{compactRegistrationPicker ? "Choose a category, then add an entry to continue." : "Choose an entry below, then tap Add entry to continue."}</p>
                <div className="mt-4 flex items-center gap-3 border-t pt-4">
                  {event.organizerInfo?.logoUrl ? <img src={event.organizerInfo.logoUrl} alt={`${event.organizerInfo.name} logo`} className="h-10 w-10 rounded-lg border bg-white object-contain p-1" /> : <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border bg-primary/10 text-sm font-black text-primary">{(event.organizerInfo?.name ?? event.organizer ?? "Organizer").slice(0, 1).toUpperCase()}</span>}
                  <div className="min-w-0"><p className="text-[10px] font-bold uppercase tracking-[0.14em] text-muted-foreground">Organized by</p><p className="truncate text-sm font-semibold">{event.organizerInfo?.name ?? event.organizer}</p></div>
                </div>
              </div>

              {eventEnded && <div className="border-b border-amber-200 bg-amber-50 px-5 py-4 text-sm text-amber-950"><p className="font-semibold">Event ended</p><p className="mt-1 leading-5">This event has finished, so new registrations are no longer accepted.</p></div>}
              {registrationClosed && !eventEnded && <div className="border-b border-amber-200 bg-amber-50 px-5 py-4 text-sm text-amber-950"><p className="font-semibold">Registration is closed</p><p className="mt-1 leading-5">The organizer is no longer accepting new registrations.</p></div>}
              {event.approvalRequired && !registrationUnavailable && <div className="border-b border-blue-200 bg-blue-50 px-5 py-4 text-sm text-blue-950"><p className="font-semibold">Approval required</p><p className="mt-1 leading-5">Submit your details for review. This is a free event, so no payment is taken. If approved, your ticket and QR code will be emailed to you.</p></div>}
              {allTiersSoldOut && !registrationUnavailable && <div className="border-b border-amber-200 bg-amber-50/80 px-5 py-3.5 text-sm text-amber-950"><div className="flex items-start gap-3"><span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-white text-amber-700 shadow-sm"><Bell className="h-4 w-4" /></span><div><p className="font-semibold">Registration is full</p><p className="mt-0.5 leading-5 text-amber-950/75">{waitlistAvailable ? "Join the waitlist below and we’ll let you know if a place opens." : "No entries are currently available."}</p></div></div></div>}

              <div className="space-y-4 p-4 sm:p-5">
                <AgeCategoryHelper eventDate={event.date} categories={event.tiers.map((tier) => ({ name: tier.categoryName ?? tier.name, categoryId: tier.categoryId, ageMin: tier.ageMin, ageMax: tier.ageMax }))} />
                {compactRegistrationPicker && <div className="rounded-xl border border-primary/15 bg-primary/[0.025] p-3.5">
                  <label htmlFor="registration-category" className="mb-1.5 block text-xs font-bold uppercase tracking-[0.12em] text-muted-foreground">Choose category</label>
                  <Select value={activeCategoryKey} onValueChange={setSelectedCategoryKey}>
                    <SelectTrigger id="registration-category" aria-label="Choose registration category"><SelectValue placeholder="Select a category" /></SelectTrigger>
                    <SelectContent>{registrationCategories.map((category) => {
                      const selectedCount = category.tiers.reduce((sum, tier) => sum + (quantities[tier.id] || 0), 0);
                      return <SelectItem key={category.key} value={category.key}>{category.label}{selectedCount > 0 ? ` · ${selectedCount} selected` : ""}</SelectItem>;
                    })}</SelectContent>
                  </Select>
                  <p className="mt-2 text-xs text-muted-foreground">Showing {activeRegistrationCategory?.label ?? "selected category"} · {registrationCategories.length} categories available</p>
                </div>}
                {totalTickets >= MAX_TICKETS_PER_TRANSACTION && <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-950" role="status">Maximum of {MAX_TICKETS_PER_TRANSACTION} tickets reached for this transaction.</p>}
                <div className="event-ticket-list space-y-3">
                  {visibleRegistrationTiers.map((tier) => {
                    const qty = quantities[tier.id] || 0;
                    const soldOut = tier.available <= 0;
                    const eligibleDob = tier.ageMin != null || tier.ageMax != null
                      ? formatBirthDateRange(event.date, { name: tier.categoryName ?? tier.name, ageMin: tier.ageMin, ageMax: tier.ageMax })
                      : null;
                    return <div key={tier.id} className={`event-tier rounded-lg border p-3.5 transition-colors sm:p-4 ${qty > 0 ? "event-tier--selected border-primary bg-primary/[0.04]" : "bg-background hover:border-primary/40"}`}>
                      <div className="flex items-start justify-between gap-3">
                        <div className="min-w-0"><div className="flex items-center gap-2"><h3 className="font-bold leading-5">{tier.name}</h3>{qty > 0 && <span className="event-tier__check flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground"><Check className="h-3 w-3" /></span>}</div>{tier.description && <p className="mt-1 text-xs leading-5 text-muted-foreground">{tier.description}</p>}</div>
                        <span className="shrink-0 text-lg font-extrabold text-primary">{tier.price === 0 ? "Free" : formatPaise(tier.price * 100)}</span>
                      </div>

                      {eligibleDob && <p className="mt-3 rounded-md border border-sky-200 bg-sky-50 px-3 py-2 text-xs leading-5 text-sky-950"><strong className="text-sky-800">Age eligibility:</strong> born {eligibleDob}</p>}

                      {tier.entryType === "team" && <p className="mt-3 rounded-lg bg-muted/60 px-3 py-2 text-xs leading-5 text-muted-foreground">One ticket registers one team{tier.teamSizeMin && tier.teamSizeMax ? ` of ${tier.teamSizeMin}–${tier.teamSizeMax} members` : ""}.</p>}

                      <div className="mt-4 flex items-center justify-between gap-4">
                        <span className={`text-xs font-medium ${soldOut ? "text-destructive" : tier.available <= 10 ? "text-amber-700" : "text-muted-foreground"}`}>{soldOut ? "Sold out" : `${tier.available.toLocaleString("en-IN")} ${tier.available === 1 ? "spot" : "spots"} left`}</span>
                        <div className={`event-ticket-quantity flex items-center rounded-lg border bg-card ${qty === 0 ? "event-ticket-quantity--empty" : ""}`} aria-label={`Quantity for ${tier.name}`}>
                          {qty > 0 && <button aria-label={`Remove one ${tier.name}`} onClick={() => updateQty(tier.id, -1)} disabled={registrationUnavailable} className="flex h-9 w-9 items-center justify-center rounded-l-lg text-muted-foreground transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-30"><Minus className="h-4 w-4" /></button>}
                          {qty > 0 && <span className="w-9 text-center text-sm font-bold" aria-live="polite">{qty}</span>}
                          <button aria-label={`Add one ${tier.name}`} onClick={() => updateQty(tier.id, 1)} disabled={registrationUnavailable || soldOut || qty >= tierMaxQty(tier) || totalTickets >= MAX_TICKETS_PER_TRANSACTION} className={`flex h-10 items-center justify-center gap-1.5 rounded-lg font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${qty === 0 ? "bg-primary px-4 text-primary-foreground shadow-sm hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2" : "w-10 rounded-r-lg text-muted-foreground hover:bg-muted"}`}><Plus className="h-4 w-4" />{qty === 0 && <span className="text-sm">Add entry</span>}</button>
                        </div>
                      </div>
                    </div>;
                  })}
                </div>

                <div className="rounded-lg bg-muted/45 p-4">
                  {allTiersSoldOut ? <div className="flex items-center justify-between"><div><p className="text-xs text-muted-foreground">No entries available</p><p className="font-bold">Total</p></div><span className="text-xl font-extrabold">{formatPaise(0)}</span></div> : participantBearsFee && totalTickets > 0 && sportPassFeePaise > 0 ? <div className="space-y-2">
                    <div className="flex items-center justify-between text-sm text-muted-foreground"><span>Registration fee</span><span>{formatPaise(baseTotalPaise)}</span></div>
                    <div className="flex items-center justify-between text-sm text-muted-foreground"><span>SportPass fee</span><span>{formatPaise(sportPassFeePaise)}</span></div>
                    <div className="flex items-center justify-between border-t pt-3"><span className="font-bold">Total</span><span key={participantTotalPaise} className="event-detail-total text-xl font-extrabold">{formatPaise(participantTotalPaise)}</span></div>
                  </div> : <div className="flex items-center justify-between"><div><p className="text-xs text-muted-foreground">{totalTickets} {totalTickets === 1 ? "entry" : "entries"} selected</p><p className="font-bold">Total</p></div><span key={baseTotalPaise} className="event-detail-total text-xl font-extrabold">{formatPaise(baseTotalPaise)}</span></div>}
                </div>

                {allTiersSoldOut && waitlistAvailable ? <Button asChild className="h-auto min-h-12 w-full whitespace-normal px-3 py-3 text-base" size="lg"><a href="#waitlist-form">{waitlistResult ? "View waiting-list details" : "Join the waiting list"} <ArrowRight className="h-4 w-4" /></a></Button> : <Button className="h-auto min-h-12 w-full whitespace-normal px-3 py-3 text-base" size="lg" disabled={registrationClosed || totalTickets === 0 || totalTickets > MAX_TICKETS_PER_TRANSACTION || allTiersSoldOut} onClick={continueToRegistration}>
                  {eventEnded ? "Event ended" : registrationClosed ? "Registration closed" : allTiersSoldOut ? "No entries available" : totalTickets === 0 ? "Select an entry to continue" : <>Continue to registration <ArrowRight className="h-4 w-4" /></>}
                </Button>}
                {waitlistAvailable && <div id="waitlist-form" className="scroll-mt-28 rounded-xl border border-amber-200/80 bg-gradient-to-br from-amber-50 via-amber-50 to-orange-50 p-4 text-amber-950 shadow-sm sm:p-5">
                  {waitlistResult ? <>
                    <div role="status" className="space-y-4">
                      <Check className="h-10 w-10 rounded-full bg-emerald-100 p-2 text-emerald-800" aria-hidden="true" />
                      <div><h3 className="text-lg font-bold">{waitlistResult.status === "waiting" ? "You’re on the waiting list!" : "Your waiting-list entry"}</h3><p className="mt-1 text-sm">Waiting-list number <strong>#{waitlistResult.position}</strong></p></div>
                      <div className="space-y-3 rounded-lg border border-amber-200 bg-white p-4 text-sm leading-6 text-amber-950">
                        <h4 className="font-bold">What happens next?</h4>
                        {waitlistResult.status === "waiting" ? <>
                          <p>If a place becomes available and you’re invited, we’ll <strong>email you a link</strong> to complete your registration.</p>
                          <p>Follow the link before the deadline in your invitation to secure your place. Check your inbox and spam folder.</p>
                          <p><strong>Your place isn’t confirmed yet.</strong> Joining the waiting list doesn’t guarantee entry.</p>
                        </> : <p>Your entry’s current status is <strong>{waitlistResult.status}</strong>. Check your email for any invitation or registration confirmation. If you have an invitation, follow its deadline.</p>}
                        <p>No payment was taken by this waiting-list submission.</p>
                      </div>
                    </div>
                    <Button type="button" variant="link" className="mt-3 h-auto whitespace-normal p-0 text-sm" onClick={() => { setWaitlistResult(null); setWaitlistMessage(""); }}>Join for another person</Button>
                  </> : <>
                  <div className="flex items-start gap-3">
                    <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-white text-amber-700 shadow-sm ring-4 ring-amber-100/80" aria-hidden="true"><Bell className="h-5 w-5" /></span>
                    <div className="min-w-0 flex-1">
                      <p className="text-[11px] font-bold uppercase tracking-[0.14em] text-amber-700">Waitlist open</p>
                      <h3 className="mt-1 text-base font-bold">This event is full</h3>
                      <p className="mt-1 text-sm leading-5 text-amber-950/75">Join the waiting list and we’ll contact you if a place opens.</p>
                    </div>
                  </div>

                  <form className="mt-4 grid gap-3 rounded-lg border border-amber-200/80 bg-white/80 p-3.5 sm:p-4" onSubmit={(e) => { e.preventDefault(); void joinWaitlist(); }}>
                    <p className="text-xs font-bold uppercase tracking-[0.12em] text-amber-800">Tell us where to reach you</p>
                    <label htmlFor="waitlist-ticket" className="grid gap-1.5 text-xs font-semibold text-amber-950">Ticket<select id="waitlist-ticket" className="block h-10 w-full rounded-md border border-amber-200 bg-white px-3 text-sm font-normal text-foreground shadow-sm outline-none transition focus:border-primary focus:ring-2 focus:ring-primary/15" value={waitlistTicket || event.tiers[0]?.id} onChange={(e) => setWaitlistTicket(e.target.value)}>{event.tiers.map((tier) => <option key={tier.id} value={tier.id}>{tier.name}</option>)}</select></label>
                    <label htmlFor="waitlist-name" className="grid gap-1.5 text-xs font-semibold text-amber-950">Full name<input id="waitlist-name" required minLength={2} maxLength={160} className="block h-10 w-full rounded-md border border-amber-200 bg-white px-3 text-sm font-normal text-foreground shadow-sm outline-none transition placeholder:text-muted-foreground focus:border-primary focus:ring-2 focus:ring-primary/15" value={waitlistName} onChange={(e) => setWaitlistName(e.target.value)} /></label>
                    <label htmlFor="waitlist-email" className="grid gap-1.5 text-xs font-semibold text-amber-950">Email address<input id="waitlist-email" required maxLength={320} className="block h-10 w-full rounded-md border border-amber-200 bg-white px-3 text-sm font-normal text-foreground shadow-sm outline-none transition placeholder:text-muted-foreground focus:border-primary focus:ring-2 focus:ring-primary/15" type="email" value={waitlistEmail} onChange={(e) => setWaitlistEmail(e.target.value)} /></label>
                    <Button type="submit" disabled={joiningWaitlist} className="mt-1 h-11 w-full font-semibold shadow-sm">{joiningWaitlist ? "Joining…" : "Join the waiting list"}</Button>
                    {waitlistMessage && <p role={waitlistError ? "alert" : "status"} className={`rounded-md border px-3 py-2 text-xs leading-5 ${waitlistError ? "border-red-200 bg-red-50 text-red-900" : "border-emerald-200 bg-emerald-50 text-emerald-900"}`}>{waitlistMessage}</p>}
                  </form>
                  <p className="mt-3 flex items-start gap-2 text-xs leading-5 text-amber-900/75"><ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0" />No payment is taken to join. We’ll email you if a place becomes available.</p>
                  </>}
                </div>}
                {!registrationUnavailable && !allTiersSoldOut && <p className="text-center text-xs leading-5 text-muted-foreground">You can review participant details and the final amount before payment.</p>}

              </div>
            </div>
          </aside>
        </div>
      </div>
      {!registrationUnavailable && <div className="event-mobile-dock fixed inset-x-0 bottom-0 z-40 border-t bg-card/95 px-4 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] shadow-[0_-8px_30px_rgba(0,0,0,0.1)] backdrop-blur lg:hidden">
        <div className="mx-auto flex max-w-7xl items-center gap-3">
          {waitlistResult ? <div className="flex items-center gap-3 py-1"><Check className="h-5 w-5 shrink-0 text-emerald-700" aria-hidden="true" /><div><p className="text-sm font-bold">{waitlistResult.status === "waiting" ? "You’re on the waiting list" : "Waiting-list entry"} · #{waitlistResult.position}</p><a href="#waitlist-form" className="text-xs text-primary underline underline-offset-4">View next steps</a></div></div> : allTiersSoldOut ? <>
            <div className="min-w-0 flex-1"><p className="text-sm font-bold">{waitlistAvailable ? "Waitlist open" : "Sold out"}</p><p className="text-xs text-muted-foreground">{waitlistAvailable ? "Get notified if a place opens" : "No entries available"}</p></div>
            {waitlistAvailable && <Button asChild className="event-mobile-dock__button h-11 shrink-0 px-4"><a href="#waitlist-form">Join waitlist <ArrowRight className="ml-1 h-4 w-4" aria-hidden="true" /></a></Button>}
          </> : <>
            <div className="event-mobile-dock__total min-w-0 flex-1"><p className="text-xs text-muted-foreground">{totalTickets} {totalTickets === 1 ? "entry" : "entries"} selected</p><p className="text-lg font-bold">{formatPaise(participantTotalPaise)}</p></div>
            {totalTickets > 0 ? <Button onClick={continueToRegistration} className="event-mobile-dock__button h-11 shrink-0 px-5">Continue <ArrowRight className="ml-1 h-4 w-4" /></Button> : <Button asChild variant="outline" className="event-mobile-dock__button h-11 shrink-0"><a href="#registration">Choose entry</a></Button>}
          </>}
        </div>
      </div>}
    </Layout>
  );
};

export default EventDetail;
