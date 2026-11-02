import { useState, type FormEvent } from "react";
import { ArrowLeft, ArrowRight, CheckCircle2, ChevronDown, LockKeyhole, WandSparkles } from "lucide-react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { WorkflowPublicLayout as Layout } from "@/components/WorkflowPublicLayout";
import { Button } from "@/components/ui/button";
import { writeRegistration } from "@/lib/workflowDemoStore";

const sections = [
  { title: "Team details", hint: "Tell us about your team and institution.", fields: [
    ["category", "Category", "select", true], ["team", "Team name", "text", true],
    ["college", "College / university", "text", true], ["city", "City", "text", true], ["state", "State", "text", true],
  ] },
  { title: "Team Captain", hint: "The Captain is the primary point of contact for FFS India updates.", fields: [
    ["captainName", "Captain name", "text", true], ["captainEmail", "Captain email", "email", true], ["captainPhone", "Captain phone", "tel", false],
  ] },
  { title: "Team Manager", hint: "The Manager is the secondary point of contact for event communication.", fields: [
    ["managerName", "Manager name", "text", true], ["managerEmail", "Manager email", "email", true], ["managerPhone", "Manager phone", "tel", true],
  ] },
  { title: "Faculty Advisor", hint: "Add the faculty member supporting the team’s project management.", fields: [
    ["advisorName", "Advisor name", "text", true], ["advisorEmail", "Advisor email", "email", true], ["advisorPhone", "Advisor phone", "tel", true],
  ] },
  { title: "Team communication", hint: "Individual members will register separately as scheduled.", fields: [
    ["teamEmail", "Official team email", "email", true], ["instagram", "Team Instagram URL", "url", true], ["members", "Total team members", "number", true],
  ] },
  { title: "Billing information", hint: "Check these details carefully. The organiser does not permit later invoice changes.", fields: [
    ["billingName", "Billing authority / invoice name", "text", false], ["billingAddress", "Billing address, city, state & pincode", "textarea", false], ["gst", "College / university GST number", "text", false],
  ] },
] as const;

