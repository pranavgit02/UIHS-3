import React, { useEffect, useState } from 'react';
import { ToastHost, useToast } from '../../components/Toast';
import axios from 'axios';
import './RolesPage.css';
import { FaEye, FaEdit, FaTrashAlt, FaTimesCircle, FaUndo } from 'react-icons/fa';
import ReactQuill from 'react-quill-new';
import 'react-quill-new/dist/quill.snow.css';
import { getApiErrorDetail } from '../../services/api';

const quillModules = {
  toolbar: [
    [{ 'font': [] }, { 'size': ['small', false, 'large', 'huge'] }],
    ['bold', 'italic', 'underline', 'strike'],
    [{ 'color': [] }, { 'background': [] }],
    [{ 'list': 'ordered' }, { 'list': 'bullet' }],
    [{ 'align': [] }],
    ['link'],
    ['clean']
  ]
};

const quillFormats = [
  'font', 'size',
  'bold', 'italic', 'underline', 'strike',
  'color', 'background',
  'list', 'bullet',
  'align',
  'link'
];

const stripHtml = (html) => {
  if (!html) return 'No description available';
  return html
    .replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/g, ' ')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .trim();
};

const formatTimestamp = (ts) => {
  if (!ts) return '—';
  const raw = (ts && typeof ts === 'object' && ts.$date) ? ts.$date : ts;
  const d = new Date(raw);
  if (isNaN(d.getTime())) return '—';
  return d.toLocaleDateString('en-IN', {
    day: '2-digit', month: 'short', year: 'numeric',
    hour: '2-digit', minute: '2-digit'
  });
};


const getRoleConflictDetail = (err) => {
  const detail = err?.response?.data?.detail;
  return detail && typeof detail === 'object' && !Array.isArray(detail)
    ? detail
    : null;
};

const formatExistingRoles = (roles = []) =>
  roles
    .map(role => {
      const status = role.status
        ? `, ${String(role.status).charAt(0).toUpperCase()}${String(role.status).slice(1)}`
        : '';
      return `• ${role.role || 'Unnamed role'} (Role ID: ${role.role_id || '—'}${status})`;
    })
    .join('\n');


// ── Confirmation Dialog ───────────────────────────────────────────────────────
// Replaces window.confirm — shows a centered modal with Yes/Cancel buttons.
function ConfirmDialog({ config, onConfirm, onCancel }) {
  if (!config) return null;

  const handleOverlayClick = config.requireAcknowledge ? undefined : onCancel;

  return (
    <div className="rp-confirm-overlay" onClick={handleOverlayClick}>
      <div className="rp-confirm-box" onClick={e => e.stopPropagation()}>
        <div className="rp-confirm-icon">{config.icon || '❓'}</div>
        <h4 className="rp-confirm-title">{config.title}</h4>
        <p className="rp-confirm-msg">{config.message}</p>
        <div className="rp-confirm-actions">
          {!config.hideCancel && (
            <button className="rp-confirm-btn rp-confirm-btn--cancel" onClick={onCancel}>
              Cancel
            </button>
          )}
          <button
            className={`rp-confirm-btn rp-confirm-btn--ok rp-confirm-btn--${config.variant || 'danger'}`}
            onClick={onConfirm}
          >
            {config.confirmLabel || 'Yes'}
          </button>
        </div>
      </div>
    </div>
  );
}

