import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DeadlineChip, Empty, ScoreMeter, Spinner, StatusBadge, fmtDate } from "../components/ui";
import LongText from "../components/LongText";

export default function Dashboard() {
  const { user } = useAuth();
  const [d, setD] = useState(null);
  const [error, setError] = useState("");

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

      {!(d.get_started.library && d.get_started.rfp && d.get_started.proposal) && (
        <section className="card pad get-started">
          <h2>Get started</h2>
          <p className="muted">Set up your workspace and prepare your first bid.</p>
          <ol>
            <li className={d.get_started.library ? "complete" : ""}>
              <span>{d.get_started.library ? "✓" : "1"}</span>
              <Link to="/library">Add company documents to the Capability library</Link>
            </li>
            <li className={d.get_started.rfp ? "complete" : ""}>
              <span>{d.get_started.rfp ? "✓" : "2"}</span>
              <Link to="/rfps">Upload an RFP</Link>
            </li>
            <li className={d.get_started.proposal ? "complete" : ""}>
              <span>{d.get_started.proposal ? "✓" : "3"}</span>
              <Link to={d.get_started.ready_rfp_id ? `/rfps/${d.get_started.ready_rfp_id}` : "/rfps"}>
                Review the checklist and draft a proposal
              </Link>
            </li>
          </ol>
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
