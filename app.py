"""
Flask To‑Do App — PyCharm‑ready, sandbox‑safe

This revision adds the features you asked for:
- **Tags** (comma‑oddelené štítky; filter podľa tagu)
- **Archivácia** (skryje úlohu zo zoznamu; samostatný pohľad „Archivované“)
- **Drag & drop zoradenie** (uchop a presuň; ukladá sa `sort_order`)
- **Progress bar** podľa **podúloh** (checklist položky)
- Modern UI + Dark/Light theme prepínač (zostáva)
- Sandbox‑safe spúšťanie (bez reloadera/debuggera) a bez `__file__` závislosti

Project structure you can import into PyCharm:

flask_todo/
├── app.py            # this file
├── requirements.txt  # Flask dependency
└── README.md         # quick start

requirements.txt:
    flask==3.0.3

README.md quick start in PyCharm:
1) Open the folder as a project.
2) Create/confirm a virtualenv interpreter.
3) `pip install -r requirements.txt`
4) Run configuration → Script path: app.py → Run.
5) Open http://127.0.0.1:5000
6) Tests: `python app.py test`
"""
from __future__ import annotations
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Optional, Iterable

from flask import Flask, g, redirect, render_template_string, request, url_for, flash, jsonify

APP_TITLE = "To‑do List"

# ---------------------------- App & Config ---------------------------- #
DEFAULT_DB_PATH = os.path.join(os.getcwd(), "tasks.db")

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("FLASK_SECRET", "dev-secret"),
    DB_PATH=os.environ.get("TASKS_DB_PATH", DEFAULT_DB_PATH),
)

# ---------------------------- DB helpers ---------------------------- #

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    notes TEXT,
    due_date TEXT,                 -- ISO YYYY-MM-DD (nullable)
    tags TEXT,                     -- comma-separated, lowercased
    priority INTEGER NOT NULL DEFAULT 1, -- 0 low, 1 medium, 2 high
    is_done INTEGER NOT NULL DEFAULT 0,
    is_archived INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER,            -- for manual ordering (NULL means auto)
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS subtasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    is_done INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
"""

def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def migrate_schema(conn: sqlite3.Connection) -> None:
    """Bring an existing DB up to date (adds missing columns/tables/indexes).
    Safe to call on every startup.
    """
    conn.row_factory = sqlite3.Row
    # Ensure 'tasks' table exists at least (minimal columns)
    conn.execute("CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, created_at TEXT NOT NULL)")

    # Columns in 'tasks'
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    if "notes" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN notes TEXT")
    if "due_date" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN due_date TEXT")
    if "tags" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN tags TEXT")
    if "priority" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN priority INTEGER NOT NULL DEFAULT 1")
    if "is_done" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN is_done INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE tasks SET is_done=0 WHERE is_done IS NULL")
    if "is_archived" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE tasks SET is_archived=0 WHERE is_archived IS NULL")
    if "sort_order" not in cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN sort_order INTEGER")

    # Ensure subtasks table exists
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subtasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            is_done INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER,
            created_at TEXT NOT NULL,
            FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
        )
        """
    )

    conn.commit()

