import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import type { ComponentType } from "react";
import { apiRequest } from "@/lib/api";
import { launchCashfree } from "@/lib/cashfree";

const location = vi.hoisted(() => ({ search: "" }));
const auth = vi.hoisted(() => ({ user: { id: "user-1" } as { id: string } | null, isParticipant: true, isInitialized: true }));
const navigate = vi.hoisted(() => vi.fn());
const event = vi.hoisted(() => ({ id: "event", title: "Race", date: "2027-10-10", tiers: [], paymentCollectionMethod: "CASHFREE_MANAGED", registrationStatus: "closed" }));
vi.mock("@/components/Layout", () => ({ Layout: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }));
vi.mock("react-router-dom", () => ({ useParams: () => ({ eventId: "event" }), useLocation: () => ({ pathname: "/checkout/event", search: location.search }), useNavigate: () => navigate }));
vi.mock("@/hooks/useEvents", () => ({ useEvent: () => ({ data: event, isLoading: false, isError: false }) }));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("@/lib/api", () => ({ apiRequest: vi.fn() }));
vi.mock("@/lib/cashfree", () => ({ launchCashfree: vi.fn() }));
vi.mock("@/lib/scroll", () => ({ scrollToTop: vi.fn() }));

let Checkout: ComponentType;
const pending = { registrationId: "registration-1", status: "pending_payment", paymentStatus: "pending", paymentSessionStatus: "pending" };
const ready = { ...pending, paymentSessionStatus: "ready", checkoutToken: "session-1", paymentProviderEnvironment: "sandbox" };

beforeAll(async () => {
  vi.stubEnv("VITE_API_BASE_URL", "https://api.example");
  Checkout = (await import("@/pages/Checkout")).default;
});
afterAll(() => vi.unstubAllEnvs());
beforeEach(() => {
  vi.useFakeTimers();
  auth.user = { id: "user-1" };
  auth.isInitialized = true;
  location.search = "";
  navigate.mockReset();
  sessionStorage.clear();
  vi.mocked(apiRequest).mockReset().mockResolvedValue(pending);
  vi.mocked(launchCashfree).mockReset().mockResolvedValue({});
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); });

function save(guest = false) {
  const child = { registrationReference: "REG-1", confirmationToken: guest ? "guest-secret" : "", v2RegistrationId: "registration-1", v2RegistrationMode: guest ? "guest" : "account", amountPaise: 2000, status: "awaiting_payment", paymentStatus: "pending", event: { id: "event", name: "Race", date: "2027-10-10", location: "Mysuru" }, paymentSettings: null, paymentCollectionMethod: "CASHFREE_MANAGED" };
  sessionStorage.setItem("sportpass_cashfree_checkout_event", JSON.stringify({ ...child, registrations: [child] }));
}
async function tick(ms = 500) { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); }
async function click(name: string) { await act(async () => { fireEvent.click(screen.getByRole("button", { name })); }); }

it.each([false, true])("polls the correct account/guest endpoint and launches only once (guest=%s)", async (guest) => {
  save(guest);
  vi.mocked(apiRequest).mockResolvedValueOnce(pending).mockResolvedValue(ready);
  render(<Checkout />);
  await tick();
  expect(apiRequest).toHaveBeenCalledWith(guest ? "/guest/registrations/registration-1/status" : "/registrations/registration-1", ...(guest ? [{ method: "POST", body: JSON.stringify({ confirmationToken: "guest-secret" }) }] : []));
  await tick(1000);
  expect(launchCashfree).toHaveBeenCalledWith("session-1", "sandbox");
  await tick(30000);
  expect(launchCashfree).toHaveBeenCalledTimes(1);
});

it("allows a manual retry after Cashfree returns without redirect or error", async () => {
  save();
  vi.mocked(apiRequest).mockResolvedValue(ready);
  render(<Checkout />);
  await tick();
  expect(launchCashfree).toHaveBeenCalledTimes(1);
  await click("Pay online");
  expect(launchCashfree).toHaveBeenCalledTimes(2);
  await tick(20000);
  expect(launchCashfree).toHaveBeenCalledTimes(2);
});

it("reopens the existing Cashfree session after a provider-confirmed failed attempt", async () => {
  save();
  vi.mocked(apiRequest).mockResolvedValue({ ...ready, paymentAttemptStatus: "failed", paymentAttemptFailureCode: "user_dropped" });
  render(<Checkout />);
  await tick();
  expect(screen.getByText("Payment wasn’t completed")).toBeInTheDocument();
  await click("Try payment again");
  expect(launchCashfree).toHaveBeenCalledWith("session-1", "sandbox");
  expect(launchCashfree).toHaveBeenCalledTimes(1);
});

it("blocks overlapping automatic/manual launches while the SDK is unresolved", async () => {
  save();
  vi.mocked(apiRequest).mockResolvedValue(ready);
  let finish!: (value: object) => void;
  vi.mocked(launchCashfree).mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  render(<Checkout />);
  await tick();
  expect(launchCashfree).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Connecting to secure payment")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Pay online" })).not.toBeInTheDocument();
  await act(async () => finish({}));
});

it.each([false, true])("resumes a failed session and restarts bounded polling (guest=%s)", async (guest) => {
  save(guest);
  vi.mocked(apiRequest).mockResolvedValue({ ...pending, paymentSessionStatus: "failed" });
  render(<Checkout />);
  await tick();
  vi.mocked(apiRequest).mockImplementation(async (path) => path.endsWith("/resume") ? { ...pending, retryQueued: true, retryState: "queued", retryAfterSeconds: 15 } : { ...pending, paymentSessionStatus: "failed" });
  await click("Retry payment session");
  expect(apiRequest).toHaveBeenCalledWith(guest ? "/guest/registrations/registration-1/resume" : "/registrations/registration-1/resume", { method: "POST", ...(guest ? { body: JSON.stringify({ confirmationToken: "guest-secret" }) } : {}) });
  vi.mocked(apiRequest).mockResolvedValue(ready);
  await tick();
  expect(launchCashfree).toHaveBeenCalledTimes(1);
});

