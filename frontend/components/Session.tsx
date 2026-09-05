"use client";

import {
  createContext, useCallback, useContext, useEffect, useMemo, useState,
} from "react";
import { useRouter } from "next/navigation";
import { Account, login as apiLogin, logout as apiLogout, me, signup as apiSignup } from "@/lib/api";

type Ctx = {
  account: Account | null;
  loading: boolean;
  signIn: (email: string, password: string) => Promise<void>;
  register: (email: string, password: string, restaurant: string) => Promise<void>;
  signOut: () => Promise<void>;
};

const SessionContext = createContext<Ctx | null>(null);

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const [account, setAccount] = useState<Account | null>(null);
  const [loading, setLoading] = useState(true);

  /* The session lives in an httpOnly cookie the page cannot read, so the only
     way to know whether we are signed in is to ask the server. */
  useEffect(() => {
    me()
      .then(setAccount)
      .catch(() => setAccount(null))
      .finally(() => setLoading(false));
  }, []);

  const signIn = useCallback(async (email: string, password: string) => {
    setAccount(await apiLogin(email, password));
  }, []);

  const register = useCallback(async (email: string, password: string, restaurant: string) => {
    setAccount(await apiSignup(email, password, restaurant));
  }, []);

  const signOut = useCallback(async () => {
    await apiLogout();
    setAccount(null);
  }, []);

  const value = useMemo(
    () => ({ account, loading, signIn, register, signOut }),
    [account, loading, signIn, register, signOut]
  );

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession() {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("useSession must be used inside SessionProvider");
  return ctx;
}

/* ------------------------------------------------------------------ */
/* Sign in / sign up                                                   */
/* ------------------------------------------------------------------ */
export function AuthForm({ mode }: { mode: "login" | "signup" }) {
  const { signIn, register, account, loading } = useSession();
  const router = useRouter();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [restaurant, setRestaurant] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!loading && account) router.replace("/");
  }, [account, loading, router]);

  const isSignup = mode === "signup";

  async function submit() {
    setError(null);
    setBusy(true);
    try {
      if (isSignup) await register(email.trim(), password, restaurant.trim());
      else await signIn(email.trim(), password);
      router.replace("/");
    } catch (e) {
      setError(e instanceof Error ? e.message : "That did not work. Try again.");
    } finally {
      setBusy(false);
    }
  }

  const canSubmit = email.trim().length > 3 && password.length > 0 && !busy;

  return (
    <main className="wrap auth-wrap">
      <div className="eyebrow">Settlement reconciliation</div>
      <h1 style={{ marginBottom: "1.4rem" }}>
        {isSignup ? (
          <>Set up your<br /><span className="quiet">nightly close.</span></>
        ) : (
          <>Welcome back.<br /><span className="quiet">Let&apos;s balance the night.</span></>
        )}
      </h1>

      <div className="panel" style={{ maxWidth: 430 }}>
        <div className="panel-body">
          {isSignup && (
            <label className="field">
              <span className="field-label">Restaurant name</span>
              <input
                value={restaurant}
                onChange={(e) => setRestaurant(e.target.value)}
                placeholder="Shanti Family Restaurant"
                autoComplete="organization"
              />
            </label>
          )}

          <label className="field">
            <span className="field-label">Email</span>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete="email"
              onKeyDown={(e) => e.key === "Enter" && canSubmit && submit()}
            />
          </label>

          <label className="field">
            <span className="field-label">Password</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete={isSignup ? "new-password" : "current-password"}
              onKeyDown={(e) => e.key === "Enter" && canSubmit && submit()}
            />
            {isSignup && (
              <span className="hint">
                At least 10 characters. A short phrase you will remember beats a
                clever word you will not.
              </span>
            )}
          </label>

          {error && <div className="err" style={{ marginTop: ".8rem" }}>{error}</div>}

          <button
            className="btn"
            style={{ width: "100%", marginTop: "1rem" }}
            disabled={!canSubmit}
            onClick={submit}
          >
            {busy ? "One moment…" : isSignup ? "Create account" : "Sign in"}
          </button>

          <p className="note" style={{ marginTop: "1rem" }}>
            {isSignup ? (
              <>Already set up? <a href="/login">Sign in</a>.</>
            ) : (
              <>No account yet? <a href="/signup">Create one</a>.</>
            )}
          </p>
        </div>
      </div>

      <p className="note" style={{ maxWidth: "44ch", marginTop: "1.2rem" }}>
        Your books stay yours. Every run is stored against your account only, and
        nothing you upload is visible to anyone else.{" "}
        <a href="/how-it-works.html">See how the reconciliation works</a> before signing up.
      </p>
    </main>
  );
}
