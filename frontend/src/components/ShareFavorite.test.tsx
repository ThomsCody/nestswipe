import { fireEvent, screen, waitFor } from "@testing-library/react";
import { vi } from "vitest";
import userEvent from "@testing-library/user-event";
import client from "@/api/client";
import { renderWithProviders } from "@/test/utils";
import ShareFavorite from "./ShareFavorite";

vi.mock("@/api/client", () => ({ default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() } }));

const url = "https://nestswipe.example/s/first-token";
const replacement = "https://nestswipe.example/s/replacement-token";
const writeText = vi.fn();
let currentUrl: string | null = null;

beforeEach(() => {
  vi.resetAllMocks();
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  writeText.mockResolvedValue(undefined);
  currentUrl = null;
  vi.mocked(client.get).mockImplementation(async () => ({ data: { url: currentUrl } }));
  vi.mocked(client.post).mockImplementation(async () => { currentUrl = url; return { data: { url } }; });
  vi.mocked(client.put).mockImplementation(async () => { currentUrl = replacement; return { data: { url: replacement } }; });
  vi.mocked(client.delete).mockImplementation(async () => { currentUrl = null; return { data: {} }; });
});

it("creates only after a click, copies a stable link and can replace and revoke it", async () => {
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  const create = await screen.findByRole("button", { name: "Create and copy link" });
  expect(client.post).not.toHaveBeenCalled();
  fireEvent.click(create);
  await screen.findByText("Link copied.");
  expect(screen.getByRole("button", { name: "Sharing enabled. Manage shared link" })).toBeVisible();
  expect(client.post).toHaveBeenCalledWith("/favorites/42/share");
  expect(writeText).toHaveBeenCalledWith(url);
  expect(screen.getByRole("link", { name: "Preview shared listing" })).toHaveAttribute("target", "_blank");
  fireEvent.click(screen.getByRole("button", { name: "Copy link" }));
  await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByRole("button", { name: "Replace link" }));
  await waitFor(() => expect(screen.getByLabelText("Share link")).toHaveValue(replacement));
  expect(client.put).toHaveBeenCalledWith("/favorites/42/share");
  fireEvent.click(screen.getByRole("button", { name: "Stop sharing" }));
  expect(await screen.findByRole("button", { name: "Create and copy link" })).toBeVisible();
  expect(client.delete).toHaveBeenCalledWith("/favorites/42/share");
  expect(screen.queryByLabelText("Share link")).not.toBeInTheDocument();
});

it("loads an existing link and keeps a selectable URL when clipboard access fails", async () => {
  currentUrl = url;
  writeText.mockRejectedValue(new Error("Clipboard denied"));
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Copy link" }));
  expect(await screen.findByText("Select and copy the link below.")).toBeVisible();
  expect(screen.getByLabelText("Share link")).toHaveAttribute("readonly");
  expect(screen.getByLabelText("Share link")).toHaveValue(url);
  expect(screen.queryByText("Link copied.")).not.toBeInTheDocument();
  expect(client.post).not.toHaveBeenCalled();
});

it("preserves the current link after a failed revoke and supports retry", async () => {
  currentUrl = url;
  vi.mocked(client.delete).mockRejectedValueOnce(new Error("Offline"));
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Stop sharing" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not update sharing");
  expect(screen.getByLabelText("Share link")).toHaveValue(url);
  fireEvent.click(screen.getByRole("button", { name: "Stop sharing" }));
  expect(await screen.findByRole("button", { name: "Create and copy link" })).toBeVisible();
});

