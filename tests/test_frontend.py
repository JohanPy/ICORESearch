import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT_DIR / "index.html"
SCRIPT_JS = ROOT_DIR / "script.js"
STYLES_CSS = ROOT_DIR / "styles.css"


def run_node_script(js_body: str) -> dict:
    """Execute a Node.js snippet that imports script.js and prints JSON."""
    script_path = json.dumps(str(SCRIPT_JS))
    full_code = f"const fe = require({script_path});\n{js_body}\n"
    res = subprocess.run(
        ["node", "-e", full_code],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(res.stdout)


class TestFrontendStructure(unittest.TestCase):
    def setUp(self):
        self.html = INDEX_HTML.read_text(encoding="utf-8")
        self.js = SCRIPT_JS.read_text(encoding="utf-8")
        self.css = STYLES_CSS.read_text(encoding="utf-8")

    def test_all_get_element_by_id_exist_in_html(self):
        html_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', self.html))
        js_ids = set(re.findall(r"document\.getElementById\(\s*['\"]([^'\"]+)['\"]\s*\)", self.js))
        self.assertGreater(len(js_ids), 0, "Expected getElementById calls in script.js")
        missing = sorted(js_ids - html_ids)
        self.assertEqual(
            missing,
            [],
            f"IDs referenced in script.js missing from index.html: {missing}",
        )

    def test_cache_bust_versions_updated(self):
        self.assertIn("styles.css?v=2.1", self.html)
        self.assertIn("script.js?v=2.1", self.html)

    def test_every_html_input_has_label_or_aria_label(self):
        from html.parser import HTMLParser

        class FormLabelParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.label_stack = []
                self.label_fors = set()
                self.orphan_labels = []
                self.inputs = []

            def handle_starttag(self, tag, attrs):
                attr_dict = dict(attrs)
                if tag == "label":
                    has_for = bool(attr_dict.get("for"))
                    if has_for:
                        self.label_fors.add(attr_dict["for"])
                    self.label_stack.append({"has_for": has_for, "has_control": False})
                elif tag in ("input", "select", "textarea"):
                    inside_label = len(self.label_stack) > 0
                    if inside_label:
                        self.label_stack[-1]["has_control"] = True
                    self.inputs.append({
                        "tag": tag,
                        "id": attr_dict.get("id"),
                        "aria_label": attr_dict.get("aria-label"),
                        "aria_labelledby": attr_dict.get("aria-labelledby"),
                        "inside_label": inside_label,
                    })

            def handle_endtag(self, tag):
                if tag == "label" and self.label_stack:
                    lbl = self.label_stack.pop()
                    if not lbl["has_for"] and not lbl["has_control"]:
                        self.orphan_labels.append(lbl)

        parser = FormLabelParser()
        parser.feed(self.html)
        self.assertGreater(len(parser.inputs), 0)
        self.assertEqual(parser.orphan_labels, [], "Found <label> without 'for' or nested form control")
        for inp in parser.inputs:
            has_for_label = bool(inp["id"] and inp["id"] in parser.label_fors)
            has_aria = bool(inp["aria_label"] or inp["aria_labelledby"])
            self.assertTrue(
                inp["inside_label"] or has_for_label or has_aria,
                f"Input missing label/aria-label: {inp}",
            )

    def test_dynamic_inputs_in_script_have_aria_label(self):
        self.assertIn("checkbox.setAttribute('aria-label'", self.js)
        self.assertIn("subCheckbox.setAttribute('aria-label'", self.js)
        self.assertIn("input.setAttribute('aria-label'", self.js)

    def test_required_rank_and_status_checkboxes_present(self):
        for rank_val in ["A*", "A", "B", "C", "National/Regional", "Other"]:
            self.assertIn(f'value="{rank_val}" class="rank-checkbox" checked', self.html)
        for status_val in ["done", "pending", "periodic", "notfound", "discontinued"]:
            self.assertIn(f'value="{status_val}" class="status-checkbox" checked', self.html)

    def test_node_syntax_check(self):
        if shutil.which("node") is None:
            self.skipTest("node is not installed")
        res = subprocess.run(
            ["node", "--check", str(SCRIPT_JS)],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, f"node --check failed: {res.stderr}")


@unittest.skipIf(shutil.which("node") is None, "node is not installed")
class TestFrontendHelpersInNode(unittest.TestCase):
    def test_escape_html_and_safe_http_url(self):
        data = run_node_script(
            """
            const out = {
                escaped: fe.escapeHtml('<script>alert("x" & \\'y\\')</script>'),
                nullEscaped: fe.escapeHtml(null),
                httpOk: fe.safeHttpUrl('https://aaai.org/conf?a=1'),
                httpPlain: fe.safeHttpUrl('http://example.com'),
                jsRejected: fe.safeHttpUrl('javascript:alert(1)'),
                dataRejected: fe.safeHttpUrl('data:text/html,<script>'),
                naRejected: fe.safeHttpUrl('N/A'),
                emptyRejected: fe.safeHttpUrl('   ')
            };
            console.log(JSON.stringify(out));
            """
        )
        self.assertEqual(
            data["escaped"],
            "&lt;script&gt;alert(&quot;x&quot; &amp; &#39;y&#39;)&lt;/script&gt;",
        )
        self.assertEqual(data["nullEscaped"], "")
        self.assertEqual(data["httpOk"], "https://aaai.org/conf?a=1")
        self.assertEqual(data["httpPlain"], "http://example.com/")
        self.assertIsNone(data["jsRejected"])
        self.assertIsNone(data["dataRejected"])
        self.assertIsNone(data["naRejected"])
        self.assertIsNone(data["emptyRejected"])

    def test_normalize_rank_bucket(self):
        data = run_node_script(
            """
            const samples = [
                'A*', 'A', 'B', 'C',
                'National', 'National: France', 'National(Spain)',
                'Regional - Baltic', 'Australasian B', 'Australasian C',
                'Unranked', 'unranked: merged', 'Journal Published',
                'Multiconference', null, ''
            ];
            const out = samples.map(s => [s, fe.normalizeRankBucket(s)]);
            console.log(JSON.stringify(out));
            """
        )
        expected = [
            ["A*", "A*"],
            ["A", "A"],
            ["B", "B"],
            ["C", "C"],
            ["National", "National/Regional"],
            ["National: France", "National/Regional"],
            ["National(Spain)", "National/Regional"],
            ["Regional - Baltic", "National/Regional"],
            ["Australasian B", "National/Regional"],
            ["Australasian C", "National/Regional"],
            ["Unranked", "Other"],
            ["unranked: merged", "Other"],
            ["Journal Published", "Other"],
            ["Multiconference", "Other"],
            [None, "Other"],
            ["", "Other"],
        ]
        self.assertEqual(data, expected)

    def test_status_buckets_and_normalization(self):
        data = run_node_script(
            """
            const bogus = fe.normalizeConferenceEntry({ acronym: 'Acronym', rank: 'Rank' });
            const jsonConf = fe.normalizeConferenceEntry({
                acronym: 'ICML',
                target_year: 2027,
                year: 2027,
                name: 'Intl Conf on Machine Learning',
                rank: 'A*',
                status: 'DONE',
                submission_deadline: '2027-01-25',
                notification_date: '2027-04-30',
                extended_deadline: true,
                location: 'Vienna, Austria',
                dblp_id: 'icml'
            });
            const csvConf = fe.normalizeConferenceEntry({
                Acronym: 'ACL',
                Year: '2027',
                Name: 'Assoc for Comp Ling',
                Rank: 'A*',
                URL: 'https://2027.aclweb.org',
                'Abstract Deadline': 'N/A',
                'Submission Deadline': '2027-01-05',
                'Notification Date': 'N/A',
                Status: 'Biennial edition (Next: 2028)',
                Location: 'Bangkok',
                Extended: 'false'
            });
            const buckets = ['DONE', 'PENDING', 'INCOMPLETE', 'BIENNIAL', 'TRIENNIAL', 'NOT_FOUND', 'DISCONTINUED']
                .map(s => [s, fe.getStatusBucket(s)]);
            console.log(JSON.stringify({ bogus, jsonConf, csvConf, buckets }));
            """
        )
        self.assertIsNone(data["bogus"])
        self.assertEqual(data["jsonConf"]["acronym"], "ICML")
        self.assertEqual(data["jsonConf"]["rank_bucket"], "A*")
        self.assertTrue(data["jsonConf"]["extended_deadline"])
        self.assertEqual(data["csvConf"]["status"], "BIENNIAL")
        self.assertIsNone(data["csvConf"]["abstract_deadline"])
        self.assertEqual(data["csvConf"]["location"], "Bangkok")
        self.assertEqual(
            data["buckets"],
            [
                ["DONE", "done"],
                ["PENDING", "pending"],
                ["INCOMPLETE", "pending"],
                ["BIENNIAL", "periodic"],
                ["TRIENNIAL", "periodic"],
                ["NOT_FOUND", "notfound"],
                ["DISCONTINUED", "discontinued"],
            ],
        )

    def test_date_filtering_search_and_toggles(self):
        data = run_node_script(
            """
            const confs = [
                fe.normalizeConferenceEntry({
                    acronym: 'CONF1', year: 2027, name: 'Alpha Vision', rank: 'A*',
                    status: 'DONE', submission_deadline: '2027-03-15', notification_date: '2027-06-01',
                    location: 'Paris', extended_deadline: true
                }),
                fe.normalizeConferenceEntry({
                    acronym: 'CONF2', year: 2027, name: 'Beta Systems', rank: 'A',
                    status: 'PENDING', submission_deadline: null, notification_date: null,
                    topics: 'distributed systems'
                }),
                fe.normalizeConferenceEntry({
                    acronym: 'CONF3', year: 2027, name: 'Gamma Security', rank: 'B',
                    status: 'DONE', submission_deadline: '2026-01-10', notification_date: '2026-04-01',
                    has_multiple_cycles: true,
                    cycles: [{ name: 'Cycle 1', submission_deadline: '2026-01-10' }]
                })
            ];
            const baseState = {
                searchQuery: '',
                selectedRanks: ['A*', 'A', 'B', 'C', 'National/Regional', 'Other'],
                selectedYears: ['2027'],
                selectedStatuses: ['done', 'pending', 'periodic', 'notfound', 'discontinued'],
                selectedSubareas: [],
                selectedGroups: [],
                isThemeFilterActive: false,
                dateDepot: '',
                dateReponse: '',
                upcomingOnly: false,
                watchlistOnly: false,
                extendedOnly: false,
                watchlistSet: new Set(['CONF2']),
                acronymToForMap: {},
                todayIso: '2026-12-12'
            };
            const afterDate = confs.filter(c => fe.matchesConferenceFilters(c, { ...baseState, dateDepot: '2027-01-01' })).map(c => c.acronym);
            const beforeNotif = confs.filter(c => fe.matchesConferenceFilters(c, { ...baseState, dateReponse: '2027-05-01' })).map(c => c.acronym);
            const searchLoc = confs.filter(c => fe.matchesConferenceFilters(c, { ...baseState, searchQuery: 'paris' })).map(c => c.acronym);
            const upcoming = confs.filter(c => fe.matchesConferenceFilters(c, { ...baseState, upcomingOnly: true })).map(c => c.acronym);
            const watchlist = confs.filter(c => fe.matchesConferenceFilters(c, { ...baseState, watchlistOnly: true })).map(c => c.acronym);
            const extended = confs.filter(c => fe.matchesConferenceFilters(c, { ...baseState, extendedOnly: true })).map(c => c.acronym);
            console.log(JSON.stringify({ afterDate, beforeNotif, searchLoc, upcoming, watchlist, extended }));
            """
        )
        self.assertEqual(data["afterDate"], ["CONF1"])
        self.assertEqual(data["beforeNotif"], ["CONF3"])
        self.assertEqual(data["searchLoc"], ["CONF1"])
        self.assertEqual(data["upcoming"], ["CONF1"])
        self.assertEqual(data["watchlist"], ["CONF2"])
        self.assertEqual(data["extended"], ["CONF1", "CONF3"])

    def test_urls_and_countdown_helpers(self):
        data = run_node_script(
            """
            const dblpWithId = fe.getDblpUrl({ acronym: 'AAAI', dblp_id: 'aaai' });
            const dblpSearch = fe.getDblpUrl({ acronym: 'A+B', dblp_id: null });
            const coreUrl = fe.getCorePortalUrl({ acronym: 'AAAI' }, { aaai: '1629' });
            const ghUrl = fe.getGithubIssueUrl({
                acronym: 'ACL', year: '2027', url: 'N/A',
                submission_deadline: '2027-01-05', notification_date: null
            });
            const today = fe.formatCountdownInfo('2026-12-12', '2026-12-12');
            const soon = fe.formatCountdownInfo('2026-12-20', '2026-12-12');
            const passed = fe.formatCountdownInfo('2026-12-01', '2026-12-12');
            console.log(JSON.stringify({ dblpWithId, dblpSearch, coreUrl, ghUrl, today, soon, passed }));
            """
        )
        self.assertEqual(data["dblpWithId"], "https://dblp.org/db/conf/aaai/index.html")
        self.assertEqual(data["dblpSearch"], "https://dblp.org/search?q=A%2BB")
        self.assertEqual(data["coreUrl"], "https://portal.core.edu.au/conf-ranks/1629/")
        self.assertIn("template=conference_update.yml", data["ghUrl"])
        self.assertIn("acronym=ACL", data["ghUrl"])
        self.assertIn("url=&", data["ghUrl"])
        self.assertEqual(data["today"]["label"], "Today")
        self.assertEqual(data["soon"]["label"], "In 8d")
        self.assertEqual(data["passed"]["label"], "Passed")

    def test_ics_rfc5545_generation(self):
        data = run_node_script(
            """
            const conf = fe.normalizeConferenceEntry({
                acronym: 'SIGMOD',
                year: 2027,
                name: 'ACM SIGMOD, Data Management; Conf',
                rank: 'A*',
                url: 'https://2027.sigmod.org/',
                submission_deadline: '2026-12-31',
                abstract_deadline: '2026-02-28',
                notification_date: '2027-03-15',
                location: 'Berlin, Germany'
            });
            const events = fe.buildConferenceIcsEvents([conf], { upcomingOnly: false });
            const ics = fe.generateIcsContent(events, new Date('2026-12-12T10:00:00Z'));
            console.log(JSON.stringify({ eventCount: events.length, ics }));
            """
        )
        ics = data["ics"]
        self.assertEqual(data["eventCount"], 3)
        # Every line ending must be CRLF (\r\n) with no bare \n
        self.assertTrue(ics.endswith("\r\n"))
        self.assertEqual(ics.replace("\r\n", "").count("\n"), 0)
        self.assertIn("BEGIN:VCALENDAR\r\n", ics)
        self.assertIn("VERSION:2.0\r\n", ics)
        self.assertIn("PRODID:-//ICORESearch//Conference Deadlines//EN\r\n", ics)
        self.assertIn("DTSTART;VALUE=DATE:20261231\r\n", ics)
        self.assertIn("DTEND;VALUE=DATE:20270101\r\n", ics)
        self.assertIn("DTSTART;VALUE=DATE:20260228\r\n", ics)
        self.assertIn("DTEND;VALUE=DATE:20260301\r\n", ics)
        self.assertIn("TRIGGER:-P3D\r\n", ics)
        self.assertIn("ACM SIGMOD\\, Data Management\\; Conf", ics)
        self.assertIn("END:VCALENDAR\r\n", ics)

    def test_rebuttal_deadline_ics_event_generation(self):
        data = run_node_script(
            """
            const withRebuttal = fe.normalizeConferenceEntry({
                acronym: 'ICLR',
                year: 2027,
                name: 'Intl Conf on Learning Representations',
                rank: 'A*',
                submission_deadline: '2026-10-01',
                rebuttal_deadline: '2026-11-20',
                notification_date: '2027-01-22'
            });
            const withoutRebuttal = fe.normalizeConferenceEntry({
                acronym: 'NEURIPS',
                year: 2027,
                name: 'NeurIPS',
                rank: 'A*',
                submission_deadline: '2027-05-15',
                rebuttal_deadline: 'N/A'
            });
            const eventsFull = fe.buildConferenceIcsEvents([withRebuttal], { upcomingOnly: false });
            const eventsUpcoming = fe.buildConferenceIcsEvents([withRebuttal], { upcomingOnly: true, todayIso: '2026-11-01' });
            const eventsNone = fe.buildConferenceIcsEvents([withoutRebuttal], { upcomingOnly: false });
            const ics = fe.generateIcsContent(eventsFull, new Date('2026-12-12T10:00:00Z'));
            console.log(JSON.stringify({ eventsFull, eventsUpcoming, eventsNone, ics }));
            """
        )
        self.assertEqual(len(data["eventsFull"]), 3)
        rebuttal_ev = [e for e in data["eventsFull"] if "Rebuttal / Author Response" in e["summary"]]
        self.assertEqual(len(rebuttal_ev), 1)
        self.assertEqual(rebuttal_ev[0]["date"], "2026-11-20")
        self.assertIn("ICLR 2027 - Rebuttal / Author Response", data["ics"])
        self.assertIn("DTSTART;VALUE=DATE:20261120\r\n", data["ics"])
        self.assertIn("DTEND;VALUE=DATE:20261121\r\n", data["ics"])
        self.assertEqual(len(data["eventsUpcoming"]), 1)
        self.assertEqual(data["eventsUpcoming"][0]["date"], "2026-11-20")
        self.assertEqual(len(data["eventsNone"]), 1)

    def test_normalize_other_tracks_variants_and_html(self):
        data = run_node_script(
            """
            const na = fe.normalizeOtherTracks('N/A');
            const empty = fe.normalizeOtherTracks('');
            const emptyArr = fe.normalizeOtherTracks('[]');
            const arr = fe.normalizeOtherTracks([
                { track_name: 'Industry', submission_date: '2027-02-01', url: 'https://conf.org/ind' },
                'Demo Track'
            ]);
            const jsonStr = fe.normalizeOtherTracks('[{"track_name": "Workshop", "submission_date": "2027-03-10", "url": "https://conf.org/ws"}]');
            const pyStr = fe.normalizeOtherTracks("[{'track_name': \\"O'Reilly Track\\", 'submission_date': None, 'url': 'https://conf.org/py'}, {'track_name': 'Poster', 'submission_date': '2027-04-01', 'url': 'javascript:alert(1)'}]");
            const html = fe.formatOtherTracksHtml(pyStr);
            console.log(JSON.stringify({ na, empty, emptyArr, arr, jsonStr, pyStr, html }));
            """
        )
        self.assertEqual(data["na"], [])
        self.assertEqual(data["empty"], [])
        self.assertEqual(data["emptyArr"], [])
        self.assertEqual(
            data["arr"],
            [
                {"track_name": "Industry", "submission_date": "2027-02-01", "url": "https://conf.org/ind"},
                {"track_name": "Demo Track", "submission_date": None, "url": None},
            ],
        )
        self.assertEqual(
            data["jsonStr"],
            [{"track_name": "Workshop", "submission_date": "2027-03-10", "url": "https://conf.org/ws"}],
        )
        self.assertEqual(
            data["pyStr"],
            [
                {"track_name": "O'Reilly Track", "submission_date": None, "url": "https://conf.org/py"},
                {"track_name": "Poster", "submission_date": "2027-04-01", "url": "javascript:alert(1)"},
            ],
        )
        self.assertIn("O&#39;Reilly Track", data["html"])
        self.assertIn('href="https://conf.org/py"', data["html"])
        self.assertNotIn("javascript:alert", data["html"])

    def test_acceptance_rate_pct_and_sources_provenance(self):
        data = run_node_script(
            """
            const fromNum = fe.normalizeConferenceEntry({
                acronym: 'CVPR', year: 2027,
                acceptance_rate: '23.4% (3032/12957, 2025)',
                acceptance_rate_pct: 23.4,
                sources_matched: ['ccfddl', 'hf-ai-deadlines', 'ccfddl-acc']
            });
            const fromCsv = fe.normalizeConferenceEntry({
                Acronym: 'CCS', Year: '2027',
                'Rebuttal Deadline': '2027-06-15',
                'Acceptance Rate': '19.8% (350/1767, 2025)',
                'Other Tracks': "[{'track_name': 'Cycle 2', 'submission_date': '2027-04-14', 'url': None}]"
            });
            const missing = fe.normalizeConferenceEntry({ acronym: 'XYZ', year: 2027 });
            const labels = [
                'ccfddl', 'sec-deadlines', 'se-deadlines', 'hf-ai-deadlines',
                'xr-hci-deadlines', 'ccfddl-acc', 'official_site', 'aggregator'
            ].map(s => [s, fe.formatSourceLabel(s)]);
            console.log(JSON.stringify({ fromNum, fromCsv, missing, labels }));
            """
        )
        self.assertEqual(data["fromNum"]["acceptance_rate_pct"], 23.4)
        self.assertEqual(data["fromNum"]["sources_matched"], ["ccfddl", "hf-ai-deadlines", "ccfddl-acc"])
        self.assertEqual(data["fromCsv"]["rebuttal_deadline"], "2027-06-15")
        self.assertEqual(data["fromCsv"]["acceptance_rate_pct"], 19.8)
        self.assertEqual(
            data["fromCsv"]["other_tracks"],
            [{"track_name": "Cycle 2", "submission_date": "2027-04-14", "url": None}],
        )
        self.assertIsNone(data["missing"]["acceptance_rate_pct"])
        self.assertEqual(data["missing"]["sources_matched"], [])
        self.assertEqual(data["missing"]["other_tracks"], [])
        self.assertEqual(
            dict(data["labels"]),
            {
                "ccfddl": "CCF-Deadlines",
                "sec-deadlines": "SEC-Deadlines",
                "se-deadlines": "SE-Deadlines",
                "hf-ai-deadlines": "HF AI-Deadlines",
                "xr-hci-deadlines": "XR-HCI",
                "ccfddl-acc": "CCF Accept Rates",
                "official_site": "Official Site",
                "aggregator": "Aggregator",
            },
        )


if __name__ == "__main__":
    unittest.main()
