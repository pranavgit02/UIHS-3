// src/pages/hr/HrFitmentScorer.js
import React, { useEffect, useState } from 'react';
import { ToastHost, useToast } from '../../components/Toast';
import axios from 'axios';
import './HrFitmentScorer.css';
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

function getPipelineStatus(candidate) {
  if (candidate.candidate_joined) return { label: 'Joined', cls: 'status-joined' };
  if (candidate.candidate_not_joined) return { label: 'Not Joined', cls: 'status-not-joined' };
  if (candidate.candidate_selected) return { label: 'Selected', cls: 'status-selected' };
  if (candidate.candidate_rejected) return { label: 'Interview Rejected', cls: 'status-rejected' };
  if (candidate.status === 'Scheduled') return { label: 'Scheduled', cls: 'status-scheduled' };
  if ((candidate.ats_score ?? 100) < 30 && !candidate.manual_override) {
    return { label: 'ATS Rejected', cls: 'status-ats' };
  }
  return { label: 'Pending', cls: 'status-pending' };
}

function ScoreBadge({ score, jdStale, legacyStale }) {
  if (legacyStale) return <span className="hrf-badge hrf-badge-unscored">Needs re-score</span>;
  if (score === null || score === undefined) {
    return <span className="hrf-badge hrf-badge-unscored">Not scored</span>;
  }

  const title = jdStale
    ? '* This fitment score was calculated using the previous job description. Re-score to update it.'
    : undefined;
  const text = `${score.toFixed(1)}%${jdStale ? '*' : ''}`;
  const cls = score >= 75
    ? 'hrf-badge-high'
    : score >= 50
      ? 'hrf-badge-mid'
      : 'hrf-badge-low';

  return <span className={`hrf-badge ${cls}`} title={title}>{text}</span>;
}

