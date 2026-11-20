import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import {
  confirmForgotPassword,
  confirmSignUp,
  forgotPassword,
  getCurrentSession,
  signIn,
  signOut,
  signUp,
  respondToMfa,
  associateSoftwareMfa,
  verifyAndEnableSoftwareMfa,
  type AuthChallenge,
  type AuthSession,
  type MfaSetup,
} from "./cognito";

type AuthContextValue = {
  session: AuthSession | null;
  challenge: AuthChallenge | null;
  mfaSetup: MfaSetup | null;
  signIn: (email: string, password: string) => Promise<void>;
  respondToMfa: (code: string) => Promise<void>;
  signUp: (email: string, password: string, displayName: string) => Promise<void>;
  confirmSignUp: (email: string, code: string) => Promise<void>;
  forgotPassword: (email: string) => Promise<void>;
  confirmForgotPassword: (email: string, code: string, password: string) => Promise<void>;
  startMfaEnrollment: () => Promise<void>;
  completeMfaEnrollment: (code: string) => Promise<void>;
  signOut: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<AuthSession | null>(getCurrentSession());
  const [challenge, setChallenge] = useState<AuthChallenge | null>(null);
  const [mfaSetup, setMfaSetup] = useState<MfaSetup | null>(null);

  const value = useMemo<AuthContextValue>(
    () => ({
      session,
      challenge,
      mfaSetup,
      async signIn(email, password) {
        const result = await signIn(email, password);
        if ("challenge" in result) {
          setChallenge(result.challenge);
          return;
        }
        setChallenge(null);
        setSession(result.session);
      },
      async respondToMfa(code) {
        if (!challenge) throw new Error("No MFA challenge is pending");
        const result = await respondToMfa(challenge, code);
        if ("challenge" in result) {
          setChallenge(result.challenge);
          return;
        }
        setChallenge(null);
        setSession(result.session);
      },
      async signUp(email, password, displayName) {
        await signUp(email, password, displayName);
      },
      async confirmSignUp(email, code) {
        await confirmSignUp(email, code);
      },
      async forgotPassword(email) {
        await forgotPassword(email);
      },
      async confirmForgotPassword(email, code, password) {
        await confirmForgotPassword(email, code, password);
      },
      async startMfaEnrollment() {
        setMfaSetup(await associateSoftwareMfa());
      },
      async completeMfaEnrollment(code) {
        if (!mfaSetup) throw new Error("Start MFA setup first");
        await verifyAndEnableSoftwareMfa(mfaSetup, code);
        setMfaSetup(null);
      },
      async signOut() {
        await signOut();
        setSession(null);
        setChallenge(null);
        setMfaSetup(null);
      },
    }),
    [challenge, mfaSetup, session],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used within AuthProvider");
  return context;
}
