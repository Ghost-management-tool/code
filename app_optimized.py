import os
import html
import hashlib
import hmac
import secrets
import smtplib
import uuid
import time
import logging
import threading
import re
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage

import streamlit as st
from dotenv import load_dotenv
from pymongo import MongoClient, ReturnDocument, ASCENDING, DESCENDING
from streamlit_autorefresh import st_autorefresh

try:
    from azure.communication.email import EmailClient
except ImportError:
    EmailClient = None
try:
    from azure.storage.blob import (
        BlobSasPermissions,
        BlobServiceClient,
        ContentSettings,
        generate_blob_sas,
    )
except ImportError:
    BlobServiceClient = None
    ContentSettings = None
    BlobSasPermissions = None
    generate_blob_sas = None

load_dotenv()

APP_TITLE = "Change Management Portal"
MONGODB_URI = os.getenv("MONGODB_URI", "")
MONGODB_DB = os.getenv("MONGODB_DB", "change_management")
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USERNAME)
SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").lower() == "true"
REFRESH_MS = int(os.getenv("DASHBOARD_REFRESH_MS", "2000"))
SESSION_TIMEOUT_SECONDS = int(os.getenv("SESSION_TIMEOUT_SECONDS", "1800"))
SEED_DEMO_USERS = os.getenv("SEED_DEMO_USERS", "false").lower() == "true"
PASSWORD_ITERATIONS = int(os.getenv("PASSWORD_ITERATIONS", "600000"))
AZURE_EMAIL_CONNECTION_STRING = os.getenv("AZURE_EMAIL_CONNECTION_STRING", "")
AZURE_EMAIL_SENDER = os.getenv("AZURE_EMAIL_SENDER", "")
APP_PORTAL_URL = os.getenv("APP_PORTAL_URL", "")
BLOB_STORAGE_ENABLED = os.getenv("BLOB_STORAGE_ENABLED", "true").lower() == "true"
AZURE_STORAGE_ACCOUNT_NAME = os.getenv("AZURE_STORAGE_ACCOUNT_NAME", "").strip()
AZURE_STORAGE_ACCOUNT_URL = os.getenv(
    "AZURE_STORAGE_ACCOUNT_URL",
    f"https://{AZURE_STORAGE_ACCOUNT_NAME}.blob.core.windows.net" if AZURE_STORAGE_ACCOUNT_NAME else "",
).rstrip("/")
AZURE_STORAGE_CONTAINER_NAME = os.getenv("AZURE_STORAGE_CONTAINER_NAME", "changeflow-evidence").strip()
AZURE_STORAGE_SAS_EXPIRY_MINUTES = max(1, min(15, int(os.getenv("AZURE_STORAGE_SAS_EXPIRY_MINUTES", "5"))))
AZURE_STORAGE_ACCOUNT_KEY = os.getenv("AZURE_STORAGE_ACCOUNT_KEY", "").strip()
EMAIL_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="changeflow-email")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
LOGGER = logging.getLogger("changeflow")
EMAIL_MAX_ATTEMPTS = int(os.getenv("EMAIL_MAX_ATTEMPTS", "5"))
EMAIL_WORKER_INTERVAL_SECONDS = int(os.getenv("EMAIL_WORKER_INTERVAL_SECONDS", "30"))
MAX_FILE_BYTES = 1 * 1024 * 1024
MAX_ATTACHMENTS = 3
ALLOWED_TYPES = {"image/png", "image/jpeg"}
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg"}
DEFAULT_MANAGER_EMAIL = "shivampancholi36@gmail.com"

st.set_page_config(page_title=APP_TITLE, page_icon="🔐", layout="wide")


