import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { useNavigate } from "react-router-dom";
import publicClient from "@/api/publicClient";
import client from "@/api/client";
import App from "@/App";
import { renderWithProviders } from "@/test/utils";

vi.mock("@/api/publicClient", () => ({ default: { get: vi.fn() } }));
vi.mock("@/api/client", () => ({ default: { get: vi.fn(), post: vi.fn() } }));

const listing = {
  title: "Apartment in Paris", source: "pap", description: "A bright apartment.",
  price: 500000, sqm: 70, rooms: 3, bedrooms: 2, toilets: 1, floor: 2,
  city: "Paris", district: "Passy", external_url: "https://www.pap.fr/annonces/123",
  photos: [
    { id: 4, url: "/api/v1/public/listings/share-token/photos/4", position: 0 },
    { id: 5, url: "/api/v1/public/listings/share-token/photos/5", position: 1 },
  ],
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(publicClient.get).mockImplementation(async (url) => {
    if (url.endsWith("/favorite")) throw { response: { status: 401 } };
    return { data: listing };
  });
});

it("opens without login and uses public photo URLs throughout the gallery", async () => {
  renderWithProviders(<App />, { initialEntries: ["/s/share-token"] });
  expect(await screen.findByRole("heading", { name: listing.title })).toBeVisible();
  expect(publicClient.get).toHaveBeenCalledWith("/public/listings/share-token");
  expect(client.get).not.toHaveBeenCalled();
  expect(screen.getByRole("link", { name: "Sign in to Nestswipe" })).toHaveAttribute("href", "/login?redirect=%2Fs%2Fshare-token");
  expect(screen.queryByText("Favorite follow-up")).not.toBeInTheDocument();
  expect(screen.queryByText("Comments")).not.toBeInTheDocument();
  expect(screen.queryByText("Back to favorites")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove from favorites" })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /View original listing/ })).toHaveAttribute("rel", "noopener noreferrer");
  for (const photo of screen.getAllByAltText("")) {
    expect(photo.getAttribute("src")).toMatch(/^\/api\/v1\/public\/listings\/share-token\/photos\/[45]$/);
  }
  fireEvent.click(screen.getAllByAltText("")[0]!);
  expect(screen.getByRole("button", { name: "Close gallery" })).toBeVisible();
  const lightboxPhotos = screen.getAllByAltText("");
  expect(lightboxPhotos[lightboxPhotos.length - 1]).toHaveAttribute("src", listing.photos[0]!.url);
  await userEvent.click(screen.getByRole("button", { name: "Close gallery" }));
  await userEvent.click(screen.getByRole("button", { name: "Show photo 2" }));
  expect(screen.getAllByAltText("")[0]).toHaveAttribute("src", listing.photos[1]!.url);
});

it("shows unavailable for revoked links even when a stale login token exists", async () => {
  vi.mocked(publicClient.get).mockRejectedValue({ response: { status: 404 } });
  renderWithProviders(<App />, { initialEntries: ["/s/revoked"], token: "stale-login" });
  expect(await screen.findByText("This shared listing is unavailable.")).toBeVisible();
  expect(client.get).not.toHaveBeenCalled();
  expect(localStorage.getItem("nestswipe_token")).toBe("stale-login");
});

it("supports retry after a temporary failure", async () => {
  vi.mocked(publicClient.get).mockRejectedValueOnce({ response: { status: 503 } });
  const { queryClient } = renderWithProviders(<App />, { initialEntries: ["/s/share-token"] });
  expect(await screen.findByText("Could not load this shared listing.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: /Retry/ }));
  expect(await screen.findByRole("heading", { name: listing.title })).toBeVisible();
  await waitFor(() => expect(queryClient.getQueryState(["public-listing", "share-token"])?.status).toBe("success"));
});

it("removes the listing and photos when a refresh finds the link revoked", async () => {
  const { queryClient } = renderWithProviders(<App />, { initialEntries: ["/s/share-token"] });
  await screen.findByRole("heading", { name: listing.title });
  vi.mocked(publicClient.get).mockRejectedValue({ response: { status: 404 } });
  await queryClient.refetchQueries({ queryKey: ["public-listing", "share-token"] });
  expect(await screen.findByText("This shared listing is unavailable.")).toBeVisible();
  expect(screen.queryByRole("heading", { name: listing.title })).not.toBeInTheDocument();
  expect(screen.queryAllByAltText("")).toHaveLength(0);
});

it("does not reuse a previous link's listing when navigating to a different token", async () => {
  function ChangeLink() {
    const navigate = useNavigate();
    return <button onClick={() => navigate("/s/second-token")}>Change shared link</button>;
  }
  const { queryClient } = renderWithProviders(<><App /><ChangeLink /></>, { initialEntries: ["/s/share-token"] });
  await screen.findByRole("heading", { name: listing.title });
  vi.mocked(publicClient.get).mockRejectedValue({ response: { status: 404 } });
  await userEvent.click(screen.getByRole("button", { name: "Change shared link" }));
  expect(await screen.findByText("This shared listing is unavailable.")).toBeVisible();
  expect(publicClient.get).toHaveBeenLastCalledWith("/public/listings/second-token");
  expect(screen.queryByRole("heading", { name: listing.title })).not.toBeInTheDocument();
  await waitFor(() => expect(queryClient.getQueryData(["public-listing", "share-token"])).toBeUndefined());
});

it.each([
  { entry: "/s/share-token", token: "member-login" },
  { entry: "/login?token=member-login&redirect=%2Fs%2Fshare-token", token: undefined },
])("opens the normal favorite page and allows commenting from $entry", async ({ entry, token }) => {
  vi.mocked(publicClient.get).mockResolvedValue({ data: { favorite_id: 42 } });
  const favorite = {
    id: 42, listing: { ...listing, id: 9, photos: [] },
    comments: [{ id: 7, body: "Private household note", user_id: 1, user_name: "Thomas", created_at: "2026-11-29" }],
    price_history: [], status: "to_contact", owner: null, created_at: "2026-11-29",
    visit_date: null, location: null, seller_name: null, seller_phone: null, seller_is_agency: false,
    offer_price: null, renovation_budget: null,
  };
  vi.mocked(client.get).mockImplementation(async (url) => ({ data:
    url === "/favorites/42" ? favorite :
      url === "/household" ? { members: [] } :
        url === "/favorites/statuses" ? [{ id: "to_contact", label: "To contact" }] :
          url === "/favorites/42/share" ? { url: "https://nestswipe.example/s/share-token" } :
            url === "/auth/me" ? { id: 2, name: "Member" } : { unread: 0, remaining: 0 },
  }));
  vi.mocked(client.post).mockResolvedValue({ data: {} });
  renderWithProviders(<App />, { initialEntries: [entry], token });
  expect(await screen.findByText("Private household note")).toBeVisible();
  expect(screen.getByText("Favorite follow-up")).toBeVisible();
  expect(screen.getByRole("button", { name: "Remove from favorites" })).toBeVisible();
  expect(publicClient.get).toHaveBeenCalledExactlyOnceWith("/public/listings/share-token/favorite", {
    headers: { Authorization: "Bearer member-login" },
  });
  fireEvent.change(screen.getByPlaceholderText("Add a comment... (use @ to mention)"), { target: { value: "Let's visit!" } });
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(client.post).toHaveBeenCalledWith("/favorites/42/comments", { body: "Let's visit!" }));
});

it.each([401, 403, 404])("keeps the public view when the household lookup returns %s", async (status) => {
  vi.mocked(publicClient.get).mockImplementation(async (url) => {
    if (url.endsWith("/favorite")) throw { response: { status } };
    return { data: listing };
  });
  renderWithProviders(<App />, { initialEntries: ["/s/share-token"], token: "visitor-login" });
  expect(await screen.findByRole("heading", { name: listing.title })).toBeVisible();
  expect(screen.queryByText("Favorite follow-up")).not.toBeInTheDocument();
  expect(client.get).not.toHaveBeenCalled();
  expect(localStorage.getItem("nestswipe_token")).toBe("visitor-login");
});

it("waits for the membership check without flashing the public view, and supports retry", async () => {
  vi.mocked(publicClient.get).mockRejectedValueOnce({ response: { status: 503 } });
  renderWithProviders(<App />, { initialEntries: ["/s/share-token"], token: "member-login" });
  expect(await screen.findByText("Could not check your access to this listing.")).toBeVisible();
  expect(screen.queryByRole("heading", { name: listing.title })).not.toBeInTheDocument();
  expect(publicClient.get).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole("button", { name: /Retry/ }));
  expect(await screen.findByRole("heading", { name: listing.title })).toBeVisible();
});

it("lets an expired session sign in again while preserving the shared destination", async () => {
  renderWithProviders(<App />, { initialEntries: ["/s/share-token"], token: "expired-login" });
  await screen.findByRole("heading", { name: listing.title });
  await userEvent.click(screen.getByRole("link", { name: "Sign in to Nestswipe" }));
  expect(await screen.findByRole("button", { name: "Sign in with Google" })).toBeVisible();
  expect(localStorage.getItem("nestswipe_token")).toBeNull();
});
