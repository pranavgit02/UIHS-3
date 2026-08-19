// src/components/ComparisonSection.js
import React, { useState } from 'react';
import { Radar, Bar } from 'react-chartjs-2';
import html2pdf from 'html2pdf.js/dist/html2pdf.bundle.min.js';
import { FiExternalLink } from 'react-icons/fi';

import {
  Chart as ChartJS,
  RadialLinearScale,
  PointElement,
  LineElement,
  Filler,
  Tooltip,
  Legend,
  CategoryScale,
  LinearScale,
  BarElement
} from 'chart.js';

import './ComparisonSection.css';

ChartJS.register(
  RadialLinearScale,
  PointElement,
  LineElement,
  Filler,
  Tooltip,
  Legend,
  CategoryScale,
  LinearScale,
  BarElement
);

const palette = [
  [75, 123, 236],
  [38, 222, 129],
  [252, 92, 101],
  [165, 94, 234],
];

function sectionCoverage(candidate, sectionName) {
  return Number(candidate?.score_calculation?.[sectionName]?.coverage || 0);
}

function totalRequirements(candidate) {
  const required = Number(candidate?.score_calculation?.required?.total || 0);
  const preferred = Number(candidate?.score_calculation?.preferred?.total || 0);
  return required + preferred;
}

function matchRate(candidate) {
  const total = totalRequirements(candidate);
  return total > 0 ? ((candidate.matched_skills || []).length / total) * 100 : 0;
}

function gapControl(candidate) {
  const total = totalRequirements(candidate);
  const gaps = (candidate.gap_analysis?.major || []).length + (candidate.gap_analysis?.minor || []).length;
  return total > 0 ? Math.max(0, 100 - (gaps / total) * 100) : 0;
}

