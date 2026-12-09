import { useQuery } from "@tanstack/react-query";
import { apiRequest } from "@/lib/api";
import { mockEvents, type EventAddonConfig, type EventFieldConfig, type SportEvent } from "@/data/mockEvents";

type V2PublicEvent = {
  eventId: string;
  organizationId: string;
  name: string;
  sport: string;
  startsAtEpoch: number;
  endsAtEpoch: number;
  registrationStartEpoch: number;
  registrationEndEpoch: number;
  registrationOpen: boolean;
  capacity: number;
  confirmedParticipants?: number;
  ticket: { ticketId: string; name: string; pricePaise: number };
  pricing: { participantPayablePaise: number; currency: string };
  status: string;
  compatibility?: {
    description?: string;
    location?: { name?: string | null; address?: string | null; city?: string | null; state?: string | null; country?: string | null };
    bannerUrl?: string | null;
    whatsappGroupUrl?: string | null;
    rules?: string[];
    categories?: Array<{ name?: string; distance?: string | null; description?: string | null; tickets?: Array<{ id?: string; name?: string; description?: string; price_rupees?: number; quantity?: number; max_per_user?: number | null; maxPerUser?: number | null }> }>;
    fieldConfig?: EventFieldConfig;
    addonConfig?: EventAddonConfig;
    waiver?: SportEvent["waiver"];
    pickupPoints?: SportEvent["pickupPoints"];
    waitlistEnabled?: boolean;
    waitlistOfferWindow?: SportEvent["waitlistOfferWindow"];
    approvalRequired?: boolean;
    allowUnder18?: boolean;
    schedule?: SportEvent["schedule"];
    paymentCollectionMethod?: SportEvent["paymentCollectionMethod"];
    paymentSettings?: CompatibilityPaymentSettings | null;
    refundPolicyEnabled?: boolean;
    refundPolicyType?: SportEvent["refundPolicyType"];
    refundCutoffAt?: string | null;
    refundPercentage?: number | null;
    platformFeeRefundable?: boolean | null;
    refundPolicyText?: string | null;
    operationalFeatures?: SportEvent["operationalFeatures"];
  } | null;
};

type V2PublicEventList = { events: V2PublicEvent[]; nextCursor: string | null };

type CompatibilityPaymentSettings = {
  method?: string;
  upiId: string;
  payeeName: string;
  instructions: string;
  qrImageUrl?: string | null;
  qrImageExpiresAt?: string | null;
};

type V2Organization = { organizationId: string; role: string; status: string };
type V2OrganizationList = { organizations: V2Organization[] };
type V2OrganizerEvent = V2PublicEvent & {
  version: number;
  ticket?: { ticketId: string; name: string; pricePaise: number; currency: string };
  inventory?: { capacity: number; held: number; confirmed: number };
};

function epochDate(epoch: number): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date(epoch * 1000));
}

