import { render, screen, within } from "@testing-library/react";
import { groupByDate, type SlotView } from "../lib/types";
import { SlotList } from "./SlotList";

function slot(id: string, date: string, start: string, end: string, booked = false): SlotView {
  return {
    id,
    date,
    start_time: start,
    end_time: end,
    start_at: `${date}T${start}:00Z`,
    end_at: `${date}T${end}:00Z`,
    status: booked ? "booked" : "available",
    booking: booked
      ? {
          id: `b-${id}`,
          customer_name: "Max Mustermann",
          customer_email: "max@example.com",
          customer_phone: "+4915112345678",
          notes: "",
          preferred_language: null,
          booked_by: "receptionist",
          booked_by_name: "Anna Schmidt",
          call_id: null,
          created_at: "2026-11-01T10:00:00Z",
        }
      : null,
  };
}

const SLOTS = [
  slot("1", "2026-12-01", "09:00", "09:30"),
  slot("2", "2026-12-01", "14:00", "14:30", true),
  slot("3", "2026-12-02", "10:00", "11:00"),
];

describe("groupByDate", () => {
  it("keeps order and groups consecutive dates", () => {
    expect(groupByDate(SLOTS).map((g) => [g.date, g.slots.map((s) => s.id)])).toEqual([
      ["2026-12-01", ["1", "2"]],
      ["2026-12-02", ["3"]],
    ]);
  });
});

describe("SlotList", () => {
  it("renders a section per date with status badges and booking details", () => {
    render(<SlotList slots={SLOTS} renderActions={(s) => <button type="button">act {s.id}</button>} />);
    const first = screen.getByTestId("slot-group-2026-12-01");
    expect(within(first).getByRole("heading")).toHaveTextContent("1 December 2026");
    expect(within(first).getAllByRole("listitem")).toHaveLength(2);
    expect(within(first).getByText("Available")).toBeInTheDocument();
    expect(within(first).getByText("Booked · Max Mustermann")).toBeInTheDocument();
    expect(within(first).getByText(/max@example.com/)).toBeInTheDocument();
    expect(screen.getByTestId("slot-group-2026-12-02")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "act 3" })).toBeInTheDocument();
  });

  it("shows the empty state", () => {
    render(<SlotList slots={[]} emptyText="Nothing here" />);
    expect(screen.getByText("Nothing here")).toBeInTheDocument();
  });
});

describe("formatPhone", () => {
  it("formats German numbers by area code length", async () => {
    const { formatPhone } = await import("../lib/types");
    expect(formatPhone("+493023125100")).toBe("+49 30 23125100");
    expect(formatPhone("+496990009126")).toBe("+49 69 90009126");
    expect(formatPhone("+491512345678")).toBe("+49 151 2345678");
    expect(formatPhone("+4922147101234")).toBe("+49 221 47101234");
    expect(formatPhone("+919876543210")).toBe("+919876543210");
  });

  it("formats UK numbers by area", async () => {
    const { formatPhone } = await import("../lib/types");
    expect(formatPhone("+442079460100")).toBe("+44 20 7946 0100");
    expect(formatPhone("+441614960100")).toBe("+44 161 496 0100");
    expect(formatPhone("+441134960000")).toBe("+44 113 496 0000");
    expect(formatPhone("+447700900123")).toBe("+44 7700 900123");
    expect(formatPhone("+441632960123")).toBe("+44 1632 960123");
    expect(formatPhone("+4412345")).toBe("+4412345");
  });
});
