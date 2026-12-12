import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import {
  api,
  AuthMe,
  InstallationSummary,
  PortalConfig,
} from "../api/client";

interface AuthState {
  loading: boolean;
  me: AuthMe | null;
  config: PortalConfig | null;
  installations: InstallationSummary[];
  selectedId: number | null;
  setSelectedId: (id: number | null) => void;
  reload: () => Promise<void>;
  refreshInstallations: () => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);
const STORAGE_KEY = "pg_swe_harness_installation_id";

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [loading, setLoading] = useState(true);
  const [me, setMe] = useState<AuthMe | null>(null);
  const [config, setConfig] = useState<PortalConfig | null>(null);
  const [installations, setInstallations] = useState<InstallationSummary[]>([]);
  const [selectedId, setSelectedIdState] = useState<number | null>(() => {
    const saved = localStorage.getItem(STORAGE_KEY);
    return saved && /^\d+$/.test(saved) ? Number(saved) : null;
  });

  const setSelectedId = useCallback((id: number | null) => {
    setSelectedIdState(id);
    if (id != null) localStorage.setItem(STORAGE_KEY, String(id));
    else localStorage.removeItem(STORAGE_KEY);
  }, []);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const [meData, cfgData] = await Promise.all([api.me(), api.config()]);
      setMe(meData);
      setConfig(cfgData);
      if (meData.authenticated) {
        const list = await api.listInstallations();
        setInstallations(list.installations);
        const ids = list.installations.map((i) => i.id);
        setSelectedIdState((prev) => {
          const urlInst = new URLSearchParams(window.location.search).get("installation_id");
          if (urlInst && /^\d+$/.test(urlInst) && ids.includes(Number(urlInst))) {
            const picked = Number(urlInst);
            localStorage.setItem(STORAGE_KEY, String(picked));
            return picked;
          }
          if (prev && ids.includes(prev)) return prev;
          const first = ids[0] ?? null;
          if (first != null) localStorage.setItem(STORAGE_KEY, String(first));
          return first;
        });
      } else {
        setInstallations([]);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  const refreshInstallations = useCallback(async () => {
    await api.refreshInstallations();
    await reload();
  }, [reload]);

  const logout = useCallback(async () => {
    await api.logout();
    await reload();
  }, [reload]);

  useEffect(() => {
    void reload();
  }, [reload]);

  return (
    <AuthContext.Provider
      value={{
        loading,
        me,
        config,
        installations,
        selectedId,
        setSelectedId,
        reload,
        refreshInstallations,
        logout,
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
