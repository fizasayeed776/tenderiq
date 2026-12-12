import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, friendlyProposalError, tokens } from "../api";
import { useAuth } from "../auth";
import { Icon, Spinner, fmtDate, initials, useToast } from "../components/ui";
import LongText from "../components/LongText";

export default function ProposalRoom() {
  const { id } = useParams();
  const { user } = useAuth();
  const toast = useToast();
  const [proposal, setProposal] = useState(null);
  const [active, setActive] = useState(null);
  const [online, setOnline] = useState({});
  const [typing, setTyping] = useState({});
  const [conn, setConn] = useState("connecting");
  const [save, setSave] = useState("saved");
  const [loadError, setLoadError] = useState("");
  const [retry, setRetry] = useState(0);
  const [exporting, setExporting] = useState(false);
  const ws = useRef(null);
  const debounce = useRef({});
  const lastTyping = useRef(0);
  const typingTimers = useRef({});

  // ---- load proposal (poll while the AI is still drafting)
  useEffect(() => {
    let stop = false, timer;
    const tick = async () => {
      try {
        const p = await api.get(`/proposals/${id}/`);
        if (stop) return;
        setLoadError("");
        setProposal((prev) => (prev && p.status === "ready" && prev.status === "ready" ? prev : p));
        if (p.status === "ready") setActive((a) => a ?? p.sections[0]?.id ?? null);
        if (p.status === "drafting") timer = setTimeout(tick, 2000);
      } catch (e) {
        if (!stop) setLoadError(e.message);
      }
    };
    tick();
    return () => { stop = true; clearTimeout(timer); };
  }, [id, retry]);

  // ---- live connection
  const ready = proposal?.status === "ready";
  useEffect(() => {
    if (!ready) return;
    let closed = false, retry = 0, timer;
    const handle = (m) => {
      if (m.type === "join") setOnline((o) => ({ ...o, [m.user.id]: m.user }));
      else if (m.type === "leave") setOnline((o) => { const n = { ...o }; delete n[m.user.id]; return n; });
      else if (m.type === "saved") setSave("saved");
      else if (m.type === "typing") {
        setTyping((t) => ({ ...t, [m.section_id]: m.user.name }));
        clearTimeout(typingTimers.current[m.section_id]);
        typingTimers.current[m.section_id] = setTimeout(
          () => setTyping((t) => { const n = { ...t }; delete n[m.section_id]; return n; }), 2500);
      } else if (m.type === "section") {
        setProposal((p) => ({ ...p, sections: p.sections.map((s) => (s.id === m.section_id ? { ...s, content: m.content, last_editor_name: m.user.name, is_ai_draft: false } : s)) }));
      }
    };
    const connect = () => {
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const sock = new WebSocket(`${proto}://${window.location.host}/ws/proposals/${id}/?token=${tokens.access}`);
      ws.current = sock;
      setConn("connecting");
      sock.onopen = () => { retry = 0; setConn("live"); };
      sock.onmessage = (e) => handle(JSON.parse(e.data));
      sock.onclose = (event) => {
        setConn("offline");
        setOnline({});
        if ([4401, 4403, 4404].includes(event.code)) { setConn("closed"); return; }
        if (!closed) { retry += 1; timer = setTimeout(connect, Math.min(1000 * retry, 8000)); }
      };
    };
    connect();
    return () => { closed = true; clearTimeout(timer); ws.current?.close(); };
  }, [id, ready]);

  const flush = useCallback((sectionId, content) => {
    const sock = ws.current;
    if (sock && sock.readyState === 1) {
      sock.send(JSON.stringify({ type: "edit", section_id: sectionId, content }));
    } else {
      api.patch(`/sections/${sectionId}/`, { content })
        .then(() => setSave("saved"))
        .catch((error) => { setSave("error"); toast(error.message, "error"); });
    }
  }, [toast]);

  const edit = (section, content) => {
    setProposal((p) => ({ ...p, sections: p.sections.map((s) => (s.id === section.id ? { ...s, content, is_ai_draft: false, last_editor_name: user.full_name } : s)) }));
    setSave("saving");
    clearTimeout(debounce.current[section.id]);
    debounce.current[section.id] = setTimeout(() => flush(section.id, content), 500);
    const now = Date.now();
    if (now - lastTyping.current > 1500 && ws.current?.readyState === 1) {
      lastTyping.current = now;
      ws.current.send(JSON.stringify({ type: "typing", section_id: section.id }));
    }
  };

  const exportDocx = async () => {
    setExporting(true);
    try {
      const blob = await api.blob(`/proposals/${id}/export/`);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `${proposal.title}.docx`;
      a.click();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      setExporting(false);
    }
  };

  if (!proposal) return loadError ? (
    <section className="card pad load-error">
      <h2>Proposal unavailable</h2>
      <p className="form-error">{loadError}</p>
      <button className="btn primary" onClick={() => setRetry((n) => n + 1)}><Icon name="refresh" />Try again</button>
    </section>
  ) : <div className="center-block"><Spinner size={26} /></div>;

  if (proposal.status !== "ready") {
    return (
      <>
        <Link to={`/rfps/${proposal.rfp_id}`} className="back">← Back to RFP</Link>
        <div className="notice proposal-warning">AI draft: check every number and claim before sending to the client.</div>
        <div className="notice">{proposal.claims_replaced} claims could not be verified and were marked.</div>
        {proposal.ai_unavailable && <div className="notice">AI was unavailable, basic matching was used. Use Re-score later.</div>}
        <div className="card progress-card big">
          {proposal.status === "failed" ? (
            <div><b>Drafting failed</b><p className="small">{friendlyProposalError(proposal.error)}</p></div>
          ) : (
            <>
              <Spinner size={26} />
              <div>
                <b>Drafting your proposal</b>
                <p className="muted">{proposal.progress || "Starting"}</p>
              </div>
            </>
          )}
        </div>
      </>
    );
  }

  const section = proposal.sections.find((s) => s.id === active);
  const openItems = new Map();
  for (const entry of proposal.sections) {
    for (const match of entry.content.matchAll(/\[To be confirmed:\s*([^\]\r\n]+)\]/gi)) {
      const item = match[1].trim().replace(/\s+/g, " ");
      if (!item) continue;
      const key = item.toLowerCase();
      if (!openItems.has(key)) openItems.set(key, { item, sections: new Set() });
      openItems.get(key).sections.add(entry.title);
    }
  }
  const others = Object.values(online).filter((u) => u.id !== user.id);

  return (
    <>
      <Link to={`/rfps/${proposal.rfp_id}`} className="back">← Back to RFP</Link>
      <div className="notice proposal-warning">AI draft: check every number and claim before sending to the client.</div>
      {proposal.ai_unavailable && <div className="notice">AI was unavailable, basic matching was used. Use Re-score later.</div>}
      {loadError && <div className="form-error">{loadError} <button className="inline-retry" onClick={() => setRetry((n) => n + 1)}>Try again</button></div>}
      {proposal.error && <div className="form-error">{friendlyProposalError(proposal.error)}</div>}
      <div className="page-head">
        <div>
          <LongText as="h1">{proposal.title}</LongText>
          <div className="meta-row">
            <span className={`live ${conn}`}><i />{conn === "live" ? "Live" : conn === "connecting" ? "Connecting" : conn === "closed" ? "Access ended" : "Offline, retrying"}</span>
            <span className="muted">Deadline {fmtDate(proposal.deadline)}</span>
            <span className={`save-state ${save}`}>{save === "saving" ? "Saving…" : save === "error" ? "Could not save" : "All changes saved"}</span>
          </div>
        </div>
        <div className="actions">
          <div className="presence" title="People in this room">
            <span className="avatar me" title={`${user.full_name} (you)`}>{initials(user.full_name)}</span>
            {others.map((u) => <span key={u.id} className="avatar" title={u.name}>{initials(u.name)}</span>)}
            <span className="muted small">{others.length ? `${others.length + 1} here` : "Only you"}</span>
          </div>
          <button className="btn" onClick={exportDocx} disabled={exporting}>{exporting ? <Spinner /> : <Icon name="download" />}Export Word</button>
        </div>
      </div>

      {openItems.size > 0 && (
        <section className="card pad">
          <h2>Open items</h2>
          <ul>{[...openItems].map(([key, { item, sections }]) => (
            <li key={key}>{item} <span className="muted">({[...sections].join(", ")})</span></li>
          ))}</ul>
        </section>
      )}
      <div className="room">
        <nav className="room-nav card">
          {proposal.sections.map((s) => (
            <button key={s.id} className={s.id === active ? "on" : ""} onClick={() => setActive(s.id)}>
              <LongText compact>{s.title}</LongText>
              {typing[s.id] && <em>{typing[s.id]} is typing</em>}
            </button>
          ))}
        </nav>
        <section className="card editor">
          {section ? (
            <>
              <div className="editor-head">
                <LongText as="h2">{section.title}</LongText>
                <LongText compact className="muted small">{section.is_ai_draft ? "AI draft" : section.last_editor_name === "(former member)" ? "Last edited by a former member" : "Last edited by " + section.last_editor_name}</LongText>
              </div>
              {typing[section.id] && <div className="typing-hint">{typing[section.id]} is editing this section</div>}
              <textarea
                className="editor-area"
                value={section.content}
                onChange={(e) => edit(section, e.target.value)}
                placeholder="Write this section…"
              />
              <p className="muted small">Text in [To be confirmed: …] needs a fact from your team. Changes appear instantly for everyone in this room.</p>
            </>
          ) : (
            <p className="muted">{proposal.sections.length ? "Choose a section." : "No proposal sections are available yet. Try drafting the proposal again from its RFP page."}</p>
          )}
        </section>
      </div>
    </>
  );
}
