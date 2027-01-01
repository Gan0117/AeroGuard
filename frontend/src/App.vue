<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { AeroGuardApi, DEFAULT_SAMPLE_FILES, DISCLAIMER_TEXT } from "./api";
import LoginView from "./components/LoginView.vue";
import TrendChart from "./components/TrendChart.vue";

const STATUS_META = {
  NORMAL: { label: "NORMAL", icon: "✅", cls: "st-normal" },
  MONITORING: { label: "MONITORING", icon: "👁️", cls: "st-monitoring" },
  REVIEW_REQUIRED: { label: "REVIEW REQUIRED", icon: "⚠️", cls: "st-review" },
  ALERT: { label: "ALERT", icon: "🚨", cls: "st-alert" },
  WARMING_UP: { label: "WARMING UP", icon: "🔥", cls: "st-warmup" },
  FAULT: { label: "FAULT", icon: "🔧", cls: "st-fault" },
  UNAVAILABLE: { label: "UNAVAILABLE", icon: "🔌", cls: "st-unavailable" },
};

const api = new AeroGuardApi();

const token = ref(sessionStorage.getItem("aeroguard_token") || "");
const role = ref(sessionStorage.getItem("aeroguard_role") || "");
if (token.value) api.token = token.value;

const loginBusy = ref(false);
const loginError = ref("");

const backendAvailable = ref(true);
const backendError = ref("");
const status = ref(null);
const readings = ref([]);
const events = ref([]);
const health = ref(null);

const falseAlarmNote = ref("");
const actionNotice = ref("");
const actionBusy = ref(false);

const sampleFiles = ref(DEFAULT_SAMPLE_FILES);
const selectedSample = ref(DEFAULT_SAMPLE_FILES[0]);
const replayNotice = ref("");

let pollTimer = null;
let pollInFlight = false;
let tickCount = 0;

const isAuthenticated = computed(() => Boolean(token.value));
const statusInfo = computed(() => {
  const key = status.value?.status || "UNAVAILABLE";
  return STATUS_META[key] || STATUS_META.UNAVAILABLE;
});

const gasPoints = computed(() => readings.value.map((r) => r.g_raw));
const tempPoints = computed(() => readings.value.map((r) => r.t_c));
const humPoints = computed(() => readings.value.map((r) => r.h_rh));
const cleanAirRef = computed(() => {
  if (typeof status.value?.clean_air_ref === "number") return status.value.clean_air_ref;
  const last = readings.value[readings.value.length - 1];
  return typeof last?.clean_air_ref === "number" ? last.clean_air_ref : null;
});

const sortedScores = computed(() => {
  const scores = status.value?.model_scores;
  if (!scores) return [];
  return Object.entries(scores).sort((a, b) => b[1] - a[1]);
});

const firedRuleList = computed(() => {
  const rules = status.value?.fired_rules;
  if (!rules) return [];
  return Object.entries(rules).sort((a, b) => a[0].localeCompare(b[0]));
});

