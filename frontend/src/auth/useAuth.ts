import { useCallback, useEffect, useState } from "react";

import { api, type User } from "../api/ApiClient";

export type AuthState =
  | { status: "loading" }
  | { status: "signed-out" }
  | { status: "signed-in"; user: User }
  | { status: "unreachable"; message: string };

/** Who is logged in. Asks the server once when the page opens, then follows login, register and logout. */
export function useAuth() {
  const [state, setState] = useState<AuthState>({ status: "loading" });

  const refresh = useCallback(async () => {
    try {
      const user = await api.me();
      setState(user ? { status: "signed-in", user } : { status: "signed-out" });
    } catch (error) {
      setState({ status: "unreachable", message: error instanceof Error ? error.message : "Cannot reach the server." });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const login = useCallback(async (email: string, password: string) => {
    setState({ status: "signed-in", user: await api.login(email, password) });
  }, []);

  const register = useCallback(async (distributionName: string, email: string, password: string) => {
    setState({ status: "signed-in", user: await api.register(distributionName, email, password) });
  }, []);

  const logout = useCallback(async () => {
    await api.logout().catch(() => undefined); // even if the server cannot be reached, this browser forgets the user
    setState({ status: "signed-out" });
  }, []);

  return { state, login, register, logout, retry: refresh };
}
