import { useState } from "react";
import {
  ArrowRight,
  BarChart3,
  CalendarDays,
  CheckCircle2,
  ClipboardCheck,
  Megaphone,
  ListChecks,
  MapPin,
  Mail,
  QrCode,
  ScanLine,
  Settings2,
  Trophy,
  Users,
  WalletCards,
  Zap,
} from "lucide-react";
import { Link } from "react-router-dom";

import { Layout } from "@/components/Layout";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { createWhatsAppUrl, WHATSAPP_MESSAGES } from "@/lib/whatsapp";

interface SportFeature {
  title: string;
  description: string;
  icon: typeof Settings2;
}

type SportGroupKey = "races" | "outdoor" | "rackets" | "team" | "other";

interface SportGroup {
  key: SportGroupKey;
  label: string;
  sports: string[];
  summary: string;
  features: SportFeature[];
}

const sportGroups: SportGroup[] = [
  {
    key: "races",
    label: "Races & endurance",
    sports: ["Running", "Cycling", "Triathlon", "Swimming", "Obstacle races", "Walkathons"],
    summary: "Run race, ride, swim, obstacle, and community events with one registration-to-event-day workflow.",
    features: [
      { title: "Distances and categories", description: "Set entry options, capacities, ticket tiers, and the participant questions each format needs.", icon: Settings2 },
      { title: "Bib and participant records", description: "Keep confirmed entries searchable and use bib allocation where the sport supports it.", icon: ClipboardCheck },
      { title: "Waivers and event operations", description: "Collect acknowledgements, publish meeting details, and configure pickup points when needed.", icon: MapPin },
      { title: "Check-in and race results", description: "Run QR check-in and publish timed results for running and cycling events.", icon: Trophy },
    ],
  },
  {
    key: "outdoor",
    label: "Outdoor & rides",
    sports: ["Trekking", "Motorcycle events"],
    summary: "Manage outdoor experiences with clear routes, meeting points, rider details, waivers, and event-day communication.",
    features: [
      { title: "Route and event details", description: "Give participants one clear route, venue, schedule, and set of participation instructions.", icon: MapPin },
      { title: "Rider and trekker details", description: "Collect the information your event needs, including motorcycle make, model, and registration number.", icon: Users },
      { title: "Waivers and meeting points", description: "Collect acknowledgements and tell participants exactly where to gather or collect items.", icon: ClipboardCheck },
      { title: "QR check-in and updates", description: "Confirm arrivals and send route, timing, or event-day announcements from one workspace.", icon: QrCode },
    ],
  },
  {
    key: "rackets",
    label: "Racket tournaments",
    sports: ["Badminton", "Table tennis"],
    summary: "Run racket tournaments through player entries, courts, rounds, live scores, brackets, and approved results.",
    features: [
      { title: "Singles, doubles, and teams", description: "Create player and team categories with the right participant rosters.", icon: Users },
      { title: "Rounds and courts", description: "Configure rounds, assign courts, and schedule matches from the organizer workspace.", icon: CalendarDays },
      { title: "Live game scoring", description: "Record game scores, select winners, and follow bracket progression.", icon: ListChecks },
      { title: "Public match results", description: "Review completed matches and approve them for the public results page.", icon: Trophy },
    ],
  },
  {
    key: "team",
    label: "Team tournaments",
    sports: ["Cricket"],
    summary: "Set up cricket formats and manage team entries, player rosters, rounds, matches, and event-day arrivals.",
    features: [
      { title: "Cricket event setup", description: "Choose league or knockout format, ball type, overs, and squad size.", icon: Settings2 },
      { title: "Team entries", description: "Collect team registrations and keep player details together.", icon: Users },
      { title: "Tournament schedule", description: "Set up rounds and matches in the organizer workspace.", icon: CalendarDays },
      { title: "Event-day check-in", description: "Use QR tickets, communications, and checkpoint scans to record arrivals.", icon: QrCode },
    ],
  },
  {
    key: "other",
    label: "Other formats",
    sports: ["Other sports and activities"],
    summary: "Use the shared SportPass workflow for event formats that do not need a dedicated sport adapter.",
    features: [
      { title: "Categories and tickets", description: "Set entry options, capacity, prices, and registration questions.", icon: Settings2 },
      { title: "Participant records", description: "Review registrations, add offline entries, and export the lists your team needs.", icon: Users },
      { title: "Waivers and pickup points", description: "Add event-level acknowledgements and meeting instructions when needed.", icon: ClipboardCheck },
      { title: "QR check-in and announcements", description: "Scan confirmed tickets and keep participants informed from the event page.", icon: QrCode },
    ],
  },
];

