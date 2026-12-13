import csv
import json
import os
import tempfile
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import update_db


class TestCcfddlParsingAndMatching(unittest.TestCase):
    def test_parse_ccfddl_edition_multicycle_future_and_past(self):
        conf_ed = {
            "year": 2027,
            "link": "https://example.org/2027",
            "timeline": [
                {
                    "comment": "Cycle 1",
                    "abstract_deadline": "2026-08-01 23:59:59",
                    "deadline": "2026-08-08 23:59:59",
                    "decision_deadline": "2026-11-01",
                },
                {
                    "comment": "Cycle 2",
                    "abstract_deadline": "2027-01-10 23:59:59",
                    "deadline": "2027-01-17 23:59:59",
                    "decision_deadline": "2027-04-15",
                },
                {
                    "comment": "Cycle 3",
                    "abstract_deadline": "2027-04-01",
                    "deadline": "2027-04-08",
                    "decision_deadline": "2027-07-01",
                },
            ],
        }
        # Today is between Cycle 1 and Cycle 2 -> Cycle 2 should be selected
        parsed = update_db.parse_ccfddl_edition(conf_ed, date(2026, 12, 12))
        self.assertEqual(parsed["abstract_deadline"], "2027-01-10")
        self.assertEqual(parsed["submission_deadline"], "2027-01-17")
        self.assertEqual(parsed["notification_date"], "2027-04-15")
        self.assertEqual(len(parsed["cycles"]), 3)

        # Today is after all cycles -> latest cycle (Cycle 3) should be selected
        parsed_past = update_db.parse_ccfddl_edition(conf_ed, date(2027, 9, 1))
        self.assertEqual(parsed_past["submission_deadline"], "2027-04-08")
        self.assertEqual(parsed_past["notification_date"], "2027-07-01")

    def test_parse_ccfddl_edition_merges_split_registration_submission(self):
        conf_ed = {
            "year": 2027,
            "timeline": [
                {
                    "comment": "Abstract Registration",
                    "deadline": "2027-02-01 23:59:59",
                },
                {
                    "comment": "Full Paper Submission",
                    "deadline": "2027-02-08 23:59:59",
                    "decision_deadline": "2027-05-01",
                },
                {
                    "comment": "Round 2 Abstract",
                    "deadline": "2027-06-01",
                },
                {
                    "comment": "Round 2 Paper Submission",
                    "deadline": "2027-06-25",  # 24 days > 14 -> should NOT merge
                },
            ],
        }
        parsed = update_db.parse_ccfddl_edition(conf_ed, date(2026, 12, 12))
        self.assertEqual(len(parsed["cycles"]), 3)
        self.assertEqual(parsed["cycles"][0]["name"], "Full Paper Submission")
        self.assertEqual(parsed["cycles"][0]["abstract_deadline"], "2027-02-01")
        self.assertEqual(parsed["cycles"][0]["submission_deadline"], "2027-02-08")
        self.assertEqual(parsed["cycles"][0]["notification_date"], "2027-05-01")
        # Unmerged pair remains separate
        self.assertEqual(parsed["cycles"][1]["name"], "Round 2 Abstract")
        self.assertEqual(parsed["cycles"][2]["name"], "Round 2 Paper Submission")
        self.assertIsNone(parsed["cycles"][2]["abstract_deadline"])

    def test_parse_ccfddl_edition_tbd_and_invalid_dates(self):
        conf_ed = {
            "year": 2027,
            "timeline": [
                {
                    "comment": "",
                    "abstract_deadline": "TBD",
                    "deadline": "not-a-date",
                    "decision_deadline": "2027-02-30",
                }
            ],
        }
        parsed = update_db.parse_ccfddl_edition(conf_ed, date(2026, 12, 12))
        self.assertEqual(parsed["cycles"], [])
        self.assertIsNone(parsed["abstract_deadline"])
        self.assertIsNone(parsed["submission_deadline"])
        self.assertIsNone(parsed["notification_date"])

    def test_is_ccf_match_valid(self):
        # Alias match even if short acronym
        self.assertTrue(update_db._is_ccf_match_valid("SP", "IEEE Symposium on Security and Privacy", {"description": "Something else"}))
        self.assertTrue(update_db._is_ccf_match_valid("ACMMM", "ACM Multimedia", {"description": "Multimedia"}))
        # ATC removed from CORE_TO_CCF_ALIASES while USENIX remains mapped to SIGOPS ATC
        self.assertNotIn("ATC", update_db.CORE_TO_CCF_ALIASES)
        self.assertEqual(update_db.CORE_TO_CCF_ALIASES.get("USENIX"), "SIGOPS ATC")
        # Whitelisted acronym passes
        self.assertTrue(update_db._is_ccf_match_valid("SIGGRAPH", "ACM SIG International Conference on Computer Graphics", {"description": "Graphics"}))
        # ICML passes when description overlaps and fails when unrelated
        self.assertTrue(update_db._is_ccf_match_valid("ICML", "International Conference on Machine Learning", {"description": "Machine Learning"}))
        self.assertFalse(update_db._is_ccf_match_valid("ICML", "International Conference on Machine Learning", {"description": "Unrelated"}))
        # SEC Edge Computing vs Security collision rejected
        self.assertFalse(
            update_db._is_ccf_match_valid(
                "SEC",
                "ACM/IEEE Symposium on Edge Computing",
                {"description": "IEEE Secure Development Conference"},
            )
        )
        # Short acronym collision rejection (only stopwords overlap)
        self.assertFalse(
            update_db._is_ccf_match_valid(
                "AI",
                "International Symposium on Artificial Intelligence",
                {"description": "International Symposium on Automotive Interfaces"},
            )
        )
        # Short acronym valid token overlap
        self.assertTrue(
            update_db._is_ccf_match_valid(
                "EC",
                "ACM Conference on Economics and Computation",
                {"description": "ACM Conference on Economics and Computation"},
            )
        )