function RolesPage() {
  const storedUser = JSON.parse(localStorage.getItem('user') || '{}');
  const hrId = storedUser.user_id || null;

  const PAGE_SIZE = 20;

  const [openRoles, setOpenRoles]     = useState([]);
  const [closedRoles, setClosedRoles] = useState([]);
  const [roleCounts, setRoleCounts] = useState({ open: 0, closed: 0 });
  const [pageByTab, setPageByTab] = useState({ open: 1, closed: 1 });
  const [totalPagesByTab, setTotalPagesByTab] = useState({ open: 0, closed: 0 });
  const [rolesLoading, setRolesLoading] = useState(false);
  const [selectedJD, setSelectedJD]   = useState('');
  const [showModal, setShowModal]     = useState(false);
  const [showEditModal, setShowEditModal] = useState(false);
  const [activeTab, setActiveTab]     = useState('open');

  const [editVacancyData, setEditVacancyData] = useState({
    role_id: '', role: '', positions: 0, jd_text: ''
  });

  const [showAddModal, setShowAddModal] = useState(false);
  const [newRoleData, setNewRoleData]   = useState({ role: '', positions: 1, jd_text: '' });
  const [submitting, setSubmitting]     = useState(false);
  // Shared temporary notifications: below navbar, dismissible, auto-dismissed.
  const { toasts, showToast, dismissToast } = useToast();

  // ── Confirm dialog state ─────────────────────────────────────────────────────
  const [confirmConfig, setConfirmConfig]   = useState(null);
  const [confirmCallback, setConfirmCallback] = useState(null);

  // Ask a yes/no question — returns a promise that resolves true/false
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

  const BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000';

  const activePage = pageByTab[activeTab] || 1;

  const fetchRoles = async (tab = activeTab, page = pageByTab[tab] || 1) => {
    setRolesLoading(true);
    try {
      const params = {
        tab,
        page,
        page_size: PAGE_SIZE,
      };

      const response = await axios.get(`${BASE_URL}/hr/roles/`, {
        headers: { "ngrok-skip-browser-warning": "true" },
        params
      });

      const data = response.data || {};
      const items = Array.isArray(data.items) ? data.items : [];

      if (tab === 'open') {
        setOpenRoles(items);
      } else {
        setClosedRoles(items);
      }

      setRoleCounts({
        open: Number(data.counts?.open) || 0,
        closed: Number(data.counts?.closed) || 0
      });

      setTotalPagesByTab(prev => ({
        ...prev,
        [tab]: Number(data.total_pages) || 0
      }));

      const returnedPage = Number(data.page) || 1;
      setPageByTab(prev => (
        prev[tab] === returnedPage ? prev : { ...prev, [tab]: returnedPage }
      ));
    } catch (err) {
      console.error('Failed to fetch roles:', err);
      showToast('Failed to fetch roles. Check your connection.', 'error');
    } finally {
      setRolesLoading(false);
    }
  };

  useEffect(() => {
    fetchRoles(activeTab, activePage);
  }, [activeTab, activePage]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleViewJD = (jdText) => {
    setSelectedJD(jdText);
    setShowModal(true);
  };

  const handleClose = async (role_id) => {
    const yes = await askConfirm({
      icon: '📁',
      title: 'Close this position?',
      message: 'This role will be moved to Closed Positions. Candidates already in the pipeline will not be affected.',
      confirmLabel: 'Yes, Close',
      variant: 'warning'
    });
    if (!yes) return;
    try {
      await axios.post(`${BASE_URL}/close-role/${role_id}`, {}, {
        headers: { "ngrok-skip-browser-warning": "true" }
      });
      await fetchRoles('open', pageByTab.open);
      showToast('Role closed successfully.');
    } catch (err) {
      console.error('Error closing role:', err);
      const msg = getApiErrorDetail(err, 'Failed to close role. Please check the backend connection.').message;
      showToast(msg, 'error');
    }
  };

  const handleDelete = async (role_id) => {
    const yes = await askConfirm({
      icon: '🗑️',
      title: 'Delete this role?',
      message: 'This action is permanent and cannot be undone. The role and its JD will be removed.',
      confirmLabel: 'Yes, Delete',
      variant: 'danger'
    });
    if (!yes) return;
    try {
      await axios.delete(`${BASE_URL}/delete-role/${role_id}`, {
        headers: { "ngrok-skip-browser-warning": "true" }
      });
      await fetchRoles(activeTab, pageByTab[activeTab] || 1);
      showToast('Role deleted successfully.');
    } catch (err) {
      console.error('Error deleting role:', err);
      const msg = getApiErrorDetail(err, 'Failed to delete role. Please try again.').message;
      showToast(msg, 'error');
    }
  };

  const handleEdit = (role) => {
    setEditVacancyData({
      role_id: role.role_id,
      role: role.role,
      positions: role.positions,
      jd_text: role.job_description || ''
    });
    setShowEditModal(true);
  };

  const saveVacancyUpdate = async () => {
    try {
      await axios.put(`${BASE_URL}/update-role/${editVacancyData.role_id}`, {
        role: editVacancyData.role,
        positions: Number(editVacancyData.positions),
        job_description: editVacancyData.jd_text
      }, {
        headers: { "ngrok-skip-browser-warning": "true" }
      });
      setShowEditModal(false);
      await fetchRoles('open', pageByTab.open);
      showToast('Role updated successfully.');
    } catch (err) {
      console.error('Failed to update role:', err);
      const msg = getApiErrorDetail(err, 'Failed to update role. Please check the backend connection.').message;
      showToast(msg, 'error');
    }
  };

  const handleReopenRole = async (roleId) => {
    const yes = await askConfirm({
      icon: '📂',
      title: 'Reopen this position?',
      message: 'This role will be moved back to Open Positions and become available for new candidates.',
      confirmLabel: 'Yes, Reopen',
      variant: 'success'
    });
    if (!yes) return;
    try {
      await axios.put(`${BASE_URL}/update-role/${roleId}`, { status: 'open' }, {
        headers: { "ngrok-skip-browser-warning": "true" }
      });
      await fetchRoles('closed', pageByTab.closed);
      showToast('Role reopened successfully.');
    } catch (err) {
      console.error('Failed to reopen role:', err);
      const msg = getApiErrorDetail(err, 'Failed to reopen role.').message;
      showToast(msg, 'error');
    }
  };

  const submitNewRole = async (allowSimilar = false) => {
    const formData = new FormData();
    formData.append('role', newRoleData.role);
    formData.append('positions', newRoleData.positions);
    formData.append('jd_text', newRoleData.jd_text);
    formData.append('allow_similar', allowSimilar ? 'true' : 'false');
    if (hrId) formData.append('hr_id', hrId);

    return axios.post(`${BASE_URL}/add-role/`, formData, {
      headers: { "ngrok-skip-browser-warning": "true" }
    });
  };

  const showBlockingRoleConflict = async (detail) => {
    const matches = Array.isArray(detail?.matching_roles)
      ? detail.matching_roles
      : [];
    const roleLines = formatExistingRoles(matches);

    if (detail?.code === 'ROLE_NAME_DUPLICATE') {
      await askConfirm({
        icon: '⚠️',
        title: 'Role name already exists',
        message:
          `A role with this exact name already exists:\n\n${roleLines || 'Existing role found.'}\n\n` +
          'Role names must be unique, so this role cannot be created.',
        confirmLabel: 'OK',
        variant: 'warning',
        hideCancel: true,
        requireAcknowledge: true
      });
      return true;
    }

    if (detail?.code === 'ROLE_JD_DUPLICATE') {
      await askConfirm({
        icon: '📄',
        title: 'Job Description already exists',
        message:
          `This exact Job Description is already being used by:\n\n${roleLines || 'Existing role found.'}\n\n` +
          'A second role cannot be created with the same Job Description.',
        confirmLabel: 'OK',
        variant: 'warning',
        hideCancel: true,
        requireAcknowledge: true
      });
      return true;
    }

    return false;
  };

  const handleAddRole = async (e) => {
    e.preventDefault();
    setSubmitting(true);

    try {
      let response;

      try {
        // First request always asks the backend to enforce similar-title warning.
        response = await submitNewRole(false);
      } catch (err) {
        const detail = getRoleConflictDetail(err);

        if (await showBlockingRoleConflict(detail)) {
          return;
        }

        if (detail?.code === 'SIMILAR_ROLE_CONFIRMATION_REQUIRED') {
          const matches = Array.isArray(detail.matching_roles)
            ? detail.matching_roles
            : [];
          const roleLines = formatExistingRoles(matches);

          const yes = await askConfirm({
            icon: '🔎',
            title: 'Similar role name found',
            message:
              `A similarly named role already exists:\n\n${roleLines || 'Similar role found.'}\n\n` +
              'The Job Descriptions are different. Are you sure you want to create this new role?',
            confirmLabel: 'Create Anyway',
            variant: 'warning'
          });

          if (!yes) return;

          try {
            // Exact-name and exact-JD blocks are checked again server-side.
            // allow_similar bypasses ONLY the similar-name warning.
            response = await submitNewRole(true);
          } catch (retryErr) {
            const retryDetail = getRoleConflictDetail(retryErr);
            if (await showBlockingRoleConflict(retryDetail)) {
              return;
            }
            throw retryErr;
          }
        } else {
          throw err;
        }
      }

      const newId = response?.data?.role_id;
      setShowAddModal(false);
      setNewRoleData({ role: '', positions: 1, jd_text: '' });
      const targetPage = Math.max(1, Math.ceil((roleCounts.open + 1) / PAGE_SIZE));
      setActiveTab('open');
      setPageByTab(prev => ({ ...prev, open: targetPage }));
      await fetchRoles('open', targetPage);
      showToast(`Role added successfully! Role ID: ${newId}`);
    } catch (err) {
      console.error('Error adding role:', err);
      const msg = getApiErrorDetail(
        err,
        'Failed to add role. Check console for details.'
      ).message;
      showToast(msg, 'error');
    } finally {
      setSubmitting(false);
    }
  };

  // ── Vacancy cell ─────────────────────────────────────────────────────────────
  const renderVacancies = (role) => {
    const total    = role.positions ?? 0;
    const left     = role.vacancies_left !== undefined ? role.vacancies_left : total;
    const allFilled = left === 0 && total > 0;
    return (
      <span
        className={allFilled ? 'badge bg-danger' : 'badge bg-success'}
        title={`${left} vacancy/vacancies remaining out of ${total} total`}
        style={{ fontSize: '0.85rem' }}
      >
        {left} / {total}
      </span>
    );
  };

  // ── Created / Last edited cell ────────────────────────────────────────────
  const renderCreatedAndEdited = (role) => (
    <div style={{ fontSize: '0.8rem', lineHeight: '1.35' }}>
      <div>
        <span style={{ color: '#888' }}>Created:</span><br />
        {formatTimestamp(role.created_at)}
      </div>
      <div style={{ marginTop: '4px' }}>
        <span style={{ color: '#888' }}>Created by:</span><br />
        {role.created_by_name || '—'}
      </div>
      <div style={{ marginTop: '4px' }}>
        <span style={{ color: '#888' }}>Last edited:</span><br />
        {formatTimestamp(role.last_edited_at || role.created_at)}
      </div>
    </div>
  );

  const renderTable = (roles, isClosed = false) => {
    const tab = isClosed ? 'closed' : 'open';
    const page = pageByTab[tab] || 1;
    const total = roleCounts[tab] || 0;
    const totalPages = totalPagesByTab[tab] || 0;
    const firstShown = total === 0 ? 0 : ((page - 1) * PAGE_SIZE) + 1;
    const lastShown = total === 0 ? 0 : Math.min(page * PAGE_SIZE, total);

    if (rolesLoading && activeTab === tab) {
      return <div className="roles-loading">Loading roles…</div>;
    }

    if (roles.length === 0) {
      return (
        <p className="empty-message text-muted" style={{ padding: '1rem 0' }}>
          {isClosed
            ? 'No closed positions yet.'
            : 'No open positions. Click "+ Add New Role" to create one.'}
        </p>
      );
    }

    return (
      <>
        <table className="table table-bordered mt-3">
          <thead className="table-light">
            <tr>
              <th>Role ID</th>
              <th>Position</th>
              <th>Job Description</th>
              <th>Vacancies (left / total)</th>
              <th>{isClosed ? 'Closed On' : 'Created / Last edited'}</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {roles.map((role) => (
              <tr key={`${role.role_id}_${role.jd_filename}`}>
                <td>{role.role_id}</td>
                <td>{role.role}</td>

                <td className="jd-preview-cell">
                  <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '6px' }}>
                    <strong style={{ fontSize: '0.85rem' }}>{role.role}</strong>
                    <p style={{ fontSize: '0.78rem', color: '#555', margin: 0, textAlign: 'center' }}>
                      {stripHtml(role.job_description).slice(0, 80)}...
                    </p>
                    <button
                      className="btn btn-outline-secondary btn-sm"
                      onClick={() => handleViewJD(role.job_description)}
                    >
                      <FaEye /> View Full JD
                    </button>
                  </div>
                </td>

                <td style={{ textAlign: 'center' }}>
                  {renderVacancies(role)}
                </td>

                <td>
                  {isClosed
                    ? formatTimestamp(role.closed_on)
                    : renderCreatedAndEdited(role)}
                </td>

                <td>
                  {!isClosed ? (
                    <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                      <button className="btn btn-outline-primary btn-sm" onClick={() => handleEdit(role)}>
                        <FaEdit /> Edit
                      </button>
                      <button className="btn btn-outline-warning btn-sm" onClick={() => handleClose(role.role_id)}>
                        <FaTimesCircle /> Close
                      </button>
                      <button className="btn btn-outline-danger btn-sm" onClick={() => handleDelete(role.role_id)}>
                        <FaTrashAlt /> Delete
                      </button>
                    </div>
                  ) : (
                    <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
                      <button className="btn btn-outline-success btn-sm" onClick={() => handleReopenRole(role.role_id)}>
                        <FaUndo /> Reopen
                      </button>
                      <button className="btn btn-outline-danger btn-sm" onClick={() => handleDelete(role.role_id)}>
                        <FaTrashAlt /> Delete
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>

        <div className="roles-pagination">
          <div className="roles-pagination-summary">
            Showing {firstShown}–{lastShown} of {total} positions
          </div>

          <div className="roles-pagination-controls">
            <button
              type="button"
              className="roles-page-btn"
              disabled={page <= 1 || rolesLoading}
              onClick={() => setPageByTab(prev => ({
                ...prev,
                [tab]: Math.max(1, prev[tab] - 1)
              }))}
            >
              ← Previous
            </button>

            <span className="roles-page-indicator">
              Page {totalPages === 0 ? 0 : page} of {totalPages}
            </span>

            <button
              type="button"
              className="roles-page-btn"
              disabled={totalPages === 0 || page >= totalPages || rolesLoading}
              onClick={() => setPageByTab(prev => ({
                ...prev,
                [tab]: Math.min(totalPages, prev[tab] + 1)
              }))}
            >
              Next →
            </button>
          </div>
        </div>
      </>
    );
  };

  const TABS = [
    { key: 'open',   icon: '📂', label: 'Open Positions',   count: roleCounts.open,   render: () => renderTable(openRoles, false) },
    { key: 'closed', icon: '📁', label: 'Closed Positions', count: roleCounts.closed, render: () => renderTable(closedRoles, true) },
  ];

  const currentTab = TABS.find(t => t.key === activeTab) || TABS[0];

  return (
    <div className="page-wrapper">

      {/* ── Toast notifications (top-right) ──────────────────────────────── */}
      <ToastHost toasts={toasts} onDismiss={dismissToast} />

      {/* ── Confirmation dialog ───────────────────────────────────────────── */}
      <ConfirmDialog
        config={confirmConfig}
        onConfirm={handleConfirmYes}
        onCancel={handleConfirmNo}
      />

      <div className="d-flex justify-content-between align-items-center mb-4">
        <h1>Role Management</h1>
        <button className="btn btn-success" onClick={() => setShowAddModal(true)}>
          + Add New Role
        </button>
      </div>

      <div className="roles-tabs">
        {TABS.map(t => (
          <button
            key={t.key}
            className={`roles-tab ${activeTab === t.key ? 'active' : ''}`}
            onClick={() => setActiveTab(t.key)}
          >
            <span className="roles-tab-icon">{t.icon}</span>
            <span className="roles-tab-label">{t.label}</span>
            <span className="roles-tab-count">{t.count}</span>
          </button>
        ))}
      </div>

      <div className="roles-section">
        <h4>{currentTab.icon} {currentTab.label}</h4>
        {currentTab.render()}
      </div>

      {/* View JD Modal */}
      {showModal && (
        <div className="modal d-block" tabIndex="-1" onClick={() => setShowModal(false)}>
          <div className="modal-dialog modal-xl" onClick={(e) => e.stopPropagation()}>
            <div className="modal-content">
              <div className="modal-header">
                <h5 className="modal-title">Job Description</h5>
                <FaTimesCircle
                  style={{ cursor: "pointer", fontSize: "22px", color: "#dc3545" }}
                  onClick={() => setShowModal(false)}
                />
              </div>
              <div className="modal-body">
                <div className="jd-view-content" dangerouslySetInnerHTML={{ __html: selectedJD }} />
              </div>
              <div className="modal-footer">
                <button
                  className="btn btn-primary"
                  onClick={() => {
                    const newTab = window.open();
                    newTab.document.write(`<html><head><title>Job Description</title></head><body style="font-family: Segoe UI, sans-serif; padding: 2rem;">${selectedJD}</body></html>`);
                  }}
                >
                  Open in New Tab
                </button>
                <button className="btn btn-secondary" onClick={() => setShowModal(false)}>Close</button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Edit Role Modal */}
      {showEditModal && (
        <div className="modal show d-block" tabIndex="-1">
          <div className="modal-dialog modal-lg">
            <div className="modal-content">
              <div className="modal-header">
                <h5 className="modal-title">
                  Edit Role
                  <span style={{ fontSize: '0.85rem', color: '#888', marginLeft: '10px' }}>
                    (Role ID: {editVacancyData.role_id} — not editable)
                  </span>
                </h5>
                <FaTimesCircle
                  style={{ cursor: "pointer", fontSize: "22px", color: "#dc3545" }}
                  onClick={() => setShowEditModal(false)}
                />
              </div>
              <div className="modal-body">
                <div className="mb-3">
                  <label className="form-label">Role Name</label>
                  <input
                    type="text"
                    className="form-control"
                    value={editVacancyData.role}
                    onChange={(e) => setEditVacancyData({ ...editVacancyData, role: e.target.value })}
                  />
                </div>
                <div className="mb-3">
                  <label className="form-label">Number of Vacancies</label>
                  <input
                    type="number"
                    className="form-control"
                    value={editVacancyData.positions}
                    onChange={(e) => setEditVacancyData({ ...editVacancyData, positions: e.target.value })}
                    min="0"
                  />
                </div>
                <div className="mb-3">
                  <label className="form-label">Job Description</label>
                  <ReactQuill
                    theme="snow"
                    modules={quillModules}
                    formats={quillFormats}
                    value={editVacancyData.jd_text}
                    onChange={(value) => setEditVacancyData({ ...editVacancyData, jd_text: value })}
                    style={{ height: '200px', marginBottom: '50px' }}
                  />
                </div>
              </div>
              <div className="modal-footer">
                <button className="btn btn-secondary" onClick={() => setShowEditModal(false)}>Cancel</button>
                <button className="btn btn-primary" onClick={saveVacancyUpdate}>Save Changes</button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Add New Role Modal */}
      {showAddModal && (
        <div className="modal show d-block" tabIndex="-1">
          <div className="modal-dialog modal-lg">
            <div className="modal-content">
              <div className="modal-header">
                <h5 className="modal-title">Create New Job Role</h5>
                <FaTimesCircle
                  style={{ cursor: "pointer", fontSize: "22px", color: "#dc3545" }}
                  onClick={() => setShowAddModal(false)}
                />
              </div>
              <form onSubmit={handleAddRole}>
                <div className="modal-body">
                  <div
                    className="mb-3 p-2"
                    style={{
                      background: '#f1f8ff',
                      border: '1px solid #d0e2ff',
                      borderRadius: '4px',
                      fontSize: '0.85rem',
                      color: '#555'
                    }}
                  >
                    ℹ️ Role ID will be assigned automatically.
                  </div>
                  <div className="mb-3">
                    <label className="form-label">Role Name</label>
                    <input
                      type="text"
                      className="form-control"
                      required
                      value={newRoleData.role}
                      onChange={(e) => setNewRoleData({ ...newRoleData, role: e.target.value })}
                    />
                  </div>
                  <div className="mb-3">
                    <label className="form-label">Number of Vacancies</label>
                    <input
                      type="number"
                      className="form-control"
                      min="1"
                      required
                      value={newRoleData.positions}
                      onChange={(e) => setNewRoleData({ ...newRoleData, positions: e.target.value })}
                    />
                  </div>
                  <div className="mb-3">
                    <label className="form-label">Job Description</label>
                    <ReactQuill
                      theme="snow"
                      modules={quillModules}
                      formats={quillFormats}
                      value={newRoleData.jd_text}
                      onChange={(value) => setNewRoleData({ ...newRoleData, jd_text: value })}
                      style={{ height: '200px', marginBottom: '50px' }}
                    />
                  </div>
                </div>
                <div className="modal-footer">
                  <button
                    type="button"
                    className="btn btn-secondary"
                    onClick={() => setShowAddModal(false)}
                    disabled={submitting}
                  >
                    Cancel
                  </button>
                  <button type="submit" className="btn btn-success" disabled={submitting}>
                    {submitting ? 'Saving...' : 'Save Role'}
                  </button>
                </div>
              </form>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export default RolesPage;