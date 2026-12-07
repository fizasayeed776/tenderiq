import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DeadlineChip, Empty, ScoreMeter, Spinner, StatusBadge, fmtDate, useToast } from "../components/ui";
import LongText from "../components/LongText";

export default function Dashboard() {
  const { user } = useAuth();
  const toast = useToast();
  const getStartedStorageKey = `tenderiq:get-started-hidden:v2:${user.id}`;
  const [d, setD] = useState(null);
  const [error, setError] = useState("");
  const [getStartedHidden, setGetStartedHidden] = useState(() => {
    try {
      return window.localStorage.getItem(getStartedStorageKey) === "true";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    const load = () => api.get("/dashboard/").then((data) => { setD(data); setError(""); }).catch((e) => setError(e.message));
    load();
    const t = setInterval(load, 8000);
    return () => clearInterval(t);
  }, []);

  if (error && !d) return (
    <section className="card pad load-error">
      <h2>Dashboard unavailable</h2>
      <p className="form-error">{error}</p>
      <button className="btn primary" onClick={() => api.get("/dashboard/").then((data) => { setD(data); setError(""); }).catch((e) => setError(e.message))}>Try again</button>
    </section>
  );
  if (!d) return <div className="center-block"><Spinner size={26} /></div>;

  const stats = [
    { label: "RFPs tracked", value: d.counts.rfps, hint: `${d.counts.submitted} submitted` },
    { label: "Being processed", value: d.counts.in_progress, hint: `${d.counts.ready} ready to review` },
    { label: "Average fit", value: d.requirements.avg_fit ?? "—", hint: `${d.requirements.total} requirements` },
    { label: "Gaps to close", value: d.requirements.gaps, hint: "Fit score below 40" },
  ];
  const steps = [
    {
      key: "library",
      title: "Capability library",
      help: "Add company docs for fit scores.",
      done: d.get_started.library,
      to: "/library",
      action: "Open library",
    },
    {
      key: "rfp",
      title: "Upload an RFP",
      help: "Create your first bid checklist.",
      done: d.get_started.rfp,
      to: "/rfps",
      action: "Upload RFP",
      openUpload: true,
    },
    {
      key: "proposal",
      title: "Draft a proposal",
      help: "Start from your newest RFP.",
      done: d.get_started.proposal,
      to: d.recent[0] ? `/rfps/${d.recent[0].id}` : "/rfps",
      action: d.recent[0] ? "Open newest RFP" : "View RFPs",
    },
  ];
  const completedSteps = steps.filter((step) => step.done).length;
  const allStepsDone = completedSteps === steps.length;

  const showGetStarted = () => {
    setGetStartedHidden(false);
    try {
      window.localStorage.removeItem(getStartedStorageKey);
    } catch {
      // The card can still be shown for this session when storage is unavailable.
    }
  };

  const hideGetStarted = () => {
    setGetStartedHidden(true);
    try {
      window.localStorage.setItem(getStartedStorageKey, "true");
    } catch {
      // The card can still be hidden for this session when storage is unavailable.
    }
    toast("Setup guide hidden. You can show it again from the Dashboard.", "info", {
      label: "Undo",
      onClick: showGetStarted,
    });
  };

  return (
    <>
      {error && <div className="form-error">{error}</div>}
      <div className="page-head">
        <div>
          <LongText as="h1">{`Good to see you, ${user.full_name.split(" ")[0]}`}</LongText>
          <p className="muted">Here is where your bids stand today.</p>
        </div>
        <Link to="/rfps" className="btn primary">Upload an RFP</Link>
      </div>

      <div className="stats">
        {stats.map((s) => (
          <div className="card stat" key={s.label}>
            <div className="stat-value">{s.value}</div>
            <div className="stat-label">{s.label}</div>
            <div className="muted small">{s.hint}</div>
          </div>
        ))}
      </div>

      {getStartedHidden && (
        <button className="setup-guide-restore" type="button" onClick={showGetStarted}>
          Show setup guide
        </button>
      )}

      {!getStartedHidden && (
        <section className="card pad get-started">
          <div className="get-started-head">
            <div>
              <h2>Get started</h2>
              <p className="muted">Set up your workspace and prepare your first bid.</p>
            </div>
          </div>
          <div className="get-started-progress">
            <span>{completedSteps} of {steps.length} steps done</span>
            <div
              className="get-started-progress-track"
              role="progressbar"
              aria-label="Get started progress"
              aria-valuemin={0}
              aria-valuemax={steps.length}
              aria-valuenow={completedSteps}
            >
              <span style={{ width: `${(completedSteps / steps.length) * 100}%` }} />
            </div>
          </div>
          <ol className="get-started-steps">
            {steps.map((step, index) => (
              <li className={`get-started-step ${step.done ? "is-done" : ""}`} key={step.key}>
                <span className="get-started-icon" aria-hidden="true">{step.done ? "✓" : index + 1}</span>
                <div className="get-started-copy">
                  <strong>{step.title}</strong>
                  <span>{step.help}</span>
                </div>
                <span className={`get-started-status ${step.done ? "is-done" : ""}`}>
                  {step.done ? "Done" : "To do"}
                </span>
                {!step.done && (
                  <Link
                    className="btn get-started-action"
                    to={step.to}
                    state={step.openUpload ? { openUpload: true } : undefined}
                  >
                    {step.action}
                  </Link>
                )}
              </li>
            ))}
          </ol>
          {allStepsDone && (
            <div className="get-started-complete">
              <p>You're all set. Your workspace is ready for the next bid.</p>
              <button className="btn" type="button" onClick={hideGetStarted}>Hide this card</button>
            </div>
          )}
        </section>
      )}

      {d.library_docs === 0 && (
        <div className="notice">
          Your capability library is empty, so fit scores cannot be calculated yet. <Link to="/library">Upload company documents</Link> first.
        </div>
      )}

      <div className="two-col">
        <section className="card">
          <div className="card-head"><h3>Upcoming deadlines</h3></div>
          {d.upcoming.length === 0 ? (
            <Empty icon="clock" title="No deadlines yet">Set a deadline on an RFP and reminders will start 7 days before.</Empty>
          ) : (
            <ul className="list">
              {d.upcoming.map((r) => (
                <li key={r.id}>
                  <Link to={`/rfps/${r.id}`} className="list-main">
                    <LongText as="b" compact>{r.title}</LongText>
                    <span className="muted small">{fmtDate(r.deadline)}</span>
                  </Link>
                  <DeadlineChip days={r.days_left} submitted={r.is_submitted} />
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="card">
          <div className="card-head"><h3>Recent RFPs</h3><Link to="/rfps" className="small">View all</Link></div>
          {d.recent.length === 0 ? (
            <Empty icon="file" title="No RFPs yet">Upload your first RFP and the checklist will be ready in a few minutes.</Empty>
          ) : (
            <ul className="list">
              {d.recent.map((r) => (
                <li key={r.id}>
                  <Link to={`/rfps/${r.id}`} className="list-main">
                    <LongText as="b" compact>{r.title}</LongText>
                    <span className="muted small">{r.req_total} requirements</span>
                  </Link>
                  {r.status === "ready" ? <ScoreMeter score={r.avg_fit} basic={r.ai_unavailable} /> : <StatusBadge status={r.status} />}
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </>
  );
}
