#!/usr/bin/env python3
"""
update_db.py - Autonomous Conference Pipeline Processor

Automates the harvesting of academic conference dates and metadata using a 
2-Phase Cascade LLM Search Strategy (Official Site -> WikiCFP / Aggregators) 
and a Verification Engine with Dynamic Cooldown for Deadline Extensions.

Designed for GitHub Actions daily execution with strict API Quota & Cooldown management.
"""

import os
import re
import sys
import csv
import time
import json
import yaml
import requests
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

# Force unbuffered output for GitHub Actions logs
sys.stdout.reconfigure(line_buffering=True)

# ==========================================
# CONFIGURATION & CONSTANTS
# ==========================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.yaml")
CORE_CSV_PATH = os.path.join(BASE_DIR, "CORE_all26.csv")
DB_JSON_PATH = os.path.join(BASE_DIR, "conferences_db.json")
OUTPUT_CSV_PATH = os.path.join(BASE_DIR, "conferences_filtrees.csv")
SUMMARY_JSON_PATH = os.path.join(BASE_DIR, ".pipeline_run_summary.json")

CCFDDL_URLS = [
    "https://ccfddl.github.io/conference/allconf.yml",
    "https://ccfddl.com/conference/allconf.yml",
]

CORE_TO_CCF_ALIASES = {
    "ACMMM": "ACM MM",
    "SIGGRAPH": "ACM SIGGRAPH",
    "SIGGRAPHA": "ACM SIGGRAPH ASIA",
    "KDD": "SIGKDD",
    "VR": "IEEE VR",
    "CEC": "IEEE CEC",
    "USENIX": "SIGOPS ATC",
    "CGO": "IEEE/ACM CGO",
    "EUROPAR": "Euro-Par",
    "ECML PKDD": "ECML-PKDD",
    "SP": "S&P",
    "USENIX-SECURITY": "USENIX Security",
    "ASPDAC": "ASP-DAC",
    "UBICOMP": "UbiComp/ISWC",
    "HOTCHIPS (HCS)": "Hot Chips",
    "CSF": "CSFW",
    "ACM_WISEC": "WiSec",
    "CHASE": "ICSE-CHASE",
    "APWEB": "APWeb-WAIM",
}

CCF_SIGNIFICANT_STOPWORDS = {
    "international", "conference", "symposium", "workshop", "ieee", "acm",
    "on", "of", "the", "and", "for", "in", "annual", "joint", "european", "asian"
}

# Quota & Runtime Security Settings
DEFAULT_PRIMARY_MODEL = "gemma-4-31b-it"
DEFAULT_FALLBACK_MODELS = ["gemma-4-26b-a4b-it"]
MAX_API_CALLS_HARD_LIMIT = 10000  # Daily script limit (API quota is 16K RPD per model)
KILL_SWITCH_THRESHOLD = 9500      # Stop loop cleanly when reached
MAX_RPM_PER_MODEL = 24            # Safety headroom under 30 RPM per model
MAX_TPM_PER_MODEL = 13500         # Safety headroom under 16K TPM per model
MODEL_COOLDOWN_SECONDS = 600      # 10 min temporary cooldown after 3 consecutive failures on a model
MODEL_COOLDOWN_THRESHOLD = 3
GROUNDED_TIMEOUT_SECONDS = 180    # Allow slow 31B grounded calls up to 3 min without double-retrying on timeout
JSON_TIMEOUT_SECONDS = 90
MAX_RUNTIME_SECONDS = int(os.environ.get("MAX_RUNTIME_SECONDS", 4 * 3600))
MAX_CONSECUTIVE_API_FAILURES = 10
TARGET_YEAR = 2027              # Default target edition year

# Selection Triage Settings (Max 250 total)
MAX_BATCH_SIZE = 250
MAX_PENDING_SLOTS = 150
MAX_INCOMPLETE_SLOTS = 50
MAX_NOT_FOUND_SLOTS = 50

# Rank priority order: A first, then A*, then B, then C, then everything else
RANK_PRIORITY_ORDER = {"A": 0, "A*": 1, "B": 2, "C": 3}

# Known aggregator/generic domains whose bare root URLs must be rejected
GENERIC_ROOT_DOMAINS = {
    "wikicfp.com",
    "www.wikicfp.com",
    "research.com",
    "www.research.com",
    "call4papers.com",
    "www.call4papers.com",
    "visionbib.org",
    "www.visionbib.org",
    "easychair.org",
    "www.easychair.org",
}

# Global API Call, Rate-Limit & Failure Counters
api_calls_count = 0
consecutive_api_failures = 0
model_calls_count = {}
model_tokens_count = {}
active_fallback_models = list(DEFAULT_FALLBACK_MODELS)
_model_request_timestamps = {}
_model_token_window = {}
_model_consecutive_failures = {}
_model_cooldown_until = {}


def get_rank_priority(rank):
    """Return numeric sort priority for CORE ranks: A (0) -> A* (1) -> B (2) -> C (3) -> rest (4)."""
    return RANK_PRIORITY_ORDER.get(str(rank or "").strip(), 4)


def _throttle_model_if_needed(model_id):
    """Enforce per-model sliding 60s RPM and TPM limits so quotas never hit 429."""
    now = time.monotonic()
    cutoff = now - 60.0

    req_ts = [t for t in _model_request_timestamps.get(model_id, []) if t > cutoff]
    _model_request_timestamps[model_id] = req_ts

    tok_win = [(t, tok) for t, tok in _model_token_window.get(model_id, []) if t > cutoff]
    _model_token_window[model_id] = tok_win

    sleep_for = 0.0
    if len(req_ts) >= MAX_RPM_PER_MODEL:
        sleep_for = max(sleep_for, (req_ts[0] + 60.5) - now)
    if sum(tok for _, tok in tok_win) >= MAX_TPM_PER_MODEL and tok_win:
        sleep_for = max(sleep_for, (tok_win[0][0] + 60.5) - now)

    if sleep_for > 0:
        print(f"    [Throttle] {model_id} near 60s RPM/TPM cap. Sleeping {sleep_for:.1f}s...")
        time.sleep(sleep_for)
        now = time.monotonic()

    _model_request_timestamps.setdefault(model_id, []).append(now)


def _record_model_tokens(model_id, response_json):
    """Track token usage from usageMetadata for per-model TPM throttling and telemetry."""
    if not isinstance(response_json, dict):
        return
    usage = response_json.get("usageMetadata") or {}
    total_tokens = usage.get("totalTokenCount") or 0
    try:
        total_tokens = int(total_tokens)
    except (ValueError, TypeError):
        total_tokens = 0
    if total_tokens > 0:
        _model_token_window.setdefault(model_id, []).append((time.monotonic(), total_tokens))
        model_tokens_count[model_id] = model_tokens_count.get(model_id, 0) + total_tokens


class TransientAPIError(Exception):
    """Raised when an API call fails due to transient/network/quota/HTTP errors."""
    pass


# ==========================================
# CONFIGURATION & API HELPERS
# ==========================================
def load_config():
    """Load configuration from config.yaml and environment variables."""
    config = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f) or {}
        except Exception as e:
            print(f"Warning: Failed to load config.yaml: {e}")

    gemini_key = os.environ.get("GEMINI_API_KEY") or config.get("gemini_api_key")
    model_id = os.environ.get("GEMINI_MODEL_ID") or config.get("model_id") or DEFAULT_PRIMARY_MODEL

    env_fallbacks = os.environ.get("GEMINI_FALLBACK_MODELS")
    if env_fallbacks is not None:
        fallback_models = [m.strip() for m in env_fallbacks.split(",") if m.strip()]
    elif isinstance(config.get("fallback_models"), list):
        fallback_models = [str(m).strip() for m in config["fallback_models"] if str(m).strip()]
    else:
        fallback_models = list(DEFAULT_FALLBACK_MODELS)

    return {
        "gemini_api_key": gemini_key,
        "model_id": model_id,
        "fallback_models": fallback_models,
    }


def make_grounded_gemini_api_call(
    payload,
    api_key,
    model,
    max_retries=2,
    timeout=GROUNDED_TIMEOUT_SECONDS,
    fallback_models=None,
    prefer_fast_model=False,
):
    """
    Query Gemini / Gemma API with optional Google Search Grounding, per-model RPM/TPM throttling,
    adaptive model cooldown, and automatic fallback across independent model quotas.
    Raises TransientAPIError only if all candidate models fail.
    """
    global api_calls_count, consecutive_api_failures, model_calls_count

    fallbacks = active_fallback_models if fallback_models is None else fallback_models
    ordered = [model] + [m for m in (fallbacks or []) if m and m != model]
    if prefer_fast_model and len(ordered) > 1:
        # Route non-grounded JSON structuring to the faster MoE fallback model first to split RPM/TPM
        ordered = ordered[1:] + [ordered[0]]

    # Move models currently in temporary cooldown to the end (still tried if all others fail)
    now = time.monotonic()
    ready_models = [m for m in ordered if _model_cooldown_until.get(m, 0.0) <= now]
    cooled_models = [m for m in ordered if _model_cooldown_until.get(m, 0.0) > now]
    candidate_models = ready_models + cooled_models

    headers = {"Content-Type": "application/json"}
    last_error = "Unknown API error"

    for model_idx, cand_model in enumerate(candidate_models):
        api_calls_count += 1
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand_model}:generateContent?key={api_key}"
        print(f"    [API Call #{api_calls_count}] Executing request ({cand_model})...")
        model_failed = True

        for attempt in range(max_retries):
            _throttle_model_if_needed(cand_model)
            backoff = 10 * (attempt + 1)
            try:
                response = requests.post(url, json=payload, headers=headers, timeout=timeout)

                if response.status_code == 200:
                    data = response.json()
                    consecutive_api_failures = 0
                    _model_consecutive_failures[cand_model] = 0
                    _model_cooldown_until.pop(cand_model, None)
                    model_calls_count[cand_model] = model_calls_count.get(cand_model, 0) + 1
                    _record_model_tokens(cand_model, data)
                    return data
                elif response.status_code == 429:
                    last_error = f"{cand_model} HTTP 429 (Rate Limited)"
                    print(f"    [Warning] {cand_model} returned 429 (Rate Limited). Sleeping {backoff}s... (Attempt {attempt+1}/{max_retries})")
                    time.sleep(backoff)
                elif response.status_code >= 500:
                    last_error = f"{cand_model} HTTP {response.status_code} (Server Error)"
                    print(f"    [Warning] {cand_model} Server Error ({response.status_code}). Sleeping {backoff}s... (Attempt {attempt+1}/{max_retries})")
                    time.sleep(backoff)
                else:
                    last_error = f"{cand_model} HTTP {response.status_code}: {response.text[:200]}"
                    print(f"    [Error] {cand_model} API Call failed with HTTP {response.status_code}: {response.text}")
                    break
            except requests.exceptions.Timeout as e:
                last_error = f"{cand_model} {e}"
                print(f"    [Timeout] {cand_model} timed out after {timeout}s. Failing over without re-burning quota...")
                break
            except requests.RequestException as e:
                last_error = f"{cand_model} {e}"
                print(f"    [Exception] {cand_model} API error: {e}. Sleeping {backoff}s... (Attempt {attempt+1}/{max_retries})")
                time.sleep(backoff)

        if model_failed:
            fails = _model_consecutive_failures.get(cand_model, 0) + 1
            _model_consecutive_failures[cand_model] = fails
            if fails >= MODEL_COOLDOWN_THRESHOLD and len(candidate_models) > 1:
                _model_cooldown_until[cand_model] = time.monotonic() + MODEL_COOLDOWN_SECONDS
                print(f"    [Cooldown] {cand_model} failed {fails}x consecutively. Cooling down for {MODEL_COOLDOWN_SECONDS}s.")

        if model_idx + 1 < len(candidate_models):
            print(f"    [Fallback] {cand_model} unavailable ({last_error}). Switching to {candidate_models[model_idx + 1]}...")

    consecutive_api_failures += 1
    raise TransientAPIError(f"Exhausted models {candidate_models}: {last_error}")


