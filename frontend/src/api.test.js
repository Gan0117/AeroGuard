import { describe, expect, it, vi } from "vitest";
import { AeroGuardApi, DEFAULT_SAMPLE_FILES } from "./api";

describe("AeroGuardApi (FT-10, FT-17, HITL & Replay)", () => {
  it("FT-10: reports backendAvailable=false and data=null on network error", async () => {
    const failingFetch = vi.fn().mockRejectedValue(new Error("ECONNREFUSED"));
    const api = new AeroGuardApi({ token: "tok", fetchImpl: failingFetch });

    const res = await api.getStatus();
    expect(res.backendAvailable).toBe(false);
    expect(res.authExpired).toBe(false);
    expect(res.data).toBeNull();
  });

  it("FT-10: reports backendAvailable=false on HTTP 503", async () => {
    const fetch503 = vi.fn().mockResolvedValue({ ok: false, status: 503 });
    const api = new AeroGuardApi({ token: "tok", fetchImpl: fetch503 });

    const res = await api.getStatus();
    expect(res.backendAvailable).toBe(false);
    expect(res.data).toBeNull();
  });

  it("FT-17: flags authExpired=true on HTTP 401", async () => {
    const fetch401 = vi.fn().mockResolvedValue({ ok: false, status: 401 });
    const api = new AeroGuardApi({ token: "bad", fetchImpl: fetch401 });

    const res = await api.getStatus();
    expect(res.backendAvailable).toBe(true);
    expect(res.authExpired).toBe(true);
    expect(res.data).toBeNull();
  });

  it("truncates false-alarm notes to 280 chars (NFR-S-06)", async () => {
    const okFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ episode_id: "ep-1", marked_false_alarm: true }),
    });
    const api = new AeroGuardApi({ token: "tok", fetchImpl: okFetch });

    await api.markFalseAlarm("ep-1", "a".repeat(400));
    const [, init] = okFetch.mock.calls[0];
    const sent = JSON.parse(init.body);
    expect(sent.note.length).toBe(280);
  });

  it("falls back to curated sample list when /replay/samples is not yet available", async () => {
    const fetch404 = vi.fn().mockResolvedValue({ ok: false, status: 404, json: async () => ({}) });
    const api = new AeroGuardApi({ token: "tok", fetchImpl: fetch404 });

    const samples = await api.listReplaySamples();
    expect(samples).toEqual(DEFAULT_SAMPLE_FILES);
  });

  it("FT-10: reports backendAvailable=false on request timeout (AbortError)", async () => {
    const abortFetch = vi.fn().mockRejectedValue(Object.assign(new Error("Aborted"), { name: "AbortError" }));
    const api = new AeroGuardApi({ token: "tok", fetchImpl: abortFetch });

    const res = await api.getStatus();
    expect(res.backendAvailable).toBe(false);
    expect(res.data).toBeNull();
  });

  it("sends Bearer token on confirm, mute, and replay control calls", async () => {
    const okFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ access_token: "jwt-1", operator_role: "operator", running: true, message: "ok" }),
    });
    const api = new AeroGuardApi({ fetchImpl: okFetch });

    await api.login("operator", "secret");
    await api.confirmEpisode("ep-7");
    await api.muteEpisode("ep-7");
    await api.startReplay("smoke_replay_sample.csv", "1x");
    await api.stopReplay();

    expect(okFetch).toHaveBeenCalledTimes(5);
    expect(okFetch.mock.calls[1][0]).toBe("/api/v1/episodes/ep-7/confirm");
    expect(okFetch.mock.calls[1][1].headers.Authorization).toBe("Bearer jwt-1");
    expect(okFetch.mock.calls[2][0]).toBe("/api/v1/episodes/ep-7/mute");
    expect(okFetch.mock.calls[3][0]).toBe("/api/v1/replay/start");
    expect(okFetch.mock.calls[4][0]).toBe("/api/v1/replay/stop");
  });
});
