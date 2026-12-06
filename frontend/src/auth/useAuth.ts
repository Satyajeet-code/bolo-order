import { useCallback, useEffect, useState } from "react";

import { api, ApiError, type User } from "../api/ApiClient";
import { forgetUser, rememberedUser, rememberUser } from "../offline/offlineData";

export type AuthState =
  | { status: "loading" }
  | { status: "signed-out" }
  // `offline` is true when the server could not be asked and the salesman remembered on this phone is shown instead.
  | { status: "signed-in"; user: User; offline?: boolean }
  | { status: "unreachable"; message: string };

/** The salesman remembered on this phone, when the server cannot be reached because the phone has no network. */
async function offlineUser(error: unknown): Promise<User | null> {
  if (!(error instanceof ApiError) || error.status !== 0) {
    return null;
  }
  try {
    return await rememberedUser();
  } catch {
    return null; // no IndexedDB: the "cannot reach the server" screen is the honest answer
  }
}

/**
 * Who is logged in. Asks the server once when the page opens, then follows login, register and logout. With no network
 * a salesman who logged in before still gets his screen (order notes, the last call); the server is asked again as
 * soon as the phone is back online, and decides whether he is still logged in.
 */
export function useAuth() {
  const [state, setState] = useState<AuthState>({ status: "loading" });

  const refresh = useCallback(async () => {
    try {
      const user = await api.me();
      if (user) {
        void rememberUser(user).catch(() => undefined);
        setState({ status: "signed-in", user });
      } else {
        setState({ status: "signed-out" });
      }
    } catch (error) {
      const remembered = await offlineUser(error);
      setState(
        remembered
          ? { status: "signed-in", user: remembered, offline: true }
          : { status: "unreachable", message: error instanceof Error ? error.message : "Cannot reach the server." },
      );
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const offline = state.status === "signed-in" && state.offline === true;
  useEffect(() => {
    if (!offline) {
      return;
    }
    window.addEventListener("online", refresh);
    return () => window.removeEventListener("online", refresh);
  }, [offline, refresh]);

  const login = useCallback(async (email: string, password: string) => {
    const user = await api.login(email, password);
    void rememberUser(user).catch(() => undefined);
    setState({ status: "signed-in", user });
  }, []);

  const register = useCallback(async (distributionName: string, email: string, password: string) => {
    const user = await api.register(distributionName, email, password);
    void rememberUser(user).catch(() => undefined);
    setState({ status: "signed-in", user });
  }, []);

  const logout = useCallback(async () => {
    const userId = state.status === "signed-in" ? state.user.id : null;
    await api.logout().catch(() => undefined); // even if the server cannot be reached, this browser forgets the user
    await forgetUser(userId).catch(() => undefined);
    setState({ status: "signed-out" });
  }, [state]);

  return { state, login, register, logout, retry: refresh };
}
