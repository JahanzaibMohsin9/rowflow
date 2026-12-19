// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import SampleView, { type Sample } from "./SampleView";

const data: Sample = {
  currency: "BRL",
  queries: { joined: "join", grouped: "group", distinct: "distinct" },
  orders: [
    {
      id: "RF-1042",
      items: 2,
      payments: [23939, 23939],
      expected: 47878,
      results: { joined: 95756, distinct: 23939, grouped: 47878 },
    },
    {
      id: "RF-1046",
      items: 1,
      payments: [],
      expected: null,
      results: { joined: null, distinct: null, grouped: null },
    },
    {
      id: "RF-1047",
      items: 8,
      payments: [100],
      expected: 100,
      results: { joined: 800, distinct: 100, grouped: 100 },
    },
  ],
};

afterEach(cleanup);

it("traces equal payments through duplication, distinct-value loss and grouping", () => {
  render(<SampleView data={data} />);
  const flow = within(screen.getByRole("region", { name: "Pinned order trace" }));
  const first = flow.getByRole("button", { name: /Payment 1 .* counted 2 times/ });
  fireEvent.click(first);
  expect(first.getAttribute("aria-pressed")).toBe("true");
  fireEvent.click(flow.getByRole("button", { name: "Replay flow" }));
  expect(first.getAttribute("aria-pressed")).toBe("false");
  expect(flow.getByText("R$ 957.56")).toBeTruthy();
  expect(flow.getAllByText("Item 2")).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Distinct amounts" }));
  expect(flow.getByText("Skipped")).toBeTruthy();
  expect(flow.getByText("Understated by R$ 239.39")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Group by order" }));
  expect(flow.getByText("Matched")).toBeTruthy();
  expect(flow.getAllByText("Counted")).toHaveLength(2);
  expect(flow.getAllByText("R$ 478.78")).toHaveLength(2);
});

it("shows missing payments as missing and summarizes only the repeated tail", () => {
  render(<SampleView data={data} />);
  fireEvent.change(screen.getByLabelText("Evidence filter"), { target: { value: "missing" } });
  const ledger = within(screen.getByRole("region", { name: "Evidence" }));
  expect(ledger.queryByText("RF-1042")).toBeNull();
  fireEvent.click(ledger.getByText("RF-1046"));
  expect(screen.getByText("No payments for this order")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Next order"));
  expect(screen.getByText("5 rows")).toBeTruthy();
  expect(screen.getByText("R$ 5.00")).toBeTruthy();
  expect(screen.getByText("Overstated by R$ 7.00")).toBeTruthy();
});