def parse_extracted_json(raw_json):
    """Clean markdown codeblocks and parse raw JSON string."""
    if not raw_json:
        return None
    cleaned = raw_json.strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    if cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    cleaned = cleaned.strip()
    if not cleaned:
        return None
    try:
        return json.loads(cleaned)
    except Exception as e:
        print(f"    JSON Parsing Exception: {e}")
        return None


def get_metadata_url(candidate):
    """Extract grounding URL from candidate metadata if available."""
    try:
        grounding_metadata = candidate.get("groundingMetadata", {})
        chunks = grounding_metadata.get("groundingChunks", [])
        for chunk in chunks:
            web_info = chunk.get("web", {})
            uri = web_info.get("uri")
            if uri:
                return uri
    except Exception:
        pass
    return "N/A"


def is_generic_root_url(url):
    """Return True if url is a bare root URL of a known aggregator/generic domain."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        host = (parsed.netloc or "").lower()
        path = parsed.path or ""
        if host in GENERIC_ROOT_DOMAINS and path in ("", "/"):
            return True
    except Exception:
        return False
    return False


def resolve_redirect_url(url, timeout=10):
    """Resolve redirect links to absolute target URLs with standard browser headers."""
    if not url or url == "N/A":
        return "N/A"
    if "grounding-api-redirect" not in url and "vertexai" not in url:
        return "N/A" if is_generic_root_url(url) else url
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    }
    try:
        response = requests.head(url, headers=headers, allow_redirects=True, timeout=timeout)
        if "grounding-api-redirect" not in response.url and "vertexai" not in response.url:
            return "N/A" if is_generic_root_url(response.url) else response.url
    except Exception:
        try:
            response = requests.get(url, headers=headers, allow_redirects=True, timeout=timeout)
            if "grounding-api-redirect" not in response.url and "vertexai" not in response.url:
                return "N/A" if is_generic_root_url(response.url) else response.url
        except Exception:
            pass
    return "N/A"


def sanitize_extracted_dates(parsed, target_year=None):
    """
    Validates and cleans extracted dates upstream to prevent anomalies:
    1. Enforces year sanity bounds: year must be between target_year - 1 and target_year + 1.
    2. If abstract_deadline > submission_deadline -> clear abstract_deadline.
    3. If submission_deadline > notification_date -> clear notification_date.
    """
    if not parsed or not isinstance(parsed, dict):
        return parsed

    main_dates = parsed.get("main_track_dates")
    if not isinstance(main_dates, dict):
        return parsed

    abs_str = main_dates.get("abstract_submission")
    sub_str = main_dates.get("paper_submission")
    notif_str = main_dates.get("notification")

    def parse_d(d_str):
        if not d_str or d_str in ["N/A", "null", "None"]:
            return None
        try:
            return datetime.strptime(d_str, "%Y-%m-%d").date()
        except ValueError:
            return None

    abs_d = parse_d(abs_str)
    sub_d = parse_d(sub_str)
    notif_d = parse_d(notif_str)

    # Rule 1: Year sanity check against target_year bounds
    target_year_int = None
    if target_year is not None:
        try:
            target_year_int = int(target_year)
        except (ValueError, TypeError):
            pass

    if target_year_int is not None:
        if sub_d and (sub_d.year < target_year_int - 1 or sub_d.year > target_year_int + 1):
            print(f"    [Sanity Filter] Rejected submission date {sub_str} (year out of bounds for target {target_year_int})")
            main_dates["paper_submission"] = None
            sub_d = None
        if abs_d and (abs_d.year < target_year_int - 1 or abs_d.year > target_year_int + 1):
            print(f"    [Sanity Filter] Rejected abstract date {abs_str} (year out of bounds for target {target_year_int})")
            main_dates["abstract_submission"] = None
            abs_d = None
        if notif_d and (notif_d.year < target_year_int - 1 or notif_d.year > target_year_int + 2):
            print(f"    [Sanity Filter] Rejected notification date {notif_str} (year out of bounds for target {target_year_int})")
            main_dates["notification"] = None
            notif_d = None

    # Rule 2: Abstract deadline cannot be after submission deadline
    if abs_d and sub_d and abs_d > sub_d:
        print(f"    [Sanity Filter] Abstract deadline ({abs_str}) > Submission deadline ({sub_str}). Clearing abstract deadline.")
        main_dates["abstract_submission"] = None

    # Rule 3: Submission deadline cannot be after notification date
    if sub_d and notif_d and sub_d > notif_d:
        print(f"    [Sanity Filter] Submission deadline ({sub_str}) > Notification date ({notif_str}). Clearing notification date.")
        main_dates["notification"] = None

    parsed["main_track_dates"] = main_dates
    return parsed


# ==========================================
# DATA STRUCTURE & JSON DB HANDLING
# ==========================================
def load_database():
    """
    Load conferences_db.json.
    Structure: Dictionary indexed by Acronym.
    """
    if os.path.exists(DB_JSON_PATH):
        try:
            with open(DB_JSON_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    print(f"Loaded database with {len(data)} entries from {DB_JSON_PATH}")
                    return data
        except Exception as e:
            print(f"Warning: Failed to load {DB_JSON_PATH}: {e}")
    return {}


def save_database(db):
    """Atomic save of database dictionary to conferences_db.json and export to CSV."""
    tmp_json = DB_JSON_PATH + ".tmp"
    try:
        with open(tmp_json, "w", encoding="utf-8") as f:
            json.dump(db, f, indent=2, ensure_ascii=False)
        os.replace(tmp_json, DB_JSON_PATH)
        print(f"Database successfully saved to {DB_JSON_PATH} ({len(db)} entries).")
    except Exception as e:
        print(f"Error saving database JSON: {e}")

    # Export to conferences_filtrees.csv for frontend integration
    try:
        rows = []
        for acronym, entry in db.items():
            ac_val = entry.get("acronym", acronym)
            if acronym == "Acronym" or ac_val == "Acronym":
                continue
            conf_score = entry.get("confidence_score")
            raw_other_tracks = entry.get("other_tracks")
            if isinstance(raw_other_tracks, list):
                other_tracks_csv = json.dumps(raw_other_tracks, ensure_ascii=False)
            else:
                other_tracks_csv = raw_other_tracks or "N/A"
            row = {
                "Acronym": ac_val,
                "Year": entry.get("target_year") or entry.get("year") or TARGET_YEAR,
                "Name": entry.get("name", "N/A"),
                "Rank": entry.get("rank", "N/A"),
                "URL": entry.get("url", "N/A"),
                "Abstract Deadline": entry.get("abstract_deadline") or "N/A",
                "Submission Deadline": entry.get("submission_deadline") or "N/A",
                "Notification Date": entry.get("notification_date") or "N/A",
                "Timezone": entry.get("timezone") or "N/A",
                "Topics": entry.get("topics") or "N/A",
                "Short Description": entry.get("short_description") or "N/A",
                "Other Tracks": other_tracks_csv,
                "Confidence Score": conf_score if conf_score is not None else 0,
                "Status": entry.get("status_detail", entry.get("status", "N/A")),
                "Location": entry.get("location") or "N/A",
                "Conference Dates": entry.get("conference_dates") or "N/A",
                "CFP URL": entry.get("cfp_url") or "N/A",
                "Submission Mode": _format_submission_mode(entry),
                "Extended": "Yes" if entry.get("extended_deadline") else "No",
                "Last Checked": entry.get("last_checked") or "N/A",
                "Rebuttal Deadline": entry.get("rebuttal_deadline") or "N/A",
                "Acceptance Rate": entry.get("acceptance_rate") or "N/A",
            }
            rows.append(row)

        if rows:
            cols_order = [
                "Acronym", "Year", "Name", "Rank", "URL",
                "Abstract Deadline", "Submission Deadline", "Notification Date",
                "Timezone", "Topics", "Short Description", "Other Tracks",
                "Confidence Score", "Status",
                "Location", "Conference Dates", "CFP URL",
                "Submission Mode", "Extended", "Last Checked",
                "Rebuttal Deadline", "Acceptance Rate",
            ]
            tmp_csv = OUTPUT_CSV_PATH + ".tmp"
            with open(tmp_csv, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=cols_order, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            os.replace(tmp_csv, OUTPUT_CSV_PATH)
            print(f"Exported {len(rows)} records to {OUTPUT_CSV_PATH}")
    except Exception as e:
        print(f"Warning: Exporting CSV failed: {e}")


# ==========================================
# SHARED NORMALIZATION & CCF-DEADLINES SYNC
# ==========================================
def _extract_date_prefix(val):
    """Extract a valid YYYY-MM-DD date string or return None."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    if not s or s.upper() in ("TBD", "TBA", "N/A", "NULL", "NONE"):
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
    if not m:
        return None
    date_str = m.group(1)
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
        return date_str
    except ValueError:
        return None


def _apply_chronological_sanity(abs_str, sub_str, notif_str):
    """Enforce abstract <= submission <= notification on YYYY-MM-DD strings."""
    if abs_str and sub_str and abs_str > sub_str:
        abs_str = None
    if sub_str and notif_str and notif_str < sub_str:
        notif_str = None
    return abs_str, sub_str, notif_str


