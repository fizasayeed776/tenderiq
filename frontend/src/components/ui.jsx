import { createContext, useCallback, useContext, useState } from "react";
import LongText from "./LongText";

const ICONS = {
  home: "M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M9 22V12h6v10",
  file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z M14 2v6h6 M16 13H8 M16 17H8 M10 9H8",
  book: "M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z",
  bell: "M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9 M13.73 21a2 2 0 0 1-3.46 0",
  upload: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4 M17 8l-5-5-5 5 M12 3v12",
  download: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4 M7 10l5 5 5-5 M12 15V3",
  check: "M20 6L9 17l-5-5",
  x: "M18 6L6 18 M6 6l12 12",
  users: "M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2 M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M23 21v-2a4 4 0 0 0-3-3.87 M16 3.13a4 4 0 0 1 0 7.75",
  refresh: "M23 4v6h-6 M1 20v-6h6 M3.51 9a9 9 0 0 1 14.85-3.36L23 10 M1 14l4.64 4.36A9 9 0 0 0 20.49 15",
  trash: "M3 6h18 M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6 M10 11v6 M14 11v6 M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2",
  search: "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16z M21 21l-4.35-4.35",
  logout: "M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4 M16 17l5-5-5-5 M21 12H9",
  zap: "M13 2L3 14h9l-1 8 10-12h-9z",
  chevron: "M6 9l6 6 6-6",
  clock: "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z M12 6v6l4 2",
};

export function Icon({ name, size = 18 }) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

export function Spinner({ size = 18 }) {
  return <span className="spinner" style={{ width: size, height: size }} aria-label="Loading" />;
}

const ToastCtx = createContext(() => {});
export const useToast = () => useContext(ToastCtx);

export function ToastProvider({ children }) {
  const [items, setItems] = useState([]);
  const push = useCallback((message, kind = "info", action = null) => {
    const id = Math.random();
    setItems((x) => [...x, { id, message, kind, action }]);
    setTimeout(() => setItems((x) => x.filter((i) => i.id !== id)), 4500);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toasts" role="status">
        {items.map((t) => (
          <div key={t.id} className={`toast ${t.kind}`}>
            <LongText compact>{t.message}</LongText>
            {t.action && (
              <button
                className="toast-action"
                type="button"
                onClick={() => {
                  t.action.onClick();
                  setItems((current) => current.filter((item) => item.id !== t.id));
                }}
              >
                {t.action.label}
              </button>
            )}
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

const STATUS = {
  queued: ["Queued", "gray"],
  processing: ["Processing", "blue pulse"],
  drafting: ["Drafting", "blue pulse"],
  ready: ["Ready", "green"],
  failed: ["Failed", "red"],
};
export function StatusBadge({ status }) {
  const [label, tone] = STATUS[status] || [status, "gray"];
  return <span className={`badge ${tone}`}>{label}</span>;
}

export function ScoreMeter({ score, information = false, basic = false }) {
  if (information) return <span className="muted">N/A</span>;
  if (score === null || score === undefined) return <span className="muted">Not scored</span>;
  const tone = score >= 70 ? "green" : score >= 40 ? "amber" : "red";
  const filled = Math.round(score / 10);
  return (
    <span className={`meter ${tone}`} title={`${score}/100`}>
      <span className="meter-cells">
        {Array.from({ length: 10 }, (_, i) => <i key={i} className={i < filled ? "on" : ""} />)}
      </span>
      <b>{score}</b>
      {basic && <small className="basic-score">basic</small>}
    </span>
  );
}

export function DeadlineChip({ days, submitted }) {
  if (submitted) return <span className="chip green">Submitted</span>;
  if (days === null || days === undefined) return <span className="chip gray">No deadline</span>;
  if (days < 0) return <span className="chip red">Overdue by {-days}d</span>;
  if (days === 0) return <span className="chip red">Due today</span>;
  if (days === 1) return <span className="chip red">Due tomorrow</span>;
  if (days <= 3) return <span className="chip orange">{days} days left</span>;
  if (days <= 7) return <span className="chip amber">{days} days left</span>;
  return <span className="chip gray">{days} days left</span>;
}

export function Modal({ title, onClose, children }) {
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head">
          <LongText as="h3">{title}</LongText>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><Icon name="x" /></button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function Empty({ icon = "file", title, children }) {
  return (
    <div className="empty">
      <div className="empty-icon"><Icon name={icon} size={26} /></div>
      <LongText as="h3">{title}</LongText>
      <p>{children}</p>
    </div>
  );
}

export const fmtDate = (d) =>
  d ? new Date(d + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "No deadline";

export const fmtTime = (iso) =>
  new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

export const initials = (name = "") =>
  name.split(" ").filter(Boolean).slice(0, 2).map((p) => p[0].toUpperCase()).join("") || "?";