const inputClass = "mt-2 block w-full rounded-lg border border-input bg-white px-3.5 py-3 text-sm text-foreground outline-none transition focus:border-primary focus:ring-2 focus:ring-orange-100";
export default function FFSRegistrationForm() {
  const { eventId = "ffs-india-2026" } = useParams();
  const navigate = useNavigate();
  const programmeLabel = eventId === "ffs-india-2026" ? "FFS India · Season 7" : eventId.replaceAll("-", " ").replace(/\b\w/g, character => character.toUpperCase());
  const [values, setValues] = useState<Record<string, string>>({});
  const [stage, setStage] = useState<"edit" | "review" | "account" | "done">("edit");
  const [accepted, setAccepted] = useState(false);
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const change = (name: string, value: string) => setValues(previous => ({ ...previous, [name]: value }));
  const fillDemoData = () => {
    setValues({
      category: "Electric", team: "Apex E-Motorsports", college: "Kumaraguru College of Technology", city: "Coimbatore", state: "Tamil Nadu",
      captainName: "Aarav Menon", captainEmail: "aarav@apexemotorsports.in", captainPhone: "+91 98765 43210",
      managerName: "Ishita Rao", managerEmail: "ishita@apexemotorsports.in", managerPhone: "+91 98765 43211",
      advisorName: "Dr. R. Kannan", advisorEmail: "kannan@kct.ac.in", advisorPhone: "+91 98765 43212",
      teamEmail: "team@apexemotorsports.in", instagram: "https://instagram.com/apexemotorsports", members: "25",
      billingName: "Kumaraguru College of Technology", billingAddress: "Athipalayam Road, Chinnavedampatti, Coimbatore, Tamil Nadu 641049", gst: "33AAAAA0000A1Z5",
    });
    setPassword("DemoPass@2026");
    setConfirmPassword("DemoPass@2026");
    setAccepted(true);
  };
  const review = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setStage("review");
    window.scrollTo({ top: 0, behavior: "smooth" });
  };
  const createAccount = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    writeRegistration(values);
    sessionStorage.setItem("sportpass_ffs_demo_authenticated", "true");
    setStage("done");
    window.scrollTo({ top: 0, behavior: "smooth" });
  };
  const completed = sections.filter(section => section.fields.filter(field => field[3]).every(field => values[field[0]]?.trim())).length;

  if (eventId !== "ffs-india-2026") {
    return <Layout hideSupportButton><main className="mx-auto max-w-3xl px-4 py-16 text-center sm:px-6"><p className="text-xs font-bold uppercase tracking-[.18em] text-orange-700">{programmeLabel}</p><h1 className="mt-3 text-3xl font-bold tracking-tight">Registration details are being prepared</h1><p className="mx-auto mt-4 max-w-xl text-sm leading-7 text-muted-foreground">The organiser has not published the registration form for this programme yet. Return to the event page for the latest information.</p><Button asChild className="mt-7"><Link to={`/workflows/events/${eventId}`}>Back to event overview <ArrowLeft size={16} className="ml-2" /></Link></Button></main></Layout>;
  }

  return (
    <Layout hideSupportButton>
      <div className="min-h-screen bg-[#f5f6f8] text-foreground">
        <div className="border-b bg-white">
          <div className="mx-auto max-w-6xl px-4 py-5 sm:px-6 lg:px-8">
            <Link to={`/workflows/events/${eventId}`} className="inline-flex items-center gap-2 text-xs font-medium text-muted-foreground hover:text-orange-700"><ArrowLeft size={14} /> Event overview</Link>
            <div className="mt-4 flex flex-wrap items-end justify-between gap-4">
              <div><p className="text-[11px] font-bold uppercase tracking-[.18em] text-orange-700">{programmeLabel}</p><h1 className="mt-2 text-3xl font-bold tracking-tight">{stage === "review" ? "Review your registration" : stage === "account" ? "Create your team login" : stage === "done" ? "Registration received" : "Register your team"}</h1><p className="mt-2 text-sm text-muted-foreground">One registration for your team. Keep your contact and invoice details ready.</p></div>
              <div className="flex items-center gap-2">{stage === "edit" && <Button type="button" variant="outline" size="sm" onClick={fillDemoData} className="rounded-lg border-orange-200 text-orange-700 hover:bg-orange-50"><WandSparkles className="mr-1.5 h-4 w-4" />Fill example details</Button>}<span className="hidden rounded-full border border-orange-200 bg-orange-50 px-3 py-1 text-xs font-semibold text-orange-800 sm:inline-flex">Online registration</span></div>
            </div>
            <ol className="mt-6 flex flex-wrap gap-x-7 gap-y-3 text-xs font-semibold">
              {["Team information", "Review details", "Create login", "Confirmation"].map((name, index) => <li key={name} className={index === ["edit", "review", "account", "done"].indexOf(stage) ? "flex items-center gap-2 text-orange-700" : "flex items-center gap-2 text-slate-400"}><span className="flex h-6 w-6 items-center justify-center rounded-full border border-current">{index + 1}</span>{name}</li>)}
            </ol>
          </div>
        </div>
        <div className="mx-auto grid max-w-6xl items-start gap-6 px-4 py-7 sm:px-6 lg:grid-cols-[minmax(0,1fr)_300px] lg:px-8">
          <div>
            {stage === "done" ? (
              <div role="status" className="rounded-xl border bg-white p-8 text-center">
                <CheckCircle2 className="mx-auto h-12 w-12 text-emerald-600" />
                <h2 className="mt-4 text-xl font-bold">Your registration is ready for review</h2>
                <p className="mt-3 text-sm leading-6 text-muted-foreground">{values.team} has been added to the FFS India Season 7 workspace. The organiser will review the registration and share payment instructions with the listed contacts.</p>
                <div className="mx-auto mt-5 max-w-md rounded-lg border border-orange-200 bg-orange-50 p-4 text-left text-sm">
                  <p className="font-semibold text-orange-900">Team lead login</p>
                  <dl className="mt-3 space-y-2 text-orange-950">
                    <div className="flex justify-between gap-4"><dt className="text-orange-800">Email</dt><dd className="font-mono text-xs">{values.captainEmail}</dd></div>
                    <div className="flex justify-between gap-4"><dt className="text-orange-800">Password</dt><dd className="font-mono text-xs">{password}</dd></div>
                  </dl>
                  <p className="mt-3 text-xs text-orange-800">Use these details to open the team workspace.</p>
                </div>
                <div className="mt-6 flex flex-wrap justify-center gap-3"><Button onClick={() => navigate("/workflows/events/ffs-india-2026/participant-dashboard")}>Open team workspace <ArrowRight size={16} className="ml-2" /></Button><Button variant="outline" onClick={() => setStage("review")}>View your details</Button></div>
              </div>
            ) : stage === "review" ? (
              <div className="space-y-5">
                {sections.map(section => <section key={section.title} className="rounded-xl border bg-white p-6"><h2 className="text-lg font-bold">{section.title}</h2><dl className="mt-4 grid gap-5 sm:grid-cols-2">{section.fields.map(([name, label]: readonly [string, string, ...unknown[]]) => <div key={name} className="min-w-0"><dt className="text-xs text-muted-foreground">{label}</dt><dd className="mt-1 break-words whitespace-pre-wrap text-sm font-medium">{values[name] || "Not provided"}</dd></div>)}</dl></section>)}
                <div className="flex flex-wrap justify-between gap-3"><Button variant="outline" onClick={() => setStage("edit")}>Edit details</Button><Button onClick={() => { setStage("account"); window.scrollTo({ top: 0, behavior: "smooth" }); }}>Continue to account setup <ArrowRight size={16} className="ml-2" /></Button></div>
              </div>
            ) : stage === "account" ? (
              <form onSubmit={createAccount} className="space-y-5">
                <section className="rounded-xl border bg-white p-6 sm:p-8">
                  <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-orange-50 text-primary"><LockKeyhole size={21} /></div>
                  <h2 className="mt-5 text-xl font-bold">Create your SportPass team lead login</h2>
                  <p className="mt-2 max-w-xl text-sm leading-6 text-muted-foreground">The Captain will use this login to access the team workspace, track submissions and invite members. Manager and member accounts can be added later through invitations.</p>
                  <div className="mt-6 space-y-5">
                    <label className="block"><span className="text-xs font-semibold text-foreground">Captain email</span><input type="email" required value={values.captainEmail || ""} onChange={e => change("captainEmail", e.target.value)} className={inputClass} /><p className="mt-2 text-xs text-muted-foreground">This is the email that will receive the registration confirmation and verification link.</p></label>
                    <div className="grid gap-5 sm:grid-cols-2">
                      <label className="block"><span className="text-xs font-semibold text-foreground">Create password</span><input type="password" required minLength={8} value={password} onChange={e => setPassword(e.target.value)} className={inputClass} placeholder="At least 8 characters" /></label>
                      <label className="block"><span className="text-xs font-semibold text-foreground">Confirm password</span><input type="password" required minLength={8} value={confirmPassword} onChange={e => setConfirmPassword(e.target.value)} className={inputClass} placeholder="Re-enter password" /></label>
                    </div>
                    {password && confirmPassword && password !== confirmPassword && <p className="text-sm text-red-600">Passwords do not match.</p>}
                  </div>
                  <div className="mt-7 flex flex-wrap justify-between gap-3 border-t pt-5"><Button type="button" variant="outline" onClick={() => setStage("review")}>Back to review</Button><Button type="submit" disabled={password.length < 8 || password !== confirmPassword}>Create account and submit <ArrowRight size={16} className="ml-2" /></Button></div>
                </section>
                <div className="rounded-xl border border-blue-100 bg-blue-50 p-5 text-sm leading-6 text-blue-900"><strong>Account access:</strong> the Captain receives Team Lead access first. Manager, Faculty Advisor and member access can be added from the team workspace.</div>
              </form>
            ) : (
              <form onSubmit={review} className="space-y-5">
                <details className="rounded-xl border border-orange-200 bg-orange-50/60 p-5">
                  <summary className="cursor-pointer text-sm font-semibold">Registration guidelines <span className="ml-2 font-normal text-orange-800">Read before completing the form</span></summary>
                  <ul className="mt-4 list-disc space-y-2 pl-5 text-sm leading-6 text-muted-foreground">
                    <li>Check captain and manager details carefully; they are the event contacts.</li>
                    <li>Team members register separately according to the event schedule.</li>
                    <li>The organiser states that confirmation and payment instructions are emailed within 24 hours of registration.</li>
                    <li>Fees are paid in two instalments. Payments are non-refundable under the organiser’s guidelines.</li>
                  </ul>
                </details>
                {sections.map((section, index) => (
                  <section key={section.title} className="overflow-hidden rounded-xl border border-border bg-white">
                    <div className="flex gap-3 border-b border-slate-100 px-5 py-5 sm:px-6">
                      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-muted text-xs font-bold text-muted-foreground">0{index + 1}</span>
                      <div><h2 className="text-base font-bold">{section.title}</h2><p className="mt-1 text-xs leading-5 text-muted-foreground">{section.hint}</p></div>
                    </div>
                    <div className="grid gap-x-5 gap-y-5 p-5 sm:grid-cols-2 sm:p-6">
                      {section.fields.map(([name, label, type, required]) => (
                        <label key={name} className={["college", "billingAddress", "billingName"].includes(name) ? "block sm:col-span-2" : "block"}>
                          <span className="text-xs font-semibold text-foreground">{label}{required ? <span className="ml-1 text-primary">*</span> : <span className="ml-1 font-normal text-slate-400">(optional)</span>}</span>
                          {type === "select" ? <div className="relative"><select name={name} required={required} value={values[name] || ""} onChange={e => change(name, e.target.value)} className={inputClass + " appearance-none pr-10"}><option value="">Choose a category</option><option>Combustion</option><option>Electric</option></select><ChevronDown size={16} className="pointer-events-none absolute right-3 top-4 text-slate-400" /></div>
                            : type === "textarea" ? <textarea name={name} rows={3} value={values[name] || ""} onChange={e => change(name, e.target.value)} className={inputClass} />
                            : <input name={name} type={type} required={required} min={type === "number" ? 1 : undefined} step={type === "number" ? 1 : undefined} value={values[name] || ""} onChange={e => change(name, e.target.value)} placeholder={type === "url" ? "https://instagram.com/yourteam" : type === "tel" ? "+91" : undefined} className={inputClass} />}
                          {name === "members" && <p className="mt-2 text-xs leading-5 text-muted-foreground">Base fee includes 25 members. Additional members cost ₹2,500 each.</p>}
                          {name === "teamEmail" && <p className="mt-2 text-xs leading-5 text-muted-foreground">Use your official team inbox for event communication.</p>}
                        </label>
                      ))}
                    </div>
                  </section>
                ))}
                <div className="rounded-xl border bg-white p-5 sm:p-6">
                  <label className="flex items-start gap-3 text-sm leading-6 text-muted-foreground"><input type="checkbox" required checked={accepted} onChange={e => setAccepted(e.target.checked)} className="mt-1 h-4 w-4 shrink-0 accent-orange-600" /><span>I have checked the contact and billing details and read the registration guidelines, including the non-refundable payment policy.</span></label>
                  <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t pt-5"><span className="text-xs text-muted-foreground">Fields marked * are required.</span><Button type="submit" className="h-11 rounded-lg px-6">Review registration <ArrowRight className="ml-2 h-4 w-4" /></Button></div>
                </div>
              </form>
            )}
          </div>
          <aside className="space-y-4 lg:sticky lg:top-24">
            <div className="overflow-hidden rounded-xl border bg-white">
              <div className="bg-[#101b35] px-5 py-6 text-white"><p className="text-[10px] font-semibold uppercase tracking-[.16em] text-white/60">Standard registration</p><p className="mt-3 text-3xl font-bold">₹55,000 <span className="text-xs font-normal text-white/60">+ 18% GST</span></p><p className="mt-2 text-xs text-white/70">Includes 25 team members</p></div>
              <div className="space-y-4 p-5 text-sm">
                <div className="flex justify-between"><span className="text-muted-foreground">Including GST</span><strong>₹64,900</strong></div>
                <div className="flex justify-between"><span className="text-muted-foreground">Payment schedule</span><span className="font-semibold">2 instalments</span></div>
                <div className="border-t pt-4"><p className="text-xs font-semibold">Additional members</p><p className="mt-1 text-xs leading-5 text-muted-foreground">₹2,500 per member. Applicable tax and instalment amounts will be confirmed by the organiser.</p></div>
                <div className="rounded-lg bg-muted/30 p-3"><p className="text-xs font-semibold text-muted-foreground">Early bird · Closed</p><p className="mt-1 text-xs leading-5 text-muted-foreground">₹48,000 + 18% GST<br />Offer ended 30 January 2026.</p></div>
              </div>
            </div>
            <div className="rounded-xl border bg-white p-5"><p className="text-xs font-semibold">Required details completed</p><div className="mt-3 flex gap-1.5" aria-label={completed + " of " + sections.length + " sections completed"}>{sections.map((_, index) => <span key={index} className={"h-1.5 flex-1 rounded-full " + (index < completed ? "bg-primary" : "bg-muted")} />)}</div><p className="mt-2 text-xs text-muted-foreground">{completed} of {sections.length} sections</p></div>
            <p className="px-1 text-xs leading-5 text-muted-foreground">Payment instructions are shared after registration review. The registration fee is not collected on this page.</p>
          </aside>
        </div>
      </div>
    </Layout>
  );
}