function HrFitmentScorer() {
  const PAGE_SIZE = 20;

  const [roles, setRoles] = useState([]);
  const [candidates, setCandidates] = useState([]);
  const [selectedRoleId, setSelectedRoleId] = useState('');
  const [selectedRoleName, setSelectedRoleName] = useState('');
  const [rolesLoading, setRolesLoading] = useState(true);
  const [candidatesLoading, setCandidatesLoading] = useState(false);
  const [processingId, setProcessingId] = useState(null);
  const [searchTerm, setSearchTerm] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [currentPage, setCurrentPage] = useState(1);
  const [totalCandidates, setTotalCandidates] = useState(0);
  const [totalPages, setTotalPages] = useState(0);
  const [resumeModal, setResumeModal] = useState({ open: false, candidateId: '', fileName: '' });
  const [fitmentModal, setFitmentModal] = useState({ open: false, data: null, loading: false, candidateName: '' });
  const { toasts, showToast, dismissToast } = useToast();

  const loadRoles = async () => {
    try {
      const response = await axios.get(`${BASE_URL}/get-roles/`, API_HEADERS);
      setRoles(Array.isArray(response.data) ? response.data : []);
    } catch (error) {
      console.error('Failed to load fitment roles:', error);
      showToast('Could not load roles.', 'error');
    } finally {
      setRolesLoading(false);
    }
  };

  useEffect(() => { loadRoles(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchTerm.trim());
      setCurrentPage(1);
    }, 350);

    return () => window.clearTimeout(timer);
  }, [searchTerm]);

  useEffect(() => {
    if (!selectedRoleId) {
      setCandidates([]);
      setTotalCandidates(0);
      setTotalPages(0);
      return undefined;
    }

    let cancelled = false;

    const loadCandidates = async () => {
      setCandidatesLoading(true);
      try {
        const params = {
          role_id: selectedRoleId,
          page: currentPage,
          page_size: PAGE_SIZE,
          search: debouncedSearch,
        };

        const response = await axios.get(
          `${BASE_URL}/hr/fitment-candidates/`,
          { ...API_HEADERS, params }
        );

        if (cancelled) return;

        const data = response.data || {};
        setCandidates(Array.isArray(data.items) ? data.items : []);
        setTotalCandidates(Number(data.total) || 0);
        setTotalPages(Number(data.total_pages) || 0);

        const returnedPage = Number(data.page) || 1;
        if (returnedPage !== currentPage) {
          setCurrentPage(returnedPage);
        }
      } catch (error) {
        if (cancelled) return;
        console.error('Failed to load paginated fitment candidates:', error);
        setCandidates([]);
        setTotalCandidates(0);
        setTotalPages(0);
        showToast('Could not load candidates.', 'error');
      } finally {
        if (!cancelled) setCandidatesLoading(false);
      }
    };

    loadCandidates();
    return () => { cancelled = true; };
  }, [selectedRoleId, currentPage, debouncedSearch]); // eslint-disable-line react-hooks/exhaustive-deps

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
        showToast('Fitment has not been calculated yet. Use Calculate Fitment.', 'error');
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
    setSelectedRoleName(
      roles.find(role => String(role.role_id) === String(roleId))?.role || ''
    );
    setSearchTerm('');
    setDebouncedSearch('');
    setCurrentPage(1);
    setCandidates([]);
    setTotalCandidates(0);
    setTotalPages(0);
  };

  const firstShown = totalCandidates === 0 ? 0 : ((currentPage - 1) * PAGE_SIZE) + 1;
  const lastShown = totalCandidates === 0
    ? 0
    : Math.min(currentPage * PAGE_SIZE, totalCandidates);

  return (
    <div className="hrf-page">
      <ToastHost toasts={toasts} onDismiss={dismissToast} />

      <div className="hrf-header">
        <h2 className="hrf-title">Fitment Scorer</h2>
        <p className="hrf-subtitle">New candidates are scored automatically when added. Use Re-score to refresh a result.</p>
      </div>

      <div className="hrf-controls">
        <div className="hrf-selector-wrap">
          <label className="hrf-label">Select Role</label>
          {rolesLoading ? <div className="hrf-spinner" /> : (
            <select className="hrf-dropdown" onChange={handleRoleChange} value={selectedRoleId}>
              <option value="">— Choose a role —</option>
              {roles.map(role => (
                <option key={role.role_id} value={role.role_id}>{role.role} ({role.role_id})</option>
              ))}
            </select>
          )}
        </div>

        {selectedRoleName && (
          <div className="hrf-search-wrap">
            <input
              className="hrf-search"
              type="text"
              placeholder="Search by name or ID…"
              value={searchTerm}
              onChange={event => setSearchTerm(event.target.value)}
            />
          </div>
        )}
      </div>

      {selectedRoleName && (
        <div className="hrf-table-section">
          <div className="hrf-table-header-row">
            <h3 className="hrf-section-title">
              Candidates for <span className="hrf-role-hl">{selectedRoleName}</span>
            </h3>
            <span className="hrf-count">{totalCandidates} candidate{totalCandidates === 1 ? '' : 's'}</span>
          </div>

          {candidatesLoading ? (
            <div className="hrf-loading-state">
              <div className="hrf-spinner hrf-spinner-lg" />
              <p>Loading candidates…</p>
            </div>
          ) : candidates.length === 0 ? (
            <div className="hrf-empty-state"><span className="hrf-empty-icon">🔍</span><p>No candidates found.</p></div>
          ) : (
            <>
            <div className="hrf-table-wrap">
              <table className="hrf-table">
                <thead>
                  <tr>
                    <th>Candidate ID</th><th>Name</th><th>Pipeline Status</th><th>ATS Score</th>
                    <th>Resume</th><th>Fitment Score</th><th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {candidates.map(candidate => {
                    const current = isCurrentFitmentResult(candidate.results);
                    const jdStale = isStaleFitmentResult(candidate.results);
                    const legacyStale = Boolean(candidate.results) && !current;
                    const score = current ? candidate.results.fitment_score : null;
                    const isProcessing = processingId === candidate.candidate_id;
                    const status = getPipelineStatus(candidate);
                    return (
                      <tr key={candidate.candidate_id}>
                        <td className="hrf-id-cell">{candidate.candidate_id}</td>
                        <td className="hrf-name-cell">{candidate.name}</td>
                        <td><span className={`hrf-status-badge ${status.cls}`}>{status.label}</span></td>
                        <td>
                          {typeof candidate.ats_score === 'number'
                            ? <span className={`hrf-ats-pill ${candidate.ats_score >= 30 ? 'ats-ok' : 'ats-low'}`}>{candidate.ats_score.toFixed(1)}%</span>
                            : '—'}
                        </td>
                        <td>
                          <button className="hrf-btn-resume" onClick={() => setResumeModal({ open: true, candidateId: candidate.candidate_id, fileName: candidate.file_name })}>
                            📄 View PDF
                          </button>
                        </td>
                        <td>{isProcessing ? <div className="hrf-spinner" /> : <ScoreBadge score={score} jdStale={jdStale} legacyStale={legacyStale} />}</td>
                        <td className="hrf-actions-cell">
                          {current && (
                            <button className="hrf-btn-fitment" disabled={isProcessing} onClick={() => openCachedFitment(candidate)}>
                              View Fitment
                            </button>
                          )}
                          <button className="hrf-btn-rescore" disabled={isProcessing} onClick={() => runFitment(candidate)}>
                            {current ? '↺ Re-score' : 'Calculate Fitment'}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="hrf-pagination">
              <div className="hrf-pagination-summary">
                Showing {firstShown}–{lastShown} of {totalCandidates} candidates
              </div>

              <div className="hrf-pagination-controls">
                <button
                  type="button"
                  className="hrf-page-btn"
                  disabled={currentPage <= 1 || candidatesLoading}
                  onClick={() => setCurrentPage(page => Math.max(1, page - 1))}
                >
                  ← Previous
                </button>

                <span className="hrf-page-indicator">
                  Page {totalPages === 0 ? 0 : currentPage} of {totalPages}
                </span>

                <button
                  type="button"
                  className="hrf-page-btn"
                  disabled={totalPages === 0 || currentPage >= totalPages || candidatesLoading}
                  onClick={() => setCurrentPage(page => Math.min(totalPages, page + 1))}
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
    </div>
  );
}

export default HrFitmentScorer;
