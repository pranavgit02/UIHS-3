// src/pages/hr/ScheduleInterview.js
import React, { useCallback, useEffect, useState } from 'react';
import { ToastHost, useToast } from '../../components/Toast';
import axios from 'axios';
import './ScheduleInterview.css';

const BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000';
const axiosConfig = { headers: { 'ngrok-skip-browser-warning': 'true' } };

const PAGE_SIZE = 20;
const SEARCH_DEBOUNCE_MS = 350;


// ── Confirmation Dialog ───────────────────────────────────────────────────────
function ConfirmDialog({ config, onConfirm, onCancel }) {
  if (!config) return null;
  return (
    <div className="si-confirm-overlay" onClick={onCancel}>
      <div className="si-confirm-box" onClick={e => e.stopPropagation()}>
        <div className="si-confirm-icon">{config.icon || '❓'}</div>
        <h4 className="si-confirm-title">{config.title}</h4>
        <p className="si-confirm-msg">{config.message}</p>
        <div className="si-confirm-actions">
          <button className="si-confirm-btn si-confirm-btn--cancel" onClick={onCancel}>
            Cancel
          </button>
          <button
            className={`si-confirm-btn si-confirm-btn--ok si-confirm-btn--${config.variant || 'danger'}`}
            onClick={onConfirm}
          >
            {config.confirmLabel || 'Yes'}
          </button>
        </div>
      </div>
    </div>
  );
}

// ── Score helpers ─────────────────────────────────────────────────────────────
function getRoundAvg(interviews = [], round) {
  const r = interviews.find(i => i.round === round);
  if (!r?.ratings) return null;
  const vals = Object.values(r.ratings);
  if (!vals.length) return null;
  const raw = vals.reduce((a, b) => a + b, 0) / vals.length;
  return Math.round(raw * 100) / 100;
}

function getOverallAvg(interviews = []) {
  if (!interviews.length) return null;
  let total = 0, count = 0;
  interviews.forEach(i => {
    const r = i.ratings || {};
    total += (r.communication || 0) + (r.domain_knowledge || 0) + (r.problem_solving || 0);
    count += 3;
  });
  return count > 0 ? total / count : null;
}

function getLastRoundAvg(interviews = []) {
  if (!interviews.length) return null;
  const lastRound = Math.max(...interviews.map(i => i.round));
  return getRoundAvg(interviews, lastRound);
}

function getVerdictLabel(avg) {
  if (avg === null) return null;
  if (avg >= 4)   return { label: 'Strong Hire', cls: 'verdict-strong' };
  if (avg >= 3)   return { label: 'Hire',        cls: 'verdict-hire'   };
  if (avg >= 2.5) return { label: 'Weak Hire',   cls: 'verdict-weak'   };
  return                 { label: 'No Hire',     cls: 'verdict-no'     };
}

function getNextRound(interviews = []) {
  if (!interviews.length) return 1;
  return Math.max(...interviews.map(i => i.round)) + 1;
}

