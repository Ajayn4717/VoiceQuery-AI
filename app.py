"""
VoiceSQL AI  –  Backend v2.1
"""
import os, json, re, tempfile, uuid, threading, io
from datetime import datetime, timedelta
from dotenv import load_dotenv
from flask import Flask, request, jsonify, Response, stream_with_context
from flask_cors import CORS
import mysql.connector

load_dotenv()

try:
    import whisper as _whisper
    _whisper_model = _whisper.load_model(os.getenv("WHISPER_MODEL", "tiny"))
    WHISPER_AVAILABLE = True
    print("[Whisper] model loaded:", os.getenv("WHISPER_MODEL", "tiny"))
except Exception as e:
    WHISPER_AVAILABLE = False
    print(f"[Whisper] NOT available – {e}.")

AI_PROVIDER = os.getenv("AI_PROVIDER", "groq")
GROQ_MODEL  = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")

def _call_ai(system: str, user: str, max_tokens: int = 800) -> str:
    import requests as _requests
    if AI_PROVIDER == "groq":
        api_key = os.environ.get("GROQ_API_KEY", "")
        if not api_key:
            raise EnvironmentError("GROQ_API_KEY is not set in .env")
        resp = _requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": GROQ_MODEL, "messages": [{"role":"system","content":system},{"role":"user","content":user}],
                  "max_tokens": max_tokens, "temperature": 0.2},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]

    if AI_PROVIDER == "anthropic":
        import anthropic
        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        msg = client.messages.create(
            model=os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001"),
            max_tokens=max_tokens, system=system,
            messages=[{"role":"user","content":user}],
        )
        return msg.content[0].text

    import requests as _requests
    resp = _requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}","Content-Type":"application/json","HTTP-Referer":"http://localhost:3000"},
        json={"model":"mistralai/mistral-7b-instruct:free","messages":[{"role":"system","content":system},{"role":"user","content":user}],"max_tokens":max_tokens},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]

print(f"[VoiceSQL] AI: {AI_PROVIDER} | model: {GROQ_MODEL if AI_PROVIDER=='groq' else AI_PROVIDER}")

_sessions: dict = {}
_sessions_lock  = threading.Lock()
BASE_DB = os.getenv("DB_NAME", "voicesql_db")

def _get_session_db(session_id):
    if not session_id: return BASE_DB
    with _sessions_lock:
        s = _sessions.get(session_id)
        return s["db_name"] if s else BASE_DB

def _get_conn(db_name=None):
    return mysql.connector.connect(
        host=os.getenv("DB_HOST","localhost"), port=int(os.getenv("DB_PORT",3306)),
        user=os.getenv("DB_USER","root"), password=os.getenv("DB_PASSWORD",""),
        database=db_name or BASE_DB, autocommit=True,
    )

def _get_root_conn():
    return mysql.connector.connect(
        host=os.getenv("DB_HOST","localhost"), port=int(os.getenv("DB_PORT",3306)),
        user=os.getenv("DB_USER","root"), password=os.getenv("DB_PASSWORD",""),
        autocommit=True,
    )

def _schema_summary(db_name=None):
    db = db_name or BASE_DB
    conn = _get_conn(db); cur = conn.cursor()
    cur.execute("SHOW TABLES")
    tables = [r[0] for r in cur.fetchall()]
    lines = []
    for t in tables:
        cur.execute(f"DESCRIBE `{t}`")
        cols = ", ".join(f"{r[0]} ({r[1]})" for r in cur.fetchall())
        lines.append(f"{t}({cols})")
    cur.close(); conn.close()
    return "\n".join(lines)

def _log_query(voice_text, sql, status, rows):
    try:
        conn = _get_conn(BASE_DB); cur = conn.cursor()
        cur.execute("INSERT INTO query_history (voice_text,sql_generated,status,rows_affected) VALUES (%s,%s,%s,%s)",
                    (voice_text, sql, status, rows))
        cur.close(); conn.close()
    except Exception:
        pass

