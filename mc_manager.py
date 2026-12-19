#!/usr/bin/env python3
"""
mc_manager.py — Minecraft Bedrock Manager Client
=================================================
CLI client yang berkomunikasi dengan mc_server.py via REST API.
Bisa dijalankan dari mana saja — tidak harus di server yang sama.

Setup pertama kali:
  python3 mc_manager.py setup   → Masukkan URL dan API Key server
  python3 mc_manager.py         → Menu interaktif

Cara pakai:
  mc_manager start / stop / restart / status
  mc_manager logs [-f]
  mc_manager config [--set key=val] [--get key]
  mc_manager world [--list | --switch NAME | --upload FILE.zip | --delete NAME]
  mc_manager pack [--list | --install FILE.mcpack | --remove FOLDER]
  mc_manager backup [list | create | create --safe]
  mc_manager autostop [--enable MIN | --disable]
  mc_manager schedule [--restart HH:MM | --clear]
"""

import os
import sys
import json
import argparse
import time
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path

# ─── CONFIG ───────────────────────────────────────────────────────────────────

# ✅ Config terpisah dari mc_server.py (hanya simpan koneksi, bukan server state)
CLIENT_CONFIG = Path.home() / ".mc_client_config.json"
DEFAULT_PORT  = 5757

# ANSI
RED    = "\033[91m"
GREEN  = "\033[92m"
YELLOW = "\033[93m"
CYAN   = "\033[96m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

# ─── PRINT HELPERS ────────────────────────────────────────────────────────────

def ok(msg):   print(f"{GREEN}✅ {msg}{RESET}")
def err(msg):  print(f"{RED}❌ {msg}{RESET}")
def warn(msg): print(f"{YELLOW}⚠️  {msg}{RESET}")
def info(msg): print(f"{CYAN}ℹ️  {msg}{RESET}")

def print_header(server_url=""):
    print(f"""
{CYAN}{BOLD}╔══════════════════════════════════════════╗
║     🎮  Minecraft Bedrock Manager       ║
╚══════════════════════════════════════════╝{RESET}""")
    if server_url:
        print(f"  Server: {CYAN}{server_url}{RESET}")

# ─── CLIENT CONFIG ────────────────────────────────────────────────────────────

def load_client_config() -> dict:
    if CLIENT_CONFIG.exists():
        try:
            with open(CLIENT_CONFIG) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}

def save_client_config(data: dict):
    with open(CLIENT_CONFIG, "w") as f:
        json.dump(data, f, indent=2)

# ─── SETUP WIZARD ─────────────────────────────────────────────────────────────

def setup_wizard(force: bool = False) -> dict:
    """
    Wizard pertama kali untuk konfigurasi koneksi ke mc_server.py.
    Disimpan di ~/.mc_client_config.json
    """
    cfg = load_client_config()
    if cfg.get("server_url") and cfg.get("api_key") and not force:
        return cfg

    print(f"""
{CYAN}{BOLD}╔══════════════════════════════════════════╗
║      Setup Koneksi ke MC Server API     ║
╚══════════════════════════════════════════╝{RESET}

Pastikan mc_server.py sudah berjalan di server dengan: mc api
API Key bisa dilihat di output terminal mc_server.py saat pertama kali dijalankan.
Atau di file: ~/.mc_config.json (di server) → cari "api_key".
""")

    current_url = cfg.get("server_url", "")
    current_key = cfg.get("api_key", "")

    prompt_url = f"URL server [{current_url or f'http://<IP>:{DEFAULT_PORT}'}]: "
    url = input(prompt_url).strip()
    if not url:
        url = current_url
    if not url:
        err("URL server wajib diisi.")
        sys.exit(1)
    # Normalize: hapus trailing slash
    url = url.rstrip("/")
    if not url.startswith("http"):
        url = "http://" + url

    prompt_key = f"API Key [{current_key[:8] + '...' if current_key else 'belum ada'}]: "
    key = input(prompt_key).strip()
    if not key:
        key = current_key
    if not key:
        err("API Key wajib diisi.")
        sys.exit(1)

    # Test koneksi
    info(f"Mencoba koneksi ke {url}/api/ping ...")
    try:
        req = urllib.request.Request(f"{url}/api/ping")
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read())
        if data.get("message") == "pong":
            ok("Koneksi berhasil!")
        else:
            warn(f"Server merespons tapi bukan pong: {data}")
    except urllib.error.URLError as e:
        err(f"Tidak bisa terhubung ke {url}: {e}")
        print(f"\n  Pastikan:")
        print(f"  1. mc_server.py sudah jalan: python3 mc_server.py api")
        print(f"  2. Port {DEFAULT_PORT}/TCP sudah dibuka di firewall")
        print(f"  3. URL benar: {url}\n")
        if input("Simpan config meski gagal koneksi? (y/N): ").strip().lower() != "y":
            sys.exit(1)

    cfg["server_url"] = url
    cfg["api_key"]    = key
    save_client_config(cfg)
    ok(f"Config disimpan ke {CLIENT_CONFIG}")
    return cfg

