import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { Empty, Icon, Spinner, StatusBadge, fmtTime, useToast } from "../components/ui";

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

  const load = useCallback(() => api.get("/library/").then(setDocs).catch((e) => toast(e.message, "error")), [toast]);
  useEffect(() => { load(); }, [load]);
  const working = docs?.some((d) => d.status === "queued" || d.status === "processing");
  useEffect(() => {
    if (!working) return;
    const t = setInterval(load, 2500);
    return () => clearInterval(t);
  }, [working, load]);

  const upload = async (e) => {
    e.preventDefault();
    if (!file) return toast("Choose a file first.", "error");
    const form = new FormData();
    form.append("file", file);
    form.append("doc_type", type);
    if (title) form.append("title", title);
    setBusy(true);
    try {
      await api.upload("/library/", form);
      setFile(null);
      setTitle("");
      setType("capability");
      if (input.current) input.current.value = "";
      toast("Uploaded. Indexing the document now.", "success");
      load();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      setBusy(false);
    }
  };
  const remove = async (d) => {
    if (!window.confirm(`Remove “${d.title}” from the library?`)) return;
    await api.del(`/library/${d.id}/`).catch((e) => toast(e.message, "error"));
    load();
  };
  const search = async (e) => {
    e.preventDefault();
    if (!q.trim()) return;
    try { setHits(await api.get(`/library/search/?q=${encodeURIComponent(q)}`)); } catch (err) { toast(err.message, "error"); }
  };
  const openPicker = () => input.current?.click();
  const handleDropZoneKeyDown = (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openPicker();
    }
  };
  const fileSize = (size) => size < 1024 * 1024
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
                  onClick={openPicker}
                  onKeyDown={handleDropZoneKeyDown}
                  onDragOver={(event) => { event.preventDefault(); setDrag(true); }}
                  onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setDrag(false); }}
                  onDrop={(event) => {
                    event.preventDefault();
                    setDrag(false);
                    if (event.dataTransfer.files[0]) setFile(event.dataTransfer.files[0]);
                  }}
                >
                  <input
                    ref={input}
                    className="file-input-hidden"
                    type="file"
                    accept=".pdf,.docx,.txt,.md,.png,.jpg,.jpeg"
                    aria-label="Choose document file"
                    onClick={(event) => event.stopPropagation()}
                    onChange={(event) => setFile(event.target.files[0] || null)}
                  />
                  <Icon name="upload" size={26} />
                  <b className="library-file-name">{file ? file.name : "Drop a file here or click to browse"}</b>
                  <span className="muted small">{file ? fileSize(file.size) : "PDF, DOCX, TXT or image accepted"}</span>
                </div>
                {file && (
                  <button
                    type="button"
                    className="icon-btn file-remove"
                    aria-label="Remove selected file"
                    title="Remove file"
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
              <select className="input" value={type} onChange={(e) => setType(e.target.value)}>
                {Object.entries(TYPES).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
              </select>
            </label>
            <label className="field">Title <span className="muted">(optional)</span>
              <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Uses the file name if empty" />
            </label>
            <button className="btn primary block" disabled={busy || !file}>{busy ? <Spinner /> : <><Icon name="upload" />Upload and index</>}</button>
          </form>
        </section>

        <section className="card pad">
          <h3>Test the search</h3>
          <p className="muted small">Type a requirement and see which passages TenderIQ would use as evidence.</p>
          <form onSubmit={search} className="search-form">
            <div className="search"><Icon name="search" size={16} /><input placeholder="e.g. ISO 27001 certified data centre" value={q} onChange={(e) => setQ(e.target.value)} /></div>
            <button className="btn">Search</button>
          </form>
          {hits && hits.length === 0 && <p className="muted small">No matching passages. Upload more documents or try different words.</p>}
          {hits && hits.length > 0 && (
            <ul className="sources">
              {hits.map((h, i) => (
                <li key={i}><b>{h.doc_title}</b> <span className="muted">similarity {h.similarity}</span><br /><span className="muted">{h.content.slice(0, 260)}…</span></li>
              ))}
            </ul>
          )}
        </section>
      </div>

      <section className="card">
        <div className="card-head"><h3>Documents</h3></div>
        {!docs ? (
          <div className="center-block"><Spinner size={24} /></div>
        ) : docs.length === 0 ? (
          <Empty icon="book" title="Nothing here yet">Upload your company profile or a past proposal. Fit scores need at least one document.</Empty>
        ) : (
          <ul className="list">
            {docs.map((d) => (
              <li key={d.id} className="library-doc-row">
                <div className="list-main library-doc-main">
                  <b className="wrap-anywhere" title={d.title}>{d.title}</b>
                  <span className="muted small wrap-anywhere">
                    {TYPES[d.doc_type]} · {d.status === "ready" ? `${d.chunk_count} passages indexed` : d.status === "failed" ? d.error : d.progress || "Waiting"} · {fmtTime(d.created_at)}
                  </span>
                </div>
                <StatusBadge status={d.status} />
                <button className="icon-btn" onClick={() => remove(d)} aria-label="Delete document"><Icon name="trash" size={16} /></button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
