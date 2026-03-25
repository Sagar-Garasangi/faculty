from flask import Flask, render_template, request, redirect, url_for, flash, jsonify
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
from collections import defaultdict
import os

# Load .env if present (local dev)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'fwm-v9-hackathon')

# ── Database: set MYSQL_URL env var to switch to MySQL ─────────────────────
# MySQL:  MYSQL_URL="mysql+pymysql://root:password@localhost/faculty_db"
# SQLite: leave unset (default)
_db_url = os.environ.get(
    'MYSQL_URL',
    'sqlite:///faculty_workload.db'
)
app.config['SQLALCHEMY_DATABASE_URI']         = _db_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS']  = False
app.config['SQLALCHEMY_ENGINE_OPTIONS']       = {
    'pool_pre_ping': True,          # reconnect on stale connections (MySQL)
    'pool_recycle':  280,           # recycle before MySQL wait_timeout
}
db = SQLAlchemy(app)

# ═══════════════════════════════════════════════════════════
#  MODELS
# ═══════════════════════════════════════════════════════════

class Department(db.Model):
    id      = db.Column(db.Integer, primary_key=True)
    name    = db.Column(db.String(100), nullable=False, unique=True)
    code    = db.Column(db.String(10),  nullable=False, unique=True)
    hod_id  = db.Column(db.Integer, db.ForeignKey('faculty.id'), nullable=True)
    faculty = db.relationship('Faculty', backref='department',
                              foreign_keys='Faculty.department_id', lazy=True)
    courses = db.relationship('Course', backref='department', lazy=True)

