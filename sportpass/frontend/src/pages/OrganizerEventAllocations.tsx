import { useEffect, useState, useMemo, type DragEvent } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  Search, Filter, ArrowLeft, CalendarDays, User, MapPin, Settings, CheckCircle2, AlertCircle,
  Save, RefreshCw, Play, ListFilter, ListOrdered, Hash, MoreHorizontal, ArrowUp, ArrowDown, GripVertical, Copy, ExternalLink,
  Download, Printer, WandSparkles, UserX, CircleOff, LoaderCircle,
  ChevronLeft, ChevronRight
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  CardFooter,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Badge as BadgeComp } from "@/components/ui/badge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";

import { OrganizerDashboardLayout } from "@/components/OrganizerDashboardLayout";
import { WorkspacePageHeader } from "@/components/WorkspacePageHeader";
import { EventFeatureDisabled } from "@/components/EventFeatureDisabled";
import { useFreeEventLock } from "@/hooks/useFreeEventLock";
import { useAllocations, useBatchAllocate, useBulkUnassign, usePublishAllocations, useEditAllocation, useAllocationConfig, useAllocationReconciliation, useAutoAssign, useSetAllocationStatus } from "@/hooks/useAllocations";
import type { AllocationRegistration, AllocationRule } from "@/hooks/useAllocations";
import { downloadApiFile } from "@/lib/api";
import { getSportConfig } from "@/data/sportConfig";
import { format } from "date-fns";

interface AllocationStatus {
  value: string;
  label: string;
  variant: "default" | "secondary" | "outline";
}

const statusConfig: Record<string, AllocationStatus> = {
  unassigned: { value: "unassigned", label: "Unassigned", variant: "secondary" },
  draft: { value: "draft", label: "Draft", variant: "outline" },
  published: { value: "published", label: "Published", variant: "default" },
  withdrawn: { value: "withdrawn", label: "No-show / withdrawn", variant: "secondary" },
};

const escapeHtml = (value: unknown): string => String(value ?? "")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#039;");

export interface AllocationPrintMetadata {
  eventDate?: string | null;
  location?: string | null;
}

export type AllocationSort = "bib" | "participant" | "category" | "registered" | "status";

export function isAllocationSelectable(allocation: AllocationRegistration): boolean {
  return (allocation.allocation_status === "draft" || allocation.allocation_status === "published")
    && allocation.allocation_number != null
    && allocation.check_in_status !== "checked_in"
    && allocation.check_in_status !== "completed";
}

function hasVisibleAllocationNumber(allocation: AllocationRegistration): boolean {
  return (allocation.allocation_status === "draft" || allocation.allocation_status === "published")
    && allocation.allocation_number != null;
}

/** Return the first unreserved numbers in a range for the organizer preview. */
export function getAvailableAllocationNumbers(
  rows: AllocationRegistration[],
  start: number,
  end: number,
  limit = Number.POSITIVE_INFINITY,
): number[] {
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start || limit <= 0) return [];
  const reserved = new Set<number>();
  for (const row of rows) {
    if (hasVisibleAllocationNumber(row)) reserved.add(row.allocation_number as number);
    if (Number.isInteger(row.allocation_retired_number)) reserved.add(row.allocation_retired_number as number);
  }
  const available: number[] = [];
  for (let number = start; number <= end && available.length < limit; number += 1) {
    if (!reserved.has(number)) available.push(number);
  }
  return available;
}

const allocationSortLabels: Record<AllocationSort, string> = {
  bib: "Bib number (low to high)",
  participant: "Participant name (A–Z)",
  category: "Category (A–Z)",
  registered: "Registration date (oldest first)",
  status: "Allocation status",
};

export function sortAllocations(rows: AllocationRegistration[], sortBy: AllocationSort): AllocationRegistration[] {
  const statusOrder: Record<AllocationRegistration["allocation_status"], number> = {
    published: 0,
    draft: 1,
    unassigned: 2,
    withdrawn: 3,
  };
  const sorted = [...rows];
  sorted.sort((a, b) => {
    if (sortBy === "bib") {
      const aUnassigned = !hasVisibleAllocationNumber(a);
      const bUnassigned = !hasVisibleAllocationNumber(b);
      if (aUnassigned !== bUnassigned) return aUnassigned ? 1 : -1;
      if (!aUnassigned && !bUnassigned && a.allocation_number !== b.allocation_number) {
        return (a.allocation_number ?? 0) - (b.allocation_number ?? 0);
      }
    } else if (sortBy === "participant") {
      const result = a.participant_name.localeCompare(b.participant_name, undefined, { sensitivity: "base" });
      if (result !== 0) return result;
    } else if (sortBy === "category") {
      const result = (a.category_name || "Uncategorized").localeCompare(b.category_name || "Uncategorized", undefined, { sensitivity: "base" });
      if (result !== 0) return result;
    } else if (sortBy === "registered") {
      const result = a.created_at.localeCompare(b.created_at);
      if (result !== 0) return result;
    } else if (sortBy === "status") {
      const result = statusOrder[a.allocation_status] - statusOrder[b.allocation_status];
      if (result !== 0) return result;
    }
    return a.participant_name.localeCompare(b.participant_name, undefined, { sensitivity: "base" }) || a.id.localeCompare(b.id);
  });
  return sorted;
}

export function buildAllocationPrintDocument(rows: AllocationRegistration[], eventName: string, numberLabel: string, metadata: AllocationPrintMetadata = {}): string {
  const printableRows = rows
    .filter((row) => (row.allocation_status === "draft" || row.allocation_status === "published") && row.allocation_number != null)
    .sort((a, b) => (a.allocation_number ?? 0) - (b.allocation_number ?? 0));
  const body = printableRows.map((row) => `<tr><td>${escapeHtml(row.allocation_number)}</td><td>${escapeHtml(row.participant_name)}</td><td>${escapeHtml(row.category_name || "General admission")}</td><td>${escapeHtml(row.registration_reference)}</td></tr>`).join("");
  return `<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(eventName)} · ${escapeHtml(numberLabel)} list</title><style>body{font-family:Arial,sans-serif;color:#172033;padding:28px}header{border-bottom:3px solid #f37928;padding-bottom:16px}h1{margin:0 0 6px;font-size:24px}h2{margin:0 0 6px;font-size:14px;letter-spacing:.12em;text-transform:uppercase;color:#f37928}p{color:#5d6678;margin:4px 0}.meta{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin-top:18px}.meta strong{display:block;color:#172033;font-size:13px;margin-top:3px}table{border-collapse:collapse;width:100%;margin-top:24px}th,td{border:1px solid #d8dce5;padding:9px;text-align:left}th{background:#f3f5f8}.footer{border-top:1px solid #d8dce5;color:#7a8495;font-size:11px;margin-top:28px;padding-top:10px;text-align:center}@media print{body{padding:0}.footer{position:fixed;bottom:0;left:0;right:0}}</style></head><body><header><h2>SportPass India</h2><h1>${escapeHtml(eventName)}</h1><p>${escapeHtml(numberLabel)} allocation list · ${printableRows.length} assigned participants</p><div class="meta"><div>Event date<strong>${escapeHtml(metadata.eventDate || "Not provided")}</strong></div><div>Location<strong>${escapeHtml(metadata.location || "Not provided")}</strong></div><div>Prepared for<strong>Event operations</strong></div></div></header><table><thead><tr><th>${escapeHtml(numberLabel)}</th><th>Participant</th><th>Category</th><th>Registration reference</th></tr></thead><tbody>${body}</tbody></table><div class="footer">SportPass India · Bib allocation list</div><script>window.onload=()=>window.print();</script></body></html>`;
}

