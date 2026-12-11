import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { apiRequest } from "@/lib/api";

export interface AllocationRegistration {
  id: string;
  registration_reference: string;
  status: string;
  check_in_status: "not_checked_in" | "checked_in" | "completed" | string;
  participant_name: string;
  participant_email: string | null;
  participant_phone: string | null;
  category_name: string | null;
  ticket_name: string;
  team_name: string | null;
  gender: string | null;
  age: number | null;
  allocation_number: number | null;
  allocation_retired_number?: number | null;
  allocation_status: "unassigned" | "draft" | "published" | "withdrawn";
  allocation_assigned_at: string | null;
  allocation_updated_at: string | null;
  allocation_version: number;
  created_at: string;
}

export interface AllocationSummary {
  category_id: string;
  category_name: string;
  total_registrations: number;
  unassigned: number;
  draft: number;
  published: number;
  withdrawn: number;
}

export type AllocationRule = "registration_date" | "name" | "age" | "gender" | "sequential";

export interface AllocationAutoAssignRequest {
  start_number: number;
  end_number: number;
  rule: AllocationRule;
  category_name?: string | null;
  registration_ids?: string[];
}

export interface AllocationAutoAssignResult {
  assignments: AllocationAssignment[];
  skipped: { registration_id: string; participant_name?: string | null; reason: string }[];
  assigned: number;
  skipped_count: number;
  rule: AllocationRule;
  start_number: number;
  end_number: number;
  category_name?: string | null;
  preserved_existing: boolean;
}

export interface AllocationReconciliation {
  counts: {
    total: number;
    assigned: number;
    unassigned: number;
    draft: number;
    published: number;
    withdrawn: number;
    duplicate_numbers: number;
    out_of_range: number;
  };
  issues: Array<{ type: string; registration_id?: string; participant_name?: string | null; number?: number; registration_ids?: string[] }>;
  ready_for_publish: boolean;
  plan: { startNumber?: number; endNumber?: number; rule?: AllocationRule; categoryName?: string | null; registrationIds?: string[] | null } | null;
}

export interface AllocationAssignment {
  registration_id: string;
  allocation_number: number;
}

export interface AllocationBatchRequest {
  assignments: AllocationAssignment[];
}

export interface AllocationBatchResult {
  total_processed: number;
  assigned: number;
  skipped: number;
  errors: string[];
}

export interface BulkUnassignRequest {
  registrationIds: string[];
  expectedAllocationVersions?: Record<string, number>;
  reason?: string;
}

export interface BulkUnassignResult {
  total_processed: number;
  unassigned: number;
  skipped: number;
  errors: string[];
}

export interface PublishRequest {
  notify_participants: boolean;
}

export interface PublishResult {
  total_published: number;
  previous_published_count: number;
  notify_sent: boolean;
}

export interface EditNumberRequest {
  new_number: number;
  expected_allocation_version?: number;
}

export interface AllocationHistoryEntry {
  id: string;
  registration_id: string;
  registration_reference: string;
  old_number: number | null;
  new_number: number | null;
  changed_by_user_id: string;
  changed_by_user_name: string | null;
  changed_at: string;
  reason?: string;
}

export interface SportAllocationConfig {
  number_enabled: boolean;
  number_label: string;
  scope: "individual" | "team_member";
}

export type StartListSortField = "category" | "gender" | "age" | "registration_date" | "bib" | "name";
export type StartListSortDirection = "asc" | "desc";

export interface StartListSortRule {
  field: StartListSortField;
  direction: StartListSortDirection;
}

export interface StartListGroup {
  id: string;
  label: string;
  categoryId: string | null;
  position: number;
}

export interface StartListEntry {
  registrationId: string;
  groupId: string;
  groupLabel: string;
  position: number;
  participantName: string;
  participantEmail?: string | null;
  teamName?: string | null;
  categoryId: string | null;
  categoryName: string | null;
  gender?: string | null;
  age?: number | null;
  registeredAt?: string | null;
  registrationReference?: string | null;
  bibNumber: number | null;
}

export interface StartListDocument {
  version: number;
  sortRules: StartListSortRule[];
  groups: StartListGroup[];
  entries: StartListEntry[];
  updatedAt?: string | null;
  updatedBy?: string | null;
}