def get_config() -> dict:
    """Load config, jalankan setup wizard kalau belum ada."""
    cfg = load_client_config()
    if not cfg.get("server_url") or not cfg.get("api_key"):
        print(f"\n{YELLOW}Config belum ada. Jalankan setup terlebih dahulu.{RESET}")
        cfg = setup_wizard()
    return cfg

# ─── HTTP CLIENT ──────────────────────────────────────────────────────────────

class ApiClient:
    """
    HTTP client untuk mc_server.py REST API.
    Semua request ke mc_server.py dilakukan lewat class ini.
    """

    def __init__(self, base_url: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.api_key  = api_key

    def _request(self, method: str, endpoint: str,
                  json_data=None, params: dict = None,
                  files: dict = None, timeout: int = 30) -> dict:
        """
        Kirim HTTP request ke server.
        Mendukung: GET, POST (json body), POST (multipart/form-data untuk file upload).
        """
        url = f"{self.base_url}{endpoint}"
        if params:
            qs  = urllib.parse.urlencode(params)
            url = f"{url}?{qs}"

        headers = {"X-API-Key": self.api_key}

        if files:
            # Multipart form-data untuk upload file
            boundary = b"----McManagerBoundary"
            body_parts = []
            for field_name, (filename, file_data, content_type) in files.items():
                body_parts.append(
                    b"--" + boundary + b"\r\n" +
                    f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode() +
                    f"Content-Type: {content_type}\r\n\r\n".encode() +
                    file_data + b"\r\n"
                )
            # Tambahkan form fields (misal world_name)
            if isinstance(json_data, dict):
                for k, v in json_data.items():
                    if v is not None:
                        body_parts.append(
                            b"--" + boundary + b"\r\n" +
                            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode() +
                            str(v).encode() + b"\r\n"
                        )
            body = b"".join(body_parts) + b"--" + boundary + b"--\r\n"
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary.decode()}"
        elif json_data is not None:
            body = json.dumps(json_data).encode()
            headers["Content-Type"] = "application/json"
        else:
            body = None

        req = urllib.request.Request(url, data=body, headers=headers, method=method)

        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read())
            except Exception:
                return {"status": "error", "message": f"HTTP {e.code}: {e.reason}"}
        except urllib.error.URLError as e:
            raise ConnectionError(
                f"Tidak bisa terhubung ke {self.base_url}\n"
                f"  Penyebab: {e.reason}\n"
                f"  Pastikan mc_server.py sudah berjalan dan port terbuka."
            )

    def get(self, endpoint: str, params: dict = None) -> dict:
        return self._request("GET", endpoint, params=params)

    def post(self, endpoint: str, data=None, files=None) -> dict:
        return self._request("POST", endpoint, json_data=data, files=files)

    def upload_file(self, endpoint: str, file_path: Path,
                    field_name: str = "file", extra_fields: dict = None) -> dict:
        """Upload file (world zip, mcpack) ke server."""
        with open(file_path, "rb") as f:
            file_data = f.read()
        files = {
            field_name: (
                file_path.name,
                file_data,
                "application/octet-stream",
            )
        }
        return self._request("POST", endpoint, json_data=extra_fields, files=files, timeout=120)

