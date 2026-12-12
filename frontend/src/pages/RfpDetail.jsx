import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, friendlyDocumentError } from "../api";
import { DeadlineChip, Empty, Icon, ScoreMeter, Spinner, StatusBadge, fmtDate, useToast } from "../components/ui";
import { requestNotificationRefresh } from "../notifications";
import LongText from "../components/LongText";

const COMPLIANCE = [
  ["pending", "Pending"],
  ["compliant", "Compliant"],
  ["partial", "Partial"],
  ["non_compliant", "Non-compliant"],
];

function highlightEvidence(content, quote) {
  if (!quote) return content;
  const start = content.indexOf(quote);
  if (start < 0) return content;
  const end = start + quote.length;
  return (
    <>
      {content.slice(0, start)}
      <mark>{content.slice(start, end)}</mark>
      {content.slice(end)}
    </>
  );
}

export default function RfpDetail() {
  const { id } = useParams();
  const nav = useNavigate();
  const toast = useToast();
  const [rfp, setRfp] = useState(null);
  const [reqs, setReqs] = useState([]);
  const [tab, setTab] = useState("checklist");
  const [filter, setFilter] = useState("all");
  const [category, setCategory] = useState("all");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(null);
  const [nonce, setNonce] = useState(0);
  const [busy, setBusy] = useState(false);
  const [savingRfp, setSavingRfp] = useState(false);
  const [keptDeadline, setKeptDeadline] = useState(null);
  const [savingReq, setSavingReq] = useState(null);
  const [downloadingFile, setDownloadingFile] = useState(false);
  const [loadError, setLoadError] = useState("");

  const load = useCallback(async () => {
    const r = await api.get(`/rfps/${id}/`);
    setRfp(r);
    if (r.status === "ready") setReqs(await api.get(`/rfps/${id}/requirements/`));
    setLoadError("");
    return r;
  }, [id]);

  useEffect(() => {
    let stop = false, timer;
    const tick = async () => {
      try {
        const r = await load();
        if (!stop && (r.status === "queued" || r.status === "processing")) timer = setTimeout(tick, 2500);
      } catch (e) {
        if (!stop) setLoadError(e.message);
      }
    };
    tick();
    return () => { stop = true; clearTimeout(timer); };
  }, [load, nonce]);

  useEffect(() => {
    const refreshOnReturn = () => {
      if (document.visibilityState === "visible") setNonce((value) => value + 1);
    };
    document.addEventListener("visibilitychange", refreshOnReturn);
    return () => document.removeEventListener("visibilitychange", refreshOnReturn);
  }, []);

  const categories = useMemo(() => [...new Set(reqs.map((r) => r.category))], [reqs]);
  const shown = useMemo(
    () =>
      reqs.filter((r) => {
        if (filter === "mandatory" && !r.mandatory) return false;
        if (filter === "gaps" && !(r.fit_score !== null && r.fit_score < 40)) return false;
        if (filter === "open" && r.compliance_status !== "pending") return false;
        if (category !== "all" && r.category !== category) return false;
        return !q || r.text.toLowerCase().includes(q.toLowerCase());
      }),
    [reqs, filter, category, q]
  );

  if (!rfp) return loadError ? (
    <section className="card pad load-error">
      <h2>RFP unavailable</h2>
      <p className="form-error">{loadError}</p>
      <button className="btn primary" onClick={() => setNonce((n) => n + 1)}><Icon name="refresh" />Try again</button>
    </section>
  ) : <div className="center-block"><Spinner size={26} /></div>;

  const deadlineConflict = rfp.deadline && rfp.detected_deadline && rfp.deadline !== rfp.detected_deadline;
  const deadlinePair = [id, rfp.deadline, rfp.detected_deadline].join(":");

  const patchRfp = async (body) => {
    setSavingRfp(true);
    try {
      await api.patch(`/rfps/${id}/`, body);
      requestNotificationRefresh();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      setSavingRfp(false);
      load().catch((e) => setLoadError(e.message));
    }
  };
  const patchReq = async (r, body) => {
    setReqs((list) => list.map((x) => (x.id === r.id ? { ...x, ...body } : x)));
    setSavingReq(r.id);
    try {
      await api.patch(`/requirements/${r.id}/`, body);
    } catch (e) {
      toast(e.message, "error");
      try { setReqs(await api.get(`/rfps/${id}/requirements/`)); } catch (reloadError) { toast(reloadError.message, "error"); }
    } finally {
      setSavingReq(null);
    }
  };
  const action = async (name, message) => {
    setBusy(true);
    try { await api.post(`/rfps/${id}/${name}/`); toast(message, "success"); setNonce((n) => n + 1); }
    catch (e) { toast(e.message, "error"); }
    finally { setBusy(false); }
  };
  const draft = async () => {
    if (rfp.proposal_id && !window.confirm("This replaces the existing draft, including any edits. Continue?")) return;
    setBusy(true);
    try { const res = await api.post(`/rfps/${id}/draft/`); nav(`/proposals/${res.proposal_id}`); }
    catch (e) { toast(e.message, "error"); }
    finally { setBusy(false); }
  };
  const reanalyse = () => {
    if (!window.confirm("Re-analyse this RFP? This replaces the checklist and clears all compliance statuses and notes.")) return;
    action("reprocess", "Re-analysing the RFP.");
  };
  const downloadFile = async () => {
    setDownloadingFile(true);
    try {
      const blob = await api.blob(`/rfps/${id}/file/`);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      const extension = rfp.file_name?.split(".").pop();
      link.download = `${rfp.title || "rfp"}${extension ? `.${extension}` : ""}`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setDownloadingFile(false);
    }
  };
  const exportCsv = () => {
    const esc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const rows = [["#", "Requirement", "Category", "Mandatory", "Fit score", "Compliance", "Reason", "Notes"],
      ...reqs.map((r, i) => [i + 1, r.text, r.category, r.mandatory ? "Yes" : "No", r.fit_score ?? "", r.compliance_status, r.fit_reason, r.notes])];
    const blob = new Blob([rows.map((r) => r.map(esc).join(",")).join("\n")], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${rfp.title}-checklist.csv`;
    a.click();
  };

  const processing = rfp.status === "queued" || rfp.status === "processing";
  const actionableReqs = reqs.filter((r) => r.category !== "Information");
  const libraryEmpty = rfp.scoring_state === "library_empty" || actionableReqs.some((r) => r.fit_state === "library_empty");
  const scoringFailed = rfp.scoring_state === "failed" || actionableReqs.some((r) => r.fit_state === "scoring_failed");
  const gaps = actionableReqs.filter((r) => r.fit_score !== null && r.fit_score < 40).length;
  const done = actionableReqs.filter((r) => r.compliance_status === "compliant").length;

  return (
    <>
      <Link to="/rfps" className="back">← All RFPs</Link>
      <div className="page-head rfp-detail-head">
        <LongText as="h1" className="rfp-detail-title">{rfp.title}</LongText>
        <div className="rfp-detail-controls">
          <div className="meta-row">
            <StatusBadge status={rfp.status} />
            <DeadlineChip days={rfp.days_left} submitted={rfp.is_submitted} />
            {rfp.issuer && <LongText compact className="muted">{rfp.issuer}</LongText>}
            {rfp.page_count > 0 && <LongText compact className="muted">{rfp.page_count + (rfp.page_count === 1 ? " page" : " pages") + (rfp.ocr_pages ? " · " + rfp.ocr_pages + " read with OCR" : "")}</LongText>}
          </div>
          <div className="actions">
            <label className="inline-field">Deadline
              <input className="input" type="date" value={rfp.deadline || ""} disabled={savingRfp} onChange={(e) => {
                const deadline = e.target.value || null;
                if (deadline && new Date(deadline + "T23:59:59") < new Date() && !window.confirm("This deadline has already passed. Use it anyway?")) return;
                patchRfp({ deadline });
              }} />
            </label>
            <label className="check">
              <input type="checkbox" checked={rfp.is_submitted} disabled={savingRfp} onChange={(e) => patchRfp({ is_submitted: e.target.checked })} />
              Submitted
            </label>
          </div>
              {deadlineConflict && keptDeadline !== deadlinePair && (
                <div className="notice small">
                  <p>The RFP says the closing date is {fmtDate(rfp.detected_deadline)}.</p>
                  <button className="btn" disabled={savingRfp} onClick={() => patchRfp({ deadline: rfp.detected_deadline })}>Use RFP date</button>
                  <button className="btn" onClick={() => setKeptDeadline(deadlinePair)}>Keep mine</button>
                </div>
              )}
        </div>
      </div>

      {loadError && <div className="form-error">{loadError} <button className="inline-retry" onClick={() => setNonce((n) => n + 1)}>Try again</button></div>}
      {rfp.ai_unavailable && <div className="notice">AI was unavailable, basic matching was used. Use Re-score later.</div>}
      {rfp.status === "ready" && scoringFailed && (
        <div className="form-error" role="alert">
          {rfp.error || "Some requirements remain unscored despite Ready library passages. Existing fit scores were kept."}
          <button className="inline-retry" onClick={() => action("rescore", "Re-scoring against the library.")} disabled={busy}>
            {busy ? "Retrying…" : "Try again"}
          </button>
        </div>
      )}
      {rfp.status === "ready" && libraryEmpty && (
        <div className="notice" role="status">
          Capability library is empty. Scores are not available until you add evidence.
          {" "}<Link to="/library">Upload company documents</Link>
        </div>
      )}

      {processing && (
        <div className="card progress-card">
          <Spinner size={22} />
          <div>
            <b>{rfp.progress || "Working on it"}</b>
            <p className="muted small">Reading the document, extracting requirements and scoring fit. Scanned pages take longer.</p>
          </div>
        </div>
      )}

      {rfp.status === "failed" && (
        <div className="card fail-card">
          <div>
            <b>This RFP could not be processed</b>
            <p className="small">{friendlyDocumentError(rfp.error)}</p>
          </div>
          <button className="btn" onClick={() => action("reprocess", "Processing again.")} disabled={busy}><Icon name="refresh" />Try again</button>
        </div>
      )}

      {rfp.status === "ready" && (
        <>
          <div className="toolbar">
            <div className="tabs">
              <button className={tab === "checklist" ? "on" : ""} onClick={() => setTab("checklist")}>Compliance checklist <span className="count">{reqs.length}</span></button>
              <button className={tab === "summary" ? "on" : ""} onClick={() => setTab("summary")}>Summary</button>
            </div>
            <div className="actions rfp-toolbar-actions">
              <button aria-label="Original file" title="Original file" className="btn" onClick={downloadFile} disabled={downloadingFile}>{downloadingFile ? <Spinner /> : <Icon name="download" />}<span className="rfp-action-label">Original file</span></button>
              <button aria-label="Re-score" title="Re-score" className="btn" onClick={() => action("rescore", "Re-scoring against the library.")} disabled={busy}>{busy ? <Spinner /> : <Icon name="refresh" />}<span className="rfp-action-label">Re-score</span></button>
              <button aria-label="Re-analyse" title="Re-analyse" className="btn small" onClick={reanalyse} disabled={busy || processing}>{busy ? <Spinner size={15} /> : <Icon name="refresh" />}<span className="rfp-action-label">Re-analyse</span></button>
              <button aria-label="Export CSV" title="Export CSV" className="btn" onClick={exportCsv}><Icon name="download" /><span className="rfp-action-label">CSV</span></button>
              {rfp.proposal_id && <Link aria-label="Open proposal room" title="Open proposal room" className="btn" to={`/proposals/${rfp.proposal_id}`}><Icon name="users" /><span className="rfp-action-label">Open proposal room</span></Link>}
              <button className="btn primary" onClick={draft} disabled={busy || reqs.length === 0}><Icon name="zap" />{rfp.proposal_id ? "Regenerate draft" : "Draft proposal"}</button>
            </div>
          </div>

          {tab === "summary" ? (
            <div className="card pad">
              <h3>What this tender is about</h3>
              <p className="prose">{rfp.summary || "No summary was generated."}</p>
              <h3>Extracted text (first part)</h3>
              <pre className="text-preview">{rfp.text_preview}</pre>
            </div>
          ) : reqs.length === 0 ? (
            <div className="card"><Empty icon="file" title="No requirements found">Review the extracted text. The RFP may not contain clear obligations.</Empty></div>
          ) : (
            <>
              <div className="summary-strip">
                <div><b>{actionableReqs.length}</b><span>requirements</span></div>
                <div><b>{actionableReqs.filter((r) => r.mandatory).length}</b><span>mandatory</span></div>
                <div><b>{rfp.avg_fit ?? "—"}</b>{rfp.ai_unavailable && <small className="basic-score">basic</small>}<span>average fit</span></div>
                <div><b>{gaps}</b><span>gaps</span></div>
                <div><b>{done}/{actionableReqs.length}</b><span>marked compliant</span></div>
              </div>
              <div className="filters">
                <div className="search"><Icon name="search" size={16} /><input placeholder="Search requirements" value={q} onChange={(e) => setQ(e.target.value)} /></div>
                <select className="input" value={filter} onChange={(e) => setFilter(e.target.value)}>
                  <option value="all">All requirements</option>
                  <option value="mandatory">Mandatory only</option>
                  <option value="gaps">Gaps (fit below 40)</option>
                  <option value="open">Not yet reviewed</option>
                </select>
                <select className="input" value={category} onChange={(e) => setCategory(e.target.value)}>
                  <option value="all">All categories</option>
                  {categories.map((c) => <option key={c} value={c}>{c}</option>)}
                </select>
              </div>
              <div className="card table-wrap">
                <table className="tbl">
                  <thead><tr><th>#</th><th>Requirement</th><th>Fit</th><th>Compliance</th></tr></thead>
                  <tbody>
                    {shown.map((r) => {
                      const index = reqs.indexOf(r) + 1;
                      return (
                        <Fragment key={r.id}>
                          <tr className={open === r.id ? "open" : ""}>
                            <td className="num">{index}</td>
                            <td>
                              <button className="req-text" onClick={() => setOpen(open === r.id ? null : r.id)}>{r.text}</button>
                              <div className="tags">
                                <span className={`tag ${r.category === "Information" ? "information" : ""}`}>{r.category}</span>
                                {r.mandatory && <span className="tag must">Mandatory</span>}
                              </div>
                            </td>
                            <td className="nowrap"><ScoreMeter score={r.fit_score} information={["Information", "Submission rules"].includes(r.category)} basic={r.fit_is_basic} /></td>
                            <td>
                              {r.category === "Information" ? <span className="muted">N/A</span> : (
                                <select className={`input compact st-${r.compliance_status}`} value={r.compliance_status} disabled={savingReq === r.id} onChange={(e) => patchReq(r, { compliance_status: e.target.value })}>
                                  {COMPLIANCE.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                                </select>
                              )}
                            </td>
                          </tr>
                          {open === r.id && (
                            <tr className="detail-row">
                              <td />
                              <td colSpan={3}>
                                <p className="small">
                                  <b>Why this score:</b> {r.fit_reason || "Not scored yet."}
                                  {r.fit_is_unverified && <span className="tag unverified">unverified</span>}
                                </p>
                                {r.fit_evidence_quote && (
                                  <p className="small evidence-quote">
                                    <b>Verified quote:</b> “{r.fit_evidence_quote}”
                                  </p>
                                )}
                                {r.matched_sources.length > 0 && (
                                  <ul className="sources">
                                    {r.matched_sources.map((s, i) => (
                                      <li key={i}>
                                        <details>
                                          <summary><b>{s.doc}</b> <span className="muted">similarity {s.similarity}</span></summary>
                                          <p className="evidence-passage">{highlightEvidence(s.content || s.snippet || "", r.fit_evidence_quote)}</p>
                                        </details>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                                <label className="field small">Your notes
                                  <textarea className="input" rows={2} defaultValue={r.notes} disabled={savingReq === r.id} placeholder="Add a note for your team" onBlur={(e) => e.target.value !== r.notes && patchReq(r, { notes: e.target.value })} />
                                </label>
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      );
                    })}
                  </tbody>
                </table>
                {shown.length === 0 && <div className="pad muted">No requirements match these filters.</div>}
              </div>
              <p className="muted small">Deadline: {fmtDate(rfp.deadline)}. Reminders go out 7, 3 and 1 day before, and on the day.</p>
            </>
          )}
        </>
      )}
    </>
  );
}
