import { useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { ScoreMeter, Spinner } from "../components/ui";

export default function Login() {
  const { user, login, register, authError } = useAuth();
  const [mode, setMode] = useState("login");
  const [allowRegistration, setAllowRegistration] = useState(false);
  const [configLoaded, setConfigLoaded] = useState(false);
  const [configError, setConfigError] = useState("");
  const [form, setForm] = useState({
    full_name: "", username: "", password: "", company_name: "", invite_code: "",
  });
  const [joinWorkspace, setJoinWorkspace] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.get("/auth/config/")
      .then((config) => setAllowRegistration(config.allow_registration))
      .catch(() => {
        setAllowRegistration(false);
        setConfigError("Account settings could not be checked. Sign in, or ask your administrator for help.");
      })
      .finally(() => setConfigLoaded(true));
  }, []);

  if (user) return <Navigate to="/" replace />;
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });

  const submit = async (e) => {
    e.preventDefault();
    if (mode === "register" && !allowRegistration) {
      setMode("login");
      return;
    }
    setError("");
    setBusy(true);
    try {
      if (mode === "login") await login(form.username, form.password);
      else await register({
        full_name: form.full_name,
        username: form.username,
        password: form.password,
        company_name: joinWorkspace ? "" : form.company_name,
        invite_code: joinWorkspace ? form.invite_code : "",
      });
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <section className="login-art">
        <div className="brand"><span className="brand-mark">T</span><span>TenderIQ</span></div>
        <h1>Read every tender in minutes, not days.</h1>
        <p>Upload an RFP, get the full compliance checklist, see how well your company fits each requirement, and draft the proposal together.</p>
        <div className="sample">
          <div className="sample-row"><span>ISO 27001 certified hosting</span><ScoreMeter score={92} /></div>
          <div className="sample-row"><span>5 years of public-sector delivery</span><ScoreMeter score={74} /></div>
          <div className="sample-row"><span>24/7 on-site support in Karachi</span><ScoreMeter score={31} /></div>
        </div>
      </section>
      <section className="login-form">
        <form onSubmit={submit}>
          <h2>{mode === "login" ? "Sign in" : "Create your account"}</h2>
          <p className="muted">{mode === "login" ? "Welcome back. Continue where your team left off." : "Join your team's bid workspace."}</p>
          {mode === "register" && (
            <label className="field">Full name
              <input className="input" value={form.full_name} onChange={set("full_name")} placeholder="Fiza Saeed" required />
            </label>
          )}
          {mode === "register" && !joinWorkspace && (
            <label className="field">Company or team name <span className="muted">(optional)</span>
              <input className="input" value={form.company_name} onChange={set("company_name")} maxLength={255} placeholder="Defaults to your name's workspace" />
            </label>
          )}
          {mode === "register" && (
            <>
              <label className="check workspace-invite-toggle">
                <input type="checkbox" checked={joinWorkspace} onChange={(event) => setJoinWorkspace(event.target.checked)} />
                I have an invite code
              </label>
              {joinWorkspace && (
                <label className="field">Invite code
                  <input className="input" value={form.invite_code} onChange={set("invite_code")} required />
                </label>
              )}
            </>
          )}
          <label className="field">Username
            <input className="input" value={form.username} onChange={set("username")} autoComplete="username" required />
          </label>
          <label className="field">Password
            <input className="input" type="password" value={form.password} onChange={set("password")} autoComplete={mode === "login" ? "current-password" : "new-password"} required />
          </label>
          {(error || authError || configError) && <div className="form-error">{error || authError || configError}</div>}
          <button className="btn primary block" disabled={busy}>
            {busy ? <Spinner /> : mode === "login" ? "Sign in" : "Create account"}
          </button>
          {mode === "register" ? (
            <button type="button" className="link-btn" onClick={() => { setMode("login"); setError(""); }}>
              Already have an account? Sign in
            </button>
          ) : allowRegistration ? (
            <button type="button" className="link-btn" disabled={!configLoaded} onClick={() => { setMode("register"); setError(""); }}>
              New here? Create an account
            </button>
          ) : (
            <p className="muted small admin-account-note">Ask your administrator for an account</p>
          )}
        </form>
      </section>
    </div>
  );
}