function compatibilityCategories(
  raw: V2PublicEvent["compatibility"] extends infer T ? T extends { categories?: infer C } ? C : never : never,
  fallbackName: string,
  fallbackTicketId: string,
  fallbackPricePaise: number,
  fallbackAvailable: number,
) {
  const categories = Array.isArray(raw) ? raw : [];
  const normalized = categories.map((category, categoryIndex) => {
    const categoryRecord = category as Record<string, unknown>;
    const rawEntryType = categoryRecord.entryType ?? categoryRecord.entry_type;
    const entryType: "singles" | "doubles" | "team" = rawEntryType === "doubles" || rawEntryType === "team" ? rawEntryType : "singles";
    const rawParticipantsPerEntry = categoryRecord.participantsPerEntry ?? categoryRecord.participants_per_entry;
    const participantsPerEntry = typeof rawParticipantsPerEntry === "number" ? rawParticipantsPerEntry : entryType === "doubles" ? 2 : 1;
    const teamSizeMin = typeof (categoryRecord.teamSizeMin ?? categoryRecord.team_size_min) === "number" ? Number(categoryRecord.teamSizeMin ?? categoryRecord.team_size_min) : null;
    const teamSizeMax = typeof (categoryRecord.teamSizeMax ?? categoryRecord.team_size_max) === "number" ? Number(categoryRecord.teamSizeMax ?? categoryRecord.team_size_max) : null;
    const ageMin = typeof (categoryRecord.ageMin ?? categoryRecord.age_min) === "number" ? Number(categoryRecord.ageMin ?? categoryRecord.age_min) : null;
    const ageMax = typeof (categoryRecord.ageMax ?? categoryRecord.age_max) === "number" ? Number(categoryRecord.ageMax ?? categoryRecord.age_max) : null;
    const rawTickets = Array.isArray(categoryRecord.tickets) ? categoryRecord.tickets : [];
    const tickets = rawTickets.map((ticket, ticketIndex) => {
      const record = ticket as Record<string, unknown>;
      const pricePaise = typeof record.pricePaise === "number"
        ? record.pricePaise
        : typeof record.price_rupees === "number" ? Math.round(record.price_rupees * 100) : fallbackPricePaise;
      const quantity = typeof record.quantityTotal === "number"
        ? record.quantityTotal
        : typeof record.quantity === "number" ? record.quantity : fallbackAvailable;
      return {
        id: typeof record.id === "string" ? record.id : categoryIndex === 0 && ticketIndex === 0 ? fallbackTicketId : `ticket-${categoryIndex}-${ticketIndex}`,
        name: typeof record.name === "string" ? record.name : fallbackName,
        description: typeof record.description === "string" ? record.description : `${typeof record.name === "string" ? record.name : fallbackName} entry`,
        pricePaise,
        available: typeof record.available === "number" ? record.available : quantity,
        entryType,
        participantsPerEntry,
        teamSizeMin,
        teamSizeMax,
        categoryId: typeof categoryRecord.id === "string" ? categoryRecord.id : `category-${categoryIndex}`,
        categoryName: typeof categoryRecord.name === "string" ? categoryRecord.name : fallbackName,
        ageMin,
        ageMax,
        maxPerUser: typeof record.maxPerUser === "number"
          ? record.maxPerUser
          : typeof record.max_per_user === "number" ? record.max_per_user : null,
      };
    });
    return {
      id: typeof categoryRecord.id === "string" ? categoryRecord.id : `category-${categoryIndex}`,
      name: typeof categoryRecord.name === "string" ? categoryRecord.name : fallbackName,
      distance: typeof categoryRecord.distance === "string" ? categoryRecord.distance : null,
      description: typeof categoryRecord.description === "string" ? categoryRecord.description : null,
      entryType,
      participantsPerEntry,
      teamSizeMin,
      teamSizeMax,
      ageMin,
      ageMax,
      tickets: tickets.length > 0 ? tickets : [{
        id: categoryIndex === 0 ? fallbackTicketId : `ticket-${categoryIndex}`,
        name: fallbackName,
        description: `${fallbackName} entry`,
        pricePaise: fallbackPricePaise,
        available: fallbackAvailable,
        entryType,
        participantsPerEntry: 1,
        teamSizeMin: null,
        teamSizeMax: null,
        categoryId: typeof categoryRecord.id === "string" ? categoryRecord.id : `category-${categoryIndex}`,
        categoryName: typeof categoryRecord.name === "string" ? categoryRecord.name : fallbackName,
        ageMin: null,
        ageMax: null,
        maxPerUser: null,
      }],
    };
  });
  return normalized.length > 0 ? normalized : [{
    id: "category-0",
    name: fallbackName,
    distance: null,
    description: null,
    entryType: "singles" as const,
    participantsPerEntry: 1,
    teamSizeMin: null,
    teamSizeMax: null,
    ageMin: null,
    ageMax: null,
    tickets: [{ id: fallbackTicketId, name: fallbackName, description: `${fallbackName} entry`, pricePaise: fallbackPricePaise, available: fallbackAvailable, entryType: "singles" as const, participantsPerEntry: 1, teamSizeMin: null, teamSizeMax: null, categoryId: "category-0", categoryName: fallbackName, ageMin: null, ageMax: null }],
  }];
}

