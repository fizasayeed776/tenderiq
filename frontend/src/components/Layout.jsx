import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { subscribeToNotificationRefresh } from "../notifications";
import { Icon, fmtTime, initials, useToast } from "./ui";

function Bell() {
  const nav = useNavigate();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [data, setData] = useState({ unread: 0, items: [] });
  const box = useRef(null);
  const previousUnread = useRef(null);
  const timers = useRef(new Set());

  const load = async () => {
    try {
      const next = await api.get("/notifications/");
      if (previousUnread.current !== null && next.unread > previousUnread.current) {
        toast("New deadline reminder");
      }
      previousUnread.current = next.unread;
      setData(next);
    } catch {
      // The bell can retry on its next poll.
    }
  };
  const scheduleLoad = (delay) => {
    const timer = setTimeout(() => {
      timers.current.delete(timer);
      load();
    }, delay);
    timers.current.add(timer);
  };

  useEffect(() => {
    load();
    const interval = setInterval(load, 10000);
    const refreshAfterRfpChange = () => {
      scheduleLoad(2000);
      scheduleLoad(6000);
    };
    const refreshWhenActive = () => {
      if (document.visibilityState === "visible") load();
    };
    const unsubscribe = subscribeToNotificationRefresh(refreshAfterRfpChange);
    window.addEventListener("focus", refreshWhenActive);
    document.addEventListener("visibilitychange", refreshWhenActive);
    return () => {
      clearInterval(interval);
      unsubscribe();
      window.removeEventListener("focus", refreshWhenActive);
      document.removeEventListener("visibilitychange", refreshWhenActive);
      timers.current.forEach(clearTimeout);
      timers.current.clear();
    };
  }, [toast]);
  useEffect(() => {
    const close = (e) => box.current && !box.current.contains(e.target) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  const toggle = async () => {
    const next = !open;
    setOpen(next);
    if (next && data.unread) {
      await api.post("/notifications/read/").catch(() => {});
      scheduleLoad(1500);
    }
  };

  return (
    <div className="bell" ref={box}>
      <button className="icon-btn" onClick={toggle} aria-label="Deadline reminders">
        <Icon name="bell" size={20} />
        {data.unread > 0 && <span className="bell-count">{data.unread}</span>}
      </button>
      {open && (
        <div className="bell-menu">
          <div className="bell-title">Deadline reminders</div>
          {data.items.length === 0 && <div className="bell-empty">No reminders yet. They appear when an RFP deadline is within 7 days.</div>}
          {data.items.map((n) => (
            <button key={n.id} className={`bell-item ${n.level}`} onClick={() => { setOpen(false); n.rfp && nav(`/rfps/${n.rfp}`); }}>
              <span className="dot" />
              <span>
                <span className="bell-msg">{n.message}</span>
                <span className="bell-time">{fmtTime(n.created_at)}</span>
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default function Layout() {
  const { user, logout } = useAuth();
  const nav = useNavigate();
  return (
    <div className="shell">
      <aside className="side">
        <div className="brand">
          <span className="brand-mark">T</span>
          <span>TenderIQ</span>
        </div>
        <nav>
          <NavLink to="/" end><Icon name="home" />Dashboard</NavLink>
          <NavLink to="/rfps"><Icon name="file" />RFPs</NavLink>
          <NavLink to="/library"><Icon name="book" />Capability library</NavLink>
        </nav>
        <div className="side-foot">
          <NavLink to="/profile" className="side-profile">
            <span className="avatar">{initials(user.full_name)}</span>
            <span className="side-user">{user.full_name}</span>
          </NavLink>
          <button className="icon-btn light" onClick={() => { logout(); nav("/login"); }} aria-label="Sign out" title="Sign out">
            <Icon name="logout" />
          </button>
        </div>
      </aside>
      <div className="main">
        <header className="topbar">
          <Bell />
        </header>
        <main className="page"><Outlet /></main>
      </div>
    </div>
  );
}
