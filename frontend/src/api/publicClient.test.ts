import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from "axios";
import publicClient from "./publicClient";

afterEach(() => localStorage.clear());

it("never sends a saved login token and never logs out on a public request error", async () => {
  localStorage.setItem("nestswipe_token", "stale-private-login");
  let sentConfig: InternalAxiosRequestConfig | undefined;
  const response = await publicClient.get("/public/listings/test-token", {
    adapter: async (config) => {
      sentConfig = config;
      return { data: {}, status: 200, statusText: "OK", headers: new AxiosHeaders(), config };
    },
  });
  expect(response.status).toBe(200);
  expect(sentConfig?.headers.has("Authorization")).toBe(false);
  expect(sentConfig?.withCredentials).toBe(false);
  await expect(publicClient.get("/public/listings/invalid", {
    adapter: async (config) => {
      throw new AxiosError("Unauthorized", "ERR_BAD_REQUEST", config, undefined, {
        data: {}, status: 401, statusText: "Unauthorized", headers: new AxiosHeaders(), config,
      });
    },
  })).rejects.toThrow("Unauthorized");
  expect(localStorage.getItem("nestswipe_token")).toBe("stale-private-login");
});
