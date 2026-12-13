let allConferences = [];
let filteredConferences = [];
let themeGroups = {}; // code -> { code, name, subareas: [] }
let forCodeToNameMap = {}; // code -> name
let acronymToForMap = {}; // acronym.toLowerCase() -> [for1, for2, for3]
let acronymToCoreIdMap = {}; // acronym.toLowerCase() -> CORE ID

let currentSortColumn = null;
let currentSortDirection = 'asc'; // 'asc' or 'desc'
let userSortedManually = false;

let upcomingOnlyActive = false;
let watchlistOnlyActive = false;
let extendedOnlyActive = false;

const WATCHLIST_STORAGE_KEY = 'icoresearch_watchlist';
let watchlistSet = new Set();
let searchDebounceTimer = null;
let currentModalAcronym = null;

if (typeof document !== 'undefined') {
    document.addEventListener('DOMContentLoaded', () => {
        loadWatchlist();
        loadAllData();
    });
}

// ============================================================================
// Security & Pure Helpers
// ============================================================================

function escapeHtml(val) {
    if (val === null || val === undefined) return '';
    return String(val)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function safeHttpUrl(url) {
    if (!url || typeof url !== 'string') return null;
    const trimmed = url.trim();
    if (!trimmed || trimmed === 'N/A' || trimmed === 'None' || trimmed === 'nan' || trimmed === 'NaN') {
        return null;
    }
    try {
        const parsed = new URL(trimmed);
        if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
            return parsed.href;
        }
    } catch (_) {
        return null;
    }
    return null;
}

function cleanField(val) {
    if (val === null || val === undefined) return null;
    const s = String(val).trim();
    if (!s || s === 'N/A' || s === 'None' || s === 'nan' || s === 'NaN' || s === 'null') {
        return null;
    }
    return s;
}

function isValidIsoDate(val) {
    if (typeof val !== 'string') return false;
    const s = val.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return false;
    const [y, m, d] = s.split('-').map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d));
    return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}

function getTodayIsoDate() {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, '0');
    const d = String(now.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
}

function diffDaysIso(targetIso, baseIso) {
    if (!isValidIsoDate(targetIso) || !isValidIsoDate(baseIso)) return null;
    const [ty, tm, td] = targetIso.split('-').map(Number);
    const [by, bm, bd] = baseIso.split('-').map(Number);
    const targetUtc = Date.UTC(ty, tm - 1, td);
    const baseUtc = Date.UTC(by, bm - 1, bd);
    return Math.round((targetUtc - baseUtc) / 86400000);
}

function formatCountdownInfo(dateStr, todayIso) {
    if (!isValidIsoDate(dateStr)) return null;
    const base = todayIso || getTodayIsoDate();
    const diff = diffDaysIso(dateStr, base);
    if (diff === null) return null;
    if (diff === 0) {
        return { label: 'Today', className: 'countdown-today', diffDays: 0 };
    }
    if (diff > 0) {
        return {
            label: `In ${diff}d`,
            className: diff <= 14 ? 'countdown-soon' : 'countdown-upcoming',
            diffDays: diff
        };
    }
    return { label: 'Passed', className: 'countdown-passed', diffDays: diff };
}

function normalizeRankBucket(rank) {
    if (!rank || typeof rank !== 'string') return 'Other';
    const r = rank.trim();
    const upper = r.toUpperCase();
    if (upper === 'A*') return 'A*';
    if (upper === 'A') return 'A';
    if (upper === 'B') return 'B';
    if (upper === 'C') return 'C';
    const lower = r.toLowerCase();
    if (lower.startsWith('national') || lower.startsWith('regional') || lower.startsWith('australasian')) {
        return 'National/Regional';
    }
    return 'Other';
}

function mapCsvStatusToCanonical(rawStatus) {
    const s = (cleanField(rawStatus) || '').trim();
    const upper = s.toUpperCase();
    if (['DONE', 'PENDING', 'INCOMPLETE', 'NOT_FOUND', 'BIENNIAL', 'TRIENNIAL', 'DISCONTINUED'].includes(upper)) {
        return upper;
    }
    const lower = s.toLowerCase();
    if (lower.includes('success')) return 'DONE';
    if (lower.includes('triennial')) return 'TRIENNIAL';
    if (lower.includes('biennial')) return 'BIENNIAL';
    if (lower.includes('discontinued') || lower.includes('inactive') || lower.includes('archived')) return 'DISCONTINUED';
    if (lower.includes('incomplete')) return 'INCOMPLETE';
    if (lower.includes('waiting') || lower.includes('pending')) return 'PENDING';
    return 'NOT_FOUND';
}

function getStatusBucket(status) {
    const s = String(status || '').trim().toUpperCase();
    if (s === 'DONE') return 'done';
    if (s === 'PENDING' || s === 'INCOMPLETE') return 'pending';
    if (s === 'BIENNIAL' || s === 'TRIENNIAL') return 'periodic';
    if (s === 'DISCONTINUED') return 'discontinued';
    if (s === 'NOT_FOUND') return 'notfound';
    const lower = s.toLowerCase();
    if (lower.includes('success') || lower.includes('done')) return 'done';
    if (lower.includes('biennial') || lower.includes('triennial')) return 'periodic';
    if (lower.includes('discontinued')) return 'discontinued';
    if (lower.includes('pending') || lower.includes('incomplete') || lower.includes('waiting')) return 'pending';
    return 'notfound';
}

function parseBool(val) {
    if (typeof val === 'boolean') return val;
    if (typeof val === 'number') return val !== 0;
    if (typeof val === 'string') {
        const lower = val.trim().toLowerCase();
        return lower === 'true' || lower === '1' || lower === 'yes';
    }
    return false;
}

function normalizeCycle(cycle) {
    if (!cycle || typeof cycle !== 'object') return null;
    const abs = cleanField(cycle.abstract_deadline);
    const sub = cleanField(cycle.submission_deadline);
    const notif = cleanField(cycle.notification_date);
    return {
        name: cleanField(cycle.name) || 'Cycle',
        abstract_deadline: isValidIsoDate(abs) ? abs : abs,
        submission_deadline: isValidIsoDate(sub) ? sub : sub,
        notification_date: isValidIsoDate(notif) ? notif : notif
    };
}

const SOURCE_LABELS = {
    'ccfddl': 'CCF-Deadlines',
    'sec-deadlines': 'SEC-Deadlines',
    'se-deadlines': 'SE-Deadlines',
    'hf-ai-deadlines': 'HF AI-Deadlines',
    'xr-hci-deadlines': 'XR-HCI',
    'ccfddl-acc': 'CCF Accept Rates',
    'official_site': 'Official Site',
    'aggregator': 'Aggregator'
};

function formatSourceLabel(sourceId) {
    const cleaned = cleanField(sourceId);
    if (!cleaned) return '';
    return SOURCE_LABELS[cleaned] || cleaned;
}

function parseAcceptanceRatePct(rawPct, acceptanceRateStr) {
    if (rawPct !== null && rawPct !== undefined && rawPct !== '') {
        if (typeof rawPct === 'number' && Number.isFinite(rawPct)) {
            return rawPct;
        }
        const num = Number(String(rawPct).replace(/%/g, '').trim());
        if (Number.isFinite(num)) {
            return num;
        }
    }
    const str = cleanField(acceptanceRateStr);
    if (str) {
        const match = str.match(/(\d+(?:\.\d+)?)\s*%/);
        if (match) {
            const num = Number(match[1]);
            if (Number.isFinite(num)) {
                return num;
            }
        }
    }
    return null;
}

function pythonLiteralToJson(str) {
    let out = '';
    let i = 0;
    const n = str.length;
    while (i < n) {
        const ch = str[i];
        if (ch === "'" || ch === '"') {
            const quote = ch;
            out += '"';
            i += 1;
            while (i < n) {
                const c = str[i];
                if (c === '\\' && i + 1 < n) {
                    const next = str[i + 1];
                    if (quote === "'" && next === "'") {
                        out += "'";
                    } else if (quote === "'" && next === '"') {
                        out += '\\"';
                    } else {
                        out += '\\' + next;
                    }
                    i += 2;
                    continue;
                }
                if (quote === "'" && c === '"') {
                    out += '\\"';
                    i += 1;
                    continue;
                }
                if (c === quote) {
                    out += '"';
                    i += 1;
                    break;
                }
                if (c === '\n') {
                    out += '\\n';
                } else if (c === '\r') {
                    out += '\\r';
                } else if (c === '\t') {
                    out += '\\t';
                } else {
                    out += c;
                }
                i += 1;
            }
            continue;
        }
        if ((ch === 'N' || ch === 'T' || ch === 'F') && (i === 0 || !/[A-Za-z0-9_]/.test(str[i - 1]))) {
            if (str.startsWith('None', i) && (i + 4 === n || !/[A-Za-z0-9_]/.test(str[i + 4]))) {
                out += 'null';
                i += 4;
                continue;
            }
            if (str.startsWith('True', i) && (i + 4 === n || !/[A-Za-z0-9_]/.test(str[i + 4]))) {
                out += 'true';
                i += 4;
                continue;
            }
            if (str.startsWith('False', i) && (i + 5 === n || !/[A-Za-z0-9_]/.test(str[i + 5]))) {
                out += 'false';
                i += 5;
                continue;
            }
        }
        out += ch;
        i += 1;
    }
    return out;
}

function parseJsonOrPythonList(str) {
    try {
        return JSON.parse(str);
    } catch (_) {
        // Fall through to Python literal conversion
    }
    try {
        return JSON.parse(pythonLiteralToJson(str));
    } catch (_) {
        return null;
    }
}

