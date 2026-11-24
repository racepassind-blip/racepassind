import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

describe("Cognito session bootstrap", () => {
  beforeEach(() => {
    vi.resetModules();
    vi.stubEnv("VITE_COGNITO_REGION", "ap-south-1");
    vi.stubEnv("VITE_COGNITO_USER_POOL_CLIENT_ID", "client-id");
    vi.stubEnv("VITE_API_BASE_URL", "https://api.example.test");
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
    window.sessionStorage.clear();
  });

  it("refreshes a tab-persisted Cognito session after a browser reload", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          AuthenticationResult: {
            AccessToken: "access-token",
            IdToken: "id-token",
            RefreshToken: "refresh-token",
            ExpiresIn: 3600,
          },
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          AuthenticationResult: {
            AccessToken: "refreshed-access-token",
            IdToken: "refreshed-id-token",
            ExpiresIn: 3600,
          },
        }),
      });
    vi.stubGlobal("fetch", fetchMock);

    const firstLoad = await import("@/auth/cognito");
    await firstLoad.signIn("admin@example.test", "password");
    expect(window.sessionStorage.getItem("sportpass_cognito_refresh_token")).toBe("refresh-token");

    vi.resetModules();
    const reloadedModule = await import("@/auth/cognito");
    const session = await reloadedModule.getValidSession();

    expect(session?.idToken).toBe("refreshed-id-token");
    expect(session?.accessToken).toBe("refreshed-access-token");
    expect(session?.refreshToken).toBe("refresh-token");
  });
});
