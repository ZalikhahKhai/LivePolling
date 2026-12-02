"""
STRESS TEST: 80 pemilih berebut vote saat timer global tinggal sangat singkat.

Skenario:
  1. Skrip membuat agenda polling BARU khusus uji (data agenda lama tidak tersentuh).
  2. 2 kandidat dibuat, akun D1041241001..080 dimasukkan ke DPT, lalu semuanya login
     (login dilakukan SEBELUM timer jalan, seperti pemilih yang sudah siap di halaman).
  3. Timer di-set N detik (default 3 detik) dan dimulai.
  4. Begitu timer jalan, 80 pemilih mengirim vote pada waktu acak dalam jendela
     --window detik (default 3 detik). Sebagian akan kebagian sebelum waktu habis,
     sebagian sesudahnya.
  5. Hasil dilaporkan: berapa yang sukses, berapa ditolak karena waktu habis, dan
     apakah jumlah suara di database SAMA dengan jumlah respon 200 (konsistensi data).

Pemakaian:
  pip install aiohttp
  python test_timer_habis_stress.py                       # ke server Railway (default)
  python test_timer_habis_stress.py --url http://127.0.0.1:8000
  python test_timer_habis_stress.py --timer 3 --window 3 --users 80
  python test_timer_habis_stress.py --window 0            # semua vote tepat bersamaan
  python test_timer_habis_stress.py --double              # tiap pemilih kirim 2 vote bersamaan
                                                          # (menguji pencegahan suara ganda)

Syarat: akun D1041241001..D1041241080 (password pass001..pass080) sudah ada di tabel users.
"""
import argparse
import asyncio
import random
import time
from collections import Counter

import aiohttp

DEFAULT_URL = "https://web-production-d76afbe0.up.railway.app"


async def call(session, method, url, **kw):
    """Kirim request, kembalikan (status_http, data_json_atau_teks)."""
    try:
        async with session.request(method, url, **kw) as res:
            text = await res.text()
            try:
                import json
                return res.status, json.loads(text)
            except Exception:
                return res.status, text
    except Exception as e:  # koneksi gagal, timeout, dll.
        return 0, f"EXCEPTION: {e}"


def detail_of(data):
    if isinstance(data, dict):
        return str(data.get("detail") or data.get("message") or data)
    return str(data)