function normalizeSingleTrack(item) {
    if (item === null || item === undefined) return null;
    if (typeof item === 'string') {
        const name = cleanField(item);
        if (!name) return null;
        return { track_name: name, submission_date: null, url: null };
    }
    if (typeof item === 'object') {
        const trackName = cleanField(
            item.track_name !== undefined ? item.track_name : (item.name !== undefined ? item.name : item.track)
        );
        const subDate = cleanField(
            item.submission_date !== undefined ? item.submission_date : item.submission_deadline
        );
        const url = cleanField(item.url !== undefined ? item.url : item.link);
        if (!trackName && !subDate && !url) return null;
        return {
            track_name: trackName || 'Track',
            submission_date: subDate,
            url
        };
    }
    return null;
}

function normalizeOtherTracks(rawTracks) {
    if (rawTracks === null || rawTracks === undefined) return [];
    if (Array.isArray(rawTracks)) {
        return rawTracks.map(normalizeSingleTrack).filter(Boolean);
    }
    const str = cleanField(rawTracks);
    if (!str || str === '[]') return [];
    if (str.startsWith('[')) {
        const parsed = parseJsonOrPythonList(str);
        if (Array.isArray(parsed)) {
            return parsed.map(normalizeSingleTrack).filter(Boolean);
        }
    }
    return [{ track_name: str, submission_date: null, url: null }];
}

function normalizeSourcesMatched(rawSources) {
    if (Array.isArray(rawSources)) {
        return rawSources.map(cleanField).filter(Boolean);
    }
    const str = cleanField(rawSources);
    if (!str || str === '[]') return [];
    if (str.startsWith('[')) {
        const parsed = parseJsonOrPythonList(str);
        if (Array.isArray(parsed)) {
            return parsed.map(cleanField).filter(Boolean);
        }
    }
    return str.split(',').map(cleanField).filter(Boolean);
}

function normalizeConferenceEntry(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const acronym = cleanField(raw.acronym !== undefined ? raw.acronym : raw.Acronym);
    if (!acronym || acronym === 'Acronym') return null;

    const rawYear = raw.year !== undefined ? raw.year : (raw.target_year !== undefined ? raw.target_year : raw.Year);
    const yearStr = cleanField(rawYear) || '';
    const targetYearNum = raw.target_year !== undefined && raw.target_year !== null ? Number(raw.target_year) : (yearStr ? Number(yearStr) : null);

    const name = cleanField(raw.name !== undefined ? raw.name : raw.Name) || 'N/A';
    const rank = cleanField(raw.rank !== undefined ? raw.rank : raw.Rank) || 'Unranked';
    const url = cleanField(raw.url !== undefined ? raw.url : raw.URL) || 'N/A';

    const absRaw = cleanField(raw.abstract_deadline !== undefined ? raw.abstract_deadline : raw['Abstract Deadline']);
    const subRaw = cleanField(raw.submission_deadline !== undefined ? raw.submission_deadline : raw['Submission Deadline']);
    const rebuttalRaw = cleanField(raw.rebuttal_deadline !== undefined ? raw.rebuttal_deadline : raw['Rebuttal Deadline']);
    const notifRaw = cleanField(raw.notification_date !== undefined ? raw.notification_date : raw['Notification Date']);

    const rawStatus = raw.status !== undefined ? raw.status : raw.Status;
    const status = mapCsvStatusToCanonical(rawStatus);
    const statusDetail = cleanField(raw.status_detail) || (raw.status === undefined && cleanField(raw.Status) ? cleanField(raw.Status) : '');

    const rawCycles = Array.isArray(raw.cycles) ? raw.cycles.map(normalizeCycle).filter(Boolean) : [];
    const hasMultiCycles = parseBool(raw.has_multiple_cycles) || rawCycles.length > 1;

    const confScoreRaw = raw.confidence_score !== undefined ? raw.confidence_score : raw['Confidence Score'];
    const confScore = confScoreRaw !== null && confScoreRaw !== undefined && confScoreRaw !== '' && !Number.isNaN(Number(confScoreRaw))
        ? Number(confScoreRaw)
        : null;

    const lastCheckedRaw = cleanField(raw.last_checked !== undefined ? raw.last_checked : raw['Last Checked']);
    const acceptanceRateRaw = cleanField(raw.acceptance_rate !== undefined ? raw.acceptance_rate : raw['Acceptance Rate']);
    const acceptanceRatePct = parseAcceptanceRatePct(raw.acceptance_rate_pct, acceptanceRateRaw);
    const sourcesMatched = normalizeSourcesMatched(raw.sources_matched !== undefined ? raw.sources_matched : raw['Sources Matched']);
    const otherTracks = normalizeOtherTracks(raw.other_tracks !== undefined ? raw.other_tracks : raw['Other Tracks']);

    return {
        acronym,
        year: yearStr,
        target_year: Number.isFinite(targetYearNum) ? targetYearNum : null,
        name,
        rank,
        rank_bucket: normalizeRankBucket(rank),
        url,
        abstract_deadline: absRaw,
        submission_deadline: subRaw,
        rebuttal_deadline: rebuttalRaw,
        notification_date: notifRaw,
        timezone: cleanField(raw.timezone !== undefined ? raw.timezone : raw.Timezone),
        topics: cleanField(raw.topics !== undefined ? raw.topics : raw.Topics) || '',
        short_description: cleanField(raw.short_description !== undefined ? raw.short_description : raw['Short Description']) || '',
        other_tracks: otherTracks,
        acceptance_rate: acceptanceRateRaw,
        acceptance_rate_pct: acceptanceRatePct,
        sources_matched: sourcesMatched,
        confidence_score: confScore,
        status,
        status_detail: statusDetail || '',
        last_checked: lastCheckedRaw,
        manual_override: parseBool(raw.manual_override),
        hibernate_until: cleanField(raw.hibernate_until),
        extended_deadline: parseBool(raw.extended_deadline !== undefined ? raw.extended_deadline : raw.Extended),
        needs_manual_review: parseBool(raw.needs_manual_review),
        location: cleanField(raw.location !== undefined ? raw.location : raw.Location),
        conference_dates: cleanField(raw.conference_dates !== undefined ? raw.conference_dates : raw['Conference Dates']),
        cfp_url: cleanField(raw.cfp_url !== undefined ? raw.cfp_url : raw['CFP URL']),
        review_mode: cleanField(raw.review_mode !== undefined ? raw.review_mode : raw['Submission Mode']),
        page_limit: cleanField(raw.page_limit),
        portal: cleanField(raw.portal),
        has_multiple_cycles: hasMultiCycles,
        cycles: rawCycles,
        dblp_id: cleanField(raw.dblp_id),
        data_source: cleanField(raw.data_source)
    };
}

function getDblpUrl(conf) {
    if (conf && conf.dblp_id) {
        return `https://dblp.org/db/conf/${encodeURIComponent(conf.dblp_id)}/index.html`;
    }
    return `https://dblp.org/search?q=${encodeURIComponent((conf && conf.acronym) || '')}`;
}

function getCorePortalUrl(conf, coreMap = acronymToCoreIdMap) {
    if (!conf || !conf.acronym || !coreMap) return null;
    const coreId = coreMap[conf.acronym.toLowerCase()];
    if (!coreId) return null;
    return `https://portal.core.edu.au/conf-ranks/${encodeURIComponent(coreId)}/`;
}

function getGithubIssueUrl(conf) {
    const safeUrl = conf.url && conf.url !== 'N/A' ? conf.url : '';
    return `https://github.com/JohanPy/ICORESearch/issues/new?template=conference_update.yml&title=${encodeURIComponent('[Update] ' + conf.acronym + ' ' + conf.year)}&acronym=${encodeURIComponent(conf.acronym)}&year=${encodeURIComponent(conf.year)}&url=${encodeURIComponent(safeUrl)}&submission_deadline=${encodeURIComponent(conf.submission_deadline || '')}&notification_date=${encodeURIComponent(conf.notification_date || '')}`;
}

// ============================================================================
// Data Loading
// ============================================================================

function parseCSV(url, hasHeader = true) {
    return new Promise((resolve, reject) => {
        Papa.parse(url, {
            download: true,
            header: hasHeader,
            skipEmptyLines: true,
            complete: (results) => resolve(results.data),
            error: (err) => reject(err)
        });
    });
}

async function fetchConferencesData() {
    try {
        const res = await fetch('conferences_db.json');
        if (res.ok) {
            const jsonObj = await res.json();
            if (jsonObj && typeof jsonObj === 'object' && !Array.isArray(jsonObj)) {
                return Object.values(jsonObj).map(normalizeConferenceEntry).filter(Boolean);
            }
            if (Array.isArray(jsonObj)) {
                return jsonObj.map(normalizeConferenceEntry).filter(Boolean);
            }
        }
    } catch (err) {
        console.warn('conferences_db.json fetch failed, falling back to conferences_filtrees.csv:', err);
    }

    const csvRows = await parseCSV('conferences_filtrees.csv', true);
    return csvRows.map(normalizeConferenceEntry).filter(Boolean);
}

