import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { renderWithProviders } from "@/test/utils";
import ImportListingButton from "./ImportListingButton";

const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock("@/api/client", () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: { has_api_key: true } }),
    post,
  },
}));

beforeEach(() => {
  post.mockReset();
  post.mockResolvedValue({
    data: { created: true, favorite_id: 42, listing: { title: "Appartement à Passy" } },
  });
});

it("uploads a brochure and links to the saved favorite", async () => {
  const user = userEvent.setup();
  renderWithProviders(<ImportListingButton />);
  await user.click(await screen.findByRole("button", { name: "Import listing" }));
  await user.click(screen.getByRole("button", { name: "PDF" }));
  const file = new File(["%PDF-"], "brochure.pdf", { type: "application/pdf" });
  await user.upload(screen.getByLabelText("Listing PDF"), file);
  await user.click(screen.getByRole("button", { name: "Import" }));

  expect(post).toHaveBeenCalledWith("/listings/import-pdf", file, {
    headers: { "Content-Type": "application/pdf" },
  });
  expect(await screen.findByRole("link", { name: "Appartement à Passy" })).toHaveAttribute(
    "href", "/favorites/42",
  );
});

it("offers URL import through the same control", async () => {
  const user = userEvent.setup();
  renderWithProviders(<ImportListingButton />);
  await user.click(await screen.findByRole("button", { name: "Import listing" }));
  await user.type(screen.getByRole("textbox", { name: "Listing URL" }), "https://www.pap.fr/annonces/123");
  await user.click(screen.getByRole("button", { name: "Import" }));

  expect(post).toHaveBeenCalledWith("/listings/import", { url: "https://www.pap.fr/annonces/123" });
  expect(await screen.findByRole("status")).toHaveTextContent("Added to favorites");
});