# ─── COMMAND HELPERS ──────────────────────────────────────────────────────────

def handle_response(resp: dict, success_msg: str = "") -> bool:
    """Handle response dari API: print success/error, return True jika ok."""
    if resp.get("status") == "ok":
        msg = success_msg or resp.get("message", "OK")
        ok(msg)
        return True
    else:
        err(resp.get("message", "Error tidak diketahui"))
        return False

# ─── COMMANDS ─────────────────────────────────────────────────────────────────

def cmd_start(client: ApiClient, args=None):
    info("Memulai server...")
    handle_response(client.post("/api/server/start"))

def cmd_stop(client: ApiClient, args=None):
    info("Menghentikan server...")
    handle_response(client.post("/api/server/stop"))

def cmd_restart(client: ApiClient, args=None):
    info("Merestart server...")
    handle_response(client.post("/api/server/restart"))

def cmd_status(client: ApiClient, args=None):
    resp = client.get("/api/status")
    if resp.get("status") != "ok":
        err(resp.get("message", "Gagal fetch status"))
        return
    d = resp.get("data", {})
    running = d.get("running", False)

    print(f"\n{BOLD}📊 Status Server:{RESET}")
    print(f"  Status   : {GREEN}RUNNING{RESET}" if running else f"  Status   : {RED}STOPPED{RESET}")
    if running:
        print(f"  PID      : {d.get('pid', '-')}")
        mem = d.get("memory_mb")
        cpu = d.get("cpu_pct")
        if mem is not None: print(f"  Memory   : {mem} MB")
        if cpu is not None: print(f"  CPU      : {cpu}%")
    port = d.get("port_open", False)
    print(f"  Port     : {GREEN}OPEN{RESET} (UDP 19132)" if port else f"  Port     : {RED}CLOSED{RESET} (UDP 19132)")
    if d.get("since"):
        print(f"  Sejak    : {d['since']}")
    print(f"  World    : {d.get('world', '-')}")
    print(f"  Mode     : {d.get('gamemode', '-')}")
    print(f"  Players  : maks {d.get('max_players', '-')}")
    print(f"  Online   : {d.get('online_mode', '-')} (Xbox Live auth)")
    if d.get("public_ip"):
        print(f"  IP Publik: {d['public_ip']}")
    print(f"  Installed: {'Ya' if d.get('installed') else 'Tidak'}")
    print()

def cmd_logs(client: ApiClient, args=None):
    lines  = getattr(args, "lines", 50) or 50
    follow = getattr(args, "follow", False)
    if follow:
        info("Polling log setiap 3 detik (Ctrl+C untuk berhenti)...")
        seen = set()
        while True:
            try:
                resp = client.get("/api/server/logs", params={"lines": lines})
                if resp.get("status") == "ok":
                    log_text = resp["data"].get("logs", "")
                    for line in log_text.splitlines():
                        if line not in seen:
                            print(line)
                            seen.add(line)
                    if len(seen) > 2000:
                        seen = set(list(seen)[-1000:])
                time.sleep(3)
            except KeyboardInterrupt:
                print()
                break
    else:
        resp = client.get("/api/server/logs", params={"lines": lines})
        if resp.get("status") == "ok":
            print(resp["data"].get("logs", ""))
        else:
            err(resp.get("message", "Gagal fetch log"))

