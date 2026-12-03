import { AdminPage } from "./admin/AdminPage";
import { AuthPage } from "./auth/AuthPage";
import { useAuth } from "./auth/useAuth";
import { SalesmanPage } from "./salesman/SalesmanPage";

/** Shows the screen that fits who is logged in: the login page, the admin's page or the salesman's page. */
export default function App() {
  const { state, login, register, logout, retry } = useAuth();

  switch (state.status) {
    case "loading":
      return (
        <main className="page page-narrow">
          <p className="empty">Loading…</p>
        </main>
      );
    case "unreachable":
      return (
        <main className="page page-narrow">
          <p className="error" role="alert">
            {state.message}
          </p>
          <button type="button" className="primary-button" onClick={() => void retry()}>
            Try again
          </button>
        </main>
      );
    case "signed-out":
      return <AuthPage onLogin={login} onRegister={register} />;
    case "signed-in":
      return state.user.role === "admin" ? (
        <AdminPage user={state.user} onLogout={() => void logout()} />
      ) : (
        <SalesmanPage user={state.user} onLogout={() => void logout()} />
      );
  }
}