class Faculty(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    name          = db.Column(db.String(100), nullable=False)
    email         = db.Column(db.String(100), unique=True, nullable=False)
    designation   = db.Column(db.String(50),  nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=False)
    max_hours     = db.Column(db.Float, default=20.0)
    skills        = db.Column(db.String(300), default='')  # comma-separated
    assignments   = db.relationship('Assignment', backref='faculty', lazy=True,
                                    foreign_keys='Assignment.faculty_id')
    hod_of        = db.relationship('Department', backref='hod',
                                    foreign_keys='Department.hod_id', lazy=True)

    def skill_list(self):
        return [s.strip().lower() for s in self.skills.split(',') if s.strip()] if self.skills else []

class Course(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    code          = db.Column(db.String(15),  unique=True, nullable=False)
    name          = db.Column(db.String(150), nullable=False)
    credits       = db.Column(db.Integer, nullable=False)
    weekly_hours  = db.Column(db.Float,   nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('department.id'), nullable=False)
    assignments   = db.relationship('Assignment', backref='course', lazy=True)

class Assignment(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    faculty_id    = db.Column(db.Integer, db.ForeignKey('faculty.id'), nullable=False)
    course_id     = db.Column(db.Integer, db.ForeignKey('course.id'),  nullable=False)
    semester      = db.Column(db.String(20), nullable=False)
    hours         = db.Column(db.Float, nullable=False)
    is_cross_dept = db.Column(db.Boolean, default=False)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)

# ═══════════════════════════════════════════════════════════
#  HELPERS
# ═══════════════════════════════════════════════════════════

def get_workload(f):
    total  = round(sum(a.hours for a in f.assignments), 1)
    pct    = round((total / f.max_hours) * 100, 1) if f.max_hours else 0
    status = 'Over' if total > f.max_hours else ('Under' if total < f.max_hours * 0.5 else 'Normal')
    return {'total': total, 'pct': pct, 'status': status}

def dept_grouped_faculty():
    groups = []
    for d in Department.query.order_by(Department.name).all():
        members = []
        for f in d.faculty:
            wl = get_workload(f)
            members.append({'faculty': f, 'total_hours': wl['total'],
                            'pct': wl['pct'], 'status': wl['status']})
        members.sort(key=lambda x: {'Over': 0, 'Under': 1, 'Normal': 2}[x['status']])
        hod = Faculty.query.get(d.hod_id) if d.hod_id else None
        groups.append({'dept': d, 'hod': hod, 'members': members})
    return groups

def dept_grouped_courses():
    return [{'dept': d, 'courses': sorted(d.courses, key=lambda c: c.code)}
            for d in Department.query.order_by(Department.name).all()]

def build_chart_data():
    dept_data = {}
    for d in Department.query.order_by(Department.name).all():
        fac_list = []
        for f in d.faculty:
            wl = get_workload(f)
            fac_list.append({
                'name':      f.name.split('.')[-1].strip() if '.' in f.name else f.name.split()[-1],
                'full_name': f.name,
                'hours':     wl['total'],
                'max':       f.max_hours,
                'pct':       wl['pct'],
                'status':    wl['status'],
                'color': ('rgba(239,68,68,0.85)' if wl['status'] == 'Over' else
                          'rgba(234,179,8,0.85)'  if wl['status'] == 'Under' else
                          'rgba(34,197,94,0.85)'),
            })
        dept_data[str(d.id)] = {
            'id': d.id, 'name': d.name, 'code': d.code,
            'faculty': fac_list,
            'courses': [{'code': c.code, 'name': c.name, 'count': len(c.assignments)}
                        for c in sorted(d.courses, key=lambda x: x.code)],
        }
    return dept_data

# ═══════════════════════════════════════════════════════════
#  SMART RECOMMENDATION ENGINE  (v9 — strict skill filter)
# ═══════════════════════════════════════════════════════════

import re as _re

# ── Synonym groups ─────────────────────────────────────────
# Any term in a group matches every other term in that group.
_SYNONYM_GROUPS = [
    {'database', 'dbms', 'db', 'sql', 'rdbms', 'relational', 'mysql', 'oracle', 'postgresql'},
    {'machine learning', 'ml', 'ai', 'artificial intelligence',
     'deep learning', 'neural', 'neural network', 'nlp', 'data science'},
    {'operating system', 'operating systems', 'os', 'unix', 'linux', 'kernel'},
    {'data structure', 'data structures', 'dsa', 'algorithms',
     'algorithm', 'data structures algorithms'},
    {'computer network', 'computer networks', 'networks',
     'networking', 'cn', 'tcp', 'ip', 'protocols', 'ccna'},
    {'signal processing', 'dsp', 'digital signal', 'signals', 'signal'},
    {'vlsi', 'vlsi design', 'chip design', 'semiconductor', 'cmos'},
    {'wireless', 'wireless communication', 'rf', 'antenna', 'mimo', '5g'},
    {'electronics', 'electronic', 'basic electronics', 'analog', 'analogue', 'diode', 'transistor'},
    {'embedded', 'embedded systems', 'microcontroller', 'microprocessor', 'iot', 'arduino', 'rtos'},
    {'circuit', 'circuit theory', 'circuits', 'electrical circuits', 'network analysis'},
    {'power', 'power systems', 'power electronics', 'power engineering', 'hvdc'},
    {'control', 'control systems', 'control theory', 'pid', 'feedback', 'automation'},
    {'mechanics', 'engineering mechanics', 'statics', 'dynamics', 'kinematics', 'kinetics'},
    {'thermodynamics', 'thermal', 'heat transfer', 'heat', 'thermodynamic'},
    {'fluid', 'fluid mechanics', 'hydraulics', 'fluid dynamics', 'cfd'},
    {'structural', 'structural analysis', 'structures', 'strength of materials', 'som', 'rcc'},
    {'geotechnical', 'soil mechanics', 'foundation', 'soil', 'geotechnic'},
    {'transportation', 'transport', 'highway', 'traffic', 'gis'},
    {'web', 'web development', 'html', 'css', 'javascript', 'fullstack', 'frontend', 'react'},
    {'python', 'programming', 'coding', 'software', 'java', 'c++', 'software development'},
    {'mathematics', 'maths', 'math', 'calculus', 'linear algebra', 'statistics', 'probability'},
]

# Pre-build a flat lookup: term → group_index for O(1) expansion
_TERM_TO_GROUP: dict = {}
for _gi, _grp in enumerate(_SYNONYM_GROUPS):
    for _t in _grp:
        _TERM_TO_GROUP[_t] = _gi


def _normalize(text: str) -> str:
    """Lowercase, replace symbols with space, collapse whitespace."""
    text = text.lower()
    text = _re.sub(r'[&\-_/\\+,.]', ' ', text)
    text = _re.sub(r'[^a-z0-9 ]', '', text)
    return _re.sub(r'\s+', ' ', text).strip()


def _expand_synonyms(terms: set) -> set:
    """Given normalized terms, pull in all synonym group members."""
    expanded = set(terms)
    groups_added: set = set()
    for t in list(terms):
        gi = _TERM_TO_GROUP.get(t)
        if gi is not None and gi not in groups_added:
            expanded |= _SYNONYM_GROUPS[gi]
            groups_added.add(gi)
    # Second pass — newly added terms might unlock more groups
    for t in list(expanded - terms):
        gi = _TERM_TO_GROUP.get(t)
        if gi is not None and gi not in groups_added:
            expanded |= _SYNONYM_GROUPS[gi]
            groups_added.add(gi)
    return expanded


def _extract_keywords(course_name: str) -> set:
    """
    Extract meaningful unigrams + bigrams + trigrams from course name,
    then synonym-expand.
    """
    _stop = {
        'and', 'of', 'the', 'for', 'in', 'to', 'a', 'an', 'with', 'by',
        'at', 'from', 'introduction', 'advanced', 'applied', 'basic',
        'engineering', 'systems', 'theory', 'design', 'management',
        'digital', 'analysis', 'science', 'study',
    }
    normalized = _normalize(course_name)
    words = normalized.split()
    single   = {w for w in words if w not in _stop and len(w) > 2}
    bigrams  = {' '.join(words[i:i+2]) for i in range(len(words) - 1)}
    trigrams = {' '.join(words[i:i+3]) for i in range(len(words) - 2)}
    return _expand_synonyms(single | bigrams | trigrams)


def _faculty_skill_terms(faculty) -> set:
    """
    Build normalized + synonym-expanded term set from faculty.skills.
    Returns empty set if no skills recorded.
    """
    if not faculty.skills or not faculty.skills.strip():
        return set()
    terms = set()
    for raw in faculty.skills.split(','):
        phrase = _normalize(raw.strip())
        if not phrase:
            continue
        words = phrase.split()
        terms.add(phrase)
        terms.update(words)
        terms.update(' '.join(words[i:i+2]) for i in range(len(words) - 1))
        terms.update(' '.join(words[i:i+3]) for i in range(len(words) - 2))
    return _expand_synonyms(terms)


def _score_skill_match(course_keywords: set, faculty_terms: set) -> tuple:
    """
    Returns (score, exact_count, partial_count).
    Exact   = course keyword is present in faculty terms  (weight 3)
    Partial = any faculty term contains a course keyword  (weight 1)
    """
    exact   = sum(3 for kw in course_keywords if kw in faculty_terms)
    partial = sum(1 for kw in course_keywords
                  if kw not in faculty_terms and
                  any(kw in ft or ft in kw for ft in faculty_terms if len(ft) > 3))
    return exact + partial, exact // 3, partial


def _matched_skill_labels(faculty, course_keywords: set) -> list:
    """Return the raw skill strings that matched (for UI display)."""
    matched = []
    for raw in (faculty.skills or '').split(','):
        sk = raw.strip()
        if not sk:
            continue
        sk_n    = _normalize(sk)
        sk_wrds = sk_n.split()
        sk_terms = _expand_synonyms(
            {sk_n} | set(sk_wrds) |
            {' '.join(sk_wrds[i:i+2]) for i in range(len(sk_wrds) - 1)}
        )
        # exact or partial
        if (course_keywords & sk_terms) or \
           any(kw in sk_n or sk_n in kw for kw in course_keywords if len(kw) > 3):
            matched.append(sk)
    return matched


def recommend_faculty(course_id, hours: float = 3.0) -> list:
    """
    Return top-3 faculty for a course.

    STRICT RULE: Faculty with skill_match_score == 0 are EXCLUDED entirely.

    Scoring (after exclusion):
        skill_score  × 10      ← absolute top priority
        same_dept    +3
        free_capacity +0..+2
    Sort: same-dept first → score desc → workload% asc
    """
    course = Course.query.get(course_id)
    if not course:
        return []

    course_keywords = _extract_keywords(course.name)

    candidates = []
    for f in Faculty.query.all():
        f_terms = _faculty_skill_terms(f)
        skill_score, exact_count, partial_count = _score_skill_match(course_keywords, f_terms)

        # ── STRICT FILTER: skip zero-match faculty completely ──
        if exact_count == 0:
            continue

        wl        = get_workload(f)
        free      = round(f.max_hours - wl['total'], 1)
        same_dept = (f.department_id == course.department_id)

        score  = skill_score * 10
        score += 3 if same_dept else 0
        score += min(max(free, 0) / 5.0, 2)

        # Human-readable reasons
        reasons = []
        matched_labels = _matched_skill_labels(f, course_keywords)
        if matched_labels:
            reasons.append(f"Skill: {', '.join(matched_labels[:2])}")
        elif skill_score:
            reasons.append('Skill match')

        reasons.append('Same department' if same_dept else f'Cross-dept ({f.department.code})')

        if wl['status'] == 'Under':
            reasons.append('Low workload')
        elif wl['status'] == 'Normal':
            reasons.append('Available')
        elif wl['status'] == 'Over':
            reasons.append('⚠ Overloaded')

        candidates.append({
            'faculty':       f,
            'wl':            wl,
            'free':          free,
            'score':         score,
            'same_dept':     same_dept,
            'skill_match':   skill_score,
            'exact_count':   exact_count,
            'partial_count': partial_count,
            'reasons':       reasons,
            'skills_display': f.skills or '—',
        })

    # Sort: same-dept first → score desc → workload% asc
    candidates.sort(key=lambda x: (-x['same_dept'], -x['score'], x['wl']['pct']))
    return candidates[:3]

# ═══════════════════════════════════════════════════════════
#  ROUTES — Landing
# ═══════════════════════════════════════════════════════════

@app.route('/')
def landing():
    return render_template('landing.html')

# ═══════════════════════════════════════════════════════════
#  ROUTES — Workload Overview
# ═══════════════════════════════════════════════════════════

@app.route('/workload')
def workload_overview():
    total_faculty     = Faculty.query.count()
    total_courses     = Course.query.count()
    total_assignments = Assignment.query.count()
    total_depts       = Department.query.count()

    overloaded    = []
    underutilised = []
    for f in Faculty.query.all():
        wl = get_workload(f)
        if wl['status'] == 'Over':
            overloaded.append({'name': f.name, 'dept': f.department.code,
                               'hours': wl['total'], 'max': f.max_hours, 'pct': wl['pct']})
        elif wl['status'] == 'Under':
            underutilised.append({'name': f.name, 'dept': f.department.code,
                                  'pct': wl['pct'], 'free': round(f.max_hours - wl['total'], 1)})

    return render_template('workload/overview.html',
        total_faculty=total_faculty, total_courses=total_courses,
        total_assignments=total_assignments, total_depts=total_depts,
        overloaded=overloaded, overloaded_count=len(overloaded),
        underutilised=underutilised,
        chart_data=build_chart_data(),
        departments=Department.query.order_by(Department.name).all(),
    )

# ═══════════════════════════════════════════════════════════
#  ROUTES — Assignments (merged assign + manage)
# ═══════════════════════════════════════════════════════════

@app.route('/workload/manage', methods=['GET'])
def workload_manage():
    all_faculty = Faculty.query.order_by(Faculty.name).all()
    all_courses = Course.query.order_by(Course.code).all()
    departments = Department.query.order_by(Department.name).all()

    faculty_wl = []
    for f in all_faculty:
        wl = get_workload(f)
        faculty_wl.append({'faculty': f, 'pct': wl['pct'], 'status': wl['status'],
                            'free': round(f.max_hours - wl['total'], 1), 'total': wl['total']})

    dept_courses = defaultdict(list)
    for c in all_courses:
        dept_courses[c.department_id].append({'id': c.id, 'code': c.code, 'name': c.name})

    dept_faculty = defaultdict(list)
    for f in all_faculty:
        wl = get_workload(f)
        dept_faculty[f.department_id].append({
            'id': f.id, 'name': f.name, 'designation': f.designation,
            'pct': wl['pct'], 'status': wl['status'],
            'free': round(f.max_hours - wl['total'], 1),
        })

    dept_filter = request.args.get('dept', 'all')
    assignments = Assignment.query.order_by(Assignment.created_at.desc()).all()
    if dept_filter != 'all':
        try:
            did = int(dept_filter)
            assignments = [a for a in assignments if a.course.department_id == did]
        except ValueError:
            dept_filter = 'all'

    return render_template('workload/manage.html',
        faculty=all_faculty, faculty_wl=faculty_wl,
        courses=all_courses, departments=departments,
        dept_courses=dict(dept_courses), dept_faculty=dict(dept_faculty),
        assignments=assignments, dept_filter=dept_filter,
    )

@app.route('/workload/manage', methods=['POST'])
def add_assignment():
    try:
        faculty_id   = int(request.form['faculty_id'])
        course_id    = int(request.form['course_id'])
        hours        = float(request.form['hours'])
        cross_dept   = request.form.get('cross_dept') == 'on'
        allow_overload = request.form.get('allow_overload') == 'on'

        f = Faculty.query.get_or_404(faculty_id)
        c = Course.query.get_or_404(course_id)
        current = sum(a.hours for a in f.assignments)

        # Overload guard (skipped if allow_overload checked)
        if not allow_overload and (current + hours > f.max_hours):
            over_by = round((current + hours) - f.max_hours, 1)
            flash(f'Blocked — {f.name} would exceed max by {over_by} hrs. '
                  f'Check "Allow overload" to proceed.', 'danger')
            return redirect(url_for('workload_manage'))

        is_cross = f.department_id != c.department_id
        if is_cross and not cross_dept:
            flash(f'Cross-dept blocked: {f.name} ({f.department.code}) ≠ '
                  f'{c.code} ({c.department.code}). Enable "Allow cross-dept".', 'danger')
            return redirect(url_for('workload_manage'))

        db.session.add(Assignment(
            faculty_id=faculty_id, course_id=course_id,
            semester=request.form['semester'], hours=hours, is_cross_dept=is_cross
        ))
        db.session.commit()

        msg_parts = []
        if is_cross:   msg_parts.append('Cross-dept')
        if allow_overload and (current + hours > f.max_hours): msg_parts.append('Overload allowed')
        prefix = ' · '.join(msg_parts) + ' — ' if msg_parts else ''
        flash(f'{prefix}Assignment created: {f.name} → {c.code}.',
              'warning' if msg_parts else 'success')
    except Exception as e:
        flash(f'Error: {str(e)}', 'danger')
    return redirect(url_for('workload_manage'))

@app.route('/workload/manage/delete/<int:id>')
def delete_assignment(id):
    a = Assignment.query.get_or_404(id)
    db.session.delete(a)
    db.session.commit()
    flash('Assignment removed.', 'success')
    return redirect(url_for('workload_manage'))

# ═══════════════════════════════════════════════════════════
#  ROUTES — Departments
# ═══════════════════════════════════════════════════════════

@app.route('/departments')
def departments():
    return render_template('departments.html',
        groups=dept_grouped_faculty(),
        all_faculty=Faculty.query.order_by(Faculty.name).all())

@app.route('/departments/add', methods=['POST'])
def add_department():
    name = request.form.get('name', '').strip()
    code = request.form.get('code', '').strip().upper()
    if not name or not code:
        flash('Name and code are required.', 'danger')
    elif Department.query.filter_by(name=name).first():
        flash('Department name already exists.', 'danger')
    elif Department.query.filter_by(code=code).first():
        flash('Department code already exists.', 'danger')
    else:
        db.session.add(Department(name=name, code=code))
        db.session.commit()
        flash(f'Department "{name}" added.', 'success')
    return redirect(url_for('departments'))

@app.route('/departments/<int:id>/set_hod', methods=['POST'])
def set_hod(id):
    dept = Department.query.get_or_404(id)
    hid  = request.form.get('hod_id')
    dept.hod_id = int(hid) if hid else None
    db.session.commit()
    flash(f'HOD updated for {dept.name}.', 'success')
    return redirect(url_for('departments'))

@app.route('/departments/delete/<int:id>')
def delete_department(id):
    dept = Department.query.get_or_404(id)
    db.session.delete(dept)
    db.session.commit()
    flash('Department deleted.', 'success')
    return redirect(url_for('departments'))

# ═══════════════════════════════════════════════════════════
#  ROUTES — Faculty
# ═══════════════════════════════════════════════════════════

@app.route('/faculty')
def faculty_list():
    all_faculty = Faculty.query.order_by(Faculty.name).all()
    faculty_data = []
    for f in all_faculty:
        wl = get_workload(f)
        faculty_data.append({'faculty': f, 'total_hours': wl['total'],
                              'pct': wl['pct'], 'status': wl['status']})
    return render_template('faculty.html',
        faculty_data=faculty_data,
        departments=Department.query.order_by(Department.name).all())

@app.route('/faculty/add', methods=['POST'])
def add_faculty():
    name  = request.form.get('name',          '').strip()
    email = request.form.get('email',         '').strip().lower()
    desig = request.form.get('designation',   '').strip()
    dept  = request.form.get('department_id', '').strip()
    skills = request.form.get('skills',       '').strip()

    # ── Validate required fields ───────────────────────────
    if not name:
        flash('Faculty name is required.', 'danger')
        return redirect(url_for('faculty_list'))
    if not email:
        flash('Email address is required.', 'danger')
        return redirect(url_for('faculty_list'))
    if not desig:
        flash('Designation is required.', 'danger')
        return redirect(url_for('faculty_list'))
    if not dept:
        flash('Please select a department.', 'danger')
        return redirect(url_for('faculty_list'))

    # ── Validate department_id is a valid integer ──────────
    try:
        dept_id = int(dept)
    except (ValueError, TypeError):
        flash('Invalid department selected.', 'danger')
        return redirect(url_for('faculty_list'))

    if not Department.query.get(dept_id):
        flash('Selected department does not exist.', 'danger')
        return redirect(url_for('faculty_list'))

    # ── Duplicate email check ──────────────────────────────
    if Faculty.query.filter_by(email=email).first():
        flash(f'A faculty member with email "{email}" already exists.', 'danger')
        return redirect(url_for('faculty_list'))

    # ── Safe max_hours conversion ──────────────────────────
    try:
        max_hours = float(request.form.get('max_hours', 20))
        if max_hours <= 0:
            raise ValueError
    except (ValueError, TypeError):
        max_hours = 20.0

    # ── Persist ────────────────────────────────────────────
    try:
        f = Faculty(
            name=name, email=email, designation=desig,
            department_id=dept_id, max_hours=max_hours, skills=skills,
        )
        db.session.add(f)
        db.session.commit()
        flash(f'Faculty "{name}" added successfully.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Database error: {str(e)}', 'danger')
    return redirect(url_for('faculty_list'))

@app.route('/faculty/delete/<int:id>')
def delete_faculty(id):
    f = Faculty.query.get_or_404(id)
    for d in Department.query.filter_by(hod_id=id).all():
        d.hod_id = None
    db.session.delete(f)
    db.session.commit()
    flash('Faculty deleted.', 'success')
    return redirect(url_for('faculty_list'))

# ═══════════════════════════════════════════════════════════
#  ROUTES — Courses
# ═══════════════════════════════════════════════════════════

@app.route('/courses')
def courses():
    return render_template('courses.html',
        groups=dept_grouped_courses(),
        departments=Department.query.order_by(Department.name).all())

@app.route('/courses/add', methods=['POST'])
def add_course():
    try:
        db.session.add(Course(
            code=request.form['code'].strip().upper(),
            name=request.form['name'],
            credits=int(request.form['credits']),
            weekly_hours=float(request.form['weekly_hours']),
            department_id=int(request.form['department_id']),
        ))
        db.session.commit()
        flash('Course added.', 'success')
    except Exception as e:
        flash(f'Error: {str(e)}', 'danger')
    return redirect(url_for('courses'))

@app.route('/courses/delete/<int:id>')
def delete_course(id):
    c = Course.query.get_or_404(id)
    db.session.delete(c)
    db.session.commit()
    flash('Course deleted.', 'success')
    return redirect(url_for('courses'))

# ═══════════════════════════════════════════════════════════
#  API
# ═══════════════════════════════════════════════════════════

@app.route('/api/faculty/<int:faculty_id>/workload')
def api_faculty_workload(faculty_id):
    f  = Faculty.query.get_or_404(faculty_id)
    wl = get_workload(f)
    return jsonify({
        'total': wl['total'], 'max': f.max_hours, 'pct': wl['pct'],
        'status': wl['status'], 'free': round(f.max_hours - wl['total'], 1),
        'dept_id': f.department_id, 'dept_name': f.department.name,
    })

@app.route('/api/course/<int:course_id>/dept')
def api_course_dept(course_id):
    c = Course.query.get_or_404(course_id)
    return jsonify({'dept_id': c.department_id, 'dept_name': c.department.name,
                    'dept_code': c.department.code})

@app.route('/api/recommend/<int:course_id>')
def api_recommend(course_id):
    """Return top faculty recommendations for a course."""
    hours = float(request.args.get('hours', 3))
    recs  = recommend_faculty(course_id, hours)
    result = []
    for r in recs:
        f  = r['faculty']
        wl = r['wl']
        result.append({
            'id':         f.id,
            'name':       f.name,
            'dept':       f.department.name,
            'dept_code':  f.department.code,
            'designation':f.designation,
            'pct':        wl['pct'],
            'free':       r['free'],
            'status':     wl['status'],
            'skills':     f.skills or '—',
            'same_dept':  r['same_dept'],
            'skill_match':r['skill_match'],
            'reasons':    r['reasons'],
        })
    return jsonify(result)

@app.route('/api/auto-assign/<int:course_id>', methods=['POST'])
def api_auto_assign(course_id):
    """Auto-assign the best recommended faculty to a course."""
    hours    = float(request.form.get('hours', 3))
    semester = request.form.get('semester', '2024-Odd')
    recs     = recommend_faculty(course_id, hours)

    if not recs:
        return jsonify({'ok': False, 'msg': 'No suitable faculty found.'})

    best    = recs[0]
    f       = best['faculty']
    c       = Course.query.get(course_id)
    current = sum(a.hours for a in f.assignments)

    if current + hours > f.max_hours:
        return jsonify({'ok': False,
                        'msg': f'{f.name} is at capacity. Enable overload or pick manually.'})

    is_cross = f.department_id != c.department_id
    db.session.add(Assignment(
        faculty_id=f.id, course_id=course_id,
        semester=semester, hours=hours, is_cross_dept=is_cross
    ))
    db.session.commit()
    wl = get_workload(f)
    return jsonify({
        'ok':      True,
        'faculty': f.name,
        'course':  c.code,
        'pct':     wl['pct'],
        'msg':     f'Auto-assigned {f.name} → {c.code} ({hours} hrs/wk)',
    })

# ═══════════════════════════════════════════════════════════
#  SEED
# ═══════════════════════════════════════════════════════════

with app.app_context():
    db.create_all()
    if Department.query.count() == 0:
        for name, code in [
            ('Computer Science & Engineering', 'CSE'),
            ('Electronics & Communication',    'ECE'),
            ('Mechanical Engineering',         'ME'),
            ('Civil Engineering',              'CE'),
            ('Electrical Engineering',         'EEE'),
        ]:
            db.session.add(Department(name=name, code=code))
        db.session.commit()

        cse = Department.query.filter_by(code='CSE').first()
        ece = Department.query.filter_by(code='ECE').first()
        me  = Department.query.filter_by(code='ME').first()
        ce  = Department.query.filter_by(code='CE').first()
        eee = Department.query.filter_by(code='EEE').first()

        faculty_seed = [
            Faculty(name='Dr. Arun Kumar',   email='arun@college.edu',   designation='Professor',           department_id=cse.id, max_hours=20, skills='Data Structures, Algorithms, OS, Networks'),
            Faculty(name='Dr. Priya Nair',   email='priya@college.edu',  designation='Associate Professor', department_id=cse.id, max_hours=18, skills='DBMS, Machine Learning, Networks'),
            Faculty(name='Mr. Kiran Sharma', email='kiran@college.edu',  designation='Assistant Professor', department_id=cse.id, max_hours=22, skills='Machine Learning, AI, Python'),
            Faculty(name='Ms. Deepa Menon',  email='deepa@college.edu',  designation='Lecturer',            department_id=cse.id, max_hours=20, skills='Data Structures, Web Development'),
            Faculty(name='Dr. Sunita Rao',   email='sunita@college.edu', designation='Professor',           department_id=ece.id, max_hours=20, skills='Electronics, Signal Processing, VLSI'),
            Faculty(name='Mr. Vikram Patel', email='vikram@college.edu', designation='Assistant Professor', department_id=ece.id, max_hours=22, skills='VLSI Design, Embedded Systems'),
            Faculty(name='Dr. Anita Joshi',  email='anita@college.edu',  designation='Associate Professor', department_id=ece.id, max_hours=18, skills='Wireless Communication, Signal Processing'),
            Faculty(name='Dr. Rajesh Gupta', email='rajesh@college.edu', designation='Professor',           department_id=me.id,  max_hours=20, skills='Mechanics, Thermodynamics, CAD'),
            Faculty(name='Mr. Suresh Pillai',email='suresh@college.edu', designation='Assistant Professor', department_id=me.id,  max_hours=22, skills='Fluid Mechanics, Thermal Engineering'),
            Faculty(name='Dr. Meena Iyer',   email='meena@college.edu',  designation='Professor',           department_id=ce.id,  max_hours=20, skills='Structural Analysis, Geotechnical Engineering'),
            Faculty(name='Mr. Rahul Singh',  email='rahul@college.edu',  designation='Assistant Professor', department_id=ce.id,  max_hours=22, skills='Transportation Engineering, Structural Design'),
            Faculty(name='Dr. Amit Verma',   email='amit@college.edu',   designation='Professor',           department_id=eee.id, max_hours=20, skills='Circuit Theory, Power Systems, Control Systems'),
            Faculty(name='Ms. Pooja Nambiar',email='pooja@college.edu',  designation='Lecturer',            department_id=eee.id, max_hours=20, skills='Control Systems, Electronics'),
        ]
        for f in faculty_seed:
            db.session.add(f)
        db.session.commit()

        cse.hod_id = Faculty.query.filter_by(email='arun@college.edu').first().id
        ece.hod_id = Faculty.query.filter_by(email='sunita@college.edu').first().id
        me.hod_id  = Faculty.query.filter_by(email='rajesh@college.edu').first().id
        ce.hod_id  = Faculty.query.filter_by(email='meena@college.edu').first().id
        eee.hod_id = Faculty.query.filter_by(email='amit@college.edu').first().id
        db.session.commit()

        for code, name, credits, hours, dept in [
            ('CSE101', 'Data Structures & Algorithms', 4, 4, cse.id),
            ('CSE201', 'Database Management Systems',  3, 3, cse.id),
            ('CSE301', 'Operating Systems',            3, 3, cse.id),
            ('CSE401', 'Machine Learning',             3, 3, cse.id),
            ('CSE402', 'Computer Networks',            3, 3, cse.id),
            ('ECE101', 'Basic Electronics',            3, 3, ece.id),
            ('ECE201', 'Digital Signal Processing',    3, 3, ece.id),
            ('ECE301', 'VLSI Design',                  3, 3, ece.id),
            ('ECE401', 'Wireless Communication',       3, 3, ece.id),
            ('ME101',  'Engineering Mechanics',        4, 4, me.id),
            ('ME201',  'Thermodynamics',               3, 3, me.id),
            ('ME301',  'Fluid Mechanics',              3, 3, me.id),
            ('CE101',  'Structural Analysis',          4, 4, ce.id),
            ('CE201',  'Geotechnical Engineering',     3, 3, ce.id),
            ('CE301',  'Transportation Engineering',   3, 3, ce.id),
            ('EEE101', 'Circuit Theory',               4, 4, eee.id),
            ('EEE201', 'Power Systems',                3, 3, eee.id),
            ('EEE301', 'Control Systems',              3, 3, eee.id),
        ]:
            db.session.add(Course(code=code, name=name, credits=credits,
                                  weekly_hours=hours, department_id=dept))
        db.session.commit()

        def fac(email): return Faculty.query.filter_by(email=email).first()
        def crs(code):  return Course.query.filter_by(code=code).first()

        for fi, ci, sem, hrs, cross in [
            ('arun@college.edu',   'CSE101', '2024-Odd', 4,   False),
            ('arun@college.edu',   'CSE301', '2024-Odd', 3,   False),
            ('priya@college.edu',  'CSE201', '2024-Odd', 3,   False),
            ('priya@college.edu',  'CSE402', '2024-Odd', 3,   False),
            ('kiran@college.edu',  'CSE401', '2024-Odd', 3,   False),
            ('sunita@college.edu', 'ECE101', '2024-Odd', 3,   False),
            ('sunita@college.edu', 'ECE201', '2024-Odd', 3,   False),
            ('vikram@college.edu', 'ECE301', '2024-Odd', 3,   False),
            ('anita@college.edu',  'ECE401', '2024-Odd', 3,   False),
            ('rajesh@college.edu', 'ME101',  '2024-Odd', 4,   False),
            ('rajesh@college.edu', 'ME201',  '2024-Odd', 3,   False),
            ('suresh@college.edu', 'ME301',  '2024-Odd', 3,   False),
            ('meena@college.edu',  'CE101',  '2024-Odd', 4,   False),
            ('rahul@college.edu',  'CE201',  '2024-Odd', 3,   False),
            ('rahul@college.edu',  'CE301',  '2024-Odd', 3,   False),
            ('amit@college.edu',   'EEE101', '2024-Odd', 4,   False),
            ('amit@college.edu',   'EEE201', '2024-Odd', 3,   False),
            ('pooja@college.edu',  'EEE301', '2024-Odd', 3,   False),
        ]:
            db.session.add(Assignment(faculty_id=fac(fi).id, course_id=crs(ci).id,
                                      semester=sem, hours=hrs, is_cross_dept=cross))
        db.session.commit()

if __name__ == '__main__':
    app.run(debug=True)