export interface StartListPayload {
  event: { id: string | null; name: string; date: string | null; location: string | null };
  numberLabel: string;
  status: "not_started" | "draft" | "published" | "needs_republish";
  draft: StartListDocument;
  published: (StartListDocument & { publishedAt?: string | null; publishedBy?: string | null }) | null;
  validation: { readyToPublish: boolean; errors: string[]; activeParticipants: number; assignedParticipants: number };
}

export interface StartListDraftRequest {
  sortRules: StartListSortRule[];
  groups: Array<Pick<StartListGroup, "id">>;
  entries: Array<Pick<StartListEntry, "registrationId" | "groupId" | "position">>;
}

export interface PublicStartListEntry {
  position: number;
  groupId: string;
  groupLabel: string;
  bibNumber: number;
  displayName: string;
  categoryName: string | null;
  teamName: string | null;
}

export interface PublicStartList {
  published: boolean;
  version?: number;
  publishedAt?: string | null;
  event: { id: string; title: string; date: string; sport: string; location: string };
  numberLabel: string;
  groups: StartListGroup[];
  entries: PublicStartListEntry[];
}

// List all registrations with allocation info for an event
export function useAllocations(eventId: string) {
  return useQuery({
    queryKey: ["allocations", eventId],
    queryFn: () =>
      apiRequest<AllocationRegistration[]>(`/organizer/events/${eventId}/allocations`),
  });
}

// Get allocation summary by category
export function useAllocationSummary(eventId: string) {
  return useQuery({
    queryKey: ["allocation-summary", eventId],
    queryFn: () =>
      apiRequest<AllocationSummary[]>(`/organizer/events/${eventId}/allocations/summary`),
  });
}

// Bulk allocate numbers
export function useBatchAllocate(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: AllocationBatchRequest) =>
      apiRequest<AllocationBatchResult>(`/organizer/events/${eventId}/allocations/batch`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: ["allocations", eventId],
      });
      queryClient.invalidateQueries({
        queryKey: ["allocation-summary", eventId],
      });
      queryClient.invalidateQueries({ queryKey: ["allocation-reconciliation", eventId] });
      queryClient.invalidateQueries({ queryKey: ["start-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-number-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-start-list", eventId] });
    },
  });
}

// Clear bib numbers for several participants in one optimistic-safe operation.
// The backend applies the whole selection atomically and rejects stale rows so
// a concurrent check-in or edit cannot silently overwrite an organizer's work.
export function useBulkUnassign(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: BulkUnassignRequest) =>
      apiRequest<BulkUnassignResult>(`/organizer/events/${eventId}/allocations/unassign`, {
        method: "POST",
        body: JSON.stringify({
          registration_ids: payload.registrationIds,
          expected_allocation_versions: payload.expectedAllocationVersions,
          reason: payload.reason,
        }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["allocations", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocation-summary", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocation-reconciliation", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocations-history", eventId] });
      queryClient.invalidateQueries({ queryKey: ["start-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-number-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-start-list", eventId] });
    },
  });
}

// Assign numbers to unassigned registrations only. Existing draft/published
// numbers are preserved by the backend regardless of the selected rule.
export function useAutoAssign(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: AllocationAutoAssignRequest) =>
      apiRequest<AllocationAutoAssignResult>(`/organizer/events/${eventId}/allocations/auto-assign`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["allocations", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocation-summary", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocation-reconciliation", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocations-history", eventId] });
      queryClient.invalidateQueries({ queryKey: ["start-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-number-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-start-list", eventId] });
    },
  });
}

// Publish allocations
export function usePublishAllocations(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: PublishRequest) =>
      apiRequest<PublishResult>(`/organizer/events/${eventId}/allocations/publish`, {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: ["allocations", eventId],
      });
      queryClient.invalidateQueries({
        queryKey: ["allocation-summary", eventId],
      });
      queryClient.invalidateQueries({ queryKey: ["allocation-reconciliation", eventId] });
      queryClient.invalidateQueries({ queryKey: ["start-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-number-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-start-list", eventId] });
    },
  });
}