export default function ScheduleInterview() {
  const storedUser = JSON.parse(localStorage.getItem('user') || '{}');
  const hrId   = storedUser.user_id || null;
  const hrName = storedUser.name    || 'HR';

  const [roles,          setRoles]          = useState([]);
  const [selectedRoleId, setSelectedRoleId] = useState('');
  const [activeTab,      setActiveTab]      = useState('pending');

  const [rowsByTab, setRowsByTab] = useState({
    pending: [],
    scheduled: [],
    selected: [],
    rejected: [],
  });
  const [tabCounts, setTabCounts] = useState({
    pending: 0,
    scheduled: 0,
    selected: 0,
    rejected: 0,
  });
  const [pageByTab, setPageByTab] = useState({
    pending: 1,
    scheduled: 1,
    selected: 1,
    rejected: 1,
  });
  const [totalPagesByTab, setTotalPagesByTab] = useState({
    pending: 0,
    scheduled: 0,
    selected: 0,
    rejected: 0,
  });
  const [resultTotalsByTab, setResultTotalsByTab] = useState({
    pending: 0,
    scheduled: 0,
    selected: 0,
    rejected: 0,
  });
  const [searchQuery, setSearchQuery] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [scheduledFromDate, setScheduledFromDate] = useState('');
  const [scheduledToDate, setScheduledToDate] = useState('');
  const [candidatesLoading, setCandidatesLoading] = useState(false);

  const [modal,     setModal]     = useState({ open: false, candidate: null });
  const [form,      setForm]      = useState({ interviewer_email: '', scheduled_datetime: '', meeting_link: '' });

  // Optional Gmail compose handoff for the interview invitation. Sending the
  // email does NOT schedule the candidate; Confirm Schedule remains the only
  // action that writes interview_details to MongoDB.
  const [emailDialogOpen, setEmailDialogOpen] = useState(false);
  const [emailDraft, setEmailDraft] = useState({
    to: '',
    subject: '',
    content: '',
  });
  const [emailErrors, setEmailErrors] = useState({});

  const [editModal, setEditModal] = useState({ open: false, candidate: null });
  const [editForm,  setEditForm]  = useState({ interviewer_email: '', scheduled_datetime: '', meeting_link: '' });

  const [selectModal,       setSelectModal]       = useState({ open: false, candidate: null });
  const [interviewersModal, setInterviewersModal] = useState({ open: false, candidate: null });

  const openInterviewersModal  = (c) => setInterviewersModal({ open: true, candidate: c });
  const closeInterviewersModal = ()  => setInterviewersModal({ open: false, candidate: null });

  const [submitting, setSubmitting] = useState(false);
  const [statusMsg,  setStatusMsg]  = useState('');
  const [statusType, setStatusType] = useState('');
  // Shared temporary notifications: below navbar, dismissible, auto-dismissed.
  const { toasts, showToast, dismissToast } = useToast();

  // ── Confirm dialog state ─────────────────────────────────────────────────────
  const [confirmConfig,   setConfirmConfig]   = useState(null);
  const [confirmCallback, setConfirmCallback] = useState(null);

  const askConfirm = (config) =>
    new Promise((resolve) => {
      setConfirmConfig(config);
      setConfirmCallback(() => resolve);
    });

  const handleConfirmYes = () => {
    setConfirmConfig(null);
    confirmCallback && confirmCallback(true);
    setConfirmCallback(null);
  };

  const handleConfirmNo = () => {
    setConfirmConfig(null);
    confirmCallback && confirmCallback(false);
    setConfirmCallback(null);
  };

  const activePage = pageByTab[activeTab] || 1;
  const activeTotalPages = totalPagesByTab[activeTab] || 0;

  const fetchRoles = useCallback(async () => {
    try {
      const res = await axios.get(`${BASE_URL}/get-roles/`, axiosConfig);
      setRoles(Array.isArray(res.data) ? res.data : []);
    } catch (err) {
      console.error('Failed to fetch roles:', err);
      showToast('Failed to fetch roles.', 'error');
    }
  }, [showToast]);

  const fetchScheduleCandidates = useCallback(async (
    tab,
    page,
    roleId,
    search,
    from,
    to,
  ) => {
    setCandidatesLoading(true);
    try {
      const params = {
        tab,
        page,
        page_size: PAGE_SIZE,
        role_id: roleId || '',
        search,
        ...(tab === 'scheduled' && from ? { from_date: from } : {}),
        ...(tab === 'scheduled' && to ? { to_date: to } : {}),
      };

      const res = await axios.get(`${BASE_URL}/hr/schedule-candidates/`, {
        ...axiosConfig,
        params,
      });

      const data = res.data || {};
      const items = Array.isArray(data.items) ? data.items : [];

      setRowsByTab(prev => ({ ...prev, [tab]: items }));
      setTabCounts({
        pending: Number(data.counts?.pending) || 0,
        scheduled: Number(data.counts?.scheduled) || 0,
        selected: Number(data.counts?.selected) || 0,
        rejected: Number(data.counts?.rejected) || 0,
      });
      setResultTotalsByTab(prev => ({
        ...prev,
        [tab]: Number(data.total) || 0,
      }));

      const returnedPage = Number(data.page) || 1;
      const returnedTotalPages = Number(data.total_pages) || 0;

      setPageByTab(prev => (
        prev[tab] === returnedPage
          ? prev
          : { ...prev, [tab]: returnedPage }
      ));
      setTotalPagesByTab(prev => ({
        ...prev,
        [tab]: returnedTotalPages,
      }));
    } catch (err) {
      console.error('Failed to fetch schedule candidates:', err);
      showToast('Failed to fetch candidates.', 'error');
    } finally {
      setCandidatesLoading(false);
    }
  }, [showToast]);

  const refreshActiveTab = () =>
    fetchScheduleCandidates(
      activeTab,
      pageByTab[activeTab] || 1,
      selectedRoleId,
      debouncedSearch,
      scheduledFromDate,
      scheduledToDate,
    );

  useEffect(() => {
    fetchRoles();
  }, [fetchRoles]);

  // Match Interviewer -> Interview search behavior: debounce typing and
  // restart pagination so search always runs from page 1 of the full eligible set.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchQuery.trim());
      setPageByTab({
        pending: 1,
        scheduled: 1,
        selected: 1,
        rejected: 1,
      });
    }, SEARCH_DEBOUNCE_MS);

    return () => window.clearTimeout(timer);
  }, [searchQuery]);

  useEffect(() => {
    fetchScheduleCandidates(
      activeTab,
      activePage,
      selectedRoleId,
      debouncedSearch,
      scheduledFromDate,
      scheduledToDate,
    );
  }, [
    activeTab,
    activePage,
    selectedRoleId,
    debouncedSearch,
    scheduledFromDate,
    scheduledToDate,
    fetchScheduleCandidates,
  ]);

  const getRoleName = (roleId) => {
    const role = roles.find(r => String(r.role_id) === String(roleId));
    return role ? role.role : null;
  };

  const openRoles = roles.filter(
    r => r.status?.toLowerCase().trim() === 'open'
  );

  const pending       = rowsByTab.pending;
  const scheduledRows = rowsByTab.scheduled;
  const selected      = rowsByTab.selected;
  const rejected      = rowsByTab.rejected;

  const handleRoleFilterChange = (e) => {
    setSelectedRoleId(e.target.value);
    setActiveTab('pending');
    setRowsByTab({
      pending: [],
      scheduled: [],
      selected: [],
      rejected: [],
    });
    setTabCounts({
      pending: 0,
      scheduled: 0,
      selected: 0,
      rejected: 0,
    });
    setPageByTab({
      pending: 1,
      scheduled: 1,
      selected: 1,
      rejected: 1,
    });
    setTotalPagesByTab({
      pending: 0,
      scheduled: 0,
      selected: 0,
      rejected: 0,
    });
    setResultTotalsByTab({
      pending: 0,
      scheduled: 0,
      selected: 0,
      rejected: 0,
    });
    setSearchQuery('');
    setDebouncedSearch('');
    setScheduledFromDate('');
    setScheduledToDate('');
  };

  const handleScheduledFromDateChange = (e) => {
    setScheduledFromDate(e.target.value);
    setPageByTab(prev => ({ ...prev, scheduled: 1 }));
  };

  const handleScheduledToDateChange = (e) => {
    setScheduledToDate(e.target.value);
    setPageByTab(prev => ({ ...prev, scheduled: 1 }));
  };

  const clearScheduledDateFilter = () => {
    setScheduledFromDate('');
    setScheduledToDate('');
    setPageByTab(prev => ({ ...prev, scheduled: 1 }));
  };

  // ── Modals ────────────────────────────────────────────────────────────────────
  const openModal  = (candidate) => {
    setModal({ open: true, candidate });
    setForm({ interviewer_email: '', scheduled_datetime: '', meeting_link: '' });
    setEmailDialogOpen(false);
    setEmailDraft({ to: '', subject: '', content: '' });
    setEmailErrors({});
    setStatusMsg(''); setStatusType('');
  };

  const closeModal = () => {
    setModal({ open: false, candidate: null });
    setEmailDialogOpen(false);
    setEmailDraft({ to: '', subject: '', content: '' });
    setEmailErrors({});
    setStatusMsg('');
    setStatusType('');
  };

  const openEditModal = (candidate) => {
    const d = candidate.interview_details || {};
    let dt = '';
    if (d.scheduled_datetime) {
      try { dt = new Date(d.scheduled_datetime).toISOString().slice(0, 16); } catch {}
    }
    setEditModal({ open: true, candidate });
    setEditForm({ interviewer_email: d.interviewer_email || '', scheduled_datetime: dt, meeting_link: d.meeting_link || '' });
    setStatusMsg(''); setStatusType('');
  };
  const closeEditModal = () => { setEditModal({ open: false, candidate: null }); setStatusMsg(''); setStatusType(''); };

  const openSelectModal  = (c) => setSelectModal({ open: true, candidate: c });
  const closeSelectModal = ()  => setSelectModal({ open: false, candidate: null });

  // ── Handlers ──────────────────────────────────────────────────────────────────
  const formatInterviewDateTimeForEmail = (value) => {
    if (!value) return '';
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return value;

    return parsed.toLocaleString('en-IN', {
      day: '2-digit',
      month: 'long',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: true,
    });
  };

  const buildInterviewEmailSubject = (candidate) => {
    const role = getRoleName(candidate?.applied_role_id)
      || candidate?.applied_role
      || 'Selected Position';

    return `Interview Scheduled – ${role} at Mirafra Technologies`;
  };

  const buildInterviewEmailContent = (candidate) => {
    const candidateName = String(candidate?.name || 'Candidate').trim();
    const role = getRoleName(candidate?.applied_role_id)
      || candidate?.applied_role
      || 'the selected position';
    const dateTime = formatInterviewDateTimeForEmail(form.scheduled_datetime);
    const meetingLink = String(form.meeting_link || '').trim();

    return [
      `Dear ${candidateName},`,
      '',
      `Your interview for the ${role} position at Mirafra Technologies has been scheduled.`,
      '',
      `Date & Time: ${dateTime}`,
      `Meeting Link: ${meetingLink}`,
      '',
      'Please join the meeting using the link above at the scheduled time.',
      '',
      'Best regards,',
      'HR Team',
      'Mirafra Technologies',
    ].join('\n');
  };

  const handleOpenScheduleEmail = () => {
    if (!form.scheduled_datetime) {
      showToast('Please select the interview date and time before sending the email.', 'error');
      return;
    }

    if (!form.meeting_link.trim()) {
      showToast('Please enter the meeting link before sending the email.', 'error');
      return;
    }

    const candidate = modal.candidate;
    if (!candidate) return;

    setEmailDraft({
      to: String(candidate.email || '').trim(),
      subject: buildInterviewEmailSubject(candidate),
      content: buildInterviewEmailContent(candidate),
    });
    setEmailErrors({});
    setEmailDialogOpen(true);
  };

  const handleEmailFieldChange = (field, value) => {
    setEmailDraft(prev => ({
      ...prev,
      [field]: value,
    }));

    setEmailErrors(prev => {
      if (!prev[field] && !prev.general) return prev;
      const next = { ...prev };
      delete next[field];
      delete next.general;
      return next;
    });
  };

  const closeScheduleEmailDialog = () => {
    setEmailDialogOpen(false);
    setEmailErrors({});
  };

  const handleOpenGmailCompose = () => {
    const to = String(emailDraft.to || '').trim();
    const subject = String(emailDraft.subject || '').trim();
    const content = String(emailDraft.content || '').trim();

    const nextErrors = {};
    if (!to) nextErrors.to = 'Recipient email is required.';
    if (!subject) nextErrors.subject = 'Subject is required.';
    if (!content) nextErrors.content = 'Message is required.';

    if (Object.keys(nextErrors).length > 0) {
      setEmailErrors(nextErrors);
      return;
    }

    const params = new URLSearchParams({
      view: 'cm',
      fs: '1',
      to,
      su: subject,
      body: content,
    });

    const gmailUrl = `https://mail.google.com/mail/?${params.toString()}`;
    const gmailWindow = window.open(gmailUrl, '_blank');

    if (!gmailWindow) {
      setEmailErrors({
        general: 'The browser blocked the Gmail compose window. Please allow pop-ups for this site and try again.',
      });
      return;
    }

    try {
      gmailWindow.opener = null;
    } catch (err) {
      // Cross-origin browser restrictions may prevent this assignment.
    }

    // Only close the email dialog. The Schedule Round dialog intentionally
    // remains open so HR can still press Confirm Schedule afterwards.
    setEmailDialogOpen(false);
    setEmailErrors({});
  };

  const handleSchedule = async () => {
    if (!form.interviewer_email.trim()) { setStatusMsg('Please enter the interviewer email.'); setStatusType('error'); return; }
    if (!form.scheduled_datetime)       { setStatusMsg('Please select a date and time.');       setStatusType('error'); return; }
    if (!form.meeting_link.trim())      { setStatusMsg('Please enter a meeting link.');          setStatusType('error'); return; }
    setSubmitting(true); setStatusMsg('Scheduling...'); setStatusType('info');
    try {
      await axios.post(`${BASE_URL}/schedule-interview/`, {
        candidate_id:       modal.candidate.candidate_id,
        interviewer_email:  form.interviewer_email.trim(),
        scheduled_datetime: form.scheduled_datetime,
        meeting_link:       form.meeting_link.trim(),
        hr_id: hrId, hr_name: hrName,
      }, axiosConfig);
      setStatusMsg('✅ Scheduled!'); setStatusType('success');
      setTimeout(() => {
        closeModal();
        refreshActiveTab();
        showToast(`${modal.candidate.name} scheduled successfully.`);
      }, 1200);
    } catch (err) {
      setStatusMsg(`❌ ${err.response?.data?.detail || 'Failed. Check the interviewer email.'}`);
      setStatusType('error');
    } finally { setSubmitting(false); }
  };

  const handleEditSchedule = async () => {
    if (!editForm.interviewer_email.trim()) { setStatusMsg('Please enter the interviewer email.'); setStatusType('error'); return; }
    if (!editForm.scheduled_datetime)       { setStatusMsg('Please select a date and time.');       setStatusType('error'); return; }
    if (!editForm.meeting_link.trim())      { setStatusMsg('Please enter a meeting link.');          setStatusType('error'); return; }
    setSubmitting(true); setStatusMsg('Updating...'); setStatusType('info');
    try {
      await axios.post(`${BASE_URL}/schedule-interview/`, {
        candidate_id:       editModal.candidate.candidate_id,
        interviewer_email:  editForm.interviewer_email.trim(),
        scheduled_datetime: editForm.scheduled_datetime,
        meeting_link:       editForm.meeting_link.trim(),
        hr_id: hrId, hr_name: hrName,
      }, axiosConfig);
      setStatusMsg('✅ Updated!'); setStatusType('success');
      setTimeout(() => {
        closeEditModal();
        refreshActiveTab();
        showToast(`Schedule updated for ${editModal.candidate.name}.`);
      }, 1200);
    } catch (err) {
      setStatusMsg(`❌ ${err.response?.data?.detail || 'Failed. Check the interviewer email.'}`);
      setStatusType('error');
    } finally { setSubmitting(false); }
  };

  const handleCancelInterview = async (candidate) => {
    const completedCount = (candidate.interviews || []).length;
    const nextRound = completedCount + 1;
    const yes = await askConfirm({
      icon: '🚫',
      title: `Cancel scheduled interview for "${candidate.name}"?`,
      message: completedCount > 0
        ? `Only the upcoming L${nextRound} slot will be removed. Completed rounds (L1–L${completedCount}) remain on record.`
        : 'The candidate will move back to Pending (unscheduled).',
      confirmLabel: `Yes, Cancel L${nextRound}`,
      variant: 'danger'
    });
    if (!yes) return;
    try {
      await axios.post(`${BASE_URL}/unschedule-interview/`, { candidate_id: candidate.candidate_id }, axiosConfig);
      refreshActiveTab();
      showToast(`Interview cancelled for ${candidate.name}. Moved back to Pending.`);
    } catch (err) {
      const msg = err.response?.data?.detail || 'Failed to cancel interview. Please try again.';
      showToast(msg, 'error');
    }
  };

  const handleSelectCandidate = async () => {
    const c = selectModal.candidate;
    try {
      await axios.post(`${BASE_URL}/select-candidate/${c.candidate_id}`, {}, axiosConfig);
      closeSelectModal();
      refreshActiveTab();
      showToast(`🏆 ${c.name} selected successfully!`);
    } catch (err) {
      const msg = err.response?.data?.detail || 'Failed to select candidate. Please try again.';
      showToast(msg, 'error');
    }
  };

  const handleUndo = async (candidate, from) => {
    const fromLabel = from === 'selected' ? 'Selected' : 'Rejected';
    const yes = await askConfirm({
      icon: '↩️',
      title: `Move "${candidate.name}" back to Pending?`,
      message: `This will undo the ${fromLabel} verdict and return the candidate to the Pending Interviews list.`,
      confirmLabel: 'Yes, Undo',
      variant: 'warning'
    });
    if (!yes) return;
    try {
      await axios.post(`${BASE_URL}/undo-candidate-verdict/${candidate.candidate_id}`, {}, axiosConfig);
      refreshActiveTab();
      showToast(`${candidate.name} moved back to Pending.`);
    } catch (err) {
      const msg = err.response?.data?.detail || 'Failed to undo. Please try again.';
      showToast(msg, 'error');
    }
  };

  const formatDateTime = (dt) => {
    if (!dt) return '—';
    return new Date(dt).toLocaleString('en-IN', {
      day: '2-digit', month: 'short', year: 'numeric',
      hour: '2-digit', minute: '2-digit'
    });
  };

  // ── Section renderers ─────────────────────────────────────────────────────────
  const renderPendingSection = () => (
    pending.length === 0 ? (
      <p className="empty-msg">No pending candidates{selectedRoleId ? ' for this role' : ''}.</p>
    ) : (
      <table className="schedule-table">
        <thead>
          <tr>
            <th>Candidate ID</th>
            <th>Name</th>
            <th>Applied Role</th>
            <th>Rounds Done</th>
            <th>Avg Score</th>
            <th>Verdict</th>
            <th title="Keyword overlap with JD — use Fitment score for deep alignment">ATS %</th>
            <th>Resume</th>
            <th>Add Interview</th>
            <th>Select</th>
          </tr>
        </thead>
        <tbody>
          {pending.map(c => {
            const interviews     = c.interviews || [];
            const avg            = getOverallAvg(interviews);
            const verdict        = getVerdictLabel(avg);
            const nextRound      = getNextRound(interviews);
            const completedCount = interviews.length;
            const lastRound      = completedCount > 0 ? Math.max(...interviews.map(i => i.round)) : null;
            const lastRoundAvg   = getLastRoundAvg(interviews);
            const lastRoundFailed = lastRoundAvg !== null && lastRoundAvg < 3;
            const canSelect      = completedCount >= 1 && avg !== null && avg >= 3;

            return (
              <tr key={c.candidate_id}>
                <td>{c.candidate_id}</td>
                <td>
                  {c.name}
                  {c.manual_override && (
                    <>
                      {' '}
                      <span
                        className="ats-badge ats-mid"
                        style={{ fontSize: '0.7rem', marginLeft: '0.25rem' }}
                        title={`Manually approved by HR despite ATS score of ${c.ats_score?.toFixed(1) ?? '?'}%`}
                      >
                        ⚠️ Manual
                      </span>
                    </>
                  )}
                </td>
                <td>{getRoleName(c.applied_role_id) || c.applied_role}</td>
                <td>
                  {lastRound !== null
                    ? <span
                        className="round-pill round-pill-clickable"
                        onClick={() => openInterviewersModal(c)}
                        title="Click to see interviewers per round"
                      >
                        L{lastRound} done 👥
                      </span>
                    : <span className="no-rounds">None yet</span>}
                </td>
                <td>
                  {avg !== null
                    ? <strong>{avg.toFixed(2)} / 5</strong>
                    : <span className="no-score">—</span>}
                </td>
                <td>
                  {verdict
                    ? <span className={`verdict-tag ${verdict.cls}`}>{verdict.label}</span>
                    : '—'}
                </td>
                <td>
                  {c.ats_score !== null && c.ats_score !== undefined
                    ? <span className={`ats-badge ${c.ats_score >= 60 ? 'ats-high' : c.ats_score >= 30 ? 'ats-mid' : 'ats-low'}`}>
                        {c.ats_score.toFixed(1)}%
                      </span>
                    : <span className="ats-badge ats-na">—</span>}
                </td>
                <td>
                  <a href={`${BASE_URL}/get-resume/${c.candidate_id}?ngrok-skip-browser-warning=true`}
                    target="_blank" rel="noopener noreferrer" className="resume-link">
                    View PDF
                  </a>
                </td>
                <td>
                  <button
                    className={`btn-schedule ${lastRoundFailed ? 'btn-schedule-disabled' : ''}`}
                    onClick={() => !lastRoundFailed && openModal(c)}
                    disabled={lastRoundFailed}
                    title={lastRoundFailed
                      ? `L${lastRound} avg ${lastRoundAvg.toFixed(2)}/5 — below 3. Candidate will be auto-rejected.`
                      : `Schedule L${nextRound}`}
                  >
                    ➕ L{nextRound}
                  </button>
                </td>
                <td>
                  <button
                    className={`btn-verdict ${canSelect ? 'btn-verdict-active' : 'btn-verdict-disabled'}`}
                    onClick={() => canSelect && openSelectModal(c)}
                    disabled={!canSelect}
                    title={
                      completedCount < 1 ? `Need at least 1 completed round (${completedCount} done)`
                      : avg !== null && avg < 3 ? `Overall avg ${avg.toFixed(2)}/5 is below 3 — cannot select`
                      : 'Review interviews and select candidate'
                    }
                  >
                    ✅ Select
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    )
  );

  const renderScheduledSection = () => (
    scheduledRows.length === 0 ? (
      <p className="empty-msg">No scheduled interviews{selectedRoleId ? ' for this role' : ''}.</p>
    ) : (
      <div className="schedule-table-scroll">
        <table className="schedule-table schedule-table-scheduled">
          <thead>
            <tr>
              <th>Candidate ID</th><th>Name</th><th>Applied Role</th>
              <th>Round Scheduled</th><th>Rounds Completed</th>
              <th>Interviewer</th><th className="schedule-date-time-col">Date &amp; Time</th><th>Meeting Link</th>
              <th>Edit</th><th>Cancel</th>
            </tr>
          </thead>
          <tbody>
          {scheduledRows.map(c => {
            const nextRound       = getNextRound(c.interviews || []);
            const completedRounds = (c.interviews || []).length;
            return (
              <tr key={c.candidate_id}>
                <td>{c.candidate_id}</td>
                <td>{c.name}</td>
                <td>{getRoleName(c.applied_role_id) || c.applied_role}</td>
                <td><span className="round-pill">L{nextRound}</span></td>
                <td>
                  {completedRounds > 0
                    ? <span
                        className="round-pill completed round-pill-clickable"
                        onClick={() => openInterviewersModal(c)}
                        title="Click to see interviewers per round"
                      >
                        L{completedRounds} done 👥
                      </span>
                    : <span className="no-rounds">None yet</span>}
                </td>
                <td>{c.interview_details?.interviewer_email || '—'}</td>
                <td className="schedule-date-time-col">{formatDateTime(c.interview_details?.scheduled_datetime)}</td>
                <td>
                  {c.interview_details?.meeting_link
                    ? <a href={c.interview_details.meeting_link} target="_blank" rel="noopener noreferrer" className="meeting-link">Join 🔗</a>
                    : '—'}
                </td>
                <td>
                  <button className="btn-edit" onClick={() => openEditModal(c)}>✏️ Edit</button>
                </td>
                <td>
                  <button
                    className="btn-cancel-interview"
                    onClick={() => handleCancelInterview(c)}
                    title={completedRounds > 0
                      ? `Cancel L${nextRound} only — L1–L${completedRounds} records are preserved`
                      : 'Cancel and move back to Pending'}
                  >
                    🚫 Cancel L{nextRound}
                  </button>
                </td>
              </tr>
            );
          })}
          </tbody>
        </table>
      </div>
    )
  );

  const renderSelectedSection = () => (
    selected.length === 0 ? (
      <p className="empty-msg">No candidates selected yet{selectedRoleId ? ' for this role' : ''}.</p>
    ) : (
      <table className="schedule-table">
        <thead>
          <tr>
            <th>Candidate ID</th><th>Name</th><th>Applied Role</th>
            <th>Rounds Completed</th><th>Avg Score</th><th>Verdict</th>
            <th>Resume</th><th>Undo</th>
          </tr>
        </thead>
        <tbody>
          {selected.map(c => {
            const avg = getOverallAvg(c.interviews || []);
            const verdict = getVerdictLabel(avg);
            return (
              <tr key={c.candidate_id} className="selected-row">
                <td>{c.candidate_id}</td>
                <td><strong>{c.name}</strong> 🏆</td>
                <td>{getRoleName(c.applied_role_id) || c.applied_role}</td>
                <td>
                  {(c.interviews || []).length > 0
                    ? <span
                        className="round-pill round-pill-clickable"
                        onClick={() => openInterviewersModal(c)}
                        title="Click to see interviewers per round"
                      >
                        {(c.interviews || []).length} round(s) 👥
                      </span>
                    : <span className="no-rounds">None yet</span>}
                </td>
                <td>{avg !== null ? <strong>{avg.toFixed(2)} / 5</strong> : '—'}</td>
                <td>{verdict ? <span className={`verdict-tag ${verdict.cls}`}>{verdict.label}</span> : '—'}</td>
                <td>
                  <a href={`${BASE_URL}/get-resume/${c.candidate_id}?ngrok-skip-browser-warning=true`}
                    target="_blank" rel="noopener noreferrer" className="resume-link">View PDF</a>
                </td>
                <td>
                  <button className="btn-undo" onClick={() => handleUndo(c, 'selected')} title="Move back to Pending">
                    ↩️ Undo
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    )
  );

  const renderRejectedSection = () => (
    rejected.length === 0 ? (
      <p className="empty-msg">No rejected candidates{selectedRoleId ? ' for this role' : ''}.</p>
    ) : (
      <table className="schedule-table">
        <thead>
          <tr>
            <th>Candidate ID</th><th>Name</th><th>Applied Role</th>
            <th>Rounds Completed</th><th>Avg Score</th><th>Verdict</th>
            <th>Resume</th>
          </tr>
        </thead>
        <tbody>
          {rejected.map(c => {
            const avg = getOverallAvg(c.interviews || []);
            const verdict = getVerdictLabel(avg);
            return (
              <tr key={c.candidate_id} className="rejected-row">
                <td>{c.candidate_id}</td>
                <td>{c.name}</td>
                <td>{getRoleName(c.applied_role_id) || c.applied_role}</td>
                <td>
                  {(c.interviews || []).length > 0
                    ? <span
                        className="round-pill round-pill-clickable"
                        onClick={() => openInterviewersModal(c)}
                        title="Click to see interviewers per round"
                      >
                        {(c.interviews || []).length} round(s) 👥
                      </span>
                    : <span className="no-rounds">None yet</span>}
                </td>
                <td>{avg !== null ? <strong>{avg.toFixed(2)} / 5</strong> : '—'}</td>
                <td>{verdict ? <span className={`verdict-tag ${verdict.cls}`}>{verdict.label}</span> : '—'}</td>
                <td>
                  <a href={`${BASE_URL}/get-resume/${c.candidate_id}?ngrok-skip-browser-warning=true`}
                    target="_blank" rel="noopener noreferrer" className="resume-link">View PDF</a>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    )
  );

  // ── Tab config ────────────────────────────────────────────────────────────────
  const TABS = [
    { key: 'pending',   icon: '📋', label: 'Pending Candidates',   count: tabCounts.pending,   render: renderPendingSection   },
    { key: 'scheduled', icon: '📅', label: 'Scheduled Interviews', count: tabCounts.scheduled, render: renderScheduledSection },
    { key: 'selected',  icon: '🏆', label: 'Selected Candidates',  count: tabCounts.selected,  render: renderSelectedSection  },
    { key: 'rejected',  icon: '❌', label: 'Rejected Candidates',  count: tabCounts.rejected,  render: renderRejectedSection  },
  ];

  const currentTab = TABS.find(t => t.key === activeTab) || TABS[0];
  const hasScheduledDateFilter = Boolean(scheduledFromDate || scheduledToDate);
  const activeTotal = resultTotalsByTab[activeTab] || 0;
  const firstShown = activeTotal === 0 ? 0 : ((activePage - 1) * PAGE_SIZE) + 1;
  const lastShown = activeTotal === 0 ? 0 : Math.min(activePage * PAGE_SIZE, activeTotal);

  return (
    <div className="schedule-page">

      {/* ── Toast notifications (top-right) ──────────────────────────────── */}
      <ToastHost toasts={toasts} onDismiss={dismissToast} />

      {/* ── Confirmation dialog ───────────────────────────────────────────── */}
      <ConfirmDialog
        config={confirmConfig}
        onConfirm={handleConfirmYes}
        onCancel={handleConfirmNo}
      />

      <div className="schedule-header">
        <h2>Schedule Interviews</h2>
        <p className="schedule-sub">Manage interview rounds and candidate pipeline</p>
      </div>

      <div className="filter-bar">
        <label>Filter by Role:</label>
        <select
          className="role-select"
          value={selectedRoleId}
          onChange={handleRoleFilterChange}
        >
          <option value="">— All Roles —</option>
          {openRoles.map(r => (
            <option key={r.role_id} value={r.role_id}>{r.role} ({r.role_id})</option>
          ))}
        </select>
      </div>

      <div className="schedule-tabs">
        {TABS.map(t => (
          <button
            key={t.key}
            className={`schedule-tab ${activeTab === t.key ? 'active' : ''}`}
            onClick={() => setActiveTab(t.key)}
          >
            <span className="schedule-tab-icon">{t.icon}</span>
            <span className="schedule-tab-label">{t.label}</span>
            <span className={`schedule-tab-count ${t.key === 'rejected' ? 'count-danger' : ''}`}>
              {t.count}
            </span>
          </button>
        ))}
      </div>

      <div className="schedule-filter-toolbar">
        <div className="schedule-search-wrap">
          <span className="schedule-search-icon">🔍</span>
          <input
            type="text"
            className="schedule-search-input"
            placeholder="Search by name or candidate ID…"
            value={searchQuery}
            onChange={e => setSearchQuery(e.target.value)}
          />
          {searchQuery && (
            <button
              type="button"
              className="schedule-search-clear"
              onClick={() => setSearchQuery('')}
              title="Clear search"
              aria-label="Clear search"
            >
              ✕
            </button>
          )}
        </div>

        {activeTab === 'scheduled' && (
          <div className={`schedule-date-filter ${hasScheduledDateFilter ? 'active' : ''}`}>
            <span className="schedule-date-filter-title">Interview date</span>

            <label className="schedule-date-field">
              <span>From date</span>
              <input
                type="date"
                value={scheduledFromDate}
                max={scheduledToDate || undefined}
                onChange={handleScheduledFromDateChange}
              />
            </label>

            <label className="schedule-date-field">
              <span>To date</span>
              <input
                type="date"
                value={scheduledToDate}
                min={scheduledFromDate || undefined}
                onChange={handleScheduledToDateChange}
              />
            </label>

            {hasScheduledDateFilter && (
              <button
                type="button"
                className="schedule-date-filter-clear"
                onClick={clearScheduledDateFilter}
                title="Clear date filter"
                aria-label="Clear date filter"
              >
                ✕
              </button>
            )}
          </div>
        )}
      </div>

      <section className={`section-card ${currentTab.key === 'selected' ? 'selected-section' : currentTab.key === 'rejected' ? 'rejected-section' : ''}`}>

        {candidatesLoading ? (
          <div className="schedule-loading">Loading candidates…</div>
        ) : (
          currentTab.render()
        )}

        {!candidatesLoading && activeTotal > 0 && (
          <div className="schedule-pagination">
            <div className="schedule-pagination-summary">
              Showing {firstShown}–{lastShown} of {activeTotal} {activeTab === 'scheduled' ? 'interviews' : 'candidates'}
            </div>

            <div className="schedule-pagination-controls">
              <button
                type="button"
                className="schedule-page-btn"
                disabled={activePage <= 1}
                onClick={() => setPageByTab(prev => ({
                  ...prev,
                  [activeTab]: Math.max(1, prev[activeTab] - 1),
                }))}
              >
                ← Previous
              </button>

              <span className="schedule-page-indicator">
                Page {activeTotalPages === 0 ? 0 : activePage} of {activeTotalPages}
              </span>

              <button
                type="button"
                className="schedule-page-btn"
                disabled={activeTotalPages === 0 || activePage >= activeTotalPages}
                onClick={() => setPageByTab(prev => ({
                  ...prev,
                  [activeTab]: Math.min(activeTotalPages, prev[activeTab] + 1),
                }))}
              >
                Next →
              </button>
            </div>
          </div>
        )}
      </section>

      {/* ── Modal: Schedule Next Round ────────────────────────────────────── */}
      {modal.open && modal.candidate && (
        <div className="modal-backdrop" onClick={closeModal}>
          <div className="modal-box" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <div>
                <h3>Schedule Round L{getNextRound(modal.candidate.interviews || [])}</h3>
                <p className="modal-sub">
                  <strong>{modal.candidate.name}</strong> &nbsp;·&nbsp;
                  {getRoleName(modal.candidate.applied_role_id) || modal.candidate.applied_role}
                </p>
              </div>
              <button className="modal-close" onClick={closeModal}>✕</button>
            </div>
            <div className="modal-body">
              <div className="field-group">
                <label>Interviewer Email *</label>
                <input type="email" placeholder="interviewer@company.com"
                  value={form.interviewer_email}
                  onChange={e => setForm({ ...form, interviewer_email: e.target.value })} />
                <small className="field-hint">Must match an existing Interviewer account email</small>
              </div>
              <div className="field-group">
                <label>Date &amp; Time *</label>
                <input type="datetime-local" value={form.scheduled_datetime}
                  min={new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16)}
                  onChange={e => setForm({ ...form, scheduled_datetime: e.target.value })} />
              </div>
              <div className="field-group">
                <label>Meeting Link *</label>
                <input type="url" placeholder="https://meet.google.com/xxx-xxxx-xxx"
                  value={form.meeting_link}
                  onChange={e => setForm({ ...form, meeting_link: e.target.value })} />
              </div>
              {statusMsg && <div className={`status-banner ${statusType}`}>{statusMsg}</div>}
            </div>
            <div className="modal-footer schedule-create-footer">
              <button className="btn-cancel" onClick={closeModal} disabled={submitting}>Cancel</button>

              <button
                type="button"
                className="btn-send-schedule-email"
                onClick={handleOpenScheduleEmail}
                disabled={submitting}
                title="Optional: open a pre-filled Gmail interview invitation"
              >
                📧 Send Email
              </button>

              <button className="btn-confirm" onClick={handleSchedule} disabled={submitting}>
                {submitting ? 'Scheduling...' : '📅 Confirm Schedule'}
              </button>
            </div>
          </div>
        </div>
      )}


      {/* ── Optional Gmail invitation dialog ─────────────────────────────── */}
      {emailDialogOpen && modal.candidate && (
        <div
          className="si-email-overlay"
          onClick={closeScheduleEmailDialog}
        >
          <div
            className="si-email-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="si-email-title"
            onClick={e => e.stopPropagation()}
          >
            <div className="si-email-header">
              <div>
                <span className="si-email-tag">Gmail Compose</span>
                <h3 id="si-email-title">Send Interview Invitation</h3>
                <p>
                  Review or edit the email details before opening Gmail.
                </p>
              </div>

              <button
                type="button"
                className="si-email-close"
                onClick={closeScheduleEmailDialog}
                aria-label="Close email dialog"
              >
                ✕
              </button>
            </div>

            <div className="si-email-body">
              {emailErrors.general && (
                <div className="si-email-general-error">
                  {emailErrors.general}
                </div>
              )}

              <div className="si-email-field">
                <label htmlFor="si-email-to">To Email *</label>
                <input
                  id="si-email-to"
                  type="email"
                  value={emailDraft.to}
                  onChange={e => handleEmailFieldChange('to', e.target.value)}
                  placeholder="candidate@example.com"
                  autoComplete="email"
                />
                {emailErrors.to && (
                  <span className="si-email-error">{emailErrors.to}</span>
                )}
              </div>

              <div className="si-email-field">
                <label htmlFor="si-email-subject">Subject *</label>
                <input
                  id="si-email-subject"
                  type="text"
                  value={emailDraft.subject}
                  onChange={e => handleEmailFieldChange('subject', e.target.value)}
                  placeholder="Interview Scheduled"
                />
                {emailErrors.subject && (
                  <span className="si-email-error">{emailErrors.subject}</span>
                )}
              </div>

              <div className="si-email-field">
                <label htmlFor="si-email-content">Message *</label>
                <textarea
                  id="si-email-content"
                  value={emailDraft.content}
                  onChange={e => handleEmailFieldChange('content', e.target.value)}
                  placeholder="Write the interview invitation..."
                  rows={10}
                />
                {emailErrors.content && (
                  <span className="si-email-error">{emailErrors.content}</span>
                )}
              </div>

              <div className="si-email-note">
                Gmail will open in a new browser tab with To, Subject and Message
                pre-filled. Sending this email does not schedule the interview;
                return here and use Confirm Schedule to save the interview.
              </div>
            </div>

            <div className="si-email-footer">
              <button
                type="button"
                className="si-email-btn si-email-btn--cancel"
                onClick={closeScheduleEmailDialog}
              >
                Cancel
              </button>

              <button
                type="button"
                className="si-email-btn si-email-btn--send"
                onClick={handleOpenGmailCompose}
              >
                📧 Send Email
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Modal: Edit Schedule ──────────────────────────────────────────── */}
      {editModal.open && editModal.candidate && (
        <div className="modal-backdrop" onClick={closeEditModal}>
          <div className="modal-box" onClick={e => e.stopPropagation()}>
            <div className="modal-header">
              <div>
                <h3>✏️ Edit Schedule</h3>
                <p className="modal-sub">
                  <strong>{editModal.candidate.name}</strong> &nbsp;·&nbsp;
                  {getRoleName(editModal.candidate.applied_role_id) || editModal.candidate.applied_role}
                </p>
              </div>
              <button className="modal-close" onClick={closeEditModal}>✕</button>
            </div>
            <div className="modal-body">
              <div className="field-group">
                <label>Interviewer Email *</label>
                <input type="email" placeholder="interviewer@company.com"
                  value={editForm.interviewer_email}
                  onChange={e => setEditForm({ ...editForm, interviewer_email: e.target.value })} />
                <small className="field-hint">Must match an existing Interviewer account email</small>
              </div>
              <div className="field-group">
                <label>Date &amp; Time *</label>
                <input type="datetime-local" value={editForm.scheduled_datetime}
                  min={new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16)}
                  onChange={e => setEditForm({ ...editForm, scheduled_datetime: e.target.value })} />
              </div>
              <div className="field-group">
                <label>Meeting Link *</label>
                <input type="url" placeholder="https://meet.google.com/xxx-xxxx-xxx"
                  value={editForm.meeting_link}
                  onChange={e => setEditForm({ ...editForm, meeting_link: e.target.value })} />
              </div>
              {statusMsg && <div className={`status-banner ${statusType}`}>{statusMsg}</div>}
            </div>
            <div className="modal-footer">
              <button className="btn-cancel" onClick={closeEditModal} disabled={submitting}>Cancel</button>
              <button className="btn-confirm" onClick={handleEditSchedule} disabled={submitting}>
                {submitting ? 'Updating...' : '✏️ Update Schedule'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Modal: Select Candidate ───────────────────────────────────────── */}
      {selectModal.open && selectModal.candidate && (() => {
        const c          = selectModal.candidate;
        const interviews = [...(c.interviews || [])].sort((a, b) => a.round - b.round);
        const overall    = getOverallAvg(c.interviews || []);
        const verdict    = getVerdictLabel(overall);
        return (
          <div className="modal-backdrop" onClick={closeSelectModal}>
            <div className="modal-box modal-box-wide" onClick={e => e.stopPropagation()}>
              <div className="modal-header">
                <div>
                  <h3>Interview Summary — {c.name}</h3>
                  <p className="modal-sub">
                    {getRoleName(c.applied_role_id) || c.applied_role}
                    &nbsp;·&nbsp;
                    <span style={{ fontSize: '0.8rem', color: '#888' }}>{c.candidate_id}</span>
                  </p>
                </div>
                <button className="modal-close" onClick={closeSelectModal}>✕</button>
              </div>
              <div className="modal-body">
                <div className="select-rounds-table-wrap">
                  <table className="select-rounds-table">
                    <thead>
                      <tr>
                        <th>Round</th>
                        <th>Communication</th>
                        <th>Domain Knowledge</th>
                        <th>Problem Solving</th>
                        <th>Round Avg</th>
                        <th>Comments</th>
                      </tr>
                    </thead>
                    <tbody>
                      {interviews.map((iv, idx) => {
                        const roundAvg = getRoundAvg(c.interviews, iv.round);
                        return (
                          <tr key={idx}>
                            <td><span className="round-pill">L{iv.round}</span></td>
                            <td>{iv.ratings?.communication ?? '—'}</td>
                            <td>{iv.ratings?.domain_knowledge ?? '—'}</td>
                            <td>{iv.ratings?.problem_solving ?? '—'}</td>
                            <td>
                              <strong className={roundAvg !== null && roundAvg >= 3 ? 'score-pass' : 'score-fail'}>
                                {roundAvg !== null ? roundAvg.toFixed(2) : '—'}
                              </strong>
                            </td>
                            <td className="select-comments-cell">
                              <div className="select-comment-scroll">
                                {iv.comments || '—'}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <div className="select-summary">
                  <div className="select-overall">
                    <span className="select-overall-label">Overall Average:</span>
                    <strong className={`select-overall-score ${overall >= 3 ? 'score-pass' : 'score-fail'}`}>
                      {overall !== null ? overall.toFixed(2) : '—'} / 5
                    </strong>
                  </div>
                  {verdict && <span className={`verdict-tag ${verdict.cls}`}>{verdict.label}</span>}
                </div>
              </div>
              <div className="modal-footer">
                <button className="btn-cancel" onClick={closeSelectModal}>Cancel</button>
                <button className="btn-confirm btn-select-confirm" onClick={handleSelectCandidate}>
                  🏆 Select Candidate
                </button>
              </div>
            </div>
          </div>
        );
      })()}

      {/* ── Modal: Interviewers per Round ─────────────────────────────────── */}
      {interviewersModal.open && interviewersModal.candidate && (() => {
        const c = interviewersModal.candidate;
        const interviews = [...(c.interviews || [])].sort((a, b) => a.round - b.round);
        return (
          <div className="modal-backdrop" onClick={closeInterviewersModal}>
            <div className="modal-box" onClick={e => e.stopPropagation()}>
              <div className="modal-header">
                <div>
                  <h3>👥 Interviewers — {c.name}</h3>
                  <p className="modal-sub">
                    {getRoleName(c.applied_role_id) || c.applied_role}
                    &nbsp;·&nbsp;
                    <span style={{ fontSize: '0.8rem', color: '#888' }}>{c.candidate_id}</span>
                  </p>
                </div>
                <button className="modal-close" onClick={closeInterviewersModal}>✕</button>
              </div>
              <div className="modal-body">
                {interviews.length === 0 ? (
                  <p style={{ color: '#888', textAlign: 'center' }}>No interviews completed yet.</p>
                ) : (
                  <table className="select-rounds-table">
                    <thead>
                      <tr>
                        <th>Round</th>
                        <th>Interviewer ID</th>
                        <th>Round Avg</th>
                        <th>Date</th>
                      </tr>
                    </thead>
                    <tbody>
                      {interviews.map((iv, idx) => {
                        const roundAvg = getRoundAvg(c.interviews, iv.round);
                        const dt = iv.datetime
                          ? new Date(iv.datetime).toLocaleDateString('en-IN', {
                              day: '2-digit', month: 'short', year: 'numeric'
                            })
                          : '—';
                        return (
                          <tr key={idx}>
                            <td><span className="round-pill">L{iv.round}</span></td>
                            <td>
                              <span style={{ fontFamily: 'monospace', fontSize: '0.85rem' }}>
                                {iv.interviewer_id || '—'}
                              </span>
                            </td>
                            <td>
                              <strong className={roundAvg !== null && Math.round(roundAvg * 100) / 100 >= 3 ? 'score-pass' : 'score-fail'}>
                                {roundAvg !== null ? roundAvg.toFixed(2) : '—'}
                              </strong>
                            </td>
                            <td style={{ fontSize: '0.85rem', color: '#555' }}>{dt}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>
              <div className="modal-footer">
                <button className="btn-cancel" onClick={closeInterviewersModal}>Close</button>
              </div>
            </div>
          </div>
        );
      })()}

    </div>
  );
}
