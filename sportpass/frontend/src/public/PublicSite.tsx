import { useEffect, useMemo, useState, type FormEvent, type MouseEvent, type ReactNode } from "react";
import { listPublicEvents, type PublicEvent } from "../api/client";

type SiteProps = {
  path: string;
  authenticated: boolean;
  displayName?: string | null;
  onNavigate: (path: string) => void;
  onSignIn: () => void;
  onAccount: () => void;
  onSignOut: () => Promise<void>;
};

type ChromeProps = Omit<SiteProps, "path"> & { children: ReactNode };

export function matchesPublicEventSearch(event: Pick<PublicEvent, "name" | "sport" | "ticket">, search: string): boolean {
  const normalized = search.trim().toLowerCase();
  return !normalized || [event.name, event.sport, event.ticket.name].join(" ").toLowerCase().includes(normalized);
}

export function SiteChrome({ children, authenticated, displayName, onNavigate, onSignIn, onAccount, onSignOut }: ChromeProps) {
  return <div className="site-app">
    <SiteNav authenticated={authenticated} displayName={displayName} onNavigate={onNavigate} onSignIn={onSignIn} onAccount={onAccount} onSignOut={onSignOut} />
    <main>{children}</main>
    <footer className="site-footer">
      <div><strong>SportPass <span>India</span></strong><p>Discover events. Register with confidence. Show up ready.</p></div>
      <div className="site-footer-links"><a href="#about">About</a><a href="#support">Support</a><a href="#privacy">Privacy</a></div>
      <p className="site-footer-copy">© 2026 SportPass India.</p>
    </footer>
  </div>;
}

