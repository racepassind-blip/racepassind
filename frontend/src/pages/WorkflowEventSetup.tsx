import { Button } from "@/components/ui/button";

export type EventSetup = {
  fields: Record<string, string>;
  phases: Array<{ name: string; instructions: string; opens: string; deadline: string; types: string; maxSize: string; resubmissions: string }>;
  instalments: Array<{ name: string; amount: string; due: string }>;
};
export const defaultSetup = (): EventSetup => ({
  fields: { timezone: "Asia/Kolkata", template: "FFS team registration", captain: "Required", manager: "Required", advisor: "Required", payments: "Disabled", registrationStatus: "Not open" },
  phases: [], instalments: [],
});
const input = "mt-2 w-full rounded-lg border bg-white px-3 py-2.5 text-sm";
type Field = [string, string, string, string[]?];
export default function WorkflowEventSetup({ value, onChange }: { value: EventSetup; onChange: (value: EventSetup) => void }) {
  const set = (key: string, text: string) => onChange({ ...value, fields: { ...value.fields, [key]: text } });
  const field = ([key, label, type, options]: Field) => <label key={key} className="block text-xs font-medium">{label}{options ? <select className={input} value={value.fields[key] || options[0]} onChange={e => set(key, e.target.value)}>{options.map(option => <option key={option}>{option}</option>)}</select> : type === "textarea" ? <textarea rows={3} className={input} value={value.fields[key] || ""} onChange={e => set(key, e.target.value)} /> : <input type={type} min={type === "number" ? 0 : undefined} step={type === "number" ? "any" : undefined} className={input} value={value.fields[key] || ""} onChange={e => set(key, e.target.value)} />}</label>;
  const groups: Array<{ title: string; fields: Field[] }> = [
    { title: "Branding & organiser details", fields: [
      ["edition","Season / edition","text"],["logo","Logo URL","url"],["cover","Cover image URL","url"],
      ["endDate","Event end date","date"],["timezone","Timezone","text"],["contactName","Organiser contact name","text"],
      ["contactEmail","Contact email","email"],["contactPhone","Contact phone","tel"],
    ]},
    { title: "Registration & team rules", fields: [
      ["registrationOpen","Registration opens","datetime-local"],["registrationClose","Registration closes","datetime-local"],
      ["registrationStatus","Registration status","select",["Not open","Open","Closed"]],
      ["teamLimit","Maximum teams","number"],["categories","Vehicle categories (comma separated)","text"],
      ["minMembers","Minimum team members","number"],["maxMembers","Maximum team members","number"],
      ["captain","Captain","select",["Required","Optional"]],["manager","Manager","select",["Required","Optional"]],
      ["advisor","Faculty advisor","select",["Required","Optional"]],
      ["template","Custom registration form template","select",["FFS team registration","FKDC team registration","FMAE Baja team registration","Custom — to be configured"]],
    ]},
  ];
  return <div className="mt-7 space-y-5 border-t pt-6">
    {groups.map(group => <details key={group.title} open className="rounded-xl border p-5"><summary className="cursor-pointer font-semibold">{group.title}</summary><div className="mt-5 grid gap-5 sm:grid-cols-2">{group.fields.map(field)}</div></details>)}
    <details open className="rounded-xl border p-5"><summary className="cursor-pointer font-semibold">Submission phases & deadlines</summary><p className="mt-2 text-xs text-muted-foreground">Each phase becomes a deliverable in the team workspace. Dates use the event timezone.</p>
      {value.phases.map((phase,index) => <div key={index} className="mt-4 rounded-lg bg-muted/30 p-4"><div className="flex justify-between"><h3 className="text-sm font-semibold">Phase {index + 1}</h3><button type="button" className="text-xs text-rose-700" onClick={() => onChange({ ...value, phases: value.phases.filter((_,i) => i !== index) })}>Remove phase</button></div><div className="mt-3 grid gap-4 sm:grid-cols-2">
        {([["name","Phase name","text"],["instructions","Instructions","text"],["opens","Opens","datetime-local"],["deadline","Deadline","datetime-local"],["types","Allowed file extensions (e.g. pdf, xlsx)","text"],["maxSize","Maximum file size (MB)","number"]] as const).map(([key,label,type]) => <label key={key} className="text-xs">{label}<input className={input} type={type} min={type === "number" ? 1 : undefined} value={phase[key]} onChange={e => onChange({ ...value, phases: value.phases.map((item,i) => i === index ? { ...item, [key]: e.target.value } : item) })} /></label>)}
        <label className="text-xs">Resubmission policy<select className={input} value={phase.resubmissions} onChange={e => onChange({ ...value, phases: value.phases.map((item,i) => i === index ? { ...item, resubmissions: e.target.value } : item) })}><option>Until deadline</option><option>Only when changes requested</option><option>Not allowed</option></select></label>
      </div></div>)}
      <Button type="button" variant="outline" className="mt-4" onClick={() => onChange({ ...value, phases: [...value.phases, { name: "", instructions: "", opens: "", deadline: "", types: "pdf, xlsx", maxSize: "25", resubmissions: "Until deadline" }] })}>+ Add submission phase</Button>
    </details>
    <details open className="rounded-xl border p-5"><summary className="cursor-pointer font-semibold">Payments</summary><div className="mt-5 grid gap-5 sm:grid-cols-2">{field(["payments","Collect registration payments","select",["Disabled","Enabled"]])}</div>
      {value.fields.payments === "Enabled" && <><div className="mt-5 grid gap-5 sm:grid-cols-2">{([
        ["method","Payment method","select",["UPI","Cashfree","UPI & Cashfree"]],
        ["collectWhen","When to collect","select",["After registration approval","During registration","At a submission phase"]],
        ["baseFee","Base team fee (INR)","number"],["tax","Tax rate (%)","number"],["includedMembers","Members included in fee","number"],
        ["extraMemberFee","Additional member fee (INR)","number"],["earlyFee","Early bird fee (INR)","number"],["earlyUntil","Early bird ends","date"],
        ["refundPolicy","Refund policy","textarea"],
      ] as Field[]).map(field)}</div>
      {value.instalments.map((item,index) => <div key={index} className="mt-4 rounded-lg bg-muted/30 p-4"><div className="grid gap-3 sm:grid-cols-3">{([["name","Instalment name","text"],["amount","Amount (INR)","number"],["due","Due date","date"]] as const).map(([key,label,type]) => <label key={key} className="text-xs">{label}<input className={input} type={type} min={0} value={item[key]} onChange={e => onChange({ ...value, instalments: value.instalments.map((entry,i) => i === index ? { ...entry, [key]: e.target.value } : entry) })} /></label>)}</div><button type="button" className="mt-3 text-xs text-rose-700" onClick={() => onChange({ ...value, instalments: value.instalments.filter((_,i) => i !== index) })}>Remove instalment</button></div>)}
      <Button type="button" variant="outline" className="mt-4" onClick={() => onChange({ ...value, instalments: [...value.instalments, { name: "Instalment " + (value.instalments.length + 1), amount: "", due: "" }] })}>+ Add instalment</Button></>}
      <p className="mt-3 text-xs text-muted-foreground">Payment collection can be enabled after the event requirements are confirmed.</p>
    </details>
    <details open className="rounded-xl border p-5"><summary className="cursor-pointer font-semibold">Documents & guidelines</summary><div className="mt-5 grid gap-5 sm:grid-cols-2">{([
      ["rulebook","Rulebook URL","url"],["templates","Submission template URL","url"],["guidelines","Registration guidelines","textarea"],
    ] as Field[]).map(field)}</div></details>
  </div>;
}
