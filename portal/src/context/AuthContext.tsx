import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate } from "react-router-dom";
import {
  api,
  AuthMe,
  InstallationSummary,
  onUnauthorized,
  PortalConfig,
  Role,
  ROLE_RANK,
} from "../api/client";

interface AuthState {
  loading: boolean;
  me: AuthMe | null;
  config: PortalConfig | null;
  installations: InstallationSummary[];
  selectedId: number | null;
  activeInstallation: InstallationSummary | null;
  activeRole: Role;
  can: (minRole: Role) => boolean;
  sessionExpired: boolean;
  clearSessionExpired: () => void;
  setSelectedId: (id: number | null) => void;
  reload: () => Promise<void>;
  refreshInstallations: () => Promise<void>;
  logout: () => Promise<void>;
  logoutAll: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);
const STORAGE_KEY = "agentharness.installation_id";
const LEGACY_STORAGE_KEY = "pg_swe_harness_installation_id";
const RETURN_TO_KEY = "agentharness.return_to";

function readInitialSelectedId(): number | null {
  try {
    const saved = localStorage.getItem(STORAGE_KEY) ?? localStorage.getItem(LEGACY_STORAGE_KEY);
    return saved && /^\d+$/.test(saved) ? Number(saved) : null;
  } catch {
    return null;
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const [loading, setLoading] = useState(true);
  const [me, setMe] = useState<AuthMe | null>(null);
  const [config, setConfig] = useState<PortalConfig | null>(null);
  const [installations, setInstallations] = useState<InstallationSummary[]>([]);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [selectedId, setSelectedIdState] = useState<number | null>(readInitialSelectedId);

  const setSelectedId = useCallback((id: number | null) => {
    setSelectedIdState(id);
    try {
      if (id != null) localStorage.setItem(STORAGE_KEY, String(id));
      else localStorage.removeItem(STORAGE_KEY);
    } catch {
      // ignore storage failures
    }
  }, []);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const [meData, cfgData] = await Promise.all([api.me(), api.config()]);
      setMe(meData);
      setConfig(cfgData);
      if (meData.authenticated) {
        setSessionExpired(false);
        const list = await api.listInstallations();
        setInstallations(list.installations);
        const ids = list.installations.map((i) => i.id);
        setSelectedIdState((prev) => {
          const urlInst = new URLSearchParams(window.location.search).get("installation_id");
          if (urlInst && /^\d+$/.test(urlInst) && ids.includes(Number(urlInst))) {
            const picked = Number(urlInst);
            try {
              localStorage.setItem(STORAGE_KEY, String(picked));
            } catch {
              // ignore
            }
            return picked;
          }
          if (prev && ids.includes(prev)) return prev;
          const first = ids[0] ?? null;
          if (first != null) {
            try {
              localStorage.setItem(STORAGE_KEY, String(first));
            } catch {
              // ignore
            }
          }
          return first;
        });
        // Restore deep link saved when session expired
        try {
          const returnTo = sessionStorage.getItem(RETURN_TO_KEY);
          if (returnTo && returnTo.startsWith("/") && !returnTo.startsWith("//")) {
            sessionStorage.removeItem(RETURN_TO_KEY);
            navigate(returnTo, { replace: true });
          }
        } catch {
          // ignore
        }
      } else {
        setInstallations([]);
      }
    } finally {
      setLoading(false);
    }
  }, [navigate]);

  useEffect(() => {
    return onUnauthorized(() => {
      try {
        const current = `${location.pathname}${location.search}`;
        if (current && current !== "/") {
          sessionStorage.setItem(RETURN_TO_KEY, current);
        }
      } catch {
        // ignore
      }
      setSessionExpired(true);
      setMe((prev) => (prev ? { ...prev, authenticated: false, user: null } : prev));
      setInstallations([]);
      queryClient.clear();
    });
  }, [location.pathname, location.search, queryClient]);

  const refreshInstallations = useCallback(async () => {
    await api.refreshInstallations();
    await reload();
  }, [reload]);

  const logout = useCallback(async () => {
    await api.logout();
    queryClient.clear();
    setSessionExpired(false);
    await reload();
  }, [queryClient, reload]);

  const logoutAll = useCallback(async () => {
    await api.logoutAll();
    queryClient.clear();
    setSessionExpired(false);
    await reload();
  }, [queryClient, reload]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const activeInstallation = useMemo(
    () => installations.find((i) => i.id === selectedId) ?? null,
    [installations, selectedId]
  );

  const activeRole: Role = useMemo(() => {
    if (me?.user?.is_operator) return "admin";
    return activeInstallation?.role ?? "admin";
  }, [me?.user?.is_operator, activeInstallation?.role]);

  const can = useCallback(
    (minRole: Role) => ROLE_RANK[activeRole] >= ROLE_RANK[minRole],
    [activeRole]
  );

  const clearSessionExpired = useCallback(() => setSessionExpired(false), []);

  return (
    <AuthContext.Provider
      value={{
        loading,
        me,
        config,
        installations,
        selectedId,
        activeInstallation,
        activeRole,
        can,
        sessionExpired,
        clearSessionExpired,
        setSelectedId,
        reload,
        refreshInstallations,
        logout,
        logoutAll,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