def _is_meaningful(val):
    """Return True if val carries non-placeholder content."""
    if val is None:
        return False
    s = str(val).strip()
    return s.lower() not in ("", "n/a", "null", "none", "tbd", "tba", "[]")


def _preserve_optional_str(new_val, old_val):
    """Return stripped new_val if meaningful, else old_val if meaningful, else None."""
    if _is_meaningful(new_val):
        return str(new_val).strip()
    if _is_meaningful(old_val):
        return str(old_val).strip()
    return None


def _normalize_review_mode(val):
    """Normalize review mode to double-blind, single-blind, open-review, or None."""
    if not _is_meaningful(val):
        return None
    s = str(val).strip().lower().replace("_", "-").replace(" ", "-")
    if "double" in s:
        return "double-blind"
    if "single" in s:
        return "single-blind"
    if "open" in s:
        return "open-review"
    return None


def _format_submission_mode(entry):
    """Format Submission Mode CSV column from review_mode, page_limit, and portal."""
    parts = []
    for key in ("review_mode", "page_limit", "portal"):
        val = entry.get(key)
        if _is_meaningful(val):
            parts.append(str(val).strip())
    return " | ".join(parts) if parts else "N/A"


def _reset_edition_fields(entry):
    """Reset edition-specific fields during yearly rollover while keeping persistent metadata."""
    entry["abstract_deadline"] = None
    entry["submission_deadline"] = None
    entry["rebuttal_deadline"] = None
    entry["notification_date"] = None
    entry["location"] = None
    entry["conference_dates"] = None
    entry["cfp_url"] = None
    entry["other_tracks"] = "N/A"
    entry["cycles"] = []
    entry["has_multiple_cycles"] = False
    entry["data_source"] = None
    entry["sources_matched"] = []


def _sanitize_cycles(raw_cycles):
    """Normalize a list of cycle dicts into the shared schema."""
    if not isinstance(raw_cycles, list):
        return []
    cycles = []
    for idx, c in enumerate(raw_cycles):
        if not isinstance(c, dict):
            continue
        abs_d = _extract_date_prefix(c.get("abstract_deadline"))
        sub_d = _extract_date_prefix(c.get("submission_deadline"))
        notif_d = _extract_date_prefix(c.get("notification_date"))
        abs_d, sub_d, notif_d = _apply_chronological_sanity(abs_d, sub_d, notif_d)
        name_val = str(c.get("name") or "").strip() or f"Round {len(cycles) + 1}"
        if any((abs_d, sub_d, notif_d)) or _is_meaningful(c.get("name")):
            cycles.append({
                "name": name_val,
                "abstract_deadline": abs_d,
                "submission_deadline": sub_d,
                "notification_date": notif_d,
            })
    return cycles


def fetch_ccfddl_catalog(timeout=15):
    """Fetch ccfddl allconf.yml catalog indexed by uppercase title, or {} on failure."""
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; ICORESearch/1.0)"
    }
    for url in CCFDDL_URLS:
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            if resp.status_code != 200:
                print(f"[Phase 0] ccfddl fetch failed for {url}: HTTP {resp.status_code}")
                continue
            raw_text = resp.content.decode("utf-8", errors="replace")
            raw_text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "", raw_text)
            data = yaml.safe_load(raw_text)
            if not isinstance(data, list):
                print(f"[Phase 0] Unexpected ccfddl payload type from {url}: {type(data).__name__}")
                continue
            catalog = {}
            for item in data:
                if isinstance(item, dict) and item.get("title"):
                    key = str(item["title"]).strip().upper()
                    if key:
                        catalog[key] = item
            print(f"[Phase 0] Loaded {len(catalog)} conferences from ccfddl ({url})")
            return catalog
        except Exception as e:
            print(f"[Phase 0] Error loading ccfddl from {url}: {e}")
    return {}


def _is_ccf_match_valid(acronym, core_name, ccf_entry):
    """Validate ccfddl match to prevent short-acronym false-positive collisions."""
    import sources_sync

    ac = (acronym or "").strip().upper()
    is_alias = ac in CORE_TO_CCF_ALIASES
    ccf_desc = (ccf_entry or {}).get("description") or ""
    return sources_sync.is_conference_match_valid(
        acronym,
        core_name,
        str(ccf_desc),
        is_explicit_alias=is_alias,
    )


def _apply_full_chronological_sanity_local(abs_str, sub_str, reb_str, notif_str):
    """Enforce abs <= sub <= reb <= notif on YYYY-MM-DD strings."""
    if abs_str and sub_str and abs_str > sub_str:
        abs_str = None
    if sub_str and reb_str and sub_str > reb_str:
        reb_str = None
    if sub_str and notif_str and notif_str < sub_str:
        notif_str = None
    if reb_str and notif_str and reb_str > notif_str:
        reb_str = None
    return abs_str, sub_str, reb_str, notif_str


def parse_ccfddl_edition(conf_ed, today):
    """
    Parse a ccfddl conference edition entry, merge split registration/submission
    pairs, build normalized cycles, and select primary active dates.
    """
    if today is None:
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    elif isinstance(today, str):
        today_str = today[:10]
    else:
        today_str = today.strftime("%Y-%m-%d")

    timeline = (conf_ed or {}).get("timeline") or []
    raw_items = []
    for item in timeline:
        if not isinstance(item, dict):
            continue
        comment = str(item.get("comment") or "").strip()
        abs_d = _extract_date_prefix(item.get("abstract_deadline"))
        sub_d = _extract_date_prefix(item.get("deadline"))
        reb_d = _extract_date_prefix(item.get("rebuttal_deadline") or item.get("rebuttal"))
        notif_d = _extract_date_prefix(item.get("decision_deadline"))

        is_standalone_rebuttal = (
            bool(re.search(r"rebuttal", comment, re.IGNORECASE))
            and not re.search(r"paper|submission|cycle|round|track|abstract", comment, re.IGNORECASE)
            and reb_d is None
            and sub_d is not None
            and abs_d is None
            and notif_d is None
        )
        if is_standalone_rebuttal and raw_items and raw_items[-1].get("reb") is None:
            raw_items[-1]["reb"] = sub_d
            continue

        raw_items.append({
            "comment": comment,
            "abs": abs_d,
            "sub": sub_d,
            "reb": reb_d,
            "notif": notif_d,
        })

    # Merge adjacent split registration/submission pairs within 14 days
    merged_items = []
    i = 0
    while i < len(raw_items):
        cur = raw_items[i]
        if i + 1 < len(raw_items):
            nxt = raw_items[i + 1]
            cur_is_reg = bool(re.search(r"abstract|registration", cur["comment"], re.IGNORECASE))
            nxt_is_sub = bool(re.search(r"paper|submission", nxt["comment"], re.IGNORECASE))
            if cur_is_reg and cur["abs"] is None and cur["sub"] and nxt_is_sub and nxt["sub"]:
                reg_dt = datetime.strptime(cur["sub"], "%Y-%m-%d").date()
                sub_dt = datetime.strptime(nxt["sub"], "%Y-%m-%d").date()
                if 0 <= (sub_dt - reg_dt).days <= 14:
                    merged_items.append({
                        "comment": nxt["comment"],
                        "abs": cur["sub"] if nxt["abs"] is None else nxt["abs"],
                        "sub": nxt["sub"],
                        "reb": nxt.get("reb") or cur.get("reb"),
                        "notif": nxt["notif"],
                    })
                    i += 2
                    continue
        merged_items.append(cur)
        i += 1

    cycles = []
    for item in merged_items:
        abs_d, sub_d, reb_d, notif_d = _apply_full_chronological_sanity_local(
            item["abs"], item["sub"], item.get("reb"), item["notif"]
        )
        if abs_d is None and sub_d is None and reb_d is None and notif_d is None:
            continue
        cycles.append({
            "name": item["comment"] or f"Round {len(cycles) + 1}",
            "abstract_deadline": abs_d,
            "submission_deadline": sub_d,
            "rebuttal_deadline": reb_d,
            "notification_date": notif_d,
        })

    # Select primary active dates: earliest upcoming cycle >= today, else latest past cycle
    primary_cycle = None
    upcoming = [c for c in cycles if c["submission_deadline"] and c["submission_deadline"] >= today_str]
    if upcoming:
        primary_cycle = min(upcoming, key=lambda c: c["submission_deadline"])
    else:
        with_sub = [c for c in cycles if c["submission_deadline"]]
        if with_sub:
            primary_cycle = max(with_sub, key=lambda c: c["submission_deadline"])
        elif cycles:
            primary_cycle = cycles[-1]

    return {
        "abstract_deadline": primary_cycle["abstract_deadline"] if primary_cycle else None,
        "submission_deadline": primary_cycle["submission_deadline"] if primary_cycle else None,
        "rebuttal_deadline": primary_cycle.get("rebuttal_deadline") if primary_cycle else None,
        "notification_date": primary_cycle["notification_date"] if primary_cycle else None,
        "cycles": cycles,
    }


def _find_ccf_edition(confs, year):
    """Find edition dict matching year in a ccfddl confs list."""
    for ed in confs or []:
        if not isinstance(ed, dict):
            continue
        try:
            if int(ed.get("year")) == year:
                return ed
        except (ValueError, TypeError):
            continue
    return None


def _record_source_matched(entry, source_id):
    """Add source_id to entry['sources_matched'] list without duplicates."""
    matched = entry.get("sources_matched")
    if not isinstance(matched, list):
        matched = []
    if source_id not in matched:
        matched.append(source_id)
    entry["sources_matched"] = matched


