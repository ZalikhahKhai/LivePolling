import asyncio
import aiohttp
import time
import random

BASE_URL = "https://web-production-d76afbe0.up.railway.app"
JUMLAH_USER = 80

# Pengaturan Staggered & Durasi agar terbaca di Railway Metrics
JEDA_MASUK_PER_USER = 0.30   
DURASI_PANTAU_LIVE = 50

async def ambil_target_polling(session: aiohttp.ClientSession):
    """Otomatis mencari agenda polling yang aktif dan daftar kandidatnya."""
    async with session.get(f"{BASE_URL}/api/polls") as res:
        if res.status != 200:
            raise RuntimeError(f"Gagal mengambil daftar polling ({res.status})")
        data = await res.json()
        polls = data.get("polls", [])
        if not polls:
            raise RuntimeError("Tidak ada agenda polling di server!")

        running_polls = [p for p in polls if p["status"] == "running"]
        target = running_polls[0] if running_polls else polls[0]
        poll_id = target["id"]
        poll_title = target["title"]
        poll_status = target["status"]

    async with session.get(f"{BASE_URL}/api/poll-data?poll_id={poll_id}") as res:
        if res.status != 200:
            raise RuntimeError(f"Gagal mengambil kandidat untuk poll_id={poll_id}")
        pdata = await res.json()
        candidates = pdata.get("candidates", [])
        candidate_ids = [c["id"] for c in candidates]

    return poll_id, poll_title, poll_status, candidate_ids


async def simulasi_pemilih_staggered(
    session: aiohttp.ClientSession,
    index: int,
    poll_id: int,
    candidate_ids: list,
    stats: dict
):
    # 1. Staggered delay: user masuk bertahap
    await asyncio.sleep((index - 1) * JEDA_MASUK_PER_USER)

    nim = f"D1041241{index:03d}"        # D1041241001 s/d D1041241080
    password = f"pass{index:03d}"       # pass001 s/d pass080
    pilihan = random.choice(candidate_ids)

    try:
        # 2. Buka halaman utama
        async with session.get(f"{BASE_URL}/") as res_home:
            await res_home.read()

        # 3. Login Pemilih
        async with session.post(
            f"{BASE_URL}/api/login",
            json={"nim": nim, "password": password, "poll_id": poll_id}
        ) as res_login:
            if res_login.status != 200:
                err = await res_login.text()
                stats["gagal"].append(f"{nim} Login ({res_login.status}): {err[:80]}")
                return

        # 4. Simulasi pemilih membaca profil kandidat
        for _ in range(2):
            async with session.get(f"{BASE_URL}/api/poll-data?poll_id={poll_id}") as r:
                await r.read()
            await asyncio.sleep(random.uniform(1.0, 2.5))

        # 5. Kirim Suara (Vote)
        t_vote_start = time.perf_counter()
        async with session.post(
            f"{BASE_URL}/api/vote",
            json={"nim": nim, "candidate_id": pilihan, "poll_id": poll_id}
        ) as res_vote:
            vote_latency = time.perf_counter() - t_vote_start
            stats["latencies"].append(vote_latency)

            if res_vote.status == 200:
                stats["sukses"] += 1
                if stats["sukses"] % 10 == 0:
                    print(f"  [Progress] {stats['sukses']}/{JUMLAH_USER} suara berhasil masuk...")
            else:
                err = await res_vote.text()
                stats["gagal"].append(f"{nim} Vote ({res_vote.status}): {err[:80]}")
                return

        # 6. Simulasi tetap memantau halaman quick count selama 50 detik
        selesai_pantau = time.perf_counter() + DURASI_PANTAU_LIVE
        while time.perf_counter() < selesai_pantau:
            async with session.get(f"{BASE_URL}/api/poll-data?poll_id={poll_id}") as r:
                await r.read()
            await asyncio.sleep(random.uniform(2.5, 4.0))

    except Exception as e:
        stats["gagal"].append(f"{nim} Exception: {str(e)}")


async def main():
    connector = aiohttp.TCPConnector(limit=100)
    async with aiohttp.ClientSession(connector=connector) as session:
        poll_id, poll_title, poll_status, candidate_ids = await ambil_target_polling(session)

        print("=" * 55)
        print("STAGGERED STRESS TEST (80 PEMILIH BERSAMAAN)")
        print("=" * 55)
        print(f"Target Server : {BASE_URL}")
        print(f"Agenda Aktif  : [{poll_id}] {poll_title} (Status: {poll_status})")
        print(f"ID Kandidat   : {candidate_ids}")
        print(f"Akun Uji      : D1041241001 (pass001) - D1041241080 (pass080)")
        print(f"Estimasi Waktu: ~{int(JUMLAH_USER * JEDA_MASUK_PER_USER + DURASI_PANTAU_LIVE)} detik")
        print("=" * 55)

        if poll_status != "running":
            print("PERINGATAN: Status agenda bukan 'running'. Mulai dulu waktunya di /admin!")
            return
        if not candidate_ids:
            print("ERROR: Belum ada kandidat pada agenda ini!")
            return

        stats = {"sukses": 0, "gagal": [], "latencies": []}
        waktu_mulai = time.perf_counter()

        print("\nMemulai gelombang pemilih...")
        tasks = [
            simulasi_pemilih_staggered(session, i, poll_id, candidate_ids, stats)
            for i in range(1, JUMLAH_USER + 1)
        ]
        await asyncio.gather(*tasks)

        total_durasi = time.perf_counter() - waktu_mulai
        lats = stats["latencies"]

        print("\n" + "=" * 55)
        print("HASIL STAGGERED STRESS TEST")
        print("=" * 55)
        print(f"Total Durasi Uji      : {total_durasi:.2f} detik")
        print(f"Vote Berhasil (200 OK): {stats['sukses']} / {JUMLAH_USER} user")
        print(f"Vote Gagal            : {len(stats['gagal'])} / {JUMLAH_USER} user")
        if lats:
            print(f"Rata-rata Respon Vote : {sum(lats)/len(lats):.3f} detik")
            print(f"Respon Vote Terlama   : {max(lats):.3f} detik")
        print("=" * 55)

        if stats["gagal"]:
            print("\nContoh Error (maksimal 5):")
            for msg in stats["gagal"][:5]:
                print(" -", msg)


if __name__ == "__main__":
    asyncio.run(main())