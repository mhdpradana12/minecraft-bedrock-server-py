# Minecraft Bedrock Server Manager

Alat untuk mengelola **Minecraft Bedrock Dedicated Server** di Linux, terdiri dari dua bagian:

| File | Peran |
|---|---|
| `mc_server.py` | Dijalankan **di server**. Menyediakan CLI interaktif dan **REST API** untuk mengontrol server Bedrock |
| `mc_manager.py` | **Client** CLI yang dijalankan dari komputer mana saja dan berkomunikasi dengan server lewat REST API |

```mermaid
flowchart LR
    C[mc_manager.py<br/>client] -- HTTP + API Key --> A[mc_server.py api<br/>REST API :5757]
    A --> S[systemd service<br/>minecraft]
    S --> B[bedrock_server<br/>UDP 19132]
    P[Pemain Minecraft] -- UDP 19132 --> B
```

## Fitur

- **Instalasi otomatis** Bedrock Dedicated Server dari API resmi Mojang, termasuk pembuatan systemd service.
- **Kontrol server**: start, stop, restart, status (PID, memori, CPU, port), dan log.
- **Editor `server.properties`** (interaktif atau lewat `--set` dan `--get`).
- **Manajemen world**: lihat daftar, upload (`.zip`), ganti world aktif, dan hapus.
- **Manajemen resource pack**: install `.mcpack` atau `.zip`, lihat, dan hapus. Pack otomatis didaftarkan ke world aktif.
- **Backup dan restore** world dalam format `.tar.gz`.
- **Auto-stop** server saat idle dan **jadwal restart** harian lewat cron.
- **REST API** dengan autentikasi API Key.
- **Client terpisah** tanpa dependensi tambahan (hanya library bawaan Python).

## Kebutuhan

**Di server:**

- Linux dengan **systemd** (dites untuk Ubuntu), dengan user `ubuntu` sebagai default.
- Python **3.10+**.
- `sudo` tanpa password, karena skrip memanggil `systemctl` dan `journalctl` lewat `sudo`.
- Flask, hanya untuk mode API: `pip install flask`.
- Port **UDP 19132** (game) dan **TCP 5757** (API) terbuka di firewall.

**Di komputer client:** Python 3.10+, tanpa library tambahan.

## Instalasi

### Di server

1. Salin `mc_server.py` ke server.
2. (Opsional) Buat perintah singkat `mc`:
   ```
   chmod +x mc_server.py
   sudo ln -s "$(pwd)/mc_server.py" /usr/local/bin/mc
   ```
3. Install Bedrock server (melewati langkah ini pun bisa, karena menu interaktif menawarkan install otomatis bila server belum ada):
   ```
   python3 mc_server.py install
   ```
4. Jalankan REST API:
   ```
   pip install flask
   python3 mc_server.py api
   ```
   Saat pertama kali dijalankan, **API Key** dibuat dan ditampilkan di terminal, lalu disimpan di `~/.mc_server_config.json`. Agar API tetap hidup setelah terminal ditutup, jalankan di `tmux`/`screen` atau buat sebagai systemd service.

### Di komputer client

1. Salin `mc_manager.py`.
2. Jalankan wizard setup, lalu isi URL server dan API Key:
   ```
   python3 mc_manager.py setup
   ```
   Contoh URL: `http://IP_SERVER:5757`. Konfigurasi tersimpan di `~/.mc_client_config.json`.
3. Jalankan menu interaktif:
   ```
   python3 mc_manager.py
   ```

## Pemakaian

### CLI di server (`mc_server.py` atau `mc`)

| Perintah | Fungsi |
|---|---|
| `mc` | Menu interaktif |
| `mc api` | Jalankan REST API |
| `mc install [--force]` | Install Bedrock server (`--force` untuk install ulang) |
| `mc start` / `stop` / `restart` | Kontrol server |
| `mc status` | Status detail |
| `mc logs [-f] [-n JUMLAH]` | Lihat log (`-f` untuk realtime) |
| `mc config` | Edit properties secara interaktif |
| `mc config --set gamemode=creative` | Ubah properties |
| `mc config --get gamemode` | Baca satu properti |
| `mc world [--list \| --upload FILE.zip \| --switch \| --delete]` | Manajemen world |
| `mc pack [--list \| --install FILE.mcpack \| --remove]` | Manajemen resource pack |
| `mc backup` | Buat backup |
| `mc backup list` / `mc backup restore` | Lihat dan restore backup |
| `mc autostop --enable 30` / `--disable` | Auto-stop setelah 30 menit tanpa pemain |
| `mc schedule --restart 03:00` / `--clear` | Restart otomatis harian |

