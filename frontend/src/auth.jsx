import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, tokens } from "./api";

const Ctx = createContext(null);
export const useAuth = () => useContext(Ctx);

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(!!tokens.access);
  const [authError, setAuthError] = useState("");

  const updateUser = useCallback((updates) => {
    setUser((current) => current ? { ...current, ...updates } : current);
  }, []);

  useEffect(() => {
    if (!tokens.access) return;
    api.get("/auth/me/")
      .then(setUser)
      .catch((error) => { setAuthError(error.message); tokens.clear(); })
      .finally(() => setLoading(false));
  }, []);

  const login = async (username, password) => {
    const t = await api.post("/auth/login/", { username, password });
    tokens.set(t.access, t.refresh);
    setUser(await api.get("/auth/me/"));
  };
  const register = async (details) => {
    const t = await api.post("/auth/register/", details);
    tokens.set(t.access, t.refresh);
    setUser(await api.get("/auth/me/"));
  };
  const logout = () => {
    tokens.clear();
    setUser(null);
  };

  return <Ctx.Provider value={{ user, loading, authError, login, register, logout, updateUser }}>{children}</Ctx.Provider>;
}
