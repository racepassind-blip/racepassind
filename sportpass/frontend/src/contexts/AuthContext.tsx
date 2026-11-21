import { createContext, ReactNode, useCallback, useContext, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { ApiError, apiRequest, setAuthTokenProvider, setUnauthorizedHandler } from "@/lib/api";
import {
  getValidSession,
  respondToMfa,
  respondToNewPassword,
  signIn,
  signOut,
  type AuthChallenge,
} from "@/auth/cognito";

export type UserRole = "admin" | "organizer" | "participant" | "user";

export interface AuthUser {
  id: string;
  name: string;
  email: string;
  phone: string | null;
  role: UserRole;
  mfaEnabled: boolean;
  mfaRequired: boolean;
}

interface UserProfile {
  userId: string;
  email: string | null;
  displayName: string;
  roles: string[];
  phone?: string | null;
  mfaEnabled?: boolean;
  mfaRequired?: boolean;
}

interface AuthContextType {
  user: AuthUser | null;
  isLoading: boolean;
  isInitialized: boolean;
  authError: string | null;
  login: (email: string, password: string, challengeResponse?: { mfaCode?: string; newPassword?: string }) => Promise<AuthUser>;
  logout: () => Promise<void>;
  retryBootstrap: () => void;
  isAdmin: boolean;
  isStaff: boolean;
  isParticipant: boolean;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

const publicQueryKeys = new Set([
  "events", "event-search", "public-product-listings", "public-event-results",
  "public-standings", "public-number-list",
]);

function clearAccountCache(queryClient: ReturnType<typeof useQueryClient>) {
  queryClient.removeQueries({ predicate: (query) => !publicQueryKeys.has(String(query.queryKey[0])) });
  queryClient.getMutationCache().clear();
}

function profileToUser(profile: UserProfile): AuthUser {
  const roles = new Set((profile.roles ?? []).map((role) => role.toLowerCase()));
  const role: UserRole = roles.has("admin")
    ? "admin"
    : roles.has("organizer")
      ? "organizer"
      : roles.has("participant") || roles.has("user")
        ? "participant"
        : "user";
  return {
    id: profile.userId,
    name: profile.displayName || profile.email || "SportPass user",
    email: profile.email ?? "",
    phone: profile.phone ?? null,
    role,
    mfaEnabled: profile.mfaEnabled ?? false,
    mfaRequired: profile.mfaRequired ?? false,
  };
}

function LegacyCompatibleAuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [user, setUser] = useState<AuthUser | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isInitialized, setIsInitialized] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [challenge, setChallenge] = useState<AuthChallenge | null>(null);

  const clearSession = useCallback(() => {
    setUser(null);
    setChallenge(null);
    clearAccountCache(queryClient);
  }, [queryClient]);

  const loadCurrentUser = useCallback(async (): Promise<AuthUser | null> => {
    const session = await getValidSession();
    if (!session) return null;
    const profile = await apiRequest<UserProfile>("/me");
    const nextUser = profileToUser(profile);
    setUser(nextUser);
    return nextUser;
  }, []);

  const bootstrap = useCallback(async () => {
    setIsLoading(true);
    setAuthError(null);
    try {
      const currentUser = await loadCurrentUser();
      if (!currentUser) clearSession();
    } catch (error) {
      clearSession();
      if (!(error instanceof ApiError) || error.status !== 401) {
        setAuthError(error instanceof Error ? error.message : "Could not connect to SportPass");
      }
    } finally {
      setIsLoading(false);
      setIsInitialized(true);
    }
  }, [clearSession, loadCurrentUser]);

  useEffect(() => {
    setAuthTokenProvider(async () => (await getValidSession())?.idToken ?? null);
    setUnauthorizedHandler(clearSession);
    void bootstrap();
    return () => {
      setAuthTokenProvider(null);
      setUnauthorizedHandler(null);
    };
  }, [bootstrap, clearSession]);

  const login = useCallback(async (email: string, password: string, challengeResponse?: { mfaCode?: string; newPassword?: string }) => {
    setIsLoading(true);
    setAuthError(null);
    try {
      const result = challenge && challengeResponse?.newPassword && challenge.name === "NEW_PASSWORD_REQUIRED"
        ? await respondToNewPassword(challenge, challengeResponse.newPassword)
        : challenge && challengeResponse?.mfaCode
          ? await respondToMfa(challenge, challengeResponse.mfaCode)
        : await signIn(email, password);
      if ("challenge" in result) {
        setChallenge(result.challenge);
        throw new ApiError(401, result.challenge.name === "NEW_PASSWORD_REQUIRED" ? "new_password_required" : "admin_mfa_required");
      }
      setChallenge(null);
      clearAccountCache(queryClient);
      const nextUser = await loadCurrentUser();
      if (!nextUser) throw new ApiError(401, "Could not load the SportPass profile");
      setIsInitialized(true);
      return nextUser;
    } finally {
      setIsLoading(false);
    }
  }, [challenge, loadCurrentUser, queryClient]);

  const logout = useCallback(async () => {
    setIsLoading(true);
    try { await signOut(); }
    finally {
      clearSession();
      setIsLoading(false);
    }
  }, [clearSession]);

  const isAdmin = user?.role === "admin";
  const isStaff = user?.role === "admin" || user?.role === "organizer";
  const isParticipant = user?.role === "participant" || user?.role === "user";

  return (
    <AuthContext.Provider value={{
      user,
      isLoading,
      isInitialized,
      authError,
      login,
      logout,
      retryBootstrap: () => void bootstrap(),
      isAdmin,
      isStaff,
      isParticipant,
    }}>
      {children}
    </AuthContext.Provider>
  );
}

export function AuthProvider({ children }: { children: ReactNode }) {
  return <LegacyCompatibleAuthProvider>{children}</LegacyCompatibleAuthProvider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used within AuthProvider");
  return context;
}
