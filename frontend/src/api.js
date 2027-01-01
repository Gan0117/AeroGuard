/**
 * Thin REST client for AeroGuard FastAPI backend (CMP-4 -> CMP-2).
 * Handles FT-10 (Backend Unavailable on unreachable/5xx/timeout) and FT-17 (401 authExpired).
 */

export const DISCLAIMER_TEXT =
  "PROTOTYPE DISCLAIMER (RAI-01): AeroGuard is a supplementary screening prototype for controlled " +
  "bench experiments and classroom demonstration. It is NOT a certified life-safety gas or smoke alarm, " +
  "does not display calibrated gas concentrations (ppm), and performs no autonomous emergency action.";

export const DEFAULT_SAMPLE_FILES = [
  "smoke_replay_sample.csv",
  "multi_event_demo.csv",
  "TEST_MOCK_01.csv",
];

async function fetchWithTimeout(url, options = {}, timeoutMs = 2500, fetchImpl = fetch) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetchImpl(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

export class AeroGuardApi {
  constructor({ baseUrl = "", token = null, timeoutMs = 2500, fetchImpl = fetch } = {}) {
    this.baseUrl = baseUrl.replace(/\/+$/, "");
    this.token = token;
    this.timeoutMs = timeoutMs;
    this.fetchImpl = fetchImpl;
  }

  _headers(json = false) {
    const headers = {};
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    if (json) headers["Content-Type"] = "application/json";
    return headers;
  }

  async _request(path, { method = "GET", body = undefined } = {}) {
    const resp = await fetchWithTimeout(
      `${this.baseUrl}${path}`,
      {
        method,
        headers: this._headers(body !== undefined),
        body: body !== undefined ? JSON.stringify(body) : undefined,
      },
      this.timeoutMs,
      this.fetchImpl
    );
    if (resp.status === 401) {
      const err = new Error("Authentication required");
      err.authExpired = true;
      err.status = 401;
      throw err;
    }
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        if (data?.detail) detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      } catch {
        // ignore non-JSON error body
      }
      const err = new Error(detail);
      err.status = resp.status;
      throw err;
    }
    return resp.json();
  }

  async login(username, password) {
    const data = await this._request("/api/v1/auth/login", {
      method: "POST",
      body: { username, password },
    });
    this.token = data.access_token;
    return data;
  }

  /** FT-10 / FR-UI-11: returns backendAvailable=false and data=null on any network/timeout/5xx failure. */
  async getStatus() {
    try {
      const resp = await fetchWithTimeout(
        `${this.baseUrl}/api/v1/status`,
        { method: "GET", headers: this._headers() },
        this.timeoutMs,
        this.fetchImpl
      );
      if (resp.status === 401) {
        return { backendAvailable: true, authExpired: true, data: null };
      }
      if (!resp.ok) {
        return { backendAvailable: false, authExpired: false, data: null, error: `HTTP ${resp.status}` };
      }
      return { backendAvailable: true, authExpired: false, data: await resp.json() };
    } catch (err) {
      return {
        backendAvailable: false,
        authExpired: false,
        data: null,
        error: err?.message || "Backend unreachable",
      };
    }
  }

  async getReadings(minutes = 5) {
    const data = await this._request(`/api/v1/readings?minutes=${encodeURIComponent(minutes)}`);
    return data.readings || [];
  }

  async getEvents(limit = 100) {
    const data = await this._request(`/api/v1/events?limit=${encodeURIComponent(limit)}`);
    return data.events || [];
  }

  async getHealth() {
    return this._request("/api/v1/health");
  }

  async confirmEpisode(episodeId) {
    return this._request(`/api/v1/episodes/${encodeURIComponent(episodeId)}/confirm`, { method: "POST" });
  }

  async muteEpisode(episodeId) {
    return this._request(`/api/v1/episodes/${encodeURIComponent(episodeId)}/mute`, { method: "POST" });
  }

  async markFalseAlarm(episodeId, note = "") {
    return this._request(`/api/v1/episodes/${encodeURIComponent(episodeId)}/false-alarm`, {
      method: "POST",
      body: { note: String(note).slice(0, 280) },
    });
  }

  async startReplay(filename, speed = "1x") {
    return this._request("/api/v1/replay/start", {
      method: "POST",
      body: { filename, speed },
    });
  }

  async stopReplay() {
    return this._request("/api/v1/replay/stop", { method: "POST" });
  }

  /** Optional Issue #24 endpoint: gracefully falls back to curated sample filenames if 404. */
  async listReplaySamples() {
    try {
      const data = await this._request("/api/v1/replay/samples");
      return Array.isArray(data.samples) && data.samples.length ? data.samples : DEFAULT_SAMPLE_FILES;
    } catch {
      return DEFAULT_SAMPLE_FILES;
    }
  }
}
