import { useState } from "react";
import { Navigate } from "react-router-dom";
import { useAuth } from "../auth";
import { ScoreMeter, Spinner } from "../components/ui";

export default function Login() {
  const { user, login, register } = useAuth();
  const [mode, setMode] = useState("login");
  const [form, setForm] = useState({ full_name: "", username: "", password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  if (user) return <Navigate to="/" replace />;
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });

  const submit = async (e) => {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      if (mode === "login") await login(form.username, form.password);
      else await register(form.full_name, form.username, form.password);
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
          <label className="field">Username
            <input className="input" value={form.username} onChange={set("username")} autoComplete="username" required />
          </label>
          <label className="field">Password
            <input className="input" type="password" value={form.password} onChange={set("password")} autoComplete={mode === "login" ? "current-password" : "new-password"} required />
          </label>
          {error && <div className="form-error">{error}</div>}
          <button className="btn primary block" disabled={busy}>
            {busy ? <Spinner /> : mode === "login" ? "Sign in" : "Create account"}
          </button>
          <button type="button" className="link-btn" onClick={() => { setMode(mode === "login" ? "register" : "login"); setError(""); }}>
            {mode === "login" ? "New here? Create an account" : "Already have an account? Sign in"}
          </button>
        </form>
      </section>
    </div>
  );
}
