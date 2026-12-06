import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { DeadlineChip, Empty, Icon, Modal, ScoreMeter, Spinner, StatusBadge, useToast } from "../components/ui";

function UploadModal({ onClose }) {
  const nav = useNavigate();
  const toast = useToast();
  const input = useRef(null);
  const [file, setFile] = useState(null);
  const [title, setTitle] = useState("");
  const [deadline, setDeadline] = useState("");
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);

  const pick = (f) => { if (f) { setFile(f); if (!title) setTitle(f.name.replace(/\.[^.]+$/, "")); } };
  const submit = async (e) => {
    e.preventDefault();
    if (!file) return toast("Choose a file first.", "error");
    const form = new FormData();
    form.append("file", file);
    if (title) form.append("title", title);
    if (deadline) form.append("deadline", deadline);
    setBusy(true);
    try {
      const rfp = await api.upload("/rfps/", form);
      toast("RFP uploaded. Reading it now.", "success");
      nav(`/rfps/${rfp.id}`);
    } catch (err) {
      toast(err.message, "error");
      setBusy(false);
    }
  };

  return (
    <Modal title="Upload an RFP" onClose={onClose}>
      <form onSubmit={submit}>
        <div
          className={`drop ${drag ? "over" : ""}`}
          onClick={() => input.current.click()}
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); pick(e.dataTransfer.files[0]); }}
        >
          <Icon name="upload" size={26} />
          {file ? <b>{file.name}</b> : <b>Drop a file here or click to browse</b>}
          <span className="muted small">PDF (scanned PDFs are read with OCR), DOCX, TXT or image</span>
          <input ref={input} type="file" hidden accept=".pdf,.docx,.txt,.md,.png,.jpg,.jpeg" onChange={(e) => pick(e.target.files[0])} />
        </div>
        <label className="field">Title
          <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="e.g. Ministry of IT portal tender" />
        </label>
        <label className="field">Submission deadline <span className="muted">(optional, detected automatically if the RFP states it)</span>
          <input className="input" type="date" value={deadline} onChange={(e) => setDeadline(e.target.value)} />
        </label>
        <div className="modal-actions">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button className="btn primary" disabled={busy}>{busy ? <Spinner /> : "Upload and analyse"}</button>
        </div>
      </form>
    </Modal>
  );
}

export default function Rfps() {
  const [rfps, setRfps] = useState(null);
  const [open, setOpen] = useState(false);
  const toast = useToast();

  const load = useCallback(() => api.get("/rfps/").then(setRfps).catch((e) => toast(e.message, "error")), [toast]);
  useEffect(() => { load(); }, [load]);
  const busy = rfps?.some((r) => r.status === "queued" || r.status === "processing");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [busy, load]);

  const remove = async (r) => {
    if (!window.confirm(`Delete “${r.title}” and its checklist?`)) return;
    await api.del(`/rfps/${r.id}/`).catch((e) => toast(e.message, "error"));
    load();
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>RFPs</h1>
          <p className="muted">Every tender your team is working on.</p>
        </div>
        <button className="btn primary" onClick={() => setOpen(true)}><Icon name="upload" />Upload RFP</button>
      </div>

      {!rfps ? (
        <div className="center-block"><Spinner size={26} /></div>
      ) : rfps.length === 0 ? (
        <div className="card"><Empty icon="file" title="No RFPs yet">Upload a tender document and TenderIQ will extract every requirement into a checklist.</Empty></div>
      ) : (
        <div className="rfp-grid">
          {rfps.map((r) => (
            <article className="card rfp-card" key={r.id}>
              <div className="rfp-top">
                <StatusBadge status={r.status} />
                <DeadlineChip days={r.days_left} submitted={r.is_submitted} />
                <button className="icon-btn rfp-delete" onClick={() => remove(r)} aria-label={`Delete ${r.title}`} title="Delete RFP">
                  <Icon name="trash" size={16} />
                </button>
              </div>
              <Link to={`/rfps/${r.id}`} className="rfp-title" title={r.title}>{r.title}</Link>
              <p className="muted small clamp">
                {r.status === "ready" ? r.summary || "No summary available." : r.status === "failed" ? r.error : r.progress || "Waiting in queue"}
              </p>
              <div className="rfp-foot">
                <span className="rfp-foot-label muted small">{r.status === "ready" ? `${r.req_total} requirements · ${r.req_mandatory} mandatory` : r.owner_name}</span>
                {r.status === "ready" && <ScoreMeter score={r.avg_fit} />}
              </div>
            </article>
          ))}
        </div>
      )}
      {open && <UploadModal onClose={() => setOpen(false)} />}
    </>
  );
}
