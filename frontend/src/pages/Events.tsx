import { useCallback, useEffect, useState } from "react";
import { Search, SlidersHorizontal, X } from "lucide-react";
import { useSearchParams } from "react-router-dom";

import { EventCard } from "@/components/EventCard";
import { Layout } from "@/components/Layout";
import { Button } from "@/components/ui/button";
import { Drawer, DrawerClose, DrawerContent, DrawerDescription, DrawerFooter, DrawerHeader, DrawerTitle } from "@/components/ui/drawer";
import { Input } from "@/components/ui/input";
import { useEventSearch } from "@/hooks/useEvents";

const PAGE_SIZE = 12;

export default function Events() {
  const [params, setParams] = useSearchParams();
  const search = params.get("q") ?? "";
  const [searchInput, setSearchInput] = useState(search);
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  const sport = params.get("sport") ?? "ALL";
  const city = params.get("city") ?? "ALL";
  const timing = params.get("timing") ?? "UPCOMING";
  const rawPage = Number(params.get("page") || "1");
  const page = Number.isSafeInteger(rawPage) && rawPage > 0 ? rawPage : 1;
  const { data, isLoading, isPlaceholderData, isError, refetch } = useEventSearch({ q: search, sport, city, timing, page, pageSize: PAGE_SIZE });
  const events = data?.items ?? [];

  const update = useCallback((key: string, value: string, replace = false) => {
    const next = new URLSearchParams(params);
    if (!value || (value === "ALL" && key !== "timing")) next.delete(key); else next.set(key, value);
    if (key !== "page") next.delete("page");
    setParams(next, { replace });
  }, [params, setParams]);
  useEffect(() => setSearchInput(search), [search]);
  useEffect(() => {
    if (searchInput === search) return;
    const timer = window.setTimeout(() => update("q", searchInput.trim(), true), 350);
    return () => window.clearTimeout(timer);
  }, [searchInput, search, update]);
  const clear = () => { setSearchInput(""); setParams({}); };

  const sports = sport !== "ALL" && !data?.sports.includes(sport) ? [sport, ...(data?.sports ?? [])] : data?.sports ?? [];
  const cities = city !== "ALL" && !data?.cities.includes(city) ? [city, ...(data?.cities ?? [])] : data?.cities ?? [];
  const total = data?.total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const resultsPending = isLoading || isPlaceholderData || searchInput.trim() !== search;
  const activeFilterCount = [sport !== "ALL", city !== "ALL", timing !== "UPCOMING"].filter(Boolean).length;
  useEffect(() => { if (data && !isPlaceholderData && page > pageCount) update("page", String(pageCount), true); }, [data, isPlaceholderData, page, pageCount, update]);

  return <Layout><div className="events-discovery mx-auto max-w-7xl px-3 py-5 sm:px-6 sm:py-10 lg:px-8 lg:py-14">
    <div className="max-w-3xl"><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary sm:text-sm">SportPass calendar</p><h1 className="mt-1 text-3xl font-black tracking-tight sm:mt-2 sm:text-5xl">Find an event</h1><p className="mt-2 text-base leading-7 text-muted-foreground sm:mt-3 sm:text-lg">Explore races, treks, and tournaments, or look back at completed events and results.</p></div>
    <section className="event-filter-panel mt-5 hidden rounded-xl border bg-card p-3 shadow-sm sm:mt-8 sm:block sm:rounded-2xl sm:p-5" aria-label="Event filters">
      <div className="flex items-center gap-2 text-sm font-semibold"><SlidersHorizontal className="h-4 w-4" /> Filter events</div>
      <div className="mt-3 grid gap-2 sm:mt-4 sm:gap-3 md:grid-cols-2 lg:grid-cols-4">
        <div className="relative lg:col-span-2"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><Input value={searchInput} onChange={e => setSearchInput(e.target.value)} aria-label="Search events" className="h-11 pl-9 pr-10" placeholder="Event, sport, or city" />{searchInput && <button type="button" aria-label="Clear search" onClick={() => { setSearchInput(""); update("q", "", true); }} className="absolute right-1 top-1/2 flex h-9 w-9 -translate-y-1/2 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"><X className="h-4 w-4" /></button>}</div>
        <select aria-label="Sport" value={sport} onChange={e => update("sport", e.target.value)} className="h-10 rounded-md border bg-background px-3 text-sm"><option value="ALL">All sports</option>{sports.map(value => <option key={value} value={value}>{value.replaceAll("_", " ").replace(/\b\w/g, character => character.toUpperCase())}</option>)}</select>
        <select aria-label="City" value={city} onChange={e => update("city", e.target.value)} className="h-10 rounded-md border bg-background px-3 text-sm"><option value="ALL">All locations</option>{cities.map(value => <option key={value} value={value}>{value}</option>)}</select>
      </div>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 sm:mt-4 sm:gap-3"><div className="grid w-full grid-cols-3 rounded-lg bg-muted p-1 sm:flex sm:w-auto">{[["UPCOMING", "Upcoming"], ["PAST", "Past events"], ["ALL", "All"]].map(([value, label]) => <button key={value} type="button" aria-pressed={timing === value} onClick={() => update("timing", value)} className={`min-h-10 rounded-md px-2 py-2 text-xs font-semibold sm:px-4 sm:text-sm ${timing === value ? "bg-background shadow-sm" : "text-muted-foreground hover:text-foreground"}`}>{label}</button>)}</div><Button className="px-1" variant="ghost" size="sm" onClick={clear}>Reset filters</Button></div>
    </section>
    <section className="event-mobile-controls mt-5 space-y-3 sm:hidden" aria-label="Mobile event filters">
      <div className="relative">
        <Search className="absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
        <Input value={searchInput} onChange={e => setSearchInput(e.target.value)} aria-label="Search events" className="h-12 rounded-xl border-primary/15 bg-card pl-10 pr-10 shadow-sm" placeholder="Search events, sports, cities" />
        {searchInput && <button type="button" aria-label="Clear search" onClick={() => { setSearchInput(""); update("q", "", true); }} className="absolute right-1 top-1/2 flex h-10 w-10 -translate-y-1/2 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground"><X className="h-4 w-4" /></button>}
      </div>
      <div className="flex gap-2">
        <Button type="button" variant="outline" className="h-11 flex-1 justify-between rounded-xl bg-card px-4" onClick={() => setMobileFiltersOpen(true)}><span className="flex items-center gap-2"><SlidersHorizontal className="h-4 w-4 text-primary" /> Filters</span>{activeFilterCount > 0 && <span className="grid h-6 min-w-6 place-items-center rounded-full bg-primary px-1.5 text-xs font-bold text-primary-foreground">{activeFilterCount}</span>}</Button>
        <Button type="button" variant="ghost" className="h-11 rounded-xl px-3 text-primary" onClick={clear}>Reset</Button>
      </div>
      <div className="grid grid-cols-3 rounded-xl bg-muted p-1" role="group" aria-label="Event timing">
        {[['UPCOMING', 'Upcoming'], ['PAST', 'Past'], ['ALL', 'All']].map(([value, label]) => <button key={value} type="button" aria-pressed={timing === value} onClick={() => update("timing", value)} className={`min-h-10 rounded-lg px-2 py-2 text-xs font-semibold transition-colors ${timing === value ? "bg-background text-foreground shadow-sm" : "text-muted-foreground"}`}>{label}</button>)}
      </div>
    </section>
    <Drawer open={mobileFiltersOpen} onOpenChange={setMobileFiltersOpen}>
      <DrawerContent className="event-filter-drawer max-h-[82dvh]">
        <DrawerHeader className="border-b border-primary/10 px-5 pb-4 pt-5 text-left">
          <DrawerTitle className="text-xl font-extrabold">Filter events</DrawerTitle>
          <DrawerDescription>Choose a sport or location to narrow your search.</DrawerDescription>
        </DrawerHeader>
        <div className="space-y-4 overflow-y-auto px-5 py-4">
          <div className="space-y-2"><label htmlFor="mobile-sport-filter" className="text-sm font-semibold">Sport</label><select id="mobile-sport-filter" aria-label="Sport" value={sport} onChange={e => update("sport", e.target.value)} className="h-12 w-full rounded-xl border bg-background px-3 text-sm"><option value="ALL">All sports</option>{sports.map(value => <option key={value} value={value}>{value.replaceAll("_", " ").replace(/\b\w/g, character => character.toUpperCase())}</option>)}</select></div>
          <div className="space-y-2"><label htmlFor="mobile-city-filter" className="text-sm font-semibold">Location</label><select id="mobile-city-filter" aria-label="City" value={city} onChange={e => update("city", e.target.value)} className="h-12 w-full rounded-xl border bg-background px-3 text-sm"><option value="ALL">All locations</option>{cities.map(value => <option key={value} value={value}>{value}</option>)}</select></div>
        </div>
        <DrawerFooter className="border-t border-primary/10 px-5 pb-[max(1rem,env(safe-area-inset-bottom))] pt-3">
          <div className="flex gap-2"><Button type="button" variant="outline" className="h-11 flex-1" onClick={clear}>Reset filters</Button><DrawerClose asChild><Button type="button" className="h-11 flex-1">Show events</Button></DrawerClose></div>
        </DrawerFooter>
      </DrawerContent>
    </Drawer>
    <div className="mt-5 flex items-end justify-between gap-4 sm:mt-8"><div><h2 className="text-xl font-bold sm:text-2xl">{timing === "PAST" ? "Past events" : timing === "ALL" ? "All events" : "Upcoming events"}</h2><p className="mt-1 text-sm text-muted-foreground" aria-live="polite">{resultsPending ? "Updating events…" : `${total} event${total === 1 ? "" : "s"}`}</p></div></div>
    {isError ? <div className="mt-6 rounded-xl border border-dashed p-10 text-center"><p className="font-semibold">Events could not be loaded.</p><Button className="mt-4" variant="outline" onClick={() => void refetch()}>Try again</Button></div> : resultsPending ? <div className="mt-6 grid gap-6 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4" aria-label="Loading events">{Array.from({length: 8}).map((_, index) => <div key={index} className="ui-skeleton h-80 rounded-2xl" />)}</div> : events.length === 0 ? <div className="mt-6 rounded-xl border border-dashed p-12 text-center"><p className="font-semibold">No events match these filters.</p><p className="mt-1 text-sm text-muted-foreground">Try another sport, location, or date range.</p><Button className="mt-4" variant="outline" onClick={clear}>Clear filters</Button></div> : <div key={`${search}-${sport}-${city}-${timing}-${page}`} className="ui-stagger event-results-grid mt-6 grid gap-6 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">{events.map(event => <EventCard key={event.id} event={event} />)}</div>}
    {!resultsPending && !isError && pageCount > 1 && <nav className="mt-10 flex items-center justify-center gap-3" aria-label="Event pages"><Button variant="outline" disabled={page <= 1} onClick={() => update("page", String(page - 1))}>Previous</Button><span className="text-sm text-muted-foreground">Page {Math.min(page, pageCount)} of {pageCount}</span><Button variant="outline" disabled={page >= pageCount} onClick={() => update("page", String(page + 1))}>Next</Button></nav>}
  </div></Layout>;
}