function toSportEvent(event: V2PublicEvent): SportEvent {
  const date = epochDate(event.startsAtEpoch);
  const endDate = epochDate(event.endsAtEpoch);
  const category = event.sport.toLowerCase();
  const visualReference = mockEvents.find((candidate) => candidate.category.toLowerCase() === category) ?? mockEvents[0];
  const registrationClose = new Date(event.registrationEndEpoch * 1000).toISOString();
  const compatibility = event.compatibility;
  const location = compatibility?.location;
  const categories = compatibilityCategories(compatibility?.categories, event.ticket.name, event.ticket.ticketId, event.ticket.pricePaise, event.capacity);
  const firstCategory = categories[0];
  const firstTicket = firstCategory.tickets[0];
  return {
    id: event.eventId,
    title: event.name,
    date,
    endDate: endDate === date ? null : endDate,
    location: [location?.city, location?.state].filter(Boolean).join(", ") || location?.name || "India",
    locationDetails: { name: location?.name || "SportPass India", address: location?.address || null, city: location?.city || null, state: location?.state || null, country: location?.country || "India" },
    category,
    image: compatibility?.bannerUrl || visualReference.image,
    description: compatibility?.description || `${event.name} on SportPass India. Register for this ${category} event and keep your event-day details in one place.`,
    distance: firstCategory?.distance || event.ticket.name,
    participants: Math.max(0, event.confirmedParticipants ?? 0),
    maxParticipants: event.capacity,
    organizer: "SportPass India organizer",
    organizerInfo: { name: "SportPass India organizer", logoUrl: null },
    rules: compatibility?.rules || [],
    registrationOpen: event.registrationOpen ? new Date(event.registrationStartEpoch * 1000).toISOString() : null,
    registrationClose,
    registrationStatus: event.registrationOpen ? "open" : "closed",
    eventEnded: event.endsAtEpoch * 1000 < Date.now(),
    tiers: categories.flatMap((category) => category.tickets.map((ticket) => ({ ...ticket, price: ticket.pricePaise / 100 }))),
    fieldConfig: compatibility?.fieldConfig,
    addonConfig: compatibility?.addonConfig,
    waiver: compatibility?.waiver,
    pickupPoints: compatibility?.pickupPoints,
    schedule: compatibility?.schedule,
    waitlistEnabled: compatibility?.waitlistEnabled,
    waitlistOfferWindow: compatibility?.waitlistOfferWindow,
    approvalRequired: compatibility?.approvalRequired,
    allowUnder18: compatibility?.allowUnder18,
    paymentCollectionMethod: compatibility?.paymentCollectionMethod,
    paymentSettings: compatibility?.paymentSettings,
    refundPolicyEnabled: compatibility?.refundPolicyEnabled,
    refundPolicyType: compatibility?.refundPolicyType,
    refundCutoffAt: compatibility?.refundCutoffAt,
    refundPercentage: compatibility?.refundPercentage,
    platformFeeRefundable: compatibility?.platformFeeRefundable,
    refundPolicyText: compatibility?.refundPolicyText,
    platformFeeBearer: "ORGANIZER",
    operationalFeatures: compatibility?.operationalFeatures || { bibNumbersEnabled: false, resultsEnabled: false },
  };
}

export interface OrganizerVisibility {
  plan: { code: string; name: string; maxConfirmedRegistrations: number | null; pricePaise: number; billingUnit: "per_event" | "per_registration" } | null;
  upgradePlan: { code: string; name: string; maxConfirmedRegistrations: number | null; pricePaise: number; billingUnit: "per_event" | "per_registration" } | null;
  planLimit: number | null;
  effectiveLimit: number | null;
  totalConfirmedQuantity: number;
  visibleConfirmedQuantity: number;
  lockedConfirmedQuantity: number;
  lockedConfirmedRecords: number;
  visibleConfirmedRecords: number;
  visibleCheckedInQuantity: number;
  visibleCheckedInRecords: number;
  visibleApprovedAmountPaise: number;
  graceActive: boolean;
  graceEndsAt: string | null;
  lockedSummary: { message: string; upgradePlan: OrganizerVisibility["upgradePlan"] } | null;
  isLocked: boolean;
}

export interface OrganizerEventOption {
  id: string;
  name: string;
  isArchived: boolean;
}

export interface OrganizerEventTicket {
  id: string;
  name: string;
  description: string;
  pricePaise: number;
  currency: string;
  quantityTotal: number;
  quantitySold: number;
  quantityReserved: number;
  available: number;
}