def sync_with_ccfddl(db, ccf_catalog, today=None):
    """
    Phase 0 deterministic sync against ccfddl catalog.
    Returns integer count of synced/updated entries.
    """
    if not ccf_catalog or not isinstance(db, dict):
        return 0

    if today is None:
        today_date = datetime.now(timezone.utc).date()
    elif isinstance(today, str):
        today_date = datetime.strptime(today[:10], "%Y-%m-%d").date()
    else:
        today_date = today
    today_str = today_date.strftime("%Y-%m-%d")

    synced_count = 0

    for acronym, entry in db.items():
        if not isinstance(entry, dict):
            continue
        if acronym == "Acronym" or entry.get("acronym") == "Acronym":
            continue
        if entry.get("manual_override") is True:
            continue

        try:
            target_year = int(entry.get("target_year") or entry.get("year") or TARGET_YEAR)
        except (ValueError, TypeError):
            target_year = TARGET_YEAR

        lookup_key = CORE_TO_CCF_ALIASES.get(acronym.upper(), acronym).upper()
        ccf_entry = ccf_catalog.get(lookup_key)
        if not ccf_entry:
            continue

        if not _is_ccf_match_valid(acronym, entry.get("name", ""), ccf_entry):
            continue

        confs = ccf_entry.get("confs") or []
        ed_cur = _find_ccf_edition(confs, target_year)
        ed_next = _find_ccf_edition(confs, target_year + 1)

        selected_ed = None
        selected_year = target_year
        parsed_ed = None

        if ed_cur is not None:
            parsed_cur = parse_ccfddl_edition(ed_cur, today_date)
            has_upcoming_cur = bool(
                parsed_cur["submission_deadline"] and parsed_cur["submission_deadline"] >= today_str
            )
            if not has_upcoming_cur and ed_next is not None:
                selected_ed = ed_next
                selected_year = target_year + 1
                parsed_ed = parse_ccfddl_edition(ed_next, today_date)
            else:
                selected_ed = ed_cur
                selected_year = target_year
                parsed_ed = parsed_cur
        elif ed_next is not None:
            selected_ed = ed_next
            selected_year = target_year + 1
            parsed_ed = parse_ccfddl_edition(ed_next, today_date)

        if selected_ed is None or parsed_ed is None:
            # Deterministic biennial cadence inference when both target_year and target_year+1 are absent
            years = sorted({
                int(ed["year"])
                for ed in confs
                if isinstance(ed, dict) and ed.get("year") is not None and str(ed.get("year")).strip().lstrip("-").isdigit()
            })
            if (
                len(years) >= 3
                and (years[-1] - years[-2] == 2)
                and (years[-2] - years[-3] == 2)
                and years[-1] == target_year - 1
                and entry.get("status") != "DONE"
            ):
                next_yr = target_year + 1
                entry["status"] = "BIENNIAL"
                entry["target_year"] = next_yr
                entry["year"] = next_yr
                entry["status_detail"] = f"Biennial edition (Next: {next_yr})"
                entry["last_checked"] = today_str
                entry["data_source"] = "ccfddl"
                _record_source_matched(entry, "ccfddl")
                synced_count += 1
            continue

        raw_url = selected_ed.get("link") or selected_ed.get("url")
        raw_url_str = str(raw_url).strip() if raw_url else ""
        valid_url = raw_url_str.startswith("http") and not is_generic_root_url(raw_url_str)

        abs_d, sub_d, reb_d, notif_d = _apply_full_chronological_sanity_local(
            parsed_ed["abstract_deadline"],
            parsed_ed["submission_deadline"],
            parsed_ed.get("rebuttal_deadline"),
            parsed_ed["notification_date"],
        )

        prev_status = entry.get("status")
        prev_year = entry.get("year")
        prev_sub = entry.get("submission_deadline")
        rolled_forward = (selected_year != target_year)

        # Common metadata enrichment
        tz = selected_ed.get("timezone")
        place = selected_ed.get("place")
        conf_dates = selected_ed.get("date")
        dblp = ccf_entry.get("dblp")

        if sub_d and valid_url:
            entry["target_year"] = selected_year
            entry["year"] = selected_year
            entry["url"] = raw_url_str
            if _is_meaningful(tz):
                entry["timezone"] = str(tz).strip()
            entry["location"] = str(place).strip() if _is_meaningful(place) else None
            entry["conference_dates"] = str(conf_dates).strip() if _is_meaningful(conf_dates) else None
            if _is_meaningful(dblp):
                entry["dblp_id"] = str(dblp).strip()
            entry["cycles"] = parsed_ed["cycles"]
            entry["has_multiple_cycles"] = len(parsed_ed["cycles"]) > 1
            entry["data_source"] = "ccfddl"

            if rolled_forward:
                entry["extended_deadline"] = False
                entry["cfp_url"] = None
                entry["rebuttal_deadline"] = reb_d
            elif prev_status == "DONE" and prev_year == selected_year and prev_sub and prev_sub < sub_d:
                entry["extended_deadline"] = True
                entry["rebuttal_deadline"] = reb_d if reb_d is not None else entry.get("rebuttal_deadline")
            else:
                entry.setdefault("extended_deadline", False)
                entry["rebuttal_deadline"] = reb_d if reb_d is not None else (
                    entry.get("rebuttal_deadline") if prev_year == selected_year else None
                )

            entry["abstract_deadline"] = abs_d
            entry["submission_deadline"] = sub_d
            entry["notification_date"] = notif_d
            entry["status"] = "DONE"
            entry["status_detail"] = "Success (CCF-Deadlines)"
            entry["confidence_score"] = 10
            entry["last_checked"] = today_str
            entry["hibernate_until"] = None
            entry["needs_manual_review"] = False
            _record_source_matched(entry, "ccfddl")
            synced_count += 1
        elif valid_url and (
            prev_status in ("PENDING", "NOT_FOUND")
            or (prev_status == "INCOMPLETE" and not _is_meaningful(entry.get("url")))
        ):
            entry["target_year"] = selected_year
            entry["year"] = selected_year
            entry["url"] = raw_url_str
            if _is_meaningful(tz):
                entry["timezone"] = str(tz).strip()
            entry["location"] = str(place).strip() if _is_meaningful(place) else None
            entry["conference_dates"] = str(conf_dates).strip() if _is_meaningful(conf_dates) else None
            if _is_meaningful(dblp):
                entry["dblp_id"] = str(dblp).strip()
            entry["cycles"] = parsed_ed["cycles"]
            entry["has_multiple_cycles"] = len(parsed_ed["cycles"]) > 1
            entry["data_source"] = "ccfddl"
            if rolled_forward or prev_status in ("PENDING", "NOT_FOUND"):
                entry["abstract_deadline"] = None
                entry["submission_deadline"] = None
                entry["rebuttal_deadline"] = None
                entry["notification_date"] = None
                entry["extended_deadline"] = False
                entry["cfp_url"] = None
            entry["status"] = "INCOMPLETE"
            entry["status_detail"] = "Site Found (Dates TBD - CCF-Deadlines)"
            entry["last_checked"] = today_str
            _record_source_matched(entry, "ccfddl")
            synced_count += 1

    print(f"[Phase 0] ccfddl sync updated {synced_count} conference entries.")
    return synced_count


# ==========================================
# TODO 2: YEARLY ROLLOVER & HIBERNATION
# ==========================================
def process_yearly_rollover(db_data):
    """
    Applies Year Rollover and Hibernation rules before batch selection.
    Modifies db_data directly.
    """
    today = datetime.now(timezone.utc).date()
    
    for acronym, entry in db_data.items():
        if entry.get("manual_override") is True:
            continue
            
        status = entry.get("status")
        # Ensure target_year is integer
        try:
            target_year = int(entry.get("target_year", TARGET_YEAR))
        except (ValueError, TypeError):
            target_year = TARGET_YEAR
            
        entry["target_year"] = target_year
        
        # Rule 1: Transition from DONE
        if status == "DONE":
            notif_str = entry.get("notification_date")
            paper_str = entry.get("submission_deadline")
            threshold_date = None
            
            if notif_str and notif_str != "N/A" and notif_str != "null":
                try:
                    threshold_date = datetime.strptime(notif_str, "%Y-%m-%d").date()
                except ValueError:
                    pass
            
            if not threshold_date and paper_str and paper_str != "N/A" and paper_str != "null":
                try:
                    paper_date = datetime.strptime(paper_str, "%Y-%m-%d").date()
                    threshold_date = paper_date + timedelta(days=60)
                except ValueError:
                    pass
                    
            if threshold_date and today > threshold_date:
                print(f"[Rollover] {acronym}: Edition {target_year} finished. Rolling over to {target_year + 1} and hibernating for 75 days.")
                entry["target_year"] = target_year + 1
                entry["year"] = target_year + 1
                entry["status"] = "PENDING"
                entry["status_detail"] = f"Edition {target_year} finished (Waiting for {target_year + 1})"
                entry["hibernate_until"] = (today + timedelta(days=75)).strftime("%Y-%m-%d")
                entry["last_checked"] = None
                entry["needs_manual_review"] = False
                entry["extended_deadline"] = False
                # Reset edition-specific fields while preserving persistent conference metadata
                _reset_edition_fields(entry)
                
        # Rule 2: Transition from NOT_FOUND / INCOMPLETE
        elif status in ["NOT_FOUND", "INCOMPLETE"]:
            try:
                nov_1st = datetime(target_year, 11, 1).date()
                if today > nov_1st:
                    print(f"[Rollover] {acronym}: Edition {target_year} missed (timeout). Rolling over to {target_year + 1}.")
                    entry["target_year"] = target_year + 1
                    entry["year"] = target_year + 1
                    entry["status"] = "PENDING"
                    entry["status_detail"] = f"Edition {target_year} not found (Waiting for {target_year + 1})"
                    entry["hibernate_until"] = None
                    entry["last_checked"] = None
                    entry["needs_manual_review"] = False
                    entry["extended_deadline"] = False
                    # Reset edition-specific fields while preserving persistent conference metadata
                    _reset_edition_fields(entry)
            except ValueError:
                pass


# ==========================================
# TODO 1: DYNAMIC COOLDOWN FOR VERIFICATION
# ==========================================
def is_done_eligible_for_verification(entry, today):
    """
    Evaluates if a DONE conference is eligible for re-verification based on dynamic cooldown rules.
    Returns: (is_eligible: bool, days_to_deadline: int)
    """
    sub_deadline_str = entry.get("submission_deadline")
    last_checked_str = entry.get("last_checked")

    if not sub_deadline_str or sub_deadline_str == "N/A":
        return False, 999

    try:
        sub_date = datetime.strptime(sub_deadline_str, "%Y-%m-%d").date()
    except ValueError:
        return False, 999

    days_to_deadline = (sub_date - today).days

    # Rule 1: Deadline has passed -> Ignore (no longer checked)
    if days_to_deadline < 0:
        return False, days_to_deadline

    # Calculate days since last check
    if not last_checked_str:
        days_since_last_check = 999
    else:
        try:
            last_checked_date = datetime.strptime(last_checked_str, "%Y-%m-%d").date()
            days_since_last_check = (today - last_checked_date).days
        except ValueError:
            days_since_last_check = 999

    # Rule 2: > 90 days remaining -> Eligible if > 30 days since last check
    if days_to_deadline > 90:
        return (days_since_last_check > 30), days_to_deadline

    # Rule 3: 31 to 90 days remaining -> Eligible if > 14 days since last check
    if 31 <= days_to_deadline <= 90:
        return (days_since_last_check > 14), days_to_deadline

    # Rule 4: 8 to 30 days remaining -> Eligible if > 5 days since last check
    if 8 <= days_to_deadline <= 30:
        return (days_since_last_check > 5), days_to_deadline

    # Rule 5: 0 to 7 days remaining -> Eligible if >= 2 days since last check
    if 0 <= days_to_deadline <= 7:
        return (days_since_last_check >= 2), days_to_deadline

    return False, days_to_deadline


