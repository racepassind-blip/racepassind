import { useEffect, useMemo, useState, type DragEvent } from "react";
import { useParams } from "react-router-dom";
import { ArrowDown, ArrowUp, Copy, Download, GripVertical, Info, Loader2, Play, Printer, RefreshCw, Save, WandSparkles } from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { OrganizerDashboardLayout } from "@/components/OrganizerDashboardLayout";
import { EventFeatureDisabled } from "@/components/EventFeatureDisabled";
import { useFreeEventLock } from "@/hooks/useFreeEventLock";
import { usePublishStartList, useSaveStartListDraft, useStartList, type StartListEntry, type StartListGroup, type StartListSortDirection, type StartListSortField, type StartListSortRule } from "@/hooks/useAllocations";
import { downloadApiFile } from "@/lib/api";
import { buildStartListPrintDocument } from "@/lib/start-list-print";

export { buildStartListPrintDocument } from "@/lib/start-list-print";

const ruleOptions: Array<{ value: StartListSortField; label: string }> = [
  { value: "category", label: "Category" },
  { value: "gender", label: "Gender" },
  { value: "age", label: "Age" },
  { value: "registration_date", label: "Registration date" },
  { value: "bib", label: "Bib number" },
  { value: "name", label: "Participant name" },
];

function compareEntryValues(left: StartListEntry, right: StartListEntry, field: StartListSortField, direction: StartListSortDirection): number {
  const raw = (entry: StartListEntry): string | number | null => {
    if (field === "gender") return entry.gender?.toLocaleLowerCase() ?? null;
    if (field === "age") return entry.age ?? null;
    if (field === "bib") return entry.bibNumber ?? null;
    if (field === "registration_date") return entry.registeredAt ?? null;
    if (field === "category") return entry.categoryName?.toLocaleLowerCase() ?? "general admission";
    return entry.participantName.toLocaleLowerCase();
  };
  const a = raw(left);
  const b = raw(right);
  if (a == null || a === "") return b == null || b === "" ? 0 : 1;
  if (b == null || b === "") return -1;
  if (a === b) return 0;
  const result = a < b ? -1 : 1;
  return direction === "desc" ? -result : result;
}

export function sortEntries(entries: StartListEntry[], rules: StartListSortRule[]): StartListEntry[] {
  const result = [...entries];
  result.sort((a, b) => {
    for (const rule of rules) {
      const compared = compareEntryValues(a, b, rule.field, rule.direction);
      if (compared !== 0) return compared;
    }
    return a.position - b.position || a.registrationId.localeCompare(b.registrationId);
  });
  return result.map((entry, index) => ({ ...entry, position: index + 1 }));
}

function renumberGroups(groups: StartListGroup[]): StartListGroup[] {
  return groups.map((group, index) => ({ ...group, position: index + 1 }));
}

export function reorderGroupEntries(entries: StartListEntry[], groupId: string, sourceId: string, targetId: string): StartListEntry[] {
  if (sourceId === targetId) return entries;
  const groupEntries = entries.filter((entry) => entry.groupId === groupId).sort((left, right) => left.position - right.position);
  const sourceIndex = groupEntries.findIndex((entry) => entry.registrationId === sourceId);
  const targetIndex = groupEntries.findIndex((entry) => entry.registrationId === targetId);
  if (sourceIndex < 0 || targetIndex < 0) return entries;
  const nextGroupEntries = [...groupEntries];
  const [moved] = nextGroupEntries.splice(sourceIndex, 1);
  nextGroupEntries.splice(targetIndex, 0, moved);
  const byId = new Map(nextGroupEntries.map((entry, index) => [entry.registrationId, { ...entry, position: index + 1 }]));
  return entries.map((entry) => byId.get(entry.registrationId) ?? entry);
}

