import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { useNavigate } from "react-router-dom";
import publicClient from "@/api/publicClient";
import client from "@/api/client";
import App from "@/App";
import { renderWithProviders } from "@/test/utils";

vi.mock("@/api/publicClient", () => ({ default: { get: vi.fn() } }));
vi.mock("@/api/client", () => ({ default: { get: vi.fn() } }));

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
  vi.mocked(publicClient.get).mockResolvedValue({ data: listing });
});

it("opens without login and uses public photo URLs throughout the gallery", async () => {
  renderWithProviders(<App />, { initialEntries: ["/s/share-token"] });
  expect(await screen.findByRole("heading", { name: listing.title })).toBeVisible();
  expect(publicClient.get).toHaveBeenCalledWith("/public/listings/share-token");
  expect(client.get).not.toHaveBeenCalled();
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