def _cleanup_sessions():
    cutoff = datetime.now() - timedelta(hours=2)
    with _sessions_lock:
        expired = [sid for sid,s in _sessions.items() if s["created_at"] < cutoff]
    for sid in expired:
        with _sessions_lock:
            s = _sessions.pop(sid, None)
        if s and s["db_name"] != BASE_DB:
            try:
                conn = _get_root_conn(); cur = conn.cursor()
                cur.execute(f"DROP DATABASE IF EXISTS `{s['db_name']}`")
                cur.close(); conn.close()
            except Exception: pass

def _schedule_cleanup():
    import time
    while True:
        time.sleep(1800)
        _cleanup_sessions()

threading.Thread(target=_schedule_cleanup, daemon=True).start()

app = Flask(__name__)
CORS(app, origins="*")
app.secret_key = os.getenv("FLASK_SECRET","dev-secret")

# ── Clean column names helper ──────────────────────────────
def _clean_columns(df):
    import re as _re
    def _clean(name, idx):
        c = _re.sub(r"[^a-zA-Z0-9_]", "_", str(name)).strip("_")
        c = _re.sub(r"_+", "_", c)
        return c[:60] or f"col_{idx}"
    seen = {}; clean = []
    for i, c in enumerate(df.columns):
        base = _clean(c, i)
        if base in seen:
            seen[base] += 1
            clean.append(f"{base[:57]}_{seen[base]}")
        else:
            seen[base] = 0; clean.append(base)
    df.columns = clean
    return df