def cmd_config(client: ApiClient, args=None):
    if args and getattr(args, "set", None):
        data = {}
        for item in args.set:
            if "=" not in item:
                err(f"Format salah: {item} (gunakan key=value)")
                continue
            k, _, v = item.partition("=")
            data[k.strip()] = v.strip()
        if data:
            handle_response(client.post("/api/properties", data=data))
        return

    if args and getattr(args, "get", None):
        resp = client.get("/api/properties")
        if resp.get("status") == "ok":
            props = resp["data"]
            key   = args.get
            val   = props.get(key, "(tidak ditemukan)")
            print(f"{key} = {CYAN}{val}{RESET}")
        else:
            err(resp.get("message"))
        return

    # Interactive
    resp = client.get("/api/properties")
    if resp.get("status") != "ok":
        err(resp.get("message", "Gagal fetch properties"))
        return
    props = resp["data"]

    COMMON_KEYS = [
        "server-name", "gamemode", "difficulty", "max-players",
        "level-name", "level-seed", "allow-cheats", "online-mode",
        "white-list", "view-distance", "tick-distance",
        "player-idle-timeout", "server-port",
        "default-player-permission-level",
    ]
    DESCRIPTIONS = {
        "server-name":        "Nama server",
        "gamemode":           "survival/creative/adventure",
        "difficulty":         "peaceful/easy/normal/hard",
        "max-players":        "Maksimal pemain",
        "level-name":         "Nama world",
        "level-seed":         "Seed world (kosong = random)",
        "allow-cheats":       "true/false",
        "online-mode":        "true = wajib Xbox Live, false = bebas",
        "white-list":         "true/false",
        "view-distance":      "4-32",
        "tick-distance":      "4-12",
        "player-idle-timeout":"menit (0=nonaktif)",
        "server-port":        "default 19132",
        "default-player-permission-level": "visitor/member/operator",
    }

    print(f"\n{BOLD}⚙️  Server Properties{RESET}")
    print(f"{'─'*56}")
    for i, key in enumerate(COMMON_KEYS, 1):
        val  = props.get(key, "-")
        desc = DESCRIPTIONS.get(key, "")
        print(f"  {YELLOW}{i:2}.{RESET} {key:<35} = {CYAN}{val}{RESET}")
        print(f"       {desc}")
    print(f"  {YELLOW} 0.{RESET} Lihat semua properties")
    print(f"{'─'*56}")

    choice = input("\nPilih nomor untuk edit (0 = lihat semua, Enter = batal): ").strip()
    if choice == "0":
        print(f"\n{BOLD}Semua Properties:{RESET}")
        for k, v in sorted(props.items()):
            print(f"  {k:<40} = {CYAN}{v}{RESET}")
        return
    if not choice:
        return
    try:
        idx = int(choice) - 1
        if 0 <= idx < len(COMMON_KEYS):
            key     = COMMON_KEYS[idx]
            current = props.get(key, "")
            print(f"\n  {BOLD}{key}{RESET} — {DESCRIPTIONS.get(key, '')}")
            print(f"  Nilai sekarang: {CYAN}{current}{RESET}")
            new_val = input("  Nilai baru (Enter untuk batal): ").strip()
            if new_val:
                handle_response(client.post("/api/properties", data={key: new_val}))
    except (ValueError, IndexError):
        err("Pilihan tidak valid.")

