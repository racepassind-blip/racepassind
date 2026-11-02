import { ArrowRight, CheckCircle2, ClipboardCheck, FileText, Layers3, MessageSquareText, ShieldCheck, Trophy, UsersRound } from "lucide-react";
import { Link } from "react-router-dom";
import { WorkflowPublicLayout as Layout } from "@/components/WorkflowPublicLayout";
import { Button } from "@/components/ui/button";
import heroImg from "@/assets/hero-marathon.jpg";
import motorsportImg from "@/assets/event-motorsport.jpg";
import badmintonImg from "@/assets/Badminton.png";

const steps = [
  { number: "01", icon: UsersRound, title: "Set up your programme", description: "Create the organiser, programme, teams, participants and roles in one place." },
  { number: "02", icon: FileText, title: "Collect what matters", description: "Publish forms, documents, deadlines and payment steps for every stage." },
  { number: "03", icon: ClipboardCheck, title: "Review and move forward", description: "Request changes, approve submissions and keep every decision traceable." },
];

const capabilities = [
  { icon: Layers3, title: "Reusable programme templates", description: "Configure a process once and reuse it across seasons, events and sports." },
  { icon: UsersRound, title: "People, teams and roles", description: "Give organisers, coaches, captains, participants and reviewers the right access." },
  { icon: MessageSquareText, title: "Reviews with context", description: "Keep comments, revision requests and approvals attached to the right submission." },
  { icon: ShieldCheck, title: "One SportPass identity", description: "A familiar SportPass login for individual events and structured programmes." },
];

const examples = [
  { label: "Motorsport", title: "FFS India Season 7", detail: "Team registration, technical submissions and organiser review.", image: motorsportImg, href: "/workflows/events/ffs-india-2026" },
  { label: "Racquet sports", title: "Club tournament series", detail: "Entries, fixtures, participant access and match-day updates.", image: badmintonImg, href: "/workflows/events" },
];

