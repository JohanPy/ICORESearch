import csv
import io
import json
import os
import tarfile
import tempfile
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import requests

import sources_sync
import update_db


def _make_tar_gz(files_dict):
    """Build an in-memory .tar.gz archive from {archive_path: bytes_or_str}."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for path, content in files_dict.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            info = tarfile.TarInfo(name=path)
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


class TestUtilitiesAndMatching(unittest.TestCase):
    def test_safe_load_yaml_bytes_tabs_control_chars_and_smart_quotes(self):
        raw = (
            "- title: TEST\n"
            "\tplace: Xiong\u2019an\x07, China\n"
            "\tcomment: \u201cFirm deadline\u201d\n"
        ).encode("utf-8")
        parsed = sources_sync.safe_load_yaml_bytes(raw)
        self.assertIsInstance(parsed, list)
        self.assertEqual(parsed[0]["title"], "TEST")
        self.assertEqual(parsed[0]["place"], "Xiong\u2019an, China")
        self.assertEqual(parsed[0]["comment"], "\u201cFirm deadline\u201d")

        # Empty or corrupt YAML returns None without raising
        self.assertIsNone(sources_sync.safe_load_yaml_bytes(b""))
        self.assertIsNone(sources_sync.safe_load_yaml_bytes(b":::\n  - [unclosed"))

    def test_is_conference_match_valid_collisions_and_accepts(self):
        # Reject collisions
        self.assertFalse(
            sources_sync.is_conference_match_valid(
                "ATC",
                "International Conference on Advanced and Trusted Computing",
                "USENIX Annual Technical Conference",
            )
        )
        self.assertFalse(
            sources_sync.is_conference_match_valid(
                "SEC",
                "ACM/IEEE Symposium on Edge Computing",
                "IEEE Secure Development Conference",
            )
        )
        self.assertFalse(
            sources_sync.is_conference_match_valid(
                "FSE",
                "ACM International Conference on the Foundations of Software Engineering",
                "IACR Transactions on Symmetric Cryptology",
            )
        )
        self.assertFalse(
            sources_sync.is_conference_match_valid(
                "C&C",
                "Creativity and Cognition",
                "International Conference on Cryptology and Coding",
            )
        )
        self.assertFalse(
            sources_sync.is_conference_match_valid(
                "SAC",
                "ACM Symposium on Applied Computing",
                "Selected Areas in Cryptography",
            )
        )

        # Accept valid stem matches, whitelist, and core_id
        self.assertTrue(
            sources_sync.is_conference_match_valid(
                "EuroCrypt",
                "International Conference on the Theory and Application of Cryptographic Techniques",
                "Annual International Conference on the Theory and Applications of Cryptography",
            )
        )
        self.assertTrue(
            sources_sync.is_conference_match_valid(
                "SIGGRAPH",
                "ACM SIG International Conference on Computer Graphics and Interactive Techniques",
                "Computer Graphics",
            )
        )
        self.assertTrue(
            sources_sync.is_conference_match_valid(
                "Interspeech",
                "Interspeech (combined EuroSpeech and ICSLP in 2000)",
                "Speech Communication",
            )
        )
        self.assertTrue(
            sources_sync.is_conference_match_valid(
                "EuroSys",
                "Eurosys Conference",
                "European Conference on Computer Systems",
            )
        )
        self.assertTrue(
            sources_sync.is_conference_match_valid(
                "FSE",
                "ACM International Conference on the Foundations of Software Engineering",
                "Completely Different Text",
                matched_by_core_id=True,
            )
        )

    def test_chronological_sanity(self):
        abs_d, sub_d, reb_d, notif_d = sources_sync._apply_full_chronological_sanity(
            "2027-02-10", "2027-02-01", "2027-01-20", "2027-01-15"
        )
        self.assertIsNone(abs_d)
        self.assertEqual(sub_d, "2027-02-01")
        self.assertIsNone(reb_d)
        self.assertIsNone(notif_d)

        # Rebuttal after notification gets cleared
        abs_d, sub_d, reb_d, notif_d = sources_sync._apply_full_chronological_sanity(
            "2027-01-10", "2027-01-20", "2027-05-10", "2027-04-01"
        )
        self.assertEqual(abs_d, "2027-01-10")
        self.assertEqual(sub_d, "2027-01-20")
        self.assertIsNone(reb_d)
        self.assertEqual(notif_d, "2027-04-01")


class TestIndividualAdapters(unittest.TestCase):
    def test_sec_deadlines_adapter(self):
        db = {
            "SP": {
                "acronym": "SP",
                "name": "IEEE Symposium on Security and Privacy",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "manual_override": False,
            },
            "SEC": {
                "acronym": "SEC",
                "name": "ACM/IEEE Symposium on Edge Computing",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "manual_override": False,
            },
        }
        sec_yaml = (
            "- name: S&P (Cycle 1)\n"
            "  year: 2027\n"
            "  link: https://sp2027.ieee-security.org/\n"
            "  deadline:\n"
            "    - '2026-08-01 23:59:59'\n"
            "    - '2027-01-15 23:59:59'\n"
            "  abstract_deadline:\n"
            "    - '2026-07-25 23:59:59'\n"
            "    - '2027-01-08 23:59:59'\n"
            "  place: San Francisco, CA\n"
            "  date: May 17-21\n"
            "  comment: Deadlines are AoE\n"
            "  dblp: https://dblp.org/db/conf/sp/\n"
            "- name: SEC\n"
            "  year: 2027\n"
            "  description: IEEE Secure Development Conference\n"
            "  link: https://secdev.ieee.org/2027\n"
            "  deadline: '2027-03-01'\n"
        ).encode("utf-8")

        cnt, ok, keys = sources_sync.sync_sec_deadlines_adapter(
            db, date(2026, 12, 12), raw_bytes=sec_yaml
        )
        self.assertTrue(ok)
        self.assertEqual(cnt, 1)
        self.assertEqual(keys, {"SP"})

        self.assertEqual(db["SP"]["status"], "DONE")
        self.assertEqual(db["SP"]["status_detail"], "Success (SEC-Deadlines)")
        self.assertEqual(db["SP"]["abstract_deadline"], "2027-01-08")
        self.assertEqual(db["SP"]["submission_deadline"], "2027-01-15")
        self.assertEqual(len(db["SP"]["cycles"]), 2)
        self.assertTrue(db["SP"]["has_multiple_cycles"])
        self.assertEqual(db["SP"]["dblp_id"], "sp")
        self.assertEqual(db["SP"]["timezone"], "AoE")
        self.assertEqual(db["SP"]["conference_dates"], "May 17-21, 2027")
        self.assertIn("sec-deadlines", db["SP"]["sources_matched"])

        # SEC collision was rejected
        self.assertEqual(db["SEC"]["status"], "PENDING")

    def test_se_deadlines_adapter_multitrack_and_note_abstract(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            core_csv = os.path.join(tmpdir, "CORE.csv")
            with open(core_csv, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["ID", "Title", "Acronym", "Source", "Rank"])
                w.writerow(["1209", "International Conference on Software Engineering", "ICSE", "ICORE2026", "A*"])
                w.writerow(["1022", "Evaluation and Assessment in Software Engineering", "EASE", "ICORE2026", "A"])

            core_id_map = sources_sync.load_core_id_map(core_csv)
            self.assertEqual(core_id_map["1209"], "ICSE")

            db = {
                "ICSE": {
                    "acronym": "ICSE",
                    "name": "International Conference on Software Engineering",
                    "target_year": 2027,
                    "year": 2027,
                    "status": "DONE",
                    "url": "https://conf.researchr.org/home/icse-2027",
                    "submission_deadline": "2026-09-01",
                    "abstract_deadline": None,
                    "other_tracks": "N/A",
                    "sources_matched": ["ccfddl"],
                    "manual_override": False,
                },
                "EASE": {
                    "acronym": "EASE",
                    "name": "Evaluation and Assessment in Software Engineering",
                    "target_year": 2027,
                    "year": 2027,
                    "status": "PENDING",
                    "manual_override": False,
                },
            }

            rankings_yml = (
                "- name: ICSE\n"
                "  core_id: 1209\n"
                "- name: EASE\n"
                "  core_id: 1022\n"
            ).encode("utf-8")

            confs_yml = (
                "- name: ICSE\n"
                "  year: 2027\n"
                "  link: https://conf.researchr.org/home/icse-2027\n"
                "  deadline:\n"
                "    - '2026-09-01'\n"
                "  note: 'Abstract registration deadline on August 24, 2026. All times AoE.'\n"
                "- name: ICSE-SEIP\n"
                "  year: 2027\n"
                "  link: https://conf.researchr.org/track/icse-2027/seip\n"
                "  deadline: '2026-10-15'\n"
                "- name: ICSE-SEIP\n"
                "  year: 2026\n"
                "  link: https://conf.researchr.org/track/icse-2026/seip\n"
                "  deadline: '2025-10-15'\n"
                "- name: EASE\n"
                "  year: 2027\n"
                "  link: https://ease2027.org\n"
                "  deadline: '2027-01-20'\n"
                "  place: Gothenburg, Sweden\n"
                "  date: June 15-18\n"
                "- name: EASE-PV\n"
                "  year: 2027\n"
                "  link: https://ease2027.org/pv\n"
                "  deadline: '2027-02-10'\n"
            ).encode("utf-8")

            cnt, ok, keys = sources_sync.sync_se_deadlines_adapter(
                db, core_id_map, date(2026, 8, 1), confs_bytes=confs_yml, rankings_bytes=rankings_yml
            )
            self.assertTrue(ok)
            self.assertEqual(cnt, 2)
            self.assertEqual(keys, {"ICSE", "EASE"})

            # ICSE was already DONE: submission_deadline preserved, abstract enriched from note, SEIP folded
            self.assertEqual(db["ICSE"]["submission_deadline"], "2026-09-01")
            self.assertEqual(db["ICSE"]["abstract_deadline"], "2026-08-24")
            self.assertEqual(db["ICSE"]["timezone"], "AoE")
            self.assertIsInstance(db["ICSE"]["other_tracks"], list)
            self.assertEqual(len(db["ICSE"]["other_tracks"]), 1)
            self.assertEqual(db["ICSE"]["other_tracks"][0]["track_name"], "ICSE-SEIP")
            self.assertEqual(db["ICSE"]["other_tracks"][0]["submission_date"], "2026-10-15")
            self.assertIn("se-deadlines", db["ICSE"]["sources_matched"])

            # Running a second time must NOT duplicate identical track
            sources_sync.sync_se_deadlines_adapter(
                db, core_id_map, date(2026, 8, 1), confs_bytes=confs_yml, rankings_bytes=rankings_yml
            )
            self.assertEqual(len(db["ICSE"]["other_tracks"]), 1)

            # EASE promoted to DONE and EASE-PV folded
            self.assertEqual(db["EASE"]["status"], "DONE")
            self.assertEqual(db["EASE"]["submission_deadline"], "2027-01-20")
            self.assertEqual(db["EASE"]["other_tracks"][0]["track_name"], "EASE-PV")

    def test_hf_ai_deadlines_tarball_and_cross_enrichment(self):
        db = {
            "ICLR": {
                "acronym": "ICLR",
                "name": "International Conference on Learning Representations",
                "target_year": 2027,
                "year": 2027,
                "status": "DONE",
                "url": "https://iclr.cc/Conferences/2027",
                "submission_deadline": "2026-10-01",
                "rebuttal_deadline": None,
                "topics": "N/A",
                "sources_matched": ["ccfddl"],
                "manual_override": False,
            },
            "ACMMM": {
                "acronym": "ACMMM",
                "name": "ACM Multimedia",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "topics": "N/A",
                "manual_override": False,
            },
        }
        iclr_yml = (
            "- title: ICLR\n"
            "  full_name: International Conference on Learning Representations\n"
            "  year: 2027\n"
            "  link: https://iclr.cc/other\n"
            "  city: Singapore\n"
            "  country: Singapore\n"
            "  start: 2027-04-24\n"
            "  end: 2027-04-28\n"
            "  tags: [deep-learning, representation-learning]\n"
            "  deadlines:\n"
            "    - type: abstract\n"
            "      date: '2026-09-24 23:59:59'\n"
            "    - type: submission\n"
            "      date: '2026-10-05 23:59:59'\n"
            "    - type: rebuttal_start\n"
            "      date: '2026-11-18 23:59:59'\n"
            "    - type: notification\n"
            "      date: '2027-01-20 23:59:59'\n"
            "    - type: notification\n"
            "      date: '2027-01-25 23:59:59'\n"
        )
        acmmm_yml = (
            "title: ACM MM\n"
            "year: 2027\n"
            "link: https://2027.acmmm.org\n"
            "city: Ottawa\n"
            "country: Canada\n"
            "date: October 2027\n"
            "timezone: AoE\n"
            "tags: [multimedia, vision]\n"
            "deadlines:\n"
            "  - type: paper\n"
            "    date: '2027-04-10 23:59:59'\n"
            "  - type: rebuttal\n"
            "    date: '2027-06-05 23:59:59'\n"
            "  - type: notification\n"
            "    date: '2027-07-01 23:59:59'\n"
        )
        tar_bytes = _make_tar_gz({
            "ai-deadlines-main/src/data/conferences/iclr.yml": iclr_yml,
            "ai-deadlines-main/src/data/conferences/acmmm.yaml": acmmm_yml,
        })

        cnt, ok, keys = sources_sync.sync_hf_ai_deadlines_adapter(
            db, date(2026, 8, 1), tar_bytes=tar_bytes
        )
        self.assertTrue(ok)
        self.assertEqual(cnt, 2)
        self.assertEqual(keys, {"ICLR", "ACMMM"})

        # ICLR already DONE: keep original submission_deadline & url, enrich rebuttal, latest notif, location, topics
        self.assertEqual(db["ICLR"]["submission_deadline"], "2026-10-01")
        self.assertEqual(db["ICLR"]["url"], "https://iclr.cc/Conferences/2027")
        self.assertEqual(db["ICLR"]["abstract_deadline"], "2026-09-24")
        self.assertEqual(db["ICLR"]["rebuttal_deadline"], "2026-11-18")
        self.assertEqual(db["ICLR"]["notification_date"], "2027-01-25")
        self.assertEqual(db["ICLR"]["location"], "Singapore, Singapore")
        self.assertEqual(db["ICLR"]["conference_dates"], "2027-04-24 to 2027-04-28")
        self.assertEqual(db["ICLR"]["topics"], "deep-learning, representation-learning")
        self.assertIn("hf-ai-deadlines", db["ICLR"]["sources_matched"])

        # ACMMM promoted via alias
        self.assertEqual(db["ACMMM"]["status"], "DONE")
        self.assertEqual(db["ACMMM"]["submission_deadline"], "2027-04-10")
        self.assertEqual(db["ACMMM"]["rebuttal_deadline"], "2027-06-05")
        self.assertEqual(db["ACMMM"]["location"], "Ottawa, Canada")

    def test_xr_hci_deadlines_rejects_forecast_and_enriches_metadata(self):
        db = {
            "VR": {
                "acronym": "VR",
                "name": "IEEE Conference on Virtual Reality and 3D User Interfaces",
                "target_year": 2027,
                "year": 2027,
                "status": "PENDING",
                "url": "N/A",
                "topics": "N/A",
                "short_description": "N/A",
                "submission_deadline": None,
                "manual_override": False,
            },
            "SUI": {
                "acronym": "SUI",
                "name": "ACM Symposium on Spatial User Interaction",
                "target_year": 2027,
                "year": 2027,
                "status": "NOT_FOUND",
                "url": "N/A",
                "manual_override": False,
            },
        }
        xr_json = json.dumps({
            "families": [
                {
                    "acronym": "IEEE VR",
                    "name": "IEEE Conference on Virtual Reality and 3D User Interfaces",
                    "url": "https://ieeevr.org/",
                    "why": "Premier venue for virtual reality and 3D interaction.",
                    "topics": ["virtual reality", "3D UI"],
                    "cadence_years": 1,
                    "history": [
                        {"year": 2027, "source": "https://ieeevr.org/2027/"}
                    ],
                    "forecast": {"submission_deadline": "2027-01-15"},
                },
                {
                    "acronym": "SUI",
                    "name": "ACM Symposium on Spatial User Interaction",
                    "url": "https://sui.acm.org/",
                    "why": "Spatial user interaction research.",
                    "cadence_years": 2,
                    "history": [
                        {"year": 2026, "source": "https://sui.acm.org/2026/"}
                    ],
                    "forecast": {"submission_deadline": "2027-06-01"},
                },
            ]
        }).encode("utf-8")

        cnt, ok, keys = sources_sync.sync_xr_hci_deadlines_adapter(
            db, date(2026, 12, 12), raw_bytes=xr_json
        )
        self.assertTrue(ok)
        self.assertEqual(cnt, 2)
        self.assertEqual(keys, {"VR", "SUI"})

        # Forecast dates NEVER imported; metadata enriched
        self.assertIsNone(db["VR"]["submission_deadline"])
        self.assertEqual(db["VR"]["status"], "PENDING")
        self.assertEqual(db["VR"]["url"], "https://ieeevr.org/2027/")
        self.assertEqual(db["VR"]["topics"], "virtual reality, 3D UI")
        self.assertEqual(db["VR"]["short_description"], "Premier venue for virtual reality and 3D interaction.")
        self.assertIn("xr-hci-deadlines", db["VR"]["sources_matched"])

        # Biennial detection
        self.assertEqual(db["SUI"]["status"], "BIENNIAL")
        self.assertEqual(db["SUI"]["target_year"], 2028)
        self.assertEqual(db["SUI"]["year"], 2028)
        self.assertEqual(db["SUI"]["status_detail"], "Biennial edition (Next: 2028)")

    def test_ccfddl_acc_adapter(self):
        db = {
            "CVPR": {
                "acronym": "CVPR",
                "name": "IEEE Conference on Computer Vision and Pattern Recognition",
                "sources_matched": ["ccfddl"],
                "manual_override": False,
            },
            "USENIX": {
                "acronym": "USENIX",
                "name": "Usenix Annual Technical Conference",
                "sources_matched": [],
                "manual_override": False,
            },
        }
        acc_yml = (
            "- title: CVPR\n"
            "  accept_rates:\n"
            "    - year: 2024\n"
            "      submitted: 11532\n"
            "      accepted: 2719\n"
            "      rate: 0.236\n"
            "    - year: 2025\n"
            "      submitted: 12957\n"
            "      accepted: 3032\n"
            "      rate: 0.234\n"
            "- title: SIGOPS ATC\n"
            "  accept_rates:\n"
            "    - year: 2025\n"
            "      rate: 0.185\n"
        ).encode("utf-8")

        cnt, ok, keys = sources_sync.sync_ccf_acc_adapter(db, raw_bytes=acc_yml)
        self.assertTrue(ok)
        self.assertEqual(cnt, 2)
        self.assertEqual(keys, {"CVPR", "USENIX"})
        self.assertEqual(db["CVPR"]["acceptance_rate"], "23.4% (3032/12957, 2025)")
        self.assertEqual(db["CVPR"]["acceptance_rate_pct"], 23.4)
        self.assertIn("ccfddl-acc", db["CVPR"]["sources_matched"])

        self.assertEqual(db["USENIX"]["acceptance_rate"], "18.5% (2025)")
        self.assertEqual(db["USENIX"]["acceptance_rate_pct"], 18.5)


class TestFaultIsolationOrchestrator(unittest.TestCase):
    def test_three_of_six_sources_fail_remaining_healthy_succeed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            core_csv = os.path.join(tmpdir, "CORE.csv")
            with open(core_csv, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["ID", "Title", "Acronym", "Source", "Rank"])
                w.writerow(["12", "ACM Conference on Computer and Communications Security", "CCS", "ICORE2026", "A*"])
                w.writerow(["604", "IEEE Conference on Computer Vision and Pattern Recognition", "CVPR", "ICORE2026", "A*"])
                w.writerow(["758", "IEEE Conference on Virtual Reality and 3D User Interfaces", "VR", "ICORE2026", "A*"])

            db = {
                "CCS": {
                    "acronym": "CCS",
                    "name": "ACM Conference on Computer and Communications Security",
                    "target_year": 2027,
                    "year": 2027,
                    "status": "PENDING",
                    "manual_override": False,
                },
                "CVPR": {
                    "acronym": "CVPR",
                    "name": "IEEE Conference on Computer Vision and Pattern Recognition",
                    "target_year": 2027,
                    "year": 2027,
                    "status": "DONE",
                    "url": "https://cvpr.thecvf.com/Conferences/2027",
                    "submission_deadline": "2026-11-15",
                    "manual_override": False,
                },
                "VR": {
                    "acronym": "VR",
                    "name": "IEEE Conference on Virtual Reality and 3D User Interfaces",
                    "target_year": 2027,
                    "year": 2027,
                    "status": "PENDING",
                    "url": "N/A",
                    "manual_override": False,
                },
            }

            sec_yaml = (
                "- name: CCS\n"
                "  year: 2027\n"
                "  description: ACM Conference on Computer and Communications Security\n"
                "  link: https://www.sigsac.org/ccs/CCS2027/\n"
                "  deadline: '2027-04-15'\n"
            ).encode("utf-8")

            xr_json = json.dumps({
                "families": [
                    {
                        "acronym": "IEEE VR",
                        "name": "IEEE Conference on Virtual Reality and 3D User Interfaces",
                        "url": "https://ieeevr.org/2027/",
                        "why": "Virtual Reality flagship conference.",
                    }
                ]
            }).encode("utf-8")

            acc_yaml = (
                "- title: CVPR\n"
                "  description: Computer Vision and Pattern Recognition\n"
                "  accept_rates:\n"
                "    - year: 2025\n"
                "      submitted: 1000\n"
                "      accepted: 250\n"
                "      rate: 0.25\n"
            ).encode("utf-8")

            def fake_requests_get(url, headers=None, timeout=15):
                # 1. ccfddl -> HTTP 500
                if "allconf.yml" in url:
                    return MagicMock(status_code=500, content=b"Server Error")
                # 2. sec-deadlines -> healthy
                if "sec-deadlines" in url:
                    return MagicMock(status_code=200, content=sec_yaml)
                # 3. se-deadlines -> network timeout
                if "se-deadlines" in url:
                    raise requests.Timeout("Simulated timeout")
                # 4. hf-ai-deadlines -> corrupt/non-gzip bytes
                if "ai-deadlines" in url:
                    return MagicMock(status_code=200, content=b"NOT_A_GZIP_TARBALL")
                # 5. xr-hci-deadlines -> healthy
                if "xr-hci-deadlines" in url:
                    return MagicMock(status_code=200, content=xr_json)
                # 6. ccfddl-acc -> healthy
                if "allacc.yml" in url:
                    return MagicMock(status_code=200, content=acc_yaml)
                return MagicMock(status_code=404, content=b"")

            with patch("update_db.requests.get", side_effect=fake_requests_get), \
                 patch("sources_sync.requests.get", side_effect=fake_requests_get), \
                 patch("time.sleep", return_value=None):
                telemetry = sources_sync.sync_all_open_sources(db, core_csv, today=date(2026, 12, 12))

            self.assertEqual(telemetry["source_health"], {
                "ccfddl": "failed",
                "sec-deadlines": "ok",
                "se-deadlines": "failed",
                "hf-ai-deadlines": "failed",
                "xr-hci-deadlines": "ok",
                "ccfddl-acc": "ok",
            })
            self.assertEqual(telemetry["total_updated"], 3)
            self.assertEqual(db["CCS"]["status"], "DONE")
            self.assertEqual(db["CCS"]["submission_deadline"], "2027-04-15")
            self.assertEqual(db["VR"]["url"], "https://ieeevr.org/2027/")
            self.assertEqual(db["CVPR"]["acceptance_rate"], "25.0% (250/1000, 2025)")


if __name__ == "__main__":
    unittest.main()