def cmd_world(client: ApiClient, args=None):

    def list_worlds():
        resp = client.get("/api/worlds")
        if resp.get("status") != "ok":
            err(resp.get("message"))
            return []
        worlds = resp["data"].get("worlds", [])
        print(f"\n{BOLD}🌍 World di Server:{RESET}")
        print(f"{'─'*52}")
        if not worlds:
            warn("Belum ada world.")
            return []
        for i, w in enumerate(worlds, 1):
            marker = f" {GREEN}← aktif{RESET}" if w.get("active") else ""
            print(f"  {YELLOW}{i}.{RESET} {w['name']:<35} {w.get('size_mb', 0)} MB{marker}")
        print(f"{'─'*52}\n")
        return worlds

    def upload_world(zip_path_str):
        zip_path = Path(zip_path_str)
        if not zip_path.exists():
            err(f"File tidak ditemukan: {zip_path}")
            return
        if zip_path.suffix.lower() != ".zip":
            err("File harus .zip")
            return
        custom_name = input("  Nama world di server (Enter = nama dari file): ").strip()
        info(f"Mengupload {zip_path.name}...")
        resp = client.upload_file(
            "/api/worlds/upload",
            zip_path,
            field_name="file",
            extra_fields={"world_name": custom_name} if custom_name else None,
        )
        handle_response(resp)

    def switch_world():
        worlds = list_worlds()
        if not worlds:
            return
        choice = input("Pilih nomor world untuk diaktifkan (Enter untuk batal): ").strip()
        if not choice:
            return
        try:
            world = worlds[int(choice) - 1]
        except (ValueError, IndexError):
            err("Pilihan tidak valid.")
            return
        resp = client.post("/api/worlds/switch", data={"name": world["name"]})
        handle_response(resp)

    def delete_world():
        worlds = list_worlds()
        if not worlds:
            return
        choice = input("Pilih nomor world untuk dihapus (Enter untuk batal): ").strip()
        if not choice:
            return
        try:
            world = worlds[int(choice) - 1]
        except (ValueError, IndexError):
            err("Pilihan tidak valid.")
            return
        if world.get("active"):
            err("Tidak bisa hapus world yang sedang aktif!")
            return
        if input(f"{RED}Yakin hapus '{world['name']}'? Tidak bisa dibatalkan! (y/N): {RESET}").strip().lower() == "y":
            handle_response(client.post("/api/worlds/delete", data={"name": world["name"]}))

    if args and getattr(args, "upload", None):
        upload_world(args.upload)
    elif args and getattr(args, "list", False):
        list_worlds()
    elif args and getattr(args, "switch", None):
        # Bisa dipakai dengan nama langsung: --switch "My World"
        name = args.switch if isinstance(args.switch, str) else ""
        if name:
            handle_response(client.post("/api/worlds/switch", data={"name": name}))
        else:
            switch_world()
    elif args and getattr(args, "delete", None):
        name = args.delete if isinstance(args.delete, str) else ""
        if name:
            handle_response(client.post("/api/worlds/delete", data={"name": name}))
        else:
            delete_world()
    else:
        while True:
            print(f"\n{BOLD}🌍 Manajemen World:{RESET}")
            print(f"  {YELLOW}1.{RESET} Lihat daftar world")
            print(f"  {YELLOW}2.{RESET} Upload world baru (.zip)")
            print(f"  {YELLOW}3.{RESET} Ganti world aktif")
            print(f"  {YELLOW}4.{RESET} Hapus world")
            print(f"  {YELLOW}0.{RESET} Kembali")
            c = input("\n  Pilih: ").strip()
            if c == "0":   break
            elif c == "1": list_worlds()
            elif c == "2": upload_world(input("  Path file .zip: ").strip())
            elif c == "3": switch_world()
            elif c == "4": delete_world()

def cmd_pack(client: ApiClient, args=None):

    def list_packs():
        resp = client.get("/api/packs")
        if resp.get("status") != "ok":
            err(resp.get("message"))
            return []
        packs = resp["data"].get("packs", [])
        print(f"\n{BOLD}🎨 Resource Pack Terpasang:{RESET}")
        print(f"{'─'*57}")
        if not packs:
            warn("Belum ada resource pack.")
            return []
        for i, p in enumerate(packs, 1):
            print(f"  {YELLOW}{i}.{RESET} {p.get('name','?'):<37} v{p.get('version','-')}  ({p.get('size_kb',0)} KB)")
        print(f"{'─'*57}\n")
        return packs

    def install_pack(path_str):
        path = Path(path_str)
        if not path.exists():
            err(f"File tidak ditemukan: {path}")
            return
        if path.suffix.lower() not in (".mcpack", ".zip"):
            err("File harus .mcpack atau .zip")
            return
        info(f"Mengupload dan install {path.name}...")
        resp = client.upload_file("/api/packs/install", path)
        handle_response(resp)

    def remove_pack():
        packs = list_packs()
        if not packs:
            return
        choice = input("Pilih nomor pack untuk dihapus (Enter untuk batal): ").strip()
        if not choice:
            return
        try:
            pack = packs[int(choice) - 1]
        except (ValueError, IndexError):
            err("Pilihan tidak valid.")
            return
        if input(f"{RED}Yakin hapus pack '{pack.get('name')}'? (y/N): {RESET}").strip().lower() == "y":
            handle_response(client.post("/api/packs/remove", data={"folder": pack["folder"]}))

    if args and getattr(args, "install", None):
        install_pack(args.install)
    elif args and getattr(args, "list", False):
        list_packs()
    elif args and getattr(args, "remove", False):
        remove_pack()
    else:
        while True:
            print(f"\n{BOLD}🎨 Manajemen Resource Pack:{RESET}")
            print(f"  {YELLOW}1.{RESET} Lihat pack terpasang")
            print(f"  {YELLOW}2.{RESET} Install pack baru (.mcpack / .zip)")
            print(f"  {YELLOW}3.{RESET} Hapus pack")
            print(f"  {YELLOW}0.{RESET} Kembali")
            c = input("\n  Pilih: ").strip()
            if c == "0":   break
            elif c == "1": list_packs()
            elif c == "2": install_pack(input("  Path file .mcpack: ").strip())
            elif c == "3": remove_pack()