# ==========================================
# TODO 2: TRIAGE & VASES COMMUNICANTS QUEUE
# ==========================================
def select_batch_to_process(db, core_csv_path, max_batch=MAX_BATCH_SIZE):
    """
    Selects a batch of up to max_batch conferences following priority rules:
      1. PENDING (max MAX_PENDING_SLOTS)
      2. INCOMPLETE (max MAX_INCOMPLETE_SLOTS, >10 days since last check)
      3. NOT_FOUND (max MAX_NOT_FOUND_SLOTS, >21 days since last check)
      4. DONE (Verification, sorted by days_to_deadline ASC to fill remaining quota)
      5. Surplus spillover from PENDING / INCOMPLETE / NOT_FOUND if remaining capacity exists.
    """
    if not os.path.exists(core_csv_path):
        print(f"Error: {core_csv_path} not found.")
        return []

    with open(core_csv_path, "r", encoding="utf-8", newline="") as f:
        core_rows = list(csv.reader(f))

    today = datetime.now(timezone.utc).date()

    candidates_pending = []
    candidates_incomplete = []
    candidates_not_found = []
    candidates_done_eligible = []

    # 1. Classify all conferences (columns: id, name, acronym, source, rank, active, for1, for2, for3)
    for row in core_rows:
        if len(row) < 5:
            continue
        acronym = str(row[2]).strip()
        name = str(row[1]).strip()
        rank = str(row[4]).strip()

        if (acronym == "Acronym" and name == "Title") or not acronym or acronym.lower() == "nan":
            continue

        if acronym not in db:
            current_year = today.year
            default_target = current_year + 1 if today.month >= 9 else current_year
            item_info = {"acronym": acronym, "name": name, "rank": rank, "year": default_target}
            candidates_pending.append((item_info, "PENDING (New)", "HARVEST"))
        else:
            entry = db[acronym]

            # Rule: If manual_override is True, totally ignore (never select for search or verification)
            if entry.get("manual_override") is True:
                print(f"  [Manual Override] Skipping {acronym} (manual_override=True)")
                continue

            # Hibernation check
            hibernate_str = entry.get("hibernate_until")
            if hibernate_str and hibernate_str not in ["null", "N/A"]:
                try:
                    hibernate_date = datetime.strptime(hibernate_str, "%Y-%m-%d").date()
                    if today < hibernate_date:
                        continue
                except ValueError:
                    pass

            target_year = entry.get("target_year", TARGET_YEAR)
            item_info = {"acronym": acronym, "name": name, "rank": rank, "year": target_year}

            status = entry.get("status", "PENDING")
            last_checked_str = entry.get("last_checked")

            if status == "PENDING" or not last_checked_str:
                candidates_pending.append((item_info, "PENDING", "HARVEST"))
            elif status == "INCOMPLETE":
                try:
                    last_checked_date = datetime.strptime(last_checked_str, "%Y-%m-%d").date()
                    if (today - last_checked_date).days > 10:
                        candidates_incomplete.append((item_info, f"INCOMPLETE (Checked {(today - last_checked_date).days}d ago)", "HARVEST"))
                except ValueError:
                    candidates_incomplete.append((item_info, "INCOMPLETE (Invalid Date)", "HARVEST"))
            elif status == "NOT_FOUND":
                try:
                    last_checked_date = datetime.strptime(last_checked_str, "%Y-%m-%d").date()
                    if (today - last_checked_date).days > 21:
                        candidates_not_found.append((item_info, f"NOT_FOUND (Checked {(today - last_checked_date).days}d ago)", "HARVEST"))
                except ValueError:
                    candidates_not_found.append((item_info, "NOT_FOUND (Invalid Date)", "HARVEST"))
            elif status in ["DISCONTINUED", "BIENNIAL", "TRIENNIAL"]:
                try:
                    last_checked_date = datetime.strptime(last_checked_str, "%Y-%m-%d").date()
                    # 90 days cooldown for inactive or non-annual conferences (safety net against false positives)
                    if (today - last_checked_date).days > 90:
                        candidates_not_found.append((item_info, f"{status} (Checked {(today - last_checked_date).days}d ago)", "HARVEST"))
                except ValueError:
                    candidates_not_found.append((item_info, f"{status} (Invalid Date)", "HARVEST"))
            elif status == "DONE":
                is_eligible, days_to_dl = is_done_eligible_for_verification(entry, today)
                if is_eligible:
                    item_info["days_to_deadline"] = days_to_dl
                    candidates_done_eligible.append((item_info, f"VERIFY_DONE ({days_to_dl}d to deadline)", "VERIFY"))

    # 2. Prioritize by CORE Rank (A -> A* -> B -> C -> rest) across all pools
    candidates_pending.sort(key=lambda x: get_rank_priority(x[0].get("rank")))
    candidates_incomplete.sort(key=lambda x: get_rank_priority(x[0].get("rank")))
    candidates_not_found.sort(key=lambda x: get_rank_priority(x[0].get("rank")))
    # DONE verifications: prioritize nearest deadlines, tie-break by preferred rank
    candidates_done_eligible.sort(
        key=lambda x: (x[0].get("days_to_deadline", 999), get_rank_priority(x[0].get("rank")))
    )

    # 3. Select allocations
    selected_pending = candidates_pending[:MAX_PENDING_SLOTS]
    selected_incomplete = candidates_incomplete[:MAX_INCOMPLETE_SLOTS]
    selected_not_found = candidates_not_found[:MAX_NOT_FOUND_SLOTS]

    batch = selected_pending + selected_incomplete + selected_not_found

    # 4. Fill remaining slots with eligible DONE verification candidates
    remaining_capacity = max_batch - len(batch)
    if remaining_capacity > 0:
        selected_done = candidates_done_eligible[:remaining_capacity]
        batch += selected_done
    else:
        selected_done = []

    # 5. Spillover: If still below max_batch, grab any surplus from PENDING, INCOMPLETE, NOT_FOUND
    if len(batch) < max_batch:
        used_acronyms = {item[0]["acronym"] for item in batch}
        surplus_candidates = [
            c for c in (candidates_pending + candidates_incomplete + candidates_not_found)
            if c[0]["acronym"] not in used_acronyms
        ]
        surplus_candidates.sort(key=lambda x: get_rank_priority(x[0].get("rank")))
        spillover_capacity = max_batch - len(batch)
        batch += surplus_candidates[:spillover_capacity]

    # 6. Final execution order: strictly process Rank A first, then A*, then B, then C, then rest
    batch.sort(key=lambda x: (get_rank_priority(x[0].get("rank")), 0 if x[2] == "VERIFY" else 1))

    print("=" * 60)
    print(f"BATCH SELECTION TRIAGE (Max: {max_batch}):")
    print(f"  1. PENDING (New)      : {len(selected_pending)} selected (Pool: {len(candidates_pending)})")
    print(f"  2. INCOMPLETE (>10d)  : {len(selected_incomplete)} selected (Pool: {len(candidates_incomplete)})")
    print(f"  3. NOT_FOUND (>21d)   : {len(selected_not_found)} selected (Pool: {len(candidates_not_found)})")
    print(f"  4. DONE (Verification): {len(selected_done)} selected (Pool: {len(candidates_done_eligible)})")
    print(f"Total Selected Batch Size : {len(batch)}")
    print("=" * 60)

    return batch


