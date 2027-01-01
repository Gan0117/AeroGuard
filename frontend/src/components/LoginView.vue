<script setup>
import { ref } from "vue";
import { DISCLAIMER_TEXT } from "../api";

const props = defineProps({
  errorMessage: { type: String, default: "" },
  busy: { type: Boolean, default: false },
});
const emit = defineEmits(["login"]);

const username = ref("");
const password = ref("");

function onSubmit() {
  if (!username.value.trim() || !password.value) return;
  emit("login", { username: username.value.trim(), password: password.value });
}
</script>

<template>
  <main class="login-wrap">
    <div class="disclaimer-bar" role="note">{{ DISCLAIMER_TEXT }}</div>
    <section class="card login-card">
      <h1>AeroGuard Dashboard</h1>
      <p class="muted">Sign in to view live screening status, explanations, and audit controls (FR-UI-10).</p>
      <form @submit.prevent="onSubmit" class="login-form">
        <label>
          <span>Username</span>
          <input v-model="username" type="text" autocomplete="username" required />
        </label>
        <label>
          <span>Password</span>
          <input v-model="password" type="password" autocomplete="current-password" required />
        </label>
        <p v-if="errorMessage" class="error-txt" role="alert">{{ errorMessage }}</p>
        <button type="submit" class="btn btn-primary" :disabled="busy">
          {{ busy ? "Signing in…" : "Sign In" }}
        </button>
      </form>
    </section>
  </main>
</template>
