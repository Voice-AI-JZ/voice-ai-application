import { describe, expect, it } from "vitest";
import { reconnectDelay } from "../realtime/RealtimeProvider";
import { resolveUrls } from "./config";

const page = { protocol: "https:", host: "app.dev.example.com" };

describe("resolveUrls", () => {
  it("uses the page's own origin when nothing is configured (same-origin deployment)", () => {
    expect(resolveUrls({}, {}, page)).toEqual({ apiBaseUrl: "", wsBaseUrl: "wss://app.dev.example.com" });
    expect(resolveUrls({}, {}, { protocol: "http:", host: "localhost:8080" }).wsBaseUrl).toBe("ws://localhost:8080");
  });

  it("prefers runtime configuration over build-time variables", () => {
    const urls = resolveUrls(
      { apiBaseUrl: "https://api.qa.example.com/", wsBaseUrl: "wss://ws.qa.example.com/" },
      { VITE_API_BASE_URL: "http://127.0.0.1:8000" },
      page,
    );
    expect(urls).toEqual({ apiBaseUrl: "https://api.qa.example.com", wsBaseUrl: "wss://ws.qa.example.com" });
  });

  it("derives the WebSocket origin from an explicit API origin (local development)", () => {
    expect(resolveUrls({}, { VITE_API_BASE_URL: "http://127.0.0.1:8000" }, page)).toEqual({
      apiBaseUrl: "http://127.0.0.1:8000",
      wsBaseUrl: "ws://127.0.0.1:8000",
    });
  });
});

describe("reconnectDelay", () => {
  it("grows exponentially, stays within [ceiling/2, ceiling] and is capped at 30 s", () => {
    expect(reconnectDelay(0, () => 0)).toBe(500);
    expect(reconnectDelay(0, () => 1)).toBe(1000);
    expect(reconnectDelay(3, () => 0.5)).toBe(6000);
    expect(reconnectDelay(10, () => 1)).toBe(30_000);
    expect(reconnectDelay(10, () => 0)).toBe(15_000);
  });

  it("spreads simultaneous reconnects", () => {
    const delays = new Set(Array.from({ length: 50 }, () => reconnectDelay(4)));
    expect(delays.size).toBeGreaterThan(10);
  });
});
