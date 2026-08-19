// src/components/FitmentViewer.js
import React, { useRef } from 'react';
import './FitmentViewer.css';
import GaugeChart from 'react-gauge-chart';
import { Oval } from 'react-loader-spinner';
import html2pdf from 'html2pdf.js/dist/html2pdf.bundle.min.js';
import { FiExternalLink } from 'react-icons/fi';

function CoverageCard({ label, section }) {
  const coverage = section?.coverage ?? 0;
  const hasCounts = Number.isFinite(section?.matched) && Number.isFinite(section?.total);
  const hasWeight = Number.isFinite(section?.weight);
  const meta = [];
  if (hasCounts) meta.push(`${section.matched}/${section.total} matched`);
  if (hasWeight) meta.push(`weight ${Math.round(Number(section.weight) * 100)}%`);

  return (
    <div className="fv-coverage-card">
      <span className="fv-coverage-label">{label}</span>
      <strong className="fv-coverage-value">{Number(coverage).toFixed(1)}%</strong>
      {meta.length > 0 && (
        <span className="fv-coverage-meta">{meta.join(' · ')}</span>
      )}
    </div>
  );
}

function FitmentViewer({ fitmentData, onClose, loading, candidateName }) {
  const contentRef = useRef();

  const handleDownload = () => {
    if (!contentRef.current) return;
    const candidateId = fitmentData?.candidate_id || 'candidate';
    html2pdf()
      .from(contentRef.current)
      .set({
        margin: 0.5,
        filename: `fitment-${candidateId}.pdf`,
        image: { type: 'jpeg', quality: 0.98 },
        html2canvas: { scale: 2 },
        jsPDF: { unit: 'in', format: 'letter', orientation: 'portrait' }
      })
      .save();
  };

  if (loading) {
    return (
      <div className="fv-backdrop">
        <div className="fv-modal fv-center">
          <Oval
            height={60}
            width={60}
            color="#2563eb"
            secondaryColor="#bfdbfe"
            strokeWidth={3}
            strokeWidthSecondary={3}
            visible
            ariaLabel="loading"
          />
          <p className="fv-loading-text">Running compact single-pass fitment analysis…</p>
          <p className="fv-loading-sub">Uses the normal job description directly; no separate fitment-JD generation</p>
        </div>
      </div>
    );
  }

  if (!fitmentData) return null;

  if (fitmentData.status === 'unscored') {
    return (
      <div className="fv-backdrop">
        <div className="fv-modal fv-center">
          <span className="fv-error-icon">ℹ️</span>
          <h3 className="fv-error-title">Fitment Not Calculated</h3>
          <p className="fv-error-msg">{fitmentData.message || 'Use Calculate Fitment to generate the first result.'}</p>
          <button className="fv-btn-close" onClick={onClose}>Close</button>
        </div>
      </div>
    );
  }

  if (fitmentData.error) {
    return (
      <div className="fv-backdrop">
        <div className="fv-modal fv-center">
          <span className="fv-error-icon">⚠️</span>
          <h3 className="fv-error-title">Analysis Failed</h3>
          <p className="fv-error-msg">{fitmentData.error}</p>
          <button className="fv-btn-close" onClick={onClose}>Close</button>
        </div>
      </div>
    );
  }

  const {
    fitment_score = 0,
    scoring_method = '',
    score_calculation = {},
    gap_analysis = {},
    suggestions = {},
    matched_skills = [],
    fitment_jd_stale = false,
  } = fitmentData;

  const minor = gap_analysis?.minor || [];
  const major = gap_analysis?.major || [];
  const skillsToAdd = suggestions?.skills_to_add || [];
  const resources = suggestions?.learning_resources || [];

  const improvements = suggestions?.resume_improvements
    ? suggestions.resume_improvements
        .split(/(?<=[.!?])\s+/)
        .map(item => item.trim())
        .filter(Boolean)
    : [];

  const fitmentLabel =
    fitment_score >= 75 ? { text: 'Strong Fit', cls: 'label-high' } :
    fitment_score >= 50 ? { text: 'Moderate Fit', cls: 'label-mid' } :
                          { text: 'Weak Fit', cls: 'label-low' };

  return (
    <div className="fv-backdrop" onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
      <div className="fv-modal fv-large">
        <div className="fv-header">
          <div>
            <h3 className="fv-title">Fitment Analysis</h3>
            {(candidateName || fitmentData.candidate_id) && (
              <p className="fv-subtitle">
                {candidateName
                  ? `${candidateName} (${fitmentData.candidate_id})`
                  : fitmentData.candidate_id}
              </p>
            )}
          </div>
          <div className="fv-header-actions">
            <button className="fv-btn-download" onClick={handleDownload}>⬇ Download PDF</button>
            <button className="fv-btn-x" onClick={onClose}>×</button>
          </div>
        </div>

        <div className="fv-body" ref={contentRef}>
          {fitment_jd_stale && (
            <div className="fv-stale-warning">
              <strong>Previous JD result *</strong>
              <span>This fitment score was calculated using the previous job description and is retained for reference. Re-score the candidate to update it.</span>
            </div>
          )}

          <div className="fv-gauges fv-gauges-single">
            <div className="fv-gauge-item">
              <GaugeChart
                id={`gauge-fitment-${fitmentData.candidate_id || 'candidate'}`}
                nrOfLevels={20}
                percent={Math.min(Math.max(fitment_score / 100, 0), 1)}
                textColor="#0f172a"
                needleColor="#334155"
                colors={['#ef4444', '#f59e0b', '#22c55e']}
                arcPadding={0.02}
                animate
                formatTextValue={() => `${Number(fitment_score).toFixed(1)}%${fitment_jd_stale ? '*' : ''}`}
              />
              <p className="fv-gauge-label">Fitment Score</p>
              <span className={`fv-fit-label ${fitmentLabel.cls}`}>{fitmentLabel.text}</span>
            </div>
          </div>

          <div className="fv-coverage-grid">
            <CoverageCard label="Required Coverage" section={score_calculation?.required} />
            <CoverageCard label="Preferred Coverage" section={score_calculation?.preferred} />
          </div>

          {(score_calculation?.semantic || score_calculation?.technical) && (
            <div className="fv-coverage-grid">
              <CoverageCard label="Semantic Component" section={score_calculation?.semantic} />
              <CoverageCard label="Technical Component" section={score_calculation?.technical} />
            </div>
          )}

          {scoring_method && (
            <p className="fv-method-note">Scoring method: {scoring_method}</p>
          )}

          <div className="fv-section">
            <h4 className="fv-section-title">
              <span className="fv-section-dot dot-green" />
              Matched Skills
              <span className="fv-count">{matched_skills.length}</span>
            </h4>
            {matched_skills.length > 0 ? (
              <div className="fv-tags">
                {matched_skills.map((skill, index) => (
                  <span key={`${skill}-${index}`} className="fv-tag tag-green">{skill}</span>
                ))}
              </div>
            ) : (
              <p className="fv-empty-note">No matched skills identified.</p>
            )}
          </div>

          <div className="fv-section">
            <h4 className="fv-section-title">
              <span className="fv-section-dot dot-yellow" />
              Minor Gaps
              <span className="fv-count">{minor.length}</span>
            </h4>
            {minor.length > 0 ? (
              <div className="fv-tags">
                {minor.map((skill, index) => (
                  <span key={`${skill}-${index}`} className="fv-tag tag-yellow">{skill}</span>
                ))}
              </div>
            ) : (
              <p className="fv-empty-note">No minor gaps identified.</p>
            )}
          </div>

          <div className="fv-section">
            <h4 className="fv-section-title">
              <span className="fv-section-dot dot-red" />
              Major Gaps
              <span className="fv-count">{major.length}</span>
            </h4>
            {major.length > 0 ? (
              <div className="fv-tags">
                {major.map((skill, index) => (
                  <span key={`${skill}-${index}`} className="fv-tag tag-red">{skill}</span>
                ))}
              </div>
            ) : (
              <p className="fv-empty-note">No major gaps identified.</p>
            )}
          </div>

          <div className="fv-section">
            <h4 className="fv-section-title">
              <span className="fv-section-dot dot-blue" />
              Resume Improvement Suggestions
            </h4>
            {improvements.length > 0 ? (
              <ul className="fv-suggestion-list">
                {improvements.map((item, index) => <li key={index}>{item}</li>)}
              </ul>
            ) : (
              <p className="fv-empty-note">No suggestions available.</p>
            )}
          </div>

          {skillsToAdd.length > 0 && (
            <div className="fv-section">
              <h4 className="fv-section-title">
                <span className="fv-section-dot dot-blue" />
                Skills to Add
              </h4>
              <div className="fv-tags">
                {skillsToAdd.map((skill, index) => (
                  <span key={`${skill}-${index}`} className="fv-tag tag-blue">{skill}</span>
                ))}
              </div>
            </div>
          )}

          <div className="fv-section">
            <h4 className="fv-section-title">
              <span className="fv-section-dot dot-purple" />
              Learning Resources
            </h4>
            {resources.length > 0 ? (
              <ul className="fv-resource-list">
                {resources.map((resource, index) => {
                  const domain = resource.resource
                    ?.replace(/^https?:\/\//, '')
                    .split('/')[0];
                  return (
                    <li key={index} className="fv-resource-item">
                      {resource.resource ? (
                        <a
                          href={resource.resource}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="fv-resource-link"
                        >
                          {resource.skill}
                          <FiExternalLink className="fv-ext-icon" />
                        </a>
                      ) : (
                        <span className="fv-resource-nolink">{resource.skill || 'Resource unavailable'}</span>
                      )}
                      {domain && <span className="fv-resource-domain">{domain}</span>}
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="fv-empty-note">No resources available.</p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export default FitmentViewer;