# ── Analytics helper: auto-detect charts from any DB ──────
def _build_analytics_data(db_name, conn, cur, tables):
    """
    For any uploaded dataset, auto-detect useful chart data:
    - Numeric columns → bar/line charts
    - Text columns with few unique values → pie/doughnut
    - Date columns → line over time
    Returns a list of chart specs.
    """
    import pandas as pd
    charts = []

    for table in tables[:6]:  # max 6 tables
        try:
            cur.execute(f"DESCRIBE `{table}`")
            cols_info = cur.fetchall()

            text_cols = [c["Field"] for c in cols_info
                         if any(x in c["Type"].lower() for x in ["varchar","char","text","enum"])]
            num_cols  = [c["Field"] for c in cols_info
                         if any(x in c["Type"].lower() for x in ["int","decimal","float","double","numeric","bigint"])]
            date_cols = [c["Field"] for c in cols_info
                         if any(x in c["Type"].lower() for x in ["date","datetime","timestamp","year"])]

            # 1. Category distribution — pie for ≤5, doughnut for 6-8, bar for >8
            for tc in text_cols[:2]:
                try:
                    cur.execute(f"SELECT `{tc}`, COUNT(*) AS cnt FROM `{table}` GROUP BY `{tc}` ORDER BY cnt DESC LIMIT 10")
                    rows = cur.fetchall()
                    unique = len(rows)
                    if 2 <= unique <= 10:
                        if unique <= 5:   chart_type = "pie"
                        elif unique <= 8: chart_type = "doughnut"
                        else:             chart_type = "bar"
                        charts.append({
                            "id":     f"cat_{table}_{tc}",
                            "title":  f"{tc} Distribution — {table}",
                            "type":   chart_type,
                            "labels": [str(r[tc]) for r in rows],
                            "values": [int(r["cnt"]) for r in rows],
                            "key":    f"cat_{table}_{tc}",
                        })
                        break
                except Exception: pass

            # 2. Numeric grouped by text — bar for few groups, line for many
            if text_cols and num_cols:
                tc = text_cols[0]; nc = num_cols[0]
                try:
                    cur.execute(f"SELECT `{tc}`, ROUND(SUM(`{nc}`),2) AS val FROM `{table}` GROUP BY `{tc}` ORDER BY val DESC LIMIT 12")
                    rows = cur.fetchall()
                    if len(rows) >= 2:
                        chart_type = "bar" if len(rows) <= 8 else "line"
                        charts.append({
                            "id":     f"sum_{table}_{nc}",
                            "title":  f"Total {nc} by {tc}",
                            "type":   chart_type,
                            "labels": [str(r[tc]) for r in rows],
                            "values": [float(r["val"] or 0) for r in rows],
                            "key":    f"sum_{table}_{nc}",
                        })
                except Exception: pass

            # 3. Date trend — always line chart
            if date_cols and num_cols:
                dc = date_cols[0]; nc = num_cols[0]
                try:
                    cur.execute(f"SELECT `{dc}`, ROUND(SUM(`{nc}`),2) AS val FROM `{table}` GROUP BY `{dc}` ORDER BY `{dc}` LIMIT 24")
                    rows = cur.fetchall()
                    if len(rows) >= 3:
                        charts.append({
                            "id":     f"trend_{table}_{nc}",
                            "title":  f"{nc} Trend over Time",
                            "type":   "line",
                            "labels": [str(r[dc]) for r in rows],
                            "values": [float(r["val"] or 0) for r in rows],
                            "key":    f"trend_{table}_{nc}",
                        })
                except Exception: pass

            # 4. Top N — doughnut if ≤6, bar otherwise
            if num_cols and text_cols:
                nc = num_cols[0]; tc = text_cols[0]
                try:
                    cur.execute(f"SELECT `{tc}`, `{nc}` FROM `{table}` WHERE `{nc}` IS NOT NULL ORDER BY `{nc}` DESC LIMIT 8")
                    rows = cur.fetchall()
                    if len(rows) >= 2:
                        chart_type = "doughnut" if len(rows) <= 6 else "bar"
                        charts.append({
                            "id":     f"top_{table}_{nc}",
                            "title":  f"Top {tc} by {nc}",
                            "type":   chart_type,
                            "labels": [str(r[tc]) for r in rows],
                            "values": [float(r[nc] or 0) for r in rows],
                            "key":    f"top_{table}_{nc}",
                        })
                except Exception: pass

            # 5. Multi-numeric radar (if 3+ numeric cols and few rows)
            if len(num_cols) >= 3 and text_cols:
                tc = text_cols[0]
                try:
                    nc_list = num_cols[:5]
                    cols_sql = ", ".join(f"ROUND(AVG(`{nc}`),2) AS `{nc}`" for nc in nc_list)
                    cur.execute(f"SELECT `{tc}`, {cols_sql} FROM `{table}` GROUP BY `{tc}` LIMIT 6")
                    rows = cur.fetchall()
                    if len(rows) >= 2:
                        # Radar: labels = numeric col names, one dataset per row
                        charts.append({
                            "id":     f"radar_{table}",
                            "title":  f"{table} — Multi-Metric Comparison",
                            "type":   "radar",
                            "labels": nc_list,
                            "values": [float(rows[0].get(nc) or 0) for nc in nc_list],
                            "key":    f"radar_{table}",
                            "multi_rows": [
                                {"label": str(r[tc]), "values": [float(r.get(nc) or 0) for nc in nc_list]}
                                for r in rows[:4]
                            ]
                        })
                except Exception: pass

        except Exception: pass

    return charts


