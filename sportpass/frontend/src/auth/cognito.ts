export type AuthSession = {
  accessToken: string;
  idToken: string;
  refreshToken?: string;
  expiresAt: number;
};

export type AuthChallenge = {
  name: "SMS_MFA" | "SOFTWARE_TOKEN_MFA" | "NEW_PASSWORD_REQUIRED";
  session: string;
  username: string;
};

export type MfaSetup = {
  secretCode: string;
  session: string;
};

type CognitoResponse = {
  AuthenticationResult?: {
    AccessToken?: string;
    IdToken?: string;
    RefreshToken?: string;
    ExpiresIn?: number;
  };
  ChallengeName?: string;
  Session?: string;
  SecretCode?: string;
  Status?: string;
  ChallengeParameters?: { USER_ID_FOR_SRP?: string };
  UserSub?: string;
  UserConfirmed?: boolean;
};

const region = import.meta.env.VITE_COGNITO_REGION;
const clientId = import.meta.env.VITE_COGNITO_USER_POOL_CLIENT_ID;
const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");
const REFRESH_TOKEN_STORAGE_KEY = "sportpass_cognito_refresh_token";
let currentSession: AuthSession | null = null;
let refreshInFlight: Promise<AuthSession> | null = null;

export function isConfigured(): boolean {
  return Boolean(region && clientId && apiBaseUrl);
}

export function getCurrentSession(): AuthSession | null {
  return currentSession;
}

export async function getValidSession(): Promise<AuthSession | null> {
  restoreSessionFromTab();
  if (!currentSession) return null;
  if (currentSession.expiresAt - Date.now() > 60_000) return currentSession;
  if (!currentSession.refreshToken) {
    currentSession = null;
    clearStoredRefreshToken();
    return null;
  }

  const refreshToken = currentSession.refreshToken;
  if (!refreshInFlight) {
    refreshInFlight = refreshSession(refreshToken).finally(() => {
      refreshInFlight = null;
    });
  }
  try {
    return await refreshInFlight;
  } catch {
    currentSession = null;
    clearStoredRefreshToken();
    return null;
  }
}

/**
 * Refresh an active session even when its current token is still valid.
 * Cognito group membership is emitted in newly issued tokens, so this is
 * needed after an admin/organizer assignment made while the app is open.
 */
export async function refreshCurrentSession(): Promise<AuthSession | null> {
  restoreSessionFromTab();
  if (!currentSession) return null;
  if (!currentSession.refreshToken) return currentSession;

  const refreshToken = currentSession.refreshToken;
  if (!refreshInFlight) {
    refreshInFlight = refreshSession(refreshToken).finally(() => {
      refreshInFlight = null;
    });
  }
  try {
    return await refreshInFlight;
  } catch {
    currentSession = null;
    clearStoredRefreshToken();
    return null;
  }
}

export async function signUp(email: string, password: string, displayName: string) {
  return request<CognitoResponse>("AWSCognitoIdentityProviderService.SignUp", {
    ClientId: required(clientId, "Cognito client ID"),
    Username: email,
    Password: password,
    UserAttributes: [
      { Name: "email", Value: email },
      { Name: "name", Value: displayName },
    ],
  });
}

export async function confirmSignUp(email: string, code: string) {
  return request<CognitoResponse>("AWSCognitoIdentityProviderService.ConfirmSignUp", {
    ClientId: required(clientId, "Cognito client ID"),
    Username: email,
    ConfirmationCode: code,
  });
}

export async function resendConfirmationCode(email: string) {
  return request<CognitoResponse>("AWSCognitoIdentityProviderService.ResendConfirmationCode", {
    ClientId: required(clientId, "Cognito client ID"),
    Username: email,
  });
}

export async function signIn(
  email: string,
  password: string,
): Promise<{ session: AuthSession } | { challenge: AuthChallenge }> {
  const response = await request<CognitoResponse>("AWSCognitoIdentityProviderService.InitiateAuth", {
    ClientId: required(clientId, "Cognito client ID"),
    AuthFlow: "USER_PASSWORD_AUTH",
    AuthParameters: { USERNAME: email, PASSWORD: password },
  });
  return completeAuthResponse(response, email);
}

export async function respondToMfa(challenge: AuthChallenge, code: string) {
  const response = await request<CognitoResponse>("AWSCognitoIdentityProviderService.RespondToAuthChallenge", {
    ClientId: required(clientId, "Cognito client ID"),
    ChallengeName: challenge.name,
    Session: challenge.session,
    ChallengeResponses: {
      USERNAME: challenge.username,
      ...(challenge.name === "SMS_MFA" ? { SMS_MFA_CODE: code } : { SOFTWARE_TOKEN_MFA_CODE: code }),
    },
  });
  return completeAuthResponse(response, challenge.username);
}

export async function forgotPassword(email: string) {
  return request<CognitoResponse>("AWSCognitoIdentityProviderService.ForgotPassword", {
    ClientId: required(clientId, "Cognito client ID"),
    Username: email,
  });
}

export async function confirmForgotPassword(email: string, code: string, password: string) {
  return request<CognitoResponse>("AWSCognitoIdentityProviderService.ConfirmForgotPassword", {
    ClientId: required(clientId, "Cognito client ID"),
    Username: email,
    ConfirmationCode: code,
    Password: password,
  });
}

export async function associateSoftwareMfa(): Promise<MfaSetup> {
  const session = await getValidSession();
  if (!session) throw new Error("Sign in is required");
  const response = await request<CognitoResponse>("AWSCognitoIdentityProviderService.AssociateSoftwareToken", {
    AccessToken: session.accessToken,
  });
  if (!response.SecretCode || !response.Session) {
    throw new Error("Cognito did not return MFA setup details");
  }
  return { secretCode: response.SecretCode, session: response.Session };
}