async function loadAllData() {
    try {
        const [confData, forData, coreData] = await Promise.all([
            fetchConferencesData(),
            parseCSV('FoRcode_details.csv', true),
            parseCSV('CORE_all26.csv', false)
        ]);

        allConferences = confData;

        // Build Acronym -> FoR Codes map and Acronym -> CORE ID map
        coreData.forEach(row => {
            if (!Array.isArray(row) || row[0] === 'ID') return;
            const coreId = cleanField(row[0]);
            const acronym = cleanField(row[2]);
            if (acronym) {
                const key = acronym.toLowerCase();
                if (coreId) {
                    acronymToCoreIdMap[key] = coreId;
                }
                const codes = [row[6], row[7], row[8]]
                    .map(cleanField)
                    .filter(Boolean);
                acronymToForMap[key] = codes;
            }
        });

        // Build Theme Hierarchy & FoR code lookup map
        forData.forEach(row => {
            const code = String(row.code || '').trim();
            const name = String(row.name || '').trim();
            const parent = String(row.parent_code || '').trim();
            const level = String(row.level || '').trim();
            if (!code) return;

            forCodeToNameMap[code] = name;

            if (level === 'Group') {
                if (!themeGroups[code]) {
                    themeGroups[code] = { code, name, subareas: [] };
                } else {
                    themeGroups[code].name = name;
                }
            } else if (level === 'Subarea') {
                const subarea = { code, name, parent };
                if (!themeGroups[parent]) {
                    themeGroups[parent] = { code: parent, name: 'Other Group', subareas: [] };
                }
                themeGroups[parent].subareas.push(subarea);
            }
        });

        renderThemeTree();
        populateYearFilters();
        setupEventListeners();
        hydrateStateFromUrl();
        updateFreshnessStat();
        updateWatchlistButton();
        applyFilters();
    } catch (err) {
        console.error('Error loading files:', err);
        const tbody = document.getElementById('table-body');
        if (tbody) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="10" style="text-align:center; color: #f87171; padding: 2rem;">
                        Failed to load required data files.<br>
                        Make sure <strong>conferences_db.json</strong> (or <strong>conferences_filtrees.csv</strong>), <strong>FoRcode_details.csv</strong>, and <strong>CORE_all26.csv</strong> are in the project folder.
                    </td>
                </tr>`;
        }
    }
}

// ============================================================================
// Watchlist Persistence
// ============================================================================

function loadWatchlist() {
    try {
        const raw = localStorage.getItem(WATCHLIST_STORAGE_KEY);
        if (raw) {
            const arr = JSON.parse(raw);
            if (Array.isArray(arr)) {
                watchlistSet = new Set(arr.filter(x => typeof x === 'string' && x.trim() !== ''));
            }
        }
    } catch (_) {
        watchlistSet = new Set();
    }
}

function saveWatchlist() {
    try {
        localStorage.setItem(WATCHLIST_STORAGE_KEY, JSON.stringify([...watchlistSet]));
    } catch (_) {
        // Ignore storage quota / privacy mode errors
    }
}

function toggleWatchlist(acronym) {
    if (!acronym) return;
    if (watchlistSet.has(acronym)) {
        watchlistSet.delete(acronym);
    } else {
        watchlistSet.add(acronym);
    }
    saveWatchlist();
    updateWatchlistButton();

    // Update row buttons in place without losing scroll if watchlist filter is inactive
    document.querySelectorAll(`.star-btn[data-acronym]`).forEach(btn => {
        if (btn.dataset.acronym === acronym) {
            const starred = watchlistSet.has(acronym);
            btn.classList.toggle('starred', starred);
            btn.textContent = starred ? '★' : '☆';
            btn.title = starred ? 'Remove from watchlist' : 'Add to watchlist';
        }
    });

    if (currentModalAcronym === acronym) {
        updateModalWatchlistButton(acronym);
    }

    if (watchlistOnlyActive) {
        applyFilters();
    }
}

function updateWatchlistButton() {
    const btn = document.getElementById('toggle-watchlist');
    if (btn) {
        btn.textContent = `★ Watchlist (${watchlistSet.size})`;
    }
}

function updateModalWatchlistButton(acronym) {
    const btn = document.getElementById('modal-watchlist-btn');
    if (!btn) return;
    const starred = watchlistSet.has(acronym);
    btn.classList.toggle('starred', starred);
    btn.textContent = starred ? '★' : '☆';
    btn.title = starred ? 'Remove from watchlist' : 'Add to watchlist';
}

// ============================================================================
// Theme Tree & Dynamic Year Filter
// ============================================================================

function renderThemeTree() {
    const treeContainer = document.getElementById('theme-tree');
    treeContainer.innerHTML = '';

    const sortedGroups = Object.values(themeGroups).sort((a, b) => a.name.localeCompare(b.name));

    sortedGroups.forEach(group => {
        if (group.subareas.length === 0) return;

        const groupNode = document.createElement('div');
        groupNode.className = 'tree-node group-node';

        const headerDiv = document.createElement('div');
        headerDiv.className = 'node-header';

        const toggleSpan = document.createElement('span');
        toggleSpan.className = 'toggle-icon';
        toggleSpan.textContent = '▶';

        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.className = 'group-checkbox';
        checkbox.dataset.code = group.code;
        checkbox.id = `theme-group-${group.code}`;
        checkbox.setAttribute('aria-label', `${group.code} - ${group.name}`);

        const label = document.createElement('span');
        label.className = 'node-label';
        label.textContent = `${group.code} - ${group.name}`;

        headerDiv.appendChild(toggleSpan);
        headerDiv.appendChild(checkbox);
        headerDiv.appendChild(label);

        const childrenDiv = document.createElement('div');
        childrenDiv.className = 'node-children hidden';

        const sortedSubareas = [...group.subareas].sort((a, b) => a.name.localeCompare(b.name));

        sortedSubareas.forEach(sub => {
            const subNode = document.createElement('div');
            subNode.className = 'subarea-node';

            const subCheckbox = document.createElement('input');
            subCheckbox.type = 'checkbox';
            subCheckbox.className = 'subarea-checkbox';
            subCheckbox.dataset.code = sub.code;
            subCheckbox.dataset.parent = group.code;
            subCheckbox.id = `theme-subarea-${sub.code}`;
            subCheckbox.setAttribute('aria-label', `${sub.code} - ${sub.name}`);

            const subLabel = document.createElement('span');
            subLabel.className = 'node-label';
            subLabel.textContent = `${sub.code} - ${sub.name}`;

            subNode.appendChild(subCheckbox);
            subNode.appendChild(subLabel);
            childrenDiv.appendChild(subNode);

            subCheckbox.addEventListener('change', () => {
                updateGroupCheckboxState(group.code);
                applyFilters();
            });

            subLabel.addEventListener('click', (e) => {
                e.stopPropagation();
                subCheckbox.checked = !subCheckbox.checked;
                updateGroupCheckboxState(group.code);
                applyFilters();
            });
        });

        groupNode.appendChild(headerDiv);
        groupNode.appendChild(childrenDiv);
        treeContainer.appendChild(groupNode);

        checkbox.addEventListener('change', () => {
            const checked = checkbox.checked;
            childrenDiv.querySelectorAll('.subarea-checkbox').forEach(subCheck => {
                subCheck.checked = checked;
            });
            applyFilters();
        });

        headerDiv.addEventListener('click', (e) => {
            if (e.target === checkbox) return;
            const isHidden = childrenDiv.classList.contains('hidden');
            if (isHidden) {
                childrenDiv.classList.remove('hidden');
                toggleSpan.textContent = '▼';
            } else {
                childrenDiv.classList.add('hidden');
                toggleSpan.textContent = '▶';
            }
        });
    });
}

function updateGroupCheckboxState(groupCode) {
    const groupNode = document.querySelector(`.group-checkbox[data-code="${groupCode}"]`);
    if (!groupNode) return;

    const children = document.querySelectorAll(`.subarea-checkbox[data-parent="${groupCode}"]`);
    let checkedCount = 0;

    children.forEach(c => {
        if (c.checked) checkedCount++;
    });

    if (checkedCount === 0) {
        groupNode.checked = false;
        groupNode.indeterminate = false;
    } else if (checkedCount === children.length) {
        groupNode.checked = true;
        groupNode.indeterminate = false;
    } else {
        groupNode.checked = false;
        groupNode.indeterminate = true;
    }
}

function populateYearFilters() {
    const yearOptions = document.getElementById('year-options');
    yearOptions.innerHTML = '';

    const years = [...new Set(allConferences.map(c => c.year).filter(Boolean))].sort();

    if (years.length === 0) {
        yearOptions.innerHTML = '<div style="padding: 10px; color: var(--text-muted);">No years found</div>';
        return;
    }

    years.forEach(year => {
        const label = document.createElement('label');
        label.className = 'checkbox-container';

        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = year;
        input.className = 'year-checkbox';
        input.checked = true;
        input.setAttribute('aria-label', `Year ${year}`);

        const span = document.createElement('span');
        span.textContent = year;

        label.appendChild(input);
        label.appendChild(span);
        yearOptions.appendChild(label);

        input.addEventListener('change', () => {
            updateYearSelectLabel();
            applyFilters();
        });
    });

    updateYearSelectLabel();
}

// ============================================================================
// Event Listeners & Shortcuts
// ============================================================================

function setupEventListeners() {
    const dropdowns = [
        { btn: 'theme-select-btn', menu: 'theme-dropdown-menu' },
        { btn: 'rank-select-btn', menu: 'rank-dropdown-menu' },
        { btn: 'year-select-btn', menu: 'year-dropdown-menu' },
        { btn: 'status-select-btn', menu: 'status-dropdown-menu' }
    ];

    dropdowns.forEach(d => {
        const btn = document.getElementById(d.btn);
        if (btn) {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                dropdowns.forEach(other => {
                    if (other.btn !== d.btn) {
                        document.getElementById(other.menu).classList.add('hidden');
                        document.getElementById(other.btn).classList.remove('active');
                    }
                });

                const menu = document.getElementById(d.menu);
                menu.classList.toggle('hidden');
                btn.classList.toggle('active');
            });
        }
    });

    document.addEventListener('click', (e) => {
        dropdowns.forEach(d => {
            const menu = document.getElementById(d.menu);
            const btn = document.getElementById(d.btn);
            if (menu && btn && !menu.contains(e.target) && !btn.contains(e.target)) {
                menu.classList.add('hidden');
                btn.classList.remove('active');
            }
        });
    });

    // Global Search
    const searchInput = document.getElementById('global-search');
    const clearSearchBtn = document.getElementById('clear-search-btn');

    searchInput.addEventListener('input', () => {
        clearSearchBtn.classList.toggle('hidden', searchInput.value.length === 0);
        clearTimeout(searchDebounceTimer);
        searchDebounceTimer = setTimeout(() => {
            applyFilters();
        }, 120);
    });

    clearSearchBtn.addEventListener('click', () => {
        clearTimeout(searchDebounceTimer);
        searchInput.value = '';
        clearSearchBtn.classList.add('hidden');
        searchInput.focus();
        applyFilters();
    });

    // Keyboard shortcuts: '/' focuses global search, 'Escape' closes modal/dropdowns
    document.addEventListener('keydown', (e) => {
        const modal = document.getElementById('detail-modal');
        if (e.key === 'Escape') {
            if (modal && !modal.classList.contains('hidden')) {
                closeDetailModal();
                return;
            }
            dropdowns.forEach(d => {
                document.getElementById(d.menu).classList.add('hidden');
                document.getElementById(d.btn).classList.remove('active');
            });
            return;
        }

        if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey) {
            const active = document.activeElement;
            const isTyping = active && (
                active.tagName === 'INPUT' ||
                active.tagName === 'TEXTAREA' ||
                active.tagName === 'SELECT' ||
                active.isContentEditable
            );
            if (!isTyping && (!modal || modal.classList.contains('hidden'))) {
                e.preventDefault();
                searchInput.focus();
                searchInput.select();
            }
        }
    });

    // Theme Search input
    document.getElementById('theme-search').addEventListener('input', (e) => {
        const query = e.target.value.toLowerCase();
        const groupNodes = document.querySelectorAll('.group-node');

        groupNodes.forEach(groupNode => {
            const groupHeader = groupNode.querySelector('.node-header');
            const groupLabel = groupHeader.querySelector('.node-label').textContent.toLowerCase();
            const childrenDiv = groupNode.querySelector('.node-children');
            const subareaNodes = groupNode.querySelectorAll('.subarea-node');
            const toggleSpan = groupHeader.querySelector('.toggle-icon');

            let anyChildVisible = false;

            subareaNodes.forEach(subNode => {
                const subLabel = subNode.querySelector('.node-label').textContent.toLowerCase();
                if (subLabel.includes(query)) {
                    subNode.classList.remove('hidden');
                    anyChildVisible = true;
                } else {
                    subNode.classList.add('hidden');
                }
            });

            if (groupLabel.includes(query) || anyChildVisible) {
                groupNode.classList.remove('hidden');
                if (query !== '') {
                    childrenDiv.classList.remove('hidden');
                    toggleSpan.textContent = '▼';
                }
            } else {
                groupNode.classList.add('hidden');
            }
        });
    });

    // Rank checkboxes
    document.querySelectorAll('.rank-checkbox').forEach(chk => {
        chk.addEventListener('change', () => {
            updateRankSelectLabel();
            applyFilters();
        });
    });

    // Status checkboxes
    document.querySelectorAll('.status-checkbox').forEach(chk => {
        chk.addEventListener('change', () => {
            updateStatusSelectLabel();
            applyFilters();
        });
    });

    // Date filters
    document.getElementById('date-depot-filter').addEventListener('change', applyFilters);
    document.getElementById('date-reponse-filter').addEventListener('change', applyFilters);

    // Quick toggle pills
    document.getElementById('toggle-upcoming').addEventListener('click', (e) => {
        upcomingOnlyActive = !upcomingOnlyActive;
        e.currentTarget.classList.toggle('active', upcomingOnlyActive);
        e.currentTarget.setAttribute('aria-pressed', String(upcomingOnlyActive));
        applyFilters();
    });

    document.getElementById('toggle-watchlist').addEventListener('click', (e) => {
        watchlistOnlyActive = !watchlistOnlyActive;
        e.currentTarget.classList.toggle('active', watchlistOnlyActive);
        e.currentTarget.setAttribute('aria-pressed', String(watchlistOnlyActive));
        applyFilters();
    });

    document.getElementById('toggle-extended').addEventListener('click', (e) => {
        extendedOnlyActive = !extendedOnlyActive;
        e.currentTarget.classList.toggle('active', extendedOnlyActive);
        e.currentTarget.setAttribute('aria-pressed', String(extendedOnlyActive));
        applyFilters();
    });

    // Table sorting headers
    document.querySelectorAll('th[data-sort]').forEach(th => {
        th.addEventListener('click', () => {
            const column = th.dataset.sort;
            userSortedManually = true;

            if (currentSortColumn === column) {
                currentSortDirection = currentSortDirection === 'asc' ? 'desc' : 'asc';
            } else {
                currentSortColumn = column;
                currentSortDirection = 'asc';
            }

            updateSortHeadersUI();
            applyFilters();
        });
    });

    // Reset button
    document.getElementById('reset-btn').addEventListener('click', () => {
        clearTimeout(searchDebounceTimer);
        searchInput.value = '';
        clearSearchBtn.classList.add('hidden');
        document.getElementById('date-depot-filter').value = '';
        document.getElementById('date-reponse-filter').value = '';
        document.getElementById('theme-search').value = '';

        document.querySelectorAll('.rank-checkbox').forEach(chk => { chk.checked = true; });
        updateRankSelectLabel();

        document.querySelectorAll('.status-checkbox').forEach(chk => { chk.checked = true; });
        updateStatusSelectLabel();

        document.querySelectorAll('.year-checkbox').forEach(chk => { chk.checked = true; });
        updateYearSelectLabel();

        document.querySelectorAll('.group-checkbox, .subarea-checkbox').forEach(chk => {
            chk.checked = false;
            chk.indeterminate = false;
        });
        updateThemeSelectLabel();

        document.querySelectorAll('.group-node').forEach(groupNode => {
            groupNode.classList.remove('hidden');
            groupNode.querySelector('.node-children').classList.add('hidden');
            groupNode.querySelector('.toggle-icon').textContent = '▶';
            groupNode.querySelectorAll('.subarea-node').forEach(s => s.classList.remove('hidden'));
        });

        upcomingOnlyActive = false;
        watchlistOnlyActive = false;
        extendedOnlyActive = false;
        setTogglePillState('toggle-upcoming', false);
        setTogglePillState('toggle-watchlist', false);
        setTogglePillState('toggle-extended', false);

        currentSortColumn = null;
        currentSortDirection = 'asc';
        userSortedManually = false;
        updateSortHeadersUI();

        applyFilters();
    });

    // Share Filters button
    const shareBtn = document.getElementById('share-btn');
    shareBtn.addEventListener('click', async () => {
        syncStateToUrl();
        const url = window.location.href;
        let copied = false;
        try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(url);
                copied = true;
            }
        } catch (_) {
            copied = false;
        }
        if (!copied) {
            const tmp = document.createElement('textarea');
            tmp.value = url;
            tmp.style.position = 'fixed';
            tmp.style.opacity = '0';
            document.body.appendChild(tmp);
            tmp.select();
            try {
                copied = document.execCommand('copy');
            } catch (_) {
                copied = false;
            }
            document.body.removeChild(tmp);
        }

        const originalHtml = shareBtn.innerHTML;
        shareBtn.textContent = copied ? 'Copied!' : 'URL Updated!';
        setTimeout(() => {
            shareBtn.innerHTML = originalHtml;
        }, 1800);
    });

    // Export CSV & Bulk .ics buttons
    document.getElementById('export-btn').addEventListener('click', exportCSV);
    document.getElementById('export-ics-btn').addEventListener('click', exportBulkIcs);

    // Table delegated click events (star, .ics button, row click for modal)
    const tbody = document.getElementById('table-body');
    tbody.addEventListener('click', (e) => {
        const starBtn = e.target.closest('.star-btn');
        if (starBtn) {
            e.stopPropagation();
            toggleWatchlist(starBtn.dataset.acronym);
            return;
        }

        const icsBtn = e.target.closest('.ics-btn');
        if (icsBtn) {
            e.stopPropagation();
            const acronym = icsBtn.dataset.acronym;
            const conf = allConferences.find(c => c.acronym === acronym);
            if (conf) downloadConferenceIcs(conf);
            return;
        }

        if (e.target.closest('a, button')) {
            return;
        }

        const row = e.target.closest('tr.conf-row');
        if (row && row.dataset.acronym) {
            const conf = allConferences.find(c => c.acronym === row.dataset.acronym);
            if (conf) openDetailModal(conf);
        }
    });

    // Modal close events
    const modal = document.getElementById('detail-modal');
    document.getElementById('modal-close-btn').addEventListener('click', closeDetailModal);
    modal.addEventListener('click', (e) => {
        if (e.target === modal) {
            closeDetailModal();
        }
    });
    document.getElementById('modal-watchlist-btn').addEventListener('click', () => {
        if (currentModalAcronym) {
            toggleWatchlist(currentModalAcronym);
        }
    });
}

function setTogglePillState(id, active) {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.toggle('active', active);
    el.setAttribute('aria-pressed', String(active));
}

function updateSortHeadersUI() {
    document.querySelectorAll('th[data-sort]').forEach(header => {
        header.classList.remove('sort-asc', 'sort-desc');
        if (currentSortColumn && header.dataset.sort === currentSortColumn) {
            header.classList.add(currentSortDirection === 'asc' ? 'sort-asc' : 'sort-desc');
        }
    });
}

// ============================================================================
// Dropdown Labels
// ============================================================================

function updateRankSelectLabel() {
    const checkboxes = document.querySelectorAll('.rank-checkbox');
    const checked = Array.from(document.querySelectorAll('.rank-checkbox:checked')).map(c => c.value);
    const label = document.getElementById('rank-select-label');

    if (checked.length === checkboxes.length) {
        label.textContent = 'All Ranks';
    } else if (checked.length === 0) {
        label.textContent = 'No Ranks Selected';
    } else {
        label.textContent = checked.join(', ');
    }
}

function updateYearSelectLabel() {
    const checkboxes = document.querySelectorAll('.year-checkbox');
    const checked = Array.from(document.querySelectorAll('.year-checkbox:checked')).map(c => c.value);
    const label = document.getElementById('year-select-label');

    if (checked.length === checkboxes.length) {
        label.textContent = 'All Years';
    } else if (checked.length === 0) {
        label.textContent = 'No Years Selected';
    } else {
        label.textContent = checked.join(', ');
    }
}

function updateStatusSelectLabel() {
    const checkboxes = document.querySelectorAll('.status-checkbox');
    const labelMap = {
        done: 'Confirmed',
        pending: 'Pending',
        periodic: 'Periodic',
        notfound: 'Not Found',
        discontinued: 'Discontinued'
    };
    const checked = Array.from(document.querySelectorAll('.status-checkbox:checked')).map(c => labelMap[c.value] || c.value);
    const label = document.getElementById('status-select-label');

    if (checked.length === checkboxes.length) {
        label.textContent = 'All Statuses';
    } else if (checked.length === 0) {
        label.textContent = 'No Status Selected';
    } else {
        label.textContent = checked.join(', ');
    }
}

function updateThemeSelectLabel() {
    const selectedSubareas = Array.from(document.querySelectorAll('.subarea-checkbox:checked'));
    const label = document.getElementById('theme-select-label');

    if (selectedSubareas.length === 0) {
        label.textContent = 'All Themes';
    } else {
        label.textContent = `${selectedSubareas.length} Theme(s) Selected`;
    }
}

// ============================================================================
// URL Query Params Sync & Hydration
// ============================================================================

function syncStateToUrl() {
    if (typeof window === 'undefined' || !window.history || !window.history.replaceState) return;
    try {
        const params = new URLSearchParams();

        const q = (document.getElementById('global-search').value || '').trim();
        if (q) params.set('q', q);

        const rankBoxes = Array.from(document.querySelectorAll('.rank-checkbox'));
        const checkedRanks = rankBoxes.filter(c => c.checked).map(c => c.value);
        if (checkedRanks.length < rankBoxes.length) {
            params.set('ranks', checkedRanks.length ? checkedRanks.join(',') : 'none');
        }

        const yearBoxes = Array.from(document.querySelectorAll('.year-checkbox'));
        const checkedYears = yearBoxes.filter(c => c.checked).map(c => c.value);
        if (yearBoxes.length > 0 && checkedYears.length < yearBoxes.length) {
            params.set('years', checkedYears.length ? checkedYears.join(',') : 'none');
        }

        const statusBoxes = Array.from(document.querySelectorAll('.status-checkbox'));
        const checkedStatuses = statusBoxes.filter(c => c.checked).map(c => c.value);
        if (checkedStatuses.length < statusBoxes.length) {
            params.set('status', checkedStatuses.length ? checkedStatuses.join(',') : 'none');
        }

        const checkedSubareas = Array.from(document.querySelectorAll('.subarea-checkbox:checked')).map(c => c.dataset.code);
        if (checkedSubareas.length > 0) {
            params.set('themes', checkedSubareas.join(','));
        }

        const dateDepot = document.getElementById('date-depot-filter').value;
        if (dateDepot) params.set('from', dateDepot);

        const dateReponse = document.getElementById('date-reponse-filter').value;
        if (dateReponse) params.set('to', dateReponse);

        if (upcomingOnlyActive) params.set('upcoming', '1');
        if (watchlistOnlyActive) params.set('watchlist', '1');
        if (extendedOnlyActive) params.set('extended', '1');

        if (userSortedManually && currentSortColumn) {
            params.set('sort', currentSortColumn);
            params.set('dir', currentSortDirection);
        }

        const query = params.toString();
        const nextUrl = query ? `${window.location.pathname}?${query}` : window.location.pathname;
        window.history.replaceState(null, '', nextUrl);
    } catch (_) {
        // Ignore history errors in restricted contexts
    }
}

function hydrateStateFromUrl() {
    if (typeof window === 'undefined') return;
    const params = new URLSearchParams(window.location.search);
    if ([...params.keys()].length === 0) return;

    if (params.has('q')) {
        const searchInput = document.getElementById('global-search');
        const val = params.get('q') || '';
        searchInput.value = val;
        document.getElementById('clear-search-btn').classList.toggle('hidden', val.length === 0);
    }

    if (params.has('ranks')) {
        const val = params.get('ranks');
        const set = val === 'none' ? new Set() : new Set(val.split(','));
        document.querySelectorAll('.rank-checkbox').forEach(chk => {
            chk.checked = set.has(chk.value);
        });
        updateRankSelectLabel();
    }

    if (params.has('years')) {
        const val = params.get('years');
        const set = val === 'none' ? new Set() : new Set(val.split(','));
        document.querySelectorAll('.year-checkbox').forEach(chk => {
            chk.checked = set.has(chk.value);
        });
        updateYearSelectLabel();
    }

    if (params.has('status')) {
        const val = params.get('status');
        const set = val === 'none' ? new Set() : new Set(val.split(','));
        document.querySelectorAll('.status-checkbox').forEach(chk => {
            chk.checked = set.has(chk.value);
        });
        updateStatusSelectLabel();
    }

    if (params.has('themes')) {
        const codes = new Set(params.get('themes').split(',').filter(Boolean));
        const affectedParents = new Set();
        document.querySelectorAll('.subarea-checkbox').forEach(chk => {
            chk.checked = codes.has(chk.dataset.code);
            if (chk.checked && chk.dataset.parent) {
                affectedParents.add(chk.dataset.parent);
            }
        });
        document.querySelectorAll('.group-checkbox').forEach(chk => {
            if (codes.has(chk.dataset.code)) {
                chk.checked = true;
                document.querySelectorAll(`.subarea-checkbox[data-parent="${chk.dataset.code}"]`).forEach(s => {
                    s.checked = true;
                });
            }
        });
        affectedParents.forEach(p => updateGroupCheckboxState(p));
        updateThemeSelectLabel();
    }

    if (params.has('from')) {
        document.getElementById('date-depot-filter').value = params.get('from') || '';
    }
    if (params.has('to')) {
        document.getElementById('date-reponse-filter').value = params.get('to') || '';
    }

    if (params.get('upcoming') === '1') {
        upcomingOnlyActive = true;
        setTogglePillState('toggle-upcoming', true);
    }
    if (params.get('watchlist') === '1') {
        watchlistOnlyActive = true;
        setTogglePillState('toggle-watchlist', true);
    }
    if (params.get('extended') === '1') {
        extendedOnlyActive = true;
        setTogglePillState('toggle-extended', true);
    }

    if (params.has('sort')) {
        const sortCol = params.get('sort');
        const validHeader = document.querySelector(`th[data-sort="${sortCol}"]`);
        if (validHeader) {
            currentSortColumn = sortCol;
            currentSortDirection = params.get('dir') === 'desc' ? 'desc' : 'asc';
            userSortedManually = true;
            updateSortHeadersUI();
        }
    }
}

// ============================================================================
// Filtering & Sorting
// ============================================================================

function matchesConferenceFilters(conf, state) {
    // 1. Global Search
    if (state.searchQuery) {
        const q = state.searchQuery;
        const hit =
            (conf.acronym || '').toLowerCase().includes(q) ||
            (conf.name || '').toLowerCase().includes(q) ||
            (conf.topics || '').toLowerCase().includes(q) ||
            (conf.short_description || '').toLowerCase().includes(q) ||
            (conf.location || '').toLowerCase().includes(q);
        if (!hit) return false;
    }

    // 2. Rank bucket filter
    if (!state.selectedRanks.includes(conf.rank_bucket || normalizeRankBucket(conf.rank))) {
        return false;
    }

    // 3. Year filter
    if (!state.selectedYears.includes(String(conf.year))) {
        return false;
    }

    // 4. Status bucket filter
    if (!state.selectedStatuses.includes(getStatusBucket(conf.status))) {
        return false;
    }

    // 5. Theme filter
    if (state.isThemeFilterActive) {
        const acronym = (conf.acronym || '').toLowerCase();
        const confCodes = (state.acronymToForMap && state.acronymToForMap[acronym]) || [];

        const hasMatch = confCodes.some(code => {
            if (state.selectedSubareas.includes(code)) return true;
            if (state.selectedGroups.includes(code)) return true;
            const parent = code.slice(0, 4);
            if (state.selectedGroups.includes(parent)) return true;
            return false;
        });

        if (!hasMatch) return false;
    }

    // 6. Submission Deadline (On/After)
    if (state.dateDepot) {
        if (!isValidIsoDate(conf.submission_deadline) || conf.submission_deadline < state.dateDepot) {
            return false;
        }
    }

    // 7. Notification Date (On/Before)
    if (state.dateReponse) {
        if (!isValidIsoDate(conf.notification_date) || conf.notification_date > state.dateReponse) {
            return false;
        }
    }

    // 8. Quick toggles
    if (state.upcomingOnly) {
        if (!isValidIsoDate(conf.submission_deadline) || conf.submission_deadline < state.todayIso) {
            return false;
        }
    }

    if (state.watchlistOnly) {
        if (!state.watchlistSet || !state.watchlistSet.has(conf.acronym)) {
            return false;
        }
    }

    if (state.extendedOnly) {
        const hasCycles = conf.has_multiple_cycles || (Array.isArray(conf.cycles) && conf.cycles.length > 1);
        if (!conf.extended_deadline && !hasCycles) {
            return false;
        }
    }

    return true;
}

function sortData(list, column, direction) {
    const rankWeights = {
        'A*': 6,
        'A': 5,
        'B': 4,
        'C': 3,
        'National/Regional': 2,
        'Other': 1
    };

    list.sort((a, b) => {
        const valA = a[column];
        const valB = b[column];

        if (column === 'rank') {
            const wA = rankWeights[a.rank_bucket || normalizeRankBucket(valA)] || 0;
            const wB = rankWeights[b.rank_bucket || normalizeRankBucket(valB)] || 0;
            if (wA !== wB) return direction === 'asc' ? wA - wB : wB - wA;
            return direction === 'asc'
                ? String(valA || '').localeCompare(String(valB || ''))
                : String(valB || '').localeCompare(String(valA || ''));
        }

        const isNA_A = !valA || valA === 'N/A' || valA === 'None' || valA === 'nan' || valA === '';
        const isNA_B = !valB || valB === 'N/A' || valB === 'None' || valB === 'nan' || valB === '';
        if (isNA_A && !isNA_B) return 1;
        if (!isNA_A && isNA_B) return -1;
        if (isNA_A && isNA_B) return 0;

        if (column === 'year') {
            const numA = Number(valA);
            const numB = Number(valB);
            return direction === 'asc' ? numA - numB : numB - numA;
        }

        if (column === 'submission_deadline' || column === 'notification_date') {
            const validA = isValidIsoDate(valA);
            const validB = isValidIsoDate(valB);
            if (!validA && validB) return 1;
            if (validA && !validB) return -1;
            if (!validA && !validB) return 0;
            return direction === 'asc' ? valA.localeCompare(valB) : valB.localeCompare(valA);
        }

        const strA = String(valA).toLowerCase();
        const strB = String(valB).toLowerCase();
        return direction === 'asc' ? strA.localeCompare(strB) : strB.localeCompare(strA);
    });
}

function applyFilters() {
    updateThemeSelectLabel();

    const selectedRanks = Array.from(document.querySelectorAll('.rank-checkbox:checked')).map(c => c.value);
    const selectedYears = Array.from(document.querySelectorAll('.year-checkbox:checked')).map(c => c.value);
    const selectedStatuses = Array.from(document.querySelectorAll('.status-checkbox:checked')).map(c => c.value);
    const selectedSubareas = Array.from(document.querySelectorAll('.subarea-checkbox:checked')).map(c => c.dataset.code);
    const selectedGroups = Array.from(document.querySelectorAll('.group-checkbox:checked')).map(c => c.dataset.code);

    const searchQuery = (document.getElementById('global-search').value || '').trim().toLowerCase();
    const dateDepot = document.getElementById('date-depot-filter').value;
    const dateReponse = document.getElementById('date-reponse-filter').value;
    const todayIso = getTodayIsoDate();

    const filterState = {
        searchQuery,
        selectedRanks,
        selectedYears,
        selectedStatuses,
        selectedSubareas,
        selectedGroups,
        isThemeFilterActive: selectedSubareas.length > 0 || selectedGroups.length > 0,
        dateDepot,
        dateReponse,
        upcomingOnly: upcomingOnlyActive,
        watchlistOnly: watchlistOnlyActive,
        extendedOnly: extendedOnlyActive,
        watchlistSet,
        acronymToForMap,
        todayIso
    };

    filteredConferences = allConferences.filter(conf => matchesConferenceFilters(conf, filterState));

    if (userSortedManually && currentSortColumn) {
        sortData(filteredConferences, currentSortColumn, currentSortDirection);
    } else if (upcomingOnlyActive) {
        sortData(filteredConferences, 'submission_deadline', 'asc');
    }

    updateStatsBar(todayIso);
    syncStateToUrl();
    renderTable(filteredConferences, todayIso);
}

function updateStatsBar(todayIso) {
    const countEl = document.getElementById('stats-count');
    const upcomingEl = document.getElementById('stats-upcoming');

    if (countEl) {
        countEl.textContent = `Showing ${filteredConferences.length} / ${allConferences.length} conferences`;
    }
    if (upcomingEl) {
        const upcomingCount = filteredConferences.filter(
            c => isValidIsoDate(c.submission_deadline) && c.submission_deadline >= todayIso
        ).length;
        upcomingEl.textContent = `${upcomingCount} upcoming deadlines`;
    }
}

function updateFreshnessStat() {
    const freshnessEl = document.getElementById('stats-freshness');
    if (!freshnessEl) return;
    let maxDate = null;
    allConferences.forEach(c => {
        if (isValidIsoDate(c.last_checked)) {
            if (!maxDate || c.last_checked > maxDate) {
                maxDate = c.last_checked;
            }
        }
    });
    freshnessEl.textContent = `Last DB check: ${maxDate || 'N/A'}`;
}

// ============================================================================
// Rendering Table & Badges
// ============================================================================

function getRankBadgeClass(rank) {
    const bucket = normalizeRankBucket(rank);
    if (bucket === 'A*') return 'rank-A-star';
    if (bucket === 'A') return 'rank-A';
    if (bucket === 'B') return 'rank-B';
    if (bucket === 'C') return 'rank-C';
    if (bucket === 'National/Regional') return 'rank-national';
    return 'rank-other';
}

function getStatusHtml(conf) {
    const status = conf.status || 'NOT_FOUND';
    const bucket = getStatusBucket(status);
    const detail = conf.status_detail || status;

    const labelMap = {
        DONE: 'Confirmed',
        PENDING: 'Pending CFP',
        INCOMPLETE: 'Incomplete',
        BIENNIAL: 'Biennial',
        TRIENNIAL: 'Triennial',
        NOT_FOUND: 'Not Found',
        DISCONTINUED: 'Discontinued'
    };

    const classMap = {
        done: 'status-done',
        pending: 'status-pending',
        periodic: 'status-periodic',
        notfound: 'status-notfound',
        discontinued: 'status-discontinued'
    };

    const text = labelMap[status] || status;
    const cls = classMap[bucket] || 'status-notfound';
    const warning = conf.needs_manual_review
        ? `<span class="review-warning" title="Needs manual review">&#9888;</span>`
        : '';

    return `<span class="status-cell-wrap">
        <span class="status-badge ${cls}" title="${escapeHtml(detail)}">${escapeHtml(text)}</span>
        ${warning}
    </span>`;
}

function hasAnyValidDate(conf) {
    if (!conf) return false;
    if (isValidIsoDate(conf.submission_deadline) ||
        isValidIsoDate(conf.abstract_deadline) ||
        isValidIsoDate(conf.rebuttal_deadline) ||
        isValidIsoDate(conf.notification_date)) {
        return true;
    }
    if (Array.isArray(conf.cycles)) {
        return conf.cycles.some(cy =>
            isValidIsoDate(cy.submission_deadline) ||
            isValidIsoDate(cy.abstract_deadline) ||
            isValidIsoDate(cy.notification_date)
        );
    }
    return false;
}

function renderTable(data, todayIso = getTodayIsoDate()) {
    const tbody = document.getElementById('table-body');
    tbody.innerHTML = '';

    if (data.length === 0) {
        tbody.innerHTML = `<tr><td colspan="10" style="text-align:center; padding: 2rem; color: #94a3b8;">No conferences found matching your criteria.</td></tr>`;
        return;
    }

    const fragment = document.createDocumentFragment();

    data.forEach(conf => {
        const tr = document.createElement('tr');
        tr.className = 'conf-row';
        tr.dataset.acronym = conf.acronym;

        const isStarred = watchlistSet.has(conf.acronym);
        const safeAcronym = escapeHtml(conf.acronym || 'N/A');
        const cycleBadge = conf.has_multiple_cycles ? `<span class="badge badge-cycle">Multi-cycle</span>` : '';

        const subtitleParts = [conf.location, conf.conference_dates].filter(Boolean).map(escapeHtml);
        const subtitleHtml = subtitleParts.length > 0
            ? `<div class="cell-subtitle">${subtitleParts.join(' &bull; ')}</div>`
            : '';

        const rankText = conf.rank || 'Unranked';
        const rankBadge = `<span class="badge ${getRankBadgeClass(rankText)}">${escapeHtml(rankText)}</span>`;
        let accPillHtml = '';
        if (conf.acceptance_rate_pct !== null && conf.acceptance_rate_pct !== undefined && Number.isFinite(conf.acceptance_rate_pct)) {
            const pctDisplay = Number(conf.acceptance_rate_pct.toFixed(1));
            const accTitle = conf.acceptance_rate || `${pctDisplay}%`;
            accPillHtml = `<span class="acc-pill" title="${escapeHtml(accTitle)}">Acc: ${escapeHtml(pctDisplay)}%</span>`;
        }
        const rankCellHtml = accPillHtml
            ? `<div class="rank-cell-wrap">${rankBadge}${accPillHtml}</div>`
            : rankBadge;

        // Submission cell
        const subDate = conf.submission_deadline;
        const countdown = formatCountdownInfo(subDate, todayIso);
        const countdownHtml = countdown
            ? `<span class="countdown-pill ${countdown.className}">${escapeHtml(countdown.label)}</span>`
            : '';
        const extendedHtml = conf.extended_deadline
            ? `<span class="badge badge-extended">EXTENDED</span>`
            : '';

        const metaParts = [];
        if (conf.abstract_deadline) metaParts.push(`Abs: ${escapeHtml(conf.abstract_deadline)}`);
        if (conf.timezone) metaParts.push(escapeHtml(conf.timezone));
        const subMetaHtml = metaParts.length > 0
            ? `<div class="submission-meta">${metaParts.join(' &bull; ')}</div>`
            : '';

        const submissionHtml = `
            <div class="submission-main">
                <span>${escapeHtml(subDate || 'N/A')}</span>
                ${countdownHtml}
                ${extendedHtml}
            </div>
            ${subMetaHtml}`;

        const topicsText = conf.topics || 'N/A';

        const safeUrl = safeHttpUrl(conf.url);
        const urlHtml = safeUrl
            ? `<a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" class="link-btn">
                Visit
                <svg style="width: 14px; height: 14px;" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14"></path></svg>
            </a>`
            : `<span class="muted-na">N/A</span>`;

        const icsHtml = hasAnyValidDate(conf)
            ? `<button type="button" class="icon-btn ics-btn" data-acronym="${safeAcronym}" title="Download .ics calendar" aria-label="Download .ics for ${safeAcronym}">
                <svg style="width: 14px; height: 14px;" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z"></path></svg>
            </button>`
            : '';

        const githubEditUrl = getGithubIssueUrl(conf);
        const editHtml = `<a href="${escapeHtml(githubEditUrl)}" target="_blank" rel="noopener noreferrer" class="edit-btn" title="Suggest an update on GitHub" aria-label="Suggest an update for ${safeAcronym}">
            <svg style="width: 14px; height: 14px;" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15.232 5.232l3.536 3.536m-2.036-5.036a2.5 2.5 0 113.536 3.536L6.5 21.036H3v-3.572L16.732 3.732z"></path></svg>
        </a>`;

        tr.innerHTML = `
            <td class="star-col">
                <button type="button" class="star-btn ${isStarred ? 'starred' : ''}" data-acronym="${safeAcronym}" title="${isStarred ? 'Remove from watchlist' : 'Add to watchlist'}" aria-label="Toggle watchlist for ${safeAcronym}">${isStarred ? '★' : '☆'}</button>
            </td>
            <td><strong>${safeAcronym}</strong>${cycleBadge}</td>
            <td><span class="year-text">${escapeHtml(conf.year || 'N/A')}</span></td>
            <td>
                <div>${escapeHtml(conf.name || 'N/A')}</div>
                ${subtitleHtml}
            </td>
            <td>${rankCellHtml}</td>
            <td>${submissionHtml}</td>
            <td>${escapeHtml(conf.notification_date || 'N/A')}</td>
            <td class="topics-cell" title="${escapeHtml(topicsText)}">${escapeHtml(topicsText)}</td>
            <td>${getStatusHtml(conf)}</td>
            <td>
                <div class="row-actions">
                    ${urlHtml}
                    ${icsHtml}
                    ${editHtml}
                </div>
            </td>
        `;

        fragment.appendChild(tr);
    });

    tbody.appendChild(fragment);
}

// ============================================================================
// Detail Modal
// ============================================================================

function formatOtherTracksHtml(otherTracks) {
    const tracks = normalizeOtherTracks(otherTracks);
    if (tracks.length === 0) return '';
    const rows = tracks.map(t => {
        const name = escapeHtml(t.track_name || 'Track');
        const sub = escapeHtml(t.submission_date || 'N/A');
        const safeTrackUrl = safeHttpUrl(t.url);
        const linkHtml = safeTrackUrl
            ? `<a href="${escapeHtml(safeTrackUrl)}" target="_blank" rel="noopener noreferrer" class="link-btn">Link</a>`
            : `<span class="muted-na">N/A</span>`;
        return `<tr><td>${name}</td><td>${sub}</td><td>${linkHtml}</td></tr>`;
    }).join('');
    return `
        <div class="modal-section">
            <h3>Other Tracks</h3>
            <table class="cycles-table">
                <thead><tr><th>Track</th><th>Submission</th><th>Link</th></tr></thead>
                <tbody>${rows}</tbody>
            </table>
        </div>`;
}

function openDetailModal(conf) {
    currentModalAcronym = conf.acronym;
    const modal = document.getElementById('detail-modal');
    const titleEl = document.getElementById('modal-title');
    const subtitleEl = document.getElementById('modal-subtitle');
    const badgesEl = document.getElementById('modal-badges');
    const bodyEl = document.getElementById('modal-body');

    titleEl.textContent = `${conf.acronym} ${conf.year || ''}`.trim();
    subtitleEl.textContent = conf.name || '';
    updateModalWatchlistButton(conf.acronym);

    const rankText = conf.rank || 'Unranked';
    const cycleBadge = conf.has_multiple_cycles ? `<span class="badge badge-cycle">Multi-cycle</span>` : '';
    const extendedBadge = conf.extended_deadline ? `<span class="badge badge-extended">EXTENDED</span>` : '';
    badgesEl.innerHTML = `
        <span class="badge ${getRankBadgeClass(rankText)}">${escapeHtml(rankText)}</span>
        ${getStatusHtml(conf)}
        ${cycleBadge}
        ${extendedBadge}
    `;

    // FoR subjects
    const forCodes = acronymToForMap[(conf.acronym || '').toLowerCase()] || [];
    const forHtml = forCodes.length > 0
        ? `<div class="modal-section">
            <h3>Fields of Research (FoR)</h3>
            <div class="tags-list">
                ${forCodes.map(code => {
                    const name = forCodeToNameMap[code];
                    const label = name ? `${code} - ${name}` : code;
                    return `<span class="for-tag">${escapeHtml(label)}</span>`;
                }).join('')}
            </div>
        </div>`
        : '';

    // Topic tags
    const topicTags = (conf.topics || '')
        .split(',')
        .map(t => t.trim())
        .filter(t => t && t !== 'N/A');
    const topicsHtml = topicTags.length > 0
        ? `<div class="modal-section">
            <h3>Topics</h3>
            <div class="tags-list">
                ${topicTags.map(t => `<span class="topic-tag">${escapeHtml(t)}</span>`).join('')}
            </div>
        </div>`
        : '';

    const todayIso = getTodayIsoDate();
    const countdown = formatCountdownInfo(conf.submission_deadline, todayIso);
    const countdownPill = countdown
        ? ` <span class="countdown-pill ${countdown.className}">${escapeHtml(countdown.label)}</span>`
        : '';

    const timelineItems = [
        { label: 'Abstract Deadline', value: escapeHtml(conf.abstract_deadline || 'N/A') },
        { label: 'Submission Deadline', value: `${escapeHtml(conf.submission_deadline || 'N/A')}${countdownPill}` },
        { label: 'Rebuttal Deadline', value: escapeHtml(conf.rebuttal_deadline || 'N/A') },
        { label: 'Notification Date', value: escapeHtml(conf.notification_date || 'N/A') },
        { label: 'Timezone', value: escapeHtml(conf.timezone || 'N/A') },
        { label: 'Location', value: escapeHtml(conf.location || 'N/A') },
        { label: 'Conference Dates', value: escapeHtml(conf.conference_dates || 'N/A') }
    ];

    const timelineHtml = `
        <div class="modal-section">
            <h3>Deadlines &amp; Event Schedule</h3>
            <div class="modal-grid">
                ${timelineItems.map(item => `
                    <div class="modal-kv">
                        <div class="modal-kv-label">${escapeHtml(item.label)}</div>
                        <div class="modal-kv-value">${item.value}</div>
                    </div>
                `).join('')}
            </div>
        </div>`;

    // Cycles & Other tracks
    let cyclesHtml = '';
    if (Array.isArray(conf.cycles) && conf.cycles.length > 0) {
        cyclesHtml = `
            <div class="modal-section">
                <h3>Submission Cycles</h3>
                <table class="cycles-table">
                    <thead>
                        <tr><th>Cycle</th><th>Abstract</th><th>Submission</th><th>Notification</th></tr>
                    </thead>
                    <tbody>
                        ${conf.cycles.map(cy => `
                            <tr>
                                <td>${escapeHtml(cy.name || 'Cycle')}</td>
                                <td>${escapeHtml(cy.abstract_deadline || 'N/A')}</td>
                                <td>${escapeHtml(cy.submission_deadline || 'N/A')}</td>
                                <td>${escapeHtml(cy.notification_date || 'N/A')}</td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            </div>`;
    }
    const otherTracksHtml = formatOtherTracksHtml(conf.other_tracks);
    const cyclesOrTracksHtml = `${cyclesHtml}${otherTracksHtml}`;

    const accDisplay = conf.acceptance_rate
        || (conf.acceptance_rate_pct !== null && conf.acceptance_rate_pct !== undefined
            ? `${Number(conf.acceptance_rate_pct.toFixed(1))}%`
            : 'N/A');

    const detailsItems = [
        { label: 'Review Mode', value: conf.review_mode || 'N/A' },
        { label: 'Page Limit', value: conf.page_limit || 'N/A' },
        { label: 'Submission Portal', value: conf.portal || 'N/A' },
        { label: 'Acceptance Rate', value: accDisplay },
        { label: 'Last Checked', value: conf.last_checked || 'N/A' },
        { label: 'Data Source', value: conf.data_source ? formatSourceLabel(conf.data_source) : 'N/A' }
    ];

    const sourcesList = Array.isArray(conf.sources_matched) && conf.sources_matched.length > 0
        ? conf.sources_matched
        : (conf.data_source ? [conf.data_source] : []);

    const provenanceHtml = sourcesList.length > 0
        ? `<div class="modal-provenance">
            <div class="modal-kv-label">Sources Matched</div>
            <div class="tags-list">
                ${sourcesList.map(src => `<span class="source-pill" title="${escapeHtml(src)}">${escapeHtml(formatSourceLabel(src))}</span>`).join('')}
            </div>
        </div>`
        : '';

    const detailsHtml = `
        <div class="modal-section">
            <h3>Submission &amp; Metadata</h3>
            <div class="modal-grid">
                ${detailsItems.map(item => `
                    <div class="modal-kv">
                        <div class="modal-kv-label">${escapeHtml(item.label)}</div>
                        <div class="modal-kv-value">${escapeHtml(item.value)}</div>
                    </div>
                `).join('')}
            </div>
            ${provenanceHtml}
        </div>`;

    const safeOfficialUrl = safeHttpUrl(conf.url);
    const safeCfpUrl = safeHttpUrl(conf.cfp_url);
    const safeCoreUrl = safeHttpUrl(getCorePortalUrl(conf));
    const safeDblpUrl = safeHttpUrl(getDblpUrl(conf));
    const safeGithubUrl = safeHttpUrl(getGithubIssueUrl(conf));

    const actionsHtml = `
        <div class="modal-actions-row">
            ${safeOfficialUrl ? `<a href="${escapeHtml(safeOfficialUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-primary">Official Website</a>` : ''}
            ${safeCfpUrl ? `<a href="${escapeHtml(safeCfpUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-secondary">CFP</a>` : ''}
            ${hasAnyValidDate(conf) ? `<button type="button" class="btn btn-secondary modal-download-ics-btn">Download .ics</button>` : ''}
            ${safeCoreUrl ? `<a href="${escapeHtml(safeCoreUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-secondary">CORE Portal</a>` : ''}
            ${safeDblpUrl ? `<a href="${escapeHtml(safeDblpUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-secondary">DBLP</a>` : ''}
            ${safeGithubUrl ? `<a href="${escapeHtml(safeGithubUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-secondary">Suggest Update on GitHub</a>` : ''}
        </div>`;

    const descHtml = conf.short_description
        ? `<div class="modal-section">
            <h3>About</h3>
            <p class="modal-description">${escapeHtml(conf.short_description)}</p>
        </div>`
        : '';

    const statusDetailHtml = conf.status_detail
        ? `<div class="modal-section">
            <h3>Status Note</h3>
            <p class="modal-description">${escapeHtml(conf.status_detail)}</p>
        </div>`
        : '';

    bodyEl.innerHTML = `
        ${descHtml}
        ${statusDetailHtml}
        ${timelineHtml}
        ${cyclesOrTracksHtml}
        ${forHtml}
        ${topicsHtml}
        ${detailsHtml}
        ${actionsHtml}
    `;

    const modalIcsBtn = bodyEl.querySelector('.modal-download-ics-btn');
    if (modalIcsBtn) {
        modalIcsBtn.addEventListener('click', () => downloadConferenceIcs(conf));
    }

    modal.classList.remove('hidden');
}

function closeDetailModal() {
    currentModalAcronym = null;
    const modal = document.getElementById('detail-modal');
    if (modal) {
        modal.classList.add('hidden');
    }
}

// ============================================================================
// RFC 5545 .ics Calendar Export
// ============================================================================

function getNextDayCompact(isoDate) {
    if (!isValidIsoDate(isoDate)) return null;
    const [y, m, d] = isoDate.split('-').map(Number);
    const next = new Date(Date.UTC(y, m - 1, d + 1));
    const ny = next.getUTCFullYear();
    const nm = String(next.getUTCMonth() + 1).padStart(2, '0');
    const nd = String(next.getUTCDate()).padStart(2, '0');
    return `${ny}${nm}${nd}`;
}

function escapeIcsText(val) {
    if (val === null || val === undefined) return '';
    return String(val)
        .replace(/\\/g, '\\\\')
        .replace(/\r\n|\r|\n/g, '\\n')
        .replace(/;/g, '\\;')
        .replace(/,/g, '\\,');
}

function buildConferenceIcsEvents(conferences, opts = {}) {
    const todayIso = opts.todayIso || getTodayIsoDate();
    const upcomingOnly = Boolean(opts.upcomingOnly);
    const events = [];

    conferences.forEach(conf => {
        if (!conf) return;
        const safeUrl = safeHttpUrl(conf.url);

        const pushEvent = (kindLabel, dateStr) => {
            if (!isValidIsoDate(dateStr)) return;
            if (upcomingOnly && dateStr < todayIso) return;
            const summary = `${conf.acronym} ${conf.year || ''} - ${kindLabel}`.replace(/\s+/g, ' ').trim();
            const descParts = [
                conf.name || conf.acronym,
                `Rank: ${conf.rank || 'Unranked'}`,
                `Type: ${kindLabel}`
            ];
            if (conf.timezone) descParts.push(`Timezone: ${conf.timezone}`);
            if (conf.location) descParts.push(`Location: ${conf.location}`);
            if (safeUrl) descParts.push(`URL: ${safeUrl}`);

            events.push({
                uid: `${conf.acronym}-${conf.year || 'na'}-${kindLabel.toLowerCase().replace(/[^a-z0-9]+/g, '-')}-${dateStr}@icoresearch`,
                date: dateStr,
                summary,
                description: descParts.join('\n'),
                url: safeUrl
            });
        };

        if (upcomingOnly) {
            pushEvent('Submission Deadline', conf.submission_deadline);
            pushEvent('Abstract Deadline', conf.abstract_deadline);
            pushEvent('Rebuttal / Author Response', conf.rebuttal_deadline);
            if (Array.isArray(conf.cycles)) {
                conf.cycles.forEach(cy => {
                    pushEvent(`${cy.name || 'Cycle'} Submission Deadline`, cy.submission_deadline);
                });
            }
        } else {
            pushEvent('Abstract Deadline', conf.abstract_deadline);
            pushEvent('Submission Deadline', conf.submission_deadline);
            pushEvent('Rebuttal / Author Response', conf.rebuttal_deadline);
            pushEvent('Notification Date', conf.notification_date);
            if (Array.isArray(conf.cycles)) {
                conf.cycles.forEach(cy => {
                    pushEvent(`${cy.name || 'Cycle'} Abstract Deadline`, cy.abstract_deadline);
                    pushEvent(`${cy.name || 'Cycle'} Submission Deadline`, cy.submission_deadline);
                    pushEvent(`${cy.name || 'Cycle'} Notification Date`, cy.notification_date);
                });
            }
        }
    });

    return events;
}

function generateIcsContent(events, nowDate = new Date()) {
    const pad2 = n => String(n).padStart(2, '0');
    const dtstamp = `${nowDate.getUTCFullYear()}${pad2(nowDate.getUTCMonth() + 1)}${pad2(nowDate.getUTCDate())}T${pad2(nowDate.getUTCHours())}${pad2(nowDate.getUTCMinutes())}${pad2(nowDate.getUTCSeconds())}Z`;

    const lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//ICORESearch//Conference Deadlines//EN',
        'CALSCALE:GREGORIAN',
        'METHOD:PUBLISH'
    ];

    events.forEach(ev => {
        if (!isValidIsoDate(ev.date)) return;
        const dtStart = ev.date.replace(/-/g, '');
        const dtEnd = getNextDayCompact(ev.date);
        if (!dtEnd) return;

        lines.push('BEGIN:VEVENT');
        lines.push(`UID:${escapeIcsText(ev.uid)}`);
        lines.push(`DTSTAMP:${dtstamp}`);
        lines.push(`DTSTART;VALUE=DATE:${dtStart}`);
        lines.push(`DTEND;VALUE=DATE:${dtEnd}`);
        lines.push(`SUMMARY:${escapeIcsText(ev.summary)}`);
        if (ev.description) {
            lines.push(`DESCRIPTION:${escapeIcsText(ev.description)}`);
        }
        if (ev.url) {
            lines.push(`URL:${ev.url}`);
        }
        lines.push('BEGIN:VALARM');
        lines.push('ACTION:DISPLAY');
        lines.push(`DESCRIPTION:Reminder: ${escapeIcsText(ev.summary)}`);
        lines.push('TRIGGER:-P3D');
        lines.push('END:VALARM');
        lines.push('END:VEVENT');
    });

    lines.push('END:VCALENDAR');
    return lines.join('\r\n') + '\r\n';
}

function triggerDownload(content, filename, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const link = document.createElement('a');
    const url = URL.createObjectURL(blob);

    link.setAttribute('href', url);
    link.setAttribute('download', filename);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function downloadConferenceIcs(conf) {
    const events = buildConferenceIcsEvents([conf], { upcomingOnly: false });
    if (events.length === 0) {
        alert('No valid dates available to export for this conference.');
        return;
    }
    const ics = generateIcsContent(events);
    const safeName = (conf.acronym || 'conference').replace(/[^a-zA-Z0-9_-]+/g, '_');
    triggerDownload(ics, `${safeName}_${conf.year || 'deadlines'}.ics`, 'text/calendar;charset=utf-8;');
}

function exportBulkIcs() {
    const events = buildConferenceIcsEvents(filteredConferences, { upcomingOnly: true });
    if (events.length === 0) {
        alert('No upcoming deadlines in the current filtered results to export!');
        return;
    }
    const ics = generateIcsContent(events);
    triggerDownload(ics, 'icoresearch_upcoming_deadlines.ics', 'text/calendar;charset=utf-8;');
}

// ============================================================================
// CSV Export
// ============================================================================

function exportCSV() {
    if (filteredConferences.length === 0) {
        alert('No data to export!');
        return;
    }

    const rowsForCsv = filteredConferences.map(c => ({
        Acronym: c.acronym,
        Year: c.year,
        Name: c.name,
        Rank: c.rank,
        URL: c.url,
        'Abstract Deadline': c.abstract_deadline || 'N/A',
        'Submission Deadline': c.submission_deadline || 'N/A',
        'Notification Date': c.notification_date || 'N/A',
        Timezone: c.timezone || 'N/A',
        Topics: c.topics || 'N/A',
        'Short Description': c.short_description || '',
        Status: c.status,
        'Status Detail': c.status_detail || '',
        Location: c.location || '',
        'Conference Dates': c.conference_dates || '',
        'CFP URL': c.cfp_url || '',
        'Review Mode': c.review_mode || '',
        'Page Limit': c.page_limit || '',
        Portal: c.portal || '',
        Extended: c.extended_deadline ? 'true' : 'false',
        'Last Checked': c.last_checked || '',
        'Rebuttal Deadline': c.rebuttal_deadline || 'N/A',
        'Acceptance Rate': c.acceptance_rate || ''
    }));

    const csv = Papa.unparse(rowsForCsv);
    triggerDownload(csv, 'filtered_conferences.csv', 'text/csv;charset=utf-8;');
}

// ============================================================================
// CommonJS Exports for Node-based Unit Tests
// ============================================================================

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        escapeHtml,
        safeHttpUrl,
        cleanField,
        isValidIsoDate,
        diffDaysIso,
        formatCountdownInfo,
        normalizeRankBucket,
        mapCsvStatusToCanonical,
        getStatusBucket,
        formatSourceLabel,
        parseAcceptanceRatePct,
        normalizeOtherTracks,
        normalizeSourcesMatched,
        normalizeConferenceEntry,
        matchesConferenceFilters,
        sortData,
        getDblpUrl,
        getCorePortalUrl,
        getGithubIssueUrl,
        getNextDayCompact,
        escapeIcsText,
        buildConferenceIcsEvents,
        generateIcsContent,
        hasAnyValidDate,
        formatOtherTracksHtml
    };
}
