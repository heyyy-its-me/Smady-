import React, { createContext, useContext, useState, useEffect, ReactNode } from "react";
import type { User } from "@/types";
import { api, formatApiError } from "@/lib/api";

interface AuthContextType {
  user: User | null;
  isAuthenticated: boolean;
  authLoading: boolean;
  login: (email: string, password: string) => Promise<void>;
  signup: (fullName: string, email: string, company: string, password: string) => Promise<number>;
  verifySignupOtp: (email: string, code: string) => Promise<void>;
  resendSignupOtp: (email: string) => Promise<number>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [authLoading, setAuthLoading] = useState(true);

  useEffect(() => {
    api
      .get("/auth/me")
      .then(({ data }) => setUser(data))
      .catch(() => setUser(null))
      .finally(() => setAuthLoading(false));
  }, []);

  const login = async (email: string, password: string) => {
    try {
      const { data } = await api.post("/auth/login", { email, password });
      setUser(data);
    } catch (e) {
      throw new Error(formatApiError(e));
    }
  };

  const signup = async (fullName: string, email: string, company: string, password: string) => {
    try {
      const { data } = await api.post("/auth/signup", { fullName, email, company, password });
      return Number(data.resend_available_in || 0);
    } catch (e) {
      throw new Error(formatApiError(e));
    }
  };

  const verifySignupOtp = async (email: string, code: string) => {
    try {
      const { data } = await api.post("/auth/signup/verify", { email, code });
      setUser(data);
    } catch (e) {
      throw new Error(formatApiError(e));
    }
  };

  const resendSignupOtp = async (email: string) => {
    try {
      const { data } = await api.post("/auth/signup/resend-otp", { email });
      return Number(data.resend_available_in || 0);
    } catch (e) {
      throw new Error(formatApiError(e));
    }
  };

  const logout = async () => {
    try {
      await api.post("/auth/logout");
    } catch {
      // ignore
    }
    setUser(null);
  };

  return (
    <AuthContext.Provider value={{ user, isAuthenticated: !!user, authLoading, login, signup, verifySignupOtp, resendSignupOtp, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
