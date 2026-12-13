# ICORESearch - Autonomous Academic Conference Dashboard

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Daily Update](https://github.com/JohanPy/ICORESearch/actions/workflows/daily_update.yml/badge.svg)](https://github.com/JohanPy/ICORESearch/actions/workflows/daily_update.yml)

**ICORESearch** is an interactive web dashboard coupled with an autonomous data pipeline (ETL) designed to automate monitoring and deadline tracking for Computer Science academic conferences.

The tool filters Computer Science conferences from the **CORE** ranking dataset, conducts web searches using grounded LLM models (Gemini with Google Search Grounding) to extract submission deadlines, handles yearly edition rollovers, and actively monitors deadline extensions.

---

## 🚀 Key Features

### 1. Interactive Web Dashboard (Frontend)
* **Global Search & Multi-criteria Filtering**: Instant search (`/` shortcut) across acronyms, titles, topics, descriptions, and locations; CORE Rank buckets (`A*`, `A`, `B`, `C`, `National/Regional`, `Other`); Target Year; 5-state Status filter; Field of Research (FoR) tree; and strict Submission/Notification date filters.
* **Researcher UX & Deadlines**: *Upcoming Deadlines Only* quick mode with color-coded countdown pills (`Today`, `In Xd`, `Passed`), `EXTENDED` & `Multi-cycle` badges, persistent `localStorage` **Watchlist (`★`)**, and shareable URL query parameters (`Share Filters`).
* **Conference Detail Drawer & External Links**: Click any row to view full descriptions, historical **acceptance rates**, FoR subjects, locations, conference dates, multi-cycle round timelines, structured **other tracks** (e.g., `conf.researchr.org` SE tracks), submission guidelines (`review_mode`, `page_limit`, `portal`), provenance badges, and direct links to **Official Site**, **CFP**, **CORE Portal**, and **DBLP**.
* **iCalendar (`.ics`) Export**: One-click RFC 5545 `.ics` download per conference or in bulk for filtered upcoming deadlines (including Abstract, Submission, Rebuttal, and Notification events with 3-day reminders).
* **Community Contributions**: Every row links to a pre-filled GitHub Issue form ([conference_update.yml](.github/ISSUE_TEMPLATE/conference_update.yml)) instead of raw JSON editing.

### 2. Autonomous Multi-Source Pipeline (`sources_sync.py` + `update_db.py`)
* **Phase 0 Multi-Source Deterministic Hub (`sources_sync.py`)**: Fault-isolated adapters query 6 open-source feeds with cross-enrichment and universal stem-overlap / `core_id` collision guards before spending any LLM quota:
  * `ccfddl/ccf-deadlines` (`allconf.yml` + `allacc.yml` acceptance rates, rebuttal deadlines, and deterministic biennial detection)
  * `sec-deadlines/sec-deadlines.github.io` (Security, Privacy & Crypto multi-cycles + DBLP IDs)
  * `se-deadlines/se-deadlines.github.io` + `core_rankings.yml` (ICORE 2026 `core_id` matching + `conf.researchr.org` sibling track folding)
  * `huggingface/ai-deadlines` (tarball stream for AI/ML/CV/NLP/Robotics timelines & cross-enrichment)
  * `EPeillard/xr-hci-deadlines` (XR/HCI official URLs, descriptions, and biennial metadata only)
* **Cascading LLM Extraction (Phase 1 & Phase 2)**:
  * *Phase 1 (Official Website)*: Grounded search targeted at the domain and official site of the target edition, extracting dates, location, conference dates, review mode, page limit, portal, and multiple cycles.
  * *Phase 2 (Aggregators)*: Fallback search on trusted reference aggregators (e.g., WikiCFP, Research.com) if the official site is not yet listed.
* **Quota, Timeout & Fault Tolerance**: Distinguishes transient API errors (`TransientAPIError` with exponential backoff and a 10-error circuit breaker) from real missing data so existing records are never overwritten during upstream outages, bounded by a 4-hour runtime budget and `if: always()` CI commits.
* **Dynamic Verification & Lifecycle Management**: Monitors approaching deadlines for extensions, rolls over finished/missed editions to `Target Year + 1` with 75-day hibernation, and opens/closes automated GitHub alert issues (`[Pipeline Alert] Automated Conference Update Degraded`) on prolonged CI failures.
* **Data Hygiene & Validation**:
  * Enforces strict chronological order (Abstract $\le$ Submission $\le$ Notification), rejects bare aggregator root URLs, and validates year boundaries.

---

## 🛠️ System Architecture

```mermaid
flowchart TD
    subgraph GitHub Actions [Daily CI/CD Pipeline]
        Cron([Cron / Workflow Dispatch]) --> Python[update_db.py]
        Python --> Rollover[Yearly Rollover & Hibernation]
        Rollover --> Triage[Batch Selection & Triage]
        
        Triage --> |New / Not Found| Phase1[Cascade LLM Search]
        Phase1 --> |Success| Extract[Date Validation & Sanitization]
        Phase1 --> |Failure| Phase2[Aggregator Search]
        
        Triage --> |DONE Conferences to Verify| Verify[Extension Verification Engine]
        Verify --> Extract
        
        Extract --> DB[(conferences_db.json)]
        DB --> Export[conferences_filtrees.csv]
    end
    
    subgraph Frontend [Static Web Dashboard]
        Export -.-> HTTP[index.html / script.js]
        HTTP --> UI[Interactive Web Interface]
    end
```

---

## 📦 Local Installation & Setup

### Prerequisites
* Python 3.11 or higher
* A Gemini API Key ([Google AI Studio](https://aistudio.google.com/))

### 1. Clone the Repository
```bash
git clone https://github.com/JohanPy/ICORESearch.git
cd ICORESearch
```

### 2. Install Dependencies
```bash
pip install -r requirements.txt
```

### 3. Configure API Credentials
You can provide your API key via an environment variable or a local configuration file:

* **Option A (Environment Variable)**:
  ```bash
  export GEMINI_API_KEY="your_gemini_api_key_here"
  ```
* **Option B (Local YAML File)**:
  Copy the template and fill in your key in `config.yaml` (ignored by Git):
  ```bash
  cp config.example.yaml config.yaml
  ```

### 4. Launch the Web Interface
```bash
python3 -m http.server 8000
```
Open your browser and navigate to `http://localhost:8000`.

### 5. Run the Data Pipeline Manually
```bash
python3 update_db.py
```

---

## 💻 Project Structure

```text
ICORESearch/
├── .github/workflows/
│   └── daily_update.yml   # GitHub Actions automated workflow
├── index.html              # Web user interface HTML
├── styles.css              # Styling rules
├── script.js               # CSV parsing, filtering, and table rendering
├── update_db.py            # Autonomous ETL enrichment script
├── conferences_db.json     # JSON database (Single Source of Truth)
├── conferences_filtrees.csv# Tabular CSV export read by the frontend
├── CORE_all26.csv          # Raw CORE dataset
├── config.example.yaml     # Configuration template
├── requirements.txt        # Python dependencies
└── LICENSE                 # MIT License
```

---

## 🔧 Manual Overrides

If a conference entry requires manual correction:
1. Edit [conferences_db.json](conferences_db.json).
2. Set `"manual_override": true` for the corresponding acronym.
3. The `update_db.py` pipeline will preserve your manual edits and skip automatic updates for that entry.

---

## 📄 License

Distributed under the open-source **MIT License**. See [LICENSE](LICENSE) for details.
