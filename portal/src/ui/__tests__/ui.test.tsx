import { useState } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import {
  Button,
  ConfirmProvider,
  DataTable,
  Field,
  Input,
  StatusBadge,
  TooltipProvider,
  useConfirm,
} from "../index";

function ConfirmHarness({
  onResult,
  typeToConfirm,
}: {
  onResult: (ok: boolean) => void;
  typeToConfirm?: string;
}) {
  const confirm = useConfirm();
  return (
    <button
      type="button"
      onClick={() =>
        void confirm({
          title: "Confirm action",
          description: "Are you sure?",
          confirmLabel: "Proceed",
          typeToConfirm,
        }).then(onResult)
      }
    >
      Trigger
    </button>
  );
}

describe("UI primitives", () => {
  it("renders Button loading and disabledReason states", () => {
    render(
      <TooltipProvider>
        <Button loading>Saving</Button>
        <Button disabledReason="Admin only">Save</Button>
      </TooltipProvider>
    );
    expect(screen.getByRole("button", { name: "Saving" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("maps StatusBadge raw enums to human labels", () => {
    render(
      <TooltipProvider>
        <StatusBadge status="pr_merged" />
        <StatusBadge status="budget_exhausted" />
      </TooltipProvider>
    );
    expect(screen.getByText("Merged")).toBeInTheDocument();
    expect(screen.getByText("Budget exhausted")).toBeInTheDocument();
  });

  it("enforces typeToConfirm inside ConfirmProvider", async () => {
    const user = userEvent.setup();
    const onResult = vi.fn();
    render(
      <TooltipProvider>
        <ConfirmProvider>
          <ConfirmHarness onResult={onResult} typeToConfirm="acme" />
        </ConfirmProvider>
      </TooltipProvider>
    );

    await user.click(screen.getByRole("button", { name: "Trigger" }));
    const confirmBtn = await screen.findByRole("button", { name: "Proceed" });
    expect(confirmBtn).toBeDisabled();

    await user.type(screen.getByLabelText(/Type/), "acme");
    expect(confirmBtn).toBeEnabled();
    await user.click(confirmBtn);
    await waitFor(() => expect(onResult).toHaveBeenCalledWith(true));
  });

  it("wires Field error and aria-invalid to Input", () => {
    render(
      <Field label="Ceiling" error="Must be positive">
        <Input defaultValue="-1" />
      </Field>
    );
    const input = screen.getByLabelText("Ceiling");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("Must be positive");
  });

  it("sorts DataTable rows on header click", async () => {
    const user = userEvent.setup();
    function TableHarness() {
      const [rows] = useState([
        { id: 1, name: "zeta" },
        { id: 2, name: "alpha" },
      ]);
      return (
        <MemoryRouter>
          <DataTable
            caption="Test table"
            rows={rows}
            rowKey={(r) => r.id}
            columns={[
              {
                id: "name",
                header: "Name",
                sortValue: (r) => r.name,
                cell: (r) => r.name,
              },
            ]}
          />
        </MemoryRouter>
      );
    }

    render(<TableHarness />);
    const cellsBefore = screen.getAllByRole("cell").map((c) => c.textContent);
    expect(cellsBefore).toEqual(["zeta", "alpha"]);

    await user.click(screen.getByRole("button", { name: "Name" }));
    const cellsAfter = screen.getAllByRole("cell").map((c) => c.textContent);
    expect(cellsAfter).toEqual(["alpha", "zeta"]);
  });
});
