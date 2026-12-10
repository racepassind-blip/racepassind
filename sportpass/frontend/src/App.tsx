import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation, useParams } from "react-router-dom";
import { Toaster as Sonner } from "@/components/ui/sonner";
import { Toaster } from "@/components/ui/toaster";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ProtectedRoute } from "@/components/ProtectedRoute";
import { ScrollToTop } from "@/components/ScrollToTop";
import { GlobalLoadingIndicator } from "@/components/GlobalLoadingIndicator";
import { AuthProvider } from "@/contexts/AuthContext";
import Index from "./pages/Index";
import Login from "./pages/Login";
import EventDetail from "./pages/EventDetail";
import PublicEventResults from "./pages/PublicEventResults";
import ResultAdapter from "./results/ResultAdapter";
import Checkout from "./pages/Checkout";
import CashfreeReturn from "./pages/CashfreeReturn";
import Dashboard from "./pages/Dashboard";
import Events from "./pages/Events";
import DashboardUpcoming from "./pages/DashboardUpcoming";
import DashboardPast from "./pages/DashboardPast";
import DashboardProfile from "./pages/DashboardProfile";
import ParticipantRegistrations from "./pages/ParticipantRegistrations";
import OrganizerInfo from "./pages/OrganizerInfo";
import OrganizerDashboard from "./pages/OrganizerDashboard";
import OrganizerCheckin from "./pages/OrganizerCheckin";
import OrganizerRegistrations from "./pages/OrganizerRegistrations";
import OrganizerEventCreate from "./pages/OrganizerEventCreate";
import OrganizerEventDashboard from "./pages/OrganizerEventDashboard";
import OrganizerEventAddons from "./pages/OrganizerEventAddons";
import OrganizerEventCheckpoints from "./pages/OrganizerEventCheckpoints";
import OrganizerCheckinMatrix from "./pages/OrganizerCheckinMatrix";
import OrganizerManualParticipant from "./pages/OrganizerManualParticipant";
import OrganizerEventCommunications from "./pages/OrganizerEventCommunications";
import OrganizerEventTournament from "./pages/OrganizerEventTournament";
import OrganizerEventTournamentMatches from "./pages/OrganizerEventTournamentMatches";
import OrganizerEventTournamentScoring from "./pages/OrganizerEventTournamentScoring";
import OrganizerEventTournamentResults from "./pages/OrganizerEventTournamentResults";
import OrganizerEventTournamentBracket from "./pages/OrganizerEventTournamentBracket";
import OrganizerEventAllocations from "./pages/OrganizerEventAllocations";
import OrganizerEventStartList from "./pages/OrganizerEventStartList";
import PublicEventNumberList from "./pages/PublicEventNumberList";
import PublicEventStartList from "./pages/PublicEventStartList";
import FederationsAssociationsComingSoon from "./pages/FederationsAssociationsComingSoon";
import OrganizerSetup from "./pages/OrganizerSetup";
import AdminDashboard from "./pages/AdminDashboard";
import AdminObservability from "./pages/AdminObservability";
import AdminEventRecovery from "./pages/AdminEventRecovery";
import AdminEventFeatures from "./pages/AdminEventFeatures";
import AdminOrganizerFees from "./pages/AdminOrganizerFees";
import AdminOrganizerApplications from "./pages/AdminOrganizerApplications";
import AdminOrganizers from "./pages/AdminOrganizers";
import AdminOrganizationEvents from "./pages/AdminOrganizationEvents";
import AdminOrganizerDetail from "./pages/AdminOrganizerDetail";
import AdminCommunication from "./pages/AdminCommunication";
import AdminNotificationReview from "./pages/AdminNotificationReview";
import AdminWhatsAppUsage from "./pages/AdminWhatsAppUsage";
import AdminPayments from "./pages/AdminPayments";
import AdminMfaSetup from "./pages/AdminMfaSetup";
import OrganizerCredits from "./pages/OrganizerCredits";
import OrganizerEventRaceResults from "./pages/OrganizerEventRaceResults";
import Signup from "./pages/Signup";
import Confirmation from "./pages/Confirmation";
import TicketAccess from "./pages/TicketAccess";
import NotFound from "./pages/NotFound";
import PrivacyPolicy from "./pages/TermsAndConditions";
import TermsOfService from "./pages/TermsOfService";
import PrivacyRequest from "./pages/PrivacyRequest";
import AdminPrivacyRequests from "./pages/AdminPrivacyRequests";
import OurStory from "./pages/OurStory";
import OrganizerProducts from "./pages/OrganizerProducts";
import ProductStorefront from "./pages/ProductStorefront";
import Merchandise from "./pages/Merchandise";
import ForgotPassword from "./pages/ForgotPassword";
import ResetPassword from "./pages/ResetPassword";
import PublicEventAnnouncements from "./pages/PublicEventAnnouncements";
import OrganizerEventAnnouncements from "./pages/OrganizerEventAnnouncements";
import OrganizerPayments, { OrganizerFinanceRedirect } from "./pages/OrganizerPayments";
import Workflows from "./pages/Workflows";
import WorkflowEvents from "./pages/WorkflowEvents";
import WorkflowEventDetail from "./pages/WorkflowEventDetail";
import FFSRegistrationForm from "./pages/FFSRegistrationForm";
import FFSParticipantDashboard from "./pages/FFSParticipantDashboard";
import FFSOrganizerDashboard from "./pages/FFSOrganizerDashboard";
import WorkflowOrganizer from "./pages/WorkflowOrganizer";
import { AppErrorBoundary } from "./components/AppErrorBoundary";
import { ThemeProvider } from "./components/theme-provider";
import { ApiError, apiRequest } from "@/lib/api";

