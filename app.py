import os
from datetime import date, datetime
from flask import Flask, jsonify, render_template, request
from database import get_connection, init_db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, instance_path=os.path.join(BASE_DIR, "instance"))

GRADE_POINTS_MAP = {
    "A+": 4.00,
    "A": 3.75,
    "B+": 3.50,
    "B": 3.00,
    "C+": 2.50,
    "C": 2.00,
    "D+": 1.50,
    "D": 1.00,
    "F": 0.00,
}


@app.route("/")
def index():
    return render_template("index.html")


# ---------------- Dashboard Summary ----------------
@app.route("/api/summary", methods=["GET"])
def get_summary():
    conn = get_connection()
    today_str = date.today().isoformat()

    total_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    completed_tasks = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE status = 'Completed'"
    ).fetchone()[0]
    pending_tasks = total_tasks - completed_tasks

    assignments = conn.execute("SELECT due_date, status FROM assignments").fetchall()
    upcoming_assignments = 0
    overdue_assignments = 0
    for a in assignments:
        if a["status"] != "Submitted":
            if a["due_date"] < today_str:
                overdue_assignments += 1
            else:
                upcoming_assignments += 1

    courses = conn.execute(
        "SELECT credit_hours, grade_points FROM gpa_courses"
    ).fetchall()
    total_credits = sum(c["credit_hours"] for c in courses)
    total_quality_points = sum(c["credit_hours"] * c["grade_points"] for c in courses)
    gpa = round(total_quality_points / total_credits, 2) if total_credits > 0 else 0.00

    conn.close()
    return jsonify({
        "total_tasks": total_tasks,
        "completed_tasks": completed_tasks,
        "pending_tasks": pending_tasks,
        "upcoming_assignments": upcoming_assignments,
        "overdue_assignments": overdue_assignments,
        "gpa": gpa,
        "total_credits": total_credits,
    })


# ---------------- Feature 1: Tasks ----------------
@app.route("/api/tasks", methods=["GET"])
def list_tasks():
    status = request.args.get("status", "").strip()
    priority = request.args.get("priority", "").strip()
    search = request.args.get("search", "").strip()

    query = "SELECT * FROM tasks WHERE 1=1"
    params = []
    if status:
        query += " AND status = ?"
        params.append(status)
    if priority:
        query += " AND priority = ?"
        params.append(priority)
    if search:
        query += " AND (title LIKE ? OR course_name LIKE ?)"
        params.extend([f"%{search}%", f"%{search}%"])

    query += " ORDER BY CASE WHEN status = 'Pending' THEN 0 ELSE 1 END, id DESC"

    conn = get_connection()
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/tasks", methods=["POST"])
def create_task():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    course_name = (data.get("course_name") or "").strip()
    priority = (data.get("priority") or "Medium").strip()

    if not title or not course_name:
        return jsonify({"error": "Task title and course name are required."}), 400
    if priority not in ("High", "Medium", "Low"):
        priority = "Medium"

    conn = get_connection()
    cursor = conn.execute(
        "INSERT INTO tasks (title, course_name, priority, status) VALUES (?, ?, ?, 'Pending')",
        (title, course_name, priority),
    )
    conn.commit()
    new_id = cursor.lastrowid
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (new_id,)).fetchone()
    conn.close()
    return jsonify(dict(row)), 201