def cmd_backup_create(client: ApiClient, args=None):
    safe = getattr(args, "safe", False)
    if safe:
        info("Backup mode aman: server akan dihentikan sementara di sisi server.")
    else:
        info("Membuat backup (server tetap berjalan)...")
    resp = client.post("/api/backups/create", data={"stop_server": safe})
    handle_response(resp)
    if resp.get("status") == "ok":
        d = resp.get("data", {})
        print(f"  File  : {d.get('backup_name', '-')}")
        print(f"  Ukuran: {d.get('size_mb', 0)} MB")

def cmd_backup_list(client: ApiClient, args=None):
    resp = client.get("/api/backups")
    if resp.get("status") != "ok":
        err(resp.get("message"))
        return []
    backups = resp["data"].get("backups", [])
    if not backups:
        warn("Belum ada backup.")
        return []
    print(f"\n{BOLD}📦 Daftar Backup:{RESET}")
    print(f"{'─'*62}")
    total = 0
    for i, b in enumerate(backups, 1):
        total += b.get("size_mb", 0)
        print(f"  {i}. {b['name']:<42} {b.get('size_mb',0):>5} MB  {b.get('date','-')}")
    print(f"{'─'*62}")
    print(f"  Total: {len(backups)} backup, {round(total,1)} MB\n")
    return backups

def cmd_autostop(client: ApiClient, args=None):
    if args and getattr(args, "enable", None):
        resp = client.post("/api/autostop", data={"minutes": args.enable})
        handle_response(resp)
        warn("Cron job perlu di-setup manual di server. Jalankan: mc autostop --enable " + str(args.enable))
    elif args and getattr(args, "disable", False):
        handle_response(client.post("/api/autostop", data={"minutes": None}))
    else:
        resp = client.get("/api/autostop")
        if resp.get("status") == "ok":
            m = resp["data"].get("autostop_minutes")
            if m:
                info(f"Auto-stop aktif: {m} menit idle")
            else:
                warn("Auto-stop tidak aktif.")
        print("\n  mc_manager autostop --enable 30   # stop setelah 30 menit idle")
        print("  mc_manager autostop --disable     # nonaktifkan")

def cmd_schedule(client: ApiClient, args=None):
    if args and getattr(args, "restart", None):
        resp = client.post("/api/schedule", data={"restart": args.restart})
        handle_response(resp)
    elif args and getattr(args, "clear", False):
        handle_response(client.post("/api/schedule", data={}))
    else:
        resp = client.get("/api/schedule")
        if resp.get("status") == "ok":
            s = resp["data"].get("scheduled_restart")
            if s:
                info(f"Scheduled restart: setiap hari jam {s}")
            else:
                warn("Tidak ada jadwal restart.")
        print("\n  mc_manager schedule --restart 03:00   # restart tiap hari jam 03:00")
        print("  mc_manager schedule --clear           # hapus jadwal")