// Edit a single registration's allocation
export function useEditAllocation(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ registrationId, payload }: { registrationId: string; payload: EditNumberRequest }) =>
      apiRequest<AllocationRegistration>(`/organizer/events/${eventId}/allocations/${registrationId}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),
    onSuccess: (_, vars) => {
      queryClient.invalidateQueries({
        queryKey: ["allocations", eventId],
      });
      queryClient.invalidateQueries({
        queryKey: ["allocation-summary", eventId],
      });
      queryClient.invalidateQueries({ queryKey: ["allocation-reconciliation", eventId] });
      queryClient.invalidateQueries({
        queryKey: ["allocations-history", eventId],
      });
      queryClient.invalidateQueries({ queryKey: ["start-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-number-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-start-list", eventId] });
    },
  });
}

export function useSetAllocationStatus(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ registrationId, status, reason, expectedAllocationVersion }: { registrationId: string; status: "unassigned" | "withdrawn"; reason?: string; expectedAllocationVersion?: number }) =>
      apiRequest<AllocationRegistration>(`/organizer/events/${eventId}/allocations/${registrationId}`, {
        method: "PATCH",
        body: JSON.stringify({ status, reason, expected_allocation_version: expectedAllocationVersion }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["allocations", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocation-summary", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocation-reconciliation", eventId] });
      queryClient.invalidateQueries({ queryKey: ["allocations-history", eventId] });
      queryClient.invalidateQueries({ queryKey: ["start-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-number-list", eventId] });
      queryClient.invalidateQueries({ queryKey: ["public-start-list", eventId] });
    },
  });
}

export function useAllocationReconciliation(eventId: string) {
  return useQuery({
    queryKey: ["allocation-reconciliation", eventId],
    enabled: Boolean(eventId),
    queryFn: () => apiRequest<AllocationReconciliation>(`/organizer/events/${eventId}/allocations/reconciliation`),
  });
}

// Get allocation history
export function useAllocationHistory(eventId: string) {
  return useQuery({
    queryKey: ["allocations-history", eventId],
    queryFn: () =>
      apiRequest<AllocationHistoryEntry[]>(`/organizer/events/${eventId}/allocations/history`),
  });
}

// Get sport allocation config
export function useSportAllocationConfig(eventId: string) {
  return useQuery({
    queryKey: ["allocation-sport-config", eventId],
    queryFn: () =>
      apiRequest<SportAllocationConfig>(`/organizer/events/${eventId}/allocations/sport-config`),
  });
}

// Get allocation config (alias)
export function useAllocationConfig(eventId: string) {
  return useSportAllocationConfig(eventId);
}

export function useStartList(eventId: string) {
  return useQuery({
    queryKey: ["start-list", eventId],
    enabled: Boolean(eventId),
    queryFn: () => apiRequest<StartListPayload>(`/organizer/events/${eventId}/start-list`),
  });
}

export function useSaveStartListDraft(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: StartListDraftRequest) => apiRequest<StartListPayload>(`/organizer/events/${eventId}/start-list`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
    onSuccess: (data) => {
      queryClient.setQueryData(["start-list", eventId], data);
    },
  });
}

export function usePublishStartList(eventId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<StartListPayload>(`/organizer/events/${eventId}/start-list/publish`, {
      method: "POST",
      body: JSON.stringify({}),
    }),
    onSuccess: (data) => {
      queryClient.setQueryData(["start-list", eventId], data);
      queryClient.invalidateQueries({ queryKey: ["public-start-list", eventId] });
    },
  });
}

// ---- Public (unauthenticated) number list ----

export interface PublicNumberEntry {
  allocationNumber: number;
  displayName: string;
  categoryName: string | null;
  teamName: string | null;
}

export interface PublicNumberList {
  event: {
    id: string;
    title: string;
    date: string;
    sport: string;
    location: string;
  };
  numberLabel: string;
  categories: { id: string; name: string }[];
  entries: PublicNumberEntry[];
}

// Public, read-only list of published number allocations. No auth required.
export function usePublicNumberList(eventId: string, enabled = true) {
  return useQuery({
    queryKey: ["public-number-list", eventId],
    enabled: Boolean(eventId) && enabled,
    queryFn: () =>
      apiRequest<PublicNumberList>(`/events/${eventId}/number-list`),
  });
}

export function usePublicStartList(eventId: string, enabled = true) {
  return useQuery({
    queryKey: ["public-start-list", eventId],
    enabled: Boolean(eventId) && enabled,
    queryFn: () => apiRequest<PublicStartList>(`/events/${eventId}/start-list`),
  });
}