# ==========================================
# CASCADE HARVESTING STRATEGY (Phase 1 & 2)
# ==========================================
def extract_dates_cascade(acronym, name, year, api_key, model):
    """
    Executes the 2-Phase Cascade LLM Search Strategy for new/incomplete conferences.
    """
    # Phase 1: Official Site
    prompt1_1 = f"""[Active Internet Search Mode]
Find the official website for edition {year} of conference {acronym} ({name}).

STRICT SEARCH RULES:
1. Search ONLY on the official conference website (URL containing acronym and target year).
2. IGNORE aggregator sites like WikiCFP, Research.com, Call4Papers.
3. IGNORE past editions. We strictly want edition {year}.

Extract textual blocks concerning:
- Main Track dates (Abstract, Full Paper, Notification), including all submission rounds/cycles if multiple exist.
- Conference location (City, Country or Virtual) and conference dates.
- Submission rules: Call for Papers URL, review mode (double-blind, single-blind, open-review), page limit, and submission portal (e.g. OpenReview, EasyChair, HotCRP, CMT).
- Short scope description or "Call for Papers" listing topics.

Display raw extracts with the official site URL as source.
"""
    payload1_1 = {
        "contents": [{"role": "user", "parts": [{"text": prompt1_1}]}],
        "tools": [{"googleSearch": {}}]
    }
    
    print(f"  [Harvest Phase 1] Querying official website for {acronym} {year}...")
    res1_1 = make_grounded_gemini_api_call(payload1_1, api_key, model)
    
    if res1_1:
        candidates = res1_1.get("candidates", [])
        if candidates and candidates[0].get("content", {}).get("parts", []):
            model_parts1_1 = candidates[0]["content"]["parts"]
            time.sleep(2.5)
            
            prompt1_2 = f"""Analyze the retrieved text blocks.
Use your reasoning capability to ensure the information originates from the official website of edition {year}.

Strict Rules:
1. If the information does not concern {year}, or if no valid official website was found, set "year_found": false and all dates to null.
2. EXCEPTION: If the text explicitly states that dates concern edition {year} + 1, and there is no trace of edition {year}, accept the data, but return "year_found" as an integer (e.g. {year + 1}) instead of a boolean.
3. Do not guess dates. If TBD or TBA, set to null.

Generate ONLY a JSON object (no surrounding text) with the following structure:
{{
  "conference": {{"acronym": "{acronym}", "year_found": true/false or integer (e.g. {year + 1}), "timezone": "e.g. AoE" or null, "location": "City, Country" or "Virtual" or null, "conference_dates": "Month DD-DD, YYYY" or null}},
  "scope_and_topics": {{"short_description": "Short description or null", "topics": ["topic 1", "topic 2"]}},
  "main_track_dates": {{"abstract_submission": "YYYY-MM-DD" or null, "paper_submission": "YYYY-MM-DD" or null, "notification": "YYYY-MM-DD" or null}},
  "submission_info": {{"cfp_url": "Call for Papers URL" or null, "review_mode": "double-blind" or "single-blind" or "open-review" or null, "page_limit": "e.g. 8 pages + references" or null, "portal": "e.g. OpenReview, EasyChair" or null, "has_multiple_cycles": false}},
  "cycles": [{{"name": "Round 1", "abstract_deadline": "YYYY-MM-DD" or null, "submission_deadline": "YYYY-MM-DD" or null, "notification_date": "YYYY-MM-DD" or null}}],
  "other_tracks": [{{"track_name": "track name", "submission_date": "YYYY-MM-DD" or null}}],
  "source_url": "URL du site officiel",
  "confidence_score": 10
}}
"""
            payload1_2 = {
                "contents": [
                    {"role": "user", "parts": [{"text": prompt1_1}]},
                    {"role": "model", "parts": model_parts1_1},
                    {"role": "user", "parts": [{"text": prompt1_2}]}
                ]
            }
            
            print(f"  [Harvest Phase 1] JSON Extraction & Analysis...")
            res1_2 = make_grounded_gemini_api_call(
                payload1_2, api_key, model, timeout=JSON_TIMEOUT_SECONDS, prefer_fast_model=True
            )
            if res1_2:
                candidates2 = res1_2.get("candidates", [])
                if candidates2 and candidates2[0].get("content", {}).get("parts", []):
                    raw_json = candidates2[0]["content"]["parts"][-1].get("text", "").strip()
                    parsed = parse_extracted_json(raw_json)
                    if isinstance(parsed, dict):
                        source_url = parsed.get("source_url")
                        if not source_url or source_url == "N/A" or "grounding-api-redirect" in str(source_url):
                            source_url = get_metadata_url(candidates2[0])
                        parsed["source_url"] = resolve_redirect_url(source_url)
                        parsed = sanitize_extracted_dates(parsed, year)

                        conf_info = parsed.get("conference") or {}
                        if not isinstance(conf_info, dict):
                            conf_info = {}
                        main_dates = parsed.get("main_track_dates") or {}
                        if not isinstance(main_dates, dict):
                            main_dates = {}

                        conf_year_found = conf_info.get("year_found", False)
                        paper_sub = main_dates.get("paper_submission")

                        if conf_year_found and paper_sub:
                            print(f"  -> SUCCESS (Harvest Phase 1): Official site and submission deadline found!")
                            parsed["status_detail"] = "Success (Official Site)"
                            parsed["data_source"] = "official_site"
                            return parsed

    time.sleep(3.0)

    # Phase 2: Aggregators
    prompt2_1 = f"""[Active Internet Search Mode]
We could not find the dates on the official website for edition {year} of conference {acronym} ({name}).

Search specifically on academic aggregators:
1. Primary: WikiCFP (query: site:wikicfp.com "{acronym} {year}").
2. Secondary: Research.com or other academic directories.

Extract textual blocks mentioning dates (Abstract, Paper, Notification, multiple cycles if any), location, conference dates, submission details (CFP URL, review mode, page limit, portal), and topics for edition {year}.
"""
    payload2_1 = {
        "contents": [{"role": "user", "parts": [{"text": prompt2_1}]}],
        "tools": [{"googleSearch": {}}]
    }
    
    print(f"  [Harvest Phase 2] Querying aggregators (WikiCFP)...")
    res2_1 = make_grounded_gemini_api_call(payload2_1, api_key, model)
    if res2_1:
        candidates = res2_1.get("candidates", [])
        if candidates and candidates[0].get("content", {}).get("parts", []):
            model_parts2_1 = candidates[0]["content"]["parts"]
            time.sleep(2.5)
            
            prompt2_2 = f"""Analyze the retrieved text blocks.
Strict Rules:
1. If the information does not concern {year}, set "year_found": false and all dates to null.
2. EXCEPTION: If the text explicitly states that dates concern edition {year} + 1, and there is no trace of edition {year}, accept the data, but return "year_found" as an integer (e.g. {year + 1}) instead of a boolean.
3. Do not guess dates. If TBD or TBA, set to null.

Generate ONLY a JSON object (no surrounding text) with the following structure:
{{
  "conference": {{"acronym": "{acronym}", "year_found": true/false or integer, "timezone": "e.g. AoE" or null, "location": "City, Country" or "Virtual" or null, "conference_dates": "Month DD-DD, YYYY" or null}},
  "scope_and_topics": {{"short_description": "Short description or null", "topics": ["topic 1", "topic 2"]}},
  "main_track_dates": {{"abstract_submission": "YYYY-MM-DD" or null, "paper_submission": "YYYY-MM-DD" or null, "notification": "YYYY-MM-DD" or null}},
  "submission_info": {{"cfp_url": "Call for Papers URL" or null, "review_mode": "double-blind" or "single-blind" or "open-review" or null, "page_limit": "e.g. 8 pages + references" or null, "portal": "e.g. OpenReview, EasyChair" or null, "has_multiple_cycles": false}},
  "cycles": [{{"name": "Round 1", "abstract_deadline": "YYYY-MM-DD" or null, "submission_deadline": "YYYY-MM-DD" or null, "notification_date": "YYYY-MM-DD" or null}}],
  "other_tracks": [{{"track_name": "track name", "submission_date": "YYYY-MM-DD" or null}}],
  "source_url": "URL of the found source",
  "confidence_score": 10
}}
"""
            payload2_2 = {
                "contents": [
                    {"role": "user", "parts": [{"text": prompt2_1}]},
                    {"role": "model", "parts": model_parts2_1},
                    {"role": "user", "parts": [{"text": prompt2_2}]}
                ]
            }
            
            print(f"  [Harvest Phase 2] JSON Extraction & Analysis...")
            res2_2 = make_grounded_gemini_api_call(
                payload2_2, api_key, model, timeout=JSON_TIMEOUT_SECONDS, prefer_fast_model=True
            )
            if res2_2:
                candidates2 = res2_2.get("candidates", [])
                if candidates2 and candidates2[0].get("content", {}).get("parts", []):
                    raw_json = candidates2[0]["content"]["parts"][-1].get("text", "").strip()
                    parsed = parse_extracted_json(raw_json)
                    if isinstance(parsed, dict):
                        source_url = parsed.get("source_url")
                        if not source_url or source_url == "N/A" or "grounding-api-redirect" in str(source_url):
                            source_url = get_metadata_url(candidates2[0])
                        parsed["source_url"] = resolve_redirect_url(source_url)
                        parsed = sanitize_extracted_dates(parsed, year)

                        conf_info = parsed.get("conference") or {}
                        if not isinstance(conf_info, dict):
                            conf_info = {}
                        main_dates = parsed.get("main_track_dates") or {}
                        if not isinstance(main_dates, dict):
                            main_dates = {}

                        conf_year_found = conf_info.get("year_found", False)
                        paper_sub = main_dates.get("paper_submission")

                        if conf_year_found and paper_sub:
                            print(f"  -> SUCCESS (Harvest Phase 2): Found on aggregator.")
                            parsed["status_detail"] = "Success (Fallback Aggregators)"
                            parsed["data_source"] = "aggregator"
                        else:
                            print(f"  -> INCOMPLETE / NOT FOUND: Dates not found.")
                            parsed["status_detail"] = "Wrong Edition / Date Not Found"
                            parsed["data_source"] = "aggregator" if (conf_year_found or paper_sub or (parsed.get("source_url") not in (None, "N/A", ""))) else None
                        return parsed

    return None


# ==========================================
# PHASE 3: PERIODICITY & ACTIVITY DIAGNOSTIC
# ==========================================
def check_periodicity_and_status(acronym, name, year, api_key, model):
    """
    Executes an AI grounded diagnostic when normal date extraction fails.
    Determines if a conference is biennial, triennial, or discontinued/inactive.
    """
    prompt1 = f"""[Active Internet Search Mode]
We are investigating the academic conference {acronym} ({name}). We could not find upcoming dates for edition {year}.

Search specifically for:
1. What is the frequency/periodicity of {acronym}? Is it annual, biennial (held every 2 years), or triennial?
2. When was the last held edition of {acronym} (what year)?
3. Is {acronym} officially discontinued, merged, or defunct?

Extract factual evidence from reliable conference records, DBLP summaries, wiki, or official site archives.
"""
    payload1 = {
        "contents": [{"role": "user", "parts": [{"text": prompt1}]}],
        "tools": [{"googleSearch": {}}]
    }

    print(f"  [Harvest Phase 3 - Diagnostic] Querying periodicity & activity for {acronym}...")
    res1 = make_grounded_gemini_api_call(payload1, api_key, model)
    if not res1:
        return None

    candidates = res1.get("candidates", [])
    if not candidates or not candidates[0].get("content", {}).get("parts", []):
        return None

    model_parts = candidates[0]["content"]["parts"]
    time.sleep(2.5)

    prompt2 = f"""Analyze the retrieved factual text blocks about conference {acronym} ({name}).

Strict Rules:
1. Determine "periodicity": must be strictly one of "annual", "biennial", "triennial", or "unknown".
2. Determine "last_known_year": the integer year of the most recent confirmed edition (e.g. 2022, 2025, 2026). If completely unknown, return null.
3. Determine "is_discontinued": true ONLY IF there is explicit evidence that the conference is discontinued, cancelled, merged, or has not been held since 2022 or earlier; otherwise false.

Generate ONLY a JSON object (no surrounding text or markdown fences) with the following structure:
{{
  "acronym": "{acronym}",
  "periodicity": "annual" | "biennial" | "triennial" | "unknown",
  "last_known_year": integer or null,
  "is_discontinued": true or false,
  "reasoning": "short factual justification"
}}
"""
    payload2 = {
        "contents": [
            {"role": "user", "parts": [{"text": prompt1}]},
            {"role": "model", "parts": model_parts},
            {"role": "user", "parts": [{"text": prompt2}]}
        ]
    }

    print(f"  [Harvest Phase 3 - Diagnostic] JSON Analysis...")
    res2 = make_grounded_gemini_api_call(
        payload2, api_key, model, timeout=JSON_TIMEOUT_SECONDS, prefer_fast_model=True
    )
    if res2:
        candidates2 = res2.get("candidates", [])
        if candidates2 and candidates2[0].get("content", {}).get("parts", []):
            raw_json = candidates2[0]["content"]["parts"][-1].get("text", "").strip()
            return parse_extracted_json(raw_json)

    return None