it("disables competing actions while creation is pending", async () => {
  let completeCreation!: (response: { data: { url: string } }) => void;
  vi.mocked(client.post).mockReturnValue(new Promise((resolve) => { completeCreation = resolve; }));
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Create and copy link" }));
  expect(await screen.findByRole("button", { name: "Creating link…" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Creating link…" }));
  expect(client.post).toHaveBeenCalledTimes(1);
  currentUrl = url;
  completeCreation({ data: { url } });
  expect(await screen.findByRole("button", { name: "Copy link" })).toBeEnabled();
});


it("starts with one icon and checks sharing without opening the modal", async () => {
  const { container } = renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  const trigger = screen.getByRole("button", { name: /Share listing|Sharing enabled/ });
  expect(trigger).toHaveAttribute("title", "Share listing");
  expect(trigger).toHaveTextContent("");
  expect(screen.getAllByRole("button")).toHaveLength(1);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  await waitFor(() => expect(client.get).toHaveBeenCalledWith("/favorites/42/share", expect.objectContaining({ signal: expect.any(AbortSignal) })));
  fireEvent.click(trigger);
  const modal = await screen.findByRole("dialog", { name: /Share listing|Sharing enabled/ });
  expect(modal).toHaveAttribute("aria-modal", "true");
  expect(container).not.toContainElement(modal);
  expect(document.body).toContainElement(modal);
  expect(client.get).toHaveBeenCalledWith("/favorites/42/share", expect.objectContaining({ signal: expect.any(AbortSignal) }));
});

it("traps keyboard focus, closes with Escape and restores focus and scroll", async () => {
  currentUrl = url;
  document.body.style.overflow = "auto";
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  const user = userEvent.setup();
  const trigger = screen.getByRole("button", { name: /Share listing|Sharing enabled/ });
  await user.click(trigger);
  await screen.findByRole("button", { name: "Copy link" });
  const close = screen.getByRole("button", { name: "Close sharing" });
  expect(close).toHaveFocus();
  expect(document.body.style.overflow).toBe("hidden");
  await user.tab({ shift: true });
  expect(screen.getByRole("link", { name: "Preview shared listing" })).toHaveFocus();
  await user.tab();
  expect(close).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
  expect(document.body.style.overflow).toBe("auto");
  document.body.style.overflow = "";
});

it("closes on the backdrop, and resets clipboard messages on reopening", async () => {
  currentUrl = url;
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Copy link" }));
  await screen.findByText("Link copied.");
  fireEvent.click(screen.getByRole("dialog").parentElement!);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  await screen.findByRole("button", { name: "Copy link" });
  expect(screen.queryByText("Link copied.")).not.toBeInTheDocument();
  expect(client.get).toHaveBeenCalledTimes(2);
});

it("can close during creation and reopen with the completed link without copying in the background", async () => {
  let completeCreation!: (response: { data: { url: string } }) => void;
  vi.mocked(client.post).mockReturnValue(new Promise((resolve) => { completeCreation = resolve; }));
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Create and copy link" }));
  await screen.findByRole("button", { name: "Creating link…" });
  fireEvent.click(screen.getByRole("button", { name: "Close sharing" }));
  currentUrl = url;
  completeCreation({ data: { url } });
  currentUrl = url;
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(writeText).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  expect(await screen.findByRole("button", { name: "Copy link" })).toBeEnabled();
  expect(screen.getByLabelText("Share link")).toHaveValue(url);
  expect(screen.queryByText("Link copied.")).not.toBeInTheDocument();
});


it("waits for pending creation before refreshing a reopened modal", async () => {
  let completeCreation!: (response: { data: { url: string } }) => void;
  vi.mocked(client.post).mockReturnValue(new Promise((resolve) => { completeCreation = resolve; }));
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Create and copy link" }));
  await screen.findByRole("button", { name: "Creating link…" });
  fireEvent.click(screen.getByRole("button", { name: "Close sharing" }));
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  expect(await screen.findByText("Updating sharing…")).toBeVisible();
  expect(client.get).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "Create and copy link" })).not.toBeInTheDocument();
  currentUrl = url;
  completeCreation({ data: { url } });
  expect(await screen.findByRole("button", { name: "Copy link" })).toBeEnabled();
  expect(screen.getByLabelText("Share link")).toHaveValue(url);
  expect(client.get).toHaveBeenCalledTimes(2);
  expect(writeText).not.toHaveBeenCalled();
});

it("offers retry after a sharing settings load failure", async () => {
  vi.mocked(client.get).mockRejectedValueOnce(new Error("Offline"));
  renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  fireEvent.click(screen.getByRole("button", { name: /Share listing|Sharing enabled/ }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load sharing settings");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByRole("button", { name: "Create and copy link" })).toBeEnabled();
});

it("shows sharing status before opening the modal and updates it after revocation", async () => {
  currentUrl = url;
  const { queryClient } = renderWithProviders(<ShareFavorite favoriteId={42} />, { token: "t" });
  const enabled = await screen.findByRole("button", { name: "Sharing enabled. Manage shared link" });
  expect(enabled).toHaveClass("bg-indigo-100", "text-indigo-700");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  const activeIcon = enabled.querySelector("path")!.getAttribute("d");
  fireEvent.click(enabled);
  fireEvent.click(await screen.findByRole("button", { name: "Stop sharing" }));
  const disabled = await screen.findByRole("button", { name: "Share listing" });
  expect(disabled).not.toHaveClass("bg-indigo-100");
  expect(disabled.querySelector("path")!.getAttribute("d")).not.toBe(activeIcon);
  fireEvent.click(screen.getByRole("button", { name: "Close sharing" }));
  // Another household member enabling sharing is reflected on refresh too.
  currentUrl = replacement;
  await queryClient.refetchQueries({ queryKey: ["favorite-share", 42] });
  expect(await screen.findByRole("button", { name: "Sharing enabled. Manage shared link" })).toBeVisible();
});
