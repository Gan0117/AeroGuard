<script setup>
import { computed } from "vue";

const props = defineProps({
  title: { type: String, required: true },
  unit: { type: String, default: "" },
  points: { type: Array, default: () => [] },
  color: { type: String, default: "#2563eb" },
  refValue: { type: Number, default: null },
  refLabel: { type: String, default: "Baseline" },
  minFloor: { type: Number, default: null },
});

const W = 420;
const H = 120;
const PAD_L = 42;
const PAD_R = 10;
const PAD_T = 10;
const PAD_B = 18;

const validValues = computed(() =>
  props.points.filter((v) => typeof v === "number" && Number.isFinite(v))
);

const bounds = computed(() => {
  const vals = [...validValues.value];
  if (typeof props.refValue === "number" && Number.isFinite(props.refValue)) {
    vals.push(props.refValue);
  }
  if (!vals.length) return { min: 0, max: 1 };
  let min = Math.min(...vals);
  let max = Math.max(...vals);
  if (props.minFloor !== null) min = Math.min(min, props.minFloor);
  if (max - min < 1e-6) {
    min -= 1;
    max += 1;
  }
  return { min, max };
});

function yFor(val) {
  const { min, max } = bounds.value;
  return PAD_T + ((max - val) / (max - min)) * (H - PAD_T - PAD_B);
}

const pathData = computed(() => {
  const n = props.points.length;
  if (n < 2) return "";
  const plotW = W - PAD_L - PAD_R;
  const cmds = [];
  let penDown = false;
  for (let i = 0; i < n; i++) {
    const v = props.points[i];
    if (typeof v !== "number" || !Number.isFinite(v)) {
      penDown = false;
      continue;
    }
    const x = PAD_L + (i / (n - 1)) * plotW;
    cmds.push(`${penDown ? "L" : "M"}${x.toFixed(1)},${yFor(v).toFixed(1)}`);
    penDown = true;
  }
  return cmds.join(" ");
});

const refY = computed(() =>
  typeof props.refValue === "number" && Number.isFinite(props.refValue)
    ? yFor(props.refValue)
    : null
);

const latest = computed(() => {
  const vals = validValues.value;
  return vals.length ? vals[vals.length - 1] : null;
});
</script>

<template>
  <div class="chart-card">
    <div class="chart-head">
      <span class="chart-title">{{ title }}</span>
      <span class="chart-latest">
        {{ latest !== null ? `${latest.toFixed(1)} ${unit}`.trim() : "—" }}
      </span>
    </div>
    <svg :viewBox="`0 0 ${W} ${H}`" class="chart-svg" role="img" :aria-label="title">
      <line :x1="PAD_L" :y1="PAD_T" :x2="W - PAD_R" :y2="PAD_T" class="grid-line" />
      <line :x1="PAD_L" :y1="H - PAD_B" :x2="W - PAD_R" :y2="H - PAD_B" class="grid-line" />
      <text :x="PAD_L - 4" :y="PAD_T + 8" text-anchor="end" class="axis-txt">
        {{ bounds.max.toFixed(0) }}
      </text>
      <text :x="PAD_L - 4" :y="H - PAD_B" text-anchor="end" class="axis-txt">
        {{ bounds.min.toFixed(0) }}
      </text>
      <template v-if="refY !== null">
        <line
          :x1="PAD_L"
          :y1="refY"
          :x2="W - PAD_R"
          :y2="refY"
          stroke="#16a34a"
          stroke-dasharray="4 3"
          stroke-width="1.2"
        />
        <text :x="W - PAD_R - 2" :y="Math.max(PAD_T + 10, refY - 3)" text-anchor="end" class="ref-txt">
          {{ refLabel }}
        </text>
      </template>
      <path
        v-if="pathData"
        :d="pathData"
        fill="none"
        :stroke="color"
        stroke-width="2"
        stroke-linejoin="round"
        stroke-linecap="round"
      />
      <text v-else :x="W / 2" :y="H / 2" text-anchor="middle" class="axis-txt">
        Waiting for telemetry samples…
      </text>
    </svg>
  </div>
</template>