# ==========================================
# TODO 3 & 5: VERIFICATION VIA LLM DELEGATION
# ==========================================
def verify_done_conference(acronym, entry, target_year, api_key, model):
    """
    Executes TODO 3 & 5: Delegates webpage inspection directly to Gemma's browsing capability.
    Uses exact prompt to check for deadline extensions on source_url.
    """
    source_url = entry.get("url", "N/A")
    if not source_url or source_url == "N/A" or not source_url.startswith("http"):
        print(f"  -> Verification impossible for {acronym}: URL missing or invalid ({source_url}). Demoted to INCOMPLETE.")
        entry["status"] = "INCOMPLETE"
        entry["status_detail"] = "URL missing for verification"
        entry["last_checked"] = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
        return {"url_invalid_demoted": True}

    old_abstract_date = entry.get("abstract_deadline") or "N/A"
    old_paper_date = entry.get("submission_deadline") or "N/A"

    prompt_verification = f"""[Active Internet Search Mode]
Use your web browsing capabilities to inspect this specific page: {source_url}
This is the official website for conference {acronym} {target_year}.

Previously extracted Main Track dates:
- Abstract: {old_abstract_date}
- Full Paper: {old_paper_date}

Your mission is to read the page to verify if these dates are still current or if a deadline extension has been announced (often indicated by "Deadline Extended" or "Firm Deadline").

Rules:
1. If the dates displayed on the page match the old ones, return them as is.
2. If the text mentions extended deadlines, return the NEW dates.
3. Do not guess. If the page fails to load or the edition year differs, return null.

Return ONLY strict JSON (no markdown fences or explanatory text) with the following structure:
{{
  "main_track_dates": {{
    "abstract_submission": "YYYY-MM-DD" or null,
    "paper_submission": "YYYY-MM-DD" or null
  }},
  "is_extended": true/false,
  "confidence_score": 10
}}
"""
    payload_verify = {
        "contents": [{"role": "user", "parts": [{"text": prompt_verification}]}],
        "tools": [{"googleSearch": {}}]
    }

    print(f"  [Verify LLM] Querying Gemma browsing for {acronym} ({source_url})...")
    res = make_grounded_gemini_api_call(payload_verify, api_key, model)

    if res:
        candidates = res.get("candidates", [])
        if candidates and candidates[0].get("content", {}).get("parts", []):
            raw_json = candidates[0]["content"]["parts"][-1].get("text", "").strip()
            parsed = parse_extracted_json(raw_json)
            return sanitize_extracted_dates(parsed, target_year)

    return None


# ==========================================
# TODO 4: CONFLICT RESOLUTION LOGIC
# ==========================================
def process_verification_result(entry, verify_res, today_str):
    """
    Applies TODO 4 Conflict Resolution Rules:
      - New == Old -> Update last_checked
      - New > Old  -> Update deadline dates, set extended_deadline=True
      - New < Old or New is null -> Keep DB dates, set needs_manual_review=True
    """
    old_paper_str = entry.get("submission_deadline")
    
    if isinstance(verify_res, dict) and verify_res.get("url_invalid_demoted"):
        # Entry status was already updated to INCOMPLETE in verify_done_conference
        return entry

    if not verify_res or not isinstance(verify_res, dict):
        print("  -> Verification response invalid. Flagging for manual review.")
        entry["needs_manual_review"] = True
        entry["last_checked"] = today_str
        return entry

    main_dates = verify_res.get("main_track_dates") or {}
    if not isinstance(main_dates, dict):
        main_dates = {}
    new_paper_str = main_dates.get("paper_submission")
    new_abstract_str = main_dates.get("abstract_submission")

    # If new paper date is missing or null
    if not new_paper_str or new_paper_str == "null" or new_paper_str == "N/A":
        print(f"  -> Verification returned null/missing date. Keeping old date ({old_paper_str}) and flagging needs_manual_review.")
        entry["needs_manual_review"] = True
        entry["last_checked"] = today_str
        return entry

    # Parse and compare dates
    try:
        old_paper_date = datetime.strptime(old_paper_str, "%Y-%m-%d").date() if old_paper_str else None
        new_paper_date = datetime.strptime(new_paper_str, "%Y-%m-%d").date()
    except ValueError:
        print(f"  -> Date parsing error (Old: {old_paper_str}, New: {new_paper_str}). Flagging needs_manual_review.")
        entry["needs_manual_review"] = True
        entry["last_checked"] = today_str
        return entry

    if old_paper_date is None:
        # DB had no submission date, set new date
        entry["submission_deadline"] = new_paper_str
        if new_abstract_str and new_abstract_str != "null":
            entry["abstract_deadline"] = new_abstract_str
        entry["last_checked"] = today_str
        return entry

    if new_paper_date == old_paper_date:
        print(f"  -> Verification CONFIRMED: Submission deadline remains {old_paper_str}.")
        entry["needs_manual_review"] = False
        entry["last_checked"] = today_str
    elif new_paper_date > old_paper_date:
        print(f"  -> EXTENSION DETECTED! Deadline extended from {old_paper_str} to {new_paper_str}.")
        entry["submission_deadline"] = new_paper_str
        if new_abstract_str and new_abstract_str != "null":
            entry["abstract_deadline"] = new_abstract_str
        entry["extended_deadline"] = True
        entry["needs_manual_review"] = False
        entry["last_checked"] = today_str
    else: # new_paper_date < old_paper_date
        print(f"  -> DISCREPANCY DETECTED: New date ({new_paper_str}) is earlier than Old date ({old_paper_str}). Flagging needs_manual_review.")
        entry["needs_manual_review"] = True
        entry["last_checked"] = today_str

    return entry


def _preserve_non_empty(new_val, old_val, invalid_values=("", "N/A", "null", "None", "[]")):
    """Return new_val if meaningful, otherwise fall back to old_val if meaningful."""
    if new_val is not None and str(new_val).strip() not in invalid_values:
        return new_val
    if old_val is not None and str(old_val).strip() not in invalid_values:
        return old_val
    return "N/A"