function WorkflowAuthGate({ role, children }: { role: "participant" | "organizer"; children: ReactNode }) {
  const location = useLocation();
  const key = role === "organizer" ? "sportpass_ffs_organizer_demo_authenticated" : "sportpass_ffs_demo_authenticated";
  if (!sessionStorage.getItem(key)) {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  }
  return <>{children}</>;
}

function WorkflowEventManager() {
  const { eventId } = useParams();
  return <FFSOrganizerDashboard key={eventId} />;
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      gcTime: 5 * 60_000,
      refetchOnWindowFocus: false,
      retry: (failureCount, error) => {
        if (failureCount >= 2) return false;
        return !(error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 429);
      },
    },
  },
});

function MarketingAttribution() {
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const keys = ["utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content"];
    const attribution = Object.fromEntries(keys.flatMap((key) => {
      const value = params.get(key)?.trim();
      return value ? [[key, value.slice(0, 160)]] : [];
    }));
    if (Object.keys(attribution).length > 0) {
      sessionStorage.setItem("sportpass_utm", JSON.stringify({ ...attribution, captured_at: new Date().toISOString() }));
    }
  }, []);
  return null;
}

function PublicCanonical() {
  const location = useLocation();

  useEffect(() => {
    const indexablePath = location.pathname === "/"
      || ["/events", "/merchandise", "/organizers", "/our-story", "/terms-of-service", "/terms-and-conditions", "/privacy-policy"].includes(location.pathname)
      || /^\/event\/[^/]+$/.test(location.pathname);
    const existing = document.querySelector<HTMLLinkElement>('link[rel="canonical"]');
    if (!indexablePath) {
      existing?.remove();
      return;
    }
    const canonical = `https://sportpassindia.com${location.pathname === "/" ? "/" : location.pathname}`;
    const link = existing ?? document.head.appendChild(document.createElement("link"));
    link.rel = "canonical";
    link.href = canonical;
    const ogUrl = document.querySelector<HTMLMetaElement>('meta[property="og:url"]');
    if (ogUrl) ogUrl.content = canonical;
  }, [location.pathname]);

  return null;
}