it("bounds pending checks, auto-resumes once, and shows recovery state", async () => {
  save();
  render(<Checkout />);
  await tick(30000);
  expect(apiRequest).toHaveBeenCalledTimes(13);
  expect(apiRequest).toHaveBeenCalledWith("/registrations/registration-1/resume", { method: "POST" });
  expect(screen.getByText("Payment setup is taking longer")).toBeInTheDocument();
  await click("Retry secure payment");
  const count = vi.mocked(apiRequest).mock.calls.length;
  await tick();
  expect(apiRequest).toHaveBeenCalledTimes(count + 1);
});

it("verifies a V2 account return without a guest token and never auto-relaunches", async () => {
  save();
  location.search = "?cashfree_return=1";
  vi.mocked(apiRequest).mockResolvedValue(ready);
  render(<Checkout />);
  await tick(15000);
  expect(apiRequest).toHaveBeenCalledWith("/registrations/registration-1");
  expect(launchCashfree).not.toHaveBeenCalled();
  expect(screen.queryByText("We could not restore this checkout")).not.toBeInTheDocument();
});

it.each(["captured", "needs_review", "refunded"])("stops polling and never launches for %s", async (paymentStatus) => {
  save();
  vi.mocked(apiRequest).mockResolvedValue({ ...ready, paymentStatus });
  render(<Checkout />);
  await tick(60000);
  expect(apiRequest).toHaveBeenCalledTimes(paymentStatus === "captured" ? 2 : 1);
  expect(launchCashfree).not.toHaveBeenCalled();
});

it("shows confirmation while capture is verified and opens the QR confirmation", async () => {
  save();
  vi.mocked(apiRequest).mockResolvedValue({ ...ready, paymentStatus: "captured" });
  render(<Checkout />);
  await tick();
  expect(screen.getByText("Confirming payment with Cashfree")).toBeInTheDocument();
  expect(navigate).toHaveBeenCalledWith("/confirmation", expect.objectContaining({ state: expect.objectContaining({ paymentStatus: "paid" }) }));
  expect(sessionStorage.getItem("sportpass_cashfree_checkout_event")).toBeNull();
});

it("does not restore a completed checkout when returning to the event", async () => {
  save();
  sessionStorage.setItem("sportpass_v2_confirmation", JSON.stringify({
    event: { id: "event" },
    v2RegistrationId: "registration-1",
    status: "confirmed",
    paymentStatus: "paid",
  }));

  render(<Checkout />);
  await tick();

  expect(sessionStorage.getItem("sportpass_cashfree_checkout_event")).toBeNull();
  expect(launchCashfree).not.toHaveBeenCalled();
  expect(screen.queryByText("Pay securely with Cashfree")).not.toBeInTheDocument();
});

it("stops requests after unmount", async () => {
  save();
  const view = render(<Checkout />);
  await tick();
  view.unmount();
  await tick(60000);
  expect(apiRequest).toHaveBeenCalledTimes(1);
});

it("waits for account restoration before verifying a return", async () => {
  save();
  location.search = "?cashfree_return=1";
  auth.isInitialized = false;
  auth.user = null;
  const view = render(<Checkout />);
  await tick(10000);
  expect(apiRequest).not.toHaveBeenCalled();
  auth.isInitialized = true;
  auth.user = { id: "user-1" };
  view.rerender(<Checkout />);
  await tick();
  expect(apiRequest).toHaveBeenCalledWith("/registrations/registration-1/reconcile", { method: "POST" });
  expect(launchCashfree).not.toHaveBeenCalled();
});

it("preserves the booking and return destination when sign-in is needed", async () => {
  save();
  auth.user = null;
  location.search = "?cashfree_return=1";
  render(<Checkout />);
  await tick();
  expect(apiRequest).not.toHaveBeenCalled();
  await click("Sign in to continue");
  expect(navigate).toHaveBeenCalledWith("/login", { state: { from: "/checkout/event?cashfree_return=1" } });
  expect(sessionStorage.getItem("sportpass_cashfree_checkout_event")).toContain("registration-1");
});

it("verifies guest returns without an account and recovers from reconciliation failure", async () => {
  save(true);
  auth.user = null;
  location.search = "?cashfree_return=1";
  vi.mocked(apiRequest).mockRejectedValue(new Error("offline"));
  render(<Checkout />);
  await tick();
  expect(screen.getByText("Unable to check payment status")).toBeInTheDocument();
  vi.mocked(apiRequest).mockImplementation(async (path) => {
    if (path.endsWith("/reconcile")) throw new Error("unavailable");
    return { ...ready, paymentStatus: "captured" };
  });
  await click("Check payment status");
  expect(navigate).toHaveBeenCalledWith("/confirmation", expect.anything());
  expect(launchCashfree).not.toHaveBeenCalled();
});

it("restarts bounded polling after a manual check without reopening Cashfree", async () => {
  save();
  location.search = "?cashfree_return=1";
  render(<Checkout />);
  await tick(60000);
  await click("Check payment status");
  const count = vi.mocked(apiRequest).mock.calls.length;
  await tick(1000);
  expect(vi.mocked(apiRequest).mock.calls.length).toBeGreaterThan(count);
  expect(launchCashfree).not.toHaveBeenCalled();
});