### Client (`mc_manager.py`)

| Perintah | Fungsi |
|---|---|
| `python3 mc_manager.py setup` | Atur URL dan API Key server |
| `python3 mc_manager.py` | Menu interaktif |
| `start` / `stop` / `restart` / `status` | Kontrol dan status server |
| `install` | Install Bedrock server lewat API |
| `logs [-f] [-n JUMLAH]` | Log (mode `-f` memakai polling tiap 3 detik) |
| `config [--set KEY=VALUE ...] [--get KEY]` | Baca dan ubah properties |
| `world --list` / `--upload FILE.zip` / `--switch NAMA` / `--delete NAMA` | Manajemen world |
| `pack --list` / `--install FILE.mcpack` / `--remove` | Manajemen resource pack |
| `backup create` / `backup list` | Buat dan lihat backup |

> Restore backup, auto-stop, dan jadwal restart saat ini dijalankan lewat CLI di server (`mc_server.py`), bukan lewat client.

Perubahan pada `server.properties`, world aktif, atau resource pack baru berlaku setelah server di-restart.

## REST API

Semua endpoint diawali `/api`. Autentikasi memakai header `X-API-Key: <api_key>` (atau parameter `?api_key=`). Kecuali `/api/ping`.

| Method | Endpoint | Fungsi |
|---|---|---|
| GET | `/api/ping` | Cek koneksi (tanpa autentikasi) |
| GET | `/api/status` | Status server |
| POST | `/api/server/start` · `/stop` · `/restart` | Kontrol server |
| GET | `/api/server/logs?lines=100` | Log server |
| POST | `/api/server/install` | Install Bedrock server |
| GET / POST | `/api/properties` | Baca / ubah properties (body JSON `{"key": "value"}`) |
| GET | `/api/worlds` | Daftar world |
| POST | `/api/worlds/switch` | Ganti world aktif (`{"name": "..."}`) |
| POST | `/api/worlds/upload` | Upload world (multipart: `file`, `world_name` opsional) |
| POST | `/api/worlds/delete` | Hapus world (`{"name": "..."}`) |
| GET | `/api/packs` | Daftar resource pack |
| POST | `/api/packs/install` | Install pack (multipart: `file`) |
| POST | `/api/packs/remove` | Hapus pack (`{"folder": "..."}`) |
| GET | `/api/backups` | Daftar backup |
| POST | `/api/backups/create` | Buat backup |

Contoh:

```
curl -H "X-API-Key: API_KEY_KAMU" http://IP_SERVER:5757/api/status
```

## Konfigurasi

Pengaturan di server lewat environment variable:

| Variabel | Default | Keterangan |
|---|---|---|
| `MC_SERVER_DIR` | `/home/ubuntu/bedrock-server` | Folder instalasi Bedrock server |
| `MC_BACKUP_DIR` | `/home/ubuntu/mc-backups` | Folder penyimpanan backup |
| `MC_API_PORT` | `5757` | Port REST API |

File yang dibuat otomatis:

| File | Isi |
|---|---|
| `~/.mc_server_config.json` | API Key dan pengaturan auto-stop/jadwal (di server) |
| `~/.mc_client_config.json` | URL dan API Key server (di client) |

## Catatan Penting

- Backup menghentikan server sementara (bila sedang berjalan), lalu menjalankannya lagi setelah selesai.
- API memakai **HTTP biasa**, jadi API Key terkirim tanpa enkripsi. Batasi akses port 5757 hanya untuk IP yang dipercaya, atau pasang reverse proxy dengan HTTPS.
- **Jangan bagikan API Key.** Siapa pun yang memilikinya bisa mengontrol server.
