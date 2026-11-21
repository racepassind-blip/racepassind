import { ArrowLeft, ArrowRight, CalendarDays, MapPin, Check, ShieldCheck, UsersRound } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import { WorkflowPublicLayout as Layout } from "@/components/WorkflowPublicLayout";
import { Button } from "@/components/ui/button";
import motorsportHero from "@/assets/event-motorsport.jpg";
import { readProgrammes } from "./WorkflowOrganizer";

const eventDefaults = {
  code: "FFS INDIA · SEASON 7",
  name: "FFS India Season 7",
  host: "FMAE",
  venue: "Kari Motor Speedway · Coimbatore",
  category: "Combustion + Electric",
  about: "FFS INDIA Season 7 will be organised at Kari Motor Speedways in the month of November 2026. The competition is organised for the combustion and electric categories and involves students in designing, engineering and building their own Formula Prototype Car.",
  eligibility: ["Student teams representing a college or university may participate.", "Teams may enter the combustion or electric category.", "The programme is intended for students involved in designing, engineering and building a Formula Prototype Car.", "Each team should provide a Team Captain and Team Manager as the primary event contacts. A faculty advisor may also support the team."],
};
const eventVariants = {
  "fkdc-season-9": { ...eventDefaults, code: "FKDC SEASON 9", name: "Formula Kart Design Challenge", about: "A national engineering competition where student teams design and develop an IC or electric go-kart." },
  "fmae-baja-2026": { ...eventDefaults, code: "FMAE BAJA 2026", name: "FMAE Baja", about: "An engineering challenge for student teams to design, build and validate an all-terrain vehicle." },
};
const phases = [
  { date: "13 Sep 2026", title: "List of fabricated and prefabricated parts" },
  { date: "20 Sep 2026", title: "Structural Equivalency Spreadsheet (SES) & Impact Attenuator Data" },
  { date: "27 Sep 2026", title: "Design Report (complete design report, DFMEA, DVP, project plan)" },
  { date: "02 Oct 2026", title: "Final team member list submission" },
  { date: "04 Oct 2026", title: "Sales executive summary submission" },
  { date: "11 Oct 2026", title: "Cost report" },
  { date: "18 Oct 2026", title: "Running car video submission" },
  { date: "October 2026 · 4th week", title: "Final round", tentative: true },
];