# ─── INTERACTIVE MENU ─────────────────────────────────────────────────────────

def interactive_menu(client: ApiClient):
    server_url = load_client_config().get("server_url", "")

    while True:
        print_header(server_url)

        # Status singkat dari API
        try:
            resp   = client.get("/api/status")
            d      = resp.get("data", {}) if resp.get("status") == "ok" else {}
            active = d.get("running", False)
            status_str = f"{GREEN}● RUNNING{RESET}" if active else f"{RED}● STOPPED{RESET}"
            world_str  = d.get("world", "-")
            ip_str     = d.get("public_ip", "-") or "-"
        except ConnectionError:
            status_str = f"{RED}● TIDAK TERHUBUNG{RESET}"
            world_str  = "-"
            ip_str     = "-"

        print(f"  Status  : {status_str}")
        print(f"  IP      : {ip_str}")
        print(f"  World   : {world_str}\n")

        print(f"  {BOLD}Server Control:{RESET}")
        print(f"  {YELLOW}1.{RESET} Start    {YELLOW}2.{RESET} Stop    {YELLOW}3.{RESET} Restart    {YELLOW}4.{RESET} Status    {YELLOW}5.{RESET} Logs")
        print(f"\n  {BOLD}Konfigurasi & World:{RESET}")
        print(f"  {YELLOW}6.{RESET} Edit server.properties")
        print(f"  {YELLOW}7.{RESET} Manajemen world    {YELLOW}8.{RESET} Manajemen resource pack")
        print(f"\n  {BOLD}Backup & Otomasi:{RESET}")
        print(f"  {YELLOW}9.{RESET} Backup    {YELLOW}10.{RESET} Lihat backup")
        print(f"  {YELLOW}11.{RESET} Auto-stop idle    {YELLOW}12.{RESET} Jadwal restart")
        print(f"\n  {YELLOW}s.{RESET} Ganti server (setup ulang)")
        print(f"  {YELLOW}0.{RESET} Keluar")
        print(f"{'─'*44}")

        choice = input("  Pilih menu: ").strip().lower()
        print()

        try:
            if choice == "0":
                info("Sampai jumpa! 👋")
                break
            elif choice == "1": cmd_start(client)
            elif choice == "2": cmd_stop(client)
            elif choice == "3": cmd_restart(client)
            elif choice == "4": cmd_status(client)
            elif choice == "5":
                logs_args = type("", (), {"follow": True, "lines": 50})()
                cmd_logs(client, logs_args)
            elif choice == "6": cmd_config(client, None)
            elif choice == "7": cmd_world(client, None)
            elif choice == "8": cmd_pack(client, None)
            elif choice == "9": cmd_backup_create(client)
            elif choice == "10": cmd_backup_list(client)
            elif choice == "11": cmd_autostop(client, None)
            elif choice == "12": cmd_schedule(client, None)
            elif choice == "s":
                setup_wizard(force=True)
                cfg    = load_client_config()
                client = ApiClient(cfg["server_url"], cfg["api_key"])
                server_url = cfg["server_url"]
                continue
            else:
                err("Pilihan tidak valid.")
                time.sleep(1)
                continue
        except ConnectionError as e:
            err(str(e))

        input(f"\n{CYAN}Tekan Enter untuk kembali...{RESET}")

