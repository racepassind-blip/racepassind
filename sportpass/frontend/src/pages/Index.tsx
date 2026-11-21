import { type PointerEvent, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { ArrowRight, Bell, Bike, Check, ClipboardList, HeartHandshake, MapPinned, Package, QrCode, Search, ShieldCheck, Trophy, WalletCards, X } from "lucide-react";
import { Layout } from "@/components/Layout";
import { EventCard } from "@/components/EventCard";
import { CategoriesSection } from "@/components/CategoriesSection";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { HeroMotion } from "@/components/HeroMotion";
import { useEventSearch } from "@/hooks/useEvents";
import { apiRequest } from "@/lib/api";

type PublicProductListing = { id: string; name: string; description: string; catalog: { products: Array<{ name: string; image_ids: string[]; variants: Array<{ price_paise: number; stock: number }> }> }; images: Record<string, string> };

const Index = () => {
  const navigate = useNavigate();
  const [search, setSearch] = useState("");
  const heroRef = useRef<HTMLElement>(null);
  const handleHeroPointerMove = (event: PointerEvent<HTMLElement>) => {
    if (event.pointerType !== "mouse" || !heroRef.current || !window.matchMedia("(min-width: 1024px) and (prefers-reduced-motion: no-preference)").matches) return;
    const bounds = heroRef.current.getBoundingClientRect();
    const x = ((event.clientX - bounds.left) / bounds.width - 0.5) * 2;
    const y = ((event.clientY - bounds.top) / bounds.height - 0.5) * 2;
    heroRef.current.style.setProperty("--hero-shift-x", `${x * 9}px`);
    heroRef.current.style.setProperty("--hero-shift-y", `${y * 6}px`);
  };
  const resetHeroPointer = () => {
    heroRef.current?.style.setProperty("--hero-shift-x", "0px");
    heroRef.current?.style.setProperty("--hero-shift-y", "0px");
  };
  const { data, isLoading, isError } = useEventSearch({
    q: "",
    sport: "ALL",
    city: "ALL",
    timing: "UPCOMING",
    page: 1,
    pageSize: 48,
  });
  const events = data?.items ?? [];
  const { data: productListings = [] } = useQuery({ queryKey: ["public-product-listings"], queryFn: () => apiRequest<PublicProductListing[]>("/products") });

  const query = search.trim().toLowerCase();
  const orderedEvents = [...events].sort((a, b) => new Date(a.date).getTime() - new Date(b.date).getTime());
  const filtered = orderedEvents.filter((event) => {
    const searchable = [event.title, event.location, event.locationDetails?.city, event.locationDetails?.state, event.category].filter(Boolean).join(" ").toLowerCase();
    return !query || searchable.includes(query);
  });
  const featured = query ? filtered : orderedEvents.slice(0, 3);

  return (
    <Layout>
      <section ref={heroRef} onPointerMove={handleHeroPointerMove} onPointerLeave={resetHeroPointer} className="sportpass-hero relative isolate overflow-hidden text-white">
        <div className="relative">
        <HeroMotion />

        <div className="hero-content-wrap pointer-events-none relative z-10 mx-auto flex max-w-6xl flex-col justify-center px-5 pb-24 pt-16 sm:min-h-[610px] sm:px-6 sm:pb-24 sm:pt-20 lg:px-8">
          <div className="hero-content max-w-xl">
            <h1 className="hero-content__headline">
              <span className="hero-content__line">Find your next</span>
              <span className="hero-content__line">way to <span className="hero-content__accent">move.</span></span>
            </h1>
            <p className="hero-content__subtitle mt-6 max-w-md text-sm leading-6 text-white/70 sm:mt-7 sm:text-base sm:leading-7">
              <span className="sm:hidden">Races, rides, treks & tournaments.<br />Your next experience starts here.</span>
              <span className="hidden sm:inline">Discover races, treks, tournaments, and community events across India. Choose your challenge, register in minutes, and show up ready.</span>
            </p>

            <div className="hero-content__search mt-7 flex max-w-2xl flex-col gap-3 sm:flex-row">
              <div className="relative flex-1">
                <Search className="absolute left-4 top-1/2 h-5 w-5 -translate-y-1/2 text-muted-foreground" />
                <Input
                  placeholder="Search events or cities…"
                  aria-label="Search events or cities"
                  className="h-14 rounded-lg border-0 bg-white pl-12 pr-9 text-base text-slate-900 placeholder:text-slate-500"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  enterKeyHint="search"
                  onKeyDown={(event) => { if (event.key === "Enter") navigate(search.trim() ? `/events?q=${encodeURIComponent(search.trim())}` : "/events"); }}
                />
                {search && <button type="button" aria-label="Clear event search" onClick={() => setSearch("")} className="absolute right-3 top-1/2 -translate-y-1/2 rounded-full p-1 text-muted-foreground hover:bg-muted hover:text-foreground"><X className="h-4 w-4" /></button>}
              </div>
              <Button asChild size="lg" className="hero-content__cta h-14 rounded-lg bg-primary px-7 text-base font-bold text-primary-foreground hover:bg-primary/90">
                <Link aria-label="Explore events" to={search.trim() ? `/events?q=${encodeURIComponent(search.trim())}` : "/events"}><span className="hidden sm:inline">Explore events</span><ArrowRight className="h-5 w-5 sm:ml-2 sm:h-4 sm:w-4" /></Link>
              </Button>
            </div>

            <div className="hero-content__trust mt-7 flex flex-wrap gap-x-6 gap-y-3 text-sm text-white/75">
              <span className="flex items-center gap-2"><ShieldCheck className="h-4 w-4 text-primary" /> Secure registration</span>
              <span className="flex items-center gap-2"><HeartHandshake className="h-4 w-4 text-[#138808]" /> Built for Indian sports</span>
            </div>
          </div>
        </div>

        </div>
        <div className="relative z-10 hidden border-t border-white/15 bg-[#101D3A] sm:block">
          <div className="mx-auto grid max-w-6xl divide-y divide-white/15 px-4 py-3 sm:grid-cols-3 sm:divide-x sm:divide-y-0 sm:px-6 sm:py-5 lg:px-8">
            <div className="py-3 sm:py-0 sm:pr-4"><p className="font-bold sm:text-lg">Find your event</p><p className="mt-1 text-xs leading-5 text-white/60 sm:text-sm">Explore races, treks, and tournaments.</p></div>
            <div className="py-3 sm:px-4 sm:py-0"><p className="font-bold sm:text-lg">Register with ease</p><p className="mt-1 text-xs leading-5 text-white/60 sm:text-sm">Choose your entry and pay securely.</p></div>
            <div className="py-3 sm:py-0 sm:pl-4"><p className="font-bold sm:text-lg">Show up ready</p><p className="mt-1 text-xs leading-5 text-white/60 sm:text-sm">Keep your ticket and event details close.</p></div>
          </div>
        </div>
      </section>

      <section id="events" className="ui-reveal mx-auto max-w-6xl px-4 py-7 sm:px-6 sm:py-14 lg:px-8 lg:py-18" data-reveal>
        <div className="mb-5 flex items-end justify-between gap-4 sm:mb-8">
          <div>
            <h2 className="text-2xl font-black tracking-tight sm:text-4xl"><span className="sm:hidden">Find your next event</span><span className="hidden sm:inline">Events worth showing up for</span></h2>
            <p className="mt-2 hidden text-muted-foreground sm:block">Find your next start line, trail, court, or finish line.</p>
          </div>
          <Link to="/events" className="hidden items-center gap-1 text-sm font-bold text-foreground transition-colors hover:text-primary sm:flex">
            View all <ArrowRight className="h-4 w-4" />
          </Link>
        </div>

        {featured.length > 0 ? <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">{featured.map((event) => <EventCard key={event.id} event={event} />)}</div> : <div className="rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">{isLoading ? "Loading events…" : isError ? "Failed to load events." : query ? `No events found for “${search.trim()}”.` : "No upcoming events right now. Check back soon."}</div>}
        <Button asChild variant="outline" className="mt-6 w-full sm:hidden"><Link to={query ? `/events?q=${encodeURIComponent(search.trim())}` : "/events"}>View all events <ArrowRight className="ml-2 h-4 w-4" /></Link></Button>
      </section>

      <section className="mx-4 mb-8 rounded-2xl border bg-card p-5 sm:hidden" aria-label="How SportPass works">
        <p className="mb-4 text-sm font-bold">Your next event, made easy</p>
        <ol className="space-y-4">
          {[
            ["Find your event", "Choose a race, ride, trek or tournament."],
            ["Register with ease", "Pick your entry and add your details."],
            ["Show up ready", "Keep your ticket handy for event day."],
          ].map(([title, description], index) => <li key={title} className="flex gap-3"><span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-xs font-bold text-primary">{index + 1}</span><div><p className="text-sm font-semibold">{title}</p><p className="mt-0.5 text-xs leading-5 text-muted-foreground">{description}</p></div></li>)}
        </ol>
      </section>

      {productListings.length > 0 && <section className="border-y bg-card"><div className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8"><div className="mb-8"><p className="mb-2 text-sm font-bold uppercase tracking-[0.18em] text-primary">Shop from organizers</p><h2 className="text-3xl font-black tracking-tight sm:text-4xl">Products for event day</h2><p className="mt-2 text-muted-foreground">Order meals, jerseys, and merchandise directly from verified organizers.</p></div><div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">{productListings.map((listing) => { const product = listing.catalog.products[0]; const imageId = product?.image_ids[0]; const prices = listing.catalog.products.flatMap((item) => item.variants).filter((variant) => variant.stock > 0).map((variant) => variant.price_paise); const fromPrice = prices.length ? Math.min(...prices) : null; return <Link key={listing.id} to={`/products/${listing.id}`} className="group overflow-hidden rounded-lg border bg-background transition hover:border-primary/40">{imageId && listing.images[imageId] ? <img src={listing.images[imageId]} alt="" className="aspect-[16/9] w-full object-cover" /> : <div className="flex aspect-[16/9] items-center justify-center bg-primary/5 text-primary"><Package className="h-10 w-10" /></div>}<div className="p-5"><div className="flex items-start justify-between gap-3"><div><h3 className="font-bold group-hover:text-primary">{listing.name}</h3><p className="mt-1 line-clamp-2 text-sm text-muted-foreground">{listing.description}</p></div>{fromPrice !== null && <span className="shrink-0 text-sm font-bold text-primary">From ₹{(fromPrice / 100).toFixed(0)}</span>}</div><p className="mt-4 text-sm font-semibold text-primary">Shop products <ArrowRight className="ml-1 inline h-4 w-4" /></p></div></Link>; })}</div></div></section>}

      <div className="border-y bg-card">
        <CategoriesSection />
      </div>

      <section className="ui-reveal mx-auto max-w-6xl px-4 py-16 sm:px-6 lg:px-8 lg:py-20" data-reveal aria-labelledby="event-day-heading">
        <div className="mb-9 grid gap-4 md:grid-cols-[minmax(0,1.3fr)_minmax(0,0.7fr)] md:items-end">
          <div>
            <h2 id="event-day-heading" className="max-w-xl text-3xl font-black leading-tight tracking-tight sm:text-4xl">From sign-up to finish line.</h2>
          </div>
          <p className="max-w-md text-sm leading-6 text-muted-foreground md:justify-self-end">Bring participants, check-in, and results into one workspace, with practical tools for the sport you organize.</p>
        </div>

        <div className="grid gap-4 lg:grid-cols-3">
          {[
            {
              icon: Bike,
              title: "Running & cycling",
              description: "Keep race-day operations moving from bib collection to the finish.",
              features: ["Distance categories and bibs", "QR checkpoint scans", "Timed results and rankings"],
              accent: "bg-orange-500",
              iconStyle: "bg-orange-50 text-orange-700",
            },
            {
              icon: MapPinned,
              title: "Trekking",
              description: "Share the plan before departure and make arrivals easier to manage.",
              features: ["Routes and pickup points", "Digital waiver acknowledgement", "Ticket and QR check-in"],
              accent: "bg-emerald-600",
              iconStyle: "bg-emerald-50 text-emerald-700",
            },
            {
              icon: Trophy,
              title: "Badminton",
              description: "Guide players and organizers from the draw through the final score.",
              features: ["Tournament draws and courts", "Match scheduling and scores", "Standings and results"],
              accent: "bg-sky-600",
              iconStyle: "bg-sky-50 text-sky-700",
            },
          ].map(({ title, description, features, accent }) => (
            <article key={title} className="ui-surface-hover overflow-hidden rounded-lg border border-border bg-card">
              <div className={`h-1.5 ${accent}`} />
              <div className="p-6">
                <h3 className="text-xl font-black tracking-tight">{title}</h3>
                <p className="mt-3 min-h-12 text-sm leading-6 text-muted-foreground">{description}</p>
                <ul className="mt-6 space-y-3 border-t border-border pt-5 text-sm font-medium">
                  {features.map((feature) => <li key={feature} className="flex items-start gap-2.5"><Check className="mt-0.5 h-4 w-4 shrink-0 text-primary" aria-hidden="true" />{feature}</li>)}
                </ul>
              </div>
            </article>
          ))}
        </div>

        <div className="mt-4 grid gap-4 rounded-lg bg-[#101b35] px-6 py-6 text-white sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] sm:items-center sm:px-8">
          <div><p className="text-lg font-bold">One clear view for your team.</p></div>
          <ul className="grid grid-cols-2 gap-x-4 gap-y-3 text-xs font-medium text-white/85 sm:text-sm">
            <li className="flex items-center gap-2"><ClipboardList className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />Participant registrations</li>
            <li className="flex items-center gap-2"><WalletCards className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />Payment tracking</li>
            <li className="flex items-center gap-2"><QrCode className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />Check-in</li>
            <li className="flex items-center gap-2"><Bell className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />Participant updates</li>
          </ul>
        </div>
      </section>

      <section className="ui-reveal border-y bg-muted/40" data-reveal>
        <div className="mx-auto grid max-w-7xl gap-8 px-4 py-16 sm:px-6 lg:grid-cols-[0.85fr_1.15fr] lg:px-8 lg:py-20">
          <div>
            <h2 className="text-3xl font-black tracking-tight sm:text-4xl">Everything after sign-up, in one place.</h2>
            <p className="mt-4 leading-7 text-muted-foreground">SportPass connects the participant journey with the organizer workflow, so the important details stay visible from signup to event day and beyond.</p>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="rounded-2xl border bg-card p-5"><p className="font-black">Clear participant details</p><p className="mt-2 text-sm leading-6 text-muted-foreground">Collect waivers, pickup points, ticket choices, and sport-specific information in one flow.</p></div>
            <div className="rounded-2xl border bg-card p-5"><p className="font-black">Payments with a clear status</p><p className="mt-2 text-sm leading-6 text-muted-foreground">Events use one enabled payment mode at a time: Direct UPI or Cashfree checkout.</p></div>
            <div className="rounded-2xl border bg-card p-5"><p className="font-black">Event-day confidence</p><p className="mt-2 text-sm leading-6 text-muted-foreground">Give organizers searchable registrations, QR tickets, check-in, and operational exports.</p></div>
            <div className="rounded-2xl border bg-card p-5"><p className="font-black">Traceable follow-through</p><p className="mt-2 text-sm leading-6 text-muted-foreground">Refunds, Credits deductions, settlements, and admin actions remain linked to the event record.</p></div>
          </div>
        </div>
      </section>

      <section className="ui-reveal relative overflow-hidden bg-[#101b35] px-4 py-16 text-center text-white sm:px-6 lg:py-20" data-reveal>
        <div className="absolute inset-x-0 top-0 h-1 bg-primary" />
        <div className="relative mx-auto max-w-2xl">
          <h2 className="mt-3 text-3xl font-black sm:text-4xl">Run better sports events.</h2>
          <p className="mt-4 text-white/70">Manage registrations, payments, participants and event-day operations from one place — with workflows designed around your sport.</p>
          <Button asChild size="lg" className="mt-7 rounded-lg bg-white font-bold text-[#101b35] hover:bg-white/90">
            <Link to="/organizers">See SportPass for Organizers <ArrowRight className="ml-2 h-4 w-4" /></Link>
          </Button>
          <p className="mt-6 text-sm text-white/60">From registration to game day.</p>
        </div>
      </section>
    </Layout>
  );
};

export default Index;