def klasifikasi(status, data):
    if status == 200:
        return "sukses"
    d = detail_of(data).lower()
    if status == 400 and ("ditutup" in d or "waktu global" in d):
        return "ditolak_waktu_habis"
    if status == 400 and "sudah pernah memilih" in d:
        return "ditolak_dobel"
    if status == 400 and "sesi" in d:
        return "ditolak_sesi_habis"
    return "lainnya"


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--users", type=int, default=80)
    ap.add_argument("--timer", type=int, default=3, help="durasi timer global (detik)")
    ap.add_argument("--window", type=float, default=3.0,
                    help="vote dikirim acak dalam 0..window detik sejak timer mulai (0 = serentak)")
    ap.add_argument("--prefix", default="D1041241", help="awalan NIM akun uji")
    ap.add_argument("--double", action="store_true", help="tiap pemilih kirim 2 vote bersamaan")
    args = ap.parse_args()

    base = args.url.rstrip("/")
    connector = aiohttp.TCPConnector(limit=0)
    timeout = aiohttp.ClientTimeout(total=60)

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as s:
        # ---------- 1. Buat agenda uji (status waiting, belum jalan) ----------
        judul = f"STRESS TEST timer {args.timer}s - {time.strftime('%H:%M:%S')}"
        st, data = await call(s, "POST", f"{base}/api/admin/polls", json={
            "title": judul, "hours": 0, "minutes": 0, "seconds": args.timer,
            "start_now": False, "include_all_users": False})
        if st != 200:
            print("Gagal membuat agenda uji:", st, data)
            return
        poll_id = data["poll_id"]

        # ---------- 2. Kandidat, DPT, login ----------
        for nomor, nama in (("Kandidat 01", "Uji A"), ("Kandidat 02", "Uji B")):
            await call(s, "POST", f"{base}/api/admin/candidates",
                       data={"poll_id": str(poll_id), "nomor_urut": nomor, "name": nama})
        st, data = await call(s, "GET", f"{base}/api/poll-data?poll_id={poll_id}")
        cand_ids = [c["id"] for c in data["candidates"]]
        st, data = await call(s, "POST", f"{base}/api/admin/voters/bulk-assign",
                              json={"poll_id": poll_id, "nim_prefix": args.prefix})

        akun = [(f"{args.prefix}{i:03d}", f"pass{i:03d}") for i in range(1, args.users + 1)]

        async def login(nim, pw):
            st, d = await call(s, "POST", f"{base}/api/login",
                               json={"nim": nim, "password": pw, "poll_id": poll_id})
            return nim, st, d

        hasil_login = await asyncio.gather(*[login(n, p) for n, p in akun])
        siap = [n for n, st, _ in hasil_login if st == 200]
        gagal_login = [(n, detail_of(d)[:60]) for n, st, d in hasil_login if st != 200]

        print("=" * 60)
        print("STRESS TEST: TIMER HABIS SAAT PEMILIH BERDATANGAN")
        print("=" * 60)
        print(f"Server        : {base}")
        print(f"Agenda uji    : [{poll_id}] {judul}")
        print(f"Timer global  : {args.timer} detik | Jendela kirim vote: 0-{args.window} detik")
        print(f"Pemilih siap  : {len(siap)} / {args.users} (login berhasil)")
        print(f"Mode          : {'DOUBLE (2 vote bersamaan per pemilih)' if args.double else 'normal (1 vote per pemilih)'}")
        if gagal_login:
            print(f"Gagal login   : {len(gagal_login)} akun, contoh: {gagal_login[:3]}")
        if not siap:
            print("Tidak ada pemilih yang bisa login. Pastikan akun uji ada di tabel users.")
            return

        # ---------- 3. Mulai timer, lalu semua vote ----------
        st, data = await call(s, "POST", f"{base}/api/admin/timer/start",
                              json={"poll_id": poll_id, "hours": 0, "minutes": 0, "seconds": args.timer})
        if st != 200:
            print("Gagal memulai timer:", st, data)
            return
        t0 = time.perf_counter()   # patokan: timer baru saja dimulai di server

        catatan = []

        async def kirim_vote(nim, cand, delay, copy):
            await asyncio.sleep(max(0.0, t0 + delay - time.perf_counter()))
            kirim = time.perf_counter() - t0
            st, d = await call(s, "POST", f"{base}/api/vote",
                               json={"nim": nim, "candidate_id": cand, "poll_id": poll_id})
            terima = time.perf_counter() - t0
            catatan.append({"nim": nim, "copy": copy, "kirim": kirim, "terima": terima,
                            "http": st, "jenis": klasifikasi(st, d), "pesan": detail_of(d)})

        async def pemilih(nim):
            delay = random.uniform(0, args.window) if args.window > 0 else 0.0
            cand = random.choice(cand_ids)
            jumlah = 2 if args.double else 1
            await asyncio.gather(*[kirim_vote(nim, cand, delay, k) for k in range(jumlah)])

        await asyncio.gather(*[pemilih(n) for n in siap])

        # ---------- 4. Verifikasi ke database ----------
        await asyncio.sleep(0.5)
        st, dash = await call(s, "GET", f"{base}/api/admin/dashboard?poll_id={poll_id}")

    # ---------- 5. Laporan ----------
    hitung = Counter(c["jenis"] for c in catatan)
    sukses_per_nim = Counter(c["nim"] for c in catatan if c["jenis"] == "sukses")
    dobel = [n for n, k in sukses_per_nim.items() if k > 1]
    lat = sorted(c["terima"] - c["kirim"] for c in catatan)
    p95 = lat[int(len(lat) * 0.95) - 1] if lat else 0

    ditolak_walau_tepat = [c for c in catatan
                           if c["jenis"] == "ditolak_waktu_habis" and c["kirim"] < args.timer]
    lolos_telat = [c for c in catatan if c["jenis"] == "sukses" and c["kirim"] > args.timer + 0.3]

    print("\n" + "=" * 60)
    print("HASIL")
    print("=" * 60)
    print(f"Total request vote           : {len(catatan)}")
    print(f"Sukses (200 OK)              : {hitung['sukses']}")
    print(f"Ditolak: waktu global habis  : {hitung['ditolak_waktu_habis']}")
    if args.double:
        print(f"Ditolak: sudah memilih       : {hitung['ditolak_dobel']}  (vote kembar yang berhasil dicegah)")
    print(f"Ditolak: sesi habis          : {hitung['ditolak_sesi_habis']}")
    print(f"Lainnya / error              : {hitung['lainnya']}")
    print(f"Respon vote  rata-rata       : {sum(lat)/len(lat):.3f} dtk | p95: {p95:.3f} dtk | terlama: {max(lat):.3f} dtk")
    print(f"Ditolak padahal dikirim SEBELUM batas (jam klien): {len(ditolak_walau_tepat)}")
    print(f"Berhasil padahal dikirim SESUDAH batas +0,3 dtk : {len(lolos_telat)}")
    print("  (dua angka di atas dipengaruhi selisih jam dan latensi jaringan; selisih kecil itu wajar)")

    print("\nSebaran waktu kirim vote (tiap 0,5 detik):  O = sukses, X = ditolak")
    maks = int((max(c["kirim"] for c in catatan)) / 0.5) + 1
    for b in range(maks):
        lo, hi = b * 0.5, (b + 1) * 0.5
        isi = [c for c in catatan if lo <= c["kirim"] < hi]
        o = sum(1 for c in isi if c["jenis"] == "sukses")
        x = len(isi) - o
        tanda = "  <-- timer habis" if lo < args.timer <= hi else ""
        print(f"  {lo:4.1f}-{hi:4.1f}s | {'O' * o}{'X' * x}  ({o} ok, {x} tolak){tanda}")

    print("\nKONSISTENSI DATA (jumlah respon 200 vs isi database)")
    if isinstance(dash, dict):
        total_db = dash["total_votes"]
        voted_db = dash["voted_users"]
        jml_kandidat = sum(c["votes"] for c in dash["candidates"])
        print(f"  Respon 200                  : {hitung['sukses']}")
        print(f"  Total suara di database     : {total_db}  (jumlah votes semua kandidat: {jml_kandidat})")
        print(f"  Pemilih berstatus sudah vote: {voted_db}")
        print(f"  Pemilih dengan >1 respon 200: {len(dobel)}")
        ok = (hitung["sukses"] == total_db == jml_kandidat == voted_db) and not dobel
        print("  >>> KONSISTEN: tidak ada suara ganda atau hilang" if ok
              else "  >>> TIDAK KONSISTEN: periksa angka di atas!")
    else:
        print("  Gagal membaca dashboard:", dash)

    if hitung["lainnya"]:
        print("\nContoh error lain (maks 5):")
        for c in [c for c in catatan if c["jenis"] == "lainnya"][:5]:
            print(f"  - {c['nim']} ({c['http']}): {c['pesan'][:80]}")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