def _write_run_summary(processed_count, ccfddl_synced, circuit_breaker_triggered, db, sources_telemetry=None):
    """Write .pipeline_run_summary.json atomically for CI health monitoring."""
    done_count = sum(
        1 for entry in (db or {}).values()
        if isinstance(entry, dict) and entry.get("status") == "DONE"
    )
    summary = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "processed_count": processed_count,
        "ccfddl_synced": ccfddl_synced,
        "sources_telemetry": sources_telemetry or {},
        "api_calls_count": api_calls_count,
        "model_calls_count": dict(model_calls_count),
        "model_tokens_count": dict(model_tokens_count),
        "consecutive_api_failures": consecutive_api_failures,
        "circuit_breaker_triggered": bool(circuit_breaker_triggered),
        "done_count": done_count,
    }
    tmp_summary = SUMMARY_JSON_PATH + ".tmp"
    try:
        with open(tmp_summary, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
        os.replace(tmp_summary, SUMMARY_JSON_PATH)
    except Exception as e:
        print(f"Warning: Failed to write run summary to {SUMMARY_JSON_PATH}: {e}")


# ==========================================
# MAIN EXECUTION PIPELINE
# ==========================================
def main():
    global active_fallback_models, model_calls_count, model_tokens_count
    global _model_request_timestamps, _model_token_window, _model_consecutive_failures, _model_cooldown_until
    config = load_config()
    api_key = config.get("gemini_api_key")
    model = config.get("model_id")
    active_fallback_models = config.get("fallback_models", list(DEFAULT_FALLBACK_MODELS))
    model_calls_count = {}
    model_tokens_count = {}
    _model_request_timestamps = {}
    _model_token_window = {}
    _model_consecutive_failures = {}
    _model_cooldown_until = {}

    if not api_key:
        print("Error: GEMINI_API_KEY environment variable or config key is missing.")
        sys.exit(1)

    print("=" * 60)
    print("STARTING AUTONOMOUS CONFERENCE DATABASE PIPELINE")
    print(f"Timestamp   : {datetime.now(timezone.utc).isoformat()}")
    print(f"Model ID    : {model} (Fallbacks: {active_fallback_models})")
    print(f"API Target  : Max {MAX_API_CALLS_HARD_LIMIT} calls (Kill switch at {KILL_SWITCH_THRESHOLD})")
    print(f"Time Budget : {MAX_RUNTIME_SECONDS}s (Circuit breaker at {MAX_CONSECUTIVE_API_FAILURES} consecutive errors)")
    print("=" * 60)

    start_time = time.monotonic()
    db = {}
    processed_count = 0
    ccfddl_synced = 0
    sources_telemetry = {}
    circuit_breaker_triggered = False

    try:
        # Load Database
        db = load_database()

        # Process yearly rollover before selecting batch
        process_yearly_rollover(db)

        # Save rollover transitions even if batch is empty or interrupted later
        save_database(db)

        # Phase 0: Fault-Isolated Multi-Source Deterministic Sync
        import sources_sync
        sources_telemetry = sources_sync.sync_all_open_sources(db, CORE_CSV_PATH)
        ccfddl_synced = sources_telemetry.get("by_source", {}).get("ccfddl", 0)
        if sources_telemetry.get("total_updated", 0) > 0:
            save_database(db)

        # Select batch to process today
        batch = select_batch_to_process(db, CORE_CSV_PATH, max_batch=MAX_BATCH_SIZE)

        if not batch:
            print("No conferences to process today. Exiting.")
            return

        for item, reason, action_type in batch:
            if time.monotonic() - start_time >= MAX_RUNTIME_SECONDS:
                print("\n" + "!" * 60)
                print(f"[TIME BUDGET REACHED] Elapsed >= {MAX_RUNTIME_SECONDS}s. Cleanly stopping batch loop...")
                print("!" * 60)
                break

            if consecutive_api_failures >= MAX_CONSECUTIVE_API_FAILURES:
                circuit_breaker_triggered = True
                print("\n" + "!" * 60)
                print(f"[CIRCUIT BREAKER] {consecutive_api_failures} consecutive API failures. Cleanly stopping batch loop...")
                print("!" * 60)
                break

            acronym = item["acronym"]
            name = item["name"]
            rank = item["rank"]
            year = item["year"]

            processed_count += 1
            today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

            print(f"\n[{processed_count}/{len(batch)}] Processing {acronym} ({name}, Rank {rank}) [{reason}]...")

            try:
                if action_type == "VERIFY":
                    # Execution of TODO 3 & 4 for DONE conferences
                    entry = db.get(acronym, {})
                    verify_res = verify_done_conference(acronym, entry, year, api_key, model)
                    db[acronym] = process_verification_result(entry, verify_res, today_str)

                else:  # HARVEST mode (PENDING, INCOMPLETE, NOT_FOUND)
                    existing = db.get(acronym, {})
                    extracted = extract_dates_cascade(acronym, name, year, api_key, model)

                    if isinstance(extracted, dict):
                        conf_info = extracted.get("conference") or {}
                        if not isinstance(conf_info, dict):
                            conf_info = {}
                        main_dates = extracted.get("main_track_dates") or {}
                        if not isinstance(main_dates, dict):
                            main_dates = {}
                        scope_topics = extracted.get("scope_and_topics") or {}
                        if not isinstance(scope_topics, dict):
                            scope_topics = {}
                        sub_info = extracted.get("submission_info") or {}
                        if not isinstance(sub_info, dict):
                            sub_info = {}

                        conf_year_found = conf_info.get("year_found", False)
                        paper_sub = main_dates.get("paper_submission")

                        topics_list = scope_topics.get("topics", [])
                        topics_str = ", ".join(str(t) for t in topics_list if t) if isinstance(topics_list, list) and topics_list else "N/A"

                        # Check for year > target_year detection (TODO 5)
                        if isinstance(conf_year_found, int) and conf_year_found > year:
                            print(f"  -> Anticipated Detection: Found edition {conf_year_found} instead of {year}!")
                            year = conf_year_found
                            conf_year_found = True

                        raw_url = extracted.get("source_url", "N/A")
                        if is_generic_root_url(raw_url):
                            raw_url = "N/A"
                        valid_new_url = (raw_url not in [None, "N/A", "null", ""]) and str(raw_url).startswith("http")

                        existing_url = existing.get("url", "N/A")
                        if is_generic_root_url(existing_url):
                            existing_url = "N/A"
                        final_url = raw_url if valid_new_url else _preserve_non_empty(raw_url, existing_url)

                        if conf_year_found and paper_sub and valid_new_url:
                            state_status = "DONE"
                        elif conf_year_found or paper_sub or valid_new_url:
                            state_status = "INCOMPLETE"
                        else:
                            state_status = "NOT_FOUND"

                        other_tracks_raw = extracted.get("other_tracks")
                        other_tracks_str = str(other_tracks_raw) if other_tracks_raw is not None else "N/A"

                        raw_cfp_url = sub_info.get("cfp_url")
                        valid_cfp_url = (
                            raw_cfp_url
                            if _is_meaningful(raw_cfp_url)
                            and str(raw_cfp_url).strip().startswith("http")
                            and not is_generic_root_url(str(raw_cfp_url))
                            else None
                        )

                        sanitized_cycles = _sanitize_cycles(extracted.get("cycles"))
                        existing_cycles = existing.get("cycles") if isinstance(existing.get("cycles"), list) else []
                        final_cycles = sanitized_cycles if sanitized_cycles else existing_cycles
                        final_has_multi = (
                            bool(sub_info.get("has_multiple_cycles"))
                            or len(final_cycles) > 1
                            or (not sanitized_cycles and bool(existing.get("has_multiple_cycles", False)))
                        )

                        entry = {
                            "status": state_status,
                            "status_detail": extracted.get("status_detail", state_status),
                            "last_checked": today_str,
                            "manual_override": existing.get("manual_override", False),
                            "hibernate_until": None,
                            "acronym": acronym,
                            "target_year": year,
                            "year": year,
                            "name": name,
                            "rank": rank,
                            "url": final_url,
                            "abstract_deadline": main_dates.get("abstract_submission"),
                            "submission_deadline": paper_sub,
                            "notification_date": main_dates.get("notification"),
                            "timezone": _preserve_optional_str(conf_info.get("timezone"), existing.get("timezone")),
                            "topics": _preserve_non_empty(topics_str, existing.get("topics")),
                            "short_description": _preserve_non_empty(scope_topics.get("short_description"), existing.get("short_description")),
                            "other_tracks": _preserve_non_empty(other_tracks_str, existing.get("other_tracks")),
                            "confidence_score": extracted.get("confidence_score") if extracted.get("confidence_score") is not None else 0,
                            "extended_deadline": bool(existing.get("extended_deadline", False)) if existing.get("year") == year else False,
                            "needs_manual_review": False if state_status == "DONE" else bool(existing.get("needs_manual_review", False)),
                            "location": _preserve_optional_str(conf_info.get("location"), existing.get("location")),
                            "conference_dates": _preserve_optional_str(conf_info.get("conference_dates"), existing.get("conference_dates")),
                            "cfp_url": _preserve_optional_str(valid_cfp_url, existing.get("cfp_url")),
                            "review_mode": _preserve_optional_str(_normalize_review_mode(sub_info.get("review_mode")), existing.get("review_mode")),
                            "page_limit": _preserve_optional_str(sub_info.get("page_limit"), existing.get("page_limit")),
                            "portal": _preserve_optional_str(sub_info.get("portal"), existing.get("portal")),
                            "has_multiple_cycles": final_has_multi,
                            "cycles": final_cycles,
                            "dblp_id": _preserve_optional_str(None, existing.get("dblp_id")),
                            "data_source": _preserve_optional_str(extracted.get("data_source"), existing.get("data_source")),
                            "rebuttal_deadline": existing.get("rebuttal_deadline"),
                            "acceptance_rate": existing.get("acceptance_rate"),
                            "acceptance_rate_pct": existing.get("acceptance_rate_pct"),
                            "sources_matched": existing.get("sources_matched") if isinstance(existing.get("sources_matched"), list) else [],
                        }
                    else:
                        existing_url = existing.get("url", "N/A")
                        if is_generic_root_url(existing_url):
                            existing_url = "N/A"
                        state_status = "NOT_FOUND"
                        entry = {
                            "status": state_status,
                            "status_detail": "Grounded Search Failed",
                            "last_checked": today_str,
                            "manual_override": existing.get("manual_override", False),
                            "hibernate_until": None,
                            "acronym": acronym,
                            "target_year": year,
                            "year": year,
                            "name": name,
                            "rank": rank,
                            "url": _preserve_non_empty("N/A", existing_url),
                            "abstract_deadline": None,
                            "submission_deadline": None,
                            "notification_date": None,
                            "timezone": _preserve_optional_str(None, existing.get("timezone")),
                            "topics": _preserve_non_empty("N/A", existing.get("topics")),
                            "short_description": _preserve_non_empty("N/A", existing.get("short_description")),
                            "other_tracks": _preserve_non_empty("N/A", existing.get("other_tracks")),
                            "confidence_score": 0,
                            "extended_deadline": bool(existing.get("extended_deadline", False)),
                            "needs_manual_review": bool(existing.get("needs_manual_review", False)),
                            "location": _preserve_optional_str(None, existing.get("location")),
                            "conference_dates": _preserve_optional_str(None, existing.get("conference_dates")),
                            "cfp_url": _preserve_optional_str(None, existing.get("cfp_url")),
                            "review_mode": _preserve_optional_str(None, existing.get("review_mode")),
                            "page_limit": _preserve_optional_str(None, existing.get("page_limit")),
                            "portal": _preserve_optional_str(None, existing.get("portal")),
                            "has_multiple_cycles": bool(existing.get("has_multiple_cycles", False)),
                            "cycles": existing.get("cycles") if isinstance(existing.get("cycles"), list) else [],
                            "dblp_id": _preserve_optional_str(None, existing.get("dblp_id")),
                            "data_source": _preserve_optional_str(None, existing.get("data_source")),
                            "rebuttal_deadline": existing.get("rebuttal_deadline"),
                            "acceptance_rate": existing.get("acceptance_rate"),
                            "acceptance_rate_pct": existing.get("acceptance_rate_pct"),
                            "sources_matched": existing.get("sources_matched") if isinstance(existing.get("sources_matched"), list) else [],
                        }

                    # If NOT_FOUND, perform Phase 3 diagnostic to check if conference is non-annual or discontinued
                    if entry["status"] == "NOT_FOUND":
                        time.sleep(3.0)
                        diag = check_periodicity_and_status(acronym, name, year, api_key, model)
                        if isinstance(diag, dict):
                            periodicity = str(diag.get("periodicity", "annual")).lower()
                            is_disc = bool(diag.get("is_discontinued", False))
                            last_known = diag.get("last_known_year")

                            if is_disc or (isinstance(last_known, int) and (year - last_known) >= 4):
                                print(f"  -> DIAGNOSTIC DETECTED: Discontinued / Inactive since {last_known or 'past'}")
                                entry["status"] = "DISCONTINUED"
                                entry["status_detail"] = f"Discontinued (Last edition: {last_known or 'Unknown'})"
                            elif periodicity in ["biennial", "triennial"]:
                                next_year = year + 1 if periodicity == "biennial" else year + 2
                                print(f"  -> DIAGNOSTIC DETECTED: {periodicity.capitalize()} conference (Last: {last_known}, Next expected: {next_year})")
                                entry["status"] = periodicity.upper()
                                entry["status_detail"] = f"{periodicity.capitalize()} edition (Next: {next_year})"
                                entry["target_year"] = next_year
                                entry["year"] = next_year
                                entry["hibernate_until"] = f"{datetime.now(timezone.utc).year}-09-01"

                    db[acronym] = entry
            except TransientAPIError as e:
                print(f"  [Skipped] Transient API error for {acronym}: {e}. Preserving existing DB state.")
                if consecutive_api_failures >= MAX_CONSECUTIVE_API_FAILURES:
                    circuit_breaker_triggered = True
                    print("\n" + "!" * 60)
                    print(f"[CIRCUIT BREAKER] {consecutive_api_failures} consecutive API failures. Cleanly stopping batch loop...")
                    print("!" * 60)
                    break
                time.sleep(3.5)
                continue

            # Progressive atomic save after every conference
            save_database(db)

            # KILL SWITCH CHECK
            if api_calls_count >= KILL_SWITCH_THRESHOLD:
                print("\n" + "!" * 60)
                print(f"[KILL SWITCH ACTIVATED] API Calls count ({api_calls_count}) reached threshold ({KILL_SWITCH_THRESHOLD}).")
                print("Cleanly stopping batch loop and saving state...")
                print("!" * 60)
                break

            time.sleep(3.5)  # Rate limit safety delay

        # Final Save
        save_database(db)
        print("\n" + "=" * 60)
        print("FINISHED DAILY PIPELINE BATCH")
        print(f"Total API Calls Executed : {api_calls_count}")
        print(f"Total Database Entries   : {len(db)}")
        print("=" * 60)
    finally:
        _write_run_summary(
            processed_count,
            ccfddl_synced,
            circuit_breaker_triggered,
            db,
            sources_telemetry=sources_telemetry,
        )


if __name__ == "__main__":
    main()