export interface OrganizerEventCategory {
  id: string;
  name: string;
  distance: string | null;
  description: string | null;
  ageMin?: number | null;
  ageMax?: number | null;
  entryType: "singles" | "doubles" | "team";
  participantsPerEntry: number;
  teamSizeMin?: number | null;
  teamSizeMax?: number | null;
  tickets: OrganizerEventTicket[];
}

export interface OrganizerTournamentRound {
  id: string;
  eventId: string;
  categoryId: string;
  name: string;
  position: number;
  createdAt: string;
  updatedAt: string;
}

export interface OrganizerCourt {
  id: string;
  eventId: string;
  name: string;
  createdAt: string;
}

export interface OrganizerMatchMember {
  regParticipantId: string;
  name: string;
}

export interface OrganizerMatchEntry {
  registrationId: string;
  registrationReference: string | null;
  participantName: string;
  participantNames?: string[];
  members?: OrganizerMatchMember[];
  participantCount?: number;
  teamName: string | null;
  displayName: string;
  ticketName: string;
  categoryId: string | null;
}

export interface MatchBout {
  id: string;
  matchId: string;
  eventId: string;
  courtId: string | null;
  court: { id: string; name: string } | null;
  playerARegParticipantId: string | null;
  playerBRegParticipantId: string | null;
  playerAName: string | null;
  playerBName: string | null;
  status: "scheduled" | "in_progress" | "completed";
  winner: "player_a" | "player_b" | "draw" | null;
  scoreA: number | null;
  scoreB: number | null;
  scheduledTime: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface OrganizerMatchPlayer {
  regParticipantId: string;
  name: string;
}

export interface OrganizerMatch {
  id: string;
  eventId: string;
  category: { id: string; name: string; entryType?: "singles" | "doubles" | "team" };
  entryA: OrganizerMatchEntry;
  entryB: OrganizerMatchEntry;
  matchType?: "singles" | "doubles" | null;
  playersA?: OrganizerMatchPlayer[] | null;
  playersB?: OrganizerMatchPlayer[] | null;
  court: { id: string; name: string };
  roundId: string | null;
  round: { id: string; name: string; position: number } | null;
  roundLabel: string;
  bracketPosition: number | null;
  autoAdvance: boolean;
  nextMatchId: string | null;
  nextMatchSlot: "entry_a" | "entry_b" | null;
  scheduledTime: string | null;
  durationMinutes?: number;
  status: "scheduled" | "in_progress" | "completed";
  winner: "entry_a" | "entry_b" | null;
  winnerBy?: "bouts" | "manual" | null;
  resultApproved: boolean;
  resultApprovedAt: string | null;
  createdAt: string;
  updatedAt: string;
  gamesToWin: number;
  pointsPerGame: number;
  games: Array<{ gameNumber: number; scoreA: number; scoreB: number }>;
  bouts?: MatchBout[];
}

export interface TeamStanding {
  displayName?: string;
  registrationId: string;
  teamName: string;
  captainName: string;
  matchesPlayed: number;
  wins: number;
  draws: number;
  losses: number;
  points: number;
}

export interface PublicMatchResult {
  id: string;
  category: { id: string; name: string };
  roundId?: string | null;
  round?: { id: string; name: string; position: number } | null;
  roundLabel: string;
  court: { name: string };
  scheduledTime: string | null;
  durationMinutes?: number;
  status: "scheduled" | "in_progress" | "completed";
  resultApproved: true;
  approvedAt: string;
  finalStatus: "Final";
  winner: "entry_a" | "entry_b" | null;
  entryA: { displayName: string };
  entryB: { displayName: string };
  gamesToWin: number;
  pointsPerGame: number;
  games: Array<{ gameNumber: number; scoreA: number; scoreB: number }>;
}

export interface PublicEventResults {
  event: { id: string; title: string; date: string; category: string };
  categories: Array<{ id: string; name: string; distance: string | null; entryType?: "singles" | "doubles" | "team" }>;
  matches: PublicMatchResult[];
}

export interface PublicEventAnnouncement {
  id: string;
  title: string;
  body: string;
  publishedAt: string | null;
  updatedAt: string | null;
  isPinned: boolean;
}

export interface PublicEventAnnouncements {
  event: { id: string; title: string; date: string; category: string };
  announcements: PublicEventAnnouncement[];
}

export interface OrganizerScoringConfig {
  categoryId: string;
  categoryName: string;
  gamesToWin: number;
  pointsPerGame: number;
}

export interface OrganizerScoringConfigResponse {
  categories: OrganizerScoringConfig[];
}

export interface OrganizerEvent {
  id: string;
  organizationId: string;
  name: string;
  sport: string;
  sportConfig?: { tournament_format?: "league" | "knockout" | "league_knockout"; [key: string]: unknown };
  description: string;
  eventDate: string;
  eventEndDate?: string | null;
  location: {
    name: string | null;
    address: string | null;
    city: string | null;
    state: string | null;
    country: string | null;
  };
  bannerUrl: string | null;
  status: string;
  registrationOpen: string | null;
  registrationClose: string | null;
  registrationStatus: "open" | "closed";
  allowUnder18?: boolean;
  archivedAt: string | null;
  isArchived: boolean;
  participants: number;
  totalParticipants: number;
  lockedParticipants: number;
  visibility: OrganizerVisibility | null;
  maxParticipants: number;
  rules: string[];
  categories: OrganizerEventCategory[];
  fieldConfig: EventFieldConfig;
  addonConfig: EventAddonConfig;
  waiver?: { enabled?: boolean; title?: string; text?: string };
  pickupPoints?: { enabled?: boolean; required?: boolean; points?: Array<{ id: string; name: string; description?: string; address?: string }> };
  operationalFeatures?: { bibNumbersEnabled: boolean; resultsEnabled: boolean };
  paymentSettings: {
    method: string;
    upiId: string;
    payeeName: string;
    instructions: string;
    qrImageUrl: string | null;
    qrImageExpiresAt: string | null;
  } | null;
  adminFeatureOverride?: boolean;
}

export interface RegistrationRefundInfo {
  refund: {
    id: string;
    status: string;
    requestedRefundAmount: number;
    approvedRefundAmount: number | null;
    refundUtr: string | null;
    organizerComments: string | null;
    requestedAt: string | null;
    refundedAt: string | null;
  } | null;
}

export interface OrganizerEventDashboard {
  event: OrganizerEvent;
  inventory: { total: number; sold: number; reserved: number; available: number };
  registrations: {
    total: number;
    awaitingPayment: number;
    pendingApproval: number;
    pendingVerification: number;
    confirmed: number;
    checkedIn: number;
    rejected: number;
    expired: number;
  };
  payments: {
    pending: number;
    referenceSubmitted: number;
    approved: number;
    notRequired: number;
    rejected: number;
    expired: number;
    approvedAmountPaise: number;
  };
  byTicket: Array<{
    ticketId: string;
    categoryId: string;
    categoryName: string;
    ticketName: string;
    pricePaise: number;
    quantityTotal: number;
    quantitySold: number;
    quantityReserved: number;
    available: number;
    confirmedQuantity: number;
    pendingQuantity: number;
    checkedInQuantity: number;
  }>;
  byCategory: Array<{
    categoryId: string;
    categoryName: string;
    distance: string | null;
    capacity: number;
    registrationCount: number;
    totalQuantity: number;
    confirmedQuantity: number;
    pendingQuantity: number;
    checkedInQuantity: number;
  }>;
  overview: {
    confirmedParticipants: number;
    totalConfirmedParticipants: number;
    lockedConfirmedParticipants: number;
    registrationLimit: number | null;
    visibility: OrganizerVisibility;
    totalRegistrationRecords: number;
    approvedAmountPaise: number;
    ticketsSold: number;
    checkInRate: number;
    signupsToday: number;
    paymentSuccessRate: number;
  };
  signupTrend: Array<{
    date: string;
    registrations: number;
    quantity: number;
    confirmedQuantity: number;
  }>;
  recentRegistrations: Array<{
    id: string;
    registrationReference: string;
    participant: { name: string; email: string | null; phone: string | null };
    ticket: { name: string; category: string | null };
    amountPaise: number;
    status: string;
    paymentStatus: string;
    checkInStatus: string;
    createdAt: string;
  }>;
  byAddon: Array<{
    addonId: string;
    addonName: string;
    type: "single_select" | "quantity";
    pricePaise: number;
    totalQuantity: number;
    totalRevenuePaise: number;
    byOption: Array<{ option: string; count: number }>;
    entries: Array<{
      registrationReference: string | null;
      participantName: string;
      quantity: number;
      amountPaise: number;
      selection: string | null;
      checkedIn: boolean;
    }>;
  }>;
}


export function useEvents() {
  return useQuery({
    queryKey: ["public-events", "list"],
    queryFn: ({ signal }) => fetchPublicEvents(signal),
    staleTime: 60_000,
    gcTime: 10 * 60_000,
  });
}

const PUBLIC_EVENTS_KEY = ["public-events", "list"] as const;

async function fetchPublicEvents(signal?: AbortSignal): Promise<SportEvent[]> {
  const response = await apiRequest<V2PublicEventList>("/events?limit=48", {
    signal,
    cacheClass: "public",
  });
  return response.events.map(toSportEvent);
}

function searchPublicEvents(events: SportEvent[], filters: { q: string; sport: string; city: string; timing: string; page: number; pageSize: number }): PublicEventSearchResponse {
  const query = filters.q.trim().toLowerCase();
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(new Date());
  const filtered = events.filter((event) => {
    const matchesQuery = !query || [event.title, event.location, event.category].join(" ").toLowerCase().includes(query);
    const matchesSport = filters.sport === "ALL" || event.category === filters.sport;
    const matchesCity = filters.city === "ALL" || event.location === filters.city;
    const matchesTiming = filters.timing === "ALL"
      || (filters.timing === "PAST" ? event.date < today : event.date >= today);
    return matchesQuery && matchesSport && matchesCity && matchesTiming;
  });
  const start = (filters.page - 1) * filters.pageSize;
  return {
    items: filtered.slice(start, start + filters.pageSize),
    page: filters.page,
    pageSize: filters.pageSize,
    total: filtered.length,
    sports: [...new Set(events.map((event) => event.category))].sort(),
    cities: [...new Set(events.map((event) => event.location))].sort(),
  };
}

export function useEventSearch(filters: { q: string; sport: string; city: string; timing: string; page: number; pageSize: number }) {
  return useQuery({
    queryKey: PUBLIC_EVENTS_KEY,
    queryFn: ({ signal }) => fetchPublicEvents(signal),
    select: (events) => searchPublicEvents(events, filters),
    staleTime: 60_000,
    gcTime: 10 * 60_000,
    placeholderData: (previous) => previous,
  });
}

export interface PublicEventSearchResponse {
  items: SportEvent[];
  page: number;
  pageSize: number;
  total: number;
  sports: string[];
  cities: string[];
}

export function useEvent(eventId: string | undefined) {
  return useQuery({
    queryKey: ["public-events", eventId],
    enabled: Boolean(eventId),
    queryFn: async ({ signal }) => toSportEvent(await apiRequest<V2PublicEvent>(`/events/${eventId}`, { signal, cacheClass: "public" })),
    staleTime: 60_000,
    gcTime: 10 * 60_000,
  });
}

export function usePublicEventResults(eventId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: ["public-event-results", eventId],
    enabled: Boolean(eventId) && enabled,
    queryFn: () => apiRequest<PublicEventResults>(`/events/${eventId}/results`),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
}

export function usePublicEventAnnouncements(eventId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: ["public-event-announcements", eventId],
    enabled: Boolean(eventId) && enabled,
    queryFn: () => apiRequest<PublicEventAnnouncements>(`/events/${eventId}/announcements`),
  });
}