class TestCcfddlSync(unittest.TestCase):
    def test_sync_with_ccfddl_done_extension_tbd_override_and_sanity(self):
        db = {
            "Acronym": {"acronym": "Acronym", "name": "Title", "status": "PENDING"},
            "CVPR": {
                "acronym": "CVPR",
                "name": "IEEE Conference on Computer Vision and Pattern Recognition",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "manual_override": False,
                "url": "N/A",
            },
            "ICML": {
                "acronym": "ICML",
                "name": "International Conference on Machine Learning",
                "target_year": 2027,
                "year": 2027,
                "status": "DONE",
                "submission_deadline": "2027-01-25",
                "manual_override": False,
                "url": "https://icml.cc/2027",
            },
            "AAAI": {
                "acronym": "AAAI",
                "name": "National Conference of the American Association for Artificial Intelligence",
                "target_year": 2027,
                "year": 2027,
                "status": "NOT_FOUND",
                "manual_override": False,
                "url": "N/A",
            },
            "OVR": {
                "acronym": "OVR",
                "name": "Overridden Conference",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "manual_override": True,
                "url": "N/A",
            },
            "SP": {
                "acronym": "SP",
                "name": "IEEE Symposium on Security and Privacy",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "manual_override": False,
                "url": "N/A",
            },
        }
        catalog = {
            "CVPR": {
                "title": "CVPR",
                "description": "Computer Vision and Pattern Recognition",
                "dblp": "conf/cvpr",
                "confs": [
                    {
                        "year": 2027,
                        "link": "https://cvpr.thecvf.com/Conferences/2027",
                        "timezone": "AoE",
                        "place": "Seattle, USA",
                        "date": "June 15-19, 2027",
                        "timeline": [
                            {
                                "comment": "Main",
                                # Abstract > submission -> sanity clears abstract; notification < submission -> sanity clears notification
                                "abstract_deadline": "2027-02-20",
                                "deadline": "2027-02-10",
                                "decision_deadline": "2027-01-05",
                            }
                        ],
                    }
                ],
            },
            "ICML": {
                "title": "ICML",
                "description": "International Conference on Machine Learning",
                "dblp": "conf/icml",
                "confs": [
                    {
                        "year": 2027,
                        "link": "https://icml.cc/Conferences/2027",
                        "timezone": "AoE",
                        "place": "Vienna, Austria",
                        "date": "July 2027",
                        "timeline": [
                            {
                                "comment": "Main",
                                "abstract_deadline": "2027-01-20",
                                "deadline": "2027-02-05",  # Extended from 2027-01-25
                                "decision_deadline": "2027-05-01",
                            }
                        ],
                    }
                ],
            },
            "AAAI": {
                "title": "AAAI",
                "description": "AAAI Conference on Artificial Intelligence",
                "dblp": "conf/aaai",
                "confs": [
                    {
                        "year": 2027,
                        "link": "https://aaai.org/conference/aaai/aaai-27/",
                        "place": "Singapore",
                        "date": "TBD",
                        "timeline": [{"deadline": "TBD"}],
                    }
                ],
            },
            "OVR": {
                "title": "OVR",
                "description": "Overridden Conference",
                "confs": [
                    {
                        "year": 2027,
                        "link": "https://ovr.org/2027",
                        "timeline": [{"deadline": "2027-03-01"}],
                    }
                ],
            },
            "S&P": {
                "title": "S&P",
                "description": "IEEE Symposium on Security and Privacy",
                "dblp": "conf/sp",
                "confs": [
                    {
                        "year": 2026,
                        "link": "https://sp2026.ieee-security.org",
                        "timeline": [{"deadline": "2026-10-01"}],
                    },
                    {
                        "year": 2027,
                        "link": "https://sp2027.ieee-security.org",
                        "place": "San Francisco, USA",
                        "date": "May 2027",
                        "timeline": [{"deadline": "2027-04-01"}],
                    },
                ],
            },
        }
        # Set SP target_year=2026 (past deadline) so it advances to 2027
        db["SP"]["target_year"] = 2026
        db["SP"]["year"] = 2026

        synced = update_db.sync_with_ccfddl(db, catalog, today=date(2026, 12, 12))
        self.assertEqual(synced, 4)

        # CVPR: DONE + chronological sanity
        self.assertEqual(db["CVPR"]["status"], "DONE")
        self.assertEqual(db["CVPR"]["status_detail"], "Success (CCF-Deadlines)")
        self.assertEqual(db["CVPR"]["confidence_score"], 10)
        self.assertEqual(db["CVPR"]["location"], "Seattle, USA")
        self.assertEqual(db["CVPR"]["dblp_id"], "conf/cvpr")
        self.assertEqual(db["CVPR"]["data_source"], "ccfddl")
        self.assertIn("ccfddl", db["CVPR"]["sources_matched"])
        self.assertIsNone(db["CVPR"]["abstract_deadline"])
        self.assertEqual(db["CVPR"]["submission_deadline"], "2027-02-10")
        self.assertIsNone(db["CVPR"]["notification_date"])

        # ICML: Extended deadline detected
        self.assertTrue(db["ICML"]["extended_deadline"])
        self.assertEqual(db["ICML"]["submission_deadline"], "2027-02-05")

        # AAAI: TBD -> INCOMPLETE (empty cycles filtered out)
        self.assertEqual(db["AAAI"]["status"], "INCOMPLETE")
        self.assertEqual(db["AAAI"]["status_detail"], "Site Found (Dates TBD - CCF-Deadlines)")
        self.assertEqual(db["AAAI"]["url"], "https://aaai.org/conference/aaai/aaai-27/")
        self.assertEqual(db["AAAI"]["cycles"], [])
        self.assertFalse(db["AAAI"]["has_multiple_cycles"])

        # OVR: manual_override skipped
        self.assertEqual(db["OVR"]["status"], "PENDING")

        # SP: alias match + target_year+1 rollover
        self.assertEqual(db["SP"]["target_year"], 2027)
        self.assertEqual(db["SP"]["year"], 2027)
        self.assertEqual(db["SP"]["status"], "DONE")
        self.assertEqual(db["SP"]["dblp_id"], "conf/sp")

    def test_fetch_ccfddl_catalog_utf8_bytes_with_smart_quotes(self):
        yaml_bytes = "- title: AAAI\n  confs:\n    - year: 2027\n      place: Xiong\u2019an, China\n".encode("utf-8")
        mock_resp = MagicMock(status_code=200, content=yaml_bytes)
        mock_resp.encoding = "ISO-8859-1"
        with patch("update_db.requests.get", return_value=mock_resp):
            cat = update_db.fetch_ccfddl_catalog()
        self.assertIn("AAAI", cat)
        self.assertEqual(cat["AAAI"]["confs"][0]["place"], "Xiong\u2019an, China")

    def test_sync_with_ccfddl_biennial_inference_and_rebuttal(self):
        db = {
            "BIEN": {
                "acronym": "BIEN",
                "name": "Biennial Systems Conference",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "manual_override": False,
            },
            "REBCONF": {
                "acronym": "REBCONF",
                "name": "Rebuttal Systems Conference",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "manual_override": False,
            },
        }
        catalog = {
            "BIEN": {
                "title": "BIEN",
                "description": "Biennial Systems Conference",
                "confs": [
                    {"year": 2022, "link": "https://bien.org/2022", "timeline": [{"deadline": "2022-03-01"}]},
                    {"year": 2024, "link": "https://bien.org/2024", "timeline": [{"deadline": "2024-03-01"}]},
                    {"year": 2026, "link": "https://bien.org/2026", "timeline": [{"deadline": "2026-03-01"}]},
                ],
            },
            "REBCONF": {
                "title": "REBCONF",
                "description": "Rebuttal Systems Conference",
                "confs": [
                    {
                        "year": 2027,
                        "link": "https://rebconf.org/2027",
                        "timeline": [
                            {
                                "comment": "Main",
                                "abstract_deadline": "2027-01-10",
                                "deadline": "2027-01-17",
                                "rebuttal_deadline": "2027-03-10",
                                "decision_deadline": "2027-04-15",
                            }
                        ],
                    }
                ],
            },
        }
        synced = update_db.sync_with_ccfddl(db, catalog, today=date(2026, 12, 12))
        self.assertEqual(synced, 2)
        self.assertEqual(db["BIEN"]["status"], "BIENNIAL")
        self.assertEqual(db["BIEN"]["target_year"], 2028)
        self.assertEqual(db["BIEN"]["year"], 2028)
        self.assertEqual(db["BIEN"]["status_detail"], "Biennial edition (Next: 2028)")
        self.assertIn("ccfddl", db["BIEN"]["sources_matched"])

        self.assertEqual(db["REBCONF"]["status"], "DONE")
        self.assertEqual(db["REBCONF"]["rebuttal_deadline"], "2027-03-10")
        self.assertIn("ccfddl", db["REBCONF"]["sources_matched"])


