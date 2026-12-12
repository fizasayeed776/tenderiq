import { useCallback, useEffect, useRef, useState } from "react";
import { api, friendlyDocumentError, validateUploadFile } from "../api";
import { Empty, Icon, Spinner, StatusBadge, fmtTime, useToast } from "../components/ui";
import LongText, { breakableText } from "../components/LongText";

const TYPES = { capability: "Capability / company profile", past_proposal: "Past winning proposal" };

export default function Library() {
  const toast = useToast();
  const input = useRef(null);
  const [docs, setDocs] = useState(null);
  const [file, setFile] = useState(null);
  const [type, setType] = useState("capability");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState(null);
  const [drag, setDrag] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [deleting, setDeleting] = useState(null);
  const [searching, setSearching] = useState(false);
  const [rfpWarning, setRfpWarning] = useState(false);
  const [downloading, setDownloading] = useState(null);

  const load = useCallback(async () => {
    try {
      setDocs(await api.get("/library/"));
      setLoadError("");
    } catch (e) {
      setLoadError(e.message);
    }
  }, []);
  useEffect(() => { load(); }, [load]);
  const working = docs?.some((d) => d.status === "queued" || d.status === "processing");
  useEffect(() => {
    if (!working) return;
    const t = setInterval(load, 2500);
    return () => clearInterval(t);
  }, [working, load]);

  const upload = async (e, confirmRfp = false) => {
    e?.preventDefault();
    const invalid = validateUploadFile(file);
    if (invalid) return toast(invalid, "error");
    const form = new FormData();
    form.append("file", file);
    form.append("doc_type", type);
    if (title) form.append("title", title);
    if (confirmRfp) form.append("confirm_rfp", "true");
    setBusy(true);
    try {
      await api.upload("/library/", form);
      setFile(null);
      setRfpWarning(false);
      setTitle("");
      setType("capability");
      if (input.current) input.current.value = "";
      toast("Uploaded. Indexing the document now.", "success");
      load();
    } catch (err) {
      if (err.looksLikeRfp) setRfpWarning(true);
      else toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  };
  const remove = async (d) => {
    if (!window.confirm(`Remove “${breakableText(d.title)}” from the library?`)) return;
    setDeleting(d.id);
    try {
      await api.del(`/library/${d.id}/`);
      await load();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      setDeleting(null);
    }
  };
  const search = async (e) => {
    e.preventDefault();
    if (!q.trim()) return;
    setSearching(true);
    try { setHits(await api.get(`/library/search/?q=${encodeURIComponent(q)}`)); } catch (err) { toast(err.message, "error"); }
    finally { setSearching(false); }
  };
  const download = async (doc) => {
    setDownloading(doc.id);
    try {
      const blob = await api.blob(`/library/${doc.id}/file/`);
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      const extension = doc.file_name?.split(".").pop();
      link.download = `${doc.title || "document"}${extension ? `.${extension}` : ""}`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setDownloading(null);
    }
  };
  const selectFile = (selected) => {
    if (!selected) return;
    const invalid = validateUploadFile(selected);
    if (invalid) {
      setFile(null);
      toast(invalid, "error");
      if (input.current) input.current.value = "";
      return;
    }
    setFile(selected);
    setRfpWarning(false);
  };
  const openPicker = () => input.current?.click();
  const handleDropZoneKeyDown = (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openPicker();
    }
  };
  const fileSize = (size) => size < 1024 ? size + " B" : size < 1024 * 1024
    ? `${Math.max(1, Math.round(size / 1024))} KB`
    : `${(size / (1024 * 1024)).toFixed(1)} MB`;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Capability library</h1>
          <p className="muted">Company profiles, certifications, case studies and past winning proposals. TenderIQ searches these to score fit and draft proposals.</p>
        </div>
      </div>

      <div className="two-col wide-left">
        <section className="card pad">
          <h3>Add a document</h3>
          <form onSubmit={upload}>
            <div className="field">
              <span className="field-label">File</span>
              <div className="library-file-picker">
                <div
                  className={`drop library-drop ${drag ? "over" : ""} ${file ? "has-file" : ""}`}
                  role="button"
                  tabIndex={0}
                  aria-label={file ? `Selected file ${file.name}. Choose another file` : "Choose a file to upload"}
                  onClick={() => !busy && openPicker()}
                  onKeyDown={(event) => !busy && handleDropZoneKeyDown(event)}
                  onDragOver={(event) => { event.preventDefault(); if (!busy) setDrag(true); }}
                  onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setDrag(false); }}
                  onDrop={(event) => {
                    event.preventDefault();
                    setDrag(false);
                    if (!busy) selectFile(event.dataTransfer.files[0]);
                  }}
                >
                  <input
                    ref={input}
                    className="file-input-hidden"
                    type="file"
                    accept=".pdf,.docx,.txt,.png,.jpg,.jpeg"
                    aria-label="Choose document file"
                    onClick={(event) => event.stopPropagation()}
                    disabled={busy}
                    onChange={(event) => selectFile(event.target.files[0])}
                  />
                  <Icon name="upload" size={26} />
                  {file ? <LongText as="b" compact className="library-file-name">{file.name}</LongText> : <b>Drop a file here or click to browse</b>}
                  <span className="muted small">{file ? fileSize(file.size) : "PDF, DOCX, TXT, PNG, JPG or JPEG · 25 MB maximum"}</span>
                </div>
                {file && (
                  <button
                    type="button"
                    className="icon-btn file-remove"
                    aria-label="Remove selected file"
                    title="Remove file"
                    disabled={busy}
                    onClick={() => {
                      setFile(null);
                      if (input.current) input.current.value = "";
                    }}
                  >
                    <Icon name="x" size={15} />
                  </button>
                )}
              </div>
            </div>
            <label className="field">Type
              <select className="input" value={type} disabled={busy} onChange={(e) => setType(e.target.value)}>
                {Object.entries(TYPES).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>
            </label>
            <label className="field">Title <span className="muted">(optional)</span>
              <input className="input" value={title} disabled={busy} onChange={(e) => setTitle(e.target.value)} placeholder={file?.name.replace(/\.[^.]+$/, "") || "Uses the file name if empty"} />
            </label>
            <button className="btn primary block" disabled={busy || !file}>{busy ? <Spinner /> : <><Icon name="upload" />Upload and index</>}</button>
          </form>
          {rfpWarning && (
            <div className="notice upload-warning" role="alert">
              <p>This looks like a client RFP. RFPs go to the RFPs page, not the Capability library. Upload it there instead</p>
              <div className="upload-warning-actions">
                <button
                  type="button"
                  className="btn"
                  disabled={busy}
                  onClick={() => {
                    setRfpWarning(false);
                    setFile(null);
                    if (input.current) input.current.value = "";
                  }}
                >
                  Cancel
                </button>
                <button type="button" className="btn primary" disabled={busy} onClick={() => upload(null, true)}>
                  {busy ? <Spinner /> : "Upload to library anyway"}
                </button>
              </div>
            </div>
          )}
        </section>

        <section className="card pad">
          <h3>Test the search</h3>
          <p className="muted small">Type a requirement and see which passages TenderIQ would use as evidence.</p>
          <form onSubmit={search} className="search-form">
            <div className="search"><Icon name="search" size={16} /><input placeholder="e.g. ISO 27001 certified data centre" value={q} onChange={(e) => setQ(e.target.value)} /></div>
            <button className="btn" disabled={searching || !q.trim()}>{searching ? <Spinner /> : "Search"}</button>
          </form>
          {hits === null && <p className="muted small">Enter a capability or requirement to search the library.</p>}
          {hits && hits.length === 0 && <p className="muted small">No relevant passages found. Upload more documents or try different words.</p>}
          {hits && hits.length > 0 && (
            <ul className="sources">
              {hits.map((h, i) => (
                <li key={i}><LongText as="b" compact>{h.doc_title}</LongText> <span className="muted">similarity {h.similarity}</span><br /><span className="muted">{h.content.slice(0, 260)}…</span></li>
              ))}
            </ul>
          )}
        </section>
      </div>

      <section className="card">
        <div className="card-head"><h3>Documents</h3></div>
        {loadError && docs && <div className="pad"><p className="form-error">{loadError}</p><button className="btn" onClick={load}>Try again</button></div>}
        {!docs ? (
          loadError ? <div className="pad"><p className="form-error">{loadError}</p><button className="btn" onClick={load}>Try again</button></div> : <div className="center-block"><Spinner size={24} /></div>
        ) : docs.length === 0 ? (
          <Empty icon="book" title="Nothing here yet">Upload your company profile or a past proposal. Fit scores need at least one document.</Empty>
        ) : (
          <ul className="list">
            {docs.map((d) => (
              <li key={d.id} className="library-doc-row">
                <div className="list-main library-doc-main">
                  <LongText as="b" compact>{d.title}</LongText>
                  <LongText compact className="muted small">
                    {`${TYPES[d.doc_type]} · Uploaded by ${d.uploaded_by_name || "Unknown"} · ${d.status === "ready" ? `${d.chunk_count} passages indexed` : d.status === "failed" ? friendlyDocumentError(d.error) : d.progress || "Waiting"} · ${fmtTime(d.created_at)}`}
                  </LongText>
                </div>
                <StatusBadge status={d.status} />
                <button className="icon-btn" onClick={() => download(d)} disabled={downloading === d.id} aria-label="Download document" title="Download document">
                  {downloading === d.id ? <Spinner size={16} /> : <Icon name="download" size={16} />}
                </button>
                <button className="icon-btn" onClick={() => remove(d)} disabled={deleting === d.id} aria-label="Delete document">{deleting === d.id ? <Spinner size={16} /> : <Icon name="trash" size={16} />}</button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
