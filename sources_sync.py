#!/usr/bin/env python3
"""
sources_sync.py - Fault-Isolated Multi-Source Deterministic Sync Hub

Synchronizes and cross-enriches conference deadlines and metadata from 6 open
sources in priority order without LLM calls:
  1. ccfddl (CCF-Deadlines allconf.yml)
  2. sec-deadlines (Security conferences)
  3. se-deadlines (Software Engineering + sibling tracks)
  4. hf-ai-deadlines (HuggingFace AI-Deadlines tarball)
  5. xr-hci-deadlines (XR/HCI metadata & biennial cadence; never forecasts)
  6. ccfddl-acc (CCF acceptance rates allacc.yml)
"""

import ast
import csv
import io
import json
import os
import re
import tarfile
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
import yaml

# ==========================================
# CONSTANTS & SOURCE ENDPOINTS
# ==========================================
USER_AGENT = "Mozilla/5.0 (compatible; ICORESearch/2.0)"

SEC_DEADLINES_URLS = [
    "https://raw.githubusercontent.com/sec-deadlines/sec-deadlines.github.io/master/_data/conferences.yml",
]

SE_DEADLINES_URLS = [
    "https://raw.githubusercontent.com/se-deadlines/se-deadlines.github.io/main/_data/conferences.yml",
]

SE_CORE_RANKINGS_URLS = [
    "https://raw.githubusercontent.com/se-deadlines/se-deadlines.github.io/main/_data/core_rankings.yml",
]

HF_AI_DEADLINES_URLS = [
    "https://codeload.github.com/huggingface/ai-deadlines/tar.gz/refs/heads/main",
]

XR_HCI_DEADLINES_URLS = [
    "https://raw.githubusercontent.com/EPeillard/xr-hci-deadlines/main/conferences.json",
]

CCF_ACC_URLS = [
    "https://ccfddl.github.io/conference/allacc.yml",
    "https://ccfddl.com/conference/allacc.yml",
]

SEC_TO_CORE_ALIASES = {
    "S&P": "SP",
    "USENIX SECURITY": "USENIX-Security",
    "EUROS&P": "EuroS&P",
    "WISEC": "ACM_WiSec",
    "ACM WISEC": "ACM_WiSec",
    "ACM ASIACCS": "ASIACCS",
    "ASIACCS": "ASIACCS",
    "C&C": "IMACC",
}

HF_TO_CORE_ALIASES = {
    "ACM MM": "ACMMM",
    "MM": "ACMMM",
    "KDD": "KDD",
    "SIGKDD": "KDD",
    "SIGGRAPH ASIA": "SiggraphA",
    "ECML-PKDD": "ECML PKDD",
    "INTERSPEECH": "Interspeech",
}

XR_TO_CORE_ALIASES = {
    "IEEE VR": "VR",
}

VALID_ACRONYM_WHITELIST = {"SIGGRAPH", "INTERSPEECH", "EUROSYS", "WWW"}

MATCH_STOPWORDS = {
    "international", "conference", "symposium", "workshop", "ieee", "acm",
    "on", "of", "the", "and", "for", "in", "annual", "joint", "european",
    "asian", "american", "national", "world", "congress", "meeting",
    "proceedings", "transactions", "society", "association", "australasian",
}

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

DEFAULT_TARGET_YEAR = 2027


# ==========================================
# CORE UTILITIES
# ==========================================
def safe_load_yaml_bytes(raw_bytes):
    """Safely decode UTF-8 YAML bytes, sanitize tabs/control chars, and parse."""
    if raw_bytes is None:
        return None
    try:
        if isinstance(raw_bytes, (bytes, bytearray)):
            text = raw_bytes.decode("utf-8", errors="replace")
        else:
            text = str(raw_bytes)
        text = text.replace("\t", "  ")
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "", text)
        if not text.strip():
            return None
        return yaml.safe_load(text)
    except Exception as e:
        print(f"[sources_sync] YAML parse error: {e}")
        return None


def http_get_bytes(urls, timeout=15, retries=2):
    """Try primary/fallback URLs with retries on 5xx/network errors; never raises."""
    if not urls:
        return None
    if isinstance(urls, str):
        urls = [urls]
    headers = {"User-Agent": USER_AGENT}
    for url in urls:
        for attempt in range(retries + 1):
            try:
                resp = requests.get(url, headers=headers, timeout=timeout)
                if resp.status_code == 200:
                    return resp.content
                if resp.status_code >= 500:
                    print(f"[sources_sync] HTTP {resp.status_code} for {url} (attempt {attempt + 1}/{retries + 1})")
                    if attempt < retries:
                        time.sleep(0.2 * (attempt + 1))
                        continue
                else:
                    print(f"[sources_sync] HTTP {resp.status_code} for {url}; skipping retries")
                break
            except requests.RequestException as e:
                print(f"[sources_sync] Request error for {url} (attempt {attempt + 1}/{retries + 1}): {e}")
                if attempt < retries:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                break
            except Exception as e:
                print(f"[sources_sync] Unexpected error fetching {url}: {e}")
                break
    print(f"[sources_sync] All fetch attempts failed for: {urls}")
    return None


def is_conference_match_valid(
    acronym,
    core_name,
    ext_description,
    is_explicit_alias=False,
    matched_by_core_id=False,
):
    """Validate an external source match against CORE conference name using stems/aliases."""
    if matched_by_core_id or is_explicit_alias:
        return True
    ac_upper = (acronym or "").strip().upper()
    if ac_upper in VALID_ACRONYM_WHITELIST:
        return True

    core_lower = (core_name or "").lower()
    ext_lower = (ext_description or "").lower()

    w1 = [
        w for w in re.findall(r"[a-z0-9]+", core_lower)
        if len(w) >= 3 and w not in MATCH_STOPWORDS
    ]
    w2 = [
        w for w in re.findall(r"[a-z0-9]+", ext_lower)
        if len(w) >= 3 and w not in MATCH_STOPWORDS
    ]

    if not w1 or not w2:
        return False

    stems1 = {w[:5] for w in w1}
    stems2 = {w[:5] for w in w2}
    if stems1 & stems2:
        return True

    if any(w in ext_lower for w in w1 if len(w) >= 5):
        return True
    if any(w in core_lower for w in w2 if len(w) >= 5):
        return True

    return False


