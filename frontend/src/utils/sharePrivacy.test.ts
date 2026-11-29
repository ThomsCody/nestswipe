import { isSharedListingPath, shouldSendRumEvent } from "./sharePrivacy";

it("disables RUM on public pages and drops share URLs from existing RUM sessions", () => {
  expect(isSharedListingPath("/s/private-share-token")).toBe(true);
  expect(isSharedListingPath("/settings")).toBe(false);
  expect(shouldSendRumEvent({ type: "view" }, "/s/private-share-token")).toBe(false);
  expect(shouldSendRumEvent({ view: { url: "https://example.com/s/private-share-token" } }, "/favorites")).toBe(false);
  expect(shouldSendRumEvent({ resource: { url: "https://example.com/api/v1/public/listings/private-share-token/photos/1" } }, "/favorites")).toBe(false);
  expect(shouldSendRumEvent({ error: { message: "Request failed: %2Fpublic%2Flistings%2Fprivate-share-token" } }, "/favorites")).toBe(false);
  expect(shouldSendRumEvent({ view: { url: "https://example.com/favorites/42" } }, "/favorites/42")).toBe(true);
});