def ensure_indexes(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_done ON tasks(is_done)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_arch ON tasks(is_archived)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subtasks_task ON subtasks(task_id)")
    conn.commit()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        db_path = app.config["DB_PATH"]
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        g.db = sqlite3.connect(db_path)
        g.db.row_factory = sqlite3.Row
        ensure_schema(g.db)
        migrate_schema(g.db)
        ensure_indexes(g.db)
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()

# ---------------------------- Models ---------------------------- #

@dataclass
class Task:
    id: int
    title: str
    notes: Optional[str]
    due_date: Optional[str]
    tags: Optional[str]
    priority: int
    is_done: bool
    is_archived: bool
    sort_order: Optional[int]
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Task":
        return cls(
            id=row["id"],
            title=row["title"],
            notes=row["notes"],
            due_date=row["due_date"],
            tags=row["tags"],
            priority=int(row["priority"]) if row["priority"] is not None else 1,
            is_done=bool(row["is_done"]),
            is_archived=bool(row["is_archived"]),
            sort_order=row["sort_order"],
            created_at=row["created_at"],
        )

# ---------------------------- Utils ---------------------------- #

def _normalize_tags(s: str) -> str:
    if not s:
        return None
    parts: Iterable[str] = (p.strip().lower() for p in s.split(","))
    uniq = []
    seen = set()
    for p in parts:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    return ",".join(uniq) if uniq else None

# ---------------------------- Routes ---------------------------- #

@app.get("/")
def index():
    db = get_db()
    status = request.args.get("status", "all")  # all | active | completed | archived
    q = request.args.get("q", "").strip()
    tag = request.args.get("tag", "").strip().lower()

    where = ["is_archived = 0"]
    if status == "active":
        where.append("is_done = 0")
    elif status == "completed":
        where.append("is_done = 1")
    elif status == "archived":
        where = ["is_archived = 1"]
    if q:
        where.append("(title LIKE ? OR COALESCE(notes, '') LIKE ?)")
    params: list = []
    if q:
        like = f"%{q}%"
        params.extend([like, like])
    if tag:
        where.append("(',' || COALESCE(tags,'') || ',') LIKE ?")
        params.append(f"%,{tag},%")

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    # Sort: active first, then manual sort_order (if set), then (with due date), then due date, then created desc
    sql = f"""
        SELECT * FROM tasks
        {where_sql}
        ORDER BY is_done ASC,
                 priority DESC,
                 CASE WHEN sort_order IS NULL THEN 1 ELSE 0 END,
                 sort_order ASC,
                 CASE WHEN due_date IS NULL THEN 1 ELSE 0 END,
                 due_date ASC,
                 created_at DESC
    """
    tasks = [Task.from_row(r) for r in db.execute(sql, params).fetchall()]

    # Subtask aggregation for progress bars
    sub_counts = {}
    for r in db.execute(
        "SELECT task_id, COUNT(*) as total, SUM(is_done) as done FROM subtasks GROUP BY task_id"
    ).fetchall():
        sub_counts[r["task_id"]] = (r["done"] or 0, r["total"] or 0)

    # Prefetch subtask items for all tasks (avoid querying from template)
    task_ids = [t.id for t in tasks]
    sub_items = {}
    if task_ids:
        placeholders = ",".join(["?"] * len(task_ids))
        for r in db.execute(
            f"SELECT id, task_id, title, is_done FROM subtasks WHERE task_id IN ({placeholders}) ORDER BY COALESCE(sort_order,9999), created_at",
            task_ids,
        ).fetchall():
            sub_items.setdefault(r["task_id"], []).append({
                "id": r["id"],
                "title": r["title"],
                "is_done": bool(r["is_done"]),
            })

    today = datetime.now(UTC).date().isoformat()
    # Build distinct tag list for filter chips
    tag_rows = db.execute("SELECT tags FROM tasks WHERE tags IS NOT NULL AND tags <> '' GROUP BY tags").fetchall()
    all_tags = set()
    for tr in tag_rows:
        for t in tr["tags"].split(","):
            if t:
                all_tags.add(t)
    tag_list = sorted(all_tags)

    return render_template_string(
        TEMPLATE,
        tasks=tasks,
        status=status,
        q=q,
        tag=tag,
        title=APP_TITLE,
        today=today,
        sub_counts=sub_counts,
        tag_list=tag_list,
        sub_items=sub_items,
    )


@app.post("/add")
def add():
    title = request.form.get("title", "").strip()
    notes = request.form.get("notes", "").strip() or None
    due_date = request.form.get("due_date", "").strip() or None
    tags = _normalize_tags(request.form.get("tags", ""))

    if not title:
        flash("Zadaj názov úlohy.", "warning")
        return redirect(url_for("index"))

    db = get_db()
    db.execute(
        "INSERT INTO tasks (title, notes, due_date, tags, priority, is_done, is_archived, created_at) VALUES (?, ?, ?, ?, ?, 0, 0, ?)",
        (title, notes, due_date, tags, int(request.form.get("priority", 1)), datetime.now(UTC).isoformat(timespec="seconds")),
    )
    db.commit()
    flash("Úloha pridaná.", "success")
    return redirect(url_for("index"))


@app.post("/toggle/<int:task_id>")
def toggle(task_id: int):
    db = get_db()
    cur = db.execute("SELECT is_done FROM tasks WHERE id=?", (task_id,)).fetchone()
    if cur is None:
        flash("Úloha neexistuje.", "danger")
    else:
        new_val = 0 if cur["is_done"] else 1
        db.execute("UPDATE tasks SET is_done=? WHERE id=?", (new_val, task_id))
        db.commit()
    return redirect(request.referrer or url_for("index"))


@app.post("/archive/<int:task_id>")
def archive(task_id: int):
    db = get_db()
    db.execute("UPDATE tasks SET is_archived = 1 WHERE id=?", (task_id,))
    db.commit()
    flash("Úloha archivovaná.", "info")
    return redirect(request.referrer or url_for("index"))


@app.post("/unarchive/<int:task_id>")
def unarchive(task_id: int):
    db = get_db()
    db.execute("UPDATE tasks SET is_archived = 0 WHERE id=?", (task_id,))
    db.commit()
    flash("Úloha vrátená zo archívu.", "success")
    return redirect(request.referrer or url_for("index"))


@app.post("/delete/<int:task_id>")
def delete(task_id: int):
    db = get_db()
    db.execute("DELETE FROM tasks WHERE id=?", (task_id,))
    db.commit()
    flash("Úloha zmazaná.", "info")
    return redirect(request.referrer or url_for("index"))


@app.post("/edit/<int:task_id>")
def edit(task_id: int):
    title = request.form.get("title", "").strip()
    notes = request.form.get("notes", "").strip() or None
    due_date = request.form.get("due_date", "").strip() or None
    tags = _normalize_tags(request.form.get("tags", ""))

    if not title:
        flash("Názov nemôže byť prázdny.", "warning")
        return redirect(request.referrer or url_for("index"))

    db = get_db()
    db.execute(
        "UPDATE tasks SET title=?, notes=?, due_date=?, tags=?, priority=? WHERE id=?",
        (title, notes, due_date, tags, int(request.form.get("priority", 1)), task_id),
    )
    db.commit()
    flash("Úloha upravená.", "success")
    return redirect(url_for("index"))


# -------- Subtasks (checklist) -------- #
@app.post("/subadd/<int:task_id>")
def sub_add(task_id: int):
    title = request.form.get("sub_title", "").strip()
    if not title:
        flash("Zadaj názov podúlohy.", "warning")
        return redirect(request.referrer or url_for("index"))
    db = get_db()
    db.execute(
        "INSERT INTO subtasks (task_id, title, is_done, created_at) VALUES (?, ?, 0, ?)",
        (task_id, title, datetime.now(UTC).isoformat(timespec="seconds")),
    )
    db.commit()
    return redirect(request.referrer or url_for("index"))


@app.post("/subtoggle/<int:sub_id>")
def sub_toggle(sub_id: int):
    db = get_db()
    cur = db.execute("SELECT is_done FROM subtasks WHERE id=?", (sub_id,)).fetchone()
    if cur is not None:
        new_val = 0 if cur["is_done"] else 1
        db.execute("UPDATE subtasks SET is_done=? WHERE id=?", (new_val, sub_id))
        db.commit()
    return redirect(request.referrer or url_for("index"))


@app.post("/subdelete/<int:sub_id>")
def sub_delete(sub_id: int):
    db = get_db()
    db.execute("DELETE FROM subtasks WHERE id=?", (sub_id,))
    db.commit()
    return redirect(request.referrer or url_for("index"))


# -------- Drag & drop ordering (tasks) -------- #
@app.post("/reorder")
def reorder():
    """Accepts a comma-separated list of task ids in the desired order for the current view.
    Example body: order=3,2,5,1
    """
    order_csv = request.form.get("order", "")
    try:
        ids = [int(x) for x in order_csv.split(",") if x.strip().isdigit()]
    except Exception:
        return jsonify({"ok": False, "error": "invalid order"}), 400
    if not ids:
        return jsonify({"ok": False, "error": "empty order"}), 400
    db = get_db()
    for idx, task_id in enumerate(ids):
        db.execute("UPDATE tasks SET sort_order=? WHERE id=?", (idx, task_id))
    db.commit()
    return jsonify({"ok": True})


# -------- Drag & drop ordering (subtasks) -------- #
@app.post("/subreorder/<int:task_id>")
def subreorder(task_id: int):
    order_csv = request.form.get("order", "")
    try:
        ids = [int(x) for x in order_csv.split(",") if x.strip().isdigit()]
    except Exception:
        return jsonify({"ok": False, "error": "invalid order"}), 400
    if not ids:
        return jsonify({"ok": False, "error": "empty order"}), 400
    db = get_db()
    for idx, sid in enumerate(ids):
        db.execute("UPDATE subtasks SET sort_order=? WHERE id=? AND task_id=?", (idx, sid, task_id))
    db.commit()
    return jsonify({"ok": True})


# ---------------------------- Template ---------------------------- #

TEMPLATE = r"""
<!doctype html>
<html lang="sk" data-bs-theme="light">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{{ title }}</title>
    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
    <style>
      :root { --bg-grad: linear-gradient(135deg, rgba(99,102,241,.12), rgba(16,185,129,.12)); }
      [data-bs-theme="dark"] { --bg-grad: linear-gradient(135deg, rgba(99,102,241,.2), rgba(16,185,129,.2)); }
      body { min-height: 100vh; background: var(--bg-grad); }
      .task-done { text-decoration: line-through; opacity: .75; }
      .nowrap { white-space: nowrap; }
      .glass { backdrop-filter: blur(6px); background: rgba(255,255,255,.65); }
      [data-bs-theme="dark"] .glass { background: rgba(0,0,0,.35); }
      .shadow-soft { box-shadow: 0 10px 30px rgba(0,0,0,.08); }
      .drag-handle { cursor: grab; }
    .navbar .nav-link{padding-top:.25rem;padding-bottom:.25rem}
    </style>
  </head>
  <body class="d-flex align-items-start justify-content-center">
    <div class="container py-4 d-flex justify-content-center">
      <div class="col-12 col-lg-8" style="max-width: 960px">
        <!-- Navbar / Menu -->
        <nav class="navbar navbar-expand-lg glass border rounded-3 px-4 py-2 mb-4 shadow-soft w-100">
          <a class="navbar-brand" href="{{ url_for('index') }}">✅ {{ title }}</a>
          <button class="navbar-toggler" type="button" data-bs-toggle="collapse" data-bs-target="#nav" aria-controls="nav" aria-expanded="false" aria-label="Toggle navigation">
            <span class="navbar-toggler-icon"></span>
          </button>
          <div class="collapse navbar-collapse align-items-center" id="nav">
            <ul class="navbar-nav me-3 mb-2 mb-lg-0">
              <li class="nav-item"><a id="navAddLink" class="nav-link" href="#add">Pridať úlohu</a></li>
              <li class="nav-item"><a class="nav-link {{ 'active' if status=='all' else '' }}" href="?status=all">Všetko</a></li>
              <li class="nav-item"><a class="nav-link {{ 'active' if status=='active' else '' }}" href="?status=active">Aktívne</a></li>
              <li class="nav-item"><a class="nav-link {{ 'active' if status=='completed' else '' }}" href="?status=completed">Hotové</a></li>
              <li class="nav-item"><a class="nav-link {{ 'active' if status=='archived' else '' }}" href="?status=archived">Archivované</a></li>
            </ul>
            <form class="d-flex me-0 ms-auto align-items-center" method="get">
              <input type="hidden" name="status" value="{{ status }}">
              <input class="form-control form-control-sm me-2" name="q" value="{{ q }}" placeholder="Hľadať…">
              <button class="btn btn-sm btn-outline-secondary">Hľadaj</button>
            </form>
            <!-- Theme switcher -->
            <div class="form-check form-switch">
              <input class="form-check-input" type="checkbox" id="themeToggle">
              <label class="form-check-label small" for="themeToggle">Dark mode</label>
            </div>
          </div>
        </nav>

        {# Tag chips #}
        {% if tag_list %}
        <div class="mb-3 d-flex flex-wrap gap-2">
          <a class="btn btn-sm {{ 'btn-primary' if not tag else 'btn-outline-primary' }}" href="?status={{ status }}">Všetky tagy</a>
          {% for t in tag_list %}
            <a class="btn btn-sm {{ 'btn-primary' if tag==t else 'btn-outline-primary' }}" href="?status={{ status }}&tag={{ t }}">#{{ t }}</a>
          {% endfor %}
        </div>
        {% endif %}

        <!-- Toast container -->
        <div class="position-fixed top-0 end-0 p-3" style="z-index: 1080">
          <div id="toastStack" class="toast-container"></div>
        </div>
        {% set flashed = get_flashed_messages(with_categories=true) %}
        <div id="flashData" data-messages='{{ flashed|tojson }}' hidden></div>

        <!-- Add form -->
        <div id="add" class="card shadow-soft border-0 mb-4">
          <div class="card-header">Pridať úlohu</div>
          <form class="card-body" method="post" action="{{ url_for('add') }}">
            <div class="row g-3 align-items-end">
              <div class="col-md-4">
                <label class="form-label" for="title">Názov</label>
                <input required class="form-control" id="title" name="title" placeholder="Napísať CV, kúpiť kávu…">
              </div>
              <div class="col-md-3">
                <label class="form-label" for="due_date">Termín</label>
                <input type="date" class="form-control" id="due_date" name="due_date">
              </div>
              <div class="col-md-3">
                <label class="form-label" for="tags">Tagy</label>
                <input class="form-control" id="tags" name="tags" placeholder="napr. práca,domov">
              </div>
              <div class="col-md-2">
                <label class="form-label" for="priority">Priorita</label>
                <select class="form-select" id="priority" name="priority">
                  <option value="2">High</option>
                  <option value="1" selected>Medium</option>
                  <option value="0">Low</option>
                </select>
              </div>
              <div class="col-md-1 d-flex align-items-end justify-content-end">
                <button class="btn btn-primary">Pridať</button>
              </div>
              <div class="col-12">
                <label class="form-label" for="notes">Poznámka</label>
                <input class="form-control" id="notes" name="notes" placeholder="voliteľné detaily">
              </div>
            </div>
          </form>
        </div>

        <!-- List -->
        <div class="card shadow-soft border-0">
          <div class="card-header d-flex justify-content-between align-items-center">
            <span>Zoznam úloh</span>
            <div class="btn-group btn-group-sm" role="group">
              <a class="btn btn-{{ 'primary' if status=='all' else 'outline-primary' }}" href="?status=all">Všetko</a>
              <a class="btn btn-{{ 'primary' if status=='active' else 'outline-primary' }}" href="?status=active">Aktívne</a>
              <a class="btn btn-{{ 'primary' if status=='completed' else 'outline-primary' }}" href="?status=completed">Hotové</a>
              <a class="btn btn-{{ 'primary' if status=='archived' else 'outline-primary' }}" href="?status=archived">Archivované</a>
            </div>
          </div>
          <div id="taskList" class="list-group list-group-flush">
            {% if tasks %}
              {% for t in tasks %}
                {% set overdue = (t.due_date and (not t.is_done) and (t.due_date < today)) %}
                <div class="list-group-item py-3" draggable="true" data-id="{{ t.id }}">
                  <div class="d-flex align-items-center justify-content-between">
                    <div class="me-3 flex-grow-1">
                      <div class="d-flex align-items-center gap-2">
                        <span class="drag-handle text-muted" title="Presunúť">☰</span>
                        <form method="post" action="{{ url_for('toggle', task_id=t.id) }}" class="m-0">
                          <button class="btn btn-sm btn-{{ 'success' if t.is_done else 'outline-success' }}" title="Prepnúť stav">{{ '✓' if t.is_done else '○' }}</button>
                        </form>
                        <strong class="{{ 'task-done' if t.is_done }}">{{ t.title }}</strong>
                        {% if t.priority is not none %}
                          <span class="badge {{ 'text-bg-danger' if t.priority==2 else ('text-bg-warning' if t.priority==1 else 'text-bg-secondary') }} ms-1">{{ 'High' if t.priority==2 else ('Medium' if t.priority==1 else 'Low') }}</span>
                        {% endif %}
                        {% if t.due_date %}
                          <span class="badge text-bg-{{ 'secondary' if t.is_done else ( 'danger' if overdue else 'warning' ) }} ms-2 nowrap">Do {{ t.due_date }}</span>
                        {% endif %}
                        {% if t.tags %}
                          {% for tg in t.tags.split(',') %}
                            <a class="badge rounded-pill text-bg-info text-decoration-none" href="?status={{ status }}&tag={{ tg }}">#{{ tg }}</a>
                          {% endfor %}
                        {% endif %}
                      </div>
                      {% if sub_counts.get(t.id) %}
                        {% set done, total = sub_counts.get(t.id) %}
                        {% set pct = ((100*done/total)|int) if total else 0 %}
                        {% set pcls = 'bg-danger' if pct < 34 else ('bg-warning' if pct < 67 else ('bg-info' if pct < 100 else 'bg-success')) %}
                        <div class="progress mt-2" role="progressbar" aria-valuenow="{{ pct }}" aria-valuemin="0" aria-valuemax="100">
                          <div class="progress-bar {{ pcls }}" style="width: {{ pct }}%">{{ pct }}%</div>
                        </div>
                      {% endif %}
                      {% if t.notes %}
                        <div class="text-muted small mt-2">{{ t.notes }}</div>
                      {% endif %}
                    </div>
                    <div class="d-flex gap-2">
                      {% if status != 'archived' %}
                        <form method="post" action="{{ url_for('archive', task_id=t.id) }}" class="m-0">
                          <button class="btn btn-sm btn-outline-secondary" title="Archivovať">Archivovať</button>
                        </form>
                      {% else %}
                        <form method="post" action="{{ url_for('unarchive', task_id=t.id) }}" class="m-0">
                          <button class="btn btn-sm btn-outline-secondary" title="Vrátiť">Vrátiť</button>
                        </form>
                      {% endif %}
                      <button class="btn btn-sm btn-outline-primary" data-bs-toggle="modal" data-bs-target="#editModal{{ t.id }}">Upraviť</button>
                      <form method="post" action="{{ url_for('delete', task_id=t.id) }}" onsubmit="return confirm('Zmazať úlohu?')">
                        <button class="btn btn-sm btn-outline-danger">Zmazať</button>
                      </form>
                    </div>
                  </div>

                  {# Subtasks quick list #}
                  <div class="mt-3 ps-4" data-taskid="{{ t.id }}">
                    <div class="sublist" id="sublist-{{ t.id }}">
                    {% for s in sub_items.get(t.id, []) %}
                      <div class="d-flex align-items-center gap-2 mb-1 subitem" draggable="true" data-id="{{ s.id }}">
                        <span class="drag-handle text-muted" title="Presunúť">⋮⋮</span>
                        <form method="post" action="{{ url_for('sub_toggle', sub_id=s.id) }}" class="m-0">
                          <button class="btn btn-xs btn-{{ 'success' if s.is_done else 'outline-success' }}">{{ '✓' if s.is_done else '○' }}</button>
                        </form>
                        <span class="small {{ 'text-decoration-line-through text-muted' if s.is_done }}">{{ s.title }}</span>
                        <form method="post" action="{{ url_for('sub_delete', sub_id=s.id) }}" class="m-0 ms-2">
                          <button class="btn btn-xs btn-outline-danger">×</button>
                        </form>
                      </div>
                    {% endfor %}
                    </div>
                    <form method="post" action="{{ url_for('sub_add', task_id=t.id) }}" class="mt-2 d-flex gap-2">
                      <input class="form-control form-control-sm" name="sub_title" placeholder="Pridať podúlohu…">
                      <button class="btn btn-sm btn-outline-primary">Pridať</button>
                    </form>
                  </div>

                  <!-- Edit Modal -->
                  <div class="modal fade" id="editModal{{ t.id }}" tabindex="-1" aria-hidden="true">
                    <div class="modal-dialog">
                      <div class="modal-content">
                        <form method="post" action="{{ url_for('edit', task_id=t.id) }}">
                          <div class="modal-header">
                            <h5 class="modal-title">Upraviť úlohu</h5>
                            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                          </div>
                          <div class="modal-body">
                            <div class="mb-3">
                              <label class="form-label" for="title{{ t.id }}">Názov</label>
                              <input class="form-control" id="title{{ t.id }}" name="title" value="{{ t.title }}" required>
                            </div>
                            <div class="mb-3">
                              <label class="form-label" for="due_date{{ t.id }}">Termín</label>
                              <input type="date" class="form-control" id="due_date{{ t.id }}" name="due_date" value="{{ t.due_date or '' }}">
                            </div>
                            <div class="mb-3">
                              <label class="form-label" for="tags{{ t.id }}">Tagy (čiarkou)</label>
                              <input class="form-control" id="tags{{ t.id }}" name="tags" value="{{ t.tags or '' }}">
                            </div>
                            <div class="mb-3">
                              <label class="form-label" for="priority{{ t.id }}">Priorita</label>
                              <select class="form-select" id="priority{{ t.id }}" name="priority">
                                <option value="2" {{ 'selected' if t.priority==2 else '' }}>High</option>
                                <option value="1" {{ 'selected' if t.priority==1 else '' }}>Medium</option>
                                <option value="0" {{ 'selected' if t.priority==0 else '' }}>Low</option>
                              </select>
                            </div>
                            <div class="mb-3">
                              <label class="form-label" for="notes{{ t.id }}">Poznámka</label>
                              <textarea class="form-control" id="notes{{ t.id }}" name="notes" rows="3">{{ t.notes or '' }}</textarea>
                            </div>
                          </div>
                          <div class="modal-footer">
                            <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">Zavrieť</button>
                            <button class="btn btn-primary">Uložiť</button>
                          </div>
                        </form>
                      </div>
                    </div>
                  </div>
                </div>
              {% endfor %}
            {% else %}
              <div class="list-group-item">
                <div class="alert alert-light border m-0">Zatiaľ žiadne úlohy. Skús pridať prvú vyššie. 🙂</div>
              </div>
            {% endif %}
          </div>
        </div>

        <p class="text-center text-muted small mt-4">Vyrobené F.K. © {{ today[:4] }}</p>
      </div>
    </div>

    <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"></script>
    <script>
      // Theme init & toggle (remembers choice)
      (function() {
        const KEY = 'theme';
        const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
        const stored = localStorage.getItem(KEY) || (prefersDark ? 'dark' : 'light');
        const root = document.documentElement;
        root.setAttribute('data-bs-theme', stored);
        const switcher = document.getElementById('themeToggle');
        if (switcher) {
          switcher.checked = stored === 'dark';
          switcher.addEventListener('change', function() {
            const t = this.checked ? 'dark' : 'light';
            root.setAttribute('data-bs-theme', t);
            localStorage.setItem(KEY, t);
          });
        }
      })();

      // Simple HTML5 drag & drop ordering (tasks)
      (function() {
        const list = document.getElementById('taskList');
        if (!list) return;
        let dragEl = null;
        list.addEventListener('dragstart', (e) => {
          const item = e.target.closest('.list-group-item');
          if (!item) return;
          dragEl = item;
          e.dataTransfer.effectAllowed = 'move';
        });
        list.addEventListener('dragover', (e) => {
          e.preventDefault();
          const item = e.target.closest('.list-group-item');
          if (!item || item === dragEl) return;
          const rect = item.getBoundingClientRect();
          const before = (e.clientY - rect.top) < (rect.height/2);
          list.insertBefore(dragEl, before ? item : item.nextSibling);
        });
        list.addEventListener('drop', async (e) => {
          e.preventDefault();
          const ids = Array.from(list.querySelectorAll('.list-group-item')).map(el => el.dataset.id);
          const form = new FormData();
          form.append('order', ids.join(','));
          try { await fetch('{{ url_for('reorder') }}', { method: 'POST', body: form }); } catch {}
        });
      })();

      // Drag & drop ordering (subtasks) per task
      (function() {
        document.querySelectorAll('.sublist').forEach((sublist) => {
          let dragEl = null;
          sublist.addEventListener('dragstart', (e) => {
            const item = e.target.closest('.subitem');
            if (!item) return; dragEl = item; e.dataTransfer.effectAllowed = 'move';
          });
          sublist.addEventListener('dragover', (e) => {
            e.preventDefault();
            const item = e.target.closest('.subitem');
            if (!item || item === dragEl) return;
            const rect = item.getBoundingClientRect();
            const before = (e.clientY - rect.top) < (rect.height/2);
            sublist.insertBefore(dragEl, before ? item : item.nextSibling);
          });
          sublist.addEventListener('drop', async (e) => {
            e.preventDefault();
            const taskId = sublist.parentElement.getAttribute('data-taskid');
            const ids = Array.from(sublist.querySelectorAll('.subitem')).map(el => el.dataset.id);
            const form = new FormData(); form.append('order', ids.join(','));
            try { await fetch(`/subreorder/${taskId}`, { method: 'POST', body: form }); } catch {}
          });
        });
      })();

      // Toast flash messages
      (function(){
        const holder = document.getElementById('toastStack');
        const flashData = document.getElementById('flashData');
        if (!holder || !flashData) return;
        const items = JSON.parse(flashData.dataset.messages || '[]');
        items.forEach(([category, message]) => {
          const toast = document.createElement('div');
          toast.className = 'toast align-items-center text-bg-' + (category==='success'?'success':category==='info'?'info':category==='warning'?'warning':'danger');
          toast.setAttribute('role','alert'); toast.setAttribute('aria-live','assertive'); toast.setAttribute('aria-atomic','true');
          toast.innerHTML = `<div class="d-flex"><div class="toast-body">${message}</div><button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Close"></button></div>`;
          holder.appendChild(toast);
          const t = new bootstrap.Toast(toast, { delay: 2200 }); t.show();
        });
      })();

      // "Pridať úlohu" v headeri: smooth scroll + focus + zavrieť mobilné menu
      (function() {
        const link = document.getElementById('navAddLink');
        if (!link) return;
        link.addEventListener('click', function(e){
          e.preventDefault();
          const target = document.getElementById('add');
          if (target) target.scrollIntoView({behavior: 'smooth', block: 'start'});
          const title = document.getElementById('title');
          if (title) setTimeout(() => title.focus(), 250);
          const nav = document.getElementById('nav');
          if (nav && nav.classList.contains('show') && window.bootstrap) {
            const c = window.bootstrap.Collapse.getOrCreateInstance(nav);
            c.hide();
          }
        });
      })();
    </script>
  </body>
</html>
"""

# ---------------------------- Tests ---------------------------- #

def run_tests() -> None:
    """Functional tests using Flask test client.
    Run with: python app.py test
    """
    import tempfile
    import unittest

    class ToDoAppTestCase(unittest.TestCase):
        def setUp(self):
            self.tmp = tempfile.TemporaryDirectory()
            app.config.update(TESTING=True, DB_PATH=os.path.join(self.tmp.name, "tasks.db"))
            self.client = app.test_client()

        def tearDown(self):
            self.tmp.cleanup()

        def test_empty_list(self):
            resp = self.client.get("/")
            self.assertEqual(resp.status_code, 200)
            self.assertIn("Zatiaľ žiadne úlohy", resp.get_data(as_text=True))

        def test_add_and_list(self):
            self.client.post("/add", data={"title": "Kúpiť kávu", "notes": "espresso", "due_date": "2025-09-19", "tags": "domov, nákup"}, follow_redirects=True)
            page = self.client.get("/").get_data(as_text=True)
            self.assertIn("Kúpiť kávu", page)
            self.assertIn("Do 2025-09-19", page)
            self.assertIn("espresso", page)
            self.assertIn("#domov", page)

        def test_toggle_and_filters(self):
            self.client.post("/add", data={"title": "Test úloha"}, follow_redirects=True)
            self.client.post("/toggle/1", follow_redirects=True)  # mark done
            completed_page = self.client.get("/?status=completed").get_data(as_text=True)
            active_page = self.client.get("/?status=active").get_data(as_text=True)
            self.assertIn("Test úloha", completed_page)
            self.assertNotIn("Test úloha", active_page)

        def test_edit(self):
            self.client.post("/add", data={"title": "Starý názov"}, follow_redirects=True)
            self.client.post("/edit/1", data={"title": "Nový názov", "notes": "pozn.", "due_date": "2025-12-31", "tags": "práca", "priority": "2"}, follow_redirects=True)
            page = self.client.get("/").get_data(as_text=True)
            self.assertIn("Nový názov", page)
            self.assertIn("Do 2025-12-31", page)
            self.assertIn("#práca", page)

        def test_delete(self):
            self.client.post("/add", data={"title": "Zmazať ma"}, follow_redirects=True)
            self.client.post("/delete/1", follow_redirects=True)
            page = self.client.get("/").get_data(as_text=True)
            self.assertNotIn("Zmazať ma", page)

        def test_search(self):
            self.client.post("/add", data={"title": "alpha"}, follow_redirects=True)
            self.client.post("/add", data={"title": "beta"}, follow_redirects=True)
            page = self.client.get("/?q=alpha").get_data(as_text=True)
            self.assertIn("alpha", page)
            self.assertNotIn("beta", page)

        def test_validation_empty_title(self):
            page = self.client.post("/add", data={"title": "   "}, follow_redirects=True).get_data(as_text=True)
            self.assertIn("Zadaj názov úlohy.", page)

        def test_completed_sorted_last_and_struck(self):
            self.client.post("/add", data={"title": "B - aktívna"}, follow_redirects=True)
            self.client.post("/add", data={"title": "A - hotová"}, follow_redirects=True)
            self.client.post("/toggle/2", follow_redirects=True)
            page = self.client.get("/").get_data(as_text=True)
            idx_active = page.find("B - aktívna")
            idx_done = page.find("A - hotová")
            self.assertNotEqual(idx_active, -1)
            self.assertNotEqual(idx_done, -1)
            self.assertLess(idx_active, idx_done)
            self.assertIn("task-done", page)

        def test_order_by_due_date(self):
            self.client.post("/add", data={"title": "S dátumom", "due_date": "2025-01-01"}, follow_redirects=True)
            self.client.post("/add", data={"title": "Bez dátumu"}, follow_redirects=True)
            page = self.client.get("/").get_data(as_text=True)
            i_due = page.find("S dátumom")
            i_nodue = page.find("Bez dátumu")
            self.assertNotEqual(i_due, -1)
            self.assertNotEqual(i_nodue, -1)
            self.assertLess(i_due, i_nodue)

        def test_toggle_nonexistent(self):
            page = self.client.post("/toggle/999", follow_redirects=True).get_data(as_text=True)
            self.assertIn("Úloha neexistuje.", page)

        # New: tags filter
        def test_tags_filter(self):
            self.client.post("/add", data={"title": "upratať", "tags": "domov"}, follow_redirects=True)
            self.client.post("/add", data={"title": "správa do práce", "tags": "práca"}, follow_redirects=True)
            page_domov = self.client.get("/?status=all&tag=domov").get_data(as_text=True)
            self.assertIn("upratať", page_domov)
            self.assertNotIn("správa do práce", page_domov)

        def test_subtasks_crud(self):
            self.client.post("/add", data={"title": "Hlavná úloha"}, follow_redirects=True)
            self.client.post("/subadd/1", data={"sub_title": "krok 1"}, follow_redirects=True)
            self.client.post("/subadd/1", data={"sub_title": "krok 2"}, follow_redirects=True)
            page = self.client.get("/").get_data(as_text=True)
            self.assertIn("krok 1", page)
            self.assertIn("krok 2", page)
            self.client.post("/subtoggle/1", follow_redirects=True)
            page = self.client.get("/").get_data(as_text=True)
            self.assertIn("text-decoration-line-through", page)
            self.client.post("/subdelete/2", follow_redirects=True)
            page = self.client.get("/").get_data(as_text=True)
            self.assertNotIn("krok 2", page)

        def test_reorder_endpoint(self):
            self.client.post("/add", data={"title": "1"}, follow_redirects=True)
            self.client.post("/add", data={"title": "2"}, follow_redirects=True)
            self.client.post("/add", data={"title": "3"}, follow_redirects=True)
            resp = self.client.post("/reorder", data={"order": "3,2,1"})
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"ok", resp.data)

        def test_archive_and_unarchive(self):
            self.client.post("/add", data={"title": "Archivuj ma"}, follow_redirects=True)
            self.client.post("/archive/1", follow_redirects=True)
            arch_page = self.client.get("/?status=archived").get_data(as_text=True)
            self.assertIn("Archivuj ma", arch_page)
            self.client.post("/unarchive/1", follow_redirects=True)
            all_page = self.client.get("/?status=all").get_data(as_text=True)
            self.assertIn("Archivuj ma", all_page)

    # spustenie testov
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ToDoAppTestCase)
    runner = unittest.TextTestRunner(verbosity=2)
    runner.run(suite)


def _run_server():
    # Bez debug/reloadera (sandbox-safe)
    app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=False)


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1].lower() == "test":
        run_tests()
    else:
        _run_server()
