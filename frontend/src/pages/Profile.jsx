import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { DeadlineChip, Empty, Icon, ScoreMeter, Spinner, StatusBadge, initials, useToast } from "../components/ui";
import LongText, { breakableText, longTextLengthClass } from "../components/LongText";

const EMPTY_STATS = {
  rfps_uploaded: 0,
  library_docs_uploaded: 0,
  proposal_sections_edited: 0,
  unread_reminders: 0,
};

function memberSince(value) {
  if (!value) return "Member since date unavailable";
  return `Member since ${new Date(value).toLocaleDateString(undefined, {
    month: "long",
    year: "numeric",
  })}`;
}

export default function Profile() {
  const { logout, updateUser } = useAuth();
  const navigate = useNavigate();
  const toast = useToast();
  const [profile, setProfile] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [fullName, setFullName] = useState("");
  const [savingName, setSavingName] = useState(false);
  const [workspaceName, setWorkspaceName] = useState("");
  const [savingWorkspace, setSavingWorkspace] = useState(false);
  const [changingInvite, setChangingInvite] = useState(false);
  const [changingMember, setChangingMember] = useState(null);
  const [leavingWorkspace, setLeavingWorkspace] = useState(false);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordError, setPasswordError] = useState("");
  const [savingPassword, setSavingPassword] = useState(false);

  const loadProfile = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    try {
      const result = await api.get("/auth/me/");
      setProfile(result);
      setFullName(result.full_name);
      setWorkspaceName(result.workspace?.name || "");
      updateUser(result);
      return true;
    } catch (error) {
      setLoadError(error.message);
      return false;
    } finally {
      setLoading(false);
    }
  }, [updateUser]);

  useEffect(() => {
    loadProfile();
  }, [loadProfile]);

  const saveProfile = async (event) => {
    event.preventDefault();
    setSavingName(true);
    try {
      const result = await api.patch("/auth/me/", { full_name: fullName });
      setProfile(result);
      setFullName(result.full_name);
      updateUser(result);
      toast("Profile updated.", "success");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setSavingName(false);
    }
  };

  const changePassword = async (event) => {
    event.preventDefault();
    setPasswordError("");
    if (newPassword.length < 6) {
      setPasswordError("New password must be at least 6 characters.");
      return;
    }
    if (newPassword !== confirmPassword) {
      setPasswordError("New password and confirmation do not match.");
      return;
    }

    setSavingPassword(true);
    try {
      await api.post("/auth/password/", {
        current_password: currentPassword,
        new_password: newPassword,
        confirm_password: confirmPassword,
      });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      toast("Password changed successfully.", "success");
    } catch (error) {
      setPasswordError(error.message);
      toast(error.message, "error");
    } finally {
      setSavingPassword(false);
    }
  };

  const saveWorkspace = async (event) => {
    event.preventDefault();
    setSavingWorkspace(true);
    try {
      await api.patch("/auth/workspace/", { name: workspaceName });
      await loadProfile();
      toast("Workspace name updated.", "success");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setSavingWorkspace(false);
    }
  };

  const copyInvite = async () => {
    try {
      await navigator.clipboard.writeText(profile.workspace.invite_code);
      toast("Invite code copied.", "success");
    } catch {
      toast("Could not copy the invite code. Select and copy it manually.", "error");
    }
  };

  const regenerateInvite = async () => {
    if (!window.confirm("Generate a new invite code? The current code will stop working.")) return;
    setChangingInvite(true);
    try {
      const result = await api.post("/auth/workspace/", {});
      setProfile((current) => ({
        ...current,
        workspace: { ...current.workspace, invite_code: result.invite_code },
      }));
      toast("A new invite code is ready.", "success");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setChangingInvite(false);
    }
  };

  const removeMember = async (member) => {
    const confirmed = window.confirm(
      `${breakableText(member.full_name)} will lose access to this workspace's RFPs, library and proposals. Their account is kept and moved to a new empty workspace. Their past work stays in this workspace.`
    );
    if (!confirmed) return;
    setChangingMember(member.id);
    try {
      const result = await api.del(`/auth/workspace/members/${member.id}/`);
      if (!await loadProfile()) {
        toast("Member removed, but the workspace list could not be refreshed. Reload the page.", "error");
        return;
      }
      toast(result.detail, "success");
    } catch (error) {
      toast(`Could not remove ${member.full_name}. ${error.message || "Please try again."}`, "error");
    } finally {
      setChangingMember(null);
    }
  };

  const makeOwner = async (member) => {
    if (!window.confirm(`Make ${breakableText(member.full_name)} the workspace owner? You will become a regular member.`)) return;
    setChangingMember(member.id);
    try {
      await api.post("/auth/workspace/transfer/", { user_id: member.id });
      await loadProfile();
      toast(`${member.full_name} is now the workspace owner.`, "success");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setChangingMember(null);
    }
  };

  const leaveWorkspace = async () => {
    if (!window.confirm(`Leave this workspace? You will lose access to its RFPs, library and proposals. Your account will move to a new empty workspace, and your past work will stay here.`)) return;
    setLeavingWorkspace(true);
    try {
      const result = await api.post("/auth/workspace/leave/", {});
      if (!await loadProfile()) {
        toast("You left the workspace, but your profile could not be refreshed. Reload the page.", "error");
        return;
      }
      toast(`${result.detail} Your new workspace is ${result.workspace_name}.`, "success");
    } catch (error) {
      toast(`Could not leave this workspace. ${error.message || "Please try again."}`, "error");
    } finally {
      setLeavingWorkspace(false);
    }
  };

  const signOut = () => {
    logout();
    navigate("/login");
  };

  if (loading) return <div className="center-block"><Spinner size={26} /></div>;
  if (loadError) {
    return (
      <section className="card pad profile-load-error">
        <h1>Profile unavailable</h1>
        <p className="form-error">{loadError}</p>
        <button className="btn primary" onClick={loadProfile}><Icon name="refresh" />Try again</button>
      </section>
    );
  }

  const stats = profile.stats || EMPTY_STATS;
  const statCards = [
    ["RFPs uploaded", stats.rfps_uploaded],
    ["Library documents", stats.library_docs_uploaded],
    ["Proposal sections edited", stats.proposal_sections_edited],
    ["Unread reminders", stats.unread_reminders],
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <h1>My profile</h1>
          <p className="muted">Your account details and recent work.</p>
        </div>
      </div>

      <section className="card profile-hero">
        <span className="avatar me profile-avatar">{initials(profile.full_name)}</span>
        <div className="profile-identity">
          <LongText as="h2">{profile.full_name}</LongText>
          <p className="muted">@{profile.username}</p>
          <p className="muted small">{memberSince(profile.date_joined)}</p>
        </div>
      </section>

      <div className="stats profile-stats">
        {statCards.map(([label, value]) => (
          <div className="card stat" key={label}>
            <div className="stat-value">{value}</div>
            <div className="stat-label">{label}</div>
          </div>
        ))}
      </div>

      <section className="card pad workspace-card">
        <div className="card-head"><LongText as="h3">{profile.workspace.name}</LongText></div>
        <form className="workspace-name-form" onSubmit={saveWorkspace}>
          <label className="field">Workspace name
            <input className={`input long-text-input ${longTextLengthClass(workspaceName)}`} value={workspaceName} title={workspaceName} maxLength={255} onChange={(event) => setWorkspaceName(event.target.value)} required />
          </label>
          <button className="btn primary" disabled={savingWorkspace || !workspaceName.trim()}>
            {savingWorkspace ? <Spinner /> : "Save name"}
          </button>
        </form>
        <h4>Members</h4>
        <ul className="workspace-members">
          {profile.workspace.members.map((member) => (
            <li key={member.id}>
              <span className="workspace-member-identity">
                <LongText compact>{member.full_name}</LongText> <LongText compact className="muted">{`@${member.username}`}</LongText>
                {member.is_owner && <span className="badge blue">Owner</span>}
              </span>
              {profile.workspace.is_owner && !member.is_owner && (
                <span className="workspace-member-actions">
                  <button type="button" className="btn" onClick={() => makeOwner(member)} disabled={changingMember !== null}>
                    {changingMember === member.id ? <Spinner /> : "Make owner"}
                  </button>
                  <button type="button" className="btn danger" onClick={() => removeMember(member)} disabled={changingMember !== null}>
                    {changingMember === member.id ? <Spinner /> : "Remove"}
                  </button>
                </span>
              )}
            </li>
          ))}
        </ul>
        {profile.workspace.is_owner ? (
          <p className="notice workspace-owner-leave-note">
            As the owner, you cannot leave this workspace. Transfer ownership first, or keep the workspace.
          </p>
        ) : (
          <button type="button" className="btn danger workspace-leave" onClick={leaveWorkspace} disabled={leavingWorkspace}>
            {leavingWorkspace ? <Spinner /> : "Leave workspace"}
          </button>
        )}
        <label className="field">Invite code
          <div className="invite-code-row">
            <input className="input invite-code" value={profile.workspace.invite_code} readOnly />
            <button type="button" className="btn" onClick={copyInvite}>Copy</button>
            <button type="button" className="btn" onClick={regenerateInvite} disabled={changingInvite}>
              {changingInvite ? <Spinner /> : "Generate new code"}
            </button>
          </div>
        </label>
      </section>

      <section className="card profile-recent">
        <div className="card-head"><h3>My recent RFPs</h3></div>
        {profile.recent_rfps.length === 0 ? (
          <>
            <Empty icon="file" title="No RFPs uploaded yet">Upload an RFP to see your recent tenders and their progress here.</Empty>
            <div className="profile-empty-action"><Link className="btn primary" to="/rfps"><Icon name="upload" />Upload an RFP</Link></div>
          </>
        ) : (
          <ul className="list profile-rfp-list">
            {profile.recent_rfps.map((rfp) => (
              <li key={rfp.id}>
                <LongText as={Link} to={`/rfps/${rfp.id}`} compact className="profile-rfp-title">{rfp.title}</LongText>
                <StatusBadge status={rfp.status} />
                <DeadlineChip days={rfp.days_left} submitted={rfp.is_submitted} />
                <ScoreMeter score={rfp.avg_fit} basic={rfp.ai_unavailable} />
              </li>
            ))}
          </ul>
        )}
      </section>

      <div className="two-col profile-forms">
        <section className="card pad">
          <h3>Edit profile</h3>
          <form onSubmit={saveProfile}>
            <label className="field">Full name
              <input className="input" value={fullName} onChange={(event) => setFullName(event.target.value)} maxLength={150} required />
            </label>
            <button className="btn primary" disabled={savingName || !fullName.trim()}>
              {savingName ? <Spinner /> : "Save changes"}
            </button>
          </form>
        </section>

        <section className="card pad">
          <h3>Change password</h3>
          <form onSubmit={changePassword}>
            {passwordError && <p className="form-error">{passwordError}</p>}
            <label className="field">Current password
              <input className="input" type="password" autoComplete="current-password" value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} required />
            </label>
            <label className="field">New password
              <input className="input" type="password" autoComplete="new-password" value={newPassword} onChange={(event) => setNewPassword(event.target.value)} minLength={6} required />
            </label>
            <label className="field">Confirm new password
              <input className="input" type="password" autoComplete="new-password" value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} minLength={6} required />
            </label>
            <button className="btn primary" disabled={savingPassword}>
              {savingPassword ? <Spinner /> : "Change password"}
            </button>
          </form>
        </section>
      </div>

      <div className="profile-signout">
        <span className="muted small">Finished working?</span>
        <button className="btn" onClick={signOut}><Icon name="logout" />Sign out</button>
      </div>
    </>
  );
}