export default function WorkflowEventDetail() {
  const { eventId } = useParams();
  const savedProgramme = eventId ? readProgrammes().find(programme => programme.id === eventId) : undefined;
  const event = eventId === "ffs-india-2026"
    ? { ...eventDefaults, venue: savedProgramme?.venue || eventDefaults.venue }
    : savedProgramme
      ? { ...eventDefaults, code: savedProgramme.name.toUpperCase(), name: savedProgramme.name, about: savedProgramme.about, venue: savedProgramme.venue || "Venue to be announced", eligibility: savedProgramme.eligibility ? [savedProgramme.eligibility] : eventDefaults.eligibility }
      : eventVariants[eventId as keyof typeof eventVariants] ?? eventDefaults;
  const eventPhases = savedProgramme?.setup?.phases.filter(phase => phase.name.trim()).map(phase => ({ date: phase.deadline || "Date to be confirmed", title: phase.name })) || phases;
  const registerPath = `/workflows/events/${eventId || "ffs-india-2026"}/register`;
  return (
    <Layout hideSupportButton>
      <div className="bg-background text-foreground">
        <header className="relative overflow-hidden bg-foreground md:h-[460px]">
          <img src={motorsportHero} alt={event.name} className="absolute inset-0 h-full w-full object-cover" />
          <div className="absolute inset-0 bg-gradient-to-t from-black/95 via-black/45 to-black/35" />
          <div className="relative mx-auto flex h-full max-w-7xl flex-col justify-between gap-8 px-3 pb-8 pt-4 sm:px-6 sm:pb-12 sm:pt-6 lg:px-8">
            <Link to="/workflows/events" className="flex w-fit items-center gap-2 rounded-full border border-white/30 bg-black/30 px-3 py-2 text-sm font-medium text-white backdrop-blur-sm transition-colors hover:bg-black/45"><ArrowLeft className="h-4 w-4" /> Back to programmes</Link>
            <div className="max-w-4xl">
              <div className="mb-3 flex flex-wrap items-center gap-2 sm:mb-4"><span className="rounded-full bg-card px-3 py-1 text-xs font-semibold text-foreground">Motorsport</span><span className="rounded-full border border-white/30 bg-black/30 px-3 py-1 text-xs font-semibold text-white">{event.category}</span></div>
              <h1 className="max-w-3xl break-words text-2xl font-extrabold leading-tight tracking-tight text-white drop-shadow-sm sm:text-4xl md:text-5xl">{event.name}</h1>
              <div className="mt-4 flex flex-wrap gap-x-5 gap-y-2 text-sm font-medium text-white/90 sm:text-base"><span className="flex items-center gap-2"><UsersRound className="h-4 w-4" />Hosted by {event.host}</span><span className="flex items-center gap-2"><MapPin className="h-4 w-4" />{event.venue}</span></div>
            </div>
          </div>
        </header>
        <nav aria-label="Event sections" className="border-b border-border bg-card">
          <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-7 gap-y-2 px-4 sm:px-6 lg:px-8">
            <a href="#about-event" className="py-4 text-sm font-semibold hover:text-primary">Overview</a>
            <a href="#programme-calendar" className="py-4 text-sm font-medium text-muted-foreground hover:text-foreground">Submission schedule</a>
            <a href="#event-access" className="py-4 text-sm font-medium text-muted-foreground hover:text-foreground">Event access</a>
            <span className="ml-auto hidden text-xs text-muted-foreground sm:block">2026 edition</span>
          </div>
        </nav>
        <div className="mx-auto max-w-7xl px-4 py-7 sm:px-6 lg:px-8 lg:py-9">
          <div className="grid items-start gap-8 lg:grid-cols-[minmax(0,1fr)_380px]">
            <article id="about-event" className="scroll-mt-24 rounded-2xl border bg-card p-5 sm:p-6">
              <p className="text-xs font-bold uppercase tracking-[0.14em] text-primary">The programme</p>
              <h2 className="mt-2 text-2xl font-bold tracking-tight">About the event</h2>
              <p className="mt-5 text-base leading-7 text-muted-foreground">{event.about}</p>
              <div className="mt-6 border-t border-border pt-5">
                <h3 className="text-sm font-semibold">Eligibility</h3>
                <ul className="mt-3 space-y-3">{event.eligibility.map(item => <li key={item} className="flex gap-3 text-sm leading-6 text-muted-foreground"><Check size={16} className="mt-1 shrink-0 text-primary" aria-hidden="true" />{item}</li>)}</ul>
              </div>
            </article>
            <aside id="event-access" className="scroll-mt-24 overflow-hidden rounded-2xl border bg-card shadow-lg shadow-black/5">
              <div className="border-b border-border px-6 py-5"><h2 className="text-lg font-bold">Access this event</h2><p className="mt-1 text-sm leading-5 text-muted-foreground">Continue with your SportPass account.</p></div>
              <div className="p-6">
                <div className="flex items-center gap-3"><UsersRound size={19} className="text-primary" /><h3 className="text-sm font-semibold">Participants & team leads</h3></div>
                <p className="mt-2 text-sm leading-6 text-muted-foreground">Register your team and manage your submissions.</p>
                <Button asChild className="mt-4 h-11 w-full rounded-lg font-semibold"><Link to={registerPath}>Register your team <ArrowRight size={16} className="ml-2" /></Link></Button>
                <p className="mt-3 text-center text-xs text-muted-foreground">Already registered? <Link to="/login" className="font-semibold text-foreground underline underline-offset-4">Sign in</Link></p>
                <div className="mt-6 border-t border-border pt-5">
                  <div className="flex items-center gap-3"><ShieldCheck size={18} className="text-muted-foreground" /><h3 className="text-sm font-semibold">Organiser access</h3></div>
                  <p className="mt-2 text-sm leading-6 text-muted-foreground">For the event’s authorised organising team.</p>
                  <Button asChild variant="outline" className="mt-3 h-10 w-full rounded-lg"><Link to="/login">Organiser sign in <ArrowRight size={14} className="ml-2" /></Link></Button>
                </div>
              </div>
            </aside>
          </div>
          <section id="programme-calendar" className="mt-8 scroll-mt-24 overflow-hidden rounded-2xl border bg-card">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-6 py-5 sm:px-8">
              <div className="flex items-center gap-3"><span className="flex h-10 w-10 items-center justify-center rounded-xl bg-primary/10"><CalendarDays size={20} className="text-primary" /></span><div><h2 className="text-lg font-bold">{event.name} submission schedule</h2><p className="mt-1 text-xs text-muted-foreground">Important dates for team submissions and the final round.</p></div></div>
              <span className="rounded-full bg-amber-50 px-3 py-1.5 text-xs font-semibold text-amber-700">Dates subject to change</span>
            </div>
            <div className="grid border-b border-border bg-muted/30 sm:grid-cols-3"><div className="border-b px-6 py-3 sm:border-b-0 sm:border-r sm:px-8"><p className="text-[10px] font-bold uppercase tracking-[.16em] text-muted-foreground">Milestones</p><p className="mt-1 text-sm font-bold">{eventPhases.length} milestones</p></div><div className="border-b px-6 py-3 sm:border-b-0 sm:border-r sm:px-8"><p className="text-[10px] font-bold uppercase tracking-[.16em] text-muted-foreground">First deadline</p><p className="mt-1 text-sm font-bold text-primary">{eventPhases[0]?.date || "To be confirmed"}</p></div><div className="px-6 py-3 sm:px-8"><p className="text-[10px] font-bold uppercase tracking-[.16em] text-muted-foreground">Final round</p><p className="mt-1 text-sm font-bold">{eventPhases[eventPhases.length - 1]?.date || "To be confirmed"}</p></div></div>
            <ol className="divide-y divide-border">
              {eventPhases.map((phase, index) => (
                <li key={phase.title} className={`group grid gap-3 border-l-2 px-6 py-5 transition-colors hover:bg-muted/30 sm:grid-cols-[40px_190px_minmax(0,1fr)] sm:items-start sm:gap-5 sm:px-8 ${index === 0 ? "border-primary bg-primary/[0.04]" : "border-transparent"}`}>
                  <span className={`text-sm ${index === 0 ? "font-bold text-primary" : "text-muted-foreground"}`}>{String(index + 1).padStart(2, "0")}</span>
                  <div className="text-sm font-semibold text-foreground">{phase.date}</div>
                  <div className="flex items-center justify-between gap-4"><h3 className="text-sm font-semibold">{phase.title}</h3>{("tentative" in phase && phase.tentative) && <span className="shrink-0 rounded-full bg-muted px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-muted-foreground">Tentative</span>}</div>
                </li>
              ))}
            </ol>
            <div className="border-t border-border bg-muted/30 px-6 py-5 text-sm leading-6 text-muted-foreground sm:px-8"><p><span className="font-bold text-foreground">Registration note:</span> Teams may book their FFS India 2026 slot. Registration fees are payable in two instalments.</p><p className="mt-1"><span className="font-bold text-foreground">Team list note:</span> Changes can be made to the team member list up to 45 days before the final event.</p></div>
          </section>
        </div>
      </div>
    </Layout>
  );
}