async function fetchAdminOrganizerEvents(): Promise<V2OrganizerEvent[]> {
  type AdminEventPage = { items: Array<{ organization?: { id?: string } }>; total: number };
  const pageSize = 100;
  const firstPage = await apiRequest<AdminEventPage>(`/admin/events?archived=false&page=1&page_size=${pageSize}`);
  const pageCount = Math.max(1, Math.ceil(firstPage.total / pageSize));
  const pages = await Promise.all([
    firstPage,
    ...Array.from({ length: pageCount - 1 }, (_, index) => apiRequest<AdminEventPage>(`/admin/events?archived=false&page=${index + 2}&page_size=${pageSize}`)),
  ]);
  const organizationIds = [...new Set(pages.flatMap((page) => page.items.map((item) => item.organization?.id).filter((id): id is string => Boolean(id))))];
  const organizationPages = await Promise.all(organizationIds.map((organizationId) => apiRequest<{ events: V2OrganizerEvent[] }>(`/organizations/${encodeURIComponent(organizationId)}/events`)));
  return organizationPages.flatMap((page) => page.events);
}

async function fetchOrganizerEvents(role?: string): Promise<V2OrganizerEvent[]> {
  if (role === "admin") return fetchAdminOrganizerEvents();
  const { organizations } = await apiRequest<V2OrganizationList>("/organizations");
  const memberships = organizations.filter((organization) => organization.status === "active");
  const pages = await Promise.all(memberships.map((organization) => apiRequest<{ events: V2OrganizerEvent[] }>(`/organizations/${encodeURIComponent(organization.organizationId)}/events`)));
  return pages.flatMap((page) => page.events);
}