function AllocationLoadingState() {
  return (
    <div role="status" aria-live="polite" className="flex min-h-[calc(100vh-9rem)] items-center justify-center px-4 py-12 sm:px-6">
      <Card className="relative w-full max-w-xl overflow-hidden border-primary/20 bg-card shadow-lg shadow-primary/5">
        <div aria-hidden="true" className="pointer-events-none absolute inset-0 overflow-hidden">
          <div className="absolute -right-24 -top-28 h-64 w-64 rounded-full bg-primary/10 blur-3xl" />
          <div className="absolute -bottom-32 -left-20 h-72 w-72 rounded-full bg-orange-200/25 blur-3xl dark:bg-orange-950/20" />
        </div>
        <CardContent className="relative flex min-h-[380px] flex-col items-center justify-center px-6 py-16 text-center sm:min-h-[440px] sm:px-12">
          <div className="relative mb-7 flex h-20 w-20 items-center justify-center">
            <div aria-hidden="true" className="absolute inset-0 animate-ping rounded-full bg-primary/10" />
            <div className="relative flex h-16 w-16 items-center justify-center rounded-2xl bg-primary text-primary-foreground shadow-lg shadow-primary/25">
              <LoaderCircle className="h-8 w-8 animate-spin" aria-hidden="true" />
            </div>
          </div>
          <p className="text-xs font-bold uppercase tracking-[0.22em] text-primary">SportPass India</p>
          <h1 className="mt-3 text-2xl font-bold tracking-tight sm:text-3xl">Preparing your bib workspace</h1>
          <p className="mt-3 max-w-md text-sm leading-6 text-muted-foreground sm:text-base">
            Loading event details, participants, and allocation status…
          </p>
          <div className="mt-8 inline-flex items-center gap-2 rounded-full border bg-muted/40 px-4 py-2 text-xs font-medium text-muted-foreground">
            <span aria-hidden="true" className="h-2 w-2 animate-pulse rounded-full bg-primary" />
            Getting everything ready
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

const OrganizerEventAllocations = () => {
  const navigate = useNavigate();
  const { eventId } = useParams();
  const queryClient = useQueryClient();

  const { data: dashboard, locked, isError: isDashboardError, refetch: refetchDashboard } = useFreeEventLock(eventId);
  const { data: allocations = [], isLoading: isLoadingAllocations, isError: isAllocationsError, refetch: refetchAllocations } = useAllocations(eventId || "");
  const { data: reconciliation, isLoading: isLoadingReconciliation, isError: isReconciliationError, refetch: refetchReconciliation } = useAllocationReconciliation(eventId || "");
  const { data: sportConfig } = useAllocationConfig(eventId || "");

  const batchAllocate = useBatchAllocate(eventId || "");
  const publishAllocations = usePublishAllocations(eventId || "");
  const editAllocation = useEditAllocation(eventId || "");
  const autoAssign = useAutoAssign(eventId || "");
  const setAllocationStatus = useSetAllocationStatus(eventId || "");
  const bulkUnassign = useBulkUnassign(eventId || "");

  const [searchTerm, setSearchTerm] = useState("");
  const [filterStatus, setFilterStatus] = useState<string>("all");
  const [filterCategory, setFilterCategory] = useState<string>("all");
  const [allocationSort, setAllocationSort] = useState<AllocationSort>("bib");
  const [page, setPage] = useState(1);
  const [rangeStart, setRangeStart] = useState<number>(1);
  const [rangeEnd, setRangeEnd] = useState<number>(100);
  const [showPreviewDialog, setShowPreviewDialog] = useState(false);
  // Ordered list of registration ids used to build the preview. Organizers can
  // reorder these rows; numbers are assigned sequentially from rangeStart.
  const [previewOrder, setPreviewOrder] = useState<string[]>([]);
  const [draggedPreviewId, setDraggedPreviewId] = useState<string | null>(null);
  const [dragOverPreviewId, setDragOverPreviewId] = useState<string | null>(null);
  const [showPublishDialog, setShowPublishDialog] = useState(false);
  const [showAutoAssignDialog, setShowAutoAssignDialog] = useState(false);
  const [autoAssignRule, setAutoAssignRule] = useState<AllocationRule>("registration_date");
  const [showEditDialog, setShowEditDialog] = useState(false);
  const [editingRegistration, setEditingRegistration] = useState<string | null>(null);
  const [newNumber, setNewNumber] = useState<number | "">("");
  const [selectedAllocationIds, setSelectedAllocationIds] = useState<Set<string>>(new Set());

  const event = dashboard?.event;

  // Sport-specific configuration
  const sportConfigData = useMemo(() => {
    if (!event?.sport) return null;
    return getSportConfig(event.sport);
  }, [event?.sport]);

  const numberLabel = sportConfigData?.numberLabel || "Number";

  // Filtered allocations
  const filteredAllocations = useMemo(() => {
    return allocations.filter((alloc) => {
      const matchesSearch = alloc.participant_name.toLowerCase().includes(searchTerm.toLowerCase()) ||
        (hasVisibleAllocationNumber(alloc) ? alloc.allocation_number?.toString() || "" : "").includes(searchTerm);
      const matchesStatus = filterStatus === "all" || alloc.allocation_status === filterStatus;
      const matchesCategory = filterCategory === "all" || alloc.category_name === filterCategory;
      return matchesSearch && matchesStatus && matchesCategory;
    });
  }, [allocations, searchTerm, filterStatus, filterCategory]);

  const sortedAllocations = useMemo(() => sortAllocations(filteredAllocations, allocationSort), [filteredAllocations, allocationSort]);

  const pageSize = 50;
  const pageCount = Math.max(1, Math.ceil(sortedAllocations.length / pageSize));
  const safePage = Math.min(page, pageCount);
  const visibleAllocations = sortedAllocations.slice((safePage - 1) * pageSize, safePage * pageSize);
  const selectableVisibleAllocations = visibleAllocations.filter(isAllocationSelectable);
  const selectedVisibleCount = selectableVisibleAllocations.filter((allocation) => selectedAllocationIds.has(allocation.id)).length;
  const allVisibleSelected = selectableVisibleAllocations.length > 0 && selectedVisibleCount === selectableVisibleAllocations.length;
  const someVisibleSelected = selectedVisibleCount > 0 && !allVisibleSelected;

  useEffect(() => {
    setSelectedAllocationIds((current) => {
      // Selection follows the current filtered roster. Changing a search or
      // category filter must not leave hidden participants selected for a
      // destructive action.
      const validIds = new Set(filteredAllocations.filter(isAllocationSelectable).map((allocation) => allocation.id));
      const next = new Set([...current].filter((id) => validIds.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [filteredAllocations]);

  // Summary by category
  const summaryByCategory = useMemo(() => {
    const summary: Record<string, { total: number; unassigned: number; draft: number; published: number; withdrawn: number }> = {};
    allocations.forEach((alloc) => {
      const cat = alloc.category_name || "Uncategorized";
      if (!summary[cat]) {
        summary[cat] = { total: 0, unassigned: 0, draft: 0, published: 0, withdrawn: 0 };
      }
      summary[cat].total++;
      if (alloc.allocation_status === "unassigned") summary[cat].unassigned++;
      else if (alloc.allocation_status === "draft") summary[cat].draft++;
      else if (alloc.allocation_status === "published") summary[cat].published++;
      else if (alloc.allocation_status === "withdrawn") summary[cat].withdrawn++;
    });
    return summary;
  }, [allocations]);

  // Participants eligible for this batch: only those matching the current
  // filters AND still unassigned. This is what the preview is built from.
  const batchEligible = useMemo(() => {
    return filteredAllocations.filter((a) => a.allocation_status === "unassigned");
  }, [filteredAllocations]);

  // Ordered preview rows. Uses previewOrder when available (so reordering
  // sticks), otherwise falls back to the eligible list order.
  const orderedPreview = useMemo(() => {
    const byId = new Map(batchEligible.map((a) => [a.id, a]));
    const ordered = previewOrder
      .map((id) => byId.get(id))
      .filter((a): a is AllocationRegistration => Boolean(a));
    // Append any eligible rows not yet in previewOrder (e.g. first open).
    for (const a of batchEligible) {
      if (!previewOrder.includes(a.id)) ordered.push(a);
    }
    return ordered;
  }, [batchEligible, previewOrder]);

  const rangeIsValid = Number.isInteger(rangeStart) && Number.isInteger(rangeEnd) && rangeStart >= 1 && rangeEnd >= rangeStart;
  const usedNumbersInRange = rangeIsValid
    ? new Set(
      allocations
        .flatMap((allocation) => {
          const numbers: number[] = [];
          if (hasVisibleAllocationNumber(allocation)) numbers.push(allocation.allocation_number as number);
          if (Number.isInteger(allocation.allocation_retired_number)) numbers.push(allocation.allocation_retired_number as number);
          return numbers.filter((number) => number >= rangeStart && number <= rangeEnd);
        }),
    ).size
    : 0;
  const rangeCapacity = rangeIsValid ? Math.max(0, rangeEnd - rangeStart + 1 - usedNumbersInRange) : 0;
  const availablePreviewNumbers = useMemo(
    () => getAvailableAllocationNumbers(allocations, rangeStart, rangeEnd, batchEligible.length),
    [allocations, batchEligible.length, rangeStart, rangeEnd],
  );
  const rangeInsufficient = !rangeIsValid || orderedPreview.length > rangeCapacity;
  const previewOrderChanged = orderedPreview.some((allocation, index) => allocation.id !== batchEligible[index]?.id);

  const openPreview = () => {
    if (batchEligible.length === 0) {
      toast.error("No unassigned participants match the current filters");
      return;
    }
    if (!rangeIsValid) {
      toast.error("Enter a valid number range before opening the preview");
      return;
    }
    setPreviewOrder(batchEligible.map((a) => a.id));
    setShowPreviewDialog(true);
  };

  const fitRangeToPreview = () => {
    const participantCount = Math.max(orderedPreview.length, batchEligible.length);
    if (!Number.isInteger(rangeStart) || rangeStart < 1 || participantCount === 0) return;
    let candidateEnd = Math.max(rangeStart, rangeStart + participantCount - 1);
    while (candidateEnd < Number.MAX_SAFE_INTEGER && getAvailableAllocationNumbers(allocations, rangeStart, candidateEnd, participantCount).length < participantCount) {
      candidateEnd += 1;
    }
    setRangeEnd(candidateEnd);
  };

  const resetPreviewOrder = () => {
    setPreviewOrder(batchEligible.map((allocation) => allocation.id));
    setDraggedPreviewId(null);
    setDragOverPreviewId(null);
  };

  const movePreviewRow = (index: number, direction: -1 | 1) => {
    setPreviewOrder((prev) => {
      const next = [...prev];
      const target = index + direction;
      if (target < 0 || target >= next.length) return prev;
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  };

  const reorderPreviewRows = (sourceId: string, targetId: string) => {
    if (sourceId === targetId) return;
    setPreviewOrder((previous) => {
      const eligibleIds = orderedPreview.map((allocation) => allocation.id);
      const current = [
        ...previous.filter((id) => eligibleIds.includes(id)),
        ...eligibleIds.filter((id) => !previous.includes(id)),
      ];
      const sourceIndex = current.indexOf(sourceId);
      const targetIndex = current.indexOf(targetId);
      if (sourceIndex < 0 || targetIndex < 0) return previous;
      const next = [...current];
      const [moved] = next.splice(sourceIndex, 1);
      next.splice(targetIndex, 0, moved);
      return next;
    });
  };

  const handlePreviewDragStart = (event: DragEvent<HTMLButtonElement>, registrationId: string) => {
    setDraggedPreviewId(registrationId);
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", registrationId);
  };

  const handlePreviewDrop = (event: DragEvent<HTMLTableRowElement>, targetId: string) => {
    event.preventDefault();
    const sourceId = event.dataTransfer.getData("text/plain") || draggedPreviewId;
    if (sourceId) reorderPreviewRows(sourceId, targetId);
    setDraggedPreviewId(null);
    setDragOverPreviewId(null);
  };

  const refreshAllocationViews = async () => {
    await Promise.all([refetchAllocations(), refetchReconciliation()]);
  };

  const handleBatchAllocate = async () => {
    if (!eventId) return;
    if (!rangeIsValid) {
      toast.error("Enter a valid number range before allocating");
      return;
    }
    if (rangeInsufficient) {
      toast.error(`Only ${rangeCapacity} unused numbers are available in ${rangeStart}-${rangeEnd}, but ${orderedPreview.length} participants are selected`);
      return;
    }
    if (availablePreviewNumbers.length < orderedPreview.length) {
      toast.error("The selected range changed. Review the available numbers and try again.");
      return;
    }
    // Build explicit assignments from the first available numbers in the range,
    // following the (possibly reordered) preview order.
    const assignments = orderedPreview.map((alloc, idx) => ({
      registration_id: alloc.id,
      allocation_number: availablePreviewNumbers[idx],
    }));
    try {
      const result = await batchAllocate.mutateAsync({ assignments });
      if (result.skipped > 0) {
        toast.warning(`The allocation changed while you were reviewing it. ${result.skipped} participant${result.skipped === 1 ? "" : "s"} still need a number. Review the updated available numbers.`);
        await refreshAllocationViews();
        return;
      } else {
        toast.success(`${result.assigned} ${numberLabel.toLowerCase()}s allocated`);
      }
      setShowPreviewDialog(false);
      await refreshAllocationViews();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Failed to allocate numbers");
    }
  };

  const handleAutoAssign = async () => {
    if (!eventId || !rangeIsValid) {
      toast.error("Enter a valid number range before auto-assigning");
      return;
    }
    try {
      const result = await autoAssign.mutateAsync({
        start_number: rangeStart,
        end_number: rangeEnd,
        rule: autoAssignRule,
        category_name: filterCategory === "all" ? null : filterCategory,
        registration_ids: batchEligible.map((allocation) => allocation.id),
      });
      toast.success(`${result.assigned} ${numberLabel.toLowerCase()}s assigned. Existing assignments were preserved.`);
      const actionableSkipped = result.skipped.filter((item) => item.reason !== "already_assigned").length;
      if (actionableSkipped > 0) toast.message(`${actionableSkipped} participant${actionableSkipped === 1 ? "" : "s"} still need attention.`);
      setShowAutoAssignDialog(false);
      await refreshAllocationViews();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Failed to auto-assign numbers");
    }
  };

  const handleDownloadCsv = async () => {
    if (!eventId) return;
    try {
      await downloadApiFile(`/organizer/events/${eventId}/allocations.csv`, `allocations-${eventId}.csv`);
      toast.success("Allocation CSV downloaded.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not download allocation CSV");
    }
  };

  const handlePrintList = () => {
    const printWindow = window.open("", "_blank");
    if (!printWindow) {
      toast.error("Allow pop-ups to print the start list.");
      return;
    }
    const location = [event.location?.name, event.location?.address, event.location?.city, event.location?.state, event.location?.country]
      .filter((value): value is string => Boolean(value && value.trim()))
      .filter((value, index, values) => values.indexOf(value) === index)
      .join(", ");
    const eventDate = event.eventDate ? format(new Date(event.eventDate), "dd MMM yyyy") : null;
    printWindow.document.write(buildAllocationPrintDocument(allocations, event.name, numberLabel, { eventDate, location }));
    printWindow.document.close();
  };

  const handleAllocationStatus = async (allocation: AllocationRegistration, status: "unassigned" | "withdrawn") => {
    if (allocation.check_in_status === "checked_in" || allocation.check_in_status === "completed") {
      toast.error("Checked-in or completed participants cannot be withdrawn or cleared.");
      return;
    }
    const hasNumber = hasVisibleAllocationNumber(allocation);
    const message = status === "withdrawn"
      ? `Mark ${allocation.participant_name} as a no-show? Their ${numberLabel.toLowerCase()} will be removed from the public list and kept out of automatic reassignment.`
      : hasNumber
        ? `Unassign ${numberLabel.toLowerCase()} ${allocation.allocation_number} from ${allocation.participant_name}? The registration and ticket will stay active, but the number will be removed from the public list.`
        : `Restore ${allocation.participant_name} to the unassigned list?`;
    if (!window.confirm(message)) return;
    try {
      await setAllocationStatus.mutateAsync({
        registrationId: allocation.id,
        status,
        expectedAllocationVersion: allocation.allocation_version,
        reason: status === "withdrawn"
          ? "Organizer marked participant as no-show"
          : hasNumber
            ? `Organizer unassigned ${numberLabel.toLowerCase()}`
            : "Organizer restored participant",
      });
      toast.success(status === "withdrawn" ? "Participant marked as no-show." : hasNumber ? `${numberLabel} unassigned.` : "Participant restored.");
      await refreshAllocationViews();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not update participant status");
    }
  };

  const toggleAllocationSelection = (registrationId: string, checked: boolean) => {
    setSelectedAllocationIds((current) => {
      const next = new Set(current);
      if (checked) next.add(registrationId);
      else next.delete(registrationId);
      return next;
    });
  };

  const toggleVisibleSelection = (checked: boolean) => {
    setSelectedAllocationIds((current) => {
      const next = new Set(current);
      for (const allocation of selectableVisibleAllocations) {
        if (checked) next.add(allocation.id);
        else next.delete(allocation.id);
      }
      return next;
    });
  };

  const handleBulkUnassign = async () => {
    const selected = allocations.filter((allocation) => selectedAllocationIds.has(allocation.id));
    if (selected.length === 0) return;
    const blocked = selected.filter((allocation) => !isAllocationSelectable(allocation));
    if (blocked.length > 0) {
      toast.error("Refresh the list and select only assigned participants who have not checked in.");
      return;
    }
    const message = `Unassign ${selected.length} ${numberLabel.toLowerCase()}${selected.length === 1 ? "" : "s"}? The registrations stay active and the numbers will be removed from the public list.`;
    if (!window.confirm(message)) return;
    try {
      await bulkUnassign.mutateAsync({
        registrationIds: selected.map((allocation) => allocation.id),
        expectedAllocationVersions: Object.fromEntries(selected.map((allocation) => [allocation.id, allocation.allocation_version])),
      });
      setSelectedAllocationIds(new Set());
      toast.success(`${selected.length} ${numberLabel.toLowerCase()}${selected.length === 1 ? "" : "s"} unassigned.`);
      await refreshAllocationViews();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not unassign participants");
    }
  };

  const publicNumberListUrl = eventId ? `${window.location.origin}/event/${eventId}/number-list` : "";

  const copyPublicLink = async () => {
    if (!publicNumberListUrl) return;
    try {
      await navigator.clipboard.writeText(publicNumberListUrl);
      toast.success("Public link copied. Only published numbers are visible.");
    } catch {
      toast.error("Could not copy. The public link is: " + publicNumberListUrl);
    }
  };

  const handlePublish = async () => {
    if (!eventId) return;
    try {
      await publishAllocations.mutateAsync({ notify_participants: false });
      toast.success("Allocations published");
      setShowPublishDialog(false);
      await refreshAllocationViews();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Failed to publish allocations");
    }
  };

  const handleEditAllocation = async () => {
    if (!eventId || !editingRegistration || typeof newNumber !== "number") return;
    const currentAllocation = allocations.find((allocation) => allocation.id === editingRegistration);
    try {
      await editAllocation.mutateAsync({
        registrationId: editingRegistration,
        payload: { new_number: newNumber, expected_allocation_version: currentAllocation?.allocation_version ?? 0 },
      });
      toast.success("Allocation updated");
      setShowEditDialog(false);
      setEditingRegistration(null);
      setNewNumber("");
      await refreshAllocationViews();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Failed to update allocation");
    }
  };

  const getStatusVariant = (status: string) => {
    return statusConfig[status]?.variant || "secondary";
  };

  const getStatusLabel = (status: string) => {
    return statusConfig[status]?.label || status;
  };

  if (!event || locked) {
    if (locked) {
      return (
        <OrganizerDashboardLayout eventId={eventId}>
          <div className="mx-auto max-w-3xl px-4 py-20">
            <Card>
              <CardHeader>
                <CardTitle>Bib Management locked</CardTitle>
                <CardDescription>Bib allocation and number management are available for paid events. Free events get only basic registration and participant management.</CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <p className="text-sm text-muted-foreground">
                  Upgrade to a paid event to assign bib numbers, jersey numbers, or court/player IDs to participants.
                </p>
                <p className="text-xs text-muted-foreground">
                  Need custom number management features? <a href="mailto:sportpassind@gmail.com" className="font-medium text-primary hover:underline">Contact SportPass India</a> for custom pricing.
                </p>
                <Button variant="outline" onClick={() => navigate(`/organizer/events/${eventId}`)}>Back to event</Button>
              </CardContent>
            </Card>
          </div>
        </OrganizerDashboardLayout>
      );
    }
    if (isDashboardError) {
      return (
        <OrganizerDashboardLayout eventId={eventId}>
          <div className="flex min-h-[calc(100vh-9rem)] items-center justify-center px-4 py-12 sm:px-6">
            <Card className="w-full max-w-md">
              <CardContent className="flex flex-col items-center p-8 text-center">
                <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-destructive/10 text-destructive">
                  <AlertCircle className="h-7 w-7" aria-hidden="true" />
                </div>
                <h1 className="mt-5 text-xl font-bold tracking-tight">Couldn’t load this event</h1>
                <p className="mt-2 text-sm leading-6 text-muted-foreground">The allocation workspace couldn’t be opened. Try again or return to your events.</p>
                <div className="mt-6 flex flex-wrap justify-center gap-3">
                  <Button onClick={() => void refetchDashboard()} variant="default">Try again</Button>
                  <Button onClick={() => navigate("/organizer")} variant="outline">Back to events</Button>
                </div>
              </CardContent>
            </Card>
          </div>
        </OrganizerDashboardLayout>
      );
    }
    return <OrganizerDashboardLayout eventId={eventId}><AllocationLoadingState /></OrganizerDashboardLayout>;
  }

  if (!event.operationalFeatures?.bibNumbersEnabled) {
    return <OrganizerDashboardLayout eventId={eventId}><EventFeatureDisabled eventId={eventId!} feature="bibNumbersEnabled" operationalFeatures={event.operationalFeatures} /></OrganizerDashboardLayout>;
  }

  if (isAllocationsError) {
    return (
      <OrganizerDashboardLayout eventId={eventId}>
        <div className="flex min-h-[calc(100vh-9rem)] items-center justify-center px-4 py-12 sm:px-6">
          <Card className="w-full max-w-md">
            <CardContent className="flex flex-col items-center p-8 text-center">
              <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-destructive/10 text-destructive">
                <AlertCircle className="h-7 w-7" aria-hidden="true" />
              </div>
              <h1 className="mt-5 text-xl font-bold tracking-tight">Couldn’t load participants</h1>
              <p className="mt-2 text-sm leading-6 text-muted-foreground">The allocation list could not be loaded, so no changes are shown. Try again before assigning numbers.</p>
              <Button className="mt-6" onClick={() => void refetchAllocations()}>Retry participant list</Button>
            </CardContent>
          </Card>
        </div>
      </OrganizerDashboardLayout>
    );
  }

  const categories = Array.from(new Set(allocations.map(a => a.category_name).filter(Boolean) as string[]));
  const draftCount = allocations.filter((allocation) => allocation.allocation_status === "draft").length;
  const unassignedCount = allocations.filter((allocation) => allocation.allocation_status === "unassigned").length;
  const publishedCount = allocations.filter((allocation) => allocation.allocation_status === "published").length;
  const canPublishDrafts = draftCount > 0 && reconciliation?.ready_for_publish === true;
  const publishDisabledReason = isReconciliationError
    ? "Retry the assignment health check before publishing"
    : draftCount === 0
      ? `Assign ${numberLabel.toLowerCase()}s to create a draft`
      : !reconciliation?.ready_for_publish
        ? "Assign every active participant and resolve conflicts before publishing"
        : "Publish the current bib plan";
  const editingAllocation = allocations.find((allocation) => allocation.id === editingRegistration);
  const editingAllocationNeedsNumber = editingAllocation?.allocation_status === "unassigned" || editingAllocation?.allocation_number == null;

  return (
    <OrganizerDashboardLayout eventId={eventId}>
      <div className="mx-auto max-w-[1500px] space-y-8 px-4 py-8 sm:px-6 lg:px-8">
        <WorkspacePageHeader
          backTo={`/organizer/events/${eventId}`}
          backLabel="Back to event"
          eyebrow={<><span>Number allocation</span><BadgeComp variant="outline" className="normal-case tracking-normal">{event.sport?.replaceAll("_", " ")}</BadgeComp></>}
          title={`${numberLabel} allocation`}
          description={`Assign ${numberLabel.toLowerCase()}s, review conflicts, then publish the final list. Changes are blocked after check-in.`}
          actions={<div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => navigate(`/organizer/events/${eventId}/start-list`)}>
              <ListOrdered className="h-4 w-4" /> Start list
            </Button>
            <Button variant="outline" onClick={() => void handleDownloadCsv()} disabled={isLoadingAllocations || allocations.length === 0}>
              <Download className="h-4 w-4" /> Export CSV (Excel-compatible)
            </Button>
            <Button variant="outline" onClick={handlePrintList} disabled={allocations.every((allocation) => !hasVisibleAllocationNumber(allocation))}>
              <Printer className="h-4 w-4" /> Print / Save PDF
            </Button>
            <Button
              variant="outline"
              onClick={copyPublicLink}
              disabled={allocations.filter(a => a.allocation_status === "published").length === 0}
              title={allocations.filter(a => a.allocation_status === "published").length === 0 ? "Publish numbers first to share the public link" : "Copy the public list link"}
            >
              <Copy className="h-4 w-4" /> Copy public link
            </Button>
            <Button
              variant="outline"
              onClick={() => setShowPublishDialog(true)}
              disabled={!canPublishDrafts || publishAllocations.isPending}
              title={publishDisabledReason}
            >
              <Play className="h-4 w-4" /> Publish drafts{draftCount > 0 ? ` (${draftCount})` : ""}
            </Button>
          </div>}
        />

        {/* Summary cards */}
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Card>
            <CardHeader className="pb-3">
              <CardDescription>Total Participants</CardDescription>
              <CardTitle className="text-2xl">{allocations.length}</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="text-xs text-muted-foreground">
                {Object.values(summaryByCategory).reduce((a, b) => a + b.total, 0)} entries
              </div>
            </CardContent>
          </Card>
          <Card>
            <CardHeader className="pb-3">
              <CardDescription>Unassigned</CardDescription>
              <CardTitle className="text-2xl text-muted-foreground">
                {unassignedCount}
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="text-xs text-muted-foreground">
                Need allocation
              </div>
            </CardContent>
          </Card>
          <Card>
            <CardHeader className="pb-3">
              <CardDescription>Published</CardDescription>
              <CardTitle className="text-2xl text-primary">
                {publishedCount}
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="text-xs text-muted-foreground">
                Visible to participants
              </div>
            </CardContent>
          </Card>
          <Card>
            <CardHeader className="pb-3">
              <CardDescription>Needs attention</CardDescription>
              <CardTitle className={reconciliation && (reconciliation.counts.duplicate_numbers + reconciliation.counts.out_of_range) > 0 ? "text-destructive" : "text-foreground"}>
                {isLoadingReconciliation ? "…" : (reconciliation?.counts.duplicate_numbers ?? 0) + (reconciliation?.counts.out_of_range ?? 0)}
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="text-xs text-muted-foreground">Duplicate or out-of-range numbers</div>
            </CardContent>
          </Card>
        </div>

        <Alert className={isReconciliationError ? "border-destructive/30 bg-destructive/5" : reconciliation?.ready_for_publish ? "border-emerald-200 bg-emerald-50/60" : "border-amber-200 bg-amber-50/60"}>
          <AlertCircle className="h-4 w-4" />
          <AlertTitle>
            {isReconciliationError ? "Couldn’t check assignment health" : isLoadingReconciliation ? "Checking assignment health…" : reconciliation?.ready_for_publish ? "Bib plan is ready to publish" : "Reconcile before publishing"}
          </AlertTitle>
          <AlertDescription className="flex flex-wrap items-center justify-between gap-3">
            <span>
              {isReconciliationError
                ? "We couldn’t verify the latest assignment state. Retry before publishing."
                : reconciliation
                  ? `${reconciliation.counts.assigned} assigned · ${reconciliation.counts.unassigned} unassigned · ${reconciliation.counts.withdrawn} withdrawn`
                  : "Checking assignment health…"}
              {!isReconciliationError && reconciliation && reconciliation.counts.duplicate_numbers + reconciliation.counts.out_of_range > 0 ? " · Resolve number conflicts before publishing." : ""}
            </span>
            <Button variant="outline" size="sm" onClick={() => void refreshAllocationViews()} disabled={isLoadingAllocations || isLoadingReconciliation}>
              <RefreshCw className="mr-2 h-4 w-4" /> {isReconciliationError ? "Retry" : "Refresh"}
            </Button>
          </AlertDescription>
        </Alert>

        {/* Category summary */}
        <Card>
          <CardHeader>
            <CardTitle>Allocation by Category</CardTitle>
            <CardDescription>Overview of allocation status for each event category</CardDescription>
          </CardHeader>
          <CardContent>
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {Object.entries(summaryByCategory).map(([category, stats]) => (
                <div key={category} className="rounded-lg border p-4">
                  <div className="mb-2 flex items-center justify-between">
                    <h4 className="font-medium">{category}</h4>
                    <BadgeComp variant="outline">{stats.total} entries</BadgeComp>
                  </div>
                  <div className="space-y-2">
                    <div className="flex items-center justify-between text-sm">
                      <span className="text-muted-foreground">Unassigned</span>
                      <BadgeComp variant="secondary">{stats.unassigned}</BadgeComp>
                    </div>
                    <div className="flex items-center justify-between text-sm">
                      <span className="text-muted-foreground">Draft</span>
                      <BadgeComp variant="outline">{stats.draft}</BadgeComp>
                    </div>
                    <div className="flex items-center justify-between text-sm">
                      <span className="text-muted-foreground">Published</span>
                      <BadgeComp>{stats.published}</BadgeComp>
                    </div>
                    <div className="flex items-center justify-between text-sm">
                      <span className="text-muted-foreground">Withdrawn</span>
                      <BadgeComp variant="secondary">{stats.withdrawn}</BadgeComp>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>

        {/* Filter and Actions */}
        <Card>
          <CardHeader>
            <CardTitle>Filter & Batch Actions</CardTitle>
            <CardDescription>Narrow down participants and allocate numbers in batches</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-4">
              <div className="sm:col-span-2">
                <label className="mb-1 block text-sm font-medium">Search</label>
                <div className="relative">
                  <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    placeholder="Search by name or number..."
                    value={searchTerm}
                    onChange={(e) => { setSearchTerm(e.target.value); setPage(1); }}
                    className="pl-9"
                  />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-sm font-medium">Status</label>
                <Select value={filterStatus} onValueChange={(value) => { setFilterStatus(value); setPage(1); }}>
                  <SelectTrigger>
                    <SelectValue placeholder="All statuses" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">All Statuses</SelectItem>
                    {Object.entries(statusConfig).map(([value, config]) => (
                      <SelectItem key={value} value={value}>{config.label}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <label className="mb-1 block text-sm font-medium">Category</label>
                <Select value={filterCategory} onValueChange={(value) => { setFilterCategory(value); setPage(1); }}>
                  <SelectTrigger>
                    <SelectValue placeholder="All categories" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">All Categories</SelectItem>
                    {categories.map(cat => (
                      <SelectItem key={cat} value={cat}>{cat}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>

            <div className="flex flex-col gap-4 rounded-lg border p-4 sm:flex-row sm:items-end sm:gap-6">
              <div className="flex-1 space-y-2">
                <label className="text-sm font-medium">Number Range</label>
                <div className="flex items-center gap-2">
                  <div className="flex-1 space-y-1">
                    <span className="text-xs text-muted-foreground">From</span>
                    <Input
                      type="number"
                      value={rangeStart}
                      onChange={(e) => setRangeStart(Number(e.target.value))}
                      min={1}
                    />
                  </div>
                  <div className="flex-1 space-y-1">
                    <span className="text-xs text-muted-foreground">To</span>
                    <Input
                      type="number"
                      value={rangeEnd}
                      onChange={(e) => setRangeEnd(Number(e.target.value))}
                      min={rangeStart}
                    />
                  </div>
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className={rangeInsufficient ? "text-destructive" : "text-muted-foreground"}>
                    {rangeIsValid ? `${rangeCapacity} unused number${rangeCapacity === 1 ? "" : "s"} available for ${batchEligible.length} unassigned participant${batchEligible.length === 1 ? "" : "s"}` : "Enter a valid whole-number range to continue"}
                  </span>
                  <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-xs" onClick={fitRangeToPreview} disabled={batchEligible.length === 0 || !Number.isInteger(rangeStart) || rangeStart < 1}>
                    Fit range to participants
                  </Button>
                </div>
              </div>
              <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row">
                <Button
                  variant="outline"
                  className="w-full sm:w-auto"
                  onClick={() => setShowAutoAssignDialog(true)}
                  disabled={isLoadingAllocations || batchEligible.length === 0 || !rangeIsValid}
                >
                  <WandSparkles className="h-4 w-4" /> Auto-assign unassigned
                </Button>
                <Button
                  className="w-full sm:w-auto"
                  onClick={openPreview}
                  disabled={isLoadingAllocations || batchEligible.length === 0 || !rangeIsValid}
                >
                  <Save className="h-4 w-4" /> Preview manual batch ({batchEligible.length})
                </Button>
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Participants Table */}
        <Card>
          <CardHeader>
            <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
              <div>
                <CardTitle>All Participants</CardTitle>
                <CardDescription>
                  {filteredAllocations.length} of {allocations.length} participants
                  {searchTerm && ` matching "${searchTerm}"`}
                </CardDescription>
              </div>
              <div className="flex items-center gap-2 sm:min-w-56 sm:justify-end">
                <label htmlFor="allocation-sort" className="whitespace-nowrap text-sm font-medium text-muted-foreground">Sort by</label>
                <Select value={allocationSort} onValueChange={(value) => { setAllocationSort(value as AllocationSort); setPage(1); }}>
                  <SelectTrigger id="allocation-sort" className="w-48" aria-label="Sort participants">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.entries(allocationSortLabels).map(([value, label]) => (
                      <SelectItem key={value} value={value}>{label}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>
            {selectedAllocationIds.size > 0 && (
              <div className="flex flex-col gap-3 rounded-lg border border-amber-200 bg-amber-50/70 p-3 sm:flex-row sm:items-center sm:justify-between">
                <p className="text-sm font-medium text-amber-950">
                  {selectedAllocationIds.size} participant{selectedAllocationIds.size === 1 ? "" : "s"} selected
                  <span className="ml-1 font-normal text-amber-900/80">for bib unassignment</span>
                </p>
                <Button
                  type="button"
                  variant="outline"
                  className="w-full border-amber-300 text-amber-900 hover:bg-amber-100 sm:w-auto"
                  onClick={() => void handleBulkUnassign()}
                  disabled={bulkUnassign.isPending || setAllocationStatus.isPending}
                >
                  <CircleOff className="mr-2 h-4 w-4" />
                  {bulkUnassign.isPending ? "Unassigning…" : "Unassign selected"}
                </Button>
              </div>
            )}
          </CardHeader>
          <CardContent>
            <div className="rounded-md border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-12">
                      <Checkbox
                        aria-label="Select all visible assigned participants"
                        checked={someVisibleSelected ? "indeterminate" : allVisibleSelected}
                        onCheckedChange={(checked) => toggleVisibleSelection(checked === true)}
                        disabled={selectableVisibleAllocations.length === 0 || bulkUnassign.isPending}
                      />
                    </TableHead>
                    <TableHead>{numberLabel}</TableHead>
                    <TableHead>Participant</TableHead>
                    <TableHead>Category</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Registered</TableHead>
                    <TableHead className="w-[240px] text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {visibleAllocations.map((alloc) => (
                    <TableRow key={alloc.id}>
                      <TableCell className="align-top">
                        <Checkbox
                          aria-label={`Select ${alloc.participant_name}`}
                          checked={selectedAllocationIds.has(alloc.id)}
                          onCheckedChange={(checked) => toggleAllocationSelection(alloc.id, checked === true)}
                          disabled={!isAllocationSelectable(alloc) || bulkUnassign.isPending || setAllocationStatus.isPending}
                        />
                      </TableCell>
                      <TableCell>
                        {hasVisibleAllocationNumber(alloc) ? (
                          <div className="flex items-center gap-2">
                            <span className="font-mono font-bold">{alloc.allocation_number}</span>
                            {alloc.allocation_status === "published" && (
                              <BadgeComp variant="outline" className="text-xs">Public</BadgeComp>
                            )}
                          </div>
                        ) : (
                          <span className="text-muted-foreground italic">Unassigned</span>
                        )}
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col">
                          <span className="font-medium">{alloc.participant_name}</span>
                          <span className="text-xs text-muted-foreground">
                            {alloc.team_name || alloc.participant_email || alloc.participant_phone || "No contact"}
                          </span>
                        </div>
                      </TableCell>
                      <TableCell>{alloc.category_name || "Uncategorized"}</TableCell>
                      <TableCell>
                        <BadgeComp variant={getStatusVariant(alloc.allocation_status)}>
                          {getStatusLabel(alloc.allocation_status)}
                        </BadgeComp>
                      </TableCell>
                      <TableCell>
                        {format(new Date(alloc.created_at), "dd MMM yyyy")}
                      </TableCell>
                      <TableCell className="text-right">
                        <div className="flex flex-wrap justify-end gap-1">
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={alloc.allocation_status === "withdrawn" || alloc.check_in_status === "checked_in" || alloc.check_in_status === "completed"}
                            onClick={() => {
                              setEditingRegistration(alloc.id);
                              setNewNumber(alloc.allocation_status === "unassigned" ? "" : alloc.allocation_number || "");
                              setShowEditDialog(true);
                            }}
                          >
                            {alloc.allocation_status === "unassigned" || alloc.allocation_number == null ? "Assign" : "Edit"}
                          </Button>
                          {hasVisibleAllocationNumber(alloc) && (
                            <Button
                              variant="ghost"
                              size="sm"
                              className="text-amber-700 hover:text-amber-800"
                              title={`Unassign ${numberLabel.toLowerCase()}`}
                              disabled={alloc.check_in_status === "checked_in" || alloc.check_in_status === "completed" || setAllocationStatus.isPending}
                              onClick={() => void handleAllocationStatus(alloc, "unassigned")}
                            >
                              <CircleOff className="mr-1 h-4 w-4" /> Unassign
                            </Button>
                          )}
                          {alloc.allocation_status === "withdrawn" ? (
                            <Button variant="ghost" size="sm" onClick={() => void handleAllocationStatus(alloc, "unassigned")} disabled={setAllocationStatus.isPending}>
                              Restore
                            </Button>
                          ) : (
                            <Button variant="ghost" size="sm" className="text-destructive hover:text-destructive" disabled={alloc.check_in_status === "checked_in" || alloc.check_in_status === "completed" || setAllocationStatus.isPending} onClick={() => void handleAllocationStatus(alloc, "withdrawn")}>
                              <UserX className="mr-1 h-4 w-4" /> No-show
                            </Button>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                  {filteredAllocations.length === 0 && (
                    <TableRow>
                      <TableCell colSpan={7} className="py-8 text-center text-muted-foreground">
                        No participants found matching your filters
                      </TableCell>
                    </TableRow>
                  )}
                </TableBody>
              </Table>
            </div>
            {filteredAllocations.length > pageSize && (
              <div className="mt-4 flex flex-col gap-3 text-sm sm:flex-row sm:items-center sm:justify-between">
                <p className="text-muted-foreground">
                  Showing {(safePage - 1) * pageSize + 1}–{Math.min(safePage * pageSize, filteredAllocations.length)} of {filteredAllocations.length}
                </p>
                <div className="flex items-center gap-2">
                  <Button variant="outline" size="sm" disabled={safePage === 1} onClick={() => setPage((value) => Math.max(1, value - 1))}>
                    <ChevronLeft className="h-4 w-4" /> Previous
                  </Button>
                  <span className="min-w-20 text-center text-xs font-medium text-muted-foreground">Page {safePage} of {pageCount}</span>
                  <Button variant="outline" size="sm" disabled={safePage === pageCount} onClick={() => setPage((value) => Math.min(pageCount, value + 1))}>
                    Next <ChevronRight className="h-4 w-4" />
                  </Button>
                </div>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Preview Dialog */}
      <Dialog open={showPreviewDialog} onOpenChange={setShowPreviewDialog}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>Batch Allocation Preview</DialogTitle>
            <DialogDescription>
              {orderedPreview.length} participant{orderedPreview.length === 1 ? "" : "s"}
              {filterCategory !== "all" && ` in "${filterCategory}"`} will get the next available {numberLabel.toLowerCase()}s
              {" "}in range <span className="font-mono font-semibold">{rangeStart}–{rangeEnd}</span>. Existing assignments are skipped automatically.
              Drag the grip to reorder rows, or use the arrow buttons to change who gets which number.
            </DialogDescription>
          </DialogHeader>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            <span>Assignments follow the row order from top to bottom.</span>
            <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-xs" onClick={resetPreviewOrder} disabled={!previewOrderChanged}>
              Reset order
            </Button>
          </div>

          {rangeInsufficient && (
            <div className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>
                The range {rangeStart}–{rangeEnd} has only {rangeCapacity} unused number{rangeCapacity === 1 ? "" : "s"},
                but {orderedPreview.length} participants are selected. Widen the range or reduce the batch.
              </span>
            </div>
          )}

          <div className="max-h-[400px] overflow-y-auto rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-[70px]">Order</TableHead>
                  <TableHead>Participant</TableHead>
                  <TableHead>Category</TableHead>
                  <TableHead className="w-[110px]">{numberLabel}</TableHead>
                  <TableHead className="w-[150px] text-right">Reorder</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {orderedPreview.map((alloc, idx) => {
                  const assignedNumber = availablePreviewNumbers[idx];
                  const overCapacity = assignedNumber == null;
                  return (
                    <TableRow
                      key={alloc.id}
                      onDragOver={(event) => {
                        event.preventDefault();
                        event.dataTransfer.dropEffect = "move";
                        if (draggedPreviewId !== alloc.id) setDragOverPreviewId(alloc.id);
                      }}
                      onDrop={(event) => handlePreviewDrop(event, alloc.id)}
                      className={dragOverPreviewId === alloc.id ? "bg-primary/10" : undefined}
                    >
                      <TableCell className="text-muted-foreground">{idx + 1}</TableCell>
                      <TableCell>
                        <div className="flex flex-col">
                          <span className="font-medium">{alloc.participant_name}</span>
                          <span className="text-xs text-muted-foreground">{alloc.team_name || alloc.registration_reference}</span>
                        </div>
                      </TableCell>
                      <TableCell className="text-sm">{alloc.category_name || "Uncategorized"}</TableCell>
                      <TableCell className={`font-mono font-semibold ${overCapacity ? "text-destructive" : ""}`}>{assignedNumber ?? "No number available"}</TableCell>
                      <TableCell className="text-right">
                        <div className="flex justify-end gap-1">
                          <button
                            type="button"
                            draggable
                            aria-label={`Drag ${alloc.participant_name} to reorder`}
                            title="Drag to reorder"
                            aria-grabbed={draggedPreviewId === alloc.id}
                            onDragStart={(event) => handlePreviewDragStart(event, alloc.id)}
                            onDragEnd={() => {
                              setDraggedPreviewId(null);
                              setDragOverPreviewId(null);
                            }}
                            className="flex h-7 w-7 cursor-grab items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted active:cursor-grabbing"
                          >
                            <GripVertical className="h-4 w-4" aria-hidden="true" />
                          </button>
                          <Button variant="ghost" size="icon" className="h-7 w-7" disabled={idx === 0} onClick={() => movePreviewRow(idx, -1)}>
                            <ArrowUp className="h-4 w-4" />
                          </Button>
                          <Button variant="ghost" size="icon" className="h-7 w-7" disabled={idx === orderedPreview.length - 1} onClick={() => movePreviewRow(idx, 1)}>
                            <ArrowDown className="h-4 w-4" />
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowPreviewDialog(false)}>Cancel</Button>
            <Button onClick={handleBatchAllocate} disabled={batchAllocate.isPending || rangeInsufficient}>
              {batchAllocate.isPending ? "Allocating..." : `Allocate ${orderedPreview.length} ${numberLabel}s`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Auto-assign Dialog */}
      <Dialog open={showAutoAssignDialog} onOpenChange={setShowAutoAssignDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Auto-assign unassigned {numberLabel.toLowerCase()}s</DialogTitle>
            <DialogDescription>
              Only participants without a number will be assigned. Existing draft and published numbers stay unchanged.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="rounded-lg border bg-muted/30 p-3 text-sm">
              <strong>{batchEligible.length}</strong> unassigned participants
              {filterCategory !== "all" ? ` in ${filterCategory}` : ""} · range <span className="font-mono">{rangeStart}–{rangeEnd}</span>
            </div>
            <div className="space-y-2">
              <label className="text-sm font-medium">Assignment order</label>
              <Select value={autoAssignRule} onValueChange={(value) => setAutoAssignRule(value as AllocationRule)}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="registration_date">Registration date (oldest first)</SelectItem>
                  <SelectItem value="name">Participant name</SelectItem>
                  <SelectItem value="age">Age</SelectItem>
                  <SelectItem value="gender">Gender, then name</SelectItem>
                  <SelectItem value="sequential">Registration sequence</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <Alert>
              <AlertCircle className="h-4 w-4" />
              <AlertDescription>Review the reconciliation summary after applying. You can still reorder individual rows before publishing.</AlertDescription>
            </Alert>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowAutoAssignDialog(false)}>Cancel</Button>
            <Button onClick={() => void handleAutoAssign()} disabled={autoAssign.isPending || rangeInsufficient}>
              {autoAssign.isPending ? "Assigning…" : "Assign and review"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Publish Dialog */}
      <Dialog open={showPublishDialog} onOpenChange={setShowPublishDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Publish {numberLabel}s</DialogTitle>
            <DialogDescription>
              Publish all draft {numberLabel.toLowerCase()}s? This will make them visible to participants.
            </DialogDescription>
          </DialogHeader>
          <div className="rounded-lg border p-4">
            <div className="space-y-2">
              <p className="text-sm">
                <strong>{draftCount}</strong> allocations in draft status
              </p>
              <p className="text-sm">
                <strong>{publishedCount}</strong> already published
              </p>
            </div>
          </div>
          {isReconciliationError ? (
            <Alert variant="destructive">
              <AlertCircle className="h-4 w-4" />
              <AlertDescription>We couldn’t verify the latest assignment state. Retry the health check before publishing.</AlertDescription>
            </Alert>
          ) : !isLoadingReconciliation && !reconciliation?.ready_for_publish && (
            <Alert variant="destructive">
              <AlertCircle className="h-4 w-4" />
              <AlertDescription>Publishing is unavailable until every active participant has a unique, in-range number. Resolve the reconciliation warnings first.</AlertDescription>
            </Alert>
          )}
          <p className="rounded-lg border bg-muted/30 p-3 text-sm text-muted-foreground">
            Publishing updates the public number list. Use the CSV or printable list to share assignments with participants; participant email delivery will be added through the notifications service.
          </p>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowPublishDialog(false)}>Cancel</Button>
            <Button onClick={handlePublish} disabled={publishAllocations.isPending || !canPublishDrafts}>
              {publishAllocations.isPending ? "Publishing..." : `Publish drafts${draftCount > 0 ? ` (${draftCount})` : ""}`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Edit Dialog */}
      <Dialog open={showEditDialog} onOpenChange={setShowEditDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{editingAllocationNeedsNumber ? "Assign" : "Edit"} {numberLabel}</DialogTitle>
            <DialogDescription>
              {editingAllocationNeedsNumber ? "Give this participant a number before publishing." : `Update the ${numberLabel.toLowerCase()} for this participant.`}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="rounded-lg border p-4">
              <p className="text-sm font-medium">{editingAllocation?.participant_name}</p>
              <p className="text-xs text-muted-foreground">{editingAllocation?.category_name}</p>
            </div>
            <div className="space-y-2">
              <label className="text-sm font-medium">New {numberLabel}</label>
              <Input
                type="number"
                value={newNumber}
                onChange={(e) => setNewNumber(Number(e.target.value))}
                placeholder={`Enter new ${numberLabel.toLowerCase()}...`}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowEditDialog(false)}>Cancel</Button>
            <Button onClick={handleEditAllocation} disabled={editAllocation.isPending || !newNumber}>
              {editAllocation.isPending ? "Saving..." : editingAllocationNeedsNumber ? "Assign number" : "Save Changes"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </OrganizerDashboardLayout>
  );
};

export default OrganizerEventAllocations;