const Workflows = () => (
  <Layout>
    <div className="overflow-hidden">
      <section className="relative isolate overflow-hidden bg-[#101b35] px-4 py-12 text-white sm:px-6 sm:py-16 lg:px-8">
        <img src={heroImg} alt="" className="pointer-events-none absolute inset-0 -z-20 h-full w-full object-cover opacity-20" />
        <div className="absolute inset-0 -z-10 bg-gradient-to-r from-[#101b35] via-[#101b35]/90 to-[#101b35]/60" />
        <div className="absolute -right-32 top-16 -z-10 h-80 w-80 rounded-full bg-orange-400/15 blur-3xl" />
        <div className="absolute -bottom-32 left-1/3 -z-10 h-96 w-96 rounded-full bg-emerald-400/10 blur-3xl" />
        <div className="mx-auto grid max-w-6xl gap-12 lg:grid-cols-[1.05fr_0.95fr] lg:items-center">
          <div>
            <p className="mb-5 text-xs font-bold uppercase tracking-[0.16em] text-orange-300">SportPass Workflows</p>
            <h1 className="max-w-xl text-4xl font-black leading-[1.1] tracking-tight sm:text-5xl">Every sport.<br />Every step.<br /><span className="text-orange-300">One workspace.</span></h1>
            <p className="mt-5 max-w-md text-base leading-7 text-white/75">Manage registrations, teams, submissions and approvals in one place. Built around the way your programme runs.</p>
            <div className="mt-8 flex flex-wrap gap-3"><Button asChild size="lg" className="rounded-lg bg-primary px-6 font-bold text-primary-foreground hover:bg-primary/90"><Link to="/workflows/events">Explore programmes <ArrowRight className="ml-2 h-4 w-4" /></Link></Button><Button asChild size="lg" variant="outline" className="rounded-lg border-white/25 bg-white/5 px-6 font-bold text-white hover:bg-white/15 hover:text-white"><Link to="/login">Sign in</Link></Button></div>
            <p className="mt-6 text-sm text-white/60">Races · Leagues · Tournaments · Camps</p>
          </div>

          <div id="demo" className="rounded-2xl border border-white/15 bg-white/[0.08] p-3 shadow-2xl backdrop-blur-sm sm:p-4"><div className="rounded-xl bg-background p-4 text-foreground sm:p-5">
            <div className="flex items-center justify-between border-b border-border pb-4"><div><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">Programme workspace</p><h2 className="mt-1 text-lg font-black">City Sports Series</h2><p className="mt-1 text-xs font-semibold text-muted-foreground">Hosted by your organisation</p></div><span className="rounded-full bg-emerald-100 px-3 py-1 text-xs font-bold text-emerald-700">Live</span></div>
            <div className="mb-5 mt-4 grid grid-cols-3 gap-2"><div className="rounded-lg bg-[#101b35] p-3 text-white"><p className="text-[10px] font-bold uppercase tracking-wider text-white/60">Participants</p><p className="mt-1 text-xl font-black">128</p></div><div className="rounded-lg bg-orange-50 p-3 text-orange-950"><p className="text-[10px] font-bold uppercase tracking-wider text-orange-700">Reviews</p><p className="mt-1 text-xl font-black">18</p></div><div className="rounded-lg bg-emerald-50 p-3 text-emerald-950"><p className="text-[10px] font-bold uppercase tracking-wider text-emerald-700">Complete</p><p className="mt-1 text-xl font-black">76%</p></div></div>
            <div className="space-y-4">{["Programme published", "Registration and entries", "Documents and submissions", "Review and approval"].map((item, index) => <div key={item} className="flex items-center gap-3"><span className={`flex h-8 w-8 items-center justify-center rounded-full text-xs font-black ${index < 2 ? "bg-emerald-100 text-emerald-700" : "bg-muted text-muted-foreground"}`}>{index < 2 ? <CheckCircle2 className="h-4 w-4" /> : `0${index + 1}`}</span><div className="flex-1"><p className="text-sm font-bold">{item}</p><div className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted"><div className={`h-full rounded-full ${index < 2 ? "w-full bg-emerald-500" : index === 2 ? "w-1/2 bg-orange-400" : "w-0 bg-slate-300"}`} /></div></div><span className="text-xs font-semibold text-muted-foreground">{index < 2 ? "Done" : index === 2 ? "Next" : "Later"}</span></div>)}</div>
            <div className="mt-5 rounded-lg border border-orange-100 bg-orange-50 p-3 text-xs leading-5 text-orange-900"><span className="font-bold">Next action:</span> Review the entries due this week.</div>
          </div></div>
        </div>
      </section>

      <section className="border-b bg-[#101b35] text-white"><div className="mx-auto grid max-w-6xl grid-cols-2 divide-x divide-white/10 px-4 sm:grid-cols-4 sm:px-6 lg:px-8"><div className="flex items-center gap-3 px-3 py-5 sm:px-5"><Trophy className="h-5 w-5 text-orange-300" /><div><p className="text-xs uppercase tracking-wider text-white/50">Use case</p><p className="font-bold">Any sport</p></div></div><div className="flex items-center gap-3 px-3 py-5 sm:px-5"><FileText className="h-5 w-5 text-orange-300" /><div><p className="text-xs uppercase tracking-wider text-white/50">Organise</p><p className="font-bold">Forms and files</p></div></div><div className="flex items-center gap-3 px-3 py-5 sm:px-5"><UsersRound className="h-5 w-5 text-emerald-300" /><div><p className="text-xs uppercase tracking-wider text-white/50">Coordinate</p><p className="font-bold">Teams and people</p></div></div><div className="flex items-center gap-3 px-3 py-5 sm:px-5"><MessageSquareText className="h-5 w-5 text-emerald-300" /><div><p className="text-xs uppercase tracking-wider text-white/50">Decide</p><p className="font-bold">Review together</p></div></div></div></section>

      <section className="relative mx-auto max-w-6xl px-4 py-16 sm:px-6 lg:px-8 lg:py-24"><div className="grid gap-8 lg:grid-cols-[0.8fr_1.2fr] lg:items-end"><div><p className="mb-3 text-xs font-bold uppercase tracking-[0.22em] text-primary">A clear path for every programme</p><h2 className="text-3xl font-black leading-tight tracking-tight sm:text-4xl">From first entry to final decision.</h2></div><p className="max-w-xl text-base leading-7 text-muted-foreground lg:justify-self-end">Replace scattered spreadsheets and inbox threads with one visible programme — where every form, file, review and decision has a place.</p></div><div className="relative mt-12 grid gap-5 md:grid-cols-3 md:gap-0"><div className="absolute left-[16.66%] right-[16.66%] top-8 hidden h-1 bg-gradient-to-r from-orange-500 via-orange-400 to-emerald-500 md:block" />{steps.map(({ number, icon: Icon, title, description }, index) => <article key={number} className="relative px-0 md:px-3 lg:px-5"><div className="relative z-10 flex items-center gap-3 md:block"><span className={`flex h-16 w-16 shrink-0 items-center justify-center rounded-2xl border-4 border-background shadow-lg ${index === 2 ? "bg-emerald-600 text-white" : "bg-primary text-white"}`}><Icon className="h-7 w-7" /></span><span className="text-xs font-black tracking-[0.22em] text-muted-foreground md:absolute md:left-0 md:top-[-28px]">STEP {number}</span></div><div className="mt-4 rounded-2xl border bg-card p-5 shadow-sm transition hover:-translate-y-1 hover:shadow-lg md:mt-7 lg:p-6"><h3 className="text-lg font-black lg:text-xl">{title}</h3><p className="mt-3 text-sm leading-6 text-muted-foreground">{description}</p><div className="mt-5 border-t pt-4 text-xs font-semibold text-muted-foreground">{index === 0 ? "Organisation • programme • access" : index === 1 ? "Forms • files • deadlines" : "Comments • decisions • audit trail"}</div></div></article>)}</div><div className="mt-8 flex items-center justify-between rounded-xl border border-dashed border-orange-300 bg-orange-50/60 px-5 py-4 text-sm"><span className="font-bold text-orange-950">One workflow. Zero guesswork.</span><span className="hidden text-orange-800 sm:inline">Register → Submit → Review → Participate</span><Trophy className="h-5 w-5 text-primary sm:hidden" /></div></section>

      <section className="border-y bg-muted/40"><div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 lg:px-8 lg:py-20"><div className="mb-8 flex flex-wrap items-end justify-between gap-4"><div><p className="mb-2 text-xs font-bold uppercase tracking-[0.2em] text-primary">See it in action</p><h2 className="text-3xl font-black tracking-tight">One platform, many formats.</h2></div><Link to="/workflows/events" className="text-sm font-bold text-primary hover:underline">Browse all programmes <ArrowRight className="ml-1 inline h-4 w-4" /></Link></div><div className="grid gap-5 md:grid-cols-2">{examples.map(example => <Link key={example.title} to={example.href} className="group overflow-hidden rounded-2xl border bg-card shadow-sm transition hover:-translate-y-1 hover:shadow-lg"><div className="relative h-48 overflow-hidden"><img src={example.image} alt="" className="h-full w-full object-cover transition duration-500 group-hover:scale-105" /><div className="absolute inset-0 bg-gradient-to-t from-[#101b35]/85 to-transparent" /><span className="absolute bottom-4 left-5 rounded-full bg-white/90 px-3 py-1 text-xs font-bold text-foreground">{example.label}</span></div><div className="p-5"><h3 className="text-xl font-black">{example.title}</h3><p className="mt-2 text-sm leading-6 text-muted-foreground">{example.detail}</p><span className="mt-4 inline-flex items-center text-sm font-bold text-primary">View example <ArrowRight className="ml-2 h-4 w-4" /></span></div></Link>)}</div></div></section>

      <section className="border-y bg-card"><div className="mx-auto max-w-6xl px-4 py-16 sm:px-6 lg:px-8 lg:py-20"><div className="grid gap-5 sm:grid-cols-2">{capabilities.map(({ icon: Icon, title, description }) => <div key={title} className="flex gap-4 rounded-2xl border bg-card p-5"><span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-[#101b35] text-white"><Icon className="h-5 w-5" /></span><div><h3 className="font-black">{title}</h3><p className="mt-1 text-sm leading-6 text-muted-foreground">{description}</p></div></div>)}</div></div></section>

      <section className="bg-[#101b35] px-4 py-16 text-center text-white sm:px-6 lg:py-20"><div className="mx-auto max-w-2xl"><p className="text-xs font-bold uppercase tracking-[0.22em] text-primary">A calmer way to run programmes</p><h2 className="mt-3 text-3xl font-black sm:text-4xl">Build the process once. Reuse it everywhere.</h2><p className="mt-4 leading-7 text-white/70">SportPass Workflows gives organisers a repeatable way to manage structured participation — from community events to competitive seasons.</p><div className="mt-7 flex flex-wrap justify-center gap-3"><Button asChild size="lg" className="rounded-lg bg-primary font-bold text-primary-foreground hover:bg-primary/90"><Link to="/workflows/events">Explore programmes <ArrowRight className="ml-2 h-4 w-4" /></Link></Button><Button asChild size="lg" variant="outline" className="rounded-lg border-white/25 bg-white/5 font-bold text-white hover:bg-white/15 hover:text-white"><Link to="/organizers">Talk to us</Link></Button></div></div></section>
    </div>
  </Layout>
);

export default Workflows;