export function useOrganizerEvents(role?: string) {
  return useQuery({
    queryKey: ["organizer-events", role],
    enabled: Boolean(role),
    queryFn: async () => (await fetchOrganizerEvents(role)).map((event) => toOrganizerEvent(event)),
  });
}

export function useOrganizerEventOptions(role?: string) {
  return useQuery({
    queryKey: ["organizer-event-options", role],
    enabled: Boolean(role),
    staleTime: 30_000,
    queryFn: async () => {
      const events = await fetchOrganizerEvents(role);
      return events.map((event) => ({ id: event.eventId, name: event.name, isArchived: event.status === "archived" }));
    },
  });
}

function toOrganizerEvent(event: V2OrganizerEvent): OrganizerEvent {
  const eventDate = epochDate(event.startsAtEpoch);
  const eventEndDate = epochDate(event.endsAtEpoch);
  const ticket = event.ticket ?? {
    ticketId: `ticket-${event.eventId}`,
    name: "General admission",
    pricePaise: 0,
    currency: "INR",
  };
  const inventory = event.inventory ?? { capacity: event.capacity, held: 0, confirmed: 0 };
  const compatibility = event.compatibility;
  const categories = compatibilityCategories(compatibility?.categories, ticket.name, ticket.ticketId, ticket.pricePaise, inventory.capacity);
  return {
    id: event.eventId,
    organizationId: event.organizationId,
    name: event.name,
    sport: event.sport,
    description: compatibility?.description || `${event.name} on SportPass India.`,
    eventDate,
    eventEndDate: eventEndDate === eventDate ? null : eventEndDate,
    location: { name: (compatibility?.location as { name?: string } | undefined)?.name || "SportPass India", address: (compatibility?.location as { address?: string | null } | undefined)?.address || null, city: (compatibility?.location as { city?: string | null } | undefined)?.city || null, state: (compatibility?.location as { state?: string | null } | undefined)?.state || null, country: (compatibility?.location as { country?: string | null } | undefined)?.country || "India" },
    bannerUrl: compatibility?.bannerUrl || null,
    status: event.status,
    registrationOpen: event.registrationOpen ? new Date(event.registrationStartEpoch * 1000).toISOString() : null,
    registrationClose: new Date(event.registrationEndEpoch * 1000).toISOString(),
    registrationStatus: event.registrationOpen ? "open" : "closed",
    archivedAt: null,
    isArchived: event.status === "archived",
    participants: inventory.confirmed,
    totalParticipants: inventory.confirmed,
    lockedParticipants: 0,
    visibility: null,
    maxParticipants: inventory.capacity,
    rules: compatibility?.rules || [],
    categories: categories.map((category) => ({ ...category, tickets: category.tickets.map((item) => ({ id: item.id, name: item.name, description: item.description, pricePaise: item.pricePaise, currency: "INR", quantityTotal: item.available, quantitySold: 0, quantityReserved: 0, available: item.available })) })),
    fieldConfig: compatibility?.fieldConfig || { fields: [] },
    addonConfig: compatibility?.addonConfig || { addons: [] },
    waiver: compatibility?.waiver,
    pickupPoints: compatibility?.pickupPoints,
    operationalFeatures: compatibility?.operationalFeatures || { bibNumbersEnabled: false, resultsEnabled: false },
    paymentSettings: compatibility?.paymentSettings ? {
      method: compatibility.paymentSettings.method || "DIRECT_UPI",
      upiId: compatibility.paymentSettings.upiId,
      payeeName: compatibility.paymentSettings.payeeName,
      instructions: compatibility.paymentSettings.instructions,
      qrImageUrl: compatibility.paymentSettings.qrImageUrl ?? null,
      qrImageExpiresAt: compatibility.paymentSettings.qrImageExpiresAt ?? null,
    } : null,
  };
}