# ─── CLI PARSER ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog="mc_manager",
        description="🎮 Minecraft Bedrock Manager — Client",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Contoh:
  mc_manager setup                         # Setup koneksi ke server
  mc_manager                               # Menu interaktif
  mc_manager start / stop / restart        # Kontrol server
  mc_manager status                        # Cek status
  mc_manager logs / logs -f                # Log (polling realtime)
  mc_manager config --set gamemode=creative online-mode=false
  mc_manager config --get online-mode
  mc_manager world --list
  mc_manager world --upload ~/world.zip
  mc_manager world --switch "My World"
  mc_manager pack --list
  mc_manager pack --install ~/pack.mcpack
  mc_manager backup create
  mc_manager backup create --safe          # Stop server dulu sebelum backup
  mc_manager backup list
  mc_manager autostop --enable 30
  mc_manager schedule --restart 03:00
        """
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("setup",   help="Setup koneksi ke server (setup wizard)")
    sub.add_parser("start",   help="Start server")
    sub.add_parser("stop",    help="Stop server")
    sub.add_parser("restart", help="Restart server")
    sub.add_parser("status",  help="Cek status server")
    sub.add_parser("install", help="Install Bedrock server (dijalankan di sisi server)")

    log_p = sub.add_parser("logs")
    log_p.add_argument("-f", "--follow", action="store_true", help="Polling realtime")
    log_p.add_argument("-n", "--lines",  type=int, default=50)

    cfg_p = sub.add_parser("config")
    cfg_p.add_argument("--set", nargs="+", metavar="KEY=VALUE")
    cfg_p.add_argument("--get", metavar="KEY")

    world_p = sub.add_parser("world")
    wg = world_p.add_mutually_exclusive_group()
    wg.add_argument("--list",   action="store_true")
    wg.add_argument("--upload", metavar="FILE.zip")
    wg.add_argument("--switch", metavar="NAMA_WORLD", nargs="?", const="__interactive__")
    wg.add_argument("--delete", metavar="NAMA_WORLD", nargs="?", const="__interactive__")

    pack_p = sub.add_parser("pack")
    pg = pack_p.add_mutually_exclusive_group()
    pg.add_argument("--list",    action="store_true")
    pg.add_argument("--install", metavar="FILE.mcpack")
    pg.add_argument("--remove",  action="store_true")

    bak_p   = sub.add_parser("backup")
    bak_sub = bak_p.add_subparsers(dest="backup_cmd")
    bak_list    = bak_sub.add_parser("list")
    bak_create  = bak_sub.add_parser("create")
    bak_create.add_argument("--safe", action="store_true", help="Stop server dulu sebelum backup")

    auto_p = sub.add_parser("autostop")
    ag = auto_p.add_mutually_exclusive_group()
    ag.add_argument("--enable",  type=int, metavar="MENIT")
    ag.add_argument("--disable", action="store_true")

    sch_p = sub.add_parser("schedule")
    sg = sch_p.add_mutually_exclusive_group()
    sg.add_argument("--restart", metavar="HH:MM")
    sg.add_argument("--clear",   action="store_true")

    args = parser.parse_args()

    # Setup command tidak butuh client
    if args.command == "setup":
        setup_wizard(force=True)
        return

    # Semua command lain butuh config dan client
    try:
        cfg    = get_config()
        client = ApiClient(cfg["server_url"], cfg["api_key"])
    except SystemExit:
        return

    try:
        if args.command is None:
            interactive_menu(client)
        elif args.command == "start":
            cmd_start(client)
        elif args.command == "stop":
            cmd_stop(client)
        elif args.command == "restart":
            cmd_restart(client)
        elif args.command == "status":
            cmd_status(client)
        elif args.command == "install":
            info("Perintah install dijalankan via API di sisi server...")
            handle_response(client.post("/api/server/install"))
        elif args.command == "logs":
            cmd_logs(client, args)
        elif args.command == "config":
            cmd_config(client, args)
        elif args.command == "world":
            cmd_world(client, args)
        elif args.command == "pack":
            cmd_pack(client, args)
        elif args.command == "backup":
            bc = getattr(args, "backup_cmd", None)
            if bc == "list":
                cmd_backup_list(client)
            elif bc == "create":
                cmd_backup_create(client, args)
            else:
                cmd_backup_create(client)
        elif args.command == "autostop":
            cmd_autostop(client, args)
        elif args.command == "schedule":
            cmd_schedule(client, args)

    except ConnectionError as e:
        err(str(e))
        print(f"\n  Jalankan setup ulang: {CYAN}mc_manager setup{RESET}")
        sys.exit(1)
    except KeyboardInterrupt:
        print()
        info("Dibatalkan.")

if __name__ == "__main__":
    main()