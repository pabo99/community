// Authentication store: the authenticated user and session actions.
//
// This is genuine shared application state (justifying Pinia). It never stores
// tokens — the session lives in an HttpOnly cookie managed by the backend.

import { defineStore } from "pinia";
import { ref } from "vue";

import { apiGet, apiPost, ApiError } from "@/api/client";

export interface Me {
  id: string;
  display_name: string | null;
  github_username: string | null;
  is_superadmin: boolean;
}

export type TestLoginHandle = "admin" | "user";
export type TestLoginError = "not_available" | "inconsistent" | "rejected" | "failed";
export const useAuthStore = defineStore("auth", () => {
  const me = ref<Me | null>(null);
  const loading = ref(false);
  const loaded = ref(false);

  const testAuthEnabled = ref(false);
  const testLoginPending = ref<TestLoginHandle | null>(null);
  const testLoginError = ref<TestLoginError | null>(null);
  let testLoginPromise: Promise<void> | null = null;
  const isAuthenticated = () => me.value !== null;
  // UX-only: backend authorization is authoritative. Guards derived from this
  // only hide/show navigation; they never grant access.
  const isSuperadmin = () => me.value?.is_superadmin === true;

  // The login endpoint performs OAuth redirects, so navigate the whole page.
  function login(): void {
    window.location.assign("/api/auth/github/login");
  }

  async function fetchMe(): Promise<void> {
    loading.value = true;
    try {
      me.value = await apiGet<Me>("/api/me");
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        me.value = null;
      } else {
        throw error;
      }
    } finally {
      loading.value = false;
      loaded.value = true;
    }
  }

  // The backend is the sole source of truth. Fail closed: only an object whose
  // test_auth_enabled is exactly true enables the development login UI.
  async function fetchAuthConfig(): Promise<void> {
    try {
      const config = await apiGet<unknown>("/api/auth/config");
      testAuthEnabled.value =
        typeof config === "object" &&
        config !== null &&
        (config as { test_auth_enabled?: unknown }).test_auth_enabled === true;
    } catch {
      testAuthEnabled.value = false;
    }
  }
  function classifyTestLoginError(error: unknown): TestLoginError {
    if (error instanceof ApiError) {
      if (error.status === 404) return "not_available";
      if (error.status === 409) return "inconsistent";
      if (error.status === 403 || error.status === 415 || error.status === 422) {
        return "rejected";
      }
    }
    return "failed";
  }
  async function runTestLogin(handle: TestLoginHandle): Promise<void> {
    try {
      await apiPost("/api/test-auth/login", { handle });
      await fetchMe();
      if (me.value === null) {
        testLoginError.value = "failed";
      }
    } catch (error) {
      me.value = null;
      testLoginError.value = classifyTestLoginError(error);
    }
  }
  // Ignores a second call while one is pending (returns the same promise).
  function testLogin(handle: TestLoginHandle): Promise<void> {
    if (testLoginPromise) {
      return testLoginPromise;
    }
    testLoginError.value = null;
    testLoginPending.value = handle;
    testLoginPromise = runTestLogin(handle).finally(() => {
      testLoginPending.value = null;
      testLoginPromise = null;
    });
    return testLoginPromise;
  }
  async function logout(): Promise<void> {
    await apiPost("/api/auth/logout");
    me.value = null;
  }

  return {
    me,
    loading,
    loaded,
    isAuthenticated,
    isSuperadmin,
    login,
    fetchMe,
    testAuthEnabled,
    testLoginPending,
    testLoginError,
    fetchAuthConfig,
    testLogin,
    logout,
  };
});
