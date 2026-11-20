import asyncio
import httpx
import random
import time
from datetime import datetime

BASE_URL = "http://127.0.0.1:8000"
TOTAL_USERS = 80

# Ubah ke 3300 (55 menit) untuk tes 1 jam nyata, atau 60 (1 menit) untuk demo cepat
ARRIVAL_WINDOW_SEC = 60

# Jeda baca kandidat antara setelah login dan klik vote (dalam detik)
MIN_THINK_TIME = 2.0
MAX_THINK_TIME = 7.0

def now_str():
    return datetime.now().strftime("%H:%M:%S")

async def get_active_poll_info(client: httpx.AsyncClient):
    res = await client.get(f"{BASE_URL}/api/poll-data")
    res.raise_for_status()
    data = res.json()
    return data["poll_id"], data["poll_title"], [c["id"] for c in data["candidates"]]

async def simulate_voter(i: int, poll_id: int, candidate_ids: list[int], client: httpx.AsyncClient, stats: dict):
    nim = f"D1041241{i:03d}"
    password = f"pass{i:03d}"

    # 1. Tunggu waktu kedatangan acak agar tidak login serentak
    arrival_delay = random.uniform(0, ARRIVAL_WINDOW_SEC)
    await asyncio.sleep(arrival_delay)

    try:
        # 2. Proses Login
        login_res = await client.post(
            f"{BASE_URL}/api/login",
            json={"nim": nim, "password": password, "poll_id": poll_id}
        )

        if login_res.status_code != 200:
            detail = login_res.json().get("detail", f"HTTP {login_res.status_code}")
            print(f"[{now_str()}] [-] {nim} Gagal Login: {detail}")
            stats["failed"] += 1
            return

        login_data = login_res.json()
        if login_data.get("has_voted"):
            print(f"[{now_str()}] [!] {nim} Sudah pernah memilih sebelumnya.")
            stats["skipped"] += 1
            return

        print(f"[{now_str()}] [>] {nim} Login (sisa sesi: {login_data['session_timer']} dtk)")

        # 3. Simulasi waktu membaca kandidat sebelum klik Vote
        think_time = random.uniform(MIN_THINK_TIME, MAX_THINK_TIME)
        await asyncio.sleep(think_time)

        # 4. Kirim Suara secara acak ke salah satu kandidat
        chosen_candidate = random.choice(candidate_ids)
        vote_res = await client.post(
            f"{BASE_URL}/api/vote",
            json={"nim": nim, "candidate_id": chosen_candidate, "poll_id": poll_id}
        )

        if vote_res.status_code == 200:
            print(f"[{now_str()}] [+] {nim} BERHASIL VOTE -> Kandidat ID {chosen_candidate}")
            stats["success"] += 1
        else:
            detail = vote_res.json().get("detail", f"HTTP {vote_res.status_code}")
            print(f"[{now_str()}] [!] {nim} Gagal Vote: {detail}")
            stats["failed"] += 1

    except Exception as e:
        err_name = type(e).__name__
        err_msg = str(e) if str(e) else "Koneksi/server lambat merespons (Timeout)"
        print(f"[{now_str()}] [ERROR] {nim} ({err_name}): {err_msg}")
        stats["failed"] += 1

async def main():
    # Gunakan 1 AsyncClient bersama agar tidak memboroskan port TCP Windows
    limits = httpx.Limits(max_connections=40, max_keepalive_connections=20)
    timeout = httpx.Timeout(60.0, connect=30.0)

    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
        poll_id, poll_title, candidate_ids = await get_active_poll_info(client)
        if not candidate_ids:
            print("[ERROR] Belum ada kandidat pada agenda ini. Tambahkan kandidat di Admin terlebih dahulu!")
            return

        print("==========================================================")
        print(f"Target Agenda     : {poll_title} (ID: {poll_id})")
        print(f"ID Kandidat       : {candidate_ids}")
        print(f"Total Simulasi    : {TOTAL_USERS} User")
        print(f"Rentang Kedatangan: 0 - {ARRIVAL_WINDOW_SEC} detik")
        print("==========================================================\n")

        start_time = time.time()
        stats = {"success": 0, "failed": 0, "skipped": 0}

        tasks = [
            simulate_voter(i, poll_id, candidate_ids, client, stats)
            for i in range(1, TOTAL_USERS + 1)
        ]
        await asyncio.gather(*tasks)

        elapsed = time.time() - start_time
        print("\n==========================================================")
        print(f"SELESAI dalam {elapsed:.1f} detik")
        print(f"Berhasil Vote : {stats['success']} user")
        print(f"Sudah Vote    : {stats['skipped']} user")
        print(f"Gagal/Ditolak : {stats['failed']} user")
        print("==========================================================")

if __name__ == "__main__":
    asyncio.run(main())