export function useOrganizerCourts(eventId: string | undefined, enabled = Boolean(eventId)) {
  return useQuery({
    queryKey: ["organizer-courts", eventId],
    enabled: Boolean(eventId) && enabled,
    queryFn: () => apiRequest<OrganizerCourt[]>(`/organizer/events/${eventId}/courts`),
  });
}

export function useOrganizerScoringConfig(eventId: string | undefined, enabled = Boolean(eventId)) {
  return useQuery({
    queryKey: ["organizer-scoring-config", eventId],
    enabled: Boolean(eventId) && enabled,
    queryFn: () => apiRequest<OrganizerScoringConfigResponse>(`/organizer/events/${eventId}/scoring-config`),
  });
}

export function useOrganizerMatchEntries(eventId: string | undefined, categoryId: string | undefined) {
  return useQuery({
    queryKey: ["organizer-match-entries", eventId, categoryId],
    enabled: Boolean(eventId && categoryId),
    queryFn: () => apiRequest<OrganizerMatchEntry[]>(`/organizer/events/${eventId}/match-entries?category_id=${categoryId}`),
  });
}

export function useOrganizerTournamentRounds(eventId: string | undefined, categoryId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: ["organizer-tournament-rounds", eventId, categoryId],
    enabled: enabled && Boolean(eventId && categoryId),
    queryFn: () => apiRequest<OrganizerTournamentRound[]>(`/organizer/events/${eventId}/tournament-rounds?category_id=${categoryId}`),
  });
}