function VisitorTelemetry() {
  const location = useLocation();

  useEffect(() => {
    if (location.pathname.startsWith("/admin") || location.pathname.startsWith("/organizer") || location.pathname.startsWith("/dashboard")) return;
    try {
      const storageKey = "sportpass_visitor_id";
      const existing = localStorage.getItem(storageKey);
      const visitorId = existing && /^[A-Za-z0-9_-]{16,128}$/.test(existing)
        ? existing
        : crypto.randomUUID().replace(/-/g, "");
      localStorage.setItem(storageKey, visitorId);
      void apiRequest("/telemetry/page-view", {
        method: "POST",
        body: JSON.stringify({ visitorId, path: location.pathname }),
      }).catch(() => undefined);
    } catch {
      // Analytics must never interfere with the public site when storage is unavailable.
    }
  }, [location.pathname]);

  return null;
}

function MotionObserver() {
  useEffect(() => {
    document.documentElement.classList.add("js");
    if (typeof IntersectionObserver === "undefined") return undefined;

    const reveal = (element: Element) => {
      if (element.getAttribute("data-reveal-observed")) return;
      element.setAttribute("data-reveal-observed", "true");
      element.setAttribute("data-reveal-pending", "true");
      observer.observe(element);
    };

    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const element = entry.target as HTMLElement;
        element.removeAttribute("data-reveal-pending");
        element.setAttribute("data-reveal-visible", "true");
        observer.unobserve(element);
      });
    }, { rootMargin: "0px 0px -10% 0px", threshold: 0.08 });

    const scan = () => document.querySelectorAll("[data-reveal]").forEach(reveal);
    scan();
    const mutations = new MutationObserver(scan);
    mutations.observe(document.body, { childList: true, subtree: true });
    return () => {
      mutations.disconnect();
      observer.disconnect();
      document.documentElement.classList.remove("js");
    };
  }, []);
  return null;
}

function RouteMotion({ children }: { children: ReactNode }) {
  const location = useLocation();
  return <div key={location.pathname} className="ui-route-enter">{children}</div>;
}

