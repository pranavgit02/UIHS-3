import axios from 'axios';

export const BASE_URL = process.env.REACT_APP_API_URL || 'http://localhost:8000';
export const API_HEADERS = { headers: { 'ngrok-skip-browser-warning': 'true' } };
export const CURRENT_FITMENT_METHOD = 'simple_semantic_single_pass_resilient_v2';
export const COMPATIBLE_FITMENT_METHODS = [
  CURRENT_FITMENT_METHOD,
  'simple_semantic_single_pass_v1',
  'fixed_jd_requirement_coverage_multi_pass_v2',
];

export const getInterviewers = () => axios.get(`${BASE_URL}/get-interviewers/`, API_HEADERS);
export const getCandidates = (params = {}) => axios.get(
  `${BASE_URL}/get-candidates/`,
  { ...API_HEADERS, params }
);

export const isCurrentFitmentResult = (result) => Boolean(
  result &&
  COMPATIBLE_FITMENT_METHODS.includes(result.scoring_method) &&
  typeof result.fitment_score === 'number'
);

export const isStaleFitmentResult = (result) => Boolean(
  isCurrentFitmentResult(result) && result.fitment_jd_stale === true
);

export const getCachedFitment = (candidateId) => axios.get(
  `${BASE_URL}/score-fitment/${candidateId}`,
  API_HEADERS
);

export const calculateFitment = (candidateId) => axios.get(
  `${BASE_URL}/score-fitment/${candidateId}?force_rescore=true`,
  API_HEADERS
);

export const getApiErrorDetail = (error, fallback = 'Request failed.') => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string') {
    return { code: '', message: detail, retryAfterSeconds: null };
  }
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    return {
      code: detail.code || '',
      message: detail.message || fallback,
      retryAfterSeconds: detail.retry_after_seconds ?? null,
    };
  }
  if (Array.isArray(detail)) {
    return {
      code: '',
      message: detail.map(item => item?.msg || String(item)).join(' '),
      retryAfterSeconds: null,
    };
  }
  return {
    code: '',
    message: error?.message || fallback,
    retryAfterSeconds: null,
  };
};

export const formatCooldownMessage = (retryAfterSeconds) => {
  const seconds = Number(retryAfterSeconds);
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return 'Fitment API usage is cooling down. Please wait and try again.';
  }
  if (seconds < 60) {
    return `Fitment API usage is cooling down. Try again in about ${Math.ceil(seconds)} seconds.`;
  }
  const minutes = Math.ceil(seconds / 60);
  return `Fitment API usage is cooling down. Try again in about ${minutes} minute${minutes === 1 ? '' : 's'}.`;
};
