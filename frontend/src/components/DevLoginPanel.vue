<script setup lang="ts">
import Button from "primevue/button";
import Message from "primevue/message";
import { computed } from "vue";
import { useAuthStore, type TestLoginError } from "@/stores/auth";
// Development-only sign-in. Rendered only when the backend reports test
// authentication as enabled. Only the two predefined handles can be sent.
const auth = useAuthStore();
const ERROR_MESSAGES: Record<TestLoginError, string> = {
  not_available:
    "Demo accounts are not available. The demo seed may not have been run in this environment.",
  inconsistent: "Demo accounts are inconsistent. Re-run the demo seed.",
  rejected: "The sign-in request was rejected.",
  failed: "Could not sign in. Please try again.",
};
const errorMessage = computed(() =>
  auth.testLoginError ? ERROR_MESSAGES[auth.testLoginError] : null,
);
const busy = computed(() => auth.testLoginPending !== null);
</script>
<template>
  <section
    class="mt-4 flex w-full max-w-md flex-col items-center gap-3 border-t border-surface-200 pt-4 dark:border-surface-700"
    aria-labelledby="dev-login-heading"
  >
    <h2 id="dev-login-heading" class="text-lg font-semibold">Development login</h2>
    <p class="text-sm text-surface-600 dark:text-surface-300">For local development only.</p>
    <div class="flex w-full flex-col gap-2 sm:flex-row sm:justify-center">
      <Button
        label="Demo Admin"
        icon="pi pi-shield"
        severity="secondary"
        outlined
        :disabled="busy"
        :loading="auth.testLoginPending === 'admin'"
        @click="auth.testLogin('admin')"
      />
      <Button
        label="Demo User"
        icon="pi pi-user"
        severity="secondary"
        outlined
        :disabled="busy"
        :loading="auth.testLoginPending === 'user'"
        @click="auth.testLogin('user')"
      />
    </div>
    <Message v-if="errorMessage" severity="error" role="alert" size="small">
      {{ errorMessage }}
    </Message>
  </section>
</template>