function formatSeconds(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

function clearSession(msg = "") {
  stopPolling();
  token.value = "";
  role.value = "";
  api.token = null;
  status.value = null;
  readings.value = [];
  events.value = [];
  health.value = null;
  sessionStorage.removeItem("aeroguard_token");
  sessionStorage.removeItem("aeroguard_role");
  if (msg) loginError.value = msg;
}

async function handleLogin({ username, password }) {
  loginBusy.value = true;
  loginError.value = "";
  try {
    const res = await api.login(username, password);
    token.value = res.access_token;
    role.value = res.operator_role;
    sessionStorage.setItem("aeroguard_token", token.value);
    sessionStorage.setItem("aeroguard_role", role.value);
    sampleFiles.value = await api.listReplaySamples();
    if (!sampleFiles.value.includes(selectedSample.value)) {
      selectedSample.value = sampleFiles.value[0];
    }
    startPolling();
  } catch (err) {
    loginError.value = err?.message || "Login failed. Check credentials and backend status.";
  } finally {
    loginBusy.value = false;
  }
}

async function pollOnce() {
  if (!isAuthenticated.value || pollInFlight) return;
  pollInFlight = true;
  try {
    const res = await api.getStatus();
    if (!isAuthenticated.value) return;
    if (res.authExpired) {
      clearSession("Session expired. Please sign in again.");
      return;
    }
    if (!res.backendAvailable) {
      // FR-UI-11 / FT-10: clear stale operational status immediately
      backendAvailable.value = false;
      backendError.value = res.error || "Unable to reach backend API.";
      status.value = null;
      return;
    }
    backendAvailable.value = true;
    backendError.value = "";
    status.value = res.data;

    // Fetch readings every tick (1 Hz) and events/health every 3 ticks to keep UI snappy
    const tasks = [api.getReadings(5).then((rows) => { if (isAuthenticated.value) readings.value = rows; })];
    if (tickCount % 3 === 0) {
      tasks.push(api.getEvents(50).then((rows) => { if (isAuthenticated.value) events.value = rows; }));
      tasks.push(api.getHealth().then((h) => { if (isAuthenticated.value) health.value = h; }));
    }
    tickCount += 1;
    await Promise.allSettled(tasks);
  } finally {
    pollInFlight = false;
  }
}

function startPolling() {
  stopPolling();
  tickCount = 0;
  pollOnce();
  pollTimer = setInterval(pollOnce, 1000);
}

function stopPolling() {
  if (pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

async function runEpisodeAction(kind) {
  const epId = status.value?.episode_id;
  if (!epId || actionBusy.value) return;
  actionBusy.value = true;
  actionNotice.value = "";
  try {
    if (kind === "confirm") {
      await api.confirmEpisode(epId);
      actionNotice.value = `Confirmed alert episode ${epId} (logged to append-only audit trail).`;
    } else if (kind === "mute") {
      const r = await api.muteEpisode(epId);
      actionNotice.value = `Buzzer muted for ${r.mute_duration_seconds}s on ${epId}. Status, LED, and logging remain active.`;
    } else if (kind === "false-alarm") {
      await api.markFalseAlarm(epId, falseAlarmNote.value.trim());
      falseAlarmNote.value = "";
      actionNotice.value = `Marked ${epId} as suspected false alarm (stored for manual review only; never modifies models or thresholds).`;
    }
    await pollOnce();
  } catch (err) {
    if (err?.authExpired) {
      clearSession("Session expired. Please sign in again.");
    } else {
      actionNotice.value = `Action failed: ${err?.message || "Unknown error"}`;
    }
  } finally {
    actionBusy.value = false;
  }
}

async function startSampleReplay() {
  replayNotice.value = "";
  try {
    const res = await api.startReplay(selectedSample.value, "1x");
    replayNotice.value = res.message;
    await pollOnce();
  } catch (err) {
    if (err?.authExpired) clearSession("Session expired. Please sign in again.");
    else replayNotice.value = `Replay error: ${err?.message || "Failed to start replay"}`;
  }
}

async function stopSampleReplay() {
  replayNotice.value = "";
  try {
    const res = await api.stopReplay();
    replayNotice.value = res.message;
    await pollOnce();
  } catch (err) {
    if (err?.authExpired) clearSession("Session expired. Please sign in again.");
    else replayNotice.value = `Stop error: ${err?.message || "Failed to stop replay"}`;
  }
}

onMounted(async () => {
  if (isAuthenticated.value) {
    sampleFiles.value = await api.listReplaySamples();
    startPolling();
  }
});

onBeforeUnmount(stopPolling);
</script>

<template>
  <LoginView
    v-if="!isAuthenticated"
    :error-message="loginError"
    :busy="loginBusy"
    @login="handleLogin"
  />

  <div v-else class="app-shell">
    <!-- Permanent Non-Alarm Disclaimer (FR-UI-08, RAI-01) -->
    <div class="disclaimer-bar" role="note">{{ status?.disclaimer || DISCLAIMER_TEXT }}</div>

    <!-- Top Header Bar -->
    <header class="topbar">
      <div class="brand-group">
        <strong class="brand">AeroGuard</strong>
        <span v-if="status?.source === 'replay'" class="badge badge-replay">
          ● REPLAY MODE
        </span>
        <span v-else-if="backendAvailable" class="badge badge-live">
          ● LIVE MODE
        </span>
      </div>
      <div class="topbar-right">
        <span class="muted">Role: <strong>{{ role }}</strong></span>
        <button class="btn btn-sm" @click="clearSession('')">Logout</button>
      </div>
    </header>

    <!-- Fail-Safe Backend Unavailable Guard (FR-UI-11, FT-10) -->
    <section v-if="!backendAvailable" class="unavailable-screen" role="alert">
      <div class="unavailable-icon">🔌</div>
      <h1>Backend Unavailable</h1>
      <p>
        Cannot reach the local AeroGuard FastAPI backend. Last known status is intentionally hidden so
        stale readings are never shown as NORMAL (FR-UI-11 / FT-10).
      </p>
      <p class="muted">{{ backendError }}</p>
      <button class="btn btn-primary" @click="pollOnce">Retry Now</button>
    </section>

    <!-- Operational Dashboard -->
    <main v-else-if="status" class="dash-grid">
      <!-- Prominent Status Banner (FR-UI-01, NFR-U-01, FR-UI-06) -->
      <section :class="['status-banner', statusInfo.cls]" role="status" aria-live="polite">
        <div class="status-main">
          <span class="status-icon" aria-hidden="true">{{ statusInfo.icon }}</span>
          <div>
            <div class="status-title">{{ statusInfo.label }}</div>
            <div class="status-sub">
              Mode: {{ status.configuration }}
              <span v-if="status.episode_id"> · Episode: {{ status.episode_id }}</span>
              <span v-if="status.override_applied"> · Safety Override (&gt;60% FS)</span>
            </div>
          </div>
        </div>
        <div v-if="status.muted" class="mute-pill">
          🔇 BUZZER MUTED — {{ formatSeconds(status.mute_remaining_s) }} left
          <small>Status, LED &amp; logging stay active (FR-HR-04)</small>
        </div>
      </section>

      <!-- Left Column: 5-Minute Live Trend Charts (FR-UI-02) -->
      <section class="card">
        <div class="card-head">
          <h2>5-Minute Sensor Trends</h2>
          <span class="muted">Raw ADC response (not calibrated ppm)</span>
        </div>
        <TrendChart
          title="MQ-2 Gas Response (G, raw ADC 0–4095)"
          unit="ADC"
          :points="gasPoints"
          color="#dc2626"
          :ref-value="cleanAirRef"
          ref-label="Gref"
          :min-floor="0"
        />
        <div class="two-col">
          <TrendChart
            title="Temperature (T)"
            unit="°C"
            :points="tempPoints"
            color="#ea580c"
          />
          <TrendChart
            title="Relative Humidity (H)"
            unit="%RH"
            :points="humPoints"
            color="#2563eb"
          />
        </div>
      </section>

      <!-- Right Column: Cognitive Evidence, Explanation & HITL Controls (FR-UI-03, FR-UI-05) -->
      <section class="card">
        <div class="card-head">
          <h2>Cognitive Evidence &amp; Explanation</h2>
          <span v-if="status.aps !== null" class="aps-chip">
            APS {{ status.aps.toFixed(1) }} / 100 ({{ status.aps_band }})
          </span>
        </div>

        <div class="explanation-box">
          <strong>Plain-Language Explanation (FR-EX-01):</strong>
          <p>{{ status.explanation_text }}</p>
        </div>

        <div class="evidence-grid">
          <div>
            <h3>Model Scores <small class="muted">(not probability of danger)</small></h3>
            <p v-if="!sortedScores.length" class="muted">No classifier scores for current state.</p>
            <div v-for="[clsName, val] in sortedScores" :key="clsName" class="score-row">
              <span class="score-lbl">{{ clsName }}</span>
              <div class="score-bar-bg">
                <div class="score-bar" :style="{ width: `${Math.round(val * 100)}%` }"></div>
              </div>
              <span class="score-val">{{ val.toFixed(2) }}</span>
            </div>
          </div>

          <div>
            <h3>Fired Fuzzy Rules</h3>
            <p v-if="!firedRuleList.length" class="muted">No fuzzy rules active.</p>
            <ul v-else class="rule-list">
              <li v-for="[rid, strength] in firedRuleList" :key="rid">
                <strong>{{ rid }}</strong>: strength {{ Number(strength).toFixed(2) }}
              </li>
            </ul>
          </div>
        </div>

        <!-- Human-in-the-Loop Controls (FR-HR-01 to FR-HR-08) -->
        <div class="hitl-box">
          <h3>Human Review Actions <small class="muted">(Active Episode)</small></h3>
          <div class="btn-row">
            <button
              class="btn btn-confirm"
              :disabled="!status.episode_id || actionBusy"
              @click="runEpisodeAction('confirm')"
            >
              ✓ Confirm Alert
            </button>
            <button
              class="btn btn-mute"
              :disabled="!status.episode_id || actionBusy"
              @click="runEpisodeAction('mute')"
            >
              🔇 Mute Buzzer (5 min)
            </button>
          </div>
          <div class="fa-row">
            <input
              v-model="falseAlarmNote"
              type="text"
              maxlength="280"
              placeholder="Optional false-alarm note (≤280 chars; audit log only)…"
              :disabled="!status.episode_id || actionBusy"
            />
            <button
              class="btn btn-fa"
              :disabled="!status.episode_id || actionBusy"
              @click="runEpisodeAction('false-alarm')"
            >
              ⚑ Mark False Alarm
            </button>
          </div>
          <p v-if="actionNotice" class="notice-txt">{{ actionNotice }}</p>
        </div>
      </section>

      <!-- Bottom Left: Device Health & Provenance (FR-UI-04) -->
      <section class="card">
        <h2>Device Health &amp; Provenance</h2>
        <dl class="kv-list">
          <dt>Health State</dt>
          <dd><strong>{{ status.health.status }}</strong> <span v-if="status.health.cause">— {{ status.health.cause }}</span></dd>
          <dt>Time Since Last Telemetry</dt>
          <dd>{{ status.health.seconds_since_last_msg.toFixed(1) }} s</dd>
          <dt>Warm-Up Remaining</dt>
          <dd>{{ status.health.warmup_remaining_s }} s</dd>
          <dt>Latest Raw G / T / H</dt>
          <dd>
            {{ status.latest_g_raw ?? "—" }} ADC ·
            {{ status.latest_t_c !== null ? `${status.latest_t_c.toFixed(1)} °C` : "—" }} ·
            {{ status.latest_h_rh !== null ? `${status.latest_h_rh.toFixed(1)} %RH` : "—" }}
          </dd>
          <template v-if="health">
            <dt>Accepted / Rejected / Dup / OOO</dt>
            <dd>{{ health.accepted_count }} / {{ health.rejected_count }} / {{ health.duplicate_count }} / {{ health.out_of_order_count }}</dd>
            <dt>Model / Config SHA-256</dt>
            <dd class="mono">{{ health.model_version }} · {{ (health.rule_config_version || "").slice(0, 12) }}</dd>
          </template>
        </dl>
      </section>

      <!-- Bottom Right: 1x Sample Replay & Event History (FR-UI-07, FR-UI-09) -->
      <section class="card">
        <div class="card-head">
          <h2>Event History &amp; 1x Sample Replay</h2>
          <div class="replay-controls">
            <select v-model="selectedSample" aria-label="Sample replay CSV">
              <option v-for="f in sampleFiles" :key="f" :value="f">{{ f }}</option>
            </select>
            <button class="btn btn-primary btn-sm" @click="startSampleReplay">▶ Start 1x</button>
            <button class="btn btn-sm" @click="stopSampleReplay">■ Stop</button>
          </div>
        </div>
        <p v-if="replayNotice" class="notice-txt">{{ replayNotice }}</p>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Time (UTC)</th>
                <th>Episode</th>
                <th>Status</th>
                <th>Source</th>
                <th>APS</th>
                <th>Class</th>
                <th>Explanation</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="!events.length">
                <td colspan="7" class="muted">No status transitions logged yet.</td>
              </tr>
              <tr v-for="ev in events.slice(0, 20)" :key="ev.event_id">
                <td class="mono">{{ (ev.time_utc || "").slice(11, 19) }}</td>
                <td class="mono">{{ ev.episode_id || "—" }}</td>
                <td><strong>{{ ev.new_status }}</strong></td>
                <td>{{ ev.source }}</td>
                <td>{{ ev.aps !== null && ev.aps !== undefined ? Number(ev.aps).toFixed(1) : "—" }}</td>
                <td>{{ ev.predicted_class || "—" }}</td>
                <td class="expl-cell">{{ ev.explanation_text }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </main>

    <main v-else class="card" style="margin: 1rem;">Loading live status…</main>
  </div>
</template>