const journeySteps = [
  { icon: Settings2, title: "Create", description: "Build the event page, categories, tickets, forms, and payment instructions." },
  { icon: ClipboardCheck, title: "Confirm", description: "Review payments and keep every participant in one searchable record." },
  { icon: ScanLine, title: "Operate", description: "Run bib allocation, communications, QR check-in, and checkpoints." },
  { icon: Trophy, title: "Publish", description: "Share race rankings or tournament results by category." },
];

const coreFeatures = [
  { icon: ClipboardCheck, title: "One registration link", description: "Participants see the event, choose a category, pay, and submit their details in one flow." },
  { icon: WalletCards, title: "Choose one payment mode per event", description: "Use admin-enabled Direct UPI with SportPass Credits or an admin-enabled Payment Gateway, with the payment status attached to every registration." },
  { icon: ClipboardCheck, title: "Waivers and pickup points", description: "Collect event-specific acknowledgements and publish meeting or pickup instructions before participants arrive." },
  { icon: Megaphone, title: "Announcements that reach everyone", description: "Publish schedule changes, venue notes, kit collection details, and event-day updates on the event page." },
  { icon: Users, title: "A usable participant list", description: "Search by name, phone, email, or registration number and export the exact view you need." },
  { icon: Mail, title: "Event communication", description: "Send confirmations and participant updates without maintaining separate contact lists." },
  { icon: QrCode, title: "Event-day tools", description: "Scan tickets, prevent duplicate check-ins, and follow participants across multiple checkpoints." },
  { icon: BarChart3, title: "Refunds, settlements, and audit history", description: "Keep refund decisions, manual transfers, Credits deductions, settlements, and admin actions traceable by event." },
  { icon: Trophy, title: "Results people can follow", description: "Publish category-specific race rankings or tournament outcomes on a clear public page." },
];

const organizerComparison = [
  {
    icon: ClipboardCheck,
    generic: "Generic form fields that do not understand the sport.",
    sportpass: "Sports-specific registration fields for categories, sizes, teammates, and event details.",
  },
  {
    icon: WalletCards,
    generic: "A static payment QR code leaves you matching amounts by hand.",
    sportpass: "Direct UPI and Payment Gateway both keep payment status tied to each registration.",
  },
  {
    icon: BarChart3,
    generic: "An Excel or Sheet response list that needs constant cleanup.",
    sportpass: "A live organizer dashboard with participant counts and operational insights.",
  },
  {
    icon: Users,
    generic: "Build singles, doubles, or team logic yourself.",
    sportpass: "Singles, doubles, and team registrations built into the event setup.",
  },
  {
    icon: Settings2,
    generic: "Separate onboarding and payment tools to configure before you can start.",
    sportpass: "One organizer workspace for registration, payments, communication, and event operations.",
  },
  {
    icon: Trophy,
    generic: "Piece together event-day updates and results after registration closes.",
    sportpass: "Announcements, QR check-in, checkpoints, and published results in one connected flow.",
  },
];

