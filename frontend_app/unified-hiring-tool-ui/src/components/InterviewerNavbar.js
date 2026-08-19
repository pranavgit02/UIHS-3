import React from 'react';
import { NavLink, useParams, useNavigate } from 'react-router-dom';
import './InterviewerNavbar.css';

function InterviewerNavbar() {
  const { userId } = useParams();
  const navigate = useNavigate();

  const handleLogout = () => {
    localStorage.removeItem('user');
    navigate('/');
  };

  const getLinkClass = ({ isActive }) =>
    isActive ? 'interviewer-nav-link interviewer-active-link' : 'interviewer-nav-link';

  return (
    <nav className="interviewer-navbar">
      <div className="interviewer-navbar-logo">
        <span className="interviewer-logo-bold">Mirafra</span>
        <span className="interviewer-logo-highlight">Technologies</span>
      </div>

      <div className="interviewer-navbar-links">
        <NavLink
          to={`/interviewer/${userId}/dashboard`}
          className={getLinkClass}
        >
          Dashboard
        </NavLink>

        <NavLink
          to={`/interviewer/${userId}/fitment`}
          className={getLinkClass}
        >
          Fitment
        </NavLink>

        <NavLink
          to={`/interviewer/${userId}/compare`}
          className={getLinkClass}
        >
          Compare
        </NavLink>

        <NavLink
          to={`/interviewer/${userId}/interviews`}
          className={getLinkClass}
        >
          Interview
        </NavLink>

        <NavLink
          to={`/interviewer/${userId}/assistant`}
          className={({ isActive }) =>
            isActive
              ? 'interviewer-nav-link interviewer-assistant-tab interviewer-active-link'
              : 'interviewer-nav-link interviewer-assistant-tab'
          }
        >
          AI Assistant
        </NavLink>
      </div>

      <div className="interviewer-navbar-actions">
        <button
          onClick={handleLogout}
          className="interviewer-logout-button"
        >
          Logout
        </button>
      </div>
    </nav>
  );
}

export default InterviewerNavbar;
