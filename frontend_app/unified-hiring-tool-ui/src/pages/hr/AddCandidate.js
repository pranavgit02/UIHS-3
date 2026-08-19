// src/pages/hr/AddCandidate.js

import React, { useState, useEffect, useRef } from 'react';
import axios from 'axios';
import { useNavigate } from 'react-router-dom';
import './AddCandidate.css';
import { FaCheckCircle } from 'react-icons/fa';
import { getApiErrorDetail } from '../../services/api';

const BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000';


function DuplicateCandidateDialog({ candidate, onCancel, onViewCandidate }) {
  if (!candidate) return null;

  return (
    <div className="ac-duplicate-overlay">
      <div
        className="ac-duplicate-box"
        role="dialog"
        aria-modal="true"
        aria-labelledby="ac-duplicate-title"
      >
        <div className="ac-duplicate-icon">⚠️</div>
        <h3 id="ac-duplicate-title" className="ac-duplicate-title">
          Candidate already exists
        </h3>

        <p className="ac-duplicate-message">
          The uploaded resume has the exact same content as an existing candidate.
          No new candidate record was created.
        </p>

        <div className="ac-duplicate-details">
          <div><span>Name</span><strong>{candidate.name || '—'}</strong></div>
          <div><span>Candidate ID</span><strong>{candidate.candidate_id || '—'}</strong></div>
          <div><span>Role</span><strong>{candidate.applied_role || '—'}</strong></div>
          <div><span>Added by</span><strong>{candidate.added_by_name || '—'}</strong></div>
        </div>

        <div className="ac-duplicate-actions">
          <button
            type="button"
            className="ac-duplicate-btn ac-duplicate-btn--cancel"
            onClick={onCancel}
          >
            Cancel
          </button>
          <button
            type="button"
            className="ac-duplicate-btn ac-duplicate-btn--view"
            onClick={onViewCandidate}
          >
            View Candidate
          </button>
        </div>
      </div>
      </div>
  );
}