export async function verifyAndEnableSoftwareMfa(setup: MfaSetup, code: string): Promise<void> {
  if (!/^\d{6}$/.test(code)) throw new Error("MFA code must contain 6 digits");
  const response = await request<CognitoResponse>("AWSCognitoIdentityProviderService.VerifySoftwareToken", {
    Session: setup.session,
    UserCode: code,
    FriendlyDeviceName: "SportPass authenticator",
  });
  if (response.Status !== "SUCCESS") throw new Error("The MFA code could not be verified");
  const session = await getValidSession();
  if (!session) throw new Error("Sign in is required");
  await request<CognitoResponse>("AWSCognitoIdentityProviderService.SetUserMFAPreference", {
    AccessToken: session.accessToken,
    SoftwareTokenMfaSettings: { Enabled: true, PreferredMfa: true },
  });
}

export async function refreshSession(refreshToken: string): Promise<AuthSession> {
  const response = await request<CognitoResponse>("AWSCognitoIdentityProviderService.InitiateAuth", {
    ClientId: required(clientId, "Cognito client ID"),
    AuthFlow: "REFRESH_TOKEN_AUTH",
    AuthParameters: { REFRESH_TOKEN: refreshToken },
  });
  const result = response.AuthenticationResult;
  if (!result?.AccessToken || !result.IdToken) {
    throw new Error("Cognito did not return a refreshed session");
  }
  currentSession = {
    accessToken: result.AccessToken,
    idToken: result.IdToken,
    refreshToken,
    expiresAt: Date.now() + (result.ExpiresIn ?? 3600) * 1000,
  };
  persistRefreshToken(refreshToken);
  return currentSession;
}

export async function signOut(): Promise<void> {
  const accessToken = currentSession?.accessToken;
  currentSession = null;
  clearStoredRefreshToken();
  if (!accessToken) return;
  try {
    await request<CognitoResponse>("AWSCognitoIdentityProviderService.GlobalSignOut", {
      AccessToken: accessToken,
    });
  } catch {
    // Local credentials are already cleared; a network failure must not keep the user signed in.
  }
}

export function getApiBaseUrl(): string {
  return apiBaseUrl;
}

async function request<T>(target: string, body: Record<string, unknown>): Promise<T> {
  if (!region) throw new Error("VITE_COGNITO_REGION is not configured");
  const response = await fetch(`https://cognito-idp.${region}.amazonaws.com/`, {
    method: "POST",
    headers: {
      "content-type": "application/x-amz-json-1.1",
      "x-amz-target": target,
    },
    body: JSON.stringify(body),
  });
  const payload = (await response.json()) as { message?: string; __type?: string } & T;
  if (!response.ok) {
    throw new Error(payload.message ?? "Authentication request failed");
  }
  return payload;
}

function completeAuthResponse(
  response: CognitoResponse,
  username: string,
): { session: AuthSession } | { challenge: AuthChallenge } {
  const result = response.AuthenticationResult;
  if (result?.AccessToken && result.IdToken) {
    currentSession = {
      accessToken: result.AccessToken,
      idToken: result.IdToken,
      refreshToken: result.RefreshToken,
      expiresAt: Date.now() + (result.ExpiresIn ?? 3600) * 1000,
    };
    persistRefreshToken(currentSession.refreshToken);
    return { session: currentSession };
  }
  if (
    (response.ChallengeName === "SMS_MFA" ||
      response.ChallengeName === "SOFTWARE_TOKEN_MFA" ||
      response.ChallengeName === "NEW_PASSWORD_REQUIRED") &&
    response.Session
  ) {
    return {
      challenge: {
        name: response.ChallengeName,
        session: response.Session,
        username: response.ChallengeParameters?.USER_ID_FOR_SRP ?? username,
      },
    };
  }
  throw new Error("Cognito returned an unsupported authentication challenge");
}

function required(value: string | undefined, label: string): string {
  if (!value) throw new Error(`${label} is not configured`);
  return value;
}

function restoreSessionFromTab(): void {
  if (currentSession) return;
  const refreshToken = readStoredRefreshToken();
  if (refreshToken) {
    // Access and ID tokens stay in memory. The refresh token survives a page
    // reload so Cognito can issue fresh short-lived tokens. Keep the legacy
    // sessionStorage copy for existing tabs and migrate it into localStorage;
    // this fixes refresh/logout-on-reload without putting access tokens in
    // browser storage.
    currentSession = { accessToken: "", idToken: "", refreshToken, expiresAt: 0 };
  }
}

function persistRefreshToken(refreshToken: string | undefined): void {
  if (!refreshToken) return;
  try { window.localStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, refreshToken); } catch { /* Continue with tab storage. */ }
  try { window.sessionStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, refreshToken); } catch { /* Memory-only auth remains available. */ }
}

function readStoredRefreshToken(): string | null {
  try {
    const refreshToken = window.localStorage.getItem(REFRESH_TOKEN_STORAGE_KEY) ?? window.sessionStorage.getItem(REFRESH_TOKEN_STORAGE_KEY);
    if (refreshToken) window.sessionStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, refreshToken);
    return refreshToken?.trim() || null;
  } catch {
    return null;
  }
}

function clearStoredRefreshToken(): void {
  try { window.localStorage.removeItem(REFRESH_TOKEN_STORAGE_KEY); } catch { /* Ignore storage failures. */ }
  try { window.sessionStorage.removeItem(REFRESH_TOKEN_STORAGE_KEY); } catch { /* Ignore storage failures. */ }
}
