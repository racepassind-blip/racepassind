import { useId, useState } from "react";
import { Input } from "@/components/ui/input";
import { ArrowDown, Check, ChevronDown, Compass } from "lucide-react";
import { ageOnDate, hasAgeRule, matchingAgeCategories, type AgeCategoryRule } from "@/lib/age-categories";

export function AgeCategoryHelper({ eventDate, categories }: { eventDate: string; categories: AgeCategoryRule[] }) {
  const id = useId();
  const [dob, setDob] = useState("");
  const [isOpen, setIsOpen] = useState(false);
  const rules = categories.filter(hasAgeRule).filter((category, index, all) => all.findIndex((other) => (other.categoryId ?? other.name) === (category.categoryId ?? category.name)) === index);
  if (!rules.length) return null;
  const age = ageOnDate(dob, eventDate);
  const matches = matchingAgeCategories(dob, eventDate, rules);
  const dateLabel = new Date(`${eventDate}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  return <section aria-labelledby={`${id}-title`} className="min-w-0 overflow-hidden rounded-2xl border border-sky-200 bg-card shadow-sm dark:border-sky-900">
    <button type="button" aria-expanded={isOpen} aria-controls={`${id}-content`} onClick={() => setIsOpen((open) => !open)} className="flex w-full items-center gap-3 bg-gradient-to-br from-sky-50 to-background p-4 text-left transition-colors hover:bg-sky-100/70 sm:p-5 dark:from-sky-950/40 dark:hover:bg-sky-950/60">
      <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl border border-sky-200/70 bg-background text-sky-700 dark:border-sky-800 dark:text-sky-300"><Compass aria-hidden="true" className="h-5 w-5" /></span>
      <div className="min-w-0 flex-1">
        <p className="mb-1 text-[10px] font-bold uppercase tracking-[0.16em] text-sky-700 dark:text-sky-300">Category finder</p>
        <h3 id={`${id}-title`} className="text-base font-bold tracking-tight">Find your age category</h3>
        <p className="mt-1 text-xs leading-5 text-muted-foreground">{isOpen ? `Your age on ${dateLabel} determines your matches.` : "Enter DOB to see the right entry."}</p>
      </div>
      <ChevronDown aria-hidden="true" className={`h-5 w-5 shrink-0 text-muted-foreground transition-transform ${isOpen ? "rotate-180" : ""}`} />
    </button>
    {isOpen && <div id={`${id}-content`} className="border-t border-sky-100 p-4 pt-4 sm:p-5 dark:border-sky-900">
      <label htmlFor={id} className="mb-2 block text-xs font-semibold">Participant’s date of birth</label>
      <Input id={id} type="date" value={dob} onChange={(e) => setDob(e.target.value)} aria-describedby={`${id}-title`} className="h-12 w-full min-w-0 max-w-full rounded-xl bg-background px-3 text-base shadow-sm" />
      <div role="status" aria-live="polite" aria-atomic="true">
        {dob && (age === null ? <p className="mt-3 text-sm text-destructive">Enter a valid date of birth that is not in the future.</p> : <div className="mt-4 space-y-4">
          <div className="flex items-center justify-between gap-3 border-b pb-4">
            <div><p className="text-xs font-medium text-muted-foreground">Age on event day</p><p className="mt-1 text-xs text-muted-foreground">{dateLabel}</p></div>
            <p className="flex shrink-0 items-baseline gap-1.5"><span className="text-3xl font-extrabold tracking-tight tabular-nums">{age}</span><span className="text-xs text-muted-foreground">years</span></p>
          </div>
          {matches.length ? <>
            <div className="flex items-center justify-between gap-2"><p className="text-xs font-semibold">{matches.length === 1 ? "Your age match" : "Your age matches"}</p><span className="text-[11px] text-muted-foreground">{matches.length} {matches.length === 1 ? "category" : "categories"}</span></div>
            <ul className="space-y-2">{matches.map((category) => <li key={category.categoryId ?? category.name} className="flex items-center gap-3 rounded-xl border border-sky-200 bg-sky-50/70 p-3 dark:border-sky-900 dark:bg-sky-950/30">
              <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-sky-700 text-white"><Check aria-hidden="true" className="h-4 w-4" /></span>
              <span className="min-w-0 break-words text-sm font-bold">{category.name}</span>
            </li>)}</ul>
            <div className="flex items-start gap-2 text-xs leading-5 text-muted-foreground"><ArrowDown aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" /><p>Choose an entry below. Other eligibility rules and availability still apply.</p></div>
          </> : <p className="rounded-xl bg-muted p-3 text-sm leading-5">No age category matches. Check your DOB or contact the organizer about other entries.</p>}
        </div>)}
      </div>
    </div>}
  </section>;
}