function RoleMatchDialog({
  open,
  loading,
  error,
  matches,
  rolesChecked,
  onClose,
  onUseRole,
}) {
  if (!open) return null;

  return (
    <div className="ac-role-match-overlay">
      <div
        className="ac-role-match-box"
        role="dialog"
        aria-modal="true"
        aria-labelledby="ac-role-match-title"
      >
        <div className="ac-role-match-header">
          <div>
            <h3 id="ac-role-match-title" className="ac-role-match-title">
              Best Matching Roles
            </h3>
            <p className="ac-role-match-subtitle">
              ATS comparison against all currently open roles.
            </p>
          </div>

          <button
            type="button"
            className="ac-role-match-close"
            onClick={onClose}
            aria-label="Close role matches"
            disabled={loading}
          >
            ×
          </button>
        </div>

        <div className="ac-role-match-body">
          {loading && (
            <div className="ac-role-match-loading">
              <div className="ac-role-match-spinner" />
              <strong>Finding the best role matches…</strong>
              <span>Comparing the uploaded resume with open role JDs.</span>
            </div>
          )}

          {!loading && error && (
            <div className="ac-role-match-error">
              {error}
            </div>
          )}

          {!loading && !error && matches.length === 0 && (
            <div className="ac-role-match-empty">
              No open roles are currently available to compare.
            </div>
          )}

          {!loading && !error && matches.length > 0 && (
            <>
              <div className="ac-role-match-summary">
                Showing the top {matches.length} of {rolesChecked} open role
                {rolesChecked === 1 ? '' : 's'} checked.
              </div>

              <div className="ac-role-match-list">
                {matches.map((match, index) => (
                  <div
                    className="ac-role-match-row"
                    key={match.role_id}
                  >
                    <div className="ac-role-match-rank">
                      #{index + 1}
                    </div>

                    <div className="ac-role-match-info">
                      <strong>{match.role || 'Unnamed Role'}</strong>
                      <span>Role ID: {match.role_id || '—'}</span>
                    </div>

                    <div className="ac-role-match-score">
                      {Number(match.ats_score || 0).toFixed(1)}%
                      <span>ATS</span>
                    </div>

                    <button
                      type="button"
                      className="ac-role-match-use"
                      onClick={() => onUseRole(match)}
                    >
                      Use Role
                    </button>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>

        {!loading && (
          <div className="ac-role-match-footer">
            <button
              type="button"
              className="ac-role-match-done"
              onClick={onClose}
            >
              Close
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

export default function AddCandidate() {
  const navigate = useNavigate();

  const storedUser = JSON.parse(localStorage.getItem('user') || '{}');
  const hrId = storedUser.user_id || null;

  const [roles, setRoles] = useState([]);

  const [formData, setFormData] = useState({
    name: '',
    applied_role: '',
    applied_role_id: '',
    email: '',
    phone: '',
    linkedin: '',
    github: '',
    location: '',
    resume_file: null,
  });

  const [atsScore, setAtsScore] = useState(null);
  const [loading, setLoading] = useState(false);
  const [statusMsg, setStatusMsg] = useState('');
  const [statusType, setStatusType] = useState('');
  const [step, setStep] = useState(1);
  const [duplicateCandidate, setDuplicateCandidate] = useState(null);

  const [roleMatchOpen, setRoleMatchOpen] = useState(false);
  const [roleMatchLoading, setRoleMatchLoading] = useState(false);
  const [roleMatches, setRoleMatches] = useState([]);
  const [roleMatchesChecked, setRoleMatchesChecked] = useState(0);
  const [roleMatchError, setRoleMatchError] = useState('');

  const abortControllerRef = useRef(null);

  useEffect(() => {
    const fetchRoles = async () => {
      try {
        const res = await axios.get(`${BASE_URL}/get-roles/`, {
          headers: {
            'ngrok-skip-browser-warning': 'true',
          },
        });

        if (Array.isArray(res.data)) {
          setRoles(
            res.data.filter(
              (role) =>
                role.status?.toLowerCase().trim() === 'open'
            )
          );
        }
      } catch (err) {
        console.error('❌ Failed to fetch roles', err);
      }
    };

    fetchRoles();
  }, []);

  const handleFileChange = (e) => {
    const file = e.target.files[0];

    if (file) {
      const allowedTypes = [
        'application/pdf',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      ];

      const allowedExtensions = ['.pdf', '.docx'];

      const fileExtension =
        '.' + file.name.split('.').pop().toLowerCase();

      if (
        !allowedTypes.includes(file.type) &&
        !allowedExtensions.includes(fileExtension)
      ) {
        setStatusType('error');
        setStatusMsg('Please upload only PDF or DOCX files.');
        return;
      }

      setStatusMsg('');
      setStatusType('');
    }

    setRoleMatchOpen(false);
    setRoleMatches([]);
    setRoleMatchesChecked(0);
    setRoleMatchError('');

    setFormData((prev) => ({
      ...prev,
      resume_file: file || null,
    }));
  };

  const resetForm = () => {
    setStep(1);

    setFormData({
      name: '',
      applied_role: '',
      applied_role_id: '',
      email: '',
      phone: '',
      linkedin: '',
      github: '',
      location: '',
      resume_file: null,
    });

    setAtsScore(null);
    setStatusMsg('');
    setStatusType('');
    setDuplicateCandidate(null);

    setRoleMatchOpen(false);
    setRoleMatchLoading(false);
    setRoleMatches([]);
    setRoleMatchesChecked(0);
    setRoleMatchError('');
  };

  const handleFindRoleMatch = async () => {
    if (!formData.resume_file) {
      setStatusType('error');
      setStatusMsg('Please upload a resume first to find matching roles.');
      return;
    }

    setStatusMsg('');
    setStatusType('');
    setRoleMatchOpen(true);
    setRoleMatchLoading(true);
    setRoleMatches([]);
    setRoleMatchesChecked(0);
    setRoleMatchError('');

    try {
      const data = new FormData();
      data.append('resume_file', formData.resume_file);

      const res = await axios.post(
        `${BASE_URL}/find-role-matches/`,
        data,
        {
          headers: {
            'Content-Type': 'multipart/form-data',
            'ngrok-skip-browser-warning': 'true',
          },
        }
      );

      const payload = res.data || {};
      setRoleMatches(
        Array.isArray(payload.matches)
          ? payload.matches
          : []
      );
      setRoleMatchesChecked(
        Number(payload.roles_checked) || 0
      );
    } catch (err) {
      console.error('❌ Find role match error:', err);

      const detail = getApiErrorDetail(
        err,
        'Could not calculate role matches.'
      );

      setRoleMatchError(detail.message);
    } finally {
      setRoleMatchLoading(false);
    }
  };

  const handleUseMatchedRole = (match) => {
    const roleId = String(match?.role_id || '');
    if (!roleId) return;

    const selectedRole = roles.find(
      (role) => String(role.role_id) === roleId
    );

    setFormData((prev) => ({
      ...prev,
      applied_role_id: roleId,
      applied_role: selectedRole?.role || match?.role || '',
    }));

    setRoleMatchOpen(false);
    setRoleMatchError('');
    setStatusType('success');
    setStatusMsg(
      `Applied role set to "${selectedRole?.role || match?.role || 'selected role'}".`
    );
  };

  const handleCloseRoleMatch = () => {
    if (roleMatchLoading) return;
    setRoleMatchOpen(false);
  };

  // ---------------------------------------------------------------------------
  // STEP 1
  // Parse resume + calculate ATS.
  // IMPORTANT: this does NOT save the candidate.
  // ---------------------------------------------------------------------------

  const handleUpload = async () => {
    if (!formData.name.trim()) {
      setStatusType('error');
      setStatusMsg('Please enter candidate name.');
      return;
    }

    if (!formData.applied_role_id) {
      setStatusType('error');
      setStatusMsg('Please select an applied role.');
      return;
    }

    if (!formData.resume_file) {
      setStatusType('error');
      setStatusMsg('Please upload a resume file.');
      return;
    }

    abortControllerRef.current = new AbortController();

    setLoading(true);
    setStatusMsg('Extracting details from resume...');
    setStatusType('info');

    try {
      const data = new FormData();

      data.append(
        'applied_role',
        formData.applied_role
      );
      data.append(
        'applied_role_id',
        formData.applied_role_id
      );

      data.append(
        'resume_file',
        formData.resume_file
      );

      const res = await axios.post(
        `${BASE_URL}/parse-resume/`,
        data,
        {
          headers: {
            'Content-Type': 'multipart/form-data',
            'ngrok-skip-browser-warning': 'true',
          },

          signal: abortControllerRef.current.signal,
        }
      );

      const parsed = res.data || {};

      setAtsScore(
        parsed.ats_score ?? null
      );

      setFormData((prev) => ({
        ...prev,

        // Keep HR-entered name if already present.
        name:
          prev.name ||
          parsed.name ||
          '',

        email:
          parsed.email ||
          '',

        phone:
          parsed.phone ||
          '',

        linkedin:
          parsed.linkedin ||
          '',

        github:
          parsed.github ||
          '',

        location:
          parsed.location ||
          '',
      }));

      setStatusType('success');

      setStatusMsg(
        'Resume processed successfully. Review the details below and click Save & Exit to add the candidate.'
      );

      setStep(2);
    } catch (err) {
      if (
        axios.isCancel(err) ||
        err.name === 'CanceledError' ||
        err.code === 'ERR_CANCELED'
      ) {
        setStatusType('');
        setStatusMsg('');
        return;
      }

      console.error(
        '❌ Upload error:',
        err
      );

      let errorMessage =
        '❌ Upload failed. Please try again.';

      if (err.response) {
        const detail =
          getApiErrorDetail(
            err,
            'Upload failed.'
          );

        switch (err.response.status) {
          case 400:
            errorMessage =
              `❌ ${detail.message || 'Invalid file format.'}`;
            break;

          case 404:
            errorMessage =
              '❌ Selected role not found. Please refresh and try again.';
            break;

          case 409:
            errorMessage =
              '❌ Candidate already exists.';
            break;

          case 413:
            errorMessage =
              '❌ File too large. Please upload a smaller file.';
            break;

          case 422:
            errorMessage =
              `❌ ${detail.message}`;
            break;

          case 500:
            errorMessage =
              '❌ Server error. Please try again later.';
            break;

          default:
            errorMessage =
              `❌ Upload failed: ${detail.message}`;
        }
      } else if (
        err.code === 'ECONNABORTED'
      ) {
        errorMessage =
          '❌ Resume processing timed out. Please try again.';
      } else if (
        err.message?.includes(
          'Network Error'
        )
      ) {
        errorMessage =
          '❌ Network error. Please check whether the backend is running.';
      }

      setStatusType('error');
      setStatusMsg(errorMessage);
    } finally {
      setLoading(false);
    }
  };

  const handleCancelUpload = () => {
    if (
      abortControllerRef.current
    ) {
      abortControllerRef.current.abort();
    }

    setLoading(false);
    setStatusMsg('');
    setStatusType('');
  };

  const handleCancelStep2 = () => {
    if (
      !window.confirm(
        `Cancel adding "${formData.name}"?\n\nNo candidate record will be saved.`
      )
    ) {
      return;
    }

    resetForm();
  };

  // ---------------------------------------------------------------------------
  // STEP 2
  // This is the function that ACTUALLY persists the candidate to MongoDB.
  // ---------------------------------------------------------------------------

  const handleDuplicateCancel = () => {
    resetForm();
    navigate('/hr/candidates/add', { replace: true });
  };

  const handleDuplicateViewCandidate = () => {
    const candidateId = duplicateCandidate?.candidate_id;
    if (!candidateId) {
      resetForm();
      navigate('/hr/candidates/add', { replace: true });
      return;
    }

    navigate('/hr/candidates', {
      state: {
        locateCandidateId: String(candidateId),
        source: 'candidate-duplicate',
      },
    });
  };

  const handleSaveAndExit = async () => {
    if (!formData.name.trim()) {
      setStatusType('error');
      setStatusMsg(
        'Please enter candidate name.'
      );
      return;
    }

    if (!formData.applied_role_id) {
      setStatusType('error');
      setStatusMsg(
        'Please select an applied role.'
      );
      return;
    }

    if (!formData.resume_file) {
      setStatusType('error');
      setStatusMsg(
        'Please upload a resume file.'
      );
      return;
    }

    if (
      !window.confirm(
        'Save this candidate?'
      )
    ) {
      return;
    }

    setLoading(true);
    setStatusMsg(
      'Saving candidate and calculating fitment...'
    );
    setStatusType('info');

    try {
      const data = new FormData();

      data.append(
        'name',
        formData.name.trim()
      );

      data.append(
        'applied_role',
        formData.applied_role
      );
      data.append(
        'applied_role_id',
        formData.applied_role_id
      );

      data.append(
        'resume_file',
        formData.resume_file
      );

      // These fields are optional.
      if (formData.email.trim()) {
        data.append(
          'email',
          formData.email.trim()
        );
      }

      if (formData.phone.trim()) {
        data.append(
          'phone',
          formData.phone.trim()
        );
      }

      if (formData.linkedin.trim()) {
        data.append(
          'linkedin',
          formData.linkedin.trim()
        );
      }

      if (formData.github.trim()) {
        data.append(
          'github',
          formData.github.trim()
        );
      }

      if (formData.location.trim()) {
        data.append(
          'location',
          formData.location.trim()
        );
      }

      if (hrId) {
        data.append(
          'hr_id',
          hrId
        );
      }

      const res = await axios.post(
        `${BASE_URL}/add-candidate/`,
        data,
        {
          headers: {
            'Content-Type':
              'multipart/form-data',

            'ngrok-skip-browser-warning':
              'true',
          },
        }
      );

      console.log(
        '✅ Candidate saved:',
        res.data
      );

      setStatusType('success');

      const savedAts = res.data?.ats_score ?? atsScore ?? 'N/A';
      const savedFitment = res.data?.fitment_score;
      const fitmentScored =
        res.data?.fitment_status === 'scored' &&
        typeof savedFitment === 'number';

      setStatusMsg(
        fitmentScored
          ? `✅ Candidate saved successfully. ATS Score: ${savedAts}%. Fitment Score: ${savedFitment.toFixed(1)}%`
          : `✅ Candidate saved successfully. ATS Score: ${savedAts}%. ${res.data?.fitment_message || 'Automatic fitment can be retried from the Fitment page.'}`
      );

      // Candidate now exists in MongoDB.
      // Take HR directly to the candidate list.
      navigate('/hr/candidates');
    } catch (err) {
      console.error(
        '❌ Save candidate error:',
        err
      );

      const rawDetail = err?.response?.data?.detail;
      if (
        err?.response?.status === 409 &&
        rawDetail &&
        typeof rawDetail === 'object' &&
        rawDetail.code === 'CANDIDATE_RESUME_DUPLICATE' &&
        rawDetail.candidate
      ) {
        setStatusType('');
        setStatusMsg('');
        setDuplicateCandidate(rawDetail.candidate);
        return;
      }

      const detail =
        getApiErrorDetail(
          err,
          'Please try again.'
        );

      setStatusType('error');

      setStatusMsg(
        `❌ Save failed: ${detail.message}`
      );
    } finally {
      setLoading(false);
    }
  };

  const handleReset = () => {
    if (
      window.confirm(
        'Are you sure you want to reset the form?'
      )
    ) {
      resetForm();
    }
  };

  return (
    <>
      <DuplicateCandidateDialog
        candidate={duplicateCandidate}
        onCancel={handleDuplicateCancel}
        onViewCandidate={handleDuplicateViewCandidate}
      />

      <RoleMatchDialog
        open={roleMatchOpen}
        loading={roleMatchLoading}
        error={roleMatchError}
        matches={roleMatches}
        rolesChecked={roleMatchesChecked}
        onClose={handleCloseRoleMatch}
        onUseRole={handleUseMatchedRole}
      />

      <div className="add-candidate-container">
      <h2>Add New Candidate</h2>

      {step === 1 && (
        <div className="upload-form">
          <div className="form-group">
            <label htmlFor="name">
              Candidate Name *
            </label>

            <input
              id="name"
              type="text"
              value={formData.name}
              onChange={(e) =>
                setFormData({
                  ...formData,
                  name: e.target.value,
                })
              }
              placeholder="Enter candidate's full name"
              required
            />
          </div>

          <div className="form-group">
            <label htmlFor="role">
              Applied Role *
            </label>

            <select
              id="role"
              value={formData.applied_role_id}
              onChange={(e) => {
                const roleId = e.target.value;
                const selectedRole = roles.find(
                  (role) => String(role.role_id) === String(roleId)
                );
                setFormData({
                  ...formData,
                  applied_role_id: roleId,
                  applied_role: selectedRole?.role || '',
                });
              }}
              required
            >
              <option value="">
                -- Select Role --
              </option>

              {roles.map((role) => (
                <option
                  key={role.role_id}
                  value={role.role_id}
                >
                  {role.role} ({role.role_id})
                </option>
              ))}
            </select>
          </div>

          <div className="form-group">
            <label htmlFor="resume">
              Upload Resume * (PDF or DOCX)
            </label>

            <input
              id="resume"
              type="file"
              accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
              onChange={handleFileChange}
              required
            />

            {formData.resume_file && (
              <div className="file-info">
                <small>
                  Selected:{' '}
                  {formData.resume_file.name}{' '}
                  (
                  {(
                    formData.resume_file.size /
                    1024 /
                    1024
                  ).toFixed(2)}
                  {' '}MB)
                </small>
              </div>
            )}
          </div>

          <div className="ac-role-match-trigger-wrap">
            <button
              type="button"
              className="btn-find-role-match"
              onClick={handleFindRoleMatch}
              disabled={roleMatchLoading || loading}
            >
              {roleMatchLoading
                ? 'Finding Matches...'
                : '🔎 Find Role Match'}
            </button>
            <span className="ac-role-match-trigger-help">
              Optional: compare this resume with all open roles.
            </span>
          </div>

          <div className="form-actions">
            <button
              type="button"
              className="btn-upload"
              disabled={loading || roleMatchLoading}
              onClick={handleUpload}
            >
              {loading
                ? 'Processing Resume...'
                : 'Upload & Process Resume'}
            </button>

            <button
              type="button"
              className="btn-reset"
              onClick={handleReset}
              disabled={loading || roleMatchLoading}
            >
              Reset Form
            </button>
          </div>

          {loading && (
            <div className="processing-overlay">
              <div className="processing-box">
                <div className="processing-spinner" />

                <p className="processing-text">
                  Processing Resume…
                </p>

                <p className="processing-sub">
                  Extracting resume text and calculating deterministic ATS.
                </p>

                <button
                  type="button"
                  className="btn-cancel-upload"
                  onClick={
                    handleCancelUpload
                  }
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {step === 2 && (
        <div className="review-form">
          <h3>
            Review & Edit Candidate Details
          </h3>

          <p className="review-note">
            Review the extracted information.
            Only Name, Applied Role and Resume
            are required. Click{' '}
            <strong>Save & Exit</strong> to
            actually save the candidate.
          </p>

          {atsScore !== null && (
            <div
              className={`ats-score-badge ${
                atsScore >= 30
                  ? 'ats-pass'
                  : 'ats-fail'
              }`}
            >
              📊 ATS Score:{' '}
              <strong>
                {Number(atsScore).toFixed(1)}%
              </strong>

              {atsScore < 30
                ? ' — Below 30%: candidate will appear under ATS Rejected.'
                : ' — Eligible for the normal candidate pipeline.'}

              <div className="ac-fitment-note">
                Fitment will be calculated automatically when this candidate is saved.
                Re-score remains available later from the Fitment page.
              </div>
            </div>
          )}

          <div className="form-group">
            <label>Name *</label>

            <input
              type="text"
              value={formData.name}
              onChange={(e) =>
                setFormData({
                  ...formData,
                  name: e.target.value,
                })
              }
              required
            />
          </div>

          <div className="form-group">
            <label>Applied Role *</label>

            <select
              value={
                formData.applied_role_id
              }
              onChange={(e) => {
                const roleId = e.target.value;
                const selectedRole = roles.find(
                  (role) => String(role.role_id) === String(roleId)
                );
                setFormData({
                  ...formData,
                  applied_role_id: roleId,
                  applied_role: selectedRole?.role || '',
                });
              }}
              required
            >
              {roles.map((role) => (
                <option
                  key={role.role_id}
                  value={role.role_id}
                >
                  {role.role} ({role.role_id})
                </option>
              ))}
            </select>
          </div>

          <div className="form-group ac-optional">
            <label>Email</label>

            <input
              type="email"
              value={formData.email}
              onChange={(e) =>
                setFormData({
                  ...formData,
                  email: e.target.value,
                })
              }
              placeholder="candidate@example.com"
            />
          </div>

          <div className="form-group ac-optional">
            <label>Phone</label>

            <input
              type="tel"
              value={formData.phone}
              onChange={(e) =>
                setFormData({
                  ...formData,
                  phone: e.target.value,
                })
              }
            />
          </div>

          <div className="form-group ac-optional">
            <label>LinkedIn Profile</label>

            <input
              type="url"
              value={formData.linkedin}
              onChange={(e) =>
                setFormData({
                  ...formData,
                  linkedin: e.target.value,
                })
              }
              placeholder="https://linkedin.com/in/username"
            />
          </div>

          <div className="form-group ac-optional">
            <label>GitHub Profile</label>

            <input
              type="url"
              value={formData.github}
              onChange={(e) =>
                setFormData({
                  ...formData,
                  github: e.target.value,
                })
              }
              placeholder="https://github.com/username"
            />
          </div>

          <div className="form-group ac-optional">
            <label>Location</label>

            <input
              type="text"
              value={formData.location}
              onChange={(e) =>
                setFormData({
                  ...formData,
                  location: e.target.value,
                })
              }
              placeholder="City, State, Country"
            />
          </div>

          <div className="action-buttons">
            <button
              type="button"
              className="btn-exit"
              onClick={
                handleSaveAndExit
              }
              disabled={loading}
            >
              <FaCheckCircle />
              {loading
                ? 'Saving...'
                : 'Save & Exit'}
            </button>

            <button
              type="button"
              className="btn-cancel"
              onClick={
                handleCancelStep2
              }
              disabled={loading}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {statusMsg && (
        <div
          className={`status-msg ${statusType}`}
        >
          {statusMsg}
        </div>
      )}
      </div>
    </>
  );
}