const OrganizerInfo = () => {
  const [activeGroup, setActiveGroup] = useState<SportGroupKey>("races");
  const activeGroupDetails = sportGroups.find((group) => group.key === activeGroup) ?? sportGroups[0];

  return (
    <Layout>
      <section className="relative isolate overflow-hidden bg-[#101b35] text-white">
        <div className="absolute inset-x-0 top-0 h-1 bg-gradient-to-r from-primary via-white to-[#138808]" />
        <div className="absolute -right-32 top-0 -z-10 h-96 w-96 rounded-full bg-primary/20 blur-3xl" />
        <div className="mx-auto grid max-w-7xl items-center gap-8 px-3 py-10 sm:gap-12 sm:px-6 sm:py-16 lg:grid-cols-[1fr_0.9fr] lg:px-8 lg:py-24">
          <div>
            <Badge className="border-white/20 bg-white/10 text-white hover:bg-white/10"><Zap className="mr-1.5 h-3.5 w-3.5 text-primary" /> Built for Indian sports events</Badge>
            <h1 className="mt-4 max-w-3xl text-3xl font-black leading-[1.04] tracking-tight sm:mt-6 sm:text-6xl">Run registrations, event day, and results from one place.</h1>
            <p className="mt-4 max-w-2xl text-base leading-7 text-white/75 sm:mt-6 sm:text-lg sm:leading-8">SportPass gives organizers one working record for participants, payments, check-in, and sport-specific results. Your team sees what needs attention without reconciling forms, chats, and spreadsheets.</p>
            <div className="mt-6 grid gap-2 sm:mt-8 sm:flex sm:flex-wrap sm:gap-3">
              <Button asChild size="lg" className="h-11 justify-center font-bold"><Link to="/signup?type=organizer">Create organizer account <ArrowRight className="ml-2 h-4 w-4" /></Link></Button>
              <Button asChild size="lg" variant="outline" className="h-11 justify-center border-white/25 bg-white/5 font-bold text-white hover:bg-white/10 hover:text-white"><a href={createWhatsAppUrl(WHATSAPP_MESSAGES.organizerInterest)} target="_blank" rel="noopener noreferrer">Talk to SportPass</a></Button>
            </div>
            <div className="mt-5 grid gap-2 text-sm text-white/70 sm:mt-7 sm:flex sm:flex-wrap sm:gap-x-6"><span className="flex items-center gap-2"><CheckCircle2 className="h-4 w-4 text-emerald-400" /> Direct UPI or Cashfree</span><span className="flex items-center gap-2"><CheckCircle2 className="h-4 w-4 text-emerald-400" /> Trekking-ready forms</span><span className="flex items-center gap-2"><CheckCircle2 className="h-4 w-4 text-emerald-400" /> Event-wise audit trail</span></div>
          </div>

          <div className="rounded-3xl border border-white/15 bg-white/10 p-4 shadow-2xl backdrop-blur-md sm:p-6">
            <div className="rounded-2xl bg-[#f7f8fb] p-5 text-slate-900 sm:p-6">
              <p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">One connected event record</p>
              <div className="mt-5 space-y-3">{journeySteps.map((step, index) => { const Icon = step.icon; return <div key={step.title} className="flex items-start gap-4 rounded-xl border bg-white p-4"><span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary"><Icon className="h-5 w-5" /></span><div><div className="flex items-center gap-2"><span className="text-xs font-black text-muted-foreground">0{index + 1}</span><p className="font-black">{step.title}</p></div><p className="mt-1 text-sm leading-5 text-slate-600">{step.description}</p></div></div>; })}</div>
            </div>
          </div>
        </div>
      </section>

      <section className="border-b bg-muted/30">
        <div className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8 lg:py-20">
          <div className="max-w-3xl">
            <p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">Why SportPass</p>
            <h2 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">What makes organizer life easier?</h2>
            <p className="mt-4 text-lg leading-7 text-muted-foreground">Forms collect responses. SportPass helps you run the registration, payment, participant list, event day, and results from one place.</p>
          </div>

          <div className="mt-10 grid gap-5 lg:grid-cols-2">
            <Card className="overflow-hidden">
              <div className="border-b bg-card px-6 py-5 sm:px-8">
                <p className="text-xs font-bold uppercase tracking-[0.16em] text-muted-foreground">Normal forms and generic tools</p>
                <h3 className="mt-2 text-2xl font-black">Responses you still have to organize</h3>
              </div>
              <CardContent className="divide-y p-0">
                {organizerComparison.map(({ icon: Icon, generic }) => (
                  <div key={generic} className="flex items-center gap-4 p-5 sm:p-6 lg:min-h-[6rem]">
                    <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-muted text-muted-foreground"><Icon className="h-5 w-5" /></span>
                    <p className="text-sm leading-6 text-muted-foreground">{generic}</p>
                  </div>
                ))}
              </CardContent>
            </Card>

            <Card className="overflow-hidden border-primary/30 bg-primary/5">
              <div className="border-b border-primary/20 bg-primary/10 px-6 py-5 sm:px-8">
                <p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">SportPass for organizers</p>
                <h3 className="mt-2 text-2xl font-black">A smoother way to run events</h3>
              </div>
              <CardContent className="divide-y divide-primary/15 p-0">
                {organizerComparison.map(({ icon: Icon, sportpass }) => (
                  <div key={sportpass} className="flex items-center gap-4 p-5 sm:p-6 lg:min-h-[6rem]">
                    <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/15 text-primary"><Icon className="h-5 w-5" /></span>
                    <p className="text-sm font-semibold leading-6">{sportpass}</p>
                  </div>
                ))}
              </CardContent>
            </Card>
          </div>
        </div>
      </section>

      <section className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8 lg:py-20">
        <div className="max-w-3xl"><p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">What your team gets</p><h2 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">Everything participants need before event day.</h2><p className="mt-4 text-lg leading-7 text-muted-foreground">Keep registration, important updates, and arrival instructions together on the event page.</p></div>
        <div id="organizer-features" className="mt-10 grid gap-5 md:grid-cols-2 lg:grid-cols-3">{coreFeatures.map((feature) => { const Icon = feature.icon; return <Card key={feature.title}><CardContent className="p-6"><span className="flex h-11 w-11 items-center justify-center rounded-xl bg-primary/10 text-primary"><Icon className="h-5 w-5" /></span><h3 className="mt-5 font-black">{feature.title}</h3><p className="mt-2 text-sm leading-6 text-muted-foreground">{feature.description}</p></CardContent></Card>; })}</div>
      </section>

      <section className="border-y bg-muted/40">
        <div className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8 lg:py-20">
          <div className="max-w-3xl"><p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">Built around the sport</p><h2 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">See what you can run today.</h2><p className="mt-4 text-lg leading-7 text-muted-foreground">Run races, rides, treks, tournaments, motorcycle events, and community formats with the same registration-to-event-day workflow. Advanced tools are available on paid events.</p></div>
          <div className="mt-8 flex gap-1 overflow-x-auto rounded-xl border bg-card p-1.5" role="tablist" aria-label="Sport capability groups">{sportGroups.map((group) => <button key={group.key} type="button" role="tab" aria-selected={activeGroup === group.key} onClick={() => setActiveGroup(group.key)} className={`whitespace-nowrap rounded-lg px-4 py-2.5 text-sm font-bold transition-colors ${activeGroup === group.key ? "bg-primary text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-muted hover:text-foreground"}`}>{group.label}</button>)}</div>
          <div className="mt-5 overflow-hidden rounded-2xl border bg-card shadow-sm"><div className="border-b p-6 sm:p-8"><Badge variant="outline">Included formats</Badge><h3 className="mt-3 text-2xl font-black">{activeGroupDetails.label}</h3><div className="mt-3 flex flex-wrap gap-2">{activeGroupDetails.sports.map((sport) => <Badge key={sport} variant="secondary">{sport}</Badge>)}</div><p className="mt-4 max-w-3xl text-muted-foreground">{activeGroupDetails.summary}</p></div><div className="grid gap-px bg-border md:grid-cols-2">{activeGroupDetails.features.map((feature) => { const Icon = feature.icon; return <div key={feature.title} className="flex gap-4 bg-card p-6"><span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary"><Icon className="h-5 w-5" /></span><div><p className="font-black">{feature.title}</p><p className="mt-1 text-sm leading-6 text-muted-foreground">{feature.description}</p></div></div>; })}</div></div>
        </div>
      </section>

      <section className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8 lg:py-20">
        <Card className="overflow-hidden border-primary/20 bg-primary/5"><CardContent className="flex flex-col gap-6 p-6 sm:p-8 lg:flex-row lg:items-center lg:justify-between"><div><p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">Race merchandise</p><h2 className="mt-2 text-3xl font-black tracking-tight">Sell jerseys, kits, and race-day essentials.</h2><p className="mt-3 max-w-2xl leading-7 text-muted-foreground">Create a branded storefront, manage product options and stock, collect UPI payments, and review every order from your organizer workspace.</p></div><Button asChild size="lg" className="shrink-0 font-bold"><Link to="/signup?type=organizer">Sell your merchandise <ArrowRight className="ml-2 h-4 w-4" /></Link></Button></CardContent></Card>
      </section>

      <section className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8 lg:py-20">
        <div className="grid gap-8 lg:grid-cols-[0.85fr_1.15fr] lg:items-start">
          <div><p className="text-sm font-bold uppercase tracking-[0.18em] text-primary">Payment options</p><h2 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">Choose the payment flow that fits your event.</h2><p className="mt-4 leading-7 text-muted-foreground">Choose Direct UPI with SportPass Credits or a Payment Gateway. Both link payment status to each registration and keep your records clear.</p><div className="mt-6 flex flex-wrap gap-2"><Badge variant="secondary">Direct UPI + Credits</Badge><Badge variant="secondary">Payment Gateway</Badge><Badge variant="secondary">Full transaction history</Badge></div></div>
          <Card className="overflow-hidden"><CardContent className="p-0"><div className="bg-[#101b35] p-6 text-white sm:p-8"><p className="text-sm font-bold uppercase tracking-[0.16em] text-white/60">Standard SportPass fee</p><div className="mt-3 flex items-end gap-2"><span className="text-5xl font-black">4%</span><span className="pb-1 text-white/70">per paid registration</span></div></div><div className="grid gap-px bg-border sm:grid-cols-3"><div className="bg-card p-5"><p className="text-xs font-bold uppercase tracking-wide text-muted-foreground">Minimum</p><p className="mt-2 text-2xl font-black">₹20</p></div><div className="bg-card p-5"><p className="text-xs font-bold uppercase tracking-wide text-muted-foreground">Maximum</p><p className="mt-2 text-2xl font-black">₹60</p></div><div className="bg-card p-5"><p className="text-xs font-bold uppercase tracking-wide text-muted-foreground">Free registration</p><p className="mt-2 text-2xl font-black">₹0</p></div></div></CardContent></Card>
        </div>
      </section>

      <section className="relative overflow-hidden bg-[#101b35] px-4 py-16 text-white sm:px-6 lg:py-20">
        <div className="absolute inset-x-0 top-0 h-1 bg-gradient-to-r from-primary via-white to-[#138808]" />
        <div className="mx-auto flex max-w-5xl flex-col gap-7 lg:flex-row lg:items-center lg:justify-between"><div><h2 className="text-3xl font-black tracking-tight sm:text-4xl">Ready to set up your event?</h2><p className="mt-3 max-w-2xl text-white/70">Create an organizer account to start. For associations, leagues, and custom workflows, talk to the SportPass team.</p></div><div className="flex shrink-0 flex-wrap gap-3"><Button asChild size="lg" className="font-bold"><Link to="/signup?type=organizer">Get started <ArrowRight className="ml-2 h-4 w-4" /></Link></Button><Button asChild size="lg" variant="outline" className="border-white/25 bg-white/5 font-bold text-white hover:bg-white/10 hover:text-white"><a href="mailto:sportpassind@gmail.com">sportpassind@gmail.com</a></Button></div></div>
      </section>
    </Layout>
  );
};

export default OrganizerInfo;