export function PublicSite({ path, authenticated, displayName, onNavigate, onSignIn, onAccount, onSignOut }: SiteProps) {
  const [events, setEvents] = useState<PublicEvent[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");

  const loadEvents = async (cursor?: string) => {
    if (cursor) setLoadingMore(true);
    else setLoading(true);
    setError("");
    try {
      const page = await listPublicEvents(cursor);
      setEvents((current) => cursor ? [...current, ...page.events] : page.events);
      setNextCursor(page.nextCursor);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to load events");
    } finally {
      setLoading(false);
      setLoadingMore(false);
    }
  };

  useEffect(() => { void loadEvents(); }, []);

  const filteredEvents = useMemo(() => {
    return events.filter((event) => matchesPublicEventSearch(event, search));
  }, [events, search]);

  const submitSearch = (event: FormEvent) => {
    event.preventDefault();
    onNavigate("/events");
  };

  const chromeProps = { authenticated, displayName, onNavigate, onSignIn, onAccount, onSignOut };
  return <SiteChrome {...chromeProps}>
    {path === "/events" ? <EventDirectory events={filteredEvents} loading={loading} loadingMore={loadingMore} error={error} search={search} onSearch={setSearch} onSubmitSearch={submitSearch} nextCursor={nextCursor} onLoadMore={() => { if (nextCursor) void loadEvents(nextCursor); }} onOpenEvent={(eventId) => onNavigate(`/events/${encodeURIComponent(eventId)}`)} onNavigate={onNavigate} /> : <HomePage events={filteredEvents.slice(0, 3)} loading={loading} error={error} search={search} onSearch={setSearch} onSubmitSearch={submitSearch} onExplore={() => onNavigate("/events")} onOpenEvent={(eventId) => onNavigate(`/events/${encodeURIComponent(eventId)}`)} onNavigate={onNavigate} />}
  </SiteChrome>;
}

function SiteNav({ authenticated, displayName, onNavigate, onSignIn, onAccount, onSignOut }: Omit<SiteProps, "path">) {
  const initials = (displayName || "S").trim().slice(0, 1).toUpperCase();
  const go = (event: MouseEvent<HTMLAnchorElement>, path: string) => {
    event.preventDefault();
    onNavigate(path);
  };
  return <header className="site-nav-wrap">
    <div className="site-topline" />
    <nav className="site-nav" aria-label="Primary navigation">
      <a className="site-brand" href="/" onClick={(event) => go(event, "/")}>SportPass <span>India</span></a>
      <div className="site-nav-links">
        <a href="/events" onClick={(event) => go(event, "/events")}>Browse Events</a>
        <a href="#merchandise" onClick={(event) => go(event, "/")}>Merchandise</a>
        <a href="#organizers" onClick={(event) => go(event, "/")}>For Organizers</a>
        <a href="#federations" onClick={(event) => go(event, "/")}>Federations &amp; Associations <span className="nav-badge">Soon</span></a>
        {authenticated && <a href="/account" onClick={(event) => go(event, "/account")}>Manage Events</a>}
      </div>
      <div className="site-account-actions">
        {authenticated ? <>
          <button className="site-user" type="button" onClick={onAccount}><span>{initials}</span>{displayName || "Account"}</button>
          <button className="site-theme" type="button" aria-label="Sign out" onClick={() => void onSignOut()}>↗</button>
        </> : <button className="site-signin" type="button" onClick={onSignIn}>Sign in</button>}
      </div>
    </nav>
  </header>;
}

function HomePage({ events, loading, error, search, onSearch, onSubmitSearch, onExplore, onOpenEvent, onNavigate }: { events: PublicEvent[]; loading: boolean; error: string; search: string; onSearch: (value: string) => void; onSubmitSearch: (event: FormEvent) => void; onExplore: () => void; onOpenEvent: (eventId: string) => void; onNavigate: (path: string) => void }) {
  return <>
    <section className="site-hero">
      <div className="hero-image" aria-hidden="true" />
      <div className="hero-overlay" aria-hidden="true" />
      <div className="hero-content">
        <p className="hero-kicker">SPORTPASS INDIA</p>
        <h1>Find your next<br />way to <em>move.</em></h1>
        <p className="hero-copy">Discover races, treks, tournaments, and community events across India. Choose your challenge, register in minutes, and show up ready.</p>
        <form className="hero-search" onSubmit={onSubmitSearch}>
          <input aria-label="Search events or cities" placeholder="Search events or cities…" value={search} onChange={(event) => onSearch(event.target.value)} />
          <button type="submit">Explore events <span>→</span></button>
        </form>
        <div className="hero-trust"><span>♢ Secure registration</span><span>♡ Built for Indian sports</span></div>
      </div>
      <div className="hero-caption"><small>THE START LINE IS CALLING</small><strong>Find your stride. <span>↗</span></strong></div>
      <div className="hero-progress"><span className="active">01&nbsp; Run</span><span>02&nbsp; Ride</span><span>03&nbsp; Explore</span></div>
    </section>
    <section className="site-steps" aria-label="How SportPass works">
      <div><strong>Find your event</strong><span>Explore races, treks, and tournaments.</span></div>
      <div><strong>Register with ease</strong><span>Choose your entry and pay securely.</span></div>
      <div><strong>Show up ready</strong><span>Keep your ticket and event details close.</span></div>
    </section>
    <section className="site-section" id="events">
      <div className="section-heading"><div><p className="section-kicker">UPCOMING EXPERIENCES</p><h2>Events worth showing up for</h2><p>Find your next start line, trail, court, or finish line.</p></div><button className="text-link" type="button" onClick={onExplore}>View all events →</button></div>
      {error ? <InlineError message={error} /> : loading ? <EventSkeletons /> : events.length ? <div className="event-grid">{events.map((event) => <EventCard key={event.eventId} event={event} onOpen={onOpenEvent} />)}</div> : <EmptyEvents onNavigate={onNavigate} />}
    </section>
    <section className="site-cta" id="organizers"><div><p className="section-kicker">BUILT FOR THE PEOPLE BEHIND THE START LINE</p><h2>Run your event with confidence.</h2><p>Manage registrations, tickets, payments, and event-day operations from one workspace.</p></div><button type="button" onClick={onExplore}>Explore the platform <span>→</span></button></section>
  </>;
}

function EventDirectory({ events, loading, loadingMore, error, search, onSearch, onSubmitSearch, nextCursor, onLoadMore, onOpenEvent, onNavigate }: { events: PublicEvent[]; loading: boolean; loadingMore: boolean; error: string; search: string; onSearch: (value: string) => void; onSubmitSearch: (event: FormEvent) => void; nextCursor: string | null; onLoadMore: () => void; onOpenEvent: (eventId: string) => void; onNavigate: (path: string) => void }) {
  return <section className="directory-page"><div className="directory-hero"><p className="section-kicker">SPORTPASS INDIA</p><h1>Find your next event.</h1><p>Browse upcoming races, rides, treks, tournaments, and community events.</p><form className="directory-search" onSubmit={onSubmitSearch}><input aria-label="Filter events" placeholder="Search by event, sport, or ticket…" value={search} onChange={(event) => onSearch(event.target.value)} /><button type="submit">Search</button></form></div><div className="site-section directory-results"><div className="section-heading"><div><p className="section-kicker">UPCOMING EXPERIENCES</p><h2>Choose your challenge</h2></div><button className="text-link" type="button" onClick={() => onNavigate("/")}>← Home</button></div>{error ? <InlineError message={error} /> : loading ? <EventSkeletons count={6} /> : events.length ? <><div className="event-grid">{events.map((event) => <EventCard key={event.eventId} event={event} onOpen={onOpenEvent} />)}</div>{nextCursor && <button className="load-more" type="button" onClick={onLoadMore} disabled={loadingMore}>{loadingMore ? "Loading…" : "Load more events"}</button>}</> : <EmptyEvents onNavigate={onNavigate} />}</div></section>;
}

function EventCard({ event, onOpen }: { event: PublicEvent; onOpen: (eventId: string) => void }) {
  return <article className="event-card"><div className={`event-card-art sport-${event.sport}`}><span>{event.sport.replaceAll("_", " ")}</span><strong>{formatShortDate(event.startsAtEpoch)}</strong></div><div className="event-card-body"><p className="event-card-meta">{event.registrationOpen ? "Registration open" : "Registration closed"}</p><h3>{event.name}</h3><p className="event-card-detail">{event.ticket.name} · from ₹{Math.round(event.ticket.pricePaise / 100).toLocaleString("en-IN")}</p><button type="button" onClick={() => onOpen(event.eventId)}>View event <span>→</span></button></div></article>;
}

function EmptyEvents({ onNavigate }: { onNavigate: (path: string) => void }) { return <div className="empty-events"><strong>No published events yet.</strong><span>When an organizer publishes an event, it will appear here.</span><button type="button" onClick={() => onNavigate("/login")}>Sign in to organize an event</button></div>; }
function InlineError({ message }: { message: string }) { return <div className="inline-error">{message}</div>; }
function EventSkeletons({ count = 3 }: { count?: number }) { return <div className="event-grid">{Array.from({ length: count }, (_, index) => <div className="event-skeleton" key={index} />)}</div>; }
function formatShortDate(epoch: number): string { return new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short" }).format(new Date(epoch * 1000)); }
