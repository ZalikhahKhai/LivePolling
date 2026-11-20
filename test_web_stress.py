import asyncio
import httpx
import time

BASE_URL = "http://127.0.0.1:8000"
TOTAL_CLIENTS = 80

async def simulate_voter(client, i):
    nim = f"D1041241{i:03d}"
    password = f"pass{i:03d}"
    
    try:
        # 1. Request Login Asinkron
        login_res = await client.post(
            f"{BASE_URL}/api/login",
            json={"nim": nim, "password": password}
        )
        
        if login_res.status_code == 200:
            # 2. Request Vote Asinkron (Bergantian milih ID kandidat 1 atau 2)
            candidate_id = 1 if i % 2 == 0 else 2
            vote_res = await client.post(
                f"{BASE_URL}/api/vote",
                json={"nim": nim, "candidate_id": candidate_id}
            )
            
            if vote_res.status_code == 200:
                print(f"[+] {nim} Berhasil Login & Milih Kandidat {candidate_id}")
            else:
                print(f"[!] {nim} Gagal Vote: {vote_res.json().get('detail')}")
        else:
            print(f"[-] {nim} Gagal Login: {login_res.json().get('detail')}")

    except Exception as e:
        print(f"[ERROR] {nim}: {e}")

async def main():
    print(f"=== MEMULAI STRESS TEST: {TOTAL_CLIENTS} USER SERENTAK ===")
    start_time = time.time()
    
    # Membuat 80 permintaan TCP/HTTP secara bersamaan
    async with httpx.AsyncClient(timeout=30.0) as client:
        tasks = [simulate_voter(client, i) for i in range(1, TOTAL_CLIENTS + 1)]
        await asyncio.gather(*tasks)
        
    elapsed = time.time() - start_time
    print(f"\n[SUKSES] Berhasil memproses {TOTAL_CLIENTS} user serentak dalam {elapsed:.2f} detik!")

if __name__ == "__main__":
    asyncio.run(main())