class TestRolloverAndPersistence(unittest.TestCase):
    def test_process_yearly_rollover_resets_edition_and_preserves_persistent(self):
        db = {
            "DONECONF": {
                "acronym": "DONECONF",
                "status": "DONE",
                "target_year": 2026,
                "year": 2026,
                "manual_override": False,
                "url": "https://conf.org",
                "topics": "AI, ML",
                "short_description": "A top AI conference",
                "dblp_id": "conf/done",
                "review_mode": "double-blind",
                "page_limit": "8 pages",
                "portal": "OpenReview",
                "abstract_deadline": "2025-10-01",
                "submission_deadline": "2025-10-08",
                "rebuttal_deadline": "2025-12-01",
                "notification_date": "2026-01-15",
                "acceptance_rate": "21.0% (210/1000, 2025)",
                "acceptance_rate_pct": 21.0,
                "other_tracks": [{"track_name": "Industry", "submission_date": "2025-11-01", "url": None}],
                "location": "Paris, France",
                "conference_dates": "May 2026",
                "cfp_url": "https://conf.org/2026/cfp",
                "cycles": [{"name": "Main", "abstract_deadline": None, "submission_deadline": "2025-10-08", "notification_date": "2026-01-15"}],
                "has_multiple_cycles": True,
                "data_source": "ccfddl",
            },
            "MISSEDCONF": {
                "acronym": "MISSEDCONF",
                "status": "NOT_FOUND",
                "target_year": 2025,
                "year": 2025,
                "manual_override": False,
                "url": "https://missed.org",
                "dblp_id": "conf/missed",
                "location": "Old City",
                "conference_dates": "Old Date",
                "cfp_url": "https://missed.org/cfp",
                "cycles": [{"name": "R1", "abstract_deadline": None, "submission_deadline": None, "notification_date": None}],
                "has_multiple_cycles": False,
                "data_source": "aggregator",
            },
        }
        update_db.process_yearly_rollover(db)

        for key in ("DONECONF", "MISSEDCONF"):
            e = db[key]
            self.assertEqual(e["status"], "PENDING")
            self.assertIsNone(e["location"])
            self.assertIsNone(e["conference_dates"])
            self.assertIsNone(e["cfp_url"])
            self.assertEqual(e["cycles"], [])
            self.assertFalse(e["has_multiple_cycles"])
            self.assertIsNone(e["data_source"])
            self.assertIsNone(e["submission_deadline"])
            self.assertIsNone(e["rebuttal_deadline"])
            self.assertEqual(e["other_tracks"], "N/A")

        self.assertEqual(db["DONECONF"]["target_year"], 2027)
        self.assertEqual(db["DONECONF"]["url"], "https://conf.org")
        self.assertEqual(db["DONECONF"]["topics"], "AI, ML")
        self.assertEqual(db["DONECONF"]["dblp_id"], "conf/done")
        self.assertEqual(db["DONECONF"]["acceptance_rate"], "21.0% (210/1000, 2025)")
        self.assertEqual(db["DONECONF"]["acceptance_rate_pct"], 21.0)
        self.assertEqual(db["DONECONF"]["review_mode"], "double-blind")
        self.assertEqual(db["DONECONF"]["page_limit"], "8 pages")
        self.assertEqual(db["DONECONF"]["portal"], "OpenReview")

    def test_save_database_22_columns_and_filters_acronym_header(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "db.json")
            csv_path = os.path.join(tmpdir, "out.csv")
            tracks_list = [{"track_name": "TEST-SEIP", "submission_date": "2027-02-01", "url": "https://test.org/seip"}]
            db = {
                "Acronym": {"acronym": "Acronym", "name": "Title", "rank": "Rank"},
                "TEST": {
                    "acronym": "TEST",
                    "target_year": 2027,
                    "year": 2027,
                    "name": "Test Conf",
                    "rank": "A*",
                    "url": "https://test.org/2027",
                    "abstract_deadline": "2027-01-01",
                    "submission_deadline": "2027-01-08",
                    "rebuttal_deadline": "2027-02-20",
                    "notification_date": "2027-04-01",
                    "acceptance_rate": "23.4% (3032/12957, 2025)",
                    "acceptance_rate_pct": 23.4,
                    "timezone": "AoE",
                    "topics": "Systems",
                    "short_description": "Test description",
                    "other_tracks": tracks_list,
                    "confidence_score": 10,
                    "status": "DONE",
                    "status_detail": "Success (CCF-Deadlines)",
                    "location": "Tokyo, Japan",
                    "conference_dates": "Aug 10-14, 2027",
                    "cfp_url": "https://test.org/2027/cfp",
                    "review_mode": "double-blind",
                    "page_limit": "10 pages",
                    "portal": "HotCRP",
                    "extended_deadline": True,
                    "last_checked": "2026-12-12",
                },
            }
            with patch.object(update_db, "DB_JSON_PATH", db_path), patch.object(update_db, "OUTPUT_CSV_PATH", csv_path):
                update_db.save_database(db)

            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                rows = list(csv.reader(f))

            expected_header = [
                "Acronym", "Year", "Name", "Rank", "URL",
                "Abstract Deadline", "Submission Deadline", "Notification Date",
                "Timezone", "Topics", "Short Description", "Other Tracks",
                "Confidence Score", "Status", "Location", "Conference Dates",
                "CFP URL", "Submission Mode", "Extended", "Last Checked",
                "Rebuttal Deadline", "Acceptance Rate",
            ]
            self.assertEqual(rows[0], expected_header)
            self.assertEqual(len(rows), 2)  # "Acronym" filtered out
            self.assertEqual(rows[1][0], "TEST")
            self.assertEqual(json.loads(rows[1][11]), tracks_list)
            self.assertEqual(rows[1][14], "Tokyo, Japan")
            self.assertEqual(rows[1][15], "Aug 10-14, 2027")
            self.assertEqual(rows[1][16], "https://test.org/2027/cfp")
            self.assertEqual(rows[1][17], "double-blind | 10 pages | HotCRP")
            self.assertEqual(rows[1][18], "Yes")
            self.assertEqual(rows[1][19], "2026-12-12")
            self.assertEqual(rows[1][20], "2027-02-20")
            self.assertEqual(rows[1][21], "23.4% (3032/12957, 2025)")

    def test_main_transient_api_error_preserves_db_and_writes_summary(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "db.json")
            csv_path = os.path.join(tmpdir, "out.csv")
            core_path = os.path.join(tmpdir, "core.csv")
            summary_path = os.path.join(tmpdir, ".pipeline_run_summary.json")

            with open(core_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["ID", "Title", "Acronym", "Source", "Rank"])
                writer.writerow(["1", "Test Conference", "TEST", "ICORE2026", "A"])

            initial_db = {
                "TEST": {
                    "acronym": "TEST",
                    "name": "Test Conference",
                    "rank": "A",
                    "target_year": 2027,
                    "year": 2027,
                    "status": "INCOMPLETE",
                    "status_detail": "Previous partial info",
                    "last_checked": "2026-10-01",
                    "url": "https://test.org/2027",
                    "location": "Berlin, Germany",
                    "dblp_id": "conf/test",
                    "review_mode": "double-blind",
                    "manual_override": False,
                }
            }
            with open(db_path, "w", encoding="utf-8") as f:
                json.dump(initial_db, f)

            with patch.object(update_db, "DB_JSON_PATH", db_path), \
                 patch.object(update_db, "OUTPUT_CSV_PATH", csv_path), \
                 patch.object(update_db, "CORE_CSV_PATH", core_path), \
                 patch.object(update_db, "SUMMARY_JSON_PATH", summary_path), \
                 patch.object(update_db, "load_config", return_value={"gemini_api_key": "dummy", "model_id": "gemma-4-31b-it"}), \
                 patch.object(update_db, "fetch_ccfddl_catalog", return_value={}), \
                 patch("sources_sync.http_get_bytes", return_value=None), \
                 patch.object(update_db, "extract_dates_cascade", side_effect=update_db.TransientAPIError("HTTP 503")), \
                 patch.object(update_db, "api_calls_count", 0), \
                 patch.object(update_db, "consecutive_api_failures", 0), \
                 patch("time.sleep", return_value=None):
                update_db.main()

            with open(db_path, "r", encoding="utf-8") as f:
                saved_db = json.load(f)
            self.assertEqual(saved_db["TEST"]["status"], "INCOMPLETE")
            self.assertEqual(saved_db["TEST"]["url"], "https://test.org/2027")
            self.assertEqual(saved_db["TEST"]["location"], "Berlin, Germany")
            self.assertEqual(saved_db["TEST"]["dblp_id"], "conf/test")

            with open(summary_path, "r", encoding="utf-8") as f:
                summary = json.load(f)
            for k in (
                "timestamp",
                "processed_count",
                "ccfddl_synced",
                "sources_telemetry",
                "api_calls_count",
                "consecutive_api_failures",
                "circuit_breaker_triggered",
                "done_count",
            ):
                self.assertIn(k, summary)
            self.assertEqual(summary["processed_count"], 1)
            self.assertIn("model_calls_count", summary)

    def test_model_fallback_to_gemma_4_26b_on_primary_503(self):
        self.assertEqual(update_db.MAX_API_CALLS_HARD_LIMIT, 10000)
        self.assertEqual(update_db.KILL_SWITCH_THRESHOLD, 9500)
        self.assertIn("gemma-4-26b-a4b-it", update_db.DEFAULT_FALLBACK_MODELS)

        resp_503 = MagicMock(status_code=503, text="UNAVAILABLE")
        resp_200 = MagicMock(status_code=200)
        resp_200.json.return_value = {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

        called_urls = []
        def fake_post(url, **kwargs):
            called_urls.append(url)
            if "gemma-4-31b-it" in url:
                return resp_503
            return resp_200

        with patch("update_db.requests.post", side_effect=fake_post), \
             patch("update_db.time.sleep", return_value=None), \
             patch.object(update_db, "api_calls_count", 0), \
             patch.object(update_db, "consecutive_api_failures", 3), \
             patch.object(update_db, "model_calls_count", {}):
            res = update_db.make_grounded_gemini_api_call(
                {"contents": []},
                "dummy_key",
                "gemma-4-31b-it",
                max_retries=2,
                fallback_models=["gemma-4-26b-a4b-it"],
            )
            self.assertEqual(res["candidates"][0]["content"]["parts"][0]["text"], "ok")
            self.assertEqual(update_db.consecutive_api_failures, 0)
            self.assertEqual(update_db.model_calls_count.get("gemma-4-26b-a4b-it"), 1)
            self.assertEqual(sum("gemma-4-31b-it" in u for u in called_urls), 2)
            self.assertEqual(sum("gemma-4-26b-a4b-it" in u for u in called_urls), 1)

    def test_model_fallback_exhausted_raises_transient_error(self):
        resp_503 = MagicMock(status_code=503, text="UNAVAILABLE")
        with patch("update_db.requests.post", return_value=resp_503), \
             patch("update_db.time.sleep", return_value=None), \
             patch.object(update_db, "api_calls_count", 0), \
             patch.object(update_db, "consecutive_api_failures", 0), \
             patch.object(update_db, "model_calls_count", {}):
            with self.assertRaises(update_db.TransientAPIError):
                update_db.make_grounded_gemini_api_call(
                    {"contents": []},
                    "dummy_key",
                    "gemma-4-31b-it",
                    max_retries=2,
                    fallback_models=["gemma-4-26b-a4b-it"],
                )
            self.assertEqual(update_db.consecutive_api_failures, 1)

    def test_timeout_fails_over_without_retrying_slow_model_and_fast_route_splits_quota(self):
        import requests
        resp_200 = MagicMock(status_code=200)
        resp_200.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "{}"}]}}],
            "usageMetadata": {"totalTokenCount": 1200},
        }
        called_urls = []
        def fake_post(url, **kwargs):
            called_urls.append(url)
            if "gemma-4-31b-it" in url:
                raise requests.exceptions.ReadTimeout("31b slow")
            return resp_200

        with patch("update_db.requests.post", side_effect=fake_post), \
             patch("update_db.time.sleep", return_value=None), \
             patch.object(update_db, "api_calls_count", 0), \
             patch.object(update_db, "consecutive_api_failures", 0), \
             patch.object(update_db, "model_calls_count", {}), \
             patch.object(update_db, "model_tokens_count", {}), \
             patch.object(update_db, "_model_request_timestamps", {}), \
             patch.object(update_db, "_model_token_window", {}), \
             patch.object(update_db, "_model_consecutive_failures", {}), \
             patch.object(update_db, "_model_cooldown_until", {}):
            # 1. Timeout on 31b should NOT retry 31b (only 1 call to 31b, then 1 call to 26b)
            update_db.make_grounded_gemini_api_call(
                {"contents": []}, "key", "gemma-4-31b-it", max_retries=2, fallback_models=["gemma-4-26b-a4b-it"]
            )
            self.assertEqual(sum("gemma-4-31b-it" in u for u in called_urls), 1)
            self.assertEqual(sum("gemma-4-26b-a4b-it" in u for u in called_urls), 1)
            self.assertEqual(update_db.model_tokens_count.get("gemma-4-26b-a4b-it"), 1200)

            # 2. prefer_fast_model=True should route directly to 26b first (0 extra calls to 31b)
            called_urls.clear()
            update_db.make_grounded_gemini_api_call(
                {"contents": []}, "key", "gemma-4-31b-it", max_retries=2,
                fallback_models=["gemma-4-26b-a4b-it"], prefer_fast_model=True
            )
            self.assertEqual(len(called_urls), 1)
            self.assertIn("gemma-4-26b-a4b-it", called_urls[0])

    def test_select_batch_prioritizes_A_then_Astar_then_B_then_C_then_other(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            core_path = os.path.join(tmpdir, "core.csv")
            with open(core_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["ID", "Title", "Acronym", "Source", "Rank"])
                writer.writerow(["1", "Nat Conf", "NATC", "ICORE2026", "National: USA"])
                writer.writerow(["2", "C Conf", "CCONF", "ICORE2026", "C"])
                writer.writerow(["3", "AStar Conf", "ASTAR", "ICORE2026", "A*"])
                writer.writerow(["4", "B Conf", "BCONF", "ICORE2026", "B"])
                writer.writerow(["5", "A Conf", "ACONF", "ICORE2026", "A"])

            db = {}
            batch = update_db.select_batch_to_process(db, core_path, max_batch=10)
            ordered_ranks = [item[0]["rank"] for item in batch]
            self.assertEqual(ordered_ranks, ["A", "A*", "B", "C", "National: USA"])


if __name__ == "__main__":
    unittest.main()