const App = () => (
  <AppErrorBoundary>
  <ThemeProvider attribute="class" defaultTheme="light" enableSystem={false} storageKey="sportpass-theme">
  <QueryClientProvider client={queryClient}>
    <TooltipProvider>
      <Toaster />
      <Sonner />
      <GlobalLoadingIndicator />
      <BrowserRouter>
        <MarketingAttribution />
        <PublicCanonical />
        <MotionObserver />
        <AuthProvider>
          <ScrollToTop />
          <VisitorTelemetry />
          <RouteMotion>
          <Routes>
            <Route path="/" element={<Index />} />
            <Route path="/events" element={<Events />} />
            <Route path="/merchandise" element={<Merchandise />} />
            <Route path="/login/*" element={<Login />} />
            <Route path="/signup/*" element={<Signup />} />
            <Route path="/forgot-password" element={<ForgotPassword />} />
            <Route path="/reset-password" element={<ResetPassword />} />
            <Route path="/organizers" element={<OrganizerInfo />} />
            <Route path="/workflows" element={<Workflows />} />
            <Route path="/workflows/events" element={<WorkflowEvents />} />
            <Route path="/workflows/events/:eventId" element={<WorkflowEventDetail />} />
            <Route path="/workflows/events/:eventId/register" element={<FFSRegistrationForm />} />
            <Route path="/workflows/events/ffs-india-2026/participant-dashboard" element={<WorkflowAuthGate role="participant"><FFSParticipantDashboard /></WorkflowAuthGate>} />
            <Route path="/workflows/organizer" element={<WorkflowAuthGate role="organizer"><WorkflowOrganizer /></WorkflowAuthGate>} />
            <Route path="/workflows/events/:eventId/organizer-dashboard" element={<WorkflowAuthGate role="organizer"><WorkflowEventManager /></WorkflowAuthGate>} />
            <Route path="/federations-associations" element={<FederationsAssociationsComingSoon />} />
            <Route path="/event/:id" element={<EventDetail />} />
            <Route path="/event/:eventId/announcements/:announcementId" element={<PublicEventAnnouncements />} />
            <Route path="/event/:eventId/announcements" element={<PublicEventAnnouncements />} />
            <Route path="/event/:id/results" element={<ResultAdapter />} />
            <Route path="/checkout" element={<CashfreeReturn />} />
            <Route path="/checkout/:eventId" element={<Checkout />} />
            <Route path="/checkout/:eventId/:tierId" element={<Checkout />} />
            <Route path="/confirmation" element={<Confirmation />} />
            <Route path="/ticket/:registrationId" element={<TicketAccess />} />
            <Route path="/products/:listingId" element={<ProductStorefront />} />

            {/* Participant routes */}
            <Route path="/dashboard" element={<ProtectedRoute allowedRoles={["participant", "user"]}><Dashboard /></ProtectedRoute>} />
            <Route path="/dashboard/registrations" element={<ProtectedRoute allowedRoles={["participant", "user"]}><ParticipantRegistrations /></ProtectedRoute>} />
            <Route path="/dashboard/upcoming" element={<ProtectedRoute allowedRoles={["participant", "user"]}><DashboardUpcoming /></ProtectedRoute>} />
            <Route path="/dashboard/past" element={<ProtectedRoute allowedRoles={["participant", "user"]}><DashboardPast /></ProtectedRoute>} />
            <Route path="/dashboard/profile" element={<ProtectedRoute allowedRoles={["participant", "user"]}><DashboardProfile /></ProtectedRoute>} />

            {/* Admin routes */}
            <Route path="/admin/mfa" element={<ProtectedRoute allowedRoles={["admin"]}><AdminMfaSetup /></ProtectedRoute>} />
            <Route path="/admin" element={<ProtectedRoute allowedRoles={["admin"]}><AdminDashboard /></ProtectedRoute>} />
            <Route path="/admin/observability" element={<ProtectedRoute allowedRoles={["admin"]}><AdminObservability /></ProtectedRoute>} />
            <Route path="/admin/communication" element={<ProtectedRoute allowedRoles={["admin"]}><AdminCommunication /></ProtectedRoute>} />
            <Route path="/admin/notifications" element={<ProtectedRoute allowedRoles={["admin"]}><AdminNotificationReview /></ProtectedRoute>} />
            <Route path="/admin/whatsapp" element={<ProtectedRoute allowedRoles={["admin"]}><AdminWhatsAppUsage /></ProtectedRoute>} />
            <Route path="/admin/privacy-requests" element={<ProtectedRoute allowedRoles={["admin"]}><AdminPrivacyRequests /></ProtectedRoute>} />
            <Route path="/admin/events" element={<ProtectedRoute allowedRoles={["admin"]}><AdminEventRecovery /></ProtectedRoute>} />
            <Route path="/admin/event-features" element={<ProtectedRoute allowedRoles={["admin"]}><AdminEventFeatures /></ProtectedRoute>} />
            <Route path="/admin/organizer-fees" element={<ProtectedRoute allowedRoles={["admin"]}><AdminOrganizerFees /></ProtectedRoute>} />
            <Route path="/admin/organizer-applications" element={<ProtectedRoute allowedRoles={["admin"]}><AdminOrganizerApplications /></ProtectedRoute>} />
            <Route path="/admin/organizers" element={<ProtectedRoute allowedRoles={["admin"]}><AdminOrganizerApplications /></ProtectedRoute>} />
            <Route path="/admin/organizers/:organizationId/events" element={<ProtectedRoute allowedRoles={["admin"]}><AdminOrganizationEvents /></ProtectedRoute>} />
            <Route path="/admin/organizers/:organizationId" element={<ProtectedRoute allowedRoles={["admin"]}><AdminOrganizerDetail /></ProtectedRoute>} />
            <Route path="/admin/refunds" element={<ProtectedRoute allowedRoles={["admin"]}><AdminPayments initialTab="attention" /></ProtectedRoute>} />
            <Route path="/admin/credits" element={<ProtectedRoute allowedRoles={["admin"]}><AdminPayments initialTab="credits" /></ProtectedRoute>} />
            <Route path="/admin/organizer-pricing" element={<ProtectedRoute allowedRoles={["admin"]}><AdminPayments initialTab="settings" /></ProtectedRoute>} />
            <Route path="/admin/settlements" element={<ProtectedRoute allowedRoles={["admin"]}><AdminPayments initialTab="payouts" /></ProtectedRoute>} />
            <Route path="/admin/payments" element={<ProtectedRoute allowedRoles={["admin"]}><AdminPayments /></ProtectedRoute>} />
            <Route path="/admin/cashfree" element={<ProtectedRoute allowedRoles={["admin"]}><AdminPayments initialTab="transactions" /></ProtectedRoute>} />

            {/* Admin/Organizer routes */}
            <Route path="/organizer" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerDashboard /></ProtectedRoute>} />
            <Route path="/organizer/check-in" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerCheckin /></ProtectedRoute>} />
            <Route path="/organizer/registrations" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerRegistrations /></ProtectedRoute>} />
            <Route path="/organizer/events/new" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventCreate /></ProtectedRoute>} />
            <Route path="/organizer/products" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerProducts /></ProtectedRoute>} />
            <Route path="/organizer/products/:listingId" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerProducts /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/edit" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventCreate /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/checkpoints" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventCheckpoints /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/check-in" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerCheckinMatrix /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/communications" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventCommunications /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/announcements" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventAnnouncements /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/participants/new" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerManualParticipant /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/tournament" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventTournament /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/tournament/matches" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventTournamentMatches /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/tournament/scoring" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventTournamentScoring /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/tournament/results" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventTournamentResults /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/tournament/bracket" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventTournamentBracket /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/allocations" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventAllocations /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/start-list" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventStartList /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/race-results" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventRaceResults /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/finance" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerFinanceRedirect /></ProtectedRoute>} />
            <Route path="/organizer/payments" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerPayments /></ProtectedRoute>} />
            <Route path="/event/:eventId/number-list" element={<PublicEventNumberList />} />
            <Route path="/event/:eventId/start-list" element={<PublicEventStartList />} />
            <Route path="/organizer/events/:eventId" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventDashboard /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/add-ons" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerEventAddons /></ProtectedRoute>} />
            <Route path="/organizer/setup" element={<ProtectedRoute allowedRoles={["organizer"]}><OrganizerSetup /></ProtectedRoute>} />
            <Route path="/organizer/refunds" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerFinanceRedirect refunds /></ProtectedRoute>} />
            <Route path="/organizer/credits" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerCredits /></ProtectedRoute>} />
            <Route path="/organizer/events/:eventId/refunds" element={<ProtectedRoute allowedRoles={["admin", "organizer"]}><OrganizerFinanceRedirect refunds /></ProtectedRoute>} />
            <Route path="/terms-and-conditions" element={<TermsOfService />} />
            <Route path="/privacy-policy" element={<PrivacyPolicy />} />
            <Route path="/privacy-request" element={<PrivacyRequest />} />
            <Route path="/terms-of-service" element={<TermsOfService />} />
            <Route path="/our-story" element={<OurStory />} />

            <Route path="*" element={<NotFound />} />
          </Routes>
          </RouteMotion>
        </AuthProvider>
      </BrowserRouter>
    </TooltipProvider>
  </QueryClientProvider>
  </ThemeProvider>
  </AppErrorBoundary>
);

export default App;