def load_core_id_map(core_csv_path):
    """Map CORE_all26.csv ID string -> Acronym string."""
    mapping = {}
    if not core_csv_path or not os.path.exists(core_csv_path):
        return mapping
    try:
        with open(core_csv_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.reader(f)
            for row in reader:
                if len(row) < 3:
                    continue
                core_id = str(row[0]).strip()
                acronym = str(row[2]).strip()
                if not core_id or core_id == "ID" or not acronym or acronym.lower() == "nan":
                    continue
                mapping[core_id] = acronym
    except Exception as e:
        print(f"[sources_sync] Failed loading CORE ID map from {core_csv_path}: {e}")
    return mapping


def _apply_full_chronological_sanity(abs_d, sub_d, reb_d, notif_d):
    """
    Enforce chronological ordering across YYYY-MM-DD strings:
      - abs_d <= sub_d (clear abs_d if violated)
      - sub_d <= reb_d (clear reb_d if violated)
      - sub_d <= notif_d (clear notif_d if violated)
      - reb_d <= notif_d (clear reb_d if violated)
    """
    if abs_d and sub_d and abs_d > sub_d:
        abs_d = None
    if sub_d and reb_d and sub_d > reb_d:
        reb_d = None
    if sub_d and notif_d and sub_d > notif_d:
        notif_d = None
    if reb_d and notif_d and reb_d > notif_d:
        reb_d = None
    return abs_d, sub_d, reb_d, notif_d


# ==========================================
# INTERNAL NORMALIZATION HELPERS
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


def _is_meaningful(val):
    """Return True if val carries non-placeholder content."""
    if val is None:
        return False
    if isinstance(val, list):
        return len(val) > 0
    s = str(val).strip()
    return s.lower() not in ("", "n/a", "null", "none", "tbd", "tba", "[]")


def _is_generic_root_url(url):
    """Return True if url is a bare root URL of a known aggregator domain."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        host = (parsed.netloc or "").lower()
        path = parsed.path or ""
        return host in GENERIC_ROOT_DOMAINS and path in ("", "/")
    except Exception:
        return False


def _valid_http_url(url):
    """Return stripped URL if valid non-generic HTTP(S) URL, else None."""
    if not _is_meaningful(url):
        return None
    s = str(url).strip()
    if s.startswith("http") and not _is_generic_root_url(s):
        return s
    return None


def _normalize_today(today):
    """Return (today_date, today_str) for None, str, or date."""
    if today is None:
        today_date = datetime.now(timezone.utc).date()
    elif isinstance(today, str):
        today_date = datetime.strptime(today[:10], "%Y-%m-%d").date()
    elif isinstance(today, datetime):
        today_date = today.date()
    else:
        today_date = today
    return today_date, today_date.strftime("%Y-%m-%d")


def _format_conference_dates(raw_date, year=None):
    """Normalize conference date string and append year if 4-digit year missing."""
    if not _is_meaningful(raw_date):
        return None
    s = raw_date.strftime("%Y-%m-%d") if hasattr(raw_date, "strftime") else str(raw_date).strip()
    if year and not re.search(r"\b\d{4}\b", s):
        s = f"{s}, {year}"
    return s


def _add_source_matched(entry, source_id):
    """Append source_id to entry['sources_matched'] without duplicates."""
    matched = entry.get("sources_matched")
    if not isinstance(matched, list):
        matched = []
    if source_id not in matched:
        matched.append(source_id)
    entry["sources_matched"] = matched


def _normalize_other_tracks(raw_tracks):
    """Convert stored other_tracks (str or list) into a clean list of track dicts."""
    if isinstance(raw_tracks, list):
        items = raw_tracks
    elif isinstance(raw_tracks, str):
        s = raw_tracks.strip()
        if not _is_meaningful(s):
            return []
        try:
            items = json.loads(s)
        except Exception:
            try:
                items = ast.literal_eval(s)
            except Exception:
                return []
    else:
        return []

    if not isinstance(items, list):
        return []

    normalized = []
    seen = set()
    for t in items:
        if not isinstance(t, dict):
            continue
        tname = str(t.get("track_name") or "").strip()
        sdate = _extract_date_prefix(t.get("submission_date"))
        turl = _valid_http_url(t.get("url"))
        if not tname:
            continue
        key = (tname, sdate)
        if key in seen:
            continue
        seen.add(key)
        normalized.append({
            "track_name": tname,
            "submission_date": sdate,
            "url": turl,
        })
    return normalized


def _merge_other_tracks(entry, new_tracks):
    """Fold new_tracks into entry['other_tracks'] without duplicating track_name+submission_date."""
    if not new_tracks:
        return False
    existing = _normalize_other_tracks(entry.get("other_tracks"))
    seen = {(t["track_name"], t["submission_date"]) for t in existing}
    added = False
    for t in new_tracks:
        tname = str(t.get("track_name") or "").strip()
        sdate = _extract_date_prefix(t.get("submission_date"))
        turl = _valid_http_url(t.get("url"))
        if not tname:
            continue
        key = (tname, sdate)
        if key in seen:
            continue
        seen.add(key)
        existing.append({
            "track_name": tname,
            "submission_date": sdate,
            "url": turl,
        })
        added = True
    if added:
        entry["other_tracks"] = existing
    return added


def _select_primary_cycle(cycles, today_str):
    """Select earliest upcoming cycle >= today_str, else latest cycle."""
    if not cycles:
        return None
    upcoming = [c for c in cycles if c.get("submission_deadline") and c["submission_deadline"] >= today_str]
    if upcoming:
        return min(upcoming, key=lambda c: c["submission_deadline"])
    with_sub = [c for c in cycles if c.get("submission_deadline")]
    if with_sub:
        return max(with_sub, key=lambda c: c["submission_deadline"])
    return cycles[-1]


def _pick_edition_from_candidates(candidates_by_year, target_year, is_done, today_str):
    """
    Choose edition payload for target_year (or target_year + 1 if not DONE and
    target_year is absent or has no upcoming deadline).
    candidates_by_year: dict[int, dict] where each dict has parsed fields.
    """
    if not candidates_by_year:
        return None, None

    if is_done:
        ed = candidates_by_year.get(target_year)
        return (target_year, ed) if ed else (None, None)

    ed_cur = candidates_by_year.get(target_year)
    ed_next = candidates_by_year.get(target_year + 1)

    if ed_cur is not None:
        sub_cur = ed_cur.get("submission_deadline")
        has_upcoming_cur = bool(sub_cur and sub_cur >= today_str)
        if not has_upcoming_cur and ed_next is not None:
            return target_year + 1, ed_next
        return target_year, ed_cur
    if ed_next is not None:
        return target_year + 1, ed_next
    return None, None


def _build_acronym_lookup(db):
    """Build UPPERCASE_ACRONYM -> original DB key mapping."""
    lookup = {}
    for k, v in db.items():
        if not isinstance(v, dict):
            continue
        if k == "Acronym" or v.get("acronym") == "Acronym":
            continue
        lookup[k.upper()] = k
    return lookup


def _apply_deadline_candidate(entry, candidate, selected_year, source_id, source_label, today_str):
    """
    Apply a normalized deadline/metadata candidate to a DB entry following strict
    priority & cross-enrichment rules. Returns True if entry was updated/enriched.
    """
    if entry.get("manual_override") is True:
        return False

    prev_status = entry.get("status")
    try:
        prev_year = int(entry.get("year") or entry.get("target_year") or selected_year)
    except (ValueError, TypeError):
        prev_year = selected_year

    abs_d, sub_d, reb_d, notif_d = _apply_full_chronological_sanity(
        candidate.get("abstract_deadline"),
        candidate.get("submission_deadline"),
        candidate.get("rebuttal_deadline"),
        candidate.get("notification_date"),
    )
    valid_url = _valid_http_url(candidate.get("url"))
    cycles = candidate.get("cycles") or []
    location = candidate.get("location") if _is_meaningful(candidate.get("location")) else None
    conf_dates = candidate.get("conference_dates") if _is_meaningful(candidate.get("conference_dates")) else None
    tz = str(candidate.get("timezone")).strip() if _is_meaningful(candidate.get("timezone")) else None
    dblp_id = str(candidate.get("dblp_id")).strip() if _is_meaningful(candidate.get("dblp_id")) else None
    topics = str(candidate.get("topics")).strip() if _is_meaningful(candidate.get("topics")) else None
    short_desc = str(candidate.get("short_description")).strip() if _is_meaningful(candidate.get("short_description")) else None

    if prev_status == "DONE":
        if selected_year != prev_year:
            return False
        enriched = False
        cur_sub = _extract_date_prefix(entry.get("submission_deadline"))
        cur_abs = _extract_date_prefix(entry.get("abstract_deadline"))
        cur_reb = _extract_date_prefix(entry.get("rebuttal_deadline"))
        cur_notif = _extract_date_prefix(entry.get("notification_date"))

        new_abs = cur_abs if cur_abs else abs_d
        new_reb = cur_reb if cur_reb else reb_d
        new_notif = cur_notif if cur_notif else notif_d
        new_abs, cur_sub, new_reb, new_notif = _apply_full_chronological_sanity(
            new_abs, cur_sub, new_reb, new_notif
        )
        if cur_abs is None and new_abs is not None:
            entry["abstract_deadline"] = new_abs
            enriched = True
        if cur_reb is None and new_reb is not None:
            entry["rebuttal_deadline"] = new_reb
            enriched = True
        if cur_notif is None and new_notif is not None:
            entry["notification_date"] = new_notif
            enriched = True

        if not _is_meaningful(entry.get("location")) and location:
            entry["location"] = location
            enriched = True
        if not _is_meaningful(entry.get("conference_dates")) and conf_dates:
            entry["conference_dates"] = conf_dates
            enriched = True
        if not _is_meaningful(entry.get("timezone")) and tz:
            entry["timezone"] = tz
            enriched = True
        if not _is_meaningful(entry.get("dblp_id")) and dblp_id:
            entry["dblp_id"] = dblp_id
            enriched = True
        if not _is_meaningful(entry.get("topics")) and topics:
            entry["topics"] = topics
            enriched = True
        if not _is_meaningful(entry.get("short_description")) and short_desc:
            entry["short_description"] = short_desc
            enriched = True
        if not entry.get("cycles") and cycles:
            entry["cycles"] = cycles
            entry["has_multiple_cycles"] = len(cycles) > 1
            enriched = True

        if enriched:
            _add_source_matched(entry, source_id)
        return enriched

    # Entry is NOT DONE yet
    if sub_d and valid_url:
        rolled_forward = (selected_year != prev_year)
        prev_sub = _extract_date_prefix(entry.get("submission_deadline"))

        entry["target_year"] = selected_year
        entry["year"] = selected_year
        entry["url"] = valid_url
        if tz:
            entry["timezone"] = tz
        if location:
            entry["location"] = location
        elif rolled_forward:
            entry["location"] = None
        if conf_dates:
            entry["conference_dates"] = conf_dates
        elif rolled_forward:
            entry["conference_dates"] = None
        if dblp_id and not _is_meaningful(entry.get("dblp_id")):
            entry["dblp_id"] = dblp_id
        if not _is_meaningful(entry.get("topics")) and topics:
            entry["topics"] = topics
        if not _is_meaningful(entry.get("short_description")) and short_desc:
            entry["short_description"] = short_desc

        entry["cycles"] = cycles
        entry["has_multiple_cycles"] = len(cycles) > 1
        entry["data_source"] = source_id

        if rolled_forward:
            entry["extended_deadline"] = False
            entry["cfp_url"] = None
        elif prev_sub and prev_year == selected_year and prev_sub < sub_d:
            entry["extended_deadline"] = True
        else:
            entry.setdefault("extended_deadline", False)

        entry["abstract_deadline"] = abs_d
        entry["submission_deadline"] = sub_d
        entry["rebuttal_deadline"] = reb_d
        entry["notification_date"] = notif_d
        entry["status"] = "DONE"
        entry["status_detail"] = f"Success ({source_label})"
        entry["confidence_score"] = 10
        entry["last_checked"] = today_str
        entry["hibernate_until"] = None
        entry["needs_manual_review"] = False
        _add_source_matched(entry, source_id)
        return True

    # URL without submission deadline -> promote PENDING/NOT_FOUND or URL-less INCOMPLETE
    if valid_url and (
        prev_status in ("PENDING", "NOT_FOUND")
        or (prev_status == "INCOMPLETE" and not _valid_http_url(entry.get("url")))
    ):
        rolled_forward = (selected_year != prev_year)
        entry["target_year"] = selected_year
        entry["year"] = selected_year
        entry["url"] = valid_url
        if tz:
            entry["timezone"] = tz
        if location:
            entry["location"] = location
        if conf_dates:
            entry["conference_dates"] = conf_dates
        if dblp_id and not _is_meaningful(entry.get("dblp_id")):
            entry["dblp_id"] = dblp_id
        if not _is_meaningful(entry.get("topics")) and topics:
            entry["topics"] = topics
        if not _is_meaningful(entry.get("short_description")) and short_desc:
            entry["short_description"] = short_desc
        entry["cycles"] = cycles
        entry["has_multiple_cycles"] = len(cycles) > 1
        entry["data_source"] = source_id
        if rolled_forward or prev_status in ("PENDING", "NOT_FOUND"):
            entry["abstract_deadline"] = None
            entry["submission_deadline"] = None
            entry["rebuttal_deadline"] = None
            entry["notification_date"] = None
            entry["extended_deadline"] = False
            entry["cfp_url"] = None
        entry["status"] = "INCOMPLETE"
        entry["status_detail"] = f"Site Found (Dates TBD - {source_label})"
        entry["last_checked"] = today_str
        _add_source_matched(entry, source_id)
        return True

    return False


# ==========================================
# ADAPTER 1: CCF-DEADLINES
# ==========================================
def sync_ccfddl_adapter(db, today_date, catalog_out=None):
    """Adapter 1: reuse update_db.fetch_ccfddl_catalog + update_db.sync_with_ccfddl."""
    import update_db

    catalog = update_db.fetch_ccfddl_catalog()
    if not catalog:
        return 0, False, set()
    if isinstance(catalog_out, dict):
        catalog_out.update(catalog)

    before_snapshots = {
        k: json.dumps(v, sort_keys=True, default=str)
        for k, v in db.items()
        if isinstance(v, dict)
    }
    count = update_db.sync_with_ccfddl(db, catalog, today=today_date)
    updated_keys = {
        k for k, v in db.items()
        if isinstance(v, dict) and json.dumps(v, sort_keys=True, default=str) != before_snapshots.get(k)
    }
    return count, True, updated_keys


# ==========================================
# ADAPTER 2: SEC-DEADLINES
# ==========================================
def _parse_sec_record(rec, today_str):
    """Parse a single sec-deadlines YAML item into normalized fields."""
    try:
        year = int(rec.get("year"))
    except (ValueError, TypeError):
        return None, None

    raw_deadline = rec.get("deadline")
    raw_abs = rec.get("abstract_deadline")
    abs_list = raw_abs if isinstance(raw_abs, list) else None
    single_abs = _extract_date_prefix(raw_abs) if not isinstance(raw_abs, list) else None

    if isinstance(raw_deadline, list):
        dl_items = raw_deadline
    elif raw_deadline is not None:
        dl_items = [raw_deadline]
    else:
        dl_items = []

    cycles = []
    for idx, dl_val in enumerate(dl_items):
        sub_d = _extract_date_prefix(dl_val)
        if not sub_d:
            continue
        abs_d = _extract_date_prefix(abs_list[idx]) if (abs_list and idx < len(abs_list)) else single_abs
        abs_d, sub_d, _, _ = _apply_full_chronological_sanity(abs_d, sub_d, None, None)
        cycles.append({
            "name": f"Round {len(cycles) + 1}",
            "abstract_deadline": abs_d,
            "submission_deadline": sub_d,
            "rebuttal_deadline": None,
            "notification_date": None,
        })

    primary = _select_primary_cycle(cycles, today_str)
    abs_d = primary["abstract_deadline"] if primary else single_abs
    sub_d = primary["submission_deadline"] if primary else None

    dblp_raw = str(rec.get("dblp") or "").strip()
    dblp_id = None
    if dblp_raw:
        m = re.search(r"dblp\.org/db/conf/([^/]+)", dblp_raw)
        if m:
            dblp_id = m.group(1)

    comment = str(rec.get("comment") or "")
    tz = rec.get("timezone")
    if not _is_meaningful(tz) and "aoe" in comment.lower():
        tz = "AoE"

    return year, {
        "abstract_deadline": abs_d,
        "submission_deadline": sub_d,
        "rebuttal_deadline": None,
        "notification_date": _extract_date_prefix(rec.get("notification") or rec.get("decision_deadline")),
        "cycles": cycles,
        "url": rec.get("link") or rec.get("url"),
        "location": rec.get("place"),
        "conference_dates": _format_conference_dates(rec.get("date"), year),
        "timezone": tz,
        "dblp_id": dblp_id,
    }


def sync_sec_deadlines_adapter(db, today_date, raw_bytes=None):
    """Adapter 2: fetch & sync SEC-Deadlines."""
    _, today_str = _normalize_today(today_date)
    if raw_bytes is None:
        raw_bytes = http_get_bytes(SEC_DEADLINES_URLS)
    if raw_bytes is None:
        return 0, False, set()

    data = safe_load_yaml_bytes(raw_bytes)
    if not isinstance(data, list):
        print("[sources_sync] sec-deadlines payload invalid or empty")
        return 0, False, set()

    acro_lookup = _build_acronym_lookup(db)
    grouped = {}  # core_key -> {year: parsed_dict}

    for rec in data:
        if not isinstance(rec, dict):
            continue
        raw_name = rec.get("name") or rec.get("title")
        if not raw_name:
            continue
        cleaned_name = re.sub(r"\s*\(.*?\)\s*", "", str(raw_name)).strip()
        raw_upper = cleaned_name.upper()
        is_alias = raw_upper in SEC_TO_CORE_ALIASES
        target_upper = SEC_TO_CORE_ALIASES.get(raw_upper, raw_upper).upper()
        core_key = acro_lookup.get(target_upper)
        if not core_key:
            continue

        entry = db[core_key]
        ext_desc = " ".join(
            str(rec.get(f) or "") for f in ("description", "full_name", "title", "comment")
        ).strip()
        if not is_conference_match_valid(
            core_key, entry.get("name", ""), ext_desc, is_explicit_alias=is_alias
        ):
            continue

        year, parsed = _parse_sec_record(rec, today_str)
        if year is None or parsed is None:
            continue
        grouped.setdefault(core_key, {})[year] = parsed

    updated_keys = set()
    for core_key, candidates_by_year in grouped.items():
        entry = db[core_key]
        try:
            target_year = int(entry.get("target_year") or entry.get("year") or DEFAULT_TARGET_YEAR)
        except (ValueError, TypeError):
            target_year = DEFAULT_TARGET_YEAR

        sel_year, cand = _pick_edition_from_candidates(
            candidates_by_year, target_year, entry.get("status") == "DONE", today_str
        )
        if cand and _apply_deadline_candidate(
            entry, cand, sel_year, "sec-deadlines", "SEC-Deadlines", today_str
        ):
            updated_keys.add(core_key)

    return len(updated_keys), True, updated_keys


# ==========================================
# ADAPTER 3: SE-DEADLINES
# ==========================================
def _build_se_name_to_core_acr(rankings_data, core_id_map):
    """Map SE-Deadlines conference names to CORE acronyms via core_rankings.yml + core_id_map."""
    mapping = {}
    if not rankings_data or not core_id_map:
        return mapping

    if isinstance(rankings_data, list):
        for item in rankings_data:
            if not isinstance(item, dict):
                continue
            se_name = item.get("name") or item.get("title") or item.get("conference") or item.get("acronym")
            cid = item.get("core_id") or item.get("id") or item.get("coreId")
            if se_name and cid is not None:
                cid_str = str(cid).strip()
                if cid_str in core_id_map:
                    mapping[str(se_name).strip().upper()] = core_id_map[cid_str]
    elif isinstance(rankings_data, dict):
        for key, val in rankings_data.items():
            cid = val.get("core_id") or val.get("id") or val.get("coreId") if isinstance(val, dict) else val
            if cid is not None:
                cid_str = str(cid).strip()
                if cid_str in core_id_map:
                    mapping[str(key).strip().upper()] = core_id_map[cid_str]
    return mapping


def _extract_se_abstract_from_note(note):
    """Parse 'Abstract submission/registration deadline on Month DD, YYYY' from note."""
    if not note:
        return None
    m = re.search(
        r"Abstract\s+(?:submission|registration)\s+deadline\s+on\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})",
        str(note),
    )
    if not m:
        return None
    date_text = m.group(1)
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(date_text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _parse_se_record(rec, today_str):
    """Parse a single se-deadlines YAML record into normalized fields."""
    try:
        year = int(rec.get("year"))
    except (ValueError, TypeError):
        return None, None

    note = str(rec.get("note") or "")
    raw_abs = rec.get("abstract_deadline")
    single_abs = _extract_date_prefix(raw_abs) or _extract_se_abstract_from_note(note)

    raw_deadline = rec.get("deadline")
    if isinstance(raw_deadline, list):
        dl_items = raw_deadline
    elif raw_deadline is not None:
        dl_items = [raw_deadline]
    else:
        dl_items = []

    cycles = []
    for dl_val in dl_items:
        sub_d = _extract_date_prefix(dl_val)
        if not sub_d:
            continue
        abs_d, sub_d, _, _ = _apply_full_chronological_sanity(single_abs, sub_d, None, None)
        cycles.append({
            "name": f"Round {len(cycles) + 1}",
            "abstract_deadline": abs_d,
            "submission_deadline": sub_d,
            "rebuttal_deadline": None,
            "notification_date": None,
        })

    primary = _select_primary_cycle(cycles, today_str)
    abs_d = primary["abstract_deadline"] if primary else single_abs
    sub_d = primary["submission_deadline"] if primary else None

    tz = rec.get("timezone")
    if not _is_meaningful(tz) and "aoe" in note.lower():
        tz = "AoE"

    return year, {
        "abstract_deadline": abs_d,
        "submission_deadline": sub_d,
        "rebuttal_deadline": None,
        "notification_date": _extract_date_prefix(rec.get("notification") or rec.get("decision_deadline")),
        "cycles": cycles,
        "url": rec.get("link") or rec.get("url"),
        "location": rec.get("place"),
        "conference_dates": _format_conference_dates(rec.get("date"), year),
        "timezone": tz,
    }


def sync_se_deadlines_adapter(db, core_id_map, today_date, confs_bytes=None, rankings_bytes=None):
    """Adapter 3: fetch & sync SE-Deadlines + fold sibling <BASE>-<TRACK> entries."""
    _, today_str = _normalize_today(today_date)
    if confs_bytes is None:
        confs_bytes = http_get_bytes(SE_DEADLINES_URLS)
    if confs_bytes is None:
        return 0, False, set()

    confs_data = safe_load_yaml_bytes(confs_bytes)
    if not isinstance(confs_data, list):
        print("[sources_sync] se-deadlines payload invalid or empty")
        return 0, False, set()

    if rankings_bytes is None:
        rankings_bytes = http_get_bytes(SE_CORE_RANKINGS_URLS)
    rankings_data = safe_load_yaml_bytes(rankings_bytes) if rankings_bytes else None
    se_name_to_core_acr = _build_se_name_to_core_acr(rankings_data, core_id_map)

    acro_lookup = _build_acronym_lookup(db)
    main_grouped = {}     # core_key -> {year: parsed_dict}
    sibling_tracks = {}   # core_key -> {year: [track_dict, ...]}

    for rec in confs_data:
        if not isinstance(rec, dict):
            continue
        raw_name = str(rec.get("name") or rec.get("title") or "").strip()
        if not raw_name:
            continue
        raw_upper = raw_name.upper()
        ext_desc = " ".join(
            str(rec.get(f) or "") for f in ("description", "full_name", "title", "note")
        ).strip()

        # Check direct main match (via core_rankings or direct acronym)
        core_key = None
        matched_by_id = False
        if raw_upper in se_name_to_core_acr:
            cand_acr = se_name_to_core_acr[raw_upper].upper()
            if cand_acr in acro_lookup:
                core_key = acro_lookup[cand_acr]
                matched_by_id = True
        elif raw_upper in acro_lookup:
            cand_key = acro_lookup[raw_upper]
            if is_conference_match_valid(cand_key, db[cand_key].get("name", ""), ext_desc):
                core_key = cand_key

        if core_key:
            year, parsed = _parse_se_record(rec, today_str)
            if year is not None and parsed is not None:
                main_grouped.setdefault(core_key, {})[year] = parsed
            continue

        # Check sibling track <BASE>-<TRACK>
        if "-" in raw_name:
            base_part = raw_name.split("-", 1)[0].strip().upper()
            base_core_key = None
            if base_part in se_name_to_core_acr:
                cand_acr = se_name_to_core_acr[base_part].upper()
                base_core_key = acro_lookup.get(cand_acr)
            elif base_part in acro_lookup:
                cand_key = acro_lookup[base_part]
                if cand_key in main_grouped or is_conference_match_valid(
                    cand_key, db[cand_key].get("name", ""), ext_desc
                ):
                    base_core_key = cand_key

            if base_core_key:
                year, parsed = _parse_se_record(rec, today_str)
                if year is not None and parsed is not None:
                    track_entry = {
                        "track_name": raw_name,
                        "submission_date": parsed.get("submission_deadline"),
                        "url": _valid_http_url(parsed.get("url")),
                    }
                    sibling_tracks.setdefault(base_core_key, {}).setdefault(year, []).append(track_entry)

    updated_keys = set()

    # 1. Apply main conference entries
    for core_key, candidates_by_year in main_grouped.items():
        entry = db[core_key]
        try:
            target_year = int(entry.get("target_year") or entry.get("year") or DEFAULT_TARGET_YEAR)
        except (ValueError, TypeError):
            target_year = DEFAULT_TARGET_YEAR

        sel_year, cand = _pick_edition_from_candidates(
            candidates_by_year, target_year, entry.get("status") == "DONE", today_str
        )
        if cand and _apply_deadline_candidate(
            entry, cand, sel_year, "se-deadlines", "SE-Deadlines", today_str
        ):
            updated_keys.add(core_key)

    # 2. Fold sibling tracks for matching active year (even if base was already DONE)
    for core_key, tracks_by_year in sibling_tracks.items():
        entry = db[core_key]
        if entry.get("manual_override") is True:
            continue
        try:
            active_year = int(entry.get("year") or entry.get("target_year") or DEFAULT_TARGET_YEAR)
        except (ValueError, TypeError):
            active_year = DEFAULT_TARGET_YEAR
        tracks_for_year = tracks_by_year.get(active_year)
        if tracks_for_year and _merge_other_tracks(entry, tracks_for_year):
            _add_source_matched(entry, "se-deadlines")
            updated_keys.add(core_key)

    return len(updated_keys), True, updated_keys


# ==========================================
# ADAPTER 4: HUGGINGFACE AI-DEADLINES
# ==========================================
def _parse_hf_record(rec, today_str):
    """Parse a single HuggingFace ai-deadlines YAML entry."""
    try:
        year = int(rec.get("year"))
    except (ValueError, TypeError):
        return None, None

    deadlines = rec.get("deadlines")
    abs_dates = []
    sub_items = []
    reb_dates = []
    notif_dates = []

    if isinstance(deadlines, list):
        for dl in deadlines:
            if not isinstance(dl, dict):
                continue
            dtype = str(dl.get("type") or "").strip().lower()
            dstr = _extract_date_prefix(dl.get("date"))
            if not dstr:
                continue
            if dtype == "abstract":
                abs_dates.append(dstr)
            elif dtype in ("paper", "submission"):
                sub_items.append({
                    "date": dstr,
                    "label": str(dl.get("label") or dl.get("comment") or "").strip(),
                    "timezone": dl.get("timezone"),
                })
            elif dtype in ("rebuttal", "rebuttal_start"):
                reb_dates.append(dstr)
            elif dtype == "notification":
                notif_dates.append(dstr)

    # Fallback if legacy single deadline field used
    if not sub_items and rec.get("deadline"):
        dstr = _extract_date_prefix(rec.get("deadline"))
        if dstr:
            sub_items.append({"date": dstr, "label": "Main", "timezone": rec.get("timezone")})

    notif_d = max(notif_dates) if notif_dates else None

    cycles = []
    for idx, si in enumerate(sub_items):
        sub_d = si["date"]
        valid_abs = [a for a in abs_dates if a <= sub_d]
        abs_d = max(valid_abs) if valid_abs else None
        valid_reb = [r for r in reb_dates if r >= sub_d and (not notif_d or r <= notif_d)]
        reb_d = min(valid_reb) if valid_reb else None
        cycles.append({
            "name": si["label"] or f"Round {idx + 1}",
            "abstract_deadline": abs_d,
            "submission_deadline": sub_d,
            "rebuttal_deadline": reb_d,
            "notification_date": notif_d,
        })

    primary = _select_primary_cycle(cycles, today_str)
    sub_d = primary["submission_deadline"] if primary else None
    abs_d = primary["abstract_deadline"] if primary else (abs_dates[0] if abs_dates else None)
    reb_d = primary["rebuttal_deadline"] if primary else (reb_dates[0] if reb_dates else None)

    city = rec.get("city")
    country = rec.get("country")
    if _is_meaningful(city) and _is_meaningful(country):
        location = f"{str(city).strip()}, {str(country).strip()}"
    else:
        location = next(
            (str(v).strip() for v in (rec.get("venue"), rec.get("place"), city, country) if _is_meaningful(v)),
            None,
        )

    conf_dates = _format_conference_dates(rec.get("date"), year)
    if not conf_dates and rec.get("start") and rec.get("end"):
        s_str = rec["start"].strftime("%Y-%m-%d") if hasattr(rec["start"], "strftime") else str(rec["start"]).strip()
        e_str = rec["end"].strftime("%Y-%m-%d") if hasattr(rec["end"], "strftime") else str(rec["end"]).strip()
        conf_dates = f"{s_str} to {e_str}"

    tags = rec.get("tags")
    topics = ", ".join(str(t).strip() for t in tags if _is_meaningful(t)) if isinstance(tags, list) else None

    tz = rec.get("timezone")
    if not _is_meaningful(tz) and sub_items:
        tz = sub_items[0].get("timezone")

    return year, {
        "abstract_deadline": abs_d,
        "submission_deadline": sub_d,
        "rebuttal_deadline": reb_d,
        "notification_date": notif_d,
        "cycles": cycles,
        "url": rec.get("link") or rec.get("url"),
        "location": location,
        "conference_dates": conf_dates,
        "timezone": tz,
        "topics": topics,
    }


def sync_hf_ai_deadlines_adapter(db, today_date, tar_bytes=None):
    """Adapter 4: fetch HuggingFace ai-deadlines .tar.gz and cross-enrich."""
    _, today_str = _normalize_today(today_date)
    if tar_bytes is None:
        tar_bytes = http_get_bytes(HF_AI_DEADLINES_URLS)
    if tar_bytes is None:
        return 0, False, set()

    records = []
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                norm_name = "/" + member.name.lstrip("./")
                if "/src/data/conferences/" not in norm_name:
                    continue
                if not (member.name.endswith(".yml") or member.name.endswith(".yaml")):
                    continue
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                parsed_yaml = safe_load_yaml_bytes(extracted.read())
                if isinstance(parsed_yaml, list):
                    records.extend(item for item in parsed_yaml if isinstance(item, dict))
                elif isinstance(parsed_yaml, dict):
                    records.append(parsed_yaml)
    except Exception as e:
        print(f"[sources_sync] Failed streaming hf-ai-deadlines tarball: {e}")
        return 0, False, set()

    acro_lookup = _build_acronym_lookup(db)
    grouped = {}

    for rec in records:
        raw_title = rec.get("title") or rec.get("acronym") or rec.get("id")
        if not raw_title:
            continue
        raw_upper = str(raw_title).strip().upper()
        is_alias = raw_upper in HF_TO_CORE_ALIASES
        target_upper = HF_TO_CORE_ALIASES.get(raw_upper, raw_upper).upper()
        core_key = acro_lookup.get(target_upper)
        if not core_key:
            continue

        entry = db[core_key]
        ext_desc = " ".join(
            str(rec.get(f) or "") for f in ("full_name", "description", "note")
        ).strip()
        if not is_conference_match_valid(
            core_key, entry.get("name", ""), ext_desc, is_explicit_alias=is_alias
        ):
            continue

        year, parsed = _parse_hf_record(rec, today_str)
        if year is None or parsed is None:
            continue
        grouped.setdefault(core_key, {})[year] = parsed

    updated_keys = set()
    for core_key, candidates_by_year in grouped.items():
        entry = db[core_key]
        try:
            target_year = int(entry.get("target_year") or entry.get("year") or DEFAULT_TARGET_YEAR)
        except (ValueError, TypeError):
            target_year = DEFAULT_TARGET_YEAR

        sel_year, cand = _pick_edition_from_candidates(
            candidates_by_year, target_year, entry.get("status") == "DONE", today_str
        )
        if cand and _apply_deadline_candidate(
            entry, cand, sel_year, "hf-ai-deadlines", "HF-AI-Deadlines", today_str
        ):
            updated_keys.add(core_key)

    return len(updated_keys), True, updated_keys


# ==========================================
# ADAPTER 5: XR-HCI-DEADLINES
# ==========================================
def _extract_xr_history_by_year(history):
    """Normalize xr-hci-deadlines history list/dict into {int_year: dict}."""
    by_year = {}
    if isinstance(history, list):
        for item in history:
            if not isinstance(item, dict):
                continue
            try:
                yr = int(item.get("year"))
                by_year[yr] = item
            except (ValueError, TypeError):
                continue
    elif isinstance(history, dict):
        for k, val in history.items():
            try:
                yr = int(k)
                if isinstance(val, dict):
                    by_year[yr] = val
            except (ValueError, TypeError):
                continue
    return by_year


def sync_xr_hci_deadlines_adapter(db, today_date, raw_bytes=None):
    """
    Adapter 5: enrich URL/topics/short_description and biennial cadence from
    xr-hci-deadlines. NEVER imports forecast estimated dates.
    """
    _, today_str = _normalize_today(today_date)
    if raw_bytes is None:
        raw_bytes = http_get_bytes(XR_HCI_DEADLINES_URLS)
    if raw_bytes is None:
        return 0, False, set()

    try:
        data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except Exception as e:
        print(f"[sources_sync] xr-hci-deadlines JSON parse error: {e}")
        return 0, False, set()

    if isinstance(data, dict):
        raw_families = data.get("families")
    elif isinstance(data, list):
        raw_families = data
    else:
        raw_families = None

    if raw_families is None:
        print("[sources_sync] xr-hci-deadlines missing families")
        return 0, False, set()

    if isinstance(raw_families, dict):
        families = []
        for k, v in raw_families.items():
            if isinstance(v, dict):
                fam = dict(v)
                fam.setdefault("acronym", k)
                families.append(fam)
    elif isinstance(raw_families, list):
        families = [f for f in raw_families if isinstance(f, dict)]
    else:
        return 0, False, set()

    acro_lookup = _build_acronym_lookup(db)
    updated_keys = set()

    for fam in families:
        candidates = [fam.get("acronym"), fam.get("short"), fam.get("short_name"), fam.get("id"), fam.get("name")]
        core_key = None
        is_alias = False
        for cand in candidates:
            if not cand:
                continue
            cand_up = str(cand).strip().upper()
            if cand_up in XR_TO_CORE_ALIASES:
                mapped_up = XR_TO_CORE_ALIASES[cand_up].upper()
                if mapped_up in acro_lookup:
                    core_key = acro_lookup[mapped_up]
                    is_alias = True
                    break
            elif cand_up in acro_lookup:
                core_key = acro_lookup[cand_up]
                break

        if not core_key:
            continue

        entry = db[core_key]
        if entry.get("manual_override") is True:
            continue

        ext_desc = f"{fam.get('name', '')} {fam.get('why', '')}".strip()
        if not is_conference_match_valid(
            core_key, entry.get("name", ""), ext_desc, is_explicit_alias=is_alias
        ):
            continue

        try:
            target_year = int(entry.get("target_year") or entry.get("year") or DEFAULT_TARGET_YEAR)
        except (ValueError, TypeError):
            target_year = DEFAULT_TARGET_YEAR

        history_by_year = _extract_xr_history_by_year(fam.get("history"))
        changed = False

        # Biennial detection if PENDING or NOT_FOUND
        if (
            entry.get("status") in ("PENDING", "NOT_FOUND")
            and fam.get("cadence_years") == 2
            and target_year not in history_by_year
            and (target_year - 1) in history_by_year
        ):
            next_yr = target_year + 1
            entry["status"] = "BIENNIAL"
            entry["target_year"] = next_yr
            entry["year"] = next_yr
            entry["status_detail"] = f"Biennial edition (Next: {next_yr})"
            entry["last_checked"] = today_str
            changed = True

        # Enrich missing URL (prefer history[target_year].source, else fam["url"])
        if not _valid_http_url(entry.get("url")):
            hist_url = _valid_http_url((history_by_year.get(target_year) or {}).get("source"))
            fam_url = _valid_http_url(fam.get("url"))
            chosen_url = hist_url or fam_url
            if chosen_url:
                entry["url"] = chosen_url
                changed = True

        # Enrich missing topics
        if not _is_meaningful(entry.get("topics")):
            raw_topics = fam.get("topics") or fam.get("tags")
            if isinstance(raw_topics, list):
                t_str = ", ".join(str(t).strip() for t in raw_topics if _is_meaningful(t))
            elif _is_meaningful(raw_topics):
                t_str = str(raw_topics).strip()
            else:
                t_str = None
            if t_str:
                entry["topics"] = t_str
                changed = True

        # Enrich missing short_description from fam["why"]
        if not _is_meaningful(entry.get("short_description")) and _is_meaningful(fam.get("why")):
            entry["short_description"] = str(fam["why"]).strip()
            changed = True

        if changed:
            _add_source_matched(entry, "xr-hci-deadlines")
            updated_keys.add(core_key)

    return len(updated_keys), True, updated_keys


# ==========================================
# ADAPTER 6: CCF ACCEPTANCE RATES
# ==========================================
def sync_ccf_acc_adapter(db, raw_bytes=None, ccf_catalog=None):
    """Adapter 6: enrich acceptance_rate and acceptance_rate_pct from ccfddl allacc.yml."""
    import update_db

    if raw_bytes is None:
        raw_bytes = http_get_bytes(CCF_ACC_URLS)
    if raw_bytes is None:
        return 0, False, set()

    data = safe_load_yaml_bytes(raw_bytes)
    if not isinstance(data, list):
        print("[sources_sync] ccfddl-acc payload invalid or empty")
        return 0, False, set()

    acro_lookup = _build_acronym_lookup(db)
    # Build reverse alias map: CCF_TITLE_UPPER -> [core_key, ...]
    ccf_alias_to_cores = {}
    for core_alias, ccf_title in update_db.CORE_TO_CCF_ALIASES.items():
        alias_up = core_alias.upper()
        if alias_up in acro_lookup:
            ccf_alias_to_cores.setdefault(ccf_title.upper(), []).append(acro_lookup[alias_up])

    updated_keys = set()

    for item in data:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        title_upper = str(item["title"]).strip().upper()
        matched_targets = []
        if title_upper in acro_lookup:
            matched_targets.append((acro_lookup[title_upper], False))
        for core_key in ccf_alias_to_cores.get(title_upper, []):
            if all(k != core_key for k, _ in matched_targets):
                matched_targets.append((core_key, True))

        if not matched_targets:
            continue

        accept_rates = item.get("accept_rates")
        if not isinstance(accept_rates, list):
            continue

        best_rec = None
        best_year = -1
        best_rate = None
        for ar in accept_rates:
            if not isinstance(ar, dict):
                continue
            try:
                yr = int(ar.get("year"))
                rate = float(ar.get("rate"))
            except (ValueError, TypeError):
                continue
            if yr > best_year:
                best_year = yr
                best_rate = rate
                best_rec = ar

        if best_rec is None or best_rate is None:
            continue

        submitted = best_rec.get("submitted")
        accepted = best_rec.get("accepted")
        pct = round(best_rate * 100, 1)
        if submitted is not None and accepted is not None:
            acc_str = f"{best_rate * 100:.1f}% ({accepted}/{submitted}, {best_year})"
        else:
            acc_str = f"{best_rate * 100:.1f}% ({best_year})"

        ccf_item = (ccf_catalog or {}).get(title_upper) or {}
        ext_desc = str(item.get("description") or ccf_item.get("description") or "").strip()

        for core_key, is_alias in matched_targets:
            entry = db[core_key]
            if entry.get("manual_override") is True:
                continue
            already_ccfddl = "ccfddl" in (entry.get("sources_matched") or [])
            if not (
                is_alias
                or already_ccfddl
                or is_conference_match_valid(core_key, entry.get("name", ""), ext_desc)
            ):
                continue

            entry["acceptance_rate"] = acc_str
            entry["acceptance_rate_pct"] = pct
            _add_source_matched(entry, "ccfddl-acc")
            updated_keys.add(core_key)

    return len(updated_keys), True, updated_keys


# ==========================================
# ORCHESTRATOR
# ==========================================
def sync_all_open_sources(db, core_csv_path, today=None):
    """
    Execute all 6 fault-isolated adapters in priority order with cross-enrichment.
    Returns {"total_updated": int, "by_source": {...}, "source_health": {...}}.
    """
    today_date, _ = _normalize_today(today)
    core_id_map = load_core_id_map(core_csv_path)

    source_ids = [
        "ccfddl",
        "sec-deadlines",
        "se-deadlines",
        "hf-ai-deadlines",
        "xr-hci-deadlines",
        "ccfddl-acc",
    ]
    by_source = {sid: 0 for sid in source_ids}
    source_health = {sid: "failed" for sid in source_ids}
    updated_acronyms = set()

    if not isinstance(db, dict):
        return {
            "total_updated": 0,
            "by_source": by_source,
            "source_health": source_health,
        }

    shared_ccf_catalog = {}
    runners = [
        ("ccfddl", lambda: sync_ccfddl_adapter(db, today_date, catalog_out=shared_ccf_catalog)),
        ("sec-deadlines", lambda: sync_sec_deadlines_adapter(db, today_date)),
        ("se-deadlines", lambda: sync_se_deadlines_adapter(db, core_id_map, today_date)),
        ("hf-ai-deadlines", lambda: sync_hf_ai_deadlines_adapter(db, today_date)),
        ("xr-hci-deadlines", lambda: sync_xr_hci_deadlines_adapter(db, today_date)),
        ("ccfddl-acc", lambda: sync_ccf_acc_adapter(db, ccf_catalog=shared_ccf_catalog)),
    ]

    for sid, runner in runners:
        try:
            count, ok, keys = runner()
            by_source[sid] = int(count)
            source_health[sid] = "ok" if ok else "failed"
            updated_acronyms.update(keys)
        except Exception as e:
            print(f"[sources_sync] Adapter '{sid}' crashed (isolated): {e}")
            by_source[sid] = 0
            source_health[sid] = "failed"

    telemetry = {
        "total_updated": len(updated_acronyms),
        "by_source": by_source,
        "source_health": source_health,
    }
    print(f"[sources_sync] Multi-source sync complete: {telemetry}")
    return telemetry