def now():
    """Return a naive UTC datetime for consistent MongoDB datetime arithmetic."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def normalize_datetime(dt):
    """Normalize MongoDB/application datetimes to naive UTC."""
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def normalize_request(r):
    """Provide safe defaults for older MongoDB change-request documents."""
    r = dict(r)
    r.setdefault("request_no", "N/A")
    r.setdefault("description_of_change", "")
    r.setdefault("business_security_justification", "")
    r.setdefault("originating_team", "Not specified")
    r.setdefault("severity", "Low")
    r.setdefault("workflow_manager_email", "")
    r.setdefault("requester_email", "")
    r.setdefault("requester_name", "Unknown")
    r.setdefault("status", "PENDING")
    r.setdefault("current_approval_level", 1)
    r.setdefault("approvals", [])
    r.setdefault("attachments", [])
    r.setdefault("manager_remarks", "")
    r.setdefault("implementer_email", "")
    r.setdefault("implementer_name", "")
    r.setdefault("implementation_status", "NOT_STARTED")
    r.setdefault("implementation_remarks", "")
    r.setdefault("implementation_updates", [])
    r.setdefault("implementation_update_count", len(r.get("implementation_updates", [])))
    r.setdefault("implementation_issue", "")
    r.setdefault("implementation_submitted_at", None)
    r.setdefault("implementation_submitted_by", "")
    r.setdefault("manager_closure_status", "PENDING")
    r.setdefault("manager_closure_remarks", "")
    r.setdefault("created_at", None)
    r.setdefault("updated_at", None)
    r.setdefault("actioned_at", None)
    r.setdefault("actioned_by", "")
    r.setdefault("expires_at", None)
    return r

def apply_professional_ui():
    st.markdown(
        """
        <style>
        :root {
            --green:#86bc25;
            --green-dark:#6f9d18;
            --black:#111111;
            --ink:#202124;
            --muted:#667085;
            --bg:#f5f6f7;
            --card:#ffffff;
            --border:#dfe2e5;
        }

        .stApp { background:var(--bg); color:var(--ink); }
        .block-container { max-width:1480px; padding:0.45rem 2rem 2.25rem; }
        #MainMenu, footer, header { visibility:hidden; height:0; }
        [data-testid="stSidebar"] { display:none; }

        h1,h2,h3,h4 { color:var(--black); letter-spacing:-.025em; }
        p, label { color:#4b5563; }

        /* Clean enterprise top bar */
        .topbar {
            background:#111111;
            border:1px solid #222;
            border-radius:0 0 12px 12px;
            padding:13px 18px;
            box-shadow:0 5px 18px rgba(0,0,0,.08);
            margin:-0.65rem -0.1rem 10px;
        }
        .brand-row { display:flex; align-items:center; justify-content:space-between; gap:18px; }
        .brand { font-weight:850; font-size:21px; color:#fff; letter-spacing:-.03em; }
        .brand small { display:block; color:#cfd3d6; font-size:9px; font-weight:700; letter-spacing:.1em; text-transform:uppercase; margin-top:2px; }
        .user-chip { background:#1d1d1d; border:1px solid #333; padding:7px 11px; border-radius:9px; text-align:right; }
        .user-chip strong { display:block; font-size:12px; color:#fff; }
        .user-chip span { color:#c7c9cc; font-size:10px; }

        /* White navigation buttons with green/black accents */
        div[data-testid="column"] button {
            border-radius:8px !important;
            min-height:38px !important;
            font-weight:700 !important;
            border:1px solid #d8dcdf !important;
            background:#fff !important;
            color:#171717 !important;
            box-shadow:0 1px 3px rgba(0,0,0,.04) !important;
            transition:all .15s ease !important;
        }
        div[data-testid="column"] button:hover {
            border-color:var(--green) !important;
            color:#111 !important;
            box-shadow:0 3px 9px rgba(0,0,0,.09) !important;
            transform:translateY(-1px);
        }
        button[aria-label="Dashboard"],
        button[aria-label="New Change Request"],
        button[aria-label="My Requests"],
        button[aria-label="Approval Queue"],
        button[aria-label="History"],
        button[aria-label="Assigned Requests"],
        button[aria-label="All Requests"],
        button[aria-label="Audit History"],
        button[aria-label="Login Activity"],
        button[aria-label="Notifications"] {
            background:#fff !important;
            color:#171717 !important;
            border-color:#d8dcdf !important;
        }
        button[aria-label="Dashboard"]:focus,
        button[aria-label="New Change Request"]:focus,
        button[aria-label="My Requests"]:focus,
        button[aria-label="Approval Queue"]:focus,
        button[aria-label="History"]:focus,
        button[aria-label="Assigned Requests"]:focus,
        button[aria-label="All Requests"]:focus,
        button[aria-label="Audit History"]:focus,
        button[aria-label="Login Activity"]:focus,
        button[aria-label="Notifications"]:focus {
            border-color:var(--green) !important;
            box-shadow:0 0 0 2px rgba(134,188,37,.16) !important;
        }
        button[aria-label="Sign out"] { background:#fff !important; color:#111 !important; border-color:#555 !important; }
        button[aria-label="Sign out"]:hover { background:#f5f5f5 !important; border-color:#111 !important; }

        /* Main action buttons: white/black/green */
        .stButton > button, .stFormSubmitButton > button {
            border-radius:8px;
            min-height:40px;
            font-weight:750;
            border:1px solid #cfd3d6;
            background:#fff;
            color:#111;
            box-shadow:0 1px 3px rgba(0,0,0,.05);
        }
        .stButton > button:hover, .stFormSubmitButton > button:hover {
            border-color:var(--green);
            color:#111;
            background:#fff;
            box-shadow:0 3px 10px rgba(0,0,0,.09);
        }
        .stButton > button[kind="primary"], .stFormSubmitButton > button {
            background:var(--green);
            border-color:var(--green);
            color:#111;
        }
        .stButton > button[kind="primary"]:hover, .stFormSubmitButton > button:hover {
            background:#79aa20;
            border-color:#79aa20;
            color:#111;
        }

        /* Hero */
        .hero {
            background:#fff;
            color:var(--black);
            border:1px solid var(--border);
            border-left:5px solid var(--green);
            border-radius:10px;
            padding:20px 24px;
            margin:8px 0 16px;
            box-shadow:0 3px 12px rgba(0,0,0,.04);
        }
        .hero h1 { color:#111; margin:0 0 3px; font-size:27px; }
        .hero p { color:#667085; margin:0; font-size:13px; }

        /* Cards / metrics */
        div[data-testid="stMetric"] { background:#fff; border:1px solid var(--border); border-radius:10px; padding:13px 16px; box-shadow:0 2px 8px rgba(0,0,0,.035); }
        div[data-testid="stMetricLabel"] { color:#667085; font-size:11px; font-weight:650; }
        div[data-testid="stMetricValue"] { color:#111; font-weight:850; }
        div[data-testid="stExpander"] { background:#fff; border:1px solid var(--border); border-radius:10px; margin:7px 0; overflow:hidden; }
        div[data-testid="stVerticalBlockBorderWrapper"] { background:#fff; border:1px solid var(--border); border-radius:10px; }

        /* Inputs */
        /* Soft, light enterprise form controls */
        div[data-baseweb="input"] > div,
        div[data-baseweb="textarea"] > div,
        div[data-baseweb="select"] > div {
            border-radius:7px;
            border:1px solid #d8dde3 !important;
            background:#ffffff !important;
            box-shadow:none !important;
        }
        div[data-baseweb="input"] input,
        div[data-baseweb="textarea"] textarea,
        div[data-baseweb="select"] input {
            background:#ffffff !important;
            color:#202124 !important;
            -webkit-text-fill-color:#202124 !important;
        }
        div[data-baseweb="select"] [role="combobox"] {
            background:#ffffff !important;
            color:#202124 !important;
        }
        div[data-baseweb="input"] input::placeholder,
        div[data-baseweb="textarea"] textarea::placeholder {
            color:#98a2b3 !important;
            opacity:1 !important;
        }
        div[data-baseweb="input"] > div:hover,
        div[data-baseweb="textarea"] > div:hover,
        div[data-baseweb="select"] > div:hover {
            border-color:#b9c1c9 !important;
            background:#ffffff !important;
        }
        div[data-baseweb="input"] > div:focus-within,
        div[data-baseweb="textarea"] > div:focus-within,
        div[data-baseweb="select"] > div:focus-within {
            border-color:var(--green) !important;
            background:#ffffff !important;
            box-shadow:0 0 0 2px rgba(134,188,37,.14) !important;
        }
        div[data-baseweb="input"] > div:focus-within input,
        div[data-baseweb="textarea"] > div:focus-within textarea,
        div[data-baseweb="select"] > div:focus-within [role="combobox"] {
            background:#ffffff !important;
        }
        /* All forms and form controls stay clean white */
        [data-testid="stForm"],
        [data-testid="stForm"] > div,
        [data-testid="stForm"] section,
        .stForm,
        .stFileUploader,
        [data-testid="stFileUploaderDropzone"],
        [data-testid="stFileUploaderDropzoneInstructions"],
        [data-testid="stFileUploaderDropzone"] > div {
            background:#ffffff !important;
        }
        [data-testid="stFileUploaderDropzone"] {
            border:1px dashed #cfd3d6 !important;
            border-radius:8px !important;
        }
        [data-testid="stFileUploaderDropzone"]:hover {
            border-color:var(--green) !important;
            background:#ffffff !important;
        }
        [data-baseweb="popover"],
        [data-baseweb="menu"],
        [role="listbox"],
        [role="option"] {
            background:#ffffff !important;
            color:#202124 !important;
        }
        [data-baseweb="menu"] [aria-selected="true"],
        [role="option"][aria-selected="true"] {
            background:#f3f7ed !important;
        }
        .stTextInput, .stTextArea, .stSelectbox, .stMultiSelect, .stFileUploader { margin-bottom:.25rem; }

        /* Single-screen login page: no page scroll, no extra Streamlit chrome */
        body:has(.login-wrap), body:has(.login-wrap) html {
            overflow:hidden !important;
            height:100vh !important;
        }
        body:has(.login-wrap) [data-testid="stHeader"],
        body:has(.login-wrap) [data-testid="stToolbar"],
        body:has(.login-wrap) [data-testid="stDecoration"],
        body:has(.login-wrap) footer,
        body:has(.login-wrap) [data-testid="stSidebar"] {
            display:none !important;
        }
        body:has(.login-wrap) .main,
        body:has(.login-wrap) [data-testid="stAppViewContainer"],
        body:has(.login-wrap) [data-testid="stMain"] {
            min-height:100vh !important;
            height:100vh !important;
            overflow:hidden !important;
        }
        body:has(.login-wrap) .block-container {
            width:100% !important;
            max-width:100% !important;
            min-height:100vh !important;
            height:100vh !important;
            padding:0 !important;
            margin:0 !important;
            overflow:hidden !important;
        }
        .login-wrap {
            position:fixed;
            inset:0;
            width:100vw;
            height:100vh;
            min-height:100vh;
            display:flex;
            align-items:center;
            justify-content:center;
            padding:18px;
            margin:0;
            overflow:hidden;
            box-sizing:border-box;
        }
        .login-shell { width:420px; max-width:calc(100vw - 36px); }
        .login-card {
            background:#fff;
            border:1px solid #dfe2e5;
            border-top:4px solid var(--green);
            border-radius:10px;
            padding:21px 26px 15px;
            box-shadow:0 14px 38px rgba(0,0,0,.09);
        }
        .login-brand { font-size:28px; line-height:1.05; font-weight:850; color:#111; margin:0 0 5px; }
        .login-brand span { color:var(--green); }
        .login-sub { color:#667085; font-size:11px; line-height:1.35; margin:0 0 11px; }
        .login-card [data-testid="stForm"] { border:0; padding:0; }
        .login-card [data-testid="stForm"] > div { gap:.25rem !important; }
        .login-card .stTextInput { margin-bottom:1px !important; }
        .login-card div[data-baseweb="input"] > div { min-height:38px !important; }
        .login-card div[data-baseweb="input"] input { font-size:13px !important; }
        .login-card .stTextInput label { margin-bottom:2px !important; font-size:12px !important; }
        .login-card .stFormSubmitButton { margin-top:3px; }
        .login-card .stFormSubmitButton button { min-height:40px; width:100%; }
        .trust { color:#7a7f85; font-size:9px; text-align:center; margin-top:7px; }


        /* Request-card experience */
        .request-card {
            background:#fff;
            border:1px solid #e1e5e8;
            border-radius:14px;
            padding:18px 20px;
            margin:10px 0 14px;
            box-shadow:0 3px 14px rgba(16,24,40,.045);
            transition:all .16s ease;
        }
        .request-card:hover {
            border-color:#cfd6da;
            box-shadow:0 7px 22px rgba(16,24,40,.075);
            transform:translateY(-1px);
        }
        .request-card-top {
            display:flex;
            align-items:flex-start;
            justify-content:space-between;
            gap:16px;
            margin-bottom:12px;
        }
        .request-id {
            font-size:17px;
            font-weight:850;
            color:#111;
            margin:0;
        }
        .request-summary {
            color:#475467;
            font-size:12px;
            line-height:1.45;
            margin-top:3px;
        }
        .request-pill {
            display:inline-flex;
            align-items:center;
            padding:5px 9px;
            border-radius:999px;
            background:#f4f7f1;
            border:1px solid #dce8ce;
            color:#42620f;
            font-size:10px;
            font-weight:800;
            white-space:nowrap;
        }
        .request-meta {
            display:grid;
            grid-template-columns:repeat(4,minmax(0,1fr));
            gap:8px;
            margin:12px 0;
        }
        .request-meta-item {
            background:#f8f9fa;
            border:1px solid #edf0f2;
            border-radius:9px;
            padding:9px 11px;
        }
        .request-meta-label {
            color:#667085;
            font-size:9px;
            font-weight:750;
            text-transform:uppercase;
            letter-spacing:.05em;
        }
        .request-meta-value {
            color:#202124;
            font-size:11px;
            font-weight:700;
            margin-top:3px;
            word-break:break-word;
        }
        .request-action-strip {
            border-top:1px solid #edf0f2;
            padding-top:11px;
            margin-top:11px;
            color:#667085;
            font-size:11px;
        }
        @media(max-width:800px) {
            .request-meta { grid-template-columns:repeat(2,minmax(0,1fr)); }
            .request-card-top { flex-direction:column; }
        }


        /* Force all native Streamlit form controls to stay white in light theme */
        [data-testid="stTextInput"] input,
        [data-testid="stTextArea"] textarea,
        [data-testid="stNumberInput"] input,
        [data-testid="stDateInput"] input,
        [data-testid="stTimeInput"] input,
        [data-testid="stSelectbox"] [data-baseweb="select"],
        [data-testid="stSelectbox"] [data-baseweb="select"] > div,
        [data-testid="stMultiSelect"] [data-baseweb="select"],
        [data-testid="stMultiSelect"] [data-baseweb="select"] > div {
            background:#fff !important;
            color:#202124 !important;
            -webkit-text-fill-color:#202124 !important;
        }
        [data-testid="stTextInput"] input:disabled,
        [data-testid="stTextArea"] textarea:disabled,
        [data-testid="stNumberInput"] input:disabled {
            background:#f8f9fa !important;
            color:#667085 !important;
        }
        [data-testid="stForm"] {
            background:#fff !important;
            border:1px solid #e1e5e8 !important;
            border-radius:12px !important;
            padding:18px !important;
        }
        [data-testid="stForm"] label,
        [data-testid="stWidgetLabel"] p {
            color:#344054 !important;
            font-weight:650 !important;
        }



        /* Role-specific dashboard system */
        .role-hero {
            background:#111;
            color:#fff;
            border-radius:14px;
            padding:20px 22px;
            margin:8px 0 16px;
            border-left:5px solid var(--green);
            box-shadow:0 5px 18px rgba(0,0,0,.08);
        }
        .role-hero-title { font-size:23px; font-weight:850; margin:0; }
        .role-hero-sub { color:#cfd3d6; font-size:11px; margin-top:4px; }
        .dashboard-card {
            background:#fff;
            border:1px solid #e1e5e8;
            border-radius:14px;
            padding:16px 17px;
            min-height:118px;
            box-shadow:0 3px 14px rgba(16,24,40,.045);
        }
        .dashboard-card-title {
            color:#667085;
            font-size:10px;
            font-weight:800;
            text-transform:uppercase;
            letter-spacing:.06em;
        }
        .dashboard-card-value {
            color:#111;
            font-size:28px;
            font-weight:850;
            margin-top:5px;
        }
        .dashboard-card-note {
            color:#98a2b3;
            font-size:10px;
            margin-top:2px;
        }
        .dashboard-section-title {
            color:#111;
            font-size:15px;
            font-weight:800;
            margin:18px 0 8px;
        }

        /* Notification cards — same visual system as request cards */
        .notification-card {
            background:#fff;
            border:1px solid #e1e5e8;
            border-left:4px solid #d8dde3;
            border-radius:14px;
            padding:15px 17px;
            margin:9px 0 12px;
            box-shadow:0 3px 14px rgba(16,24,40,.045);
            transition:all .16s ease;
        }
        .notification-card:hover {
            border-color:#cfd6da;
            box-shadow:0 7px 22px rgba(16,24,40,.07);
            transform:translateY(-1px);
        }
        .notification-card.unread {
            border-left-color:var(--green);
            background:#fbfdf8;
        }
        .notification-card.read {
            border-left-color:#d8dde3;
        }
        .notification-head {
            display:flex;
            align-items:flex-start;
            justify-content:space-between;
            gap:14px;
        }
        .notification-title {
            color:#111;
            font-size:13px;
            font-weight:800;
            line-height:1.35;
        }
        .notification-message {
            color:#475467;
            font-size:11px;
            line-height:1.55;
            margin-top:7px;
            white-space:pre-line;
        }
        .notification-time {
            color:#98a2b3;
            font-size:9px;
            white-space:nowrap;
            margin-top:2px;
        }
        .notification-status {
            display:inline-flex;
            align-items:center;
            padding:4px 8px;
            border-radius:999px;
            background:#f4f7f1;
            border:1px solid #dce8ce;
            color:#42620f;
            font-size:9px;
            font-weight:800;
            margin-top:9px;
        }


        .notification-card + div[data-testid="stVerticalBlock"] {
            margin-top:-5px;
            margin-bottom:8px;
        }

        /* Status / alerts */
        div[data-testid="stAlert"] { border-radius:8px; border-width:1px; }
        [data-testid="stToast"] { border-radius:8px !important; }

        @media (max-width:900px) {
            .block-container { padding-left:1rem; padding-right:1rem; }
            .brand-row { align-items:flex-start; }
            .user-chip { display:none; }
            .topbar { margin-left:-1rem; margin-right:-1rem; border-radius:0; }
        }

        /* Requester experience refresh */
        .requester-page-marker + div { margin-top:0 !important; }
        .requester-section-title {
            display:flex; align-items:center; gap:10px; margin:8px 0 14px;
            color:#111; font-weight:850; font-size:18px; letter-spacing:-.02em;
        }
        .requester-section-title .step {
            width:28px; height:28px; border-radius:9px; display:inline-flex;
            align-items:center; justify-content:center; background:#eef7df;
            color:#5d8615; font-size:13px; border:1px solid #d6e9b5;
        }
        .requester-form-intro {
            background:linear-gradient(135deg,#111 0%,#1d1d1d 72%,#293518 100%);
            border-radius:14px; padding:20px 22px; margin:4px 0 14px;
            border-left:6px solid var(--green); box-shadow:0 10px 28px rgba(17,17,17,.12);
        }
        .requester-form-intro h2 { color:#fff; margin:0 0 5px; font-size:25px; }
        .requester-form-intro p { color:#d7d9dc; margin:0; font-size:12px; }
        .requester-help-grid {
            display:grid; grid-template-columns:repeat(3,1fr); gap:9px; margin:0 0 14px;
        }
        .requester-help-item {
            background:#fff; border:1px solid var(--border); border-radius:10px;
            padding:10px 12px; color:#4b5563; font-size:11px;
            box-shadow:0 2px 8px rgba(0,0,0,.03);
        }
        .requester-help-item strong { display:block; color:#111; font-size:12px; margin-bottom:2px; }
        .requester-nav-spacer { height:2px; }
        div[data-testid="stForm"] {
            background:linear-gradient(180deg,#ffffff 0%,#fbfcfa 100%) !important;
            border:1px solid #d9e2cd !important;
            border-top:4px solid var(--green) !important;
            border-radius:14px !important; padding:22px 24px 18px !important;
            box-shadow:0 10px 28px rgba(17,17,17,.07) !important;
        }
        div[data-testid="stForm"] label { font-weight:750 !important; color:#344054 !important; }
        @media (max-width:850px) {
            .requester-help-grid { grid-template-columns:1fr; }
        }

        /* Request detail popup */
        .request-card-actions {
            display:flex; justify-content:flex-end; align-items:center;
            gap:8px; margin:-1px 2px 8px;
        }
        .popup-header {
            background:linear-gradient(135deg,#111 0%,#1d1d1d 72%,#283518 100%);
            border-left:6px solid var(--green); color:#fff;
            border-radius:13px; padding:16px 18px; margin:0 0 14px;
        }
        .popup-request-id { font-size:22px; font-weight:850; letter-spacing:-.02em; }
        .popup-request-status {
            display:inline-flex; margin-top:7px; padding:5px 9px;
            border-radius:999px; background:rgba(134,188,37,.16);
            border:1px solid rgba(134,188,37,.48); color:#dff4b8;
            font-size:10px; font-weight:850;
        }
        .popup-grid {
            display:grid; grid-template-columns:repeat(3,minmax(0,1fr));
            gap:9px; margin:0 0 12px;
        }
        .popup-field {
            background:#fff; border:1px solid #dfe6d7; border-radius:10px;
            padding:10px 11px; min-height:58px;
            box-shadow:0 2px 8px rgba(16,24,40,.035);
        }
        .popup-field.wide { grid-column:span 3; }
        .popup-label {
            color:#7b8798; font-size:9px; font-weight:850;
            letter-spacing:.065em; text-transform:uppercase; margin-bottom:4px;
        }
        .popup-value {
            color:#202124; font-size:12px; font-weight:620;
            line-height:1.5; white-space:pre-wrap; word-break:break-word;
        }
        .popup-section-title {
            color:#111; font-size:14px; font-weight:850;
            margin:15px 0 8px; padding-bottom:6px;
            border-bottom:2px solid #e6eedc;
        }
        .popup-approval {
            display:flex; align-items:flex-start; gap:10px; background:#fff;
            border:1px solid #dfe6d7; border-radius:10px;
            padding:9px 11px; margin:6px 0;
        }
        .popup-level {
            width:28px; height:28px; border-radius:8px;
            display:flex; align-items:center; justify-content:center;
            background:#eef7df; color:#527812; font-size:11px;
            font-weight:850; flex:0 0 auto;
        }
        .popup-approval-main { color:#202124; font-size:11px; font-weight:750; }
        .popup-approval-sub { color:#667085; font-size:10px; margin-top:2px; }
        div[data-testid="stDialog"] > div { max-width:1050px !important; }
        div[data-testid="stDialog"] [data-testid="stVerticalBlock"] { gap:.55rem; }
        @media(max-width:850px) {
            .popup-grid { grid-template-columns:1fr; }
            .popup-field.wide { grid-column:span 1; }
        }

        /* Consistent role interface v7 */
        body:has(.role-dashboard-anchor) .block-container { padding-top:.5rem !important; }
        .role-dashboard-anchor { height:0; margin:0; padding:0; }
        div[data-testid="stVerticalBlockBorderWrapper"] {
            position:relative;
        }
        div[data-testid="stVerticalBlockBorderWrapper"] > div {
            overflow:visible;
        }
        .request-pill { white-space:nowrap; }

        /* Visible requester form controls */
        body:has(.requester-form-anchor) div[data-baseweb="input"] > div,
        body:has(.requester-form-anchor) div[data-baseweb="textarea"] > div,
        body:has(.requester-form-anchor) div[data-baseweb="select"] > div,
        body:has(.requester-form-anchor) [data-testid="stFileUploaderDropzone"] {
            border:2px solid #596273 !important;
            background:#fff !important;
            box-shadow:0 2px 7px rgba(16,24,40,.08) !important;
        }
        body:has(.requester-form-anchor) div[data-baseweb="input"] > div:focus-within,
        body:has(.requester-form-anchor) div[data-baseweb="textarea"] > div:focus-within,
        body:has(.requester-form-anchor) div[data-baseweb="select"] > div:focus-within {
            border-color:var(--green) !important;
            box-shadow:0 0 0 3px rgba(134,188,37,.18) !important;
        }

        /* Implementation progress timeline */
        .progress-table { border:1px solid #dfe6d7; border-radius:10px; overflow:hidden; margin-bottom:12px; }
        .progress-row { display:grid; grid-template-columns:50px minmax(260px,1fr) 180px 170px; border-top:1px solid #e6ebe2; background:#fff; }
        .progress-row:first-child { border-top:0; }
        .progress-row > div { padding:9px 10px; font-size:10px; color:#344054; line-height:1.45; word-break:break-word; }
        .progress-head { background:#eef7df; }
        .progress-head > div { font-weight:850; color:#456611; text-transform:uppercase; letter-spacing:.04em; }
        .progress-entry-box { background:#f8fbf4; border:1px solid #d8e7c4; border-radius:12px; padding:13px 15px; margin:12px 0; }
        @media(max-width:850px) { .progress-row { grid-template-columns:36px 1fr; } .progress-row > div:nth-child(3), .progress-row > div:nth-child(4) { grid-column:2; } }

        /* Use ChangeFlow's validated 1 MB / 3-file message instead of Streamlit's server default helper. */
        [data-testid="stFileUploaderDropzoneInstructions"] { display:none !important; }
        [data-testid="stFileUploaderDropzone"] small { display:none !important; }
        </style>
        """, unsafe_allow_html=True,
    )

def top_nav(db, user):
    unread = 0 if user["role"] == "ADMIN" else db.notifications.count_documents({"recipient_email": user["email"], "read": False})
    user_line = user["role"] if user["role"] == "ADMIN" else f"{user['role']} · 🔔 {unread} unread"
    st.markdown(
        f"""<div class="topbar"><div class="brand-row">
        <div class="brand">ChangeFlow <small>Enterprise Change Management Portal</small></div>
        <div class="user-chip"><strong>👤 {user['name']}</strong><span>{user_line}</span></div>
        </div></div>""",
        unsafe_allow_html=True,
    )

    if user["role"] == "REQUESTER":
        menu_items = [
            ("Dashboard", "▦  Dashboard"),
            ("New Change Request", "＋  New Request"),
            ("My Requests", "▤  My Requests"),
            ("History", "◴  History"),
            ("Notifications", f"●  Notifications ({unread})"),
        ]
    elif user["role"] == "MANAGER":
        menu_items = [
            ("Dashboard", "▦  Dashboard"),
            ("Approval Queue", "✓  Approval Queue"),
            ("My Actions", "▤  My Actions"),
            ("History", "◴  History"),
            ("Notifications", f"●  Notifications ({unread})"),
        ]
    elif user["role"] == "IMPLEMENTER":
        menu_items = [
            ("Dashboard", "▦  Dashboard"),
            ("Assigned Requests", "⚙  Assigned Requests"),
            ("History", "◴  History"),
            ("Notifications", f"●  Notifications ({unread})"),
        ]
    else:
        menu_items = [
            ("Dashboard", "▦  Dashboard"),
            ("All Requests", "▤  All Requests"),
            ("Add User", "＋  Add User"),
        ]

    current_page = st.session_state.get("page", menu_items[0][0])
    valid_pages = [item[0] for item in menu_items]
    if current_page not in valid_pages:
        current_page = valid_pages[0]
    cols = st.columns(len(menu_items) + 1, gap="small")
    for index, (page_name, label) in enumerate(menu_items):
        if cols[index].button(
            label,
            key=f"nav_{user['role']}_{index}",
            use_container_width=True,
            type="primary" if page_name == current_page else "secondary",
        ):
            st.session_state["page"] = page_name
            st.rerun()
    if cols[-1].button("↪  Sign out", key="top_signout", use_container_width=True):
        logout(db, user, st.session_state.get("session_id"))
        st.session_state.pop("user", None)
        st.session_state.pop("session_id", None)
        st.session_state.pop("page", None)
        st.rerun()
    if user["role"] == "REQUESTER":
        st.markdown('<div class="requester-nav-spacer"></div>', unsafe_allow_html=True)
    return current_page

def password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash:
        return False
    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            _, iterations, salt_hex, digest_hex = stored_hash.split("$", 3)
            candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations))
            return hmac.compare_digest(candidate.hex(), digest_hex)
        except (ValueError, TypeError):
            return False
    legacy = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy, stored_hash)

@st.cache_resource(show_spinner=False)
def get_blob_service_client():
    """Authenticate to private Blob Storage using the server-side Storage Account key."""
    if not BLOB_STORAGE_ENABLED:
        raise RuntimeError("Blob Storage is disabled. Set BLOB_STORAGE_ENABLED=true.")
    if not AZURE_STORAGE_ACCOUNT_NAME or not AZURE_STORAGE_ACCOUNT_URL:
        raise RuntimeError("AZURE_STORAGE_ACCOUNT_NAME or AZURE_STORAGE_ACCOUNT_URL is not configured.")
    if not AZURE_STORAGE_ACCOUNT_KEY:
        raise RuntimeError("AZURE_STORAGE_ACCOUNT_KEY is not configured.")
    if not AZURE_STORAGE_CONTAINER_NAME:
        raise RuntimeError("AZURE_STORAGE_CONTAINER_NAME is not configured.")
    if BlobServiceClient is None:
        raise RuntimeError("azure-storage-blob package is required.")
    return BlobServiceClient(
        account_url=AZURE_STORAGE_ACCOUNT_URL,
        credential=AZURE_STORAGE_ACCOUNT_KEY,
    )

def sanitize_blob_filename(filename):
    name = os.path.basename(filename or "evidence")
    stem, dot, extension = name.rpartition(".")
    if not dot:
        stem, extension = name, "bin"
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._") or "evidence"
    safe_extension = re.sub(r"[^A-Za-z0-9]+", "", extension).lower() or "bin"
    return f"{safe_stem[:80]}.{safe_extension[:10]}"


def upload_evidence_to_blob(uploaded, request_no, evidence_source, uploaded_by, created_at):
    """Upload one evidence file to a private container and return MongoDB metadata."""
    if not BLOB_STORAGE_ENABLED:
        raise RuntimeError("Blob Storage must be enabled for new evidence uploads.")
    safe_name = sanitize_blob_filename(uploaded.name)
    source = evidence_source.upper()
    blob_name = f"{source.lower()}/{request_no}/{uuid.uuid4().hex}-{safe_name}"
    payload = uploaded.getvalue()
    blob_client = get_blob_service_client().get_blob_client(
        container=AZURE_STORAGE_CONTAINER_NAME,
        blob=blob_name,
    )
    blob_client.upload_blob(
        payload,
        overwrite=False,
        content_settings=ContentSettings(content_type=uploaded.type),
        metadata={"request_no": request_no, "evidence_source": source},
        max_concurrency=2,
    )
    return {
        "request_no": request_no,
        "original_filename": uploaded.name,
        "content_type": uploaded.type,
        "size_bytes": len(payload),
        "storage_type": "AZURE_BLOB",
        "storage_account": AZURE_STORAGE_ACCOUNT_NAME,
        "container_name": AZURE_STORAGE_CONTAINER_NAME,
        "blob_name": blob_name,
        "created_at": created_at,
        "uploaded_by": uploaded_by,
        "uploaded_role": source,
        "evidence_source": source,
    }


def delete_blob_safely(attachment):
    if attachment.get("storage_type") != "AZURE_BLOB" or not attachment.get("blob_name"):
        return
    try:
        get_blob_service_client().get_blob_client(
            container=attachment.get("container_name") or AZURE_STORAGE_CONTAINER_NAME,
            blob=attachment["blob_name"],
        ).delete_blob(delete_snapshots="include")
    except Exception:
        LOGGER.exception("Unable to clean up blob %s", attachment.get("blob_name"))


def generate_evidence_sas_url(attachment, download=False):
    """Generate an HTTPS-only, read-only user-delegation SAS for exactly one blob."""
    if attachment.get("storage_type") != "AZURE_BLOB" or not attachment.get("blob_name"):
        return None
    current = datetime.now(timezone.utc)
    expiry = current + timedelta(minutes=AZURE_STORAGE_SAS_EXPIRY_MINUTES)
    filename = sanitize_blob_filename(attachment.get("original_filename") or "evidence")
    token = generate_blob_sas(
        account_name=AZURE_STORAGE_ACCOUNT_NAME,
        container_name=attachment.get("container_name") or AZURE_STORAGE_CONTAINER_NAME,
        blob_name=attachment["blob_name"],
        account_key=AZURE_STORAGE_ACCOUNT_KEY,
        permission=BlobSasPermissions(read=True),
        start=current - timedelta(minutes=1),
        expiry=expiry,
        protocol="https",
        content_disposition=f'attachment; filename="{filename}"' if download else None,
        content_type=attachment.get("content_type") if not download else None,
        cache_control="no-store, no-cache, max-age=0, must-revalidate",
    )
    encoded_blob = quote(attachment["blob_name"], safe="/")
    return (
        f"{AZURE_STORAGE_ACCOUNT_URL}/"
        f"{attachment.get('container_name') or AZURE_STORAGE_CONTAINER_NAME}/"
        f"{encoded_blob}?{token}"
    )


def can_view_request_evidence(user, request):
    """Authorize request/evidence access for all roles without failing on legacy null fields."""
    if not isinstance(user, dict) or not isinstance(request, dict):
        return False

    def normalized_email(value):
        return str(value or "").strip().lower()

    role = str(user.get("role") or "").strip().upper()
    email = normalized_email(user.get("email"))
    if not role or not email:
        return False

    if role == "ADMIN":
        return True

    if role == "REQUESTER":
        return normalized_email(request.get("requester_email")) == email

    if role == "MANAGER":
        for step in request.get("approval_steps") or []:
            if isinstance(step, dict) and normalized_email(step.get("approver_email")) == email:
                return True
        return False

    if role == "IMPLEMENTER":
        assigned = normalized_email(request.get("implementer_email"))
        if assigned:
            return assigned == email
        return str(request.get("status") or "").strip().upper() == "APPROVED"

    return False

@st.cache_resource(show_spinner=False)
def get_db():
    if not MONGODB_URI:
        raise RuntimeError("MONGODB_URI is missing.")
    client = MongoClient(
        MONGODB_URI,
        serverSelectionTimeoutMS=10000,
        connectTimeoutMS=10000,
        socketTimeoutMS=20000,
        maxPoolSize=20,
        minPoolSize=1,
        maxIdleTimeMS=120000,
        retryWrites=False,
    )
    client.admin.command("ping")
    db = client[MONGODB_DB]
    db.users.create_index([("email", ASCENDING)], unique=True)
    db.users.create_index([("role", ASCENDING), ("active", ASCENDING), ("name", ASCENDING)])
    db.change_requests.create_index([("request_no", ASCENDING)], unique=True)
    db.change_requests.create_index([("requester_email", ASCENDING), ("created_at", DESCENDING)])
    db.change_requests.create_index([("workflow_manager_email", ASCENDING), ("status", ASCENDING), ("updated_at", DESCENDING)])
    db.change_requests.create_index([("implementer_email", ASCENDING), ("status", ASCENDING), ("updated_at", DESCENDING)])
    db.change_requests.create_index([("status", ASCENDING), ("implementation_claimed_at", DESCENDING), ("updated_at", DESCENDING)])
    db.change_requests.create_index([("implementation_updates.author_email", ASCENDING), ("updated_at", DESCENDING)])
    db.change_requests.create_index([("approval_steps.approver_email", ASCENDING), ("status", ASCENDING), ("updated_at", DESCENDING)])
    db.change_requests.create_index([("status", ASCENDING), ("expires_at", ASCENDING)])
    db.notifications.create_index([("recipient_email", ASCENDING), ("read", ASCENDING), ("created_at", DESCENDING)])
    db.email_outbox.create_index([("status", ASCENDING), ("next_attempt_at", ASCENDING), ("created_at", ASCENDING)])
    db.email_outbox.create_index([("request_no", ASCENDING), ("created_at", DESCENDING)])
    db.email_outbox.create_index([("recipient", ASCENDING), ("created_at", DESCENDING)])
    db.audit_history.create_index([("request_no", ASCENDING), ("created_at", DESCENDING)])
    db.login_history.create_index([("email", ASCENDING), ("login_time", DESCENDING)])
    db.login_history.create_index([("session_id", ASCENDING)], unique=True)
    db.attachments.create_index([("request_no", ASCENDING), ("created_at", DESCENDING)])
    db.attachments.create_index([("storage_type", ASCENDING), ("blob_name", ASCENDING)], sparse=True)
    db.counters.create_index([("_id", ASCENDING)])
    return db

@st.cache_data(ttl=60, show_spinner=False)
def active_users_by_role(role):
    db = get_db()
    return list(db.users.find(
        {"role": role, "active": {"$ne": False}},
        {"_id": 0, "name": 1, "email": 1, "role": 1, "department": 1},
    ).sort("name", ASCENDING))


def migrate_workflow_schema(db):
    """One-time, backward-compatible cleanup of the removed preferred-manager field."""
    migration_id = "remove_preferred_manager_any_one_v1"
    if db.schema_migrations.find_one({"_id": migration_id}):
        return
    # Preserve ownership for requests already beyond initial approval.
    for request in db.change_requests.find(
        {"workflow_manager_email": {"$exists": False}, "status": {"$nin": ["PENDING_APPROVAL", "DRAFT"]}},
        {"manager_email": 1},
    ):
        manager = request.get("manager_email")
        if manager:
            db.change_requests.update_one({"_id": request["_id"]}, {"$set": {"workflow_manager_email": manager}})
    # Pending legacy requests become any-one approval requests; old preferred owner is removed.
    for request in db.change_requests.find({"status": "PENDING_APPROVAL"}, {"approval_steps": 1}):
        steps=[]
        for step in request.get("approval_steps", []):
            item=dict(step)
            if item.get("status") in {"NOT_STARTED", "PENDING"}:
                item["status"]="PENDING"
            steps.append(item)
        db.change_requests.update_one(
            {"_id": request["_id"]},
            {"$set": {"approval_steps": steps, "approval_mode": "ANY_ONE"},
             "$unset": {"manager_email": "", "preferred_manager_email": "", "original_manager_email": ""}},
        )
    db.change_requests.update_many({}, {"$unset": {"manager_email": "", "preferred_manager_email": "", "original_manager_email": ""}})
    db.schema_migrations.insert_one({"_id": migration_id, "applied_at": now()})


def migrate_role_based_implementation(db):
    """Migrate legacy manager-assignment workflow to role-based implementer claiming."""
    migration_id = "role_based_implementer_claim_v1"
    if db.schema_migrations.find_one({"_id": migration_id}):
        return

    # Approved but unassigned requests become available to every active implementer.
    db.change_requests.update_many(
        {"status": "APPROVED", "$or": [{"implementer_email": None}, {"implementer_email": ""}, {"implementer_email": {"$exists": False}}]},
        {"$set": {"implementation_assignment_mode": "ROLE_CLAIM", "implementation_status": "AVAILABLE", "updated_at": now()},
         "$unset": {"workflow_manager_email": "", "workflow_manager_name": "", "manager_closure_status": "", "manager_closure_remarks": ""}},
    )

    # Existing assignments remain with their current implementer, but no manager review is required.
    db.change_requests.update_many(
        {"implementer_email": {"$nin": [None, ""]}, "status": "IMPLEMENTATION_IN_PROGRESS"},
        {"$set": {"implementation_assignment_mode": "ROLE_CLAIM", "implementation_claimed_at": now()},
         "$unset": {"workflow_manager_email": "", "workflow_manager_name": "", "manager_closure_status": "", "manager_closure_remarks": ""}},
    )

    # Legacy submissions waiting for manager review are finalized from the implementer's recorded outcome.
    for request in db.change_requests.find({"status": "IMPLEMENTATION_SUBMITTED"}, {"implementation_status": 1}):
        final_status = "COMPLETED" if request.get("implementation_status") == "SUCCESS" else "IMPLEMENTATION_FAILED"
        db.change_requests.update_one(
            {"_id": request["_id"]},
            {"$set": {"status": final_status, "implementation_assignment_mode": "ROLE_CLAIM", "updated_at": now(), "actioned_at": now()},
             "$unset": {"workflow_manager_email": "", "workflow_manager_name": "", "manager_closure_status": "", "manager_closure_remarks": ""}},
        )

    # Manager ownership fields are no longer used anywhere in the workflow.
    db.change_requests.update_many(
        {},
        {"$unset": {"workflow_manager_email": "", "workflow_manager_name": "", "manager_closure_status": "", "manager_closure_remarks": ""}},
    )
    db.schema_migrations.insert_one({"_id": migration_id, "applied_at": now()})

def seed_users(db):
    demo_users = [
        {"email": "requester@demo.com", "name": "Demo Requester", "role": "REQUESTER", "department": "Technology"},
        {"email": DEFAULT_MANAGER_EMAIL, "name": "Shivam Pancholi", "role": "MANAGER", "department": "Enterprise Security"},
        {"email": "admin@demo.com", "name": "Demo Admin", "role": "ADMIN", "department": "Technology"},
        {"email": "implementer@demo.com", "name": "Demo Implementer", "role": "IMPLEMENTER", "department": "Technology"},
    ]
    for user in demo_users:
        db.users.update_one(
            {"email": user["email"]},
            {"$setOnInsert": {**user, "password_hash": password_hash("ChangeMe123!"), "created_at": now()}},
            upsert=True,
        )
    db.counters.update_one({"_id": "change_request"}, {"$setOnInsert": {"sequence": 0}}, upsert=True)


def next_request_no(db):
    doc = db.counters.find_one_and_update(
        {"_id": "change_request"}, {"$inc": {"sequence": 1}}, upsert=True, return_document=ReturnDocument.AFTER
    )
    return f"CR-{doc['sequence']:06d}"


def add_audit(db, request_no, action, actor_email, details=""):
    db.audit_history.insert_one({
        "request_no": request_no, "action": action, "actor_email": actor_email,
        "details": details, "created_at": now()
    })


def add_notification(db, recipient, title, message, request_no=None):
    db.notifications.insert_one({
        "recipient_email": recipient, "title": title, "message": message,
        "request_no": request_no, "read": False, "created_at": now()
    })


def send_email(to_addresses, subject, body):
    recipients = sorted(set(x.strip() for x in to_addresses if x and x.strip()))
    if not recipients:
        return False, "No recipients", ""
    if not AZURE_EMAIL_CONNECTION_STRING:
        return False, "AZURE_EMAIL_CONNECTION_STRING is missing", ""
    if not AZURE_EMAIL_SENDER:
        return False, "AZURE_EMAIL_SENDER is missing", ""
    if EmailClient is None:
        return False, "azure-communication-email package is unavailable", ""
    try:
        message = {
            "senderAddress": AZURE_EMAIL_SENDER,
            "recipients": {"to": [{"address": address} for address in recipients]},
            "content": {"subject": subject, "plainText": body},
        }
        result = EmailClient.from_connection_string(
            AZURE_EMAIL_CONNECTION_STRING
        ).begin_send(message).result()
        result = result or {}
        status = str(result.get("status", "")).lower()
        operation_id = str(result.get("id", ""))
        if status not in {"succeeded", "success"}:
            return False, f"Azure email status={result.get('status')}; error={result.get('error')}", operation_id
        return True, f"Azure email status={result.get('status')}", operation_id
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}", ""


def _retry_delay_seconds(attempts):
    schedule = [30, 60, 120, 300, 600]
    return schedule[min(max(attempts - 1, 0), len(schedule) - 1)]


def _deliver_outbox_item(db, outbox_id):
    """Claim and deliver one durable email-outbox item."""
    claimed_at = now()
    item = db.email_outbox.find_one_and_update(
        {
            "_id": outbox_id,
            "status": {"$in": ["PENDING", "RETRY"]},
            "attempts": {"$lt": EMAIL_MAX_ATTEMPTS},
        },
        {"$set": {"status": "SENDING", "last_attempt_at": claimed_at, "updated_at": claimed_at},
         "$inc": {"attempts": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if not item:
        return

    success, detail, operation_id = send_email(
        [item["recipient"]], item["subject"], item["body"]
    )
    finished_at = now()
    if success:
        db.email_outbox.update_one(
            {"_id": outbox_id},
            {"$set": {
                "status": "SENT",
                "sent_at": finished_at,
                "updated_at": finished_at,
                "azure_operation_id": operation_id,
                "last_result": detail,
                "last_error": None,
            }},
        )
        LOGGER.info("Email sent request=%s recipient=%s operation=%s", item.get("request_no"), item.get("recipient"), operation_id)
    else:
        attempts = int(item.get("attempts", 1))
        exhausted = attempts >= EMAIL_MAX_ATTEMPTS
        next_attempt = finished_at + timedelta(seconds=_retry_delay_seconds(attempts))
        db.email_outbox.update_one(
            {"_id": outbox_id},
            {"$set": {
                "status": "FAILED" if exhausted else "RETRY",
                "next_attempt_at": next_attempt,
                "updated_at": finished_at,
                "azure_operation_id": operation_id,
                "last_error": detail,
            }},
        )
        LOGGER.error("Email failed request=%s recipient=%s attempt=%s error=%s", item.get("request_no"), item.get("recipient"), attempts, detail)


def process_pending_emails(db, batch_size=20):
    """Requeue due emails so App Service restarts do not lose notifications."""
    due = list(
        db.email_outbox.find(
            {
                "status": {"$in": ["PENDING", "RETRY"]},
                "attempts": {"$lt": EMAIL_MAX_ATTEMPTS},
                "next_attempt_at": {"$lte": now()},
            },
            {"_id": 1},
        ).sort("created_at", ASCENDING).limit(batch_size)
    )
    for item in due:
        EMAIL_EXECUTOR.submit(_deliver_outbox_item, db, item["_id"])


def recover_stuck_email_jobs(db):
    """Return abandoned SENDING jobs to RETRY after an App Service restart."""
    cutoff = now() - timedelta(minutes=5)
    db.email_outbox.update_many(
        {"status": "SENDING", "last_attempt_at": {"$lt": cutoff}},
        {"$set": {"status": "RETRY", "next_attempt_at": now(), "updated_at": now(),
                  "last_error": "Recovered after interrupted email worker."}},
    )


@st.cache_resource(show_spinner=False)
def start_email_outbox_worker():
    """Start one lightweight polling worker per App Service process."""
    stop_event = threading.Event()

    def worker_loop():
        LOGGER.info("Email outbox worker started; interval=%ss", EMAIL_WORKER_INTERVAL_SECONDS)
        while not stop_event.is_set():
            try:
                db = get_db()
                recover_stuck_email_jobs(db)
                process_pending_emails(db, batch_size=50)
            except Exception:
                LOGGER.exception("Email outbox worker cycle failed")
            stop_event.wait(max(10, EMAIL_WORKER_INTERVAL_SECONDS))

    thread = threading.Thread(
        target=worker_loop,
        name="changeflow-email-outbox-worker",
        daemon=True,
    )
    thread.start()
    return stop_event, thread


def notify(db, recipients, title, message, request_no=None, subject=None):
    """Save in-app notifications immediately and email through a durable outbox."""
    unique_recipients = sorted(set(x.strip().lower() for x in recipients if x and x.strip()))
    created_at = now()
    for recipient in unique_recipients:
        add_notification(db, recipient, title, message, request_no)
        outbox = {
            "request_no": request_no,
            "recipient": recipient,
            "subject": subject or title,
            "body": message,
            "status": "PENDING",
            "attempts": 0,
            "next_attempt_at": created_at,
            "created_at": created_at,
            "updated_at": created_at,
            "azure_operation_id": None,
            "last_error": None,
        }
        result = db.email_outbox.insert_one(outbox)
        EMAIL_EXECUTOR.submit(_deliver_outbox_item, db, result.inserted_id)
    if not unique_recipients:
        return False, "No recipients"
    return True, "Email queued for durable delivery"


def user_name(db, email, fallback="User"):
    if not email:
        return fallback
    user = db.users.find_one({"email": email.lower()}, {"name": 1})
    return (user or {}).get("name") or fallback


def email_body(db, recipient_email, role_name, message):
    greeting = user_name(db, recipient_email, role_name)
    portal = f"\n\nOpen ChangeFlow Portal:\n{APP_PORTAL_URL}" if APP_PORTAL_URL else ""
    return f"Dear {greeting},\n\n{message}{portal}\n\nRegards,\nChangeFlow Notification Service"


def create_change(db, requester, data, uploaded_files):
    request_no = next_request_no(db)
    approval_steps = [{"level": level, "approver_email": email, "status": "PENDING", "acted_at": None, "acted_by": None, "remarks": ""}
                      for level, email in enumerate(data["approval_emails"], start=1)]
    created = now(); expires = created + timedelta(days=7)
    doc = {
        "request_no": request_no, "requester_email": requester["email"], "requester_name": requester["name"],
        "approval_mode": "ANY_ONE", "implementation_assignment_mode": "ROLE_CLAIM",
        "description_of_change": data["description_of_change"], "business_security_justification": data["business_security_justification"],
        "originating_team": data["originating_team"], "severity": data["severity"], "status": "PENDING_APPROVAL",
        "current_approval_level": 1, "approval_steps": approval_steps, "implementer_email": None, "implementer_name": None,
        "implementation_claimed_at": None, "implementation_claimed_by": None, "implementation_status": "NOT_STARTED", "implementation_remarks": "", "implementation_issue": "",
        "implementation_submitted_at": None, "implementation_submitted_by": None, "manager_closure_status": "PENDING",
        "manager_closure_remarks": "", "manager_remarks": "", "created_at": created, "updated_at": created,
        "expires_at": expires, "actioned_at": None, "actioned_by": None,
    }
    attachment_records = []
    try:
        for uploaded in uploaded_files:
            attachment_records.append(
                upload_evidence_to_blob(
                    uploaded, request_no, "REQUESTER", requester["email"], created
                )
            )
        db.change_requests.insert_one(doc)
        if attachment_records:
            db.attachments.insert_many(attachment_records)
    except Exception:
        for attachment in attachment_records:
            delete_blob_safely(attachment)
        db.attachments.delete_many({"request_no": request_no, "created_at": created})
        db.change_requests.delete_one({"request_no": request_no})
        raise
    add_audit(db, request_no, "CHANGE_CREATED", requester["email"], "Any one selected approver may decide")
    message=(f"A new change request requires your decision.\n\nRequest Number: {request_no}\nRequester: {requester['name']} ({requester['email']})"
             f"\nSeverity: {data['severity']}\nDescription: {data['description_of_change']}\n\nThe first selected manager to approve or reject completes the initial decision.")
    results=[]
    for email in data["approval_emails"]:
        results.append(notify(db,[email],f"Action required: {request_no}",email_body(db,email,"Manager",message),request_no,subject=f"Action Required: {request_no} awaiting approval"))
    return request_no, results

def next_approval_index(request):
    for i, step in enumerate(request.get("approval_steps", [])):
        if step["status"] == "PENDING":
            return i
    return None


def decide_change(db, request_no, approver, decision, remarks=""):
    request = db.change_requests.find_one({"request_no": request_no})
    if not request or request.get("status") != "PENDING_APPROVAL":
        return False, "Request has already been actioned or does not exist."
    if not any(
        step.get("approver_email", "").lower() == approver["email"].lower()
        and step.get("status") == "PENDING"
        for step in request.get("approval_steps", [])
    ):
        return False, "You are not an active approver for this request."
    if decision == "REJECT" and not remarks.strip():
        return False, "Remarks are mandatory when rejecting a request."

    decided_at = now()
    updated_steps = []
    for step in request.get("approval_steps", []):
        item = dict(step)
        if item.get("approver_email", "").lower() == approver["email"].lower():
            item.update({
                "status": "APPROVED" if decision == "APPROVE" else "REJECTED",
                "acted_at": decided_at,
                "acted_by": approver["email"],
                "remarks": remarks.strip(),
            })
        elif item.get("status") == "PENDING":
            item.update({
                "status": "NOT_REQUIRED",
                "acted_at": decided_at,
                "acted_by": approver["email"],
                "remarks": "Another selected manager decided first.",
            })
        updated_steps.append(item)

    final_status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    update = {
        "approval_steps": updated_steps,
        "status": final_status,
        "updated_at": decided_at,
        "actioned_at": decided_at,
        "actioned_by": approver["email"],
        "manager_remarks": remarks.strip(),
    }
    if decision == "APPROVE":
        update.update({
            "implementation_assignment_mode": "ROLE_CLAIM",
            "implementation_status": "AVAILABLE",
            "implementer_email": None,
            "implementer_name": None,
            "implementation_claimed_at": None,
            "implementation_claimed_by": None,
        })

    result = db.change_requests.update_one(
        {"_id": request["_id"], "status": "PENDING_APPROVAL"},
        {"$set": update, "$unset": {"workflow_manager_email": "", "workflow_manager_name": ""}},
    )
    if result.modified_count != 1:
        return False, "Another manager already actioned this request."

    add_audit(
        db,
        request_no,
        "CHANGE_APPROVED" if decision == "APPROVE" else "CHANGE_REJECTED",
        approver["email"],
        remarks.strip() or "First manager decision recorded",
    )

    requester_message = (
        f"Change request {request_no} was {final_status.lower()} by "
        f"{approver.get('name', approver['email'])}.\n\n"
        f"Remarks: {remarks.strip() or 'No remarks provided.'}"
    )
    notify(
        db,
        [request["requester_email"]],
        f"Request {final_status.lower()}: {request_no}",
        email_body(db, request["requester_email"], "Requester", requester_message),
        request_no,
        subject=f"Change Request {final_status.title()}: {request_no}",
    )

    if decision == "APPROVE":
        implementers = active_users_by_role("IMPLEMENTER")
        implementation_message = (
            f"Change request {request_no} has been approved and is available for implementation.\n\n"
            f"Severity: {request.get('severity', '')}\n"
            f"Description: {request.get('description_of_change', '')}\n\n"
            "The first implementer to accept this request becomes responsible for implementation."
        )
        for implementer in implementers:
            notify(
                db,
                [implementer["email"]],
                f"Implementation available: {request_no}",
                email_body(db, implementer["email"], "Implementer", implementation_message),
                request_no,
                subject=f"Implementation Available: {request_no}",
            )

    other_managers = [
        step.get("approver_email")
        for step in request.get("approval_steps", [])
        if step.get("approver_email", "").lower() != approver["email"].lower()
    ]
    for email in other_managers:
        info = (
            f"Change request {request_no} was already {final_status.lower()} by "
            f"{approver.get('name', approver['email'])}. No further manager action is required."
        )
        notify(
            db,
            [email],
            f"No further action: {request_no}",
            email_body(db, email, "Manager", info),
            request_no,
            subject=f"No Further Action Required: {request_no}",
        )
    return True, f"Request {final_status.lower()} successfully."

def claim_implementation(db, request_no, implementer):
    """Atomically assign an approved request to the first implementer who accepts it."""
    claimed_at = now()
    request = db.change_requests.find_one_and_update(
        {
            "request_no": request_no,
            "status": "APPROVED",
            "$or": [
                {"implementer_email": None},
                {"implementer_email": ""},
                {"implementer_email": {"$exists": False}},
            ],
        },
        {"$set": {
            "implementer_email": implementer["email"],
            "implementer_name": implementer["name"],
            "implementation_claimed_at": claimed_at,
            "implementation_claimed_by": implementer["email"],
            "status": "IMPLEMENTATION_IN_PROGRESS",
            "implementation_status": "IN_PROGRESS",
            "implementation_remarks": "",
            "implementation_issue": "",
            "updated_at": claimed_at,
        }},
        return_document=ReturnDocument.AFTER,
    )
    if not request:
        current = db.change_requests.find_one({"request_no": request_no}, {"implementer_email": 1, "status": 1})
        if current and current.get("implementer_email"):
            return False, "This request has already been accepted by another implementer."
        return False, "This request is no longer available for implementation."

    add_audit(db, request_no, "IMPLEMENTATION_CLAIMED", implementer["email"], "Accepted from implementer role queue")
    requester_message = (
        f"Change request {request_no} has been accepted for implementation by "
        f"{implementer.get('name', implementer['email'])}."
    )
    notify(
        db,
        [request["requester_email"]],
        f"Implementation accepted: {request_no}",
        email_body(db, request["requester_email"], "Requester", requester_message),
        request_no,
        subject=f"Implementation Accepted: {request_no}",
    )
    return True, "Request accepted for implementation."

def add_implementation_progress_update(db, request_no, implementer, comment):
    comment = comment.strip()
    if not comment:
        return False, "Progress comment is required."
    if len(comment) > 2000:
        return False, "Progress comment must be 2,000 characters or fewer."

    request = db.change_requests.find_one({"request_no": request_no})
    if not request:
        return False, "Request not found."
    if request.get("status") != "IMPLEMENTATION_IN_PROGRESS":
        return False, "Progress comments can be added only while implementation is in progress."
    if request.get("implementer_email", "").lower() != implementer["email"].lower():
        return False, "Only the implementer who accepted this request can add progress comments."

    updates = request.get("implementation_updates", [])
    if len(updates) >= 10:
        return False, "Maximum 10 progress comments are allowed for this request."

    created_at = now()
    update = {
        "sequence": len(updates) + 1,
        "comment": comment,
        "author_email": implementer["email"],
        "author_name": implementer.get("name", implementer["email"]),
        "created_at": created_at,
    }
    result = db.change_requests.update_one(
        {
            "_id": request["_id"],
            "status": "IMPLEMENTATION_IN_PROGRESS",
            "implementer_email": implementer["email"],
            "$or": [
                {"implementation_update_count": {"$lt": 10}},
                {"implementation_update_count": {"$exists": False}},
            ],
        },
        {
            "$push": {"implementation_updates": update},
            "$inc": {"implementation_update_count": 1},
            "$set": {"updated_at": created_at},
        },
    )
    if result.modified_count != 1:
        return False, "The request already has 10 comments or changed before submission. Refresh and try again."

    add_audit(db, request_no, "IMPLEMENTATION_PROGRESS_UPDATED", implementer["email"], comment)

    recipients = {request.get("requester_email")}
    for step in request.get("approval_steps", []):
        if step.get("status") in {"APPROVED", "REJECTED"} and step.get("acted_by"):
            recipients.add(step.get("acted_by"))
    recipients.discard(None)
    recipients.discard("")
    message = (
        f"A progress update was added to change request {request_no} by "
        f"{implementer.get('name', implementer['email'])}.\n\n"
        f"Update #{update['sequence']}: {comment}"
    )
    for recipient in recipients:
        notify(
            db,
            [recipient],
            f"Implementation progress: {request_no}",
            email_body(db, recipient, "User", message),
            request_no,
            subject=f"Implementation Progress Update: {request_no}",
        )
    return True, "Progress comment added successfully."


def submit_implementation_update(db, request_no, implementer, outcome, remarks, uploaded_files=None):
    request = db.change_requests.find_one({"request_no": request_no})
    if not request:
        return False, "Request not found."
    if request.get("implementer_email", "").lower() != implementer["email"].lower():
        return False, "This request is assigned to another implementer."
    if request.get("status") != "IMPLEMENTATION_IN_PROGRESS":
        return False, "This request is not awaiting implementation."
    if not remarks.strip():
        return False, "Implementation remarks are mandatory."

    submitted_at = now()
    final_status = "COMPLETED" if outcome == "SUCCESS" else "IMPLEMENTATION_FAILED"
    uploaded_files = uploaded_files or []
    attachment_records = []
    inserted_attachment_ids = []
    try:
        for uploaded in uploaded_files:
            attachment_records.append(
                upload_evidence_to_blob(
                    uploaded, request_no, "IMPLEMENTER", implementer["email"], submitted_at
                )
            )
        if attachment_records:
            inserted_attachment_ids = db.attachments.insert_many(attachment_records).inserted_ids

        result = db.change_requests.update_one(
            {
                "_id": request["_id"],
                "status": "IMPLEMENTATION_IN_PROGRESS",
                "implementer_email": implementer["email"],
            },
            {"$set": {
                "status": final_status,
                "implementation_status": outcome,
                "implementation_remarks": remarks.strip(),
                "implementation_issue": "",
                "implementation_submitted_at": submitted_at,
                "implementation_submitted_by": implementer["email"],
                "updated_at": submitted_at,
                "actioned_at": submitted_at,
                "actioned_by": implementer["email"],
            }},
        )
        if result.modified_count != 1:
            raise RuntimeError("The request changed before your submission. Refresh and try again.")
    except Exception as exc:
        if inserted_attachment_ids:
            db.attachments.delete_many({"_id": {"$in": inserted_attachment_ids}})
        for attachment in attachment_records:
            delete_blob_safely(attachment)
        return False, str(exc)

    action = "IMPLEMENTATION_COMPLETED" if outcome == "SUCCESS" else "IMPLEMENTATION_FAILED"
    details = remarks.strip()
    if uploaded_files:
        details += f" | Implementer evidence files: {len(uploaded_files)}"
    add_audit(db, request_no, action, implementer["email"], details)

    outcome_text = "successfully implemented" if outcome == "SUCCESS" else "could not be implemented"
    requester_message = (
        f"Change request {request_no} was {outcome_text} by "
        f"{implementer.get('name', implementer['email'])}.\n\n"
        f"Implementation remarks: {remarks.strip()}"
    )
    notify(
        db,
        [request["requester_email"]],
        f"Implementation result: {request_no}",
        email_body(db, request["requester_email"], "Requester", requester_message),
        request_no,
        subject=f"Implementation Result: {request_no}",
    )
    return True, "Implementation result submitted and requester notified."

def manager_close_implementation(db, request_no, manager, decision, remarks=""):
    return False, "Manager implementation review is no longer part of this workflow."

def expire_requests(db):
    current = now()
    expired = list(db.change_requests.find({"status": "PENDING_APPROVAL", "expires_at": {"$lt": current}}))
    for request in expired:
        result = db.change_requests.update_one(
            {"_id": request["_id"], "status": "PENDING_APPROVAL"},
            {"$set": {"status": "EXPIRED", "updated_at": current, "actioned_at": current, "actioned_by": "SYSTEM"}},
        )
        if result.modified_count:
            add_audit(db, request["request_no"], "CHANGE_EXPIRED", "SYSTEM", "No action within 7 days")
            recipients = [request["requester_email"]] + [step.get("approver_email") for step in request.get("approval_steps", []) if step.get("approver_email")]
            for recipient in set(x for x in recipients if x):
                notify(db, [recipient], f"{request['request_no']} EXPIRED", email_body(db, recipient, "User", f"{request['request_no']} expired because no approval action was taken within 7 days."), request["request_no"], subject=f"Change Request Expired: {request['request_no']}")


def authenticate(db, email, password):
    user=db.users.find_one({"email":email.strip().lower(),"active":{"$ne":False}})
    if not user or not verify_password(password,user.get("password_hash","")): return None
    if not user.get("password_hash","").startswith("pbkdf2_sha256$"):
        new_hash=password_hash(password); db.users.update_one({"_id":user["_id"]},{"$set":{"password_hash":new_hash}}); user["password_hash"]=new_hash
    return user

def record_login(db, user, action, session_id=None):
    sid = session_id or str(uuid.uuid4())
    db.login_history.insert_one({
        "session_id": sid, "employee_id": user.get("employee_id"), "name": user["name"],
        "email": user["email"], "department": user.get("department"), "role": user["role"],
        "action": action, "login_time": now(), "last_seen": now(),
        "logout_time": now() if action == "LOGOUT" else None,
        "session_status": "CLOSED" if action == "LOGOUT" else "ACTIVE"
    })
    return sid


def heartbeat(db, session_id):
    db.login_history.update_one({"session_id": session_id, "session_status": "ACTIVE"}, {"$set": {"last_seen": now()}})


def logout(db, user, session_id):
    if session_id:
        db.login_history.update_one({"session_id": session_id, "session_status": "ACTIVE"}, {"$set": {"logout_time": now(), "last_seen": now(), "session_status": "CLOSED"}})
        add_audit(db, None, "LOGOUT", user["email"], "User logged out")


def fmt_dt(value):
    if not value:
        return "-"
    return value.astimezone().strftime("%d %b %Y, %I:%M %p") if value.tzinfo else value.strftime("%d %b %Y, %I:%M %p")


def status_badge(status):
    mapping = {"PENDING_APPROVAL": "🟡", "APPROVED": "🟢", "IMPLEMENTATION_SUBMITTED": "🔵", "IMPLEMENTATION_IN_PROGRESS": "🛠️", "COMPLETED": "✅", "REJECTED": "🔴", "EXPIRED": "⚫"}
    return f"{mapping.get(status, '⚪')} {status.replace('_', ' ')}"



def set_flash(message, kind="success"):
    """Store persistent action feedback so it survives Streamlit auto-refresh reruns."""
    st.session_state["flash_message"] = message
    st.session_state["flash_kind"] = kind
    st.session_state["flash_created_at"] = time.time()
    st.session_state["flash_toast_shown"] = False


def show_flash():
    """Render action confirmation for a short period without losing it on auto-refresh."""
    message = st.session_state.get("flash_message")
    kind = st.session_state.get("flash_kind", "success")
    created_at = st.session_state.get("flash_created_at", 0)
    if not message:
        return

    # Keep the message visible across automatic refreshes, then clear it.
    if created_at and (time.time() - created_at) > 10:
        st.session_state.pop("flash_message", None)
        st.session_state.pop("flash_kind", None)
        st.session_state.pop("flash_created_at", None)
        st.session_state.pop("flash_toast_shown", None)
        return

    icon = {"success": "✅", "error": "❌", "warning": "⚠️", "info": "ℹ️"}.get(kind, "🔔")
    if not st.session_state.get("flash_toast_shown", False):
        st.toast(message, icon=icon)
        st.session_state["flash_toast_shown"] = True
    if kind == "success":
        st.success(message)
    elif kind == "error":
        st.error(message)
    elif kind == "warning":
        st.warning(message)
    else:
        st.info(message)

def login_page(db):
    st.markdown('<div class="login-wrap"><div class="login-shell">', unsafe_allow_html=True)
    st.markdown('''<div class="login-card"><div class="login-brand">Change<span>Flow</span></div><div class="login-sub">Enterprise Change Management Portal<br>Secure request, approval and implementation workflow</div>''', unsafe_allow_html=True)
    with st.form("login"):
        email = st.text_input("Corporate Email", placeholder="name@company.com")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in securely", use_container_width=True)
    st.markdown('<div class="trust">🔒 Secure access · Role-based permissions · Audit trail enabled</div></div></div></div>', unsafe_allow_html=True)
    if submitted:
        user = authenticate(db, email, password)
        if user:
            st.session_state.user = user
            st.session_state.session_id = record_login(db, user, "LOGIN_SUCCESS")
            st.session_state.page = "Dashboard"
            set_flash(f"Welcome, {user['name']}. Login successful.", "success")
            st.rerun()
        else:
            st.error("Invalid email or password.")


def _dashboard_metric_card(label, value, note=""):
    st.markdown(
        f"""
        <div class="dashboard-card">
            <div class="dashboard-card-title">{label}</div>
            <div class="dashboard-card-value">{value}</div>
            <div class="dashboard-card-note">{note}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_recent_cards(rows, empty_message="No recent requests."):
    if not rows:
        st.info(empty_message)
        return
    for r in rows:
        status = r.get("status", "")
        desc = (r.get("description_of_change") or "No description provided.").strip()
        preview = desc if len(desc) <= 95 else desc[:95].rstrip() + "…"
        st.markdown(
            f"""
            <div class="request-card">
                <div class="request-card-top">
                    <div>
                        <div class="request-id">{r['request_no']}</div>
                        <div class="request-summary">{preview}</div>
                    </div>
                    <div class="request-pill">{status_badge(status)}</div>
                </div>
                <div class="request-meta">
                    <div class="request-meta-item">
                        <div class="request-meta-label">Severity</div>
                        <div class="request-meta-value">{r.get('severity', 'Low')}</div>
                    </div>
                    <div class="request-meta-item">
                        <div class="request-meta-label">Team</div>
                        <div class="request-meta-value">{r.get('originating_team', 'Not specified')}</div>
                    </div>
                    <div class="request-meta-item">
                        <div class="request-meta-label">Implementer</div>
                        <div class="request-meta-value">{r.get('implementer_name') or 'Not assigned'}</div>
                    </div>
                    <div class="request-meta-item">
                        <div class="request-meta-label">Updated</div>
                        <div class="request-meta-value">{fmt_dt(r.get('updated_at') or r.get('created_at'))}</div>
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )


def render_requester_dashboard(db, user):
    total = db.change_requests.count_documents({"requester_email": user["email"]})
    pending = db.change_requests.count_documents({"requester_email": user["email"], "status": "PENDING_APPROVAL"})
    in_progress = db.change_requests.count_documents({
        "requester_email": user["email"],
        "status": {"$in": ["APPROVED", "IMPLEMENTATION_IN_PROGRESS", "IMPLEMENTATION_SUBMITTED"]},
    })
    completed = db.change_requests.count_documents({"requester_email": user["email"], "status": "COMPLETED"})
    failed = db.change_requests.count_documents({
        "requester_email": user["email"],
        "status": {"$in": ["REJECTED", "EXPIRED", "IMPLEMENTATION_FAILED"]},
    })

    st.markdown(
        """
        <div class="role-hero">
            <div class="role-hero-title">My Change Requests</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    a, b, c, d, e = st.columns(5)
    with a: _dashboard_metric_card("Total Requests", total)
    with b: _dashboard_metric_card("Pending Approval", pending)
    with c: _dashboard_metric_card("In Implementation", in_progress)
    with d: _dashboard_metric_card("Completed", completed)
    with e: _dashboard_metric_card("Failed", failed)

    st.markdown('<div class="dashboard-section-title">Recent Requests</div>', unsafe_allow_html=True)
    rows = [normalize_request(r) for r in db.change_requests.find(
        {"requester_email": user["email"]}
    ).sort("updated_at", DESCENDING).limit(5)]
    _render_recent_cards(rows, "You have not submitted any change requests yet.")


def render_manager_dashboard(db, user):
    st.markdown('<div class="role-dashboard-anchor"></div>', unsafe_allow_html=True)
    approval_query = {"approval_steps.approver_email": user["email"]}
    pending_query = {
        "status": "PENDING_APPROVAL",
        "approval_steps": {"$elemMatch": {"approver_email": user["email"], "status": "PENDING"}},
    }
    total = db.change_requests.count_documents(approval_query)
    pending = db.change_requests.count_documents(pending_query)
    approved = db.change_requests.count_documents({
        "approval_steps": {"$elemMatch": {"approver_email": user["email"], "status": "APPROVED"}}
    })
    rejected = db.change_requests.count_documents({
        "approval_steps": {"$elemMatch": {"approver_email": user["email"], "status": "REJECTED"}}
    })

    a, b, c, d = st.columns(4)
    with a: _dashboard_metric_card("Total", total)
    with b: _dashboard_metric_card("Pending", pending)
    with c: _dashboard_metric_card("Approved", approved)
    with d: _dashboard_metric_card("Rejected", rejected)

    st.markdown('<div class="dashboard-section-title">Requests Requiring Your Decision</div>', unsafe_allow_html=True)
    rows = [normalize_request(r) for r in db.change_requests.find(pending_query).sort("updated_at", DESCENDING).limit(5)]
    _render_recent_cards(rows, "No requests currently require your approval decision.")

def render_implementer_dashboard(db, user):
    st.markdown('<div class="role-dashboard-anchor"></div>', unsafe_allow_html=True)
    available_query = {
        "status": "APPROVED",
        "$or": [{"implementer_email": None}, {"implementer_email": ""}, {"implementer_email": {"$exists": False}}],
    }
    own = {"implementer_email": user["email"]}
    available = db.change_requests.count_documents(available_query)
    active = db.change_requests.count_documents({**own, "status": "IMPLEMENTATION_IN_PROGRESS"})
    completed = db.change_requests.count_documents({**own, "status": "COMPLETED"})
    failed = db.change_requests.count_documents({**own, "status": "IMPLEMENTATION_FAILED"})
    total = available + db.change_requests.count_documents(own)

    a, b, c, d, e = st.columns(5)
    with a: _dashboard_metric_card("Available", available)
    with b: _dashboard_metric_card("Accepted", active)
    with c: _dashboard_metric_card("Completed", completed)
    with d: _dashboard_metric_card("Failed", failed)
    with e: _dashboard_metric_card("Total", total)

    st.markdown('<div class="dashboard-section-title">Available and Active Requests</div>', unsafe_allow_html=True)
    query = {"$or": [available_query, own]}
    rows = [normalize_request(r) for r in db.change_requests.find(query).sort("updated_at", DESCENDING).limit(5)]
    _render_recent_cards(rows, "No implementation requests are currently available or assigned to you.")

def render_admin_dashboard(db, user):
    total = db.change_requests.count_documents({})
    pending = db.change_requests.count_documents({"status": "PENDING_APPROVAL"})
    implementation = db.change_requests.count_documents({"status": "IMPLEMENTATION_IN_PROGRESS"})
    completed = db.change_requests.count_documents({"status": "COMPLETED"})
    rejected = db.change_requests.count_documents({"status": "REJECTED"})

    st.markdown(
        """
        <div class="role-hero">
            <div class="role-hero-title">Administration Overview</div>
            <div class="role-hero-sub">Organization-wide change activity, workflow health and operational visibility.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    a, b, c, d, e = st.columns(5)
    with a: _dashboard_metric_card("All Requests", total)
    with b: _dashboard_metric_card("Pending", pending)
    with c: _dashboard_metric_card("Implementation", implementation)
    with d: _dashboard_metric_card("Completed", completed)
    with e: _dashboard_metric_card("Rejected", rejected)

    st.markdown('<div class="dashboard-section-title">Latest Activity</div>', unsafe_allow_html=True)
    rows = [normalize_request(r) for r in db.change_requests.find().sort("updated_at", DESCENDING).limit(8)]
    _render_recent_cards(rows, "No change activity yet.")


def render_dashboard(db, user):
    if user["role"] == "REQUESTER":
        render_requester_dashboard(db, user)
    elif user["role"] == "MANAGER":
        render_manager_dashboard(db, user)
    elif user["role"] == "IMPLEMENTER":
        render_implementer_dashboard(db, user)
    else:
        render_admin_dashboard(db, user)


def render_new_request(db, user):
    st.markdown(
        """
        <div class="requester-form-anchor"></div>
        <div class="requester-form-intro">
            <h2>New Change Request</h2>
            <p>Provide the change details, select the approval group, and attach supporting evidence.</p>
        </div>
        <div class="requester-help-grid">
            <div class="requester-help-item"><strong>1 · Describe</strong>Explain what will change and why.</div>
            <div class="requester-help-item"><strong>2 · Approvers</strong>Select one or more managers for a first-decision approval.</div>
            <div class="requester-help-item"><strong>3 · Evidence</strong>Add up to three PNG or JPEG files when needed.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    managers=active_users_by_role("MANAGER"); approval_candidates=[u["email"] for u in managers]
    if not approval_candidates: st.error("No active manager account is available."); return
    count_key="new_request_approval_count"; approval_count=max(1,min(int(st.session_state.get(count_key,1)),10)); st.session_state[count_key]=approval_count
    with st.form("new_change",clear_on_submit=False):
        st.markdown('<div class="requester-section-title"><span class="step">1</span> Change details</div>', unsafe_allow_html=True)
        description=st.text_area("Description of Change *",height=130); justification=st.text_area("Business / Security Justification *",height=110)
        c1,c2=st.columns(2); originating_team=c1.text_input("Change Originating Team *"); severity=c2.selectbox("Severity *",["Low","Medium","High","Critical"])
        st.markdown('<div class="requester-section-title"><span class="step">2</span> Select Approval</div>', unsafe_allow_html=True)
        st.caption("Approval 1 is mandatory. Add up to 10 managers.")
        approval_emails=[]; options=[""]+approval_candidates
        for i in range(approval_count):
            selected=st.selectbox(f"Approver {i+1} *",options,key=f"new_request_approval_{i}"); approval_emails.append(selected.strip().lower() if selected else "")
        ca,cr,_=st.columns([1,1,4]); add=False; remove=False
        with ca:
            if approval_count<10: add=st.form_submit_button("+ Add Approver",use_container_width=True)
        with cr:
            if approval_count>1: remove=st.form_submit_button("Remove Last",use_container_width=True)
        st.markdown('<div class="requester-section-title"><span class="step">3</span> Supporting evidence</div>', unsafe_allow_html=True)
        attachments=st.file_uploader("Optional Attachments — PNG/JPG/JPEG only, max 1 MB each, max 3 files",type=["png","jpg","jpeg"],accept_multiple_files=True)
        submit=st.form_submit_button("Submit Change Request",use_container_width=True)
    if add: st.session_state[count_key]=approval_count+1; st.rerun()
    if remove: st.session_state.pop(f"new_request_approval_{approval_count-1}",None); st.session_state[count_key]=approval_count-1; st.rerun()
    if submit:
        errors=[]
        if not description.strip(): errors.append("Description of Change is required.")
        if not justification.strip(): errors.append("Business / Security Justification is required.")
        if not originating_team.strip(): errors.append("Change Originating Team is required.")
        if any(not e for e in approval_emails): errors.append("Please select a manager for every added approver field.")
        if len(set(e for e in approval_emails if e))!=len([e for e in approval_emails if e]): errors.append("The same manager cannot be selected more than once.")
        if len(attachments or [])>MAX_ATTACHMENTS: errors.append("Maximum 3 attachments are allowed.")
        for f in attachments or []:
            ext=f.name.rsplit(".",1)[-1].lower() if "." in f.name else ""
            if f.size>MAX_FILE_BYTES: errors.append(f"{f.name}: maximum file size is 1 MB.")
            if f.type not in ALLOWED_TYPES or ext not in ALLOWED_EXTENSIONS: errors.append(f"{f.name}: only PNG/JPG/JPEG files are allowed.")
        if errors:
            for e in errors: st.error(e)
            return
        data={"description_of_change":description.strip(),"business_security_justification":justification.strip(),"originating_team":originating_team.strip(),"severity":severity,"approval_emails":approval_emails}
        request_no,_=create_change(db,user,data,attachments or [])
        st.session_state.pop(count_key,None)
        for i in range(10): st.session_state.pop(f"new_request_approval_{i}",None)
        set_flash(f"{request_no} submitted successfully. All selected managers have been notified.","success"); st.session_state["page"]="My Requests"; st.rerun()


def render_request_details(r):
    def safe(value, fallback="-"):
        return html.escape(fallback if value is None or value == "" else str(value))

    status = str(r.get("status", "")).replace("_", " ").title()
    impl_status = str(r.get("implementation_status", "NOT_STARTED")).replace("_", " ").title()
    content = f"""
    <div class="popup-header">
        <div class="popup-request-id">{safe(r.get('request_no'))}</div>
        <div class="popup-request-status">{safe(status)}</div>
    </div>
    <div class="popup-grid">
        <div class="popup-field"><div class="popup-label">Requester</div><div class="popup-value">{safe(r.get('requester_name') or r.get('requester_email'))}</div></div>
        <div class="popup-field"><div class="popup-label">Requester Email</div><div class="popup-value">{safe(r.get('requester_email'))}</div></div>
        <div class="popup-field"><div class="popup-label">Originating Team</div><div class="popup-value">{safe(r.get('originating_team'))}</div></div>
        <div class="popup-field"><div class="popup-label">Severity</div><div class="popup-value">{safe(r.get('severity'))}</div></div>
        <div class="popup-field"><div class="popup-label">Created</div><div class="popup-value">{safe(fmt_dt(r.get('created_at')))}</div></div>
        <div class="popup-field"><div class="popup-label">Expires</div><div class="popup-value">{safe(fmt_dt(r.get('expires_at')))}</div></div>
        <div class="popup-field wide"><div class="popup-label">Description of Change</div><div class="popup-value">{safe(r.get('description_of_change'))}</div></div>
        <div class="popup-field wide"><div class="popup-label">Business / Security Justification</div><div class="popup-value">{safe(r.get('business_security_justification'))}</div></div>
        <div class="popup-field"><div class="popup-label">Implementer</div><div class="popup-value">{safe(r.get('implementer_name') or 'Not assigned')}</div></div>
        <div class="popup-field"><div class="popup-label">Implementer Email</div><div class="popup-value">{safe(r.get('implementer_email') or 'Not assigned')}</div></div>
        <div class="popup-field"><div class="popup-label">Implementation Status</div><div class="popup-value">{safe(impl_status)}</div></div>
    """
    if r.get("implementation_remarks"):
        content += f'<div class="popup-field wide"><div class="popup-label">Implementation Remarks</div><div class="popup-value">{safe(r.get("implementation_remarks"))}</div></div>'
    if r.get("implementation_issue"):
        content += f'<div class="popup-field wide"><div class="popup-label">Reason / Issue</div><div class="popup-value">{safe(r.get("implementation_issue"))}</div></div>'
    content += "</div>"

    progress_updates = r.get("implementation_updates", [])
    if progress_updates:
        content += '<div class="popup-section-title">Implementation Progress Updates</div>'
        content += '<div class="progress-table"><div class="progress-row progress-head"><div>#</div><div>Update</div><div>Added By</div><div>Date & Time</div></div>'
        for update in progress_updates:
            content += (
                f'<div class="progress-row"><div>{safe(update.get("sequence"))}</div>'
                f'<div>{safe(update.get("comment"))}</div>'
                f'<div>{safe(update.get("author_name") or update.get("author_email"))}</div>'
                f'<div>{safe(fmt_dt(update.get("created_at")))}</div></div>'
            )
        content += '</div>'

    approval_steps = r.get("approval_steps", [])
    if approval_steps:
        content += '<div class="popup-section-title">Approval Timeline</div>'
        for step in approval_steps:
            level = safe(step.get("level"))
            approver = safe(step.get("approver_email"))
            decision = safe(str(step.get("status", "")).replace("_", " ").title())
            remarks = safe(step.get("remarks") or "No remarks")
            acted = safe(fmt_dt(step.get("acted_at")))
            content += (
                f'<div class="popup-approval"><div class="popup-level">{level}</div>'
                f'<div><div class="popup-approval-main">{approver} · {decision}</div>'
                f'<div class="popup-approval-sub">{remarks} · {acted}</div></div></div>'
            )
    st.markdown(content, unsafe_allow_html=True)


@st.dialog("Change Request Details", width="large")
def show_request_details_popup(db, request_no):
    request = db.change_requests.find_one({"request_no": request_no})
    if not request:
        st.error("The requested change record could not be found.")
        return
    request = normalize_request(request)
    if not can_view_request_evidence(st.session_state.get("user"), request):
        st.error("You are not authorized to view this request or its evidence.")
        return
    render_request_details(request)

    attachments = list(
        db.attachments.find({"request_no": request_no}).sort("created_at", ASCENDING)
    )
    if attachments:
        requester_evidence = []
        implementer_evidence = []
        for attachment in attachments:
            source = attachment.get("evidence_source") or attachment.get("uploaded_role")
            if not source:
                source = "IMPLEMENTER" if attachment.get("uploaded_by") == request.get("implementer_email") else "REQUESTER"
            if source == "IMPLEMENTER":
                implementer_evidence.append(attachment)
            else:
                requester_evidence.append(attachment)

        def render_evidence_group(title, evidence_rows, badge):
            if not evidence_rows:
                return
            st.markdown(f'<div class="popup-section-title">{badge} {title}</div>', unsafe_allow_html=True)
            for attachment in evidence_rows:
                filename = attachment.get("original_filename", "attachment")
                content_type = attachment.get("content_type", "image/jpeg")
                file_content = attachment.get("file_content", b"")
                uploaded_by = attachment.get("uploaded_by", "-")
                created_at = fmt_dt(attachment.get("created_at"))
                storage_label = "Private Azure Blob" if attachment.get("storage_type") == "AZURE_BLOB" else "Legacy database evidence"
                st.markdown(
                    f"**{filename}** · {attachment.get('size_bytes', 0):,} bytes · {storage_label}  "
                    f"  \nUploaded by: `{uploaded_by}` · {created_at}"
                )
                if attachment.get("storage_type") == "AZURE_BLOB":
                    try:
                        preview_url = generate_evidence_sas_url(attachment, download=False)
                        download_url = generate_evidence_sas_url(attachment, download=True)
                        if content_type in {"image/png", "image/jpeg"}:
                            st.image(preview_url, caption=filename, use_container_width=True)
                        st.link_button(
                            "Download Image",
                            download_url,
                            use_container_width=True,
                        )
                        st.caption(
                            f"Secure evidence link is valid for {AZURE_STORAGE_SAS_EXPIRY_MINUTES} minutes only. "
                            "After expiry, close and reopen the request to generate a new link."
                        )
                    except Exception as exc:
                        LOGGER.exception("Unable to generate evidence SAS for %s", attachment.get("blob_name"))
                        st.error(f"Evidence is temporarily unavailable: {exc}")
                else:
                    if file_content and content_type in {"image/png", "image/jpeg"}:
                        st.image(file_content, caption=filename, use_container_width=True)
                    st.download_button(
                        "Download Image",
                        file_content,
                        file_name=filename,
                        mime=content_type,
                        key=f"popup_dl_{request_no}_{attachment['_id']}",
                        use_container_width=True,
                    )

        render_evidence_group("Requester Evidence", requester_evidence, "📝")
        render_evidence_group("Implementer Evidence", implementer_evidence, "🛠")


def render_pagination_controls(page_key, current_page, total_pages, total_records, page_size=5):
    """Render Previous/Next navigation below the current group of records."""
    if total_records <= 0:
        return
    st.markdown("---")
    previous_col, status_col, next_col = st.columns([1, 2, 1])
    with previous_col:
        if st.button(
            "← Previous 5",
            key=f"{page_key}_previous",
            disabled=current_page <= 1,
            use_container_width=True,
        ):
            st.session_state[page_key] = max(1, current_page - 1)
            st.rerun()
    with status_col:
        first_record = ((current_page - 1) * page_size) + 1
        last_record = min(current_page * page_size, total_records)
        st.markdown(
            f"<div style='text-align:center;padding:9px 0;color:#667085;font-size:12px;font-weight:700;'>"
            f"Showing {first_record}–{last_record} of {total_records} · Page {current_page} of {total_pages}"
            f"</div>",
            unsafe_allow_html=True,
        )
    with next_col:
        if st.button(
            "Next 5 →",
            key=f"{page_key}_next",
            disabled=current_page >= total_pages,
            use_container_width=True,
        ):
            st.session_state[page_key] = min(total_pages, current_page + 1)
            st.rerun()


def render_my_requests(db, user, manager_view=False):
    title = "Approval Queue" if manager_view else ("Assigned Requests" if user["role"] == "IMPLEMENTER" else "My Requests")
    st.header(title)
    if user["role"] == "IMPLEMENTER" and not manager_view:
        st.caption("Change requests assigned to you for implementation.")

    if manager_view:
        query = {
            "status": "PENDING_APPROVAL",
            "approval_steps": {"$elemMatch": {"approver_email": user["email"], "status": "PENDING"}},
        }
    elif user["role"] == "IMPLEMENTER":
        query = {
            "$or": [
                {
                    "status": "APPROVED",
                    "$or": [{"implementer_email": None}, {"implementer_email": ""}, {"implementer_email": {"$exists": False}}],
                },
                {"implementer_email": user["email"]},
            ]
        }
    else:
        query = {"requester_email": user["email"]}

    page_size = 5
    view_name = "manager" if manager_view else user["role"].lower()
    page_key = f"request_list_page_{view_name}_{user['email']}"
    total_records = db.change_requests.count_documents(query)
    total_pages = max(1, (total_records + page_size - 1) // page_size)
    current_page = max(1, min(int(st.session_state.get(page_key, 1)), total_pages))
    st.session_state[page_key] = current_page
    skip_records = (current_page - 1) * page_size
    rows = [
        normalize_request(r)
        for r in db.change_requests.find(query)
        .sort("created_at", DESCENDING)
        .skip(skip_records)
        .limit(page_size)
    ]
    if not rows:
        st.info("No records found.")
        return

    for r in rows:
        status = r.get("status", "")
        status_text = status.replace("_", " ").title()
        severity = r.get("severity", "Low")
        description = (r.get("description_of_change") or "No description provided.").strip()
        preview = description if len(description) <= 105 else description[:105].rstrip() + "…"

        # The Open button and status remain inside the same request box.
        with st.container(border=True):
            title_col, right_spacer, open_col, status_col = st.columns([6.1, 1.5, 1.05, 1.35], gap="small")
            with title_col:
                st.markdown(
                    f"<div class='request-id' style='padding-top:7px;'>{r['request_no']}</div>"
                    f"<div class='request-summary'>{preview}</div>",
                    unsafe_allow_html=True,
                )
            with open_col:
                if st.button(
                    "Open",
                    key=f"open_request_{r['request_no']}",
                    use_container_width=True,
                    type="primary",
                ):
                    show_request_details_popup(db, r["request_no"])
            with status_col:
                st.markdown(
                    f'<div class="request-pill" style="margin-top:7px;text-align:center;">{status_badge(status)}</div>',
                    unsafe_allow_html=True,
                )

            st.markdown(
                f"""
                <div class="request-meta" style="margin-top:8px;">
                    <div class="request-meta-item">
                        <div class="request-meta-label">Severity</div>
                        <div class="request-meta-value">{severity}</div>
                    </div>
                    <div class="request-meta-item">
                        <div class="request-meta-label">Originating Team</div>
                        <div class="request-meta-value">{r.get('originating_team') or 'Not specified'}</div>
                    </div>
                    <div class="request-meta-item">
                        <div class="request-meta-label">Requester</div>
                        <div class="request-meta-value">{r.get('requester_name') or r.get('requester_email') or '-'}</div>
                    </div>
                    <div class="request-meta-item">
                        <div class="request-meta-label">Implementer</div>
                        <div class="request-meta-value">{r.get('implementer_name') or 'Not assigned'}</div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )

            # Any active implementer may claim an approved request. The database update is atomic.
            if user["role"] == "IMPLEMENTER" and not manager_view and status == "APPROVED":
                if st.button("Accept for Implementation", key=f"claim_{r['request_no']}", use_container_width=True):
                    ok, msg = claim_implementation(db, r["request_no"], user)
                    if ok:
                        set_flash(f"{r['request_no']} is now your implementation responsibility.", "success")
                        st.rerun()
                    else:
                        st.warning(msg)

            # Only the implementer who claimed the request can submit the final outcome.
            if user["role"] == "IMPLEMENTER" and not manager_view and status == "IMPLEMENTATION_IN_PROGRESS":
                if r.get("implementer_email", "").lower() == user["email"].lower():
                    update_count = len(r.get("implementation_updates", []))
                    st.markdown(
                        '<div class="progress-entry-box"><strong>Implementation Progress</strong></div>',
                        unsafe_allow_html=True,
                    )
                    progress_key = f"progress_comment_{r['request_no']}"
                    clear_key = f"clear_{progress_key}"
                    if st.session_state.pop(clear_key, False):
                        st.session_state[progress_key] = ""
                    progress_comment = st.text_area(
                        "Progress Comment",
                        key=progress_key,
                        max_chars=2000,
                        height=75,
                        disabled=update_count >= 10,
                    )
                    if st.button(
                        "Add Progress Comment",
                        key=f"add_progress_{r['request_no']}",
                        use_container_width=True,
                        disabled=update_count >= 10,
                    ):
                        ok, msg = add_implementation_progress_update(db, r["request_no"], user, progress_comment)
                        if ok:
                            st.session_state[clear_key] = True
                            set_flash(f"{r['request_no']} progress comment added and interested users notified.", "success")
                            st.rerun()
                        else:
                            st.error(msg)

                    st.markdown("### Submit Implementation Result")
                    outcome_label = st.radio(
                        "Outcome",
                        ["Successfully Implemented", "Unable to Implement"],
                        key=f"outcome_{r['request_no']}",
                        horizontal=True,
                    )
                    implementation_remarks = st.text_area(
                        "Implementation Remarks *",
                        key=f"impl_remarks_{r['request_no']}",
                    )
                    implementation_evidence = st.file_uploader(
                        "Optional Attachments — PNG/JPG/JPEG only, max 1 MB each, max 3 files",
                        type=["png", "jpg", "jpeg"],
                        accept_multiple_files=True,
                        key=f"impl_evidence_{r['request_no']}",
                    )
                    if st.button("Submit Final Result", key=f"submit_impl_{r['request_no']}", use_container_width=True):
                        evidence_errors = []
                        if len(implementation_evidence or []) > MAX_ATTACHMENTS:
                            evidence_errors.append("Maximum 3 attachments are allowed.")
                        for uploaded in implementation_evidence or []:
                            ext = uploaded.name.rsplit(".", 1)[-1].lower() if "." in uploaded.name else ""
                            if uploaded.size > MAX_FILE_BYTES:
                                evidence_errors.append(f"{uploaded.name}: maximum file size is 1 MB.")
                            if uploaded.type not in ALLOWED_TYPES or ext not in ALLOWED_EXTENSIONS:
                                evidence_errors.append(f"{uploaded.name}: only PNG/JPG/JPEG files are allowed.")
                        if evidence_errors:
                            for error in evidence_errors:
                                st.error(error)
                        else:
                            outcome = "SUCCESS" if outcome_label == "Successfully Implemented" else "FAILED"
                            ok, msg = submit_implementation_update(
                                db,
                                r["request_no"],
                                user,
                                outcome,
                                implementation_remarks,
                                implementation_evidence or [],
                            )
                            if ok:
                                set_flash(f"{r['request_no']} result submitted. The requester has been notified.", "success")
                                st.rerun()
                            else:
                                st.error(msg)

            # Manager role is limited to the initial approve/reject decision.
            if manager_view and status == "PENDING_APPROVAL":
                remarks = st.text_area("Remarks", key=f"remarks_{r['request_no']}")
                approve_col, reject_col = st.columns(2)
                if approve_col.button("Approve", key=f"approve_{r['request_no']}", use_container_width=True):
                    ok, msg = decide_change(db, r["request_no"], user, "APPROVE", remarks)
                    if ok:
                        set_flash(
                            f"{r['request_no']} approved. All active implementers have been notified.",
                            "success",
                        )
                        st.rerun()
                    else:
                        st.error(msg)
                if reject_col.button("Reject", key=f"reject_{r['request_no']}", use_container_width=True):
                    ok, msg = decide_change(db, r["request_no"], user, "REJECT", remarks)
                    if ok:
                        set_flash(f"{r['request_no']} rejected. The requester has been notified.", "warning")
                        st.rerun()
                    else:
                        st.error(msg)


    render_pagination_controls(
        page_key,
        current_page,
        total_pages,
        total_records,
        page_size,
    )


def render_manager_decisions(db, user):
    st.header("My Actions")
    query = {
        "approval_steps": {
            "$elemMatch": {
                "acted_by": user["email"],
                "status": {"$in": ["APPROVED", "REJECTED"]},
            }
        }
    }
    page_size = 5
    page_key = f"manager_decisions_page_{user['email']}"
    total_records = db.change_requests.count_documents(query)
    total_pages = max(1, (total_records + page_size - 1) // page_size)
    current_page = max(1, min(int(st.session_state.get(page_key, 1)), total_pages))
    st.session_state[page_key] = current_page
    rows = [
        normalize_request(r)
        for r in db.change_requests.find(query)
        .sort("updated_at", DESCENDING)
        .skip((current_page - 1) * page_size)
        .limit(page_size)
    ]
    if not rows:
        st.info("No approved or rejected requests were actioned by you.")
        return

    for r in rows:
        status = r.get("status", "")
        description = (r.get("description_of_change") or "No description provided.").strip()
        preview = description if len(description) <= 105 else description[:105].rstrip() + "…"
        with st.container(border=True):
            title_col, right_spacer, open_col, status_col = st.columns([6.1, 1.5, 1.05, 1.35], gap="small")
            with title_col:
                st.markdown(
                    f"<div class='request-id' style='padding-top:7px;'>{r['request_no']}</div>"
                    f"<div class='request-summary'>{preview}</div>",
                    unsafe_allow_html=True,
                )
            with open_col:
                if st.button("Open", key=f"open_decision_{r['request_no']}", use_container_width=True, type="primary"):
                    show_request_details_popup(db, r["request_no"])
            with status_col:
                st.markdown(f'<div class="request-pill" style="margin-top:7px;text-align:center;">{status_badge(status)}</div>', unsafe_allow_html=True)
            st.markdown(
                f"""
                <div class="request-meta" style="margin-top:8px;">
                    <div class="request-meta-item"><div class="request-meta-label">Severity</div><div class="request-meta-value">{r.get('severity','Low')}</div></div>
                    <div class="request-meta-item"><div class="request-meta-label">Originating Team</div><div class="request-meta-value">{r.get('originating_team') or 'Not specified'}</div></div>
                    <div class="request-meta-item"><div class="request-meta-label">Requester</div><div class="request-meta-value">{r.get('requester_name') or r.get('requester_email')}</div></div>
                    <div class="request-meta-item"><div class="request-meta-label">Implementer</div><div class="request-meta-value">{r.get('implementer_name') or 'Not assigned'}</div></div>
                </div>
                """,
                unsafe_allow_html=True,
            )
    render_pagination_controls(page_key, current_page, total_pages, total_records, page_size)


def render_history(db, user, admin=False):
    st.header("History")
    if admin:
        query = {}
        history_scope = "admin"
    elif user["role"] == "MANAGER":
        query = {"approval_steps.approver_email": user["email"]}
        history_scope = "manager"
    elif user["role"] == "IMPLEMENTER":
        query = {"implementer_email": user["email"]}
        history_scope = "implementer"
    else:
        query = {"requester_email": user["email"]}
        history_scope = "requester"

    page_size = 5
    page_key = f"history_page_{history_scope}_{user['email']}"
    total_records = db.change_requests.count_documents(query)
    total_pages = max(1, (total_records + page_size - 1) // page_size)
    current_page = max(1, min(int(st.session_state.get(page_key, 1)), total_pages))
    st.session_state[page_key] = current_page
    skip_records = (current_page - 1) * page_size

    rows = list(
        db.change_requests.find(
            query,
            {
                "request_no": 1,
                "requester_email": 1,
                "originating_team": 1,
                "severity": 1,
                "status": 1,
                "created_at": 1,
                "expires_at": 1,
                "updated_at": 1,
            },
        )
        .sort("updated_at", DESCENDING)
        .skip(skip_records)
        .limit(page_size)
    )
    rows = [normalize_request(r) for r in rows]
    data = []
    for r in rows:
        data.append(
            {
                "Request": r.get("request_no", ""),
                "Requester": r.get("requester_email", ""),
                "Team": r.get("originating_team", ""),
                "Severity": r.get("severity", ""),
                "Status": r.get("status", ""),
                "Created": fmt_dt(r.get("created_at")),
                "Expires": fmt_dt(r.get("expires_at")),
            }
        )
    if data:
        st.dataframe(data, use_container_width=True, hide_index=True)
        render_pagination_controls(
            page_key,
            current_page,
            total_pages,
            total_records,
            page_size,
        )
    else:
        st.info("No history found.")


def render_notifications(db, user):
    if user["role"] != "REQUESTER":
        st.header("Notifications")
        st.caption("Stay up to date with approvals, assignments, implementation updates and request activity.")

    unread_query = {"recipient_email": user["email"], "read": False}
    unread_count = db.notifications.count_documents(unread_query)
    left, right = st.columns([4, 1])
    left.markdown(f"**{unread_count} unread notification{'s' if unread_count != 1 else ''}**")
    if right.button("Mark all as read", use_container_width=True):
        db.notifications.update_many(unread_query, {"$set": {"read": True}})
        st.session_state["notification_page"] = 1
        set_flash("All notifications marked as read.", "success")
        st.rerun()

    page_size = 5
    total_pages = max(1, (unread_count + page_size - 1) // page_size)
    page_key = f"notification_page_{user['email']}"
    current_page = max(1, min(int(st.session_state.get(page_key, 1)), total_pages))
    st.session_state[page_key] = current_page
    rows = list(
        db.notifications.find(unread_query)
        .sort("created_at", DESCENDING)
        .skip((current_page - 1) * page_size)
        .limit(page_size)
    )

    if not rows:
        st.markdown(
            """
            <div class="notification-card read">
                <div class="notification-title">No unread notifications</div>
                <div class="notification-message">You're all caught up.</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        return

    for notification in rows:
        request_label = f" · {notification.get('request_no')}" if notification.get("request_no") else ""
        st.markdown(
            f"""
            <div class="notification-card unread">
                <div class="notification-head">
                    <div class="notification-title">● {notification.get('title', 'Notification')}</div>
                    <div class="notification-time">{fmt_dt(notification.get('created_at'))}</div>
                </div>
                <div class="notification-message">{notification.get('message', '')}</div>
                <div class="notification-status">UNREAD{request_label}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("Mark as read", key=f"mark_read_{notification['_id']}"):
            db.notifications.update_one({"_id": notification["_id"]}, {"$set": {"read": True}})
            set_flash("Notification marked as read.", "success")
            st.rerun()

    render_pagination_controls(page_key, current_page, total_pages, unread_count, page_size)


def render_admin_all_requests(db, user):
    """Show every change request in the database, five at a time, with full popup access."""
    st.header("All Requests")
    page_size = 5
    page_key = f"admin_all_requests_page_{user['email']}"
    total_records = db.change_requests.count_documents({})
    total_pages = max(1, (total_records + page_size - 1) // page_size)
    current_page = max(1, min(int(st.session_state.get(page_key, 1)), total_pages))
    st.session_state[page_key] = current_page
    rows = [
        normalize_request(r)
        for r in db.change_requests.find({})
        .sort("updated_at", DESCENDING)
        .skip((current_page - 1) * page_size)
        .limit(page_size)
    ]
    if not rows:
        st.info("No requests are available in the database.")
        return

    for r in rows:
        status = r.get("status", "")
        description = (r.get("description_of_change") or "No description provided.").strip()
        preview = description if len(description) <= 105 else description[:105].rstrip() + "…"
        with st.container(border=True):
            title_col, spacer_col, open_col, status_col = st.columns([6.1, 1.5, 1.05, 1.35], gap="small")
            with title_col:
                st.markdown(
                    f"<div class='request-id' style='padding-top:7px;'>{html.escape(str(r['request_no']))}</div>"
                    f"<div class='request-summary'>{html.escape(preview)}</div>",
                    unsafe_allow_html=True,
                )
            with open_col:
                if st.button(
                    "Open",
                    key=f"admin_open_request_{r['request_no']}",
                    use_container_width=True,
                    type="primary",
                ):
                    show_request_details_popup(db, r["request_no"])
            with status_col:
                st.markdown(
                    f'<div class="request-pill" style="margin-top:7px;text-align:center;">{status_badge(status)}</div>',
                    unsafe_allow_html=True,
                )
            st.markdown(
                f"""
                <div class="request-meta" style="margin-top:8px;">
                    <div class="request-meta-item"><div class="request-meta-label">Requester</div><div class="request-meta-value">{html.escape(str(r.get('requester_name') or r.get('requester_email') or '-'))}</div></div>
                    <div class="request-meta-item"><div class="request-meta-label">Severity</div><div class="request-meta-value">{html.escape(str(r.get('severity') or 'Low'))}</div></div>
                    <div class="request-meta-item"><div class="request-meta-label">Originating Team</div><div class="request-meta-value">{html.escape(str(r.get('originating_team') or 'Not specified'))}</div></div>
                    <div class="request-meta-item"><div class="request-meta-label">Implementer</div><div class="request-meta-value">{html.escape(str(r.get('implementer_name') or 'Not assigned'))}</div></div>
                </div>
                """,
                unsafe_allow_html=True,
            )
    render_pagination_controls(page_key, current_page, total_pages, total_records, page_size)


def render_admin_add_user(db, admin_user):
    """Allow an administrator to create Requester, Manager, or Implementer accounts."""
    st.markdown(
        """
        <div class="requester-form-anchor"></div>
        <div class="requester-form-intro">
            <h2>Add ChangeFlow User</h2>
            <p>Create a user account and assign the required application role.</p>
        </div>
        <div class="requester-help-grid">
            <div class="requester-help-item"><strong>1 · Identity</strong>Enter the user's real name and corporate email.</div>
            <div class="requester-help-item"><strong>2 · Access</strong>Select Requester, Manager, or Implementer.</div>
            <div class="requester-help-item"><strong>3 · Password</strong>Set a temporary password of at least 12 characters.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    with st.form("admin_add_user_form", clear_on_submit=True):
        st.markdown('<div class="requester-section-title"><span class="step">1</span> User identity</div>', unsafe_allow_html=True)
        name = st.text_input("Full Name *", placeholder="Enter the user's full name")
        email = st.text_input("Corporate Email *", placeholder="name@company.com")
        department = st.text_input("Department *", value="Technology")
        st.markdown('<div class="requester-section-title"><span class="step">2</span> Role and access</div>', unsafe_allow_html=True)
        role = st.selectbox("Application Role *", ["REQUESTER", "MANAGER", "IMPLEMENTER"])
        st.markdown('<div class="requester-section-title"><span class="step">3</span> Temporary password</div>', unsafe_allow_html=True)
        password = st.text_input("Password *", type="password", help="Use at least 12 characters.")
        confirm_password = st.text_input("Confirm Password *", type="password")
        submitted = st.form_submit_button("Create User", use_container_width=True)

    if not submitted:
        return

    normalized_email = email.strip().lower()
    errors = []
    if not name.strip():
        errors.append("Full Name is required.")
    if not normalized_email or "@" not in normalized_email or normalized_email.startswith("@") or normalized_email.endswith("@"):
        errors.append("Enter a valid corporate email address.")
    if not department.strip():
        errors.append("Department is required.")
    if len(password) < 12:
        errors.append("Password must contain at least 12 characters.")
    if password != confirm_password:
        errors.append("Password and Confirm Password do not match.")
    if db.users.find_one({"email": normalized_email}, {"_id": 1}):
        errors.append("A user with this email already exists. No existing account was changed.")
    if errors:
        for error in errors:
            st.error(error)
        return

    created_at = now()
    db.users.insert_one({
        "email": normalized_email,
        "name": name.strip(),
        "role": role,
        "department": department.strip(),
        "password_hash": password_hash(password),
        "active": True,
        "created_at": created_at,
        "updated_at": created_at,
        "created_by": admin_user["email"],
    })
    add_audit(db, None, "USER_CREATED", admin_user["email"], f"Created {normalized_email} with role {role}")
    active_users_by_role.clear()
    set_flash(f"User {normalized_email} created successfully with role {role}.", "success")
    st.rerun()


def main():
    apply_professional_ui()
    try:
        db = get_db()
        start_email_outbox_worker()
        if SEED_DEMO_USERS:
            seed_users(db)
        migrate_workflow_schema(db)
        migrate_role_based_implementation(db)
        if time.time() - st.session_state.get("last_expiry_check", 0) > 300:
            expire_requests(db)
            process_pending_emails(db)
            st.session_state["last_expiry_check"] = time.time()
    except Exception as exc:
        st.error("MongoDB connection failed.")
        st.code(str(exc))
        st.info("Check MONGODB_URI, Atlas Network Access, and MongoDB Database User credentials.")
        st.stop()

    if "user" not in st.session_state:
        login_page(db)
        return

    user = st.session_state.user
    session_id = st.session_state.get("session_id")
    if session_id:
        session = db.login_history.find_one({"session_id": session_id})
        if session:
            last_seen = normalize_datetime(session.get("last_seen"))
            if last_seen and (now() - last_seen).total_seconds() > SESSION_TIMEOUT_SECONDS:
                logout(db, user, session_id)
                st.session_state.pop("user", None)
                st.session_state.pop("session_id", None)
                st.warning("Your session expired due to inactivity.")
                st.rerun()
        heartbeat(db, session_id)

    show_flash()
    page = top_nav(db, user)
    if page in {"Dashboard", "Approval Queue", "My Actions", "Assigned Requests", "Notifications"}:
        st_autorefresh(interval=REFRESH_MS, key=f"portal_refresh_{page}")


    if user["role"] == "REQUESTER":
        if page == "Dashboard": render_dashboard(db, user)
        elif page == "New Change Request": render_new_request(db, user)
        elif page == "My Requests": render_my_requests(db, user)
        elif page == "History": render_history(db, user)
        else: render_notifications(db, user)
    elif user["role"] == "MANAGER":
        if page == "Dashboard": render_dashboard(db, user)
        elif page == "Approval Queue": render_my_requests(db, user, manager_view=True)
        elif page == "My Actions": render_manager_decisions(db, user)
        elif page == "History": render_history(db, user)
        else: render_notifications(db, user)
    elif user["role"] == "IMPLEMENTER":
        if page == "Dashboard": render_dashboard(db, user)
        elif page == "Assigned Requests": render_my_requests(db, user)
        elif page == "History": render_history(db, user)
        else: render_notifications(db, user)
    else:
        if page == "Dashboard": render_dashboard(db, user)
        elif page == "All Requests": render_admin_all_requests(db, user)
        elif page == "Add User": render_admin_add_user(db, user)
        else:
            st.session_state["page"] = "Dashboard"
            st.rerun()


if __name__ == "__main__":
    main()
