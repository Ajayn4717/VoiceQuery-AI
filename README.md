# VoiceQuery-AI
This project aims to bridge the gap between Datasets and non technical users using voice, charts and AI suggestion.

A conversational database analytics web application that turns spoken or typed questions into MySQL queries, executes them against preloaded or uploaded datasets, and renders interactive tables, charts, AI recommendations, and exports.

## Architecture & Key Features
* **Backend (`app.py`):** Flask API with CORS support, isolated per-session MySQL databases (auto-cleaned after 2 hours), optional OpenAI Whisper transcription, and LLM-backed SQL generation, query suggestions, chart mapping, and insight tips (Groq default, plus Anthropic/OpenRouter support).
* **Frontend (`index.html`):** Single-page UI with Web Speech API voice input, editable SQL preview, schema explorer, dynamic Chart.js dashboards (bar, line, pie, doughnut, radar) with PNG export, and query history.
* **Data Sources & Schema (`schema.sql`):** Ships with a seeded `voicesql_db` schema (`customers`, `products`, `orders`, `order_items`, `sales`, `query_history`) and supports uploading `.sql`, `.csv`, `.tsv`, `.xls`, and `.xlsx` files.
* **Exports:** Download query results or full databases as CSV (or ZIP), Excel (`.xlsx`), and SQL dumps.

## Setup & Configuration
* **Dependencies:** Install packages from `requirements.txt` (`flask`, `mysql-connector-python`, `pandas`, `sqlalchemy`, `openpyxl`, `xlsxwriter`, `openai-whisper`, `python-dotenv`, `requests`).
* **Database & Env:** Seed `schema.sql` in MySQL and configure `.env` (`DB_*`, `AI_PROVIDER`, `GROQ_API_KEY` / `GROQ_MODEL`, `WHISPER_MODEL`, `PORT`).
* **Run:** Start the Flask server with `python app.py` (defaults to port `5000`) and open `index.html`.
