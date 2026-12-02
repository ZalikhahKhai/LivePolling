import os
import time
import uuid
import shutil
import aiomysql
from typing import Optional
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Form
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

app = FastAPI() # jalanin event loop di sini

# ini untuk masukin foto kandidat
BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# Konfigurasi Database (Otomatis baca variabel Railway, fallback ke XAMPP lokal)
DB_CONFIG = {
    "host": os.getenv("MYSQLHOST", os.getenv("DB_HOST", "localhost")),
    "port": int(os.getenv("MYSQLPORT", os.getenv("DB_PORT", 3306))),
    "user": os.getenv("MYSQLUSER", os.getenv("DB_USER", "root")),
    "password": os.getenv("MYSQLPASSWORD", os.getenv("DB_PASSWORD", "")),
    "db": os.getenv("MYSQLDATABASE", os.getenv("DB_NAME", "live_polling")),
    "autocommit": True
}

ADMIN_USER = os.getenv("ADMIN_USER", "admin")
ADMIN_PASS = os.getenv("ADMIN_PASS", "admin123")
SESSION_DURATION = 900

async def init_tables(pool):
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS polls (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    title VARCHAR(255) NOT NULL,
                    status VARCHAR(20) DEFAULT 'running',
                    end_time BIGINT DEFAULT NULL,
                    duration_seconds INT DEFAULT 18000,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    nim VARCHAR(50) PRIMARY KEY,
                    nama VARCHAR(100) NOT NULL,
                    password VARCHAR(100) NOT NULL,
                    has_voted TINYINT(1) DEFAULT 0,
                    login_time BIGINT DEFAULT NULL,
                    voted_candidate_id INT DEFAULT NULL
                )
            """)
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS candidates (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    poll_id INT NOT NULL DEFAULT 1,
                    nomor_urut VARCHAR(50) DEFAULT 'Kandidat',
                    name VARCHAR(100) NOT NULL,
                    photo_url VARCHAR(255) DEFAULT NULL,
                    votes INT DEFAULT 0
                )
            """)
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS user_poll_status (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    poll_id INT NOT NULL,
                    nim VARCHAR(50) NOT NULL,
                    login_time BIGINT DEFAULT NULL,
                    has_voted TINYINT(1) DEFAULT 0,
                    voted_candidate_id INT DEFAULT NULL,
                    UNIQUE KEY unique_user_poll (poll_id, nim)
                )
            """)

# untuk buat pool koneksi mysql 
async def get_db_pool(): # ini async juga 
    if not hasattr(app, "db_pool"):
        app.db_pool = await aiomysql.create_pool(**DB_CONFIG, minsize=5, maxsize=20)
        await init_tables(app.db_pool)
    return app.db_pool

class LoginSchema(BaseModel):
    nim: str
    password: str
    poll_id: Optional[int] = None

class VoteSchema(BaseModel):
    nim: str
    candidate_id: int
    poll_id: Optional[int] = None

class CreatePollSchema(BaseModel):
    title: str
    hours: int = 5
    minutes: int = 0
    seconds: int = 0
    start_now: bool = True
    include_all_users: bool = False

class TimerSchema(BaseModel):
    poll_id: Optional[int] = None
    hours: int = 0
    minutes: int = 0
    seconds: int = 0

class PollActionSchema(BaseModel):
    poll_id: Optional[int] = None

class AddUserSchema(BaseModel):
    poll_id: Optional[int] = None
    nim: str
    nama: str
    password: str

class AssignExistingUserSchema(BaseModel):
    poll_id: Optional[int] = None
    nim: str

class BulkAssignSchema(BaseModel):
    poll_id: Optional[int] = None
    nim_prefix: str

async def resolve_poll_id(cur, poll_id: Optional[int]) -> int:
    if poll_id is not None:
        return poll_id
    await cur.execute("SELECT id FROM polls WHERE status = 'running' ORDER BY id DESC LIMIT 1")
    row = await cur.fetchone()
    if row:
        return row["id"]
    await cur.execute("SELECT id FROM polls ORDER BY id DESC LIMIT 1")
    row = await cur.fetchone()
    if row:
        return row["id"]
    
    # Jika tabel polls masih kosong, buat 1 agenda default otomatis
    now = int(time.time())
    await cur.execute(
        "INSERT INTO polls (title, status, end_time, duration_seconds) VALUES (%s, 'running', %s, 18000)",
        ("Pemilihan Ketua Himpunan (Kahim)", now + 18000)
    )
    return cur.lastrowid

async def get_poll_timer_state(cur, poll_id: int):
    await cur.execute("SELECT id, title, status, end_time, duration_seconds FROM polls WHERE id = %s", (poll_id,))
    poll = await cur.fetchone()
    now = int(time.time())

    if not poll:
        raise HTTPException(status_code=404, detail="Agenda polling tidak ditemukan!")

    status = poll["status"]
    end_time = poll["end_time"]

    if status == "running" and end_time is not None:
        remaining = max(0, int(end_time - now))
        if remaining == 0:
            status = "ended"
            await cur.execute("UPDATE polls SET status = 'ended' WHERE id = %s", (poll_id,))
        return {"id": poll["id"], "title": poll["title"], "status": status, "remaining": remaining}
    elif status == "ended":
        return {"id": poll["id"], "title": poll["title"], "status": "ended", "remaining": 0}
    else:
        return {"id": poll["id"], "title": poll["title"], "status": "waiting", "remaining": poll["duration_seconds"]}

def calculate_effective_session(login_time: Optional[int], poll_status: str, global_remaining: int) -> int:
    if poll_status == "ended" or global_remaining <= 0:
        return 0
    if poll_status == "waiting" or login_time is None:
        return min(SESSION_DURATION, global_remaining)
    
    now = int(time.time())
    raw_session_rem = max(0, SESSION_DURATION - (now - login_time))
    return min(raw_session_rem, global_remaining)

def determine_winner(candidates, total_votes):
    if not candidates or total_votes == 0:
        return {"has_winner": False, "is_tie": False, "winners": []}

    max_votes = max(c["votes"] for c in candidates)
    top_candidates = [c for c in candidates if c["votes"] == max_votes]

    return {
        "has_winner": True,
        "is_tie": len(top_candidates) > 1,
        "winners": top_candidates
    }

# ==================== HALAMAN HTML ====================

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")

@app.get("/admin", response_class=HTMLResponse)
async def read_admin(request: Request):
    return templates.TemplateResponse(request=request, name="admin.html")

# ==================== API PEMILIH (VOTER) ====================

@app.get("/api/polls")
async def get_public_polls():
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await resolve_poll_id(cur, None)
            await cur.execute("SELECT id FROM polls ORDER BY id DESC")
            rows = await cur.fetchall()
            polls = []
            for r in rows:
                state = await get_poll_timer_state(cur, r["id"])
                polls.append({
                    "id": state["id"],
                    "title": state["title"],
                    "status": state["status"],
                    "global_timer": state["remaining"]
                })
            return {"polls": polls}

@app.get("/api/global-timer")
async def get_global_timer(poll_id: Optional[int] = None):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, poll_id)
            timer = await get_poll_timer_state(cur, pid)
            return {
                "poll_id": timer["id"],
                "poll_title": timer["title"],
                "global_timer": timer["remaining"],
                "status": timer["status"]
            }

@app.post("/api/login") 
async def login(data: LoginSchema): # ini async
    if data.nim.lower() == ADMIN_USER and data.password == ADMIN_PASS:
        return {"status": "admin_redirect", "redirect": "/admin"}

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT * FROM users WHERE nim = %s", (data.nim,))
            user = await cur.fetchone()

            if not user or user["password"] != data.password:
                raise HTTPException(status_code=401, detail="NIM atau Password salah!")

            pid = await resolve_poll_id(cur, data.poll_id)
            timer = await get_poll_timer_state(cur, pid)

            await cur.execute(
                "SELECT * FROM user_poll_status WHERE poll_id = %s AND nim = %s",
                (pid, data.nim)
            )
            ups = await cur.fetchone()

            if not ups:
                raise HTTPException(
                    status_code=403,
                    detail=f"Akses Ditolak! NIM Anda tidak terdaftar dalam Daftar Pemilih Tetap untuk '{timer['title']}'."
                )

            now = int(time.time())
            login_time = ups["login_time"]

            if login_time is None and timer["status"] == "running":
                await cur.execute(
                    "UPDATE user_poll_status SET login_time = %s WHERE id = %s",
                    (now, ups["id"])
                )
                login_time = now

            session_remaining = calculate_effective_session(
                login_time=login_time,
                poll_status=timer["status"],
                global_remaining=timer["remaining"]
            )

            return {
                "status": "success",
                "nim": user["nim"],
                "nama": user["nama"],
                "poll_id": pid,
                "poll_title": timer["title"],
                "poll_status": timer["status"],
                "global_timer": timer["remaining"],
                "has_voted": bool(ups["has_voted"]),
                "voted_candidate_id": ups["voted_candidate_id"],
                "session_timer": session_remaining
            }

@app.get("/api/poll-data")
async def get_poll_data(poll_id: Optional[int] = None):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, poll_id)
            timer = await get_poll_timer_state(cur, pid)

            await cur.execute(
                "SELECT id, nomor_urut, name, photo_url, votes FROM candidates WHERE poll_id = %s ORDER BY id ASC",
                (pid,)
            )
            candidates = await cur.fetchall()

            total_votes = sum(c["votes"] for c in candidates)
            for c in candidates:
                c["percentage"] = round((c["votes"] / total_votes * 100), 1) if total_votes > 0 else 0.0

            winner_info = determine_winner(candidates, total_votes)

            return {
                "poll_id": pid,
                "poll_title": timer["title"],
                "candidates": candidates,
                "total_votes": total_votes,
                "poll_status": timer["status"],
                "global_timer": timer["remaining"],
                "winner_info": winner_info
            }

@app.post("/api/vote")
async def submit_vote(data: VoteSchema):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, data.poll_id)
            timer = await get_poll_timer_state(cur, pid)

            if timer["status"] == "waiting":
                raise HTTPException(status_code=400, detail="Pemilihan belum dimulai oleh Admin!")
            if timer["status"] == "ended" or timer["remaining"] <= 0:
                raise HTTPException(status_code=400, detail="Pemilihan sudah ditutup (Waktu Global Habis)!")

            await cur.execute(
                "SELECT * FROM user_poll_status WHERE poll_id = %s AND nim = %s",
                (pid, data.nim)
            )
            ups = await cur.fetchone()
            if not ups:
                raise HTTPException(status_code=403, detail="Anda tidak terdaftar sebagai pemilih pada agenda ini!")
            if ups["has_voted"]:
                raise HTTPException(status_code=400, detail="Anda sudah pernah memilih pada polling ini!")

            session_remaining = calculate_effective_session(
                login_time=ups["login_time"],
                poll_status=timer["status"],
                global_remaining=timer["remaining"]
            )
            if session_remaining <= 0:
                raise HTTPException(status_code=400, detail="Waktu sesi Anda untuk memilih telah habis!")

            await cur.execute(
                "SELECT id FROM candidates WHERE id = %s AND poll_id = %s",
                (data.candidate_id, pid)
            )
            if not await cur.fetchone():
                raise HTTPException(status_code=400, detail="Kandidat tidak valid untuk polling ini!")

            await cur.execute(
                "UPDATE user_poll_status SET has_voted = 1, voted_candidate_id = %s WHERE id = %s AND has_voted = 0",
                (data.candidate_id, ups["id"])
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=400, detail="Anda sudah pernah memilih pada polling ini!")

            await cur.execute(
                "UPDATE candidates SET votes = votes + 1 WHERE id = %s AND poll_id = %s",
                (data.candidate_id, pid)
            )

            return {"status": "success", "message": "Suara Anda berhasil dicatat!"}

# ==================== API ADMIN ====================

@app.post("/api/admin/login")
async def admin_login(data: LoginSchema):
    if data.nim.lower() == ADMIN_USER and data.password == ADMIN_PASS:
        return {"status": "success", "message": "Login Admin berhasil!"}
    raise HTTPException(status_code=401, detail="Username atau Password Admin salah!")

@app.get("/api/admin/polls")
async def admin_get_polls():
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await resolve_poll_id(cur, None)
            await cur.execute("SELECT id FROM polls ORDER BY id DESC")
            rows = await cur.fetchall()
            polls = []
            for r in rows:
                state = await get_poll_timer_state(cur, r["id"])
                await cur.execute("SELECT COALESCE(SUM(votes), 0) as total FROM candidates WHERE poll_id = %s", (r["id"],))
                v_row = await cur.fetchone()
                polls.append({
                    "id": state["id"],
                    "title": state["title"],
                    "status": state["status"],
                    "global_timer": state["remaining"],
                    "total_votes": int(v_row["total"] or 0)
                })
            return {"polls": polls}

@app.post("/api/admin/polls")
async def admin_create_poll(data: CreatePollSchema):
    if not data.title.strip():
        raise HTTPException(status_code=400, detail="Judul/Nama polling wajib diisi!")

    total_sec = (data.hours * 3600) + (data.minutes * 60) + data.seconds
    if total_sec <= 0:
        raise HTTPException(status_code=400, detail="Durasi waktu harus lebih dari 0 detik!")

    status = "running" if data.start_now else "waiting"
    end_time = (int(time.time()) + total_sec) if data.start_now else None

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO polls (title, status, end_time, duration_seconds) VALUES (%s, %s, %s, %s)",
                (data.title.strip(), status, end_time, total_sec)
            )
            new_poll_id = cur.lastrowid

            if data.include_all_users:
                await cur.execute(
                    "INSERT IGNORE INTO user_poll_status (poll_id, nim, has_voted) SELECT %s, nim, 0 FROM users",
                    (new_poll_id,)
                )

    return {
        "status": "success",
        "poll_id": new_poll_id,
        "message": f"Polling '{data.title.strip()}' berhasil dibuat!"
    }

@app.get("/api/admin/dashboard")
async def admin_dashboard(poll_id: Optional[int] = None):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, poll_id)
            timer = await get_poll_timer_state(cur, pid)

            await cur.execute(
                "SELECT id, nomor_urut, name, photo_url, votes FROM candidates WHERE poll_id = %s ORDER BY id ASC",
                (pid,)
            )
            candidates = await cur.fetchall()

            # Daftar pemilih yang SUDAH masuk DPT agenda ini
            await cur.execute(
                """
                SELECT ups.nim, u.nama, ups.has_voted 
                FROM user_poll_status ups
                JOIN users u ON ups.nim = u.nim
                WHERE ups.poll_id = %s
                ORDER BY ups.nim ASC
                """,
                (pid,)
            )
            dpt_voters = await cur.fetchall()

            # Daftar akun master yang BELUM masuk DPT agenda ini (untuk dipilih 1-klik)
            await cur.execute(
                """
                SELECT u.nim, u.nama 
                FROM users u
                LEFT JOIN user_poll_status ups ON u.nim = ups.nim AND ups.poll_id = %s
                WHERE ups.id IS NULL
                ORDER BY u.nim ASC
                """,
                (pid,)
            )
            available_users = await cur.fetchall()

            total_dpt = len(dpt_voters)
            voted_dpt = sum(1 for v in dpt_voters if v["has_voted"])

            total_votes = sum(c["votes"] for c in candidates)
            for c in candidates:
                c["percentage"] = round((c["votes"] / total_votes * 100), 1) if total_votes > 0 else 0.0

            winner_info = determine_winner(candidates, total_votes)

            return {
                "poll_id": pid,
                "poll_title": timer["title"],
                "poll_status": timer["status"],
                "global_timer": timer["remaining"],
                "candidates": candidates,
                "total_votes": total_votes,
                "total_users": total_dpt,
                "voted_users": voted_dpt,
                "dpt_voters": dpt_voters,
                "available_users": available_users,
                "winner_info": winner_info
            }

@app.post("/api/admin/candidates")
async def add_candidate(
    poll_id: Optional[str] = Form(None),
    nomor_urut: str = Form(...),
    name: str = Form(...),
    photo: Optional[UploadFile] = File(None)
):
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    photo_url = None

    if photo and photo.filename:
        ext = os.path.splitext(photo.filename)[1].lower()
        if ext not in [".jpg", ".jpeg", ".png", ".webp", ".gif"]:
            raise HTTPException(status_code=400, detail="Format foto harus JPG, PNG, atau WEBP!")
        filename = f"{uuid.uuid4().hex}{ext}"
        file_path = UPLOAD_DIR / filename
        try:
            content = await photo.read()
            with open(file_path, "wb") as buffer:
                buffer.write(content)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Gagal menyimpan foto ke server: {str(e)}")
        photo_url = f"/static/uploads/{filename}"

    parsed_poll_id = int(poll_id) if (poll_id and poll_id.strip().isdigit()) else None

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, parsed_poll_id)
            await cur.execute(
                "INSERT INTO candidates (poll_id, nomor_urut, name, photo_url, votes) VALUES (%s, %s, %s, %s, 0)",
                (pid, nomor_urut.strip(), name.strip(), photo_url)
            )
    return {"status": "success", "message": f"{nomor_urut} ({name}) berhasil ditambahkan!"}

@app.delete("/api/admin/candidates/{candidate_id}")
async def delete_candidate(candidate_id: int):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM candidates WHERE id = %s", (candidate_id,))
    return {"status": "success", "message": "Kandidat berhasil dihapus!"}

@app.post("/api/admin/users")
async def add_user_to_poll(data: AddUserSchema):
    nim = data.nim.strip()
    nama = data.nama.strip()
    password = data.password.strip()

    if not nim or not nama or not password:
        raise HTTPException(status_code=400, detail="NIM, Nama, dan Password wajib diisi!")

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, data.poll_id)
            await cur.execute(
                "INSERT INTO users (nim, nama, password, has_voted) VALUES (%s, %s, %s, 0) ON DUPLICATE KEY UPDATE nama = VALUES(nama)",
                (nim, nama, password)
            )
            await cur.execute(
                "INSERT IGNORE INTO user_poll_status (poll_id, nim, has_voted) VALUES (%s, %s, 0)",
                (pid, nim)
            )
    return {"status": "success", "message": f"{nama} ({nim}) berhasil dimasukkan ke DPT agenda ini!"}

@app.post("/api/admin/voters/assign")
async def assign_existing_user(data: AssignExistingUserSchema):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, data.poll_id)
            await cur.execute("SELECT nim, nama FROM users WHERE nim = %s", (data.nim.strip(),))
            u = await cur.fetchone()
            if not u:
                raise HTTPException(status_code=404, detail="Akun user tidak ditemukan!")
            await cur.execute(
                "INSERT IGNORE INTO user_poll_status (poll_id, nim, has_voted) VALUES (%s, %s, 0)",
                (pid, u["nim"])
            )
    return {"status": "success", "message": f"{u['nama']} ({u['nim']}) berhasil diizinkan vote di agenda ini!"}

@app.post("/api/admin/voters/bulk-assign")
async def bulk_assign_voters(data: BulkAssignSchema):
    prefix = data.nim_prefix.strip()
    if not prefix:
        raise HTTPException(status_code=400, detail="Masukkan awalan NIM (misal D104124) atau ketik ALL!")

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, data.poll_id)
            if prefix.upper() == "ALL":
                await cur.execute(
                    "INSERT IGNORE INTO user_poll_status (poll_id, nim, has_voted) SELECT %s, nim, 0 FROM users",
                    (pid,)
                )
            else:
                await cur.execute(
                    "INSERT IGNORE INTO user_poll_status (poll_id, nim, has_voted) SELECT %s, nim, 0 FROM users WHERE nim LIKE %s",
                    (pid, f"{prefix}%")
                )
            added = cur.rowcount

    return {"status": "success", "message": f"{added} pemilih baru berhasil ditambahkan ke DPT agenda ini!"}

@app.delete("/api/admin/voters/{poll_id}/{nim}")
async def remove_voter_from_poll(poll_id: int, nim: str):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            await cur.execute("SELECT has_voted FROM user_poll_status WHERE poll_id = %s AND nim = %s", (poll_id, nim))
            row = await cur.fetchone()
            if row and row["has_voted"]:
                raise HTTPException(status_code=400, detail="User yang sudah memberikan suara tidak bisa dihapus dari DPT!")
            await cur.execute("DELETE FROM user_poll_status WHERE poll_id = %s AND nim = %s", (poll_id, nim))
    return {"status": "success", "message": f"NIM {nim} dihapus dari DPT agenda ini."}

@app.post("/api/admin/timer/start")
async def start_timer(data: TimerSchema):
    total_sec = (data.hours * 3600) + (data.minutes * 60) + data.seconds
    if total_sec <= 0:
        raise HTTPException(status_code=400, detail="Durasi waktu harus lebih dari 0 detik!")

    end_time = int(time.time()) + total_sec
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, data.poll_id)
            await cur.execute(
                "UPDATE polls SET status = 'running', end_time = %s, duration_seconds = %s WHERE id = %s",
                (end_time, total_sec, pid)
            )
    return {"status": "success", "message": "Waktu pemilihan berhasil diatur & dimulai!"}

@app.post("/api/admin/timer/stop")
async def stop_timer(data: PollActionSchema):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, data.poll_id)
            await cur.execute(
                "UPDATE polls SET status = 'ended', end_time = %s WHERE id = %s",
                (int(time.time()), pid)
            )
    return {"status": "success", "message": "Pemilihan diakhiri! Halaman pemenang sekarang ditampilkan."}

@app.post("/api/admin/reset-votes")
async def reset_votes(data: PollActionSchema):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(aiomysql.DictCursor) as cur:
            pid = await resolve_poll_id(cur, data.poll_id)
            await cur.execute("UPDATE candidates SET votes = 0 WHERE poll_id = %s", (pid,))
            await cur.execute(
                "UPDATE user_poll_status SET has_voted = 0, login_time = NULL, voted_candidate_id = NULL WHERE poll_id = %s",
                (pid,)
            )
    return {"status": "success", "message": "Suara & sesi DPT pada polling ini berhasil di-reset ke 0!"}