const OrganizerEventStartList = () => {
  const { eventId } = useParams();
  const { data: dashboard, locked } = useFreeEventLock(eventId);
  const { data, isLoading, isError, error, refetch } = useStartList(eventId || "");
  const saveDraft = useSaveStartListDraft(eventId || "");
  const publish = usePublishStartList(eventId || "");
  const [groups, setGroups] = useState<StartListGroup[]>([]);
  const [entries, setEntries] = useState<StartListEntry[]>([]);
  const [rules, setRules] = useState<StartListSortRule[]>([]);
  const [dirty, setDirty] = useState(false);
  const [draggedId, setDraggedId] = useState<string | null>(null);
  const [dragOverId, setDragOverId] = useState<string | null>(null);

  useEffect(() => {
    if (!data?.draft || dirty) return;
    setGroups(data.draft.groups);
    setEntries(data.draft.entries);
    setRules(data.draft.sortRules);
  }, [data?.draft, dirty]);

  const entriesByGroup = useMemo(() => {
    const map = new Map<string, StartListEntry[]>();
    groups.forEach((group) => map.set(group.id, []));
    entries.forEach((entry) => map.set(entry.groupId, [...(map.get(entry.groupId) ?? []), entry]));
    map.forEach((groupEntries, groupId) => map.set(groupId, [...groupEntries].sort((a, b) => a.position - b.position)));
    return map;
  }, [entries, groups]);

  if (locked) {
    return <OrganizerDashboardLayout eventId={eventId}><EventFeatureDisabled eventId={eventId || ""} feature="bibNumbersEnabled" operationalFeatures={dashboard?.event.operationalFeatures} /></OrganizerDashboardLayout>;
  }
  if (isLoading || !dashboard) {
    return <OrganizerDashboardLayout eventId={eventId}><div className="px-4 py-20 text-center text-sm text-muted-foreground">Loading start list…</div></OrganizerDashboardLayout>;
  }
  if (isError || !data) {
    return <OrganizerDashboardLayout eventId={eventId}><div className="mx-auto max-w-3xl px-4 py-20 text-center"><p className="text-sm text-muted-foreground">Could not load the start list. Check your connection and try again.</p>{error instanceof Error && <p className="mt-2 text-xs text-muted-foreground">{error.message}</p>}<Button className="mt-4" variant="outline" onClick={() => void refetch()}><RefreshCw className="mr-2 h-4 w-4" /> Retry</Button></div></OrganizerDashboardLayout>;
  }

  const event = dashboard.event;
  const statusLabel = data.status === "needs_republish" ? "Needs republish" : data.status === "published" ? "Published" : data.status === "draft" ? "Draft" : "Not started";
  const location = [event.location?.name, event.location?.address, event.location?.city, event.location?.state, event.location?.country].filter((value): value is string => Boolean(value?.trim())).filter((value, index, values) => values.indexOf(value) === index).join(", ");

  const updateRule = (index: number, field: StartListSortField | "none") => {
    const next = rules.filter((_, ruleIndex) => ruleIndex !== index);
    if (field !== "none" && !next.some((rule) => rule.field === field)) next.splice(index, 0, { field, direction: "asc" });
    setRules(next.slice(0, 6));
    setDirty(true);
  };

  const updateDirection = (index: number, direction: StartListSortDirection) => {
    setRules((current) => current.map((rule, ruleIndex) => ruleIndex === index ? { ...rule, direction } : rule));
    setDirty(true);
  };

  const applyRules = () => {
    const categoryRule = rules.find((rule) => rule.field === "category");
    const orderedGroups = categoryRule
      ? [...groups].sort((left, right) => {
        const result = left.label.localeCompare(right.label, undefined, { sensitivity: "base" });
        return categoryRule.direction === "desc" ? -result : result;
      })
      : groups;
    setGroups(renumberGroups(orderedGroups));
    setEntries(orderedGroups.flatMap((group) => sortEntries(entriesByGroup.get(group.id) ?? [], rules)));
    setDirty(true);
    toast.success("Start-list order regenerated. Review it before saving.");
  };

  const moveGroup = (groupId: string, offset: -1 | 1) => {
    const index = groups.findIndex((group) => group.id === groupId);
    const target = index + offset;
    if (index < 0 || target < 0 || target >= groups.length) return;
    const next = [...groups];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    setGroups(renumberGroups(next));
    setDirty(true);
  };

  const moveEntry = (groupId: string, registrationId: string, offset: -1 | 1) => {
    const groupEntries = entriesByGroup.get(groupId) ?? [];
    const index = groupEntries.findIndex((entry) => entry.registrationId === registrationId);
    const target = index + offset;
    if (index < 0 || target < 0 || target >= groupEntries.length) return;
    const next = [...groupEntries];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    const byId = new Map(next.map((entry, entryIndex) => [entry.registrationId, { ...entry, position: entryIndex + 1 }]));
    setEntries((current) => current.map((entry) => byId.get(entry.registrationId) ?? entry));
    setDirty(true);
  };

  const handleDrop = (event: DragEvent<HTMLTableRowElement>, groupId: string, targetId: string) => {
    event.preventDefault();
    const canMove = Boolean(draggedId && entries.some((entry) => entry.registrationId === draggedId && entry.groupId === groupId));
    if (canMove) setEntries((current) => reorderGroupEntries(current, groupId, draggedId as string, targetId));
    setDraggedId(null);
    setDragOverId(null);
    if (canMove) setDirty(true);
  };

  const save = async () => {
    try {
      await saveDraft.mutateAsync({ sortRules: rules, groups: groups.map((group) => ({ id: group.id })), entries: entries.map((entry) => ({ registrationId: entry.registrationId, groupId: entry.groupId, position: entry.position })) });
      setDirty(false);
      toast.success("Start-list draft saved.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not save the start-list draft");
    }
  };

  const publishList = async () => {
    try {
      if (dirty) await saveDraft.mutateAsync({ sortRules: rules, groups: groups.map((group) => ({ id: group.id })), entries: entries.map((entry) => ({ registrationId: entry.registrationId, groupId: entry.groupId, position: entry.position })) });
      await publish.mutateAsync();
      setDirty(false);
      toast.success("Start list published.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not publish the start list");
    }
  };

  const copyLink = async () => {
    const link = `${window.location.origin}/event/${eventId}/start-list`;
    try { await navigator.clipboard.writeText(link); toast.success("Public start-list link copied."); } catch { toast.error(`Copy this link: ${link}`); }
  };

  const downloadCsv = async () => {
    try { await downloadApiFile(`/organizer/events/${eventId}/start-list.csv`, `start-list-${eventId}.csv`); toast.success("Start-list CSV downloaded."); } catch (error) { toast.error(error instanceof Error ? error.message : "Could not download the start list"); }
  };

  const printList = () => {
    if (!data.published) { toast.error("Publish the start list before printing it."); return; }
    const printWindow = window.open("", "_blank");
    if (!printWindow) { toast.error("Allow pop-ups to print the start list."); return; }
    printWindow.document.write(buildStartListPrintDocument(event.name, event.eventDate, location, data.numberLabel, data.published.entries));
    printWindow.document.close();
  };

  const busy = saveDraft.isPending || publish.isPending;
  return <OrganizerDashboardLayout eventId={eventId}>
    <div className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6 lg:px-8">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div><p className="text-xs font-bold uppercase tracking-[0.16em] text-primary">Bib & start lists</p><h1 className="mt-1 text-3xl font-black tracking-tight">Build the start list</h1><p className="mt-2 max-w-2xl text-sm leading-6 text-muted-foreground">Arrange participants by category, apply repeatable ordering rules, then release a version for participants and race-day operations.</p></div>
        <div className="flex flex-wrap gap-2"><Badge variant={data.status === "published" ? "default" : data.status === "needs_republish" ? "destructive" : "secondary"} className="h-9 px-3">{statusLabel}</Badge><Button variant="outline" onClick={() => void refetch()} disabled={busy}><RefreshCw className="mr-2 h-4 w-4" /> Refresh</Button></div>
      </div>

      <Alert><Info className="h-4 w-4" /><AlertTitle>Bibs and start positions are separate</AlertTitle><AlertDescription>Participants keep their {data.numberLabel.toLowerCase()} when you change their start-list position. The public list only shows the last published version. {data.status === "needs_republish" && "Your current public list is still live; publish again when these changes are ready."}</AlertDescription></Alert>

      <Card><CardHeader><CardTitle>1. Generate an order</CardTitle><CardDescription>Rules are applied inside each category group. Drag rows afterward for final adjustments.</CardDescription></CardHeader><CardContent className="space-y-4"><div className="grid gap-3 md:grid-cols-3">{[0, 1, 2].map((index) => { const rule = rules[index]; return <div key={index} className="flex items-center gap-2"><span className="w-24 text-xs font-bold uppercase tracking-wide text-muted-foreground">{index === 0 ? "Primary" : index === 1 ? "Secondary" : "Tie-breaker"}</span><Select value={rule?.field ?? "none"} onValueChange={(value) => updateRule(index, value as StartListSortField | "none")}><SelectTrigger className="flex-1"><SelectValue placeholder="Choose factor" /></SelectTrigger><SelectContent><SelectItem value="none">No factor</SelectItem>{ruleOptions.map((option) => <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>)}</SelectContent></Select>{rule && <Select value={rule.direction} onValueChange={(value) => updateDirection(index, value as StartListSortDirection)}><SelectTrigger className="w-28"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="asc">A → Z / low</SelectItem><SelectItem value="desc">Z → A / high</SelectItem></SelectContent></Select>}</div>; })}</div><div className="flex flex-wrap gap-2"><Button onClick={applyRules} disabled={busy || entries.length === 0}><WandSparkles className="mr-2 h-4 w-4" /> Generate preview</Button><Button variant="outline" onClick={() => { setGroups(data.draft.groups); setEntries(data.draft.entries); setRules(data.draft.sortRules); setDirty(false); }} disabled={busy || !dirty}><RefreshCw className="mr-2 h-4 w-4" /> Reset draft</Button></div></CardContent></Card>

      {data.validation.errors.length > 0 && <Alert variant="destructive"><AlertTitle>Before publishing</AlertTitle><AlertDescription><ul className="list-disc space-y-1 pl-5">{data.validation.errors.map((error) => <li key={error}>{error}</li>)}</ul></AlertDescription></Alert>}

      <Card><CardHeader><div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between"><div><CardTitle>2. Review and reorder</CardTitle><CardDescription>{data.validation.activeParticipants} active participants · {data.validation.assignedParticipants} with published bibs · positions reset within each category</CardDescription></div><div className="flex flex-wrap gap-2"><Button variant="outline" onClick={() => void downloadCsv()} disabled={!data.published}><Download className="mr-2 h-4 w-4" /> CSV</Button><Button variant="outline" onClick={printList} disabled={!data.published}><Printer className="mr-2 h-4 w-4" /> Print / Save PDF</Button></div></div></CardHeader><CardContent className="space-y-5">{groups.map((group, groupIndex) => { const groupEntries = entriesByGroup.get(group.id) ?? []; return <section key={group.id} className="overflow-hidden rounded-xl border"><div className="flex flex-wrap items-center justify-between gap-3 border-b bg-muted/30 px-4 py-3"><div><h3 className="font-bold">{group.label}</h3><p className="text-xs text-muted-foreground">{groupEntries.length} participant{groupEntries.length === 1 ? "" : "s"}</p></div><div className="flex items-center gap-1"><Button variant="ghost" size="icon" aria-label={`Move ${group.label} up`} onClick={() => moveGroup(group.id, -1)} disabled={groupIndex === 0 || busy}><ArrowUp className="h-4 w-4" /></Button><Button variant="ghost" size="icon" aria-label={`Move ${group.label} down`} onClick={() => moveGroup(group.id, 1)} disabled={groupIndex === groups.length - 1 || busy}><ArrowDown className="h-4 w-4" /></Button></div></div><div className="overflow-x-auto"><Table><TableHeader><TableRow><TableHead className="w-16">Pos.</TableHead><TableHead>{data.numberLabel}</TableHead><TableHead>Participant</TableHead><TableHead>Gender / age</TableHead><TableHead className="w-36 text-right">Move</TableHead></TableRow></TableHeader><TableBody>{groupEntries.map((entry, entryIndex) => <TableRow key={entry.registrationId} draggable onDragStart={() => setDraggedId(entry.registrationId)} onDragOver={(event) => { event.preventDefault(); setDragOverId(entry.registrationId); }} onDragLeave={() => setDragOverId(null)} onDrop={(event) => handleDrop(event, group.id, entry.registrationId)} className={dragOverId === entry.registrationId ? "bg-primary/10" : ""}><TableCell><span className="inline-flex items-center gap-2 font-mono font-bold"><GripVertical className="h-4 w-4 cursor-grab text-muted-foreground" />{entry.position}</span></TableCell><TableCell className="font-mono font-bold">{entry.bibNumber ?? "—"}</TableCell><TableCell><div className="font-semibold">{entry.participantName}</div><div className="text-xs text-muted-foreground">{entry.registrationReference ?? entry.registrationId}</div></TableCell><TableCell>{[entry.gender, entry.age != null ? `${entry.age} yrs` : null].filter(Boolean).join(" · ") || "—"}</TableCell><TableCell><div className="flex justify-end gap-1"><Button variant="ghost" size="icon" aria-label={`Move ${entry.participantName} up`} onClick={() => moveEntry(group.id, entry.registrationId, -1)} disabled={entryIndex === 0 || busy}><ArrowUp className="h-4 w-4" /></Button><Button variant="ghost" size="icon" aria-label={`Move ${entry.participantName} down`} onClick={() => moveEntry(group.id, entry.registrationId, 1)} disabled={entryIndex === groupEntries.length - 1 || busy}><ArrowDown className="h-4 w-4" /></Button></div></TableCell></TableRow>)}</TableBody></Table></div></section>})}</CardContent></Card>

      <Card><CardHeader><CardTitle>3. Save and release</CardTitle><CardDescription>Save changes as a draft first. Publishing creates a versioned public start list.</CardDescription></CardHeader><CardContent><div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between"><div className="text-sm text-muted-foreground">{dirty ? "You have unsaved changes." : data.status === "needs_republish" ? "The draft or bib assignments changed after the last release. The previous public version remains available." : data.status === "published" ? `Version ${data.published?.version ?? "—"} is public.` : "No public start list has been released yet."}</div><div className="flex flex-wrap gap-2"><Button variant="outline" onClick={() => void save()} disabled={busy || !dirty}><Save className="mr-2 h-4 w-4" /> Save draft</Button><Button onClick={() => void publishList()} disabled={busy || !data.validation.readyToPublish || groups.length === 0}><Play className="mr-2 h-4 w-4" /> {publish.isPending ? "Publishing…" : "Publish start list"}</Button>{data.published && <Button variant="outline" onClick={() => void copyLink()}><Copy className="mr-2 h-4 w-4" /> Copy public link</Button>}</div></div>{publish.isPending && <p className="mt-3 flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="h-3.5 w-3.5 animate-spin" /> Validating bibs and releasing the published snapshot…</p>}</CardContent></Card>
    </div>
  </OrganizerDashboardLayout>;
};

export default OrganizerEventStartList;