# ── 0. Upload Source ───────────────────────────────────────
@app.route("/api/upload-source", methods=["POST"])
def upload_source():
    source_type = request.form.get("type", "preloaded")

    if source_type == "preloaded":
        sid = str(uuid.uuid4())
        with _sessions_lock:
            _sessions[sid] = {"db_name": BASE_DB, "source_name": "Preloaded (voicesql_db)",
                               "type": "preloaded", "created_at": datetime.now()}
        return jsonify({"session_id": sid, "db_name": BASE_DB, "source_name": "Preloaded (voicesql_db)"})

    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file       = request.files["file"]
    filename   = file.filename or "upload"
    session_id = str(uuid.uuid4())
    db_name    = f"voicesql_session_{session_id.replace('-','')[:16]}"

    try:
        root_conn = _get_root_conn(); root_cur = root_conn.cursor()
        root_cur.execute(f"CREATE DATABASE IF NOT EXISTS `{db_name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        root_cur.close(); root_conn.close()

        if source_type == "sql":
            sql_content = file.read().decode("utf-8", errors="replace")
            conn = _get_conn(db_name); cur = conn.cursor()
            for stmt in [s.strip() for s in sql_content.split(";") if s.strip()]:
                if re.match(r"^\s*(USE|CREATE\s+DATABASE)", stmt, re.I): continue
                try: cur.execute(stmt)
                except Exception as e: print(f"[SQL Import] Skipped: {e}")
            cur.close(); conn.close()
            source_name = filename

        elif source_type in ("csv", "excel"):
            import pandas as pd
            from sqlalchemy import create_engine

            pwd = os.getenv("DB_PASSWORD", "")
            db_url = (f"mysql+mysqlconnector://{os.getenv('DB_USER','root')}:"
                      f"{pwd}@{os.getenv('DB_HOST','localhost')}:{os.getenv('DB_PORT','3306')}/{db_name}")
            engine = create_engine(db_url)

            table_name = re.sub(r"[^a-zA-Z0-9_]", "_", os.path.splitext(filename)[0])[:60] or "uploaded_data"

            # ── Detect file type from EXTENSION, not source_type ──
            ext = os.path.splitext(filename)[1].lower().strip()
            is_csv  = ext in (".csv", ".tsv", ".txt")
            is_xlsx = ext in (".xlsx",)
            is_xls  = ext in (".xls",)

            # Save to temp file with correct extension
            with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
                file.save(tmp.name)
                tmp_path = tmp.name

            try:
                if is_csv:
                    # Try multiple encodings for CSV
                    df = None
                    last_err = None
                    for enc in ["utf-8", "utf-8-sig", "latin-1", "cp1252", "iso-8859-1"]:
                        try:
                            df = pd.read_csv(tmp_path, encoding=enc, on_bad_lines="skip")
                            if len(df.columns) > 0:
                                break
                        except Exception as e:
                            last_err = e
                            continue
                    if df is None or len(df.columns) == 0:
                        raise ValueError(f"Could not read CSV file: {last_err}")

                elif is_xls:
                    try:
                        df = pd.read_excel(tmp_path, engine="xlrd")
                    except Exception:
                        df = pd.read_excel(tmp_path, engine="openpyxl")

                elif is_xlsx:
                    df = pd.read_excel(tmp_path, engine="openpyxl")

                else:
                    # Unknown extension — try CSV first, then Excel
                    df = None
                    try:
                        df = pd.read_csv(tmp_path, encoding="utf-8", on_bad_lines="skip")
                    except Exception:
                        pass
                    if df is None or len(df.columns) == 0:
                        try:
                            df = pd.read_excel(tmp_path, engine="openpyxl")
                        except Exception as e:
                            raise ValueError(f"Could not read file as CSV or Excel: {e}")

                if df is None or df.empty:
                    raise ValueError("File appears to be empty or unreadable.")

                df = _clean_columns(df)
                df.to_sql(table_name, engine, if_exists="replace", index=False)
                print(f"[Upload] Imported {len(df)} rows, {len(df.columns)} cols into `{table_name}`")

            finally:
                try: os.unlink(tmp_path)
                except Exception: pass
                engine.dispose()

            source_name = filename
        else:
            return jsonify({"error": f"Unknown source type: {source_type}"}), 400

        with _sessions_lock:
            _sessions[session_id] = {
                "db_name": db_name, "source_name": source_name,
                "type": source_type, "created_at": datetime.now(),
            }
        return jsonify({
            "session_id": session_id, "db_name": db_name,
            "source_name": source_name, "schema": _schema_summary(db_name),
        })

    except Exception as e:
        try:
            rc = _get_root_conn(); c = rc.cursor()
            c.execute(f"DROP DATABASE IF EXISTS `{db_name}`")
            c.close(); rc.close()
        except Exception: pass
        return jsonify({"error": str(e)}), 500


@app.route("/api/sessions", methods=["GET"])
def list_sessions():
    with _sessions_lock:
        result = {sid: {"db_name": s["db_name"], "source_name": s["source_name"],
                        "type": s["type"], "created_at": s["created_at"].isoformat()}
                  for sid, s in _sessions.items()}
    return jsonify(result)


@app.route("/api/session/<session_id>/schema", methods=["GET"])
def session_schema(session_id):
    db = _get_session_db(session_id)
    try:
        return jsonify({"schema": _schema_summary(db), "db_name": db})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/transcribe", methods=["POST"])
def transcribe():
    if "audio" not in request.files:
        return jsonify({"error": "No audio file provided"}), 400
    if not WHISPER_AVAILABLE:
        return jsonify({"error": "Whisper not installed. Use browser STT."}), 503
    audio_file = request.files["audio"]
    with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tmp:
        audio_file.save(tmp.name)
        result = _whisper_model.transcribe(tmp.name)
    os.unlink(tmp.name)
    return jsonify({"text": result["text"].strip()})


@app.route("/api/sql", methods=["POST"])
def text_to_sql():
    data = request.get_json()
    text = (data or {}).get("text", "").strip()
    session_id = (data or {}).get("session_id")
    if not text: return jsonify({"error": "No text provided"}), 400
    db = _get_session_db(session_id)
    schema = _schema_summary(db)
    system_prompt = f"""You are an expert MySQL query generator.
Database schema:\n{schema}\n
Rules:
- Return ONLY valid MySQL SQL. No markdown fences, no explanation.
- For SELECT queries return the query as-is.
- For INSERT/UPDATE/DELETE keep them safe and precise.
- Never DROP or TRUNCATE tables.
- Use backticks for identifiers."""
    sql = _call_ai(system_prompt, text, max_tokens=400).strip()
    sql = re.sub(r"^```[a-z]*\n?", "", sql, flags=re.I)
    sql = re.sub(r"\n?```$", "", sql).strip()
    return jsonify({"sql": sql, "original_text": text})


@app.route("/api/execute", methods=["POST"])
def execute_sql():
    data = request.get_json()
    sql = (data or {}).get("sql", "").strip()
    voice = (data or {}).get("voice_text", "")
    session_id = (data or {}).get("session_id")
    if not sql: return jsonify({"error": "No SQL provided"}), 400
    forbidden = re.compile(r"\b(DROP|TRUNCATE|ALTER|GRANT|REVOKE|CREATE\s+USER)\b", re.I)
    if forbidden.search(sql):
        return jsonify({"error": "That SQL operation is not permitted via voice interface."}), 403
    db = _get_session_db(session_id)
    conn = _get_conn(db); cur = conn.cursor(dictionary=True)
    try:
        cur.execute(sql)
        stmt = sql.lstrip().upper()
        if stmt.startswith(("SELECT","SHOW","DESCRIBE")):
            rows = cur.fetchall()
            for row in rows:
                for k, v in row.items():
                    if isinstance(v, datetime): row[k] = v.isoformat()
            _log_query(voice, sql, "success", len(rows))
            result = {"type":"select","columns":list(rows[0].keys()) if rows else [],"rows":rows,"row_count":len(rows)}
        else:
            conn.commit(); rows_affected = cur.rowcount
            _log_query(voice, sql, "success", rows_affected)
            result = {"type":"mutation","rows_affected":rows_affected,"message":f"Query executed. {rows_affected} row(s) affected."}
        cur.close(); conn.close()
        return jsonify({"success": True, "result": result, "sql": sql})
    except Exception as e:
        cur.close(); conn.close()
        _log_query(voice, sql, "error", 0)
        return jsonify({"success": False, "error": str(e)}), 500


@app.route("/api/recommend", methods=["POST"])
def recommend():
    data = request.get_json()
    voice_text = (data or {}).get("voice_text", "")
    sql = (data or {}).get("sql", "")
    result_data = (data or {}).get("result", {})
    preview = json.dumps(result_data, default=str)[:2000]
    system = """You are a friendly expert data analyst.
Given a voice query, the SQL executed, and results,
provide 2-3 concise actionable recommendations or insights.
Format: {"tips": ["tip1", "tip2", "tip3"]}
Keep tips short (1-2 sentences). Be specific to the data."""
    user = f'Voice query: "{voice_text}"\nSQL: {sql}\nResult: {preview}'
    try:
        raw = _call_ai(system, user, max_tokens=500)
        raw = re.sub(r"^```[a-z]*\n?", "", raw, flags=re.I)
        raw = re.sub(r"\n?```$", "", raw).strip()
        tips = json.loads(raw)
    except Exception:
        tips = {"tips": ["Data retrieved successfully.",
                         "Consider filtering by date range for deeper insights.",
                         "Compare with previous periods to identify trends."]}
    return jsonify(tips)


@app.route("/api/chart", methods=["POST"])
def chart_config():
    data = request.get_json()
    sql = (data or {}).get("sql", "")
    rows = (data or {}).get("rows", [])
    columns = (data or {}).get("columns", [])
    if not rows: return jsonify({"chartable": False})
    system = """You are a data visualisation expert.
Given SQL and result columns, decide the best chart type (bar, line, pie, doughnut)
and which columns map to labels vs values.
Return ONLY valid JSON:
{"chartable":true,"type":"bar","labelColumn":"col","valueColumn":"col","title":"Title","colorScheme":"blue"}
If not chartable return {"chartable":false}"""
    user = f"SQL: {sql}\nColumns: {columns}\nFirst 3 rows: {json.dumps(rows[:3], default=str)}"
    try:
        raw = _call_ai(system, user, max_tokens=300)
        raw = re.sub(r"^```[a-z]*\n?", "", raw, flags=re.I)
        raw = re.sub(r"\n?```$", "", raw).strip()
        cfg = json.loads(raw)
    except Exception:
        cfg = {"chartable": False}
    if cfg.get("chartable") and cfg.get("labelColumn") and cfg.get("valueColumn"):
        cfg["labels"] = [str(r.get(cfg["labelColumn"], "")) for r in rows]
        cfg["values"] = []
        for r in rows:
            v = r.get(cfg["valueColumn"], 0)
            try: cfg["values"].append(float(v))
            except: cfg["values"].append(0)
    return jsonify(cfg)


@app.route("/api/suggest-queries", methods=["POST"])
def suggest_queries():
    data = request.get_json()
    session_id = (data or {}).get("session_id")
    db = _get_session_db(session_id)
    try: schema = _schema_summary(db)
    except Exception: return jsonify({"queries": []})
    system = """You are a helpful data analyst assistant.
Given a database schema, suggest 5 natural language questions a user might ask.
Return ONLY valid JSON: {"queries": ["question1", "question2", "question3", "question4", "question5"]}
Make questions diverse: mix SELECT, aggregation, filtering, and ordering queries.
Keep each question under 10 words."""
    user = f"Database schema:\n{schema}"
    try:
        raw = _call_ai(system, user, max_tokens=300)
        raw = re.sub(r"^```[a-z]*\n?", "", raw, flags=re.I)
        raw = re.sub(r"\n?```$", "", raw).strip()
        result = json.loads(raw)
    except Exception:
        result = {"queries": ["Show all tables","Count rows in each table","Show top 10 records",
                              "Find most recent entries","Show summary statistics"]}
    return jsonify(result)


@app.route("/api/stats", methods=["GET", "POST"])
def db_stats():
    if request.method == "POST":
        data = request.get_json() or {}
        session_id = data.get("session_id")
    else:
        session_id = request.args.get("session_id")

    db = _get_session_db(session_id)
    conn = _get_conn(db); cur = conn.cursor(dictionary=True)
    stats = {}

    cur.execute("SHOW TABLES")
    tables = [list(r.values())[0] for r in cur.fetchall()]
    stats["tables"] = tables

    table_counts = {}
    for t in tables:
        try:
            cur.execute(f"SELECT COUNT(*) AS cnt FROM `{t}`")
            table_counts[t] = cur.fetchone()["cnt"]
        except Exception: table_counts[t] = 0
    stats["table_counts"] = table_counts
    stats["total_tables"] = len(tables)
    stats["total_rows"] = sum(table_counts.values())

    # Auto-detect analytics charts for ANY dataset
    analytics_charts = _build_analytics_data(db, conn, cur, tables)
    stats["analytics_charts"] = analytics_charts

    # Numeric summaries
    numeric_summaries = {}
    for t in tables[:3]:
        try:
            cur.execute(f"DESCRIBE `{t}`")
            cols = cur.fetchall()
            num_cols = [c["Field"] for c in cols if any(x in c["Type"].lower() for x in ["int","decimal","float","double","numeric"])]
            for nc in num_cols[:2]:
                try:
                    cur.execute(f"SELECT SUM(`{nc}`) AS s, AVG(`{nc}`) AS a, MAX(`{nc}`) AS mx FROM `{t}`")
                    row = cur.fetchone()
                    numeric_summaries[f"{t}.{nc}"] = {
                        "sum": float(row["s"] or 0), "avg": float(row["a"] or 0), "max": float(row["mx"] or 0)
                    }
                except Exception: pass
        except Exception: pass
    stats["numeric_summaries"] = numeric_summaries

    # Well-known voicesql_db schema extras
    for key, (tbl, query) in {
        "total_customers": ("customers","SELECT COUNT(*) AS v FROM customers"),
        "total_orders":    ("orders",   "SELECT COUNT(*) AS v FROM orders"),
        "total_revenue":   ("sales",    "SELECT COALESCE(SUM(revenue),0) AS v FROM sales"),
        "total_products":  ("products", "SELECT COUNT(*) AS v FROM products"),
    }.items():
        if tbl in tables:
            try:
                cur.execute(query); stats[key] = float(cur.fetchone()["v"])
            except Exception: pass

    if "sales" in tables:
        try:
            cur.execute("SELECT DATE_FORMAT(month,'%b %Y') AS m, SUM(revenue) AS r FROM sales GROUP BY month ORDER BY month")
            monthly = cur.fetchall()
            stats["monthly_labels"]  = [r["m"] for r in monthly]
            stats["monthly_revenue"] = [float(r["r"]) for r in monthly]
        except Exception:
            stats["monthly_labels"] = []; stats["monthly_revenue"] = []
        try:
            cur.execute("SELECT p.name, SUM(s.units_sold) AS units FROM sales s JOIN products p ON s.product_id=p.id GROUP BY p.id ORDER BY units DESC LIMIT 5")
            top = cur.fetchall()
            stats["top_product_labels"] = [r["name"] for r in top]
            stats["top_product_units"]  = [int(r["units"]) for r in top]
        except Exception:
            stats["top_product_labels"] = []; stats["top_product_units"] = []

    if "orders" in tables:
        try:
            cur.execute("SELECT status, COUNT(*) AS cnt FROM orders GROUP BY status")
            bd = cur.fetchall()
            stats["order_status_labels"] = [r["status"] for r in bd]
            stats["order_status_counts"] = [int(r["cnt"]) for r in bd]
        except Exception:
            stats["order_status_labels"] = []; stats["order_status_counts"] = []

    try:
        base_conn = _get_conn(BASE_DB); base_cur = base_conn.cursor(dictionary=True)
        base_cur.execute("SELECT voice_text, sql_generated, status, executed_at FROM query_history ORDER BY executed_at DESC LIMIT 10")
        history = base_cur.fetchall()
        for h in history:
            if isinstance(h.get("executed_at"), datetime): h["executed_at"] = h["executed_at"].isoformat()
        stats["query_history"] = history
        base_cur.close(); base_conn.close()
    except Exception:
        stats["query_history"] = []

    cur.close(); conn.close()
    return jsonify(stats)


@app.route("/api/download", methods=["POST"])
def download_dataset():
    data = request.get_json()
    session_id = (data or {}).get("session_id")
    table = (data or {}).get("table", "all")
    fmt = (data or {}).get("format", "csv")
    sql_query = (data or {}).get("sql_query", "")
    db = _get_session_db(session_id)
    import pandas as pd
    conn = _get_conn(db); cur = conn.cursor()
    try:
        if sql_query:
            df = pd.read_sql(sql_query, conn)
            tables_to_export = {"query_result": df}
        elif table == "all":
            cur.execute("SHOW TABLES")
            all_tables = [list(r)[0] for r in cur.fetchall()]
            tables_to_export = {}
            for t in all_tables:
                tables_to_export[t] = pd.read_sql(f"SELECT * FROM `{t}`", conn)
        else:
            df = pd.read_sql(f"SELECT * FROM `{table}`", conn)
            tables_to_export = {table: df}
        cur.close(); conn.close()

        if fmt == "csv":
            if len(tables_to_export) == 1:
                tname, df = list(tables_to_export.items())[0]
                return Response(df.to_csv(index=False), mimetype="text/csv",
                                headers={"Content-Disposition": f"attachment; filename={tname}.csv"})
            else:
                import zipfile
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    for tname, df in tables_to_export.items():
                        zf.writestr(f"{tname}.csv", df.to_csv(index=False))
                buf.seek(0)
                return Response(buf.read(), mimetype="application/zip",
                                headers={"Content-Disposition": "attachment; filename=export_all.zip"})
        elif fmt == "excel":
            buf = io.BytesIO()
            with pd.ExcelWriter(buf, engine="xlsxwriter") as writer:
                for tname, df in tables_to_export.items():
                    df.to_excel(writer, sheet_name=tname[:31], index=False)
            buf.seek(0)
            fname = f"export_{(session_id or 'data')[:8]}.xlsx"
            return Response(buf.read(),
                            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f"attachment; filename={fname}"})
        elif fmt == "sql":
            def generate_sql_dump():
                conn2 = _get_conn(db); cur2 = conn2.cursor()
                yield f"-- VoiceSQL Export | DB: {db} | {datetime.now().isoformat()}\n\n"
                for tname, df in tables_to_export.items():
                    yield f"-- Table: {tname}\n"
                    cur2.execute(f"DESCRIBE `{tname}`")
                    cols_desc = cur2.fetchall()
                    col_defs = [f"  `{c[0]}` {c[1]}" for c in cols_desc]
                    yield f"CREATE TABLE IF NOT EXISTS `{tname}` (\n"
                    yield ",\n".join(col_defs) + "\n);\n\n"
                    cols = list(df.columns)
                    col_list = ", ".join(f"`{c}`" for c in cols)
                    batch = []
                    for _, row in df.iterrows():
                        vals = []
                        for v in row:
                            if v is None or (isinstance(v, float) and str(v) == "nan"): vals.append("NULL")
                            elif isinstance(v, (int, float)): vals.append(str(v))
                            else: vals.append(f"'{str(v).replace(chr(39), chr(39)+chr(39))}'")
                        batch.append(f"({', '.join(vals)})")
                        if len(batch) >= 100:
                            yield f"INSERT INTO `{tname}` ({col_list}) VALUES\n" + ",\n".join(batch) + ";\n"
                            batch = []
                    if batch:
                        yield f"INSERT INTO `{tname}` ({col_list}) VALUES\n" + ",\n".join(batch) + ";\n"
                    yield "\n"
                cur2.close(); conn2.close()
            return Response(stream_with_context(generate_sql_dump()), mimetype="application/octet-stream",
                            headers={"Content-Disposition": f"attachment; filename=export_{db}.sql"})
        return jsonify({"error": "Unknown format"}), 400
    except Exception as e:
        try: cur.close(); conn.close()
        except Exception: pass
        return jsonify({"error": str(e)}), 500


@app.route("/api/health", methods=["GET"])
def health():
    try: conn = _get_conn(); conn.close(); db_ok = True
    except Exception: db_ok = False
    with _sessions_lock: active_sessions = len(_sessions)
    return jsonify({"status": "ok" if db_ok else "degraded", "db": "connected" if db_ok else "error",
                    "whisper": WHISPER_AVAILABLE, "ai": AI_PROVIDER,
                    "model": GROQ_MODEL if AI_PROVIDER == "groq" else AI_PROVIDER,
                    "active_sessions": active_sessions})


if __name__ == "__main__":
    port  = int(os.getenv("PORT", 5000))
    debug = os.getenv("FLASK_DEBUG", "true").lower() == "true"
    print(f"[VoiceSQL] Starting on port {port}  debug={debug}")
    app.run(host="0.0.0.0", port=port, debug=debug)
