# Faculty Workload Manager v9

## Quick Start

```bash
pip install -r requirements.txt
python app.py
```
Open http://localhost:5000

## MySQL Setup

1. Create database:
```sql
CREATE DATABASE faculty_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

2. Set environment variable:
```bash
# Linux/Mac
export MYSQL_URL="mysql+pymysql://root:password@localhost/faculty_db"

# Windows
set MYSQL_URL=mysql+pymysql://root:password@localhost/faculty_db
```

3. Or copy `.env.example` → `.env` and fill in values.

4. Run — tables are created automatically.

## What's in v9
- Strict recommendation: faculty with zero skill match are COMPLETELY excluded
- MySQL + SQLite support via env var
- Glassmorphism dark UI
- Overload checkbox on assignments
- Top-3 recommendations with exact+partial skill scoring
