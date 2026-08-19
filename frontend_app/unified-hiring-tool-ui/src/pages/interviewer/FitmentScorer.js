// src/pages/interviewer/FitmentScorer.js
import React, { useEffect, useState } from 'react';
import { ToastHost, useToast } from '../../components/Toast';
import axios from 'axios';
import './FitmentScorer.css';
import ResumeViewer from '../../components/ResumeViewer';
import FitmentViewer from '../../components/FitmentViewer';
import {
  API_HEADERS,
  BASE_URL,
  calculateFitment,
  formatCooldownMessage,
  getApiErrorDetail,
  getCachedFitment,
  isCurrentFitmentResult,
  isStaleFitmentResult,
} from '../../services/api';

const PAGE_SIZE = 20;
const SEARCH_DEBOUNCE_MS = 350;

const isCompleted = (candidate) => {
  if (candidate.interview_completed === true) return true;
  if (candidate.interview_completed === false) return false;
  const hasFeedback = Array.isArray(candidate.interviews) && candidate.interviews.length > 0;
  return hasFeedback && candidate.status !== 'Scheduled';
};

function ScoreBadge({ score, jdStale, legacyStale }) {
  if (legacyStale) return <span className="badge badge-unscored">Needs re-score</span>;
  if (score === null || score === undefined) return <span className="badge badge-unscored">Not scored</span>;

  const title = jdStale
    ? '* This fitment score was calculated using the previous job description. Re-score to update it.'
    : undefined;
  const text = `${score.toFixed(1)}%${jdStale ? '*' : ''}`;
  const cls = score >= 75 ? 'badge-high' : score >= 50 ? 'badge-mid' : 'badge-low';
  return <span className={`badge ${cls}`} title={title}>{text}</span>;
}

function StatusPill({ completed }) {
  return completed
    ? <span className="fs-status fs-status--done">✓ Completed</span>
    : <span className="fs-status fs-status--pending">● Pending</span>;
}

