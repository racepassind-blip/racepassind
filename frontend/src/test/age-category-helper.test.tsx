import { fireEvent, render, screen, cleanup } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { AgeCategoryHelper } from "@/components/AgeCategoryHelper";

afterEach(cleanup);
it("helps select a category before checkout and updates when DOB changes", () => {
  render(<AgeCategoryHelper eventDate="2026-09-25" categories={[{ name: "Junior", ageMax: 17 }, { name: "Adult", ageMin: 18 }]} />);
  fireEvent.click(screen.getByRole("button", { name: /find your age category/i }));
  const input = screen.getByLabelText(/date of birth/i);
  fireEvent.change(input, { target: { value: "2010-01-01" } });
  expect(screen.getByText("Junior")).toBeTruthy();
  expect(screen.queryByText("Adult")).toBeNull();
  fireEvent.change(input, { target: { value: "2000-01-01" } });
  expect(screen.getByText("Adult")).toBeTruthy();
  expect(screen.queryByText("Junior")).toBeNull();
});
it("does not show a helper without configured age rules", () => {
  const { container } = render(<AgeCategoryHelper eventDate="2026-09-25" categories={[{ name: "Open" }]} />);
  expect(container.textContent).toBe("");
});