export function useOrganizerMatches(eventId: string | undefined) {
  return useQuery({
    queryKey: ["organizer-matches", eventId],
    enabled: Boolean(eventId),
    queryFn: () => apiRequest<OrganizerMatch[]>(`/organizer/events/${eventId}/matches`),
  });
}

export function useOrganizerBouts(eventId: string | undefined, matchId: string | undefined) {
  return useQuery({
    queryKey: ["organizer-bouts", eventId, matchId],
    enabled: Boolean(eventId && matchId),
    queryFn: () => apiRequest<MatchBout[]>(`/organizer/events/${eventId}/matches/${matchId}/bouts`),
  });
}

export function useOrganizerStandings(eventId: string | undefined, categoryId: string | undefined) {
  return useQuery({
    queryKey: ["organizer-standings", eventId, categoryId],
    enabled: Boolean(eventId && categoryId),
    queryFn: () => apiRequest<TeamStanding[]>(`/organizer/events/${eventId}/categories/${categoryId}/standings`),
  });
}

export function usePublicStandings(eventId: string | undefined, categoryId: string | undefined) {
  return useQuery({
    queryKey: ["public-standings", eventId, categoryId],
    enabled: Boolean(eventId && categoryId),
    queryFn: () => apiRequest<TeamStanding[]>(`/events/${eventId}/categories/${categoryId}/standings`),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
}

export function useOrganizerEventDashboard(eventId: string | undefined) {
  return useQuery({
    queryKey: ["organizer-event-dashboard", eventId],
    enabled: Boolean(eventId),
    queryFn: () => apiRequest<OrganizerEventDashboard>(`/organizer/events/${eventId}/dashboard`),
  });
}

export function useRegistrationRefund(registrationId: string | undefined) {
  return useQuery({
    queryKey: ["registration-refund", registrationId],
    enabled: Boolean(registrationId),
    staleTime: 30_000,
    queryFn: () => apiRequest<RegistrationRefundInfo>(
      `/organizer/registrations/${registrationId}/refund`
    ),
  });
}