function FitmentScorer() {
  const storedUser = JSON.parse(localStorage.getItem('user') || '{}');
  const interviewerEmail = storedUser.email || '';

  const [roles, setRoles] = useState([]);
  const [rolesLoading, setRolesLoading] = useState(true);
  const [candidates, setCandidates] = useState([]);
  const [candidatesLoading, setCandidatesLoading] = useState(false);

  const [selectedRoleId, setSelectedRoleId] = useState('');
  const [selectedRoleName, setSelectedRoleName] = useState('');

  const [activeTab, setActiveTab] = useState('pending');
  const [pageByTab, setPageByTab] = useState({ pending: 1, completed: 1 });
  const [totalPagesByTab, setTotalPagesByTab] = useState({ pending: 0, completed: 0 });
  const [tabCounts, setTabCounts] = useState({ pending: 0, completed: 0 });
  const [matchingTotal, setMatchingTotal] = useState(0);

  const [searchQuery, setSearchQuery] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');

  const [processingId, setProcessingId] = useState(null);
  const [resumeModal, setResumeModal] = useState({ open: false, candidateId: '', fileName: '' });
  const [fitmentModal, setFitmentModal] = useState({ open: false, data: null, loading: false, candidateName: '' });
  const [hrMap, setHrMap] = useState({});

  const activePage = pageByTab[activeTab] || 1;
  const activeTotalPages = totalPagesByTab[activeTab] || 0;
  const { toasts, showToast, dismissToast } = useToast();

  useEffect(() => {
    axios.get(`${BASE_URL}/get-users/`, API_HEADERS)
      .then(response => {
        const map = {};
        (response.data || []).forEach(user => {
          if (user.role === 'HR') map[user.user_id] = user.name;
        });
        setHrMap(map);
      })
      .catch(() => {});
  }, []);

  // Load only distinct assigned roles instead of downloading every candidate.
  useEffect(() => {
    if (!interviewerEmail) {
      setRoles([]);
      setRolesLoading(false);
      return;
    }

    setRolesLoading(true);
    axios.get(`${BASE_URL}/interviewer/fitment-roles/`, {
      ...API_HEADERS,
      params: { email: interviewerEmail },
    })
      .then(response => {
        setRoles(Array.isArray(response.data) ? response.data : []);
      })
      .catch(error => {
        console.error('Failed to fetch assigned roles:', error);
        showToast('Could not load your assigned roles.', 'error');
      })
      .finally(() => setRolesLoading(false));
  }, [interviewerEmail, showToast]);

  // Debounce server-side search. Search always starts from page 1 of both tabs.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchQuery.trim());
      setPageByTab({ pending: 1, completed: 1 });
    }, SEARCH_DEBOUNCE_MS);

    return () => window.clearTimeout(timer);
  }, [searchQuery]);

  // Fetch only the active role + active tab + active page.
  useEffect(() => {
    if (!interviewerEmail || !selectedRoleId) {
      setCandidates([]);
      setMatchingTotal(0);
      setTabCounts({ pending: 0, completed: 0 });
      setTotalPagesByTab({ pending: 0, completed: 0 });
      return;
    }

    let cancelled = false;
    setCandidatesLoading(true);

    axios.get(`${BASE_URL}/interviewer/fitment-candidates/`, {
      ...API_HEADERS,
      params: {
        email: interviewerEmail,
        role_id: selectedRoleId,
        tab: activeTab,
        page: activePage,
        page_size: PAGE_SIZE,
        search: debouncedSearch,
      },
    })
      .then(response => {
        if (cancelled) return;

        const data = response.data || {};
        setCandidates(Array.isArray(data.items) ? data.items : []);
        setMatchingTotal(Number(data.total) || 0);
        setTabCounts({
          pending: Number(data.counts?.pending) || 0,
          completed: Number(data.counts?.completed) || 0,
        });

        const returnedPage = Number(data.page) || 1;
        const returnedTotalPages = Number(data.total_pages) || 0;

        setPageByTab(previous => (
          previous[activeTab] === returnedPage
            ? previous
            : { ...previous, [activeTab]: returnedPage }
        ));

        setTotalPagesByTab(previous => ({
          ...previous,
          [activeTab]: returnedTotalPages,
        }));
      })
      .catch(error => {
        if (cancelled) return;
        console.error('Failed to fetch fitment candidates:', error);
        setCandidates([]);
        setMatchingTotal(0);
        showToast('Could not load candidates for this role.', 'error');
      })
      .finally(() => {
        if (!cancelled) setCandidatesLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [
    interviewerEmail,
    selectedRoleId,
    activeTab,
    activePage,
    debouncedSearch,
    showToast,
  ]);

  const updateCandidateResult = (candidateId, result) => {
    setCandidates(previous => previous.map(candidate => (
      candidate.candidate_id === candidateId
        ? { ...candidate, results: result }
        : candidate
    )));
  };

  const openCachedFitment = async (candidate) => {
    setFitmentModal({ open: true, data: null, loading: true, candidateName: candidate.name });
    try {
      const response = await getCachedFitment(candidate.candidate_id);
      if (response.data?.status === 'unscored') {
        setFitmentModal({ open: false, data: null, loading: false, candidateName: '' });
        showToast('Fitment has not been calculated yet.', 'error');
        return;
      }
      setFitmentModal({ open: true, data: response.data, loading: false, candidateName: candidate.name });
    } catch (error) {
      const detail = getApiErrorDetail(error, 'Could not load fitment result.');
      setFitmentModal({ open: false, data: null, loading: false, candidateName: '' });
      showToast(detail.message, 'error');
    }
  };

  const runFitment = async (candidate) => {
    setProcessingId(candidate.candidate_id);
    setFitmentModal({ open: true, data: null, loading: true, candidateName: candidate.name });
    try {
      const response = await calculateFitment(candidate.candidate_id);
      updateCandidateResult(candidate.candidate_id, response.data);
      setFitmentModal({ open: true, data: response.data, loading: false, candidateName: candidate.name });
      showToast(`Fitment completed for ${candidate.name}: ${response.data.fitment_score.toFixed(1)}%`);
    } catch (error) {
      const detail = getApiErrorDetail(error, 'Fitment calculation failed.');
      const message = detail.code === 'FITMENT_COOLDOWN'
        ? formatCooldownMessage(detail.retryAfterSeconds)
        : detail.message;
      setFitmentModal({ open: false, data: null, loading: false, candidateName: '' });
      showToast(message, 'error');
    } finally {
      setProcessingId(null);
    }
  };

  const handleRoleChange = (event) => {
    const roleId = event.target.value;
    setSelectedRoleId(roleId);
    setSelectedRoleName(roles.find(role => String(role.role_id) === String(roleId))?.role || '');
    setSearchQuery('');
    setDebouncedSearch('');
    setCandidates([]);
    setMatchingTotal(0);
    setTabCounts({ pending: 0, completed: 0 });
    setPageByTab({ pending: 1, completed: 1 });
    setTotalPagesByTab({ pending: 0, completed: 0 });
  };

  const handleTabChange = (tab) => {
    setActiveTab(tab);
  };

  const firstShown = matchingTotal === 0 ? 0 : ((activePage - 1) * PAGE_SIZE) + 1;
  const lastShown = matchingTotal === 0 ? 0 : Math.min(activePage * PAGE_SIZE, matchingTotal);

  return (
    <div className="fitment-page">
      <div className="page-header">
        <div>
          <h2 className="page-title">Fitment Scorer</h2>
          <p className="page-subtitle">New candidates are scored automatically when added. Re-score remains available when needed.</p>
        </div>
      </div>

      <div className="role-selector-wrap">
        <label className="selector-label">Select Role</label>
        {rolesLoading ? <div className="inline-spinner" /> : (
          <select className="dropdown" onChange={handleRoleChange} value={selectedRoleId}>
            <option value="">— Choose a role —</option>
            {roles.map(role => <option key={role.role_id} value={role.role_id}>{role.role}</option>)}
          </select>
        )}
      </div>

      {selectedRoleName && (
        <div className="table-section">
          <div className="table-header-row">
            <h3 className="section-title">Candidates for <span className="role-highlight">{selectedRoleName}</span></h3>
          </div>

          <div className="fs-tabs">
            <button
              className={`fs-tab ${activeTab === 'pending' ? 'active' : ''}`}
              onClick={() => handleTabChange('pending')}
            >
              Pending Interview <span className="fs-tab-count">{tabCounts.pending}</span>
            </button>
            <button
              className={`fs-tab ${activeTab === 'completed' ? 'active' : ''}`}
              onClick={() => handleTabChange('completed')}
            >
              Completed Interview <span className="fs-tab-count">{tabCounts.completed}</span>
            </button>
          </div>

          <div className="fs-toolbar">
            <div className="fs-search-wrap">
              <span className="fs-search-icon">🔍</span>
              <input
                type="text"
                className="fs-search-input"
                placeholder="Search by name or candidate ID…"
                value={searchQuery}
                onChange={event => setSearchQuery(event.target.value)}
              />
              {searchQuery && <button className="fs-search-clear" onClick={() => setSearchQuery('')}>✕</button>}
            </div>
            <span className="candidate-count">
              {matchingTotal} candidate{matchingTotal === 1 ? '' : 's'}
            </span>
          </div>

          {candidatesLoading ? (
            <div className="loading-state">
              <div className="inline-spinner large" />
              <p>Loading candidates…</p>
            </div>
          ) : candidates.length === 0 ? (
            <div className="empty-state">
              <span className="empty-icon">🔍</span>
              <p>No candidates found.</p>
            </div>
          ) : (
            <>
              <table className="candidate-table">
                <thead>
                  <tr>
                    <th>Candidate ID</th><th>Name</th><th>Assigned By (HR)</th><th>Scheduled Date</th>
                    <th>Interview Status</th><th>Resume</th><th>Fitment Score</th><th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {candidates.map(candidate => {
                    const current = isCurrentFitmentResult(candidate.results);
                    const jdStale = isStaleFitmentResult(candidate.results);
                    const legacyStale = Boolean(candidate.results) && !current;
                    const score = current ? candidate.results.fitment_score : null;
                    const isProcessing = processingId === candidate.candidate_id;
                    const completed = isCompleted(candidate);
                    const lastRound = [...(candidate.interviews || [])].sort((a, b) => b.round - a.round)[0];
                    const hrName = candidate.interview_details?.scheduled_by_hr_name
                      || candidate.last_interview_info?.scheduled_by_hr_name
                      || lastRound?.scheduled_by_hr_name
                      || hrMap[candidate.hr_id]
                      || candidate.hr_id
                      || '—';
                    const rawDate = candidate.interview_details?.scheduled_datetime
                      || candidate.interview_details?.scheduled_date
                      || candidate.last_interview_info?.scheduled_datetime
                      || lastRound?.scheduled_datetime
                      || lastRound?.datetime;
                    const scheduledDate = rawDate
                      ? new Date(rawDate).toLocaleString('en-IN', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })
                      : '—';

                    return (
                      <tr key={candidate.candidate_id}>
                        <td className="id-cell">{candidate.candidate_id}</td>
                        <td className="name-cell">{candidate.name}</td>
                        <td><span className="hr-tag">👤 {hrName}</span></td>
                        <td>{scheduledDate}</td>
                        <td><StatusPill completed={completed} /></td>
                        <td>
                          <button
                            className="btn-resume"
                            onClick={() => setResumeModal({
                              open: true,
                              candidateId: candidate.candidate_id,
                              fileName: candidate.file_name,
                            })}
                          >
                            📄 View PDF
                          </button>
                        </td>
                        <td>
                          {isProcessing
                            ? <div className="inline-spinner" />
                            : <ScoreBadge score={score} jdStale={jdStale} legacyStale={legacyStale} />}
                        </td>
                        <td className="actions-cell">
                          {current && (
                            <button
                              className="btn-fitment"
                              disabled={isProcessing}
                              onClick={() => openCachedFitment(candidate)}
                            >
                              View Fitment
                            </button>
                          )}
                          <button
                            className="btn-rescore"
                            disabled={isProcessing}
                            onClick={() => runFitment(candidate)}
                          >
                            {current ? '↺ Re-score' : 'Calculate Fitment'}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>

              <div className="fs-pagination">
                <div className="fs-pagination-summary">
                  Showing {firstShown}–{lastShown} of {matchingTotal} candidates
                </div>

                <div className="fs-pagination-controls">
                  <button
                    type="button"
                    className="fs-page-btn"
                    disabled={activePage <= 1 || candidatesLoading}
                    onClick={() => setPageByTab(previous => ({
                      ...previous,
                      [activeTab]: Math.max(1, previous[activeTab] - 1),
                    }))}
                  >
                    ← Previous
                  </button>

                  <span className="fs-page-indicator">
                    Page {activeTotalPages === 0 ? 0 : activePage} of {activeTotalPages}
                  </span>

                  <button
                    type="button"
                    className="fs-page-btn"
                    disabled={activeTotalPages === 0 || activePage >= activeTotalPages || candidatesLoading}
                    onClick={() => setPageByTab(previous => ({
                      ...previous,
                      [activeTab]: Math.min(activeTotalPages, previous[activeTab] + 1),
                    }))}
                  >
                    Next →
                  </button>
                </div>
              </div>
            </>
          )}
        </div>
      )}

      {resumeModal.open && (
        <ResumeViewer
          candidateId={resumeModal.candidateId}
          fileName={resumeModal.fileName}
          onClose={() => setResumeModal({ open: false, candidateId: '', fileName: '' })}
        />
      )}

      {fitmentModal.open && (
        <FitmentViewer
          fitmentData={fitmentModal.data}
          loading={fitmentModal.loading}
          candidateName={fitmentModal.candidateName}
          onClose={() => setFitmentModal({ open: false, data: null, loading: false, candidateName: '' })}
        />
      )}

      <ToastHost toasts={toasts} onDismiss={dismissToast} />
    </div>
  );
}

export default FitmentScorer;