function ComparisonSection({ candidates }) {
  const [showDetails, setShowDetails] = useState(false);

  if (!candidates || candidates.length === 0) return null;

  const safeCandidates = [...candidates];
  const radarLabels = [
    'Fitment Score',
    'Required Coverage',
    'Preferred Coverage',
    'Matched Requirement Rate',
    'Gap Control',
  ];

  const radarData = {
    labels: radarLabels,
    datasets: safeCandidates.map((candidate, index) => {
      const [r, g, b] = palette[index % palette.length];
      return {
        label: candidate.name || candidate.candidate_id,
        data: [
          Number(candidate.fitment_score || 0),
          sectionCoverage(candidate, 'required'),
          sectionCoverage(candidate, 'preferred'),
          matchRate(candidate),
          gapControl(candidate),
        ],
        fill: true,
        backgroundColor: `rgba(${r}, ${g}, ${b}, 0.18)`,
        borderColor: `rgba(${r}, ${g}, ${b}, 1)`,
        pointBackgroundColor: `rgba(${r}, ${g}, ${b}, 1)`,
      };
    })
  };

  const radarOptions = {
    responsive: true,
    animation: false,
    scales: {
      r: {
        beginAtZero: true,
        min: 0,
        max: 100,
        ticks: { stepSize: 20 }
      }
    },
    plugins: { legend: { position: 'top' } }
  };

  const barData = {
    labels: safeCandidates.map(candidate => candidate.name || candidate.candidate_id),
    datasets: [
      {
        label: 'Fitment Score (%)',
        data: safeCandidates.map(candidate => Number(candidate.fitment_score || 0)),
        backgroundColor: '#4b7bec'
      },
      {
        label: 'Required Coverage (%)',
        data: safeCandidates.map(candidate => sectionCoverage(candidate, 'required')),
        backgroundColor: '#26de81'
      },
      {
        label: 'Preferred Coverage (%)',
        data: safeCandidates.map(candidate => sectionCoverage(candidate, 'preferred')),
        backgroundColor: '#a55eea'
      }
    ]
  };

  const barOptions = {
    responsive: true,
    animation: false,
    scales: { y: { beginAtZero: true, max: 100 } },
    plugins: { legend: { position: 'top' } }
  };

  const exportToPDF = () => {
    const element = document.querySelector('.comparison-container');
    if (!element) return;
    html2pdf().from(element).set({
      margin: 0.3,
      filename: `Comparison_Report_${new Date().toISOString().slice(0, 10)}.pdf`,
      image: { type: 'jpeg', quality: 0.98 },
      html2canvas: { scale: 2, useCORS: true, logging: false },
      jsPDF: { unit: 'in', format: 'letter', orientation: 'landscape' }
    }).save();
  };

  const ranked = [...safeCandidates].sort(
    (left, right) => Number(right.fitment_score || 0) - Number(left.fitment_score || 0)
  );

  return (
    <div className="comparison-container">
      <h3 className="section-title">📊 Candidate Fitment Comparison</h3>

      <div className="chart-section">
        <div className="chart-box"><Radar data={radarData} options={radarOptions} /></div>
        <div className="chart-box"><Bar data={barData} options={barOptions} /></div>
      </div>

      <div className="toggle-btn-container">
        <button onClick={() => setShowDetails(!showDetails)} className="toggle-btn">
          {showDetails ? '🔽 Hide Details' : '🔼 See Brief + Details'}
        </button>
        <button className="export-btn" onClick={exportToPDF}>Download PDF</button>
      </div>

      <div className="numeric-summary">
        <h4>📈 Numeric Summary</h4>
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Fitment %</th>
              <th>Required %</th>
              <th>Preferred %</th>
              <th>Matched</th>
              <th>Minor Gaps</th>
              <th>Major Gaps</th>
            </tr>
          </thead>
          <tbody>
            {ranked.map((candidate, index) => (
              <tr key={candidate.candidate_id || index} className={index === 0 ? 'top-row' : ''}>
                <td>
                  {index === 0 && '🥇 '}
                  {index === 1 && '🥈 '}
                  {index === 2 && '🥉 '}
                  {candidate.name || candidate.candidate_id}
                </td>
                <td>{Number(candidate.fitment_score || 0).toFixed(1)}</td>
                <td>{sectionCoverage(candidate, 'required').toFixed(1)}</td>
                <td>{sectionCoverage(candidate, 'preferred').toFixed(1)}</td>
                <td>{(candidate.matched_skills || []).length}</td>
                <td>{(candidate.gap_analysis?.minor || []).length}</td>
                <td>{(candidate.gap_analysis?.major || []).length}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className={`detail-panel ${showDetails ? 'open' : ''}`}>
        <div className="detail-content">
          {showDetails && (
            <>
              <h4>📋 Skill Gap Table</h4>
              <table className="skill-table">
                <thead>
                  <tr>
                    <th>Candidate</th>
                    <th>Matched Skills</th>
                    <th>Minor Gaps</th>
                    <th>Major Gaps</th>
                  </tr>
                </thead>
                <tbody>
                  {safeCandidates.map((candidate, index) => (
                    <tr key={candidate.candidate_id || index}>
                      <td>{candidate.name || candidate.candidate_id}</td>
                      <td>{(candidate.matched_skills || []).map((skill, i) => <span key={i} className="tag tag-green">{skill}</span>)}</td>
                      <td>{(candidate.gap_analysis?.minor || []).map((skill, i) => <span key={i} className="tag tag-yellow">{skill}</span>)}</td>
                      <td>{(candidate.gap_analysis?.major || []).map((skill, i) => <span key={i} className="tag tag-red">{skill}</span>)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>

              <h4>🧠 Suggestions & Resources</h4>
              <div className="suggestions-grid">
                {safeCandidates.map((candidate, index) => (
                  <div key={candidate.candidate_id || index} className="suggestion-box">
                    <h5>{candidate.name || candidate.candidate_id}</h5>
                    <p><strong>Resume Tips:</strong> {candidate.suggestions?.resume_improvements || '—'}</p>
                    <p><strong>Skills to Add:</strong> {(candidate.suggestions?.skills_to_add || []).join(', ') || '—'}</p>
                    <p><strong>Learning Links:</strong></p>
                    <ul>
                      {(candidate.suggestions?.learning_resources || []).length > 0
                        ? candidate.suggestions.learning_resources.map((resource, i) => (
                            <li key={i}>
                              <a href={resource.resource} target="_blank" rel="noopener noreferrer">
                                {resource.skill} <FiExternalLink style={{ marginLeft: '4px' }} />
                              </a>
                            </li>
                          ))
                        : <li>—</li>}
                    </ul>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

export default ComparisonSection;