@app.route("/api/tasks/<int:task_id>", methods=["PATCH"])
def update_task(task_id):
    data = request.get_json(silent=True) or {}
    conn = get_connection()
    existing = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"error": "Task not found."}), 404

    title = (data.get("title") or existing["title"]).strip()
    course_name = (data.get("course_name") or existing["course_name"]).strip()
    priority = data.get("priority", existing["priority"])
    status = data.get("status", existing["status"])

    if status not in ("Pending", "Completed"):
        status = existing["status"]
    if priority not in ("High", "Medium", "Low"):
        priority = existing["priority"]

    conn.execute(
        "UPDATE tasks SET title = ?, course_name = ?, priority = ?, status = ? WHERE id = ?",
        (title, course_name, priority, status, task_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    conn.close()
    return jsonify(dict(updated))


@app.route("/api/tasks/<int:task_id>", methods=["DELETE"])
def delete_task(task_id):
    conn = get_connection()
    cursor = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()
    if cursor.rowcount == 0:
        return jsonify({"error": "Task not found."}), 404
    return jsonify({"deleted": task_id})


# ---------------- Feature 2: Assignment Deadlines ----------------
@app.route("/api/assignments", methods=["GET"])
def list_assignments():
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM assignments ORDER BY CASE WHEN status = 'Pending' THEN 0 ELSE 1 END, due_date ASC"
    ).fetchall()
    conn.close()

    today = date.today()
    result = []
    for row in rows:
        item = dict(row)
        try:
            due = datetime.strptime(item["due_date"], "%Y-%m-%d").date()
            days_left = (due - today).days
        except ValueError:
            days_left = 0
        item["days_left"] = days_left
        item["is_overdue"] = item["status"] != "Submitted" and days_left < 0
        item["is_due_soon"] = item["status"] != "Submitted" and 0 <= days_left <= 3
        result.append(item)
    return jsonify(result)


@app.route("/api/assignments", methods=["POST"])
def create_assignment():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    course_name = (data.get("course_name") or "").strip()
    due_date = (data.get("due_date") or "").strip()
    priority = (data.get("priority") or "Medium").strip()
    notes = (data.get("notes") or "").strip()

    if not title or not course_name or not due_date:
        return jsonify({"error": "Title, course name, and due date are required."}), 400
    try:
        datetime.strptime(due_date, "%Y-%m-%d")
    except ValueError:
        return jsonify({"error": "Invalid date format. Use YYYY-MM-DD."}), 400

    if priority not in ("High", "Medium", "Low"):
        priority = "Medium"

    conn = get_connection()
    cursor = conn.execute(
        """
        INSERT INTO assignments (title, course_name, due_date, priority, status, notes)
        VALUES (?, ?, ?, ?, 'Pending', ?)
        """,
        (title, course_name, due_date, priority, notes),
    )
    conn.commit()
    new_id = cursor.lastrowid
    row = conn.execute("SELECT * FROM assignments WHERE id = ?", (new_id,)).fetchone()
    conn.close()
    return jsonify(dict(row)), 201


@app.route("/api/assignments/<int:assignment_id>", methods=["PATCH"])
def update_assignment(assignment_id):
    data = request.get_json(silent=True) or {}
    conn = get_connection()
    existing = conn.execute(
        "SELECT * FROM assignments WHERE id = ?", (assignment_id,)
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"error": "Assignment not found."}), 404

    status = data.get("status", existing["status"])
    if status not in ("Pending", "Submitted"):
        status = existing["status"]

    conn.execute(
        "UPDATE assignments SET status = ? WHERE id = ?",
        (status, assignment_id),
    )
    conn.commit()
    updated = conn.execute(
        "SELECT * FROM assignments WHERE id = ?", (assignment_id,)
    ).fetchone()
    conn.close()
    return jsonify(dict(updated))


@app.route("/api/assignments/<int:assignment_id>", methods=["DELETE"])
def delete_assignment(assignment_id):
    conn = get_connection()
    cursor = conn.execute("DELETE FROM assignments WHERE id = ?", (assignment_id,))
    conn.commit()
    conn.close()
    if cursor.rowcount == 0:
        return jsonify({"error": "Assignment not found."}), 404
    return jsonify({"deleted": assignment_id})


# ---------------- Feature 3: GPA Calculator ----------------
@app.route("/api/gpa", methods=["GET"])
def get_gpa():
    conn = get_connection()
    rows = conn.execute("SELECT * FROM gpa_courses ORDER BY id DESC").fetchall()
    conn.close()

    courses = [dict(row) for row in rows]
    total_credits = sum(c["credit_hours"] for c in courses)
    total_points = sum(c["credit_hours"] * c["grade_points"] for c in courses)
    gpa = round(total_points / total_credits, 2) if total_credits > 0 else 0.00

    return jsonify({
        "courses": courses,
        "total_credits": total_credits,
        "total_quality_points": round(total_points, 2),
        "gpa": gpa,
    })


@app.route("/api/gpa", methods=["POST"])
def add_gpa_course():
    data = request.get_json(silent=True) or {}
    course_name = (data.get("course_name") or "").strip()
    grade_letter = (data.get("grade_letter") or "").strip().upper()
    semester = (data.get("semester") or "Current").strip()

    try:
        credit_hours = float(data.get("credit_hours", 0))
    except (TypeError, ValueError):
        credit_hours = 0

    if not course_name or credit_hours <= 0 or grade_letter not in GRADE_POINTS_MAP:
        return jsonify({"error": "Valid course name, positive credit hours, and grade letter are required."}), 400

    grade_points = GRADE_POINTS_MAP[grade_letter]

    conn = get_connection()
    cursor = conn.execute(
        """
        INSERT INTO gpa_courses (course_name, credit_hours, grade_letter, grade_points, semester)
        VALUES (?, ?, ?, ?, ?)
        """,
        (course_name, credit_hours, grade_letter, grade_points, semester),
    )
    conn.commit()
    new_id = cursor.lastrowid
    row = conn.execute("SELECT * FROM gpa_courses WHERE id = ?", (new_id,)).fetchone()
    conn.close()
    return jsonify(dict(row)), 201


@app.route("/api/gpa/<int:course_id>", methods=["DELETE"])
def delete_gpa_course(course_id):
    conn = get_connection()
    cursor = conn.execute("DELETE FROM gpa_courses WHERE id = ?", (course_id,))
    conn.commit()
    conn.close()
    if cursor.rowcount == 0:
        return jsonify({"error": "Course not found."}), 404
    return jsonify({"deleted": course_id})


if __name__ == "__main__":
    init_db()
    app.run(debug=True, port=5000)