import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { OrganizerWorkspaceTabs } from "@/components/OrganizerWorkspaceTabs";

afterEach(cleanup);

it("keeps merchandise selected when opening credits without carrying payment filters", () => {
  render(<MemoryRouter initialEntries={["/organizer/payments?scope=merchandise&tab=payouts"]}><OrganizerWorkspaceTabs /></MemoryRouter>);
  expect(screen.getByRole("link", { name: "SportPass Credits" })).toHaveAttribute("href", "/organizer/credits?scope=merchandise");
});

it("returns merchandise credits to merchandise payments", () => {
  render(<MemoryRouter initialEntries={["/organizer/credits?scope=merchandise"]}><OrganizerWorkspaceTabs /></MemoryRouter>);
  expect(screen.getByRole("link", { name: "Payments & Settlements" })).toHaveAttribute("href", "/organizer/payments?scope=merchandise");
});

it("opens event credit activity from event payments", () => {
  render(<MemoryRouter initialEntries={["/organizer/payments"]}><OrganizerWorkspaceTabs /></MemoryRouter>);
  expect(screen.getByRole("link", { name: "SportPass Credits" })).toHaveAttribute("href", "/organizer/credits?scope=events");
});
