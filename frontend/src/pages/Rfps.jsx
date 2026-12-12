import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api, friendlyDocumentError, validateUploadFile } from "../api";
import { DeadlineChip, Empty, Icon, Modal, ScoreMeter, Spinner, StatusBadge, useToast } from "../components/ui";
import LongText, { breakableText } from "../components/LongText";

function UploadModal({ onClose }) {
  const nav = useNavigate();
  const toast = useToast();
  const input = useRef(null);
  const [file, setFile] = useState(null);
  const [title, setTitle] = useState("");
  const [deadline, setDeadline] = useState("");
  const [drag, setDrag] = useState(false);
  const [busy, setBusy] = useState(false);

  const pick = (f) => {
    if (!f) return;
    const invalid = validateUploadFile(f);
    if (invalid) {
      setFile(null);
      if (input.current) input.current.value = "";
      toast(invalid, "error");
      return;
    }
    setFile(f);
  };
  const submit = async (e) => {
    e.preventDefault();
    if (!file) return toast("Choose a file first.", "error");
    const form = new FormData();
    form.append("file", file);
    if (title) form.append("title", title);
    if (deadline && new Date(deadline + "T23:59:59") < new Date() && !window.confirm("This deadline has already passed. Use it anyway?")) return;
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
    <Modal title="Upload an RFP" onClose={() => !busy && onClose()}>
      <form onSubmit={submit}>
        <div
          className={`drop ${drag ? "over" : ""}`}
          onClick={() => !busy && input.current.click()}
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); if (!busy) pick(e.dataTransfer.files[0]); }}
        >
          <Icon name="upload" size={26} />
          {file ? <LongText as="b" compact>{file.name}</LongText> : <b>Drop a file here or click to browse</b>}
          <span className="muted small">PDF (including scanned PDFs), DOCX, TXT, PNG, JPG or JPEG · 25 MB maximum</span>
          <input ref={input} type="file" hidden disabled={busy} accept=".pdf,.docx,.txt,.png,.jpg,.jpeg" onChange={(e) => pick(e.target.files[0])} />
        </div>
        <label className="field">Title
          <input className="input" value={title} disabled={busy} onChange={(e) => setTitle(e.target.value)} placeholder={file?.name.replace(/\.[^.]+$/, "") || "Uses the file name if empty"} />
        </label>
        <label className="field">Submission deadline <span className="muted">(optional, detected automatically if the RFP states it)</span>
          <input className="input" type="date" value={deadline} disabled={busy} onChange={(e) => setDeadline(e.target.value)} />
        </label>
        <div className="modal-actions">
          <button type="button" className="btn" onClick={onClose} disabled={busy}>Cancel</button>
          <button className="btn primary" disabled={busy || !file}>{busy ? <Spinner /> : "Upload and analyse"}</button>
        </div>
      </form>
    </Modal>
  );
}

export default function Rfps() {
  const location = useLocation();
  const navigate = useNavigate();
  const [rfps, setRfps] = useState(null);
  const [open, setOpen] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [deleting, setDeleting] = useState(null);
  const toast = useToast();

  const load = useCallback(async () => {
    try {
      setRfps(await api.get("/rfps/"));
      setLoadError("");
    } catch (e) {
      setLoadError(e.message);
    }
  }, []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!location.state?.openUpload) return;
    setOpen(true);
    navigate(`${location.pathname}${location.search}${location.hash}`, { replace: true, state: null });
  }, [location, navigate]);
  const busy = rfps?.some((r) => r.status === "queued" || r.status === "processing");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(load, 3000);
    return () => clearInterval(t);
  }, [busy, load]);

  const remove = async (r) => {
    if (!window.confirm(`Delete “${breakableText(r.title)}” and its checklist?`)) return;
    setDeleting(r.id);
    try {
      await api.del(`/rfps/${r.id}/`);
      await load();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      setDeleting(null);
    }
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

      {loadError && <div className="form-error">{loadError} <button className="inline-retry" onClick={load}>Try again</button></div>}
      {!rfps ? (
        loadError ? <div className="card"><Empty icon="file" title="RFPs could not be loaded">Try again in a moment.</Empty></div> : <div className="center-block"><Spinner size={26} /></div>
      ) : rfps.length === 0 ? (
        <div className="card"><Empty icon="file" title="No RFPs yet">Upload a tender document and TenderIQ will extract every requirement into a checklist.</Empty></div>
      ) : (
        <div className="rfp-grid">
          {rfps.map((r) => (
            <article className="card rfp-card" key={r.id}>
              <div className="rfp-top">
                <StatusBadge status={r.status} />
                <DeadlineChip days={r.days_left} submitted={r.is_submitted} />
                <button className="icon-btn rfp-delete" onClick={() => remove(r)} disabled={deleting === r.id} aria-label={`Delete ${r.title}`} title="Delete RFP">
                  {deleting === r.id ? <Spinner size={16} /> : <Icon name="trash" size={16} />}
                </button>
              </div>
              <LongText as={Link} to={`/rfps/${r.id}`} compact className="rfp-title">{r.title}</LongText>
              <p className="muted small clamp">
                {r.status === "ready" ? r.summary || "No summary available." : r.status === "failed" ? friendlyDocumentError(r.error) : r.progress || "Waiting in queue"}
              </p>
              <div className="rfp-foot">
                <LongText compact className="rfp-foot-label muted small">{r.status === "ready" ? `${r.req_total} requirements · ${r.req_mandatory} mandatory` : r.owner_name}</LongText>
                {r.status === "ready" && <ScoreMeter score={r.avg_fit} basic={r.ai_unavailable} />}
              </div>
            </article>
          ))}
        </div>
      )}
      {open && <UploadModal onClose={() => setOpen(false)} />}
    </>
  );
}
