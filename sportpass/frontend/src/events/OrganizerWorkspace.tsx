import { useEffect, useState, type FormEvent } from "react";
import {
  checkInRegistration,
  createOrganizationEvent,
  loadEventRegistrations,
  loadOrganizationEvents,
  publishOrganizationEvent,
  type OrganizationEvent,
  type OrganizationMembership,
} from "../api/client";

export function OrganizerWorkspace({ organizations }: { organizations: OrganizationMembership[] }) {
  const organization = organizations.find((item) => item.status === "active" && ["organizer", "admin"].includes(item.role));
  const [events, setEvents] = useState<OrganizationEvent[]>([]);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [checkInEventId, setCheckInEventId] = useState("");
  const [checkInValue, setCheckInValue] = useState("");
  const [checkInMode, setCheckInMode] = useState<"registrationId" | "qrToken">("registrationId");
  const [rosterEventId, setRosterEventId] = useState("");
  const [roster, setRoster] = useState<Awaited<ReturnType<typeof loadEventRegistrations>> | null>(null);
  const [form, setForm] = useState({
    name: "",
    sport: "running",
    registrationStart: "",
    registrationEnd: "",
    startsAt: "",
    endsAt: "",
    capacity: "500",
    ticketName: "General entry",
    ticketPriceRupees: "500",
  });

  const reload = () => {
    if (!organization) return;
    void loadOrganizationEvents(organization.organizationId)
      .then(setEvents)
      .catch((reason: Error) => setError(reason.message));
  };

  useEffect(reload, [organization?.organizationId]);

  if (!organization) return null;

  const update = (field: keyof typeof form, value: string) => setForm((current) => ({ ...current, [field]: value }));
  const epoch = (value: string, label: string) => {
    const parsed = Date.parse(value);
    if (!Number.isFinite(parsed)) throw new Error(`${label} is required`);
    return Math.floor(parsed / 1000);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await createOrganizationEvent(organization.organizationId, {
        name: form.name.trim(),
        sport: form.sport.trim().toLowerCase(),
        registrationStartEpoch: epoch(form.registrationStart, "Registration start"),
        registrationEndEpoch: epoch(form.registrationEnd, "Registration end"),
        startsAtEpoch: epoch(form.startsAt, "Event start"),
        endsAtEpoch: epoch(form.endsAt, "Event end"),
        capacity: positiveInteger(form.capacity, "Capacity"),
        ticketName: form.ticketName.trim(),
        ticketPricePaise: nonNegativeInteger(form.ticketPriceRupees, "Ticket price") * 100,
      });
      setMessage("Draft event created.");
      reload();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to create event");
    } finally {
      setBusy(false);
    }
  };

  const publish = async (eventId: string) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await publishOrganizationEvent(organization.organizationId, eventId);
      setMessage("Event published and ready for checkout.");
      reload();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to publish event");
    } finally {
      setBusy(false);
    }
  };

  const checkIn = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      if (!checkInEventId) throw new Error("Select an event");
      if (!checkInValue.trim()) throw new Error("Enter a registration ID or QR token");
      const result = await checkInRegistration(organization.organizationId, checkInEventId, {
        [checkInMode]: checkInValue.trim(),
        deviceId: "organizer-web",
      });
      setMessage(result.duplicate ? "Already checked in — no second admission was recorded." : "Participant checked in successfully.");
      setCheckInValue("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to check in participant");
    } finally {
      setBusy(false);
    }
  };

  const loadRoster = async () => {
    setError("");
    try {
      if (!rosterEventId) throw new Error("Select an event");
      setRoster(await loadEventRegistrations(organization.organizationId, rosterEventId));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to load registrations");
    }
  };

  return <section className="panel workspace"><p className="eyebrow">ORGANIZER WORKSPACE</p><h2>{organization.organizationId}</h2><div className="event-list">{events.map((item) => <div className="event-row" key={item.eventId}><div><strong>{item.name}</strong><span>{item.sport} · {item.status}</span></div>{item.status === "draft" && <button onClick={() => void publish(item.eventId)} disabled={busy}>Publish</button>}</div>)}{!events.length && <p className="muted">No events yet.</p>}</div><details><summary>Event registrations</summary><div className="event-form"><label>Event<select value={rosterEventId} onChange={(event) => setRosterEventId(event.target.value)}><option value="">Select an event</option>{events.map((item) => <option key={item.eventId} value={item.eventId}>{item.name}</option>)}</select></label><button onClick={() => void loadRoster()} disabled={busy || !rosterEventId}>Load registrations</button>{roster && <div className="roster-list">{roster.registrations.map((item) => <div className="roster-row" key={item.registrationId}><div><strong>{item.participant.fullName ?? item.participantId}</strong><span>{item.participant.email ?? "No email"} · {item.status} · payment {item.paymentStatus}</span></div><span>{item.checkInStatus === "checked_in" ? "Checked in" : "Not checked in"}</span></div>)}{!roster.registrations.length && <p className="muted">No registrations yet.</p>}</div>}</div></details><details><summary>Event-day check-in</summary><form className="event-form" onSubmit={checkIn}><label>Event<select value={checkInEventId} onChange={(event) => setCheckInEventId(event.target.value)} required><option value="">Select an event</option>{events.filter((item) => item.status === "published").map((item) => <option key={item.eventId} value={item.eventId}>{item.name}</option>)}</select></label><label>Lookup method<select value={checkInMode} onChange={(event) => setCheckInMode(event.target.value as "registrationId" | "qrToken")}><option value="registrationId">Registration ID</option><option value="qrToken">QR token</option></select></label><Field label={checkInMode === "qrToken" ? "QR token" : "Registration ID"} value={checkInValue} onChange={setCheckInValue} /><button type="submit" disabled={busy}>{busy ? "Checking…" : "Check in participant"}</button></form><p className="muted">Duplicate scans are safe. Camera scanning can be added on top of this signed-token endpoint without changing the admission transaction.</p></details><details><summary>Create event draft</summary><form className="event-form" onSubmit={submit}><Field label="Event name" value={form.name} onChange={(value) => update("name", value)} /><Field label="Sport" value={form.sport} onChange={(value) => update("sport", value)} /><div className="two-column"><DateField label="Registration starts" value={form.registrationStart} onChange={(value) => update("registrationStart", value)} /><DateField label="Registration ends" value={form.registrationEnd} onChange={(value) => update("registrationEnd", value)} /><DateField label="Event starts" value={form.startsAt} onChange={(value) => update("startsAt", value)} /><DateField label="Event ends" value={form.endsAt} onChange={(value) => update("endsAt", value)} /></div><div className="two-column"><Field label="Capacity" value={form.capacity} onChange={(value) => update("capacity", value)} /><Field label="Ticket price (₹)" value={form.ticketPriceRupees} onChange={(value) => update("ticketPriceRupees", value)} /></div><Field label="Ticket name" value={form.ticketName} onChange={(value) => update("ticketName", value)} /><button type="submit" disabled={busy}>{busy ? "Saving…" : "Create draft"}</button></form></details>{message && <p className="success">{message}</p>}{error && <p className="error">{error}</p>}</section>;
}

function Field({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return <label>{label}<input required value={value} onChange={(event) => onChange(event.target.value)} /></label>;
}

function DateField({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return <label>{label}<input required type="datetime-local" value={value} onChange={(event) => onChange(event.target.value)} /></label>;
}

function positiveInteger(value: string, label: string): number {
  const parsed = Number(value);
  if (!Number.isSafeInteger(parsed) || parsed <= 0) throw new Error(`${label} must be a positive integer`);
  return parsed;
}

function nonNegativeInteger(value: string, label: string): number {
  const parsed = Number(value);
  if (!Number.isSafeInteger(parsed) || parsed < 0) throw new Error(`${label} must be a non-negative integer`);
  return parsed;
}
