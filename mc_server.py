#!/usr/bin/env python3
"""
Minecraft Bedrock Server Manager — All-in-One
  • CLI interaktif  : python3 mc_server.py  (atau dijadikan `mc` via symlink)
  • REST API server : python3 mc_server.py api

Gabungan mc_manager.py + mc_api.py
"""

import os
import sys
import json
import subprocess
import time
import shutil
import signal
import argparse
import zipfile
import tempfile
import secrets
import logging
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path
from functools import wraps

# ─── CONFIG ───────────────────────────────────────────────────────────────────
SERVER_DIR   = Path(os.environ.get("MC_SERVER_DIR",   "/home/ubuntu/bedrock-server"))
WORLDS_DIR   = SERVER_DIR / "worlds"
PACKS_DIR    = SERVER_DIR / "resource_packs"
BACKUP_DIR   = Path(os.environ.get("MC_BACKUP_DIR",   "/home/ubuntu/mc-backups"))
PROPERTIES   = SERVER_DIR / "server.properties"
SERVICE_NAME = "minecraft"
API_PORT     = int(os.environ.get("MC_API_PORT", 5757))
CONFIG_FILE  = Path.home() / ".mc_server_config.json"
UPLOAD_DIR   = Path("/tmp/mc_uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

# Mojang official API endpoint untuk URL download terbaru
MOJANG_DOWNLOAD_API = "https://net-secondary.web.minecraft-services.net/api/v1.0/download/links"

# ANSI Colors (dipakai CLI; di API output diabaikan)
RED    = "\033[91m"
GREEN  = "\033[92m"
YELLOW = "\033[93m"
CYAN   = "\033[96m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("mc_server")

# ─── SHARED CONFIG ────────────────────────────────────────────────────────────

def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE) as f:
                return json.load(f)
        except json.JSONDecodeError:
            log.warning("Config file rusak, direset.")
    return {}

def save_config(data: dict):
    with open(CONFIG_FILE, "w") as f:
        json.dump(data, f, indent=2)

# ─── SHARED HELPERS ───────────────────────────────────────────────────────────

def run(cmd: str, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, shell=True, capture_output=capture, text=True)

def is_active() -> bool:
    return run(f"systemctl is-active {SERVICE_NAME}").stdout.strip() == "active"

def get_pid() -> str:
    return run("pgrep -f bedrock_server").stdout.strip()

def read_properties() -> dict:
    props: dict = {}
    if not PROPERTIES.exists():
        return props
    for line in PROPERTIES.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            props[k.strip()] = v.strip()
    return props

def write_property(key: str, value: str) -> bool:
    if not PROPERTIES.exists():
        return False
    lines = PROPERTIES.read_text().splitlines()
    found = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        # Tangani baik "key=" maupun "key =" (dengan spasi)
        if stripped.startswith(f"{key}=") or stripped.startswith(f"{key} ="):
            lines[i] = f"{key}={value}"
            found = True
            break
    if not found:
        lines.append(f"{key}={value}")
    PROPERTIES.write_text("\n".join(lines) + "\n")
    return True

def server_installed() -> bool:
    """Cek apakah bedrock_server binary sudah ada."""
    return (SERVER_DIR / "bedrock_server").exists()

def server_service_exists() -> bool:
    """Cek apakah systemd service sudah terdaftar."""
    return run(f"systemctl list-unit-files {SERVICE_NAME}.service").returncode == 0

def _get_public_ip() -> str:
    """
    Ambil IP publik. Coba EC2 instance metadata dulu (cepat, tanpa internet),
    fallback ke endpoint yang return plain-text IP saja.
    """
    import re
    ip_pattern = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")

    for url in [
        "http://169.254.169.254/latest/meta-data/public-ipv4",  # EC2 metadata, paling cepat
        "https://api.ipify.org",                                 # plain text IP
        "https://ifconfig.me/ip",                                # plain text IP
    ]:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mc-server-manager/1.0"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                ip = resp.read().decode().strip()
                if ip_pattern.match(ip):   # pastikan beneran IP, bukan HTML
                    return ip
        except Exception:
            continue
    return ""

# ─── AUTO-INSTALL BEDROCK SERVER ──────────────────────────────────────────────

def fetch_bedrock_download_url() -> str:
    """
    Ambil URL download terbaru dari Mojang API resmi.
    Endpoint: https://net-secondary.web.minecraft-services.net/api/v1.0/download/links
    """
    try:
        req = urllib.request.Request(
            MOJANG_DOWNLOAD_API,
            headers={"User-Agent": "mc-server-manager/1.0"}
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        links = data.get("result", {}).get("links", [])
        for entry in links:
            if entry.get("downloadType") == "serverBedrockLinux":
                return entry["downloadUrl"]
        raise RuntimeError("URL serverBedrockLinux tidak ditemukan di response Mojang API.")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Gagal menghubungi Mojang API: {e}")

def install_bedrock_server(print_fn=print) -> bool:
    """
    Download & install Bedrock Dedicated Server secara otomatis.
    Return True kalau berhasil.
    """
    print_fn(f"{CYAN}Menghubungi Mojang API untuk URL download terbaru...{RESET}")
    try:
        url = fetch_bedrock_download_url()
    except RuntimeError as e:
        print_fn(f"{RED}❌ {e}{RESET}")
        return False

    print_fn(f"{CYAN}Download: {url}{RESET}")
    zip_path = Path("/tmp/bedrock_server_latest.zip")

    try:
        # Download dengan progress sederhana
        urllib.request.urlretrieve(url, str(zip_path))
    except Exception as e:
        print_fn(f"{RED}❌ Download gagal: {e}{RESET}")
        return False

    # Buat SERVER_DIR dan ekstrak
    SERVER_DIR.mkdir(parents=True, exist_ok=True)
    print_fn(f"{CYAN}Mengekstrak ke {SERVER_DIR}...{RESET}")
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(str(SERVER_DIR))
    except zipfile.BadZipFile:
        print_fn(f"{RED}❌ File zip rusak.{RESET}")
        return False
    finally:
        zip_path.unlink(missing_ok=True)

    # Pastikan binary executable
    binary = SERVER_DIR / "bedrock_server"
    if not binary.exists():
        print_fn(f"{RED}❌ bedrock_server binary tidak ditemukan setelah ekstrak.{RESET}")
        return False
    binary.chmod(0o755)

    # Setup systemd service kalau belum ada
    if not server_service_exists():
        _create_systemd_service(print_fn)

    print_fn(f"{GREEN}✅ Bedrock server berhasil diinstall di {SERVER_DIR}{RESET}")
    return True

def _create_systemd_service(print_fn=print):
    """Buat systemd service file untuk bedrock_server."""
    service_content = f"""[Unit]
Description=Minecraft Bedrock Dedicated Server
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory={SERVER_DIR}
ExecStart={SERVER_DIR}/bedrock_server
Restart=on-failure
RestartSec=5
StandardInput=null

[Install]
WantedBy=multi-user.target
"""
    service_path = Path(f"/etc/systemd/system/{SERVICE_NAME}.service")
    try:
        service_path.write_text(service_content)
        run("sudo systemctl daemon-reload")
        run(f"sudo systemctl enable {SERVICE_NAME}")
        print_fn(f"{GREEN}✅ Systemd service '{SERVICE_NAME}' berhasil dibuat dan di-enable.{RESET}")
    except PermissionError:
        # Kalau tidak punya akses langsung, coba via sudo
        tmp = Path("/tmp/mc_service_tmp.service")
        tmp.write_text(service_content)
        run(f"sudo cp {tmp} {service_path}")
        run("sudo systemctl daemon-reload")
        run(f"sudo systemctl enable {SERVICE_NAME}")
        tmp.unlink(missing_ok=True)
        print_fn(f"{GREEN}✅ Systemd service berhasil dibuat (via sudo).{RESET}")

def ensure_server_installed(print_fn=print) -> bool:
    """
    Verifikasi server sudah terinstall.
    Kalau belum, tawarkan auto-install.
    Return True kalau server siap digunakan.
    """
    if server_installed():
        return True

    print_fn(f"\n{YELLOW}⚠️  Bedrock server belum terinstall di: {SERVER_DIR}{RESET}")
    answer = input("  Mau install otomatis sekarang? (Y/n): ").strip().lower()
    if answer == "n":
        print_fn(f"{RED}Install dibatalkan. Jalankan manual atau set MC_SERVER_DIR dengan benar.{RESET}")
        return False

    return install_bedrock_server(print_fn)

# ─── CLI HELPERS ──────────────────────────────────────────────────────────────

def print_header():
    print(f"""
{CYAN}{BOLD}╔══════════════════════════════════════════╗
║     🎮  Minecraft Bedrock Manager       ║
╚══════════════════════════════════════════╝{RESET}""")

def print_success(msg): print(f"{GREEN}✅ {msg}{RESET}")
def print_error(msg):   print(f"{RED}❌ {msg}{RESET}")
def print_warn(msg):    print(f"{YELLOW}⚠️  {msg}{RESET}")
def print_info(msg):    print(f"{CYAN}ℹ️  {msg}{RESET}")

# ─── SERVER CONTROL (CLI) ─────────────────────────────────────────────────────

def cmd_start(args=None):
    if is_active():
        print_warn("Server sudah berjalan!")
        return
    print_info("Menjalankan server...")
    run(f"sudo systemctl start {SERVICE_NAME}")
    time.sleep(3)
    if is_active():
        print_success("Server berhasil dijalankan!")
    else:
        print_error("Gagal menjalankan server. Cek: mc logs")

def cmd_stop(args=None):
    if not is_active():
        print_warn("Server tidak sedang berjalan.")
        return
    print_info("Menghentikan server...")
    run(f"sudo systemctl stop {SERVICE_NAME}")
    time.sleep(2)
    if not is_active():
        print_success("Server berhasil dihentikan.")
    else:
        print_error("Gagal menghentikan server.")

def cmd_restart(args=None):
    print_info("Merestart server...")
    run(f"sudo systemctl restart {SERVICE_NAME}")
    time.sleep(3)
    if is_active():
        print_success("Server berhasil direstart!")
    else:
        print_error("Gagal restart server.")

def cmd_status(args=None):
    active = is_active()
    pid    = get_pid()

    print(f"\n{BOLD}📊 Status Server:{RESET}")
    if active:
        print(f"  Status  : {GREEN}RUNNING{RESET}")
    else:
        print(f"  Status  : {RED}STOPPED{RESET}")

    if active and pid:
        print(f"  PID     : {pid}")
        mem = run(f"ps -p {pid} -o rss= 2>/dev/null").stdout.strip()
        if mem:
            print(f"  Memory  : {int(mem) // 1024} MB")
        cpu = run(f"ps -p {pid} -o %cpu= 2>/dev/null").stdout.strip()
        if cpu:
            print(f"  CPU     : {cpu}%")

    port_open = bool(run("ss -ulnp | grep 19132").stdout.strip())
    port_str  = f"{GREEN}OPEN{RESET}" if port_open else f"{RED}CLOSED{RESET}"
    print(f"  Port    : {port_str} (UDP 19132)")

    uptime = run(f"systemctl show {SERVICE_NAME} --property=ActiveEnterTimestamp").stdout.strip()
    if "=" in uptime:
        print(f"  Since   : {uptime.split('=')[1].strip()}")

    props = read_properties()
    print(f"  World   : {props.get('level-name', '-')}")
    print(f"  Gamemode: {props.get('gamemode', '-')}")
    print(f"  Players : max {props.get('max-players', '-')}")
    print()

# ─── PROPERTIES EDITOR ────────────────────────────────────────────────────────

PROPERTY_DESCRIPTIONS = {
    "server-name":        "Nama server",
    "gamemode":           "Mode game (survival/creative/adventure)",
    "difficulty":         "Tingkat kesulitan (peaceful/easy/normal/hard)",
    "max-players":        "Maksimal pemain",
    "level-name":         "Nama world",
    "level-seed":         "Seed world (kosong = random)",
    "allow-cheats":       "Izinkan cheats (true/false)",
    "online-mode":        "Verifikasi Xbox Live (true/false)",
    "white-list":         "Aktifkan whitelist (true/false)",
    "view-distance":      "Jarak render chunk (4-32)",
    "tick-distance":      "Jarak simulasi tick (4-12)",
    "player-idle-timeout":"Kick idle player (menit, 0=nonaktif)",
    "server-port":        "Port server",
    "default-player-permission-level": "Level permission default (visitor/member/operator)",
}

def cmd_config(args=None):
    props = read_properties()

    if args and getattr(args, "set", None):
        for item in args.set:
            if "=" not in item:
                print_error(f"Format salah: {item} (gunakan key=value)")
                continue
            key, _, val = item.partition("=")
            if write_property(key.strip(), val.strip()):
                print_success(f"Set {key.strip()} = {val.strip()}")
        return

    if args and getattr(args, "get", None):
        val = props.get(args.get, "(tidak ditemukan)")
        print(f"{args.get} = {CYAN}{val}{RESET}")
        return

    # Interactive
    print(f"\n{BOLD}⚙️  Server Properties{RESET}")
    print(f"{'─'*50}")
    common_keys = list(PROPERTY_DESCRIPTIONS.keys())
    for i, key in enumerate(common_keys, 1):
        val = props.get(key, "-")
        print(f"  {YELLOW}{i:2}.{RESET} {key:<35} = {CYAN}{val}{RESET}")
    print(f"  {YELLOW} 0.{RESET} Lihat semua properties")
    print(f"{'─'*50}")

    choice = input("\nPilih nomor untuk edit (atau 0 untuk lihat semua, Enter untuk batal): ").strip()
    if choice == "0":
        print(f"\n{BOLD}Semua Properties:{RESET}")
        for k, v in sorted(props.items()):
            print(f"  {k:<40} = {CYAN}{v}{RESET}")
        return
    if not choice:
        return

    try:
        idx = int(choice) - 1
        if 0 <= idx < len(common_keys):
            key     = common_keys[idx]
            current = props.get(key, "")
            desc    = PROPERTY_DESCRIPTIONS.get(key, "")
            print(f"\n  {BOLD}{key}{RESET} - {desc}")
            print(f"  Nilai sekarang: {CYAN}{current}{RESET}")
            new_val = input("  Nilai baru (Enter untuk batal): ").strip()
            if new_val:
                if write_property(key, new_val):
                    print_success(f"Berhasil! {key} = {new_val}")
                    if is_active():
                        print_warn("Restart server agar perubahan berlaku: mc restart")
    except (ValueError, IndexError):
        print_error("Pilihan tidak valid.")

# ─── BACKUP ───────────────────────────────────────────────────────────────────

def _do_backup(world_name: str | None = None) -> tuple[bool, str]:
    """
    Buat backup. Kalau server aktif, stop dulu, backup, lalu start lagi.
    Return (success, message/path).
    """
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    props     = read_properties()
    wname     = world_name or props.get("level-name", "Bedrock level")
    wpath     = WORLDS_DIR / wname
    src       = wpath if wpath.exists() else WORLDS_DIR
    ts        = datetime.now().strftime("%Y%m%d_%H%M%S")
    bname     = f"{src.name.replace(' ', '_')}_{ts}.tar.gz"
    dest      = BACKUP_DIR / bname

    was_running = is_active()
    if was_running:
        run(f"sudo systemctl stop {SERVICE_NAME}")
        time.sleep(2)

    result = run(f"tar -czf '{dest}' -C '{src.parent}' '{src.name}'")

    if was_running:
        run(f"sudo systemctl start {SERVICE_NAME}")

    if result.returncode == 0:
        size = round(dest.stat().st_size / (1024 * 1024), 1)
        return True, str(dest), size
    return False, result.stderr, 0

def cmd_backup(args=None):
    print_info("Membuat backup...")
    ok, path_or_err, size = _do_backup()
    if ok:
        print_success(f"Backup selesai! ({size} MB) → {path_or_err}")
    else:
        print_error(f"Backup gagal!\n{path_or_err}")

def cmd_backup_list(args=None):
    if not BACKUP_DIR.exists():
        print_warn("Belum ada backup.")
        return []
    backups = sorted(BACKUP_DIR.glob("*.tar.gz"), key=lambda x: x.stat().st_mtime, reverse=True)
    if not backups:
        print_warn("Belum ada backup.")
        return []
    print(f"\n{BOLD}📦 Daftar Backup:{RESET}")
    print(f"{'─'*60}")
    total = 0
    for i, b in enumerate(backups, 1):
        size  = b.stat().st_size // (1024 * 1024)
        mtime = datetime.fromtimestamp(b.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        total += size
        print(f"  {i}. {b.name:<40} {size:>4} MB  {mtime}")
    print(f"{'─'*60}")
    print(f"  Total: {len(backups)} backup, {total} MB\n")
    return backups

def cmd_backup_restore(args=None):
    backups = cmd_backup_list()
    if not backups:
        return
    choice = input("Pilih nomor backup untuk restore (Enter untuk batal): ").strip()
    if not choice:
        return
    try:
        idx    = int(choice) - 1
        backup = backups[idx]
    except (ValueError, IndexError):
        print_error("Pilihan tidak valid.")
        return

    confirm = input(
        f"{RED}⚠️  Yakin restore dari {backup.name}? World sekarang akan ditimpa! (y/N): {RESET}"
    ).strip().lower()
    if confirm != "y":
        print_info("Restore dibatalkan.")
        return

    was_running = is_active()
    if was_running:
        print_info("Menghentikan server dulu...")
        cmd_stop()

    print_info(f"Merestore dari {backup.name}...")
    result = run(f"tar -xzf '{backup}' -C '{WORLDS_DIR.parent}'")

    if result.returncode == 0:
        print_success("Restore berhasil!")
        if was_running:
            print_info("Menjalankan ulang server...")
            cmd_start()
    else:
        print_error(f"Restore gagal!\n{result.stderr}")

# ─── LOGS ─────────────────────────────────────────────────────────────────────

def cmd_logs(args=None):
    lines  = getattr(args, "lines", 50) or 50
    follow = getattr(args, "follow", False)
    if follow:
        print_info("Menampilkan log realtime (Ctrl+C untuk berhenti)...")
        os.system(f"sudo journalctl -u {SERVICE_NAME} -f --no-pager")
    else:
        os.system(f"sudo journalctl -u {SERVICE_NAME} -n {lines} --no-pager")

# ─── WORLD MANAGEMENT ─────────────────────────────────────────────────────────

def cmd_world(args=None):

    def list_worlds():
        print(f"\n{BOLD}🌍 World di Server:{RESET}")
        print(f"{'─'*50}")
        props        = read_properties()
        active_world = props.get("level-name", "")
        if not WORLDS_DIR.exists():
            print_warn("Folder worlds belum ada.")
            return []
        worlds = [d for d in WORLDS_DIR.iterdir() if d.is_dir()]
        if not worlds:
            print_warn("Belum ada world.")
            return []
        for i, w in enumerate(worlds, 1):
            active_marker = f" {GREEN}← aktif{RESET}" if w.name == active_world else ""
            size = sum(f.stat().st_size for f in w.rglob("*") if f.is_file()) // (1024 * 1024)
            print(f"  {YELLOW}{i}.{RESET} {w.name:<35} {size} MB{active_marker}")
        print(f"{'─'*50}\n")
        return worlds

    def upload_world(zip_path_str):
        zip_path = Path(zip_path_str)
        if not zip_path.exists():
            print_error(f"File tidak ditemukan: {zip_path}")
            return
        if zip_path.suffix.lower() != ".zip":
            print_error("File harus berformat .zip")
            return
        print_info(f"Mengekstrak world dari {zip_path.name}...")
        WORLDS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                all_files      = zf.namelist()
                level_dat_list = [f for f in all_files if f.endswith("level.dat")]
                if not level_dat_list:
                    print_error("File zip tidak valid — level.dat tidak ditemukan.")
                    return
                ld_path = level_dat_list[0]
                if "/" in ld_path:
                    world_root = ld_path.rsplit("/", 1)[0]
                    world_name = world_root.split("/")[-1] if "/" in world_root else world_root
                else:
                    world_name = zip_path.stem
                    world_root = ""
                print(f"  World ditemukan: {CYAN}{world_name}{RESET}")
                custom = input("  Nama world di server (Enter = pakai nama asli): ").strip()
                if custom:
                    world_name = custom
                dest = WORLDS_DIR / world_name
                if dest.exists():
                    confirm = input(
                        f"  {YELLOW}World '{world_name}' sudah ada. Timpa? (y/N): {RESET}"
                    ).strip().lower()
                    if confirm != "y":
                        print_info("Upload dibatalkan.")
                        return
                    shutil.rmtree(dest)
                with tempfile.TemporaryDirectory() as tmpdir:
                    zf.extractall(tmpdir)
                    src = Path(tmpdir) / world_root if world_root else Path(tmpdir)
                    shutil.copytree(str(src), str(dest))
            print_success(f"World '{world_name}' berhasil diupload ke {dest}")
            set_active = input(f"  Set '{world_name}' sebagai world aktif? (Y/n): ").strip().lower()
            if set_active != "n":
                if write_property("level-name", world_name):
                    print_success(f"World aktif diubah ke: {world_name}")
                    if is_active():
                        print_warn("Restart server agar world baru dimuat: mc restart")
        except zipfile.BadZipFile:
            print_error("File zip rusak atau tidak valid.")
        except Exception as e:
            print_error(f"Error: {e}")

    def switch_world():
        worlds = list_worlds()
        if not worlds:
            return
        choice = input("Pilih nomor world untuk diaktifkan (Enter untuk batal): ").strip()
        if not choice:
            return
        try:
            idx   = int(choice) - 1
            world = worlds[idx]
        except (ValueError, IndexError):
            print_error("Pilihan tidak valid.")
            return
        if write_property("level-name", world.name):
            print_success(f"World aktif diubah ke: {world.name}")
            if is_active():
                print_warn("Restart server agar perubahan berlaku: mc restart")

    def delete_world():
        worlds = list_worlds()
        if not worlds:
            return
        active_world = read_properties().get("level-name", "")
        choice = input("Pilih nomor world untuk dihapus (Enter untuk batal): ").strip()
        if not choice:
            return
        try:
            idx   = int(choice) - 1
            world = worlds[idx]
        except (ValueError, IndexError):
            print_error("Pilihan tidak valid.")
            return
        if world.name == active_world:
            print_error("Tidak bisa hapus world yang sedang aktif!")
            return
        confirm = input(
            f"{RED}Yakin hapus world '{world.name}'? Tidak bisa dibatalkan! (y/N): {RESET}"
        ).strip().lower()
        if confirm == "y":
            shutil.rmtree(world)
            print_success(f"World '{world.name}' dihapus.")

    if args and getattr(args, "upload", None):
        upload_world(args.upload)
    elif args and getattr(args, "list", False):
        list_worlds()
    elif args and getattr(args, "switch", False):
        switch_world()
    elif args and getattr(args, "delete", False):
        delete_world()
    else:
        while True:
            print(f"\n{BOLD}🌍 Manajemen World:{RESET}")
            print(f"  {YELLOW}1.{RESET} Lihat daftar world")
            print(f"  {YELLOW}2.{RESET} Upload world baru (.zip)")
            print(f"  {YELLOW}3.{RESET} Ganti world aktif")
            print(f"  {YELLOW}4.{RESET} Hapus world")
            print(f"  {YELLOW}0.{RESET} Kembali")
            choice = input("\n  Pilih: ").strip()
            if choice == "0":
                break
            elif choice == "1":
                list_worlds()
            elif choice == "2":
                path = input("  Path file .zip world: ").strip()
                upload_world(path)
            elif choice == "3":
                switch_world()
            elif choice == "4":
                delete_world()

# ─── RESOURCE PACK ────────────────────────────────────────────────────────────

def cmd_pack(args=None):

    def list_packs():
        print(f"\n{BOLD}🎨 Resource Pack Terpasang:{RESET}")
        print(f"{'─'*55}")
        if not PACKS_DIR.exists():
            print_warn("Belum ada resource pack.")
            return []
        pack_dirs = [p for p in PACKS_DIR.iterdir() if p.is_dir()]
        if not pack_dirs:
            print_warn("Belum ada resource pack.")
            return []
        for i, p in enumerate(pack_dirs, 1):
            manifest = p / "manifest.json"
            name, version = p.name, "-"
            if manifest.exists():
                try:
                    m       = json.loads(manifest.read_text())
                    h       = m.get("header", {})
                    name    = h.get("name", p.name)
                    ver     = h.get("version", [0, 0, 0])
                    version = ".".join(str(v) for v in ver)
                except (json.JSONDecodeError, KeyError):
                    pass
            size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) // 1024
            print(f"  {YELLOW}{i}.{RESET} {name:<35} v{version}  ({size} KB)")
        print(f"{'─'*55}\n")
        return pack_dirs

    def install_pack(mcpack_path_str):
        mcpack_path = Path(mcpack_path_str)
        if not mcpack_path.exists():
            print_error(f"File tidak ditemukan: {mcpack_path}")
            return
        if mcpack_path.suffix.lower() not in (".mcpack", ".zip"):
            print_error("File harus berformat .mcpack atau .zip")
            return
        print_info(f"Menginstall pack dari {mcpack_path.name}...")
        try:
            with zipfile.ZipFile(mcpack_path, "r") as zf:
                all_files = zf.namelist()
                manifests = [f for f in all_files if f.endswith("manifest.json") and f.count("/") <= 1]
                if not manifests:
                    print_error("manifest.json tidak ditemukan. Bukan resource pack yang valid.")
                    return
                mf_in_zip = manifests[0]
                with zf.open(mf_in_zip) as mf:
                    mdata = json.load(mf)
                h         = mdata.get("header", {})
                pack_name = h.get("name", mcpack_path.stem)
                pack_uuid = h.get("uuid", "")
                pack_ver  = h.get("version", [0, 0, 0])
                pack_type = mdata.get("modules", [{}])[0].get("type", "resources")
                print(f"  Nama : {CYAN}{pack_name}{RESET}")
                print(f"  UUID : {pack_uuid}")
                print(f"  Versi: {'.'.join(str(v) for v in pack_ver)}")
                if pack_type not in ("resources", "data", "resource"):
                    print_warn(f"Tipe pack '{pack_type}' mungkin bukan resource pack biasa.")
                safe = "".join(c for c in pack_name if c.isalnum() or c in " _-").strip().replace(" ", "_")
                dest = PACKS_DIR / safe
                PACKS_DIR.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    confirm = input(
                        f"  {YELLOW}Pack '{pack_name}' sudah ada. Timpa? (y/N): {RESET}"
                    ).strip().lower()
                    if confirm != "y":
                        print_info("Install dibatalkan.")
                        return
                    shutil.rmtree(dest)
                with tempfile.TemporaryDirectory() as tmpdir:
                    zf.extractall(tmpdir)
                    pack_root = mf_in_zip.rsplit("/", 1)[0] if "/" in mf_in_zip else ""
                    src = Path(tmpdir) / pack_root if pack_root else Path(tmpdir)
                    shutil.copytree(str(src), str(dest))
            print_success(f"Resource pack '{pack_name}' berhasil diinstall!")
            # Update world_resource_packs.json
            props        = read_properties()
            active_world = props.get("level-name", "Bedrock level")
            wrp_json     = WORLDS_DIR / active_world / "world_resource_packs.json"
            if wrp_json.parent.exists():
                try:
                    existing = json.loads(wrp_json.read_text()) if wrp_json.exists() else []
                    if not any(p.get("pack_id") == pack_uuid for p in existing):
                        existing.append({"pack_id": pack_uuid, "version": pack_ver})
                        wrp_json.write_text(json.dumps(existing, indent=2))
                        print_success(f"Pack ditambahkan ke world '{active_world}'")
                    else:
                        print_info("Pack sudah terdaftar di world aktif.")
                except (json.JSONDecodeError, OSError) as e:
                    print_warn(f"Gagal update world_resource_packs.json: {e}")
            else:
                print_warn(f"World aktif '{active_world}' tidak ditemukan. Pack terinstall tapi belum ditambahkan ke world.")
            if is_active():
                print_warn("Restart server agar pack aktif: mc restart")
        except zipfile.BadZipFile:
            print_error("File rusak atau bukan format .mcpack/.zip yang valid.")
        except Exception as e:
            print_error(f"Error: {e}")

    def remove_pack():
        pack_dirs = list_packs()
        if not pack_dirs:
            return
        choice = input("Pilih nomor pack untuk dihapus (Enter untuk batal): ").strip()
        if not choice:
            return
        try:
            idx  = int(choice) - 1
            pack = pack_dirs[idx]
        except (ValueError, IndexError):
            print_error("Pilihan tidak valid.")
            return
        pack_uuid = None
        manifest  = pack / "manifest.json"
        if manifest.exists():
            try:
                pack_uuid = json.loads(manifest.read_text()).get("header", {}).get("uuid")
            except (json.JSONDecodeError, KeyError):
                pass
        confirm = input(f"{RED}Yakin hapus pack '{pack.name}'? (y/N): {RESET}").strip().lower()
        if confirm != "y":
            return
        shutil.rmtree(pack)
        if pack_uuid:
            props = read_properties()
            wrp   = WORLDS_DIR / props.get("level-name", "") / "world_resource_packs.json"
            if wrp.exists():
                try:
                    existing = json.loads(wrp.read_text())
                    existing = [p for p in existing if p.get("pack_id") != pack_uuid]
                    wrp.write_text(json.dumps(existing, indent=2))
                except (json.JSONDecodeError, OSError) as e:
                    print_warn(f"Gagal update world_resource_packs.json: {e}")
        print_success(f"Pack '{pack.name}' dihapus.")
        if is_active():
            print_warn("Restart server agar perubahan berlaku: mc restart")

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
            choice = input("\n  Pilih: ").strip()
            if choice == "0":
                break
            elif choice == "1":
                list_packs()
            elif choice == "2":
                path = input("  Path file .mcpack: ").strip()
                install_pack(path)
            elif choice == "3":
                remove_pack()

# ─── AUTO-STOP IDLE ───────────────────────────────────────────────────────────

def cmd_autostop(args=None):
    cfg = load_config()
    if args and getattr(args, "enable", None):
        minutes      = args.enable
        cfg["autostop_minutes"] = minutes
        save_config(cfg)
        cron_script  = "/home/ubuntu/mc_autostop.sh"
        # Pakai 'mc-connections' dari ss untuk detect player yang benar-benar connected
        script_content = f"""#!/bin/bash
IDLE_FILE="/tmp/mc_idle_since"
# Hitung koneksi UDP established ke port 19132 (lebih reliable dari raw grep)
CONNECTIONS=$(ss -unp | grep ':19132' | grep -v UNCONN | wc -l)
if [ "$CONNECTIONS" -eq "0" ]; then
    if [ ! -f "$IDLE_FILE" ]; then
        date +%s > "$IDLE_FILE"
    else
        IDLE_SINCE=$(cat "$IDLE_FILE")
        NOW=$(date +%s)
        DIFF=$(( (NOW - IDLE_SINCE) / 60 ))
        if [ "$DIFF" -ge "{minutes}" ]; then
            sudo systemctl stop {SERVICE_NAME}
            rm -f "$IDLE_FILE"
            echo "$(date): Auto-stopped after {minutes} min idle" >> /var/log/mc_autostop.log
        fi
    fi
else
    rm -f "$IDLE_FILE"
fi
"""
        with open(cron_script, "w") as f:
            f.write(script_content)
        run(f"chmod +x {cron_script}")
        run(f'(crontab -l 2>/dev/null | grep -v mc_autostop; echo "*/5 * * * * {cron_script}") | crontab -')
        print_success(f"Auto-stop aktif! Server akan berhenti setelah {minutes} menit idle.")
    elif args and getattr(args, "disable", False):
        cfg.pop("autostop_minutes", None)
        save_config(cfg)
        run("crontab -l 2>/dev/null | grep -v mc_autostop | crontab -")
        print_success("Auto-stop dinonaktifkan.")
    else:
        minutes = cfg.get("autostop_minutes")
        if minutes:
            print_info(f"Auto-stop aktif: {minutes} menit idle")
        else:
            print_warn("Auto-stop tidak aktif.")
        print("\nGunakan:")
        print("  mc autostop --enable 30   # stop setelah 30 menit idle")
        print("  mc autostop --disable     # nonaktifkan")

# ─── SCHEDULED RESTART ────────────────────────────────────────────────────────

def cmd_schedule(args=None):
    if args and getattr(args, "restart", None):
        time_str = args.restart
        try:
            hour, minute = time_str.split(":")
            int(hour)
            int(minute)
        except (ValueError, AttributeError):
            print_error("Format waktu salah. Gunakan HH:MM (contoh: 03:00)")
            return
        cron_cmd = f"{minute} {hour} * * * sudo systemctl restart {SERVICE_NAME} && echo \"$(date): Scheduled restart\" >> /var/log/mc_restart.log"
        run(f'(crontab -l 2>/dev/null | grep -v "systemctl restart {SERVICE_NAME}"; echo "{cron_cmd}") | crontab -')
        cfg = load_config()
        cfg["scheduled_restart"] = time_str
        save_config(cfg)
        print_success(f"Jadwal restart setiap hari jam {time_str} ✅")
    elif args and getattr(args, "clear", False):
        run(f"crontab -l 2>/dev/null | grep -v 'systemctl restart {SERVICE_NAME}' | crontab -")
        cfg = load_config()
        cfg.pop("scheduled_restart", None)
        save_config(cfg)
        print_success("Jadwal restart dihapus.")
    else:
        sched = load_config().get("scheduled_restart")
        if sched:
            print_info(f"Scheduled restart: setiap hari jam {sched}")
        else:
            print_warn("Tidak ada jadwal restart.")
        print("\nGunakan:")
        print("  mc schedule --restart 03:00   # restart tiap hari jam 03:00")
        print("  mc schedule --clear           # hapus jadwal")

# ─── AUTO-INSTALL CLI COMMAND ─────────────────────────────────────────────────

def cmd_install(args=None):
    if server_installed():
        print_warn(f"Bedrock server sudah terinstall di: {SERVER_DIR}")
        if getattr(args, "force", False):
            print_info("--force diset, install ulang...")
        else:
            return
    install_bedrock_server(print)

# ─── INTERACTIVE MENU ─────────────────────────────────────────────────────────

def interactive_menu():
    # Verifikasi server sebelum masuk menu
    ensure_server_installed()

    # Load/generate API key sekali di awal — tetap sama selama session (dan antar session)
    api_key = get_api_key()

    # Fetch public IP sekali sebelum loop (EC2 metadata → fallback ifconfig.me)
    public_ip = _get_public_ip()

    while True:
        print_header()
        active     = is_active()
        status_str = f"{GREEN}● RUNNING{RESET}" if active else f"{RED}● STOPPED{RESET}"
        ip_str     = f"{CYAN}{public_ip}{RESET}" if public_ip else f"{YELLOW}(gagal fetch){RESET}"
        print(f"  Status  : {status_str}")
        print(f"  IP Publik: {ip_str}")
        print(f"  API Key : {YELLOW}{api_key}{RESET}")
        print(f"  Endpoint: {CYAN}http://{public_ip or '<IP>'}:{API_PORT}/api/{RESET}  →  jalankan: mc api\n")

        print(f"  {BOLD}Server Control:{RESET}")
        print(f"  {YELLOW}1.{RESET} Start server")
        print(f"  {YELLOW}2.{RESET} Stop server")
        print(f"  {YELLOW}3.{RESET} Restart server")
        print(f"  {YELLOW}4.{RESET} Lihat status detail")
        print(f"  {YELLOW}5.{RESET} Lihat log realtime")

        print(f"\n  {BOLD}Konfigurasi:{RESET}")
        print(f"  {YELLOW}6.{RESET} Edit server.properties")

        print(f"\n  {BOLD}World & Pack:{RESET}")
        print(f"  {YELLOW}7.{RESET} Manajemen world (upload/ganti/hapus)")
        print(f"  {YELLOW}8.{RESET} Manajemen resource pack (.mcpack)")

        print(f"\n  {BOLD}Backup & Restore:{RESET}")
        print(f"  {YELLOW}9.{RESET} Backup world sekarang")
        print(f"  {YELLOW}10.{RESET} Lihat daftar backup")
        print(f"  {YELLOW}11.{RESET} Restore backup")

        print(f"\n  {BOLD}Otomasi:{RESET}")
        print(f"  {YELLOW}12.{RESET} Setup auto-stop idle")
        print(f"  {YELLOW}13.{RESET} Jadwal restart otomatis")

        print(f"\n  {YELLOW}0.{RESET} Keluar")
        print(f"{'─'*44}")

        choice = input("  Pilih menu: ").strip()
        print()

        menu_map = {
            "1": cmd_start,
            "2": cmd_stop,
            "3": cmd_restart,
            "4": cmd_status,
            "5": lambda: cmd_logs(type("", (), {"follow": True, "lines": 50})()),
            "6": lambda: cmd_config(None),
            "7": lambda: cmd_world(None),
            "8": lambda: cmd_pack(None),
            "9": cmd_backup,
            "10": cmd_backup_list,
            "11": cmd_backup_restore,
            "12": lambda: cmd_autostop(None),
            "13": lambda: cmd_schedule(None),
        }

        if choice == "0":
            print_info("Sampai jumpa! 👋")
            break
        elif choice in menu_map:
            menu_map[choice]()
            input(f"\n{CYAN}Tekan Enter untuk kembali ke menu...{RESET}")
        else:
            print_error("Pilihan tidak valid.")
            time.sleep(1)

# ─── REST API ─────────────────────────────────────────────────────────────────

def get_api_key() -> str:
    """Load API key dari config, generate sekali kalau belum ada. Persistent antar session."""
    cfg = load_config()
    if "api_key" not in cfg:
        key = secrets.token_hex(32)
        cfg["api_key"] = key
        save_config(cfg)
        log.info(f"API Key generated: {key}")
    return cfg["api_key"]


def start_api():
    try:
        from flask import Flask, request, jsonify, send_file
    except ImportError:
        print_error("Flask belum terinstall. Jalankan: pip install flask")
        sys.exit(1)

    api = Flask(__name__)

    # ── Auth ──

    def require_auth(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            key = request.headers.get("X-API-Key") or request.args.get("api_key")
            if not key or not secrets.compare_digest(key, get_api_key()):
                return jsonify({"error": "Unauthorized"}), 401
            return f(*args, **kwargs)
        return decorated

    def ok(data=None, msg="OK"):
        return jsonify({"status": "ok", "message": msg, "data": data or {}})

    def err(msg, code=400):
        return jsonify({"status": "error", "message": msg}), code

    # ── Routes ──

    @api.route("/api/ping")
    def ping():
        return ok(msg="pong")

    @api.route("/api/status")
    @require_auth
    def status():
        active = is_active()
        pid    = get_pid()
        data   = {"running": active, "pid": pid}
        if active and pid:
            mem = run(f"ps -p {pid} -o rss= 2>/dev/null").stdout.strip()
            cpu = run(f"ps -p {pid} -o %cpu= 2>/dev/null").stdout.strip()
            data["memory_mb"] = int(mem) // 1024 if mem else 0
            data["cpu_pct"]   = float(cpu) if cpu else 0.0
        data["port_open"] = bool(run("ss -ulnp | grep 19132").stdout.strip())
        uptime = run(f"systemctl show {SERVICE_NAME} --property=ActiveEnterTimestamp").stdout.strip()
        if "=" in uptime:
            data["since"] = uptime.split("=")[1].strip()
        props = read_properties()
        data["world"]       = props.get("level-name", "-")
        data["gamemode"]    = props.get("gamemode", "-")
        data["max_players"] = props.get("max-players", "-")
        data["installed"]   = server_installed()
        return ok(data)

    @api.route("/api/server/start", methods=["POST"])
    @require_auth
    def server_start():
        if is_active():
            return err("Server sudah berjalan")
        run(f"sudo systemctl start {SERVICE_NAME}")
        time.sleep(3)
        return ok(msg="Server berhasil dijalankan") if is_active() else err("Gagal menjalankan server")

    @api.route("/api/server/stop", methods=["POST"])
    @require_auth
    def server_stop():
        if not is_active():
            return err("Server tidak sedang berjalan")
        run(f"sudo systemctl stop {SERVICE_NAME}")
        time.sleep(2)
        return ok(msg="Server berhasil dihentikan") if not is_active() else err("Gagal menghentikan server")

    @api.route("/api/server/restart", methods=["POST"])
    @require_auth
    def server_restart():
        run(f"sudo systemctl restart {SERVICE_NAME}")
        time.sleep(3)
        return ok(msg="Server berhasil direstart") if is_active() else err("Gagal restart server")

    @api.route("/api/server/logs")
    @require_auth
    def server_logs():
        n      = request.args.get("lines", 100)
        result = run(f"sudo journalctl -u {SERVICE_NAME} -n {n} --no-pager --output=short")
        return ok({"logs": result.stdout})

    @api.route("/api/server/install", methods=["POST"])
    @require_auth
    def server_install():
        if server_installed():
            return ok(msg="Server sudah terinstall")
        messages = []
        success  = install_bedrock_server(print_fn=lambda m: messages.append(m))
        if success:
            return ok({"log": messages}, msg="Bedrock server berhasil diinstall")
        return err("Instalasi gagal. Cek log server.")

    @api.route("/api/properties")
    @require_auth
    def get_props():
        return ok(read_properties())

    @api.route("/api/properties", methods=["POST"])
    @require_auth
    def set_props():
        data = request.get_json()
        if not data:
            return err("Tidak ada data")
        changed = [k for k, v in data.items() if write_property(k, str(v))]
        return ok({"changed": changed}, msg=f"{len(changed)} property diubah")

    @api.route("/api/worlds")
    @require_auth
    def list_worlds():
        if not WORLDS_DIR.exists():
            return ok({"worlds": []})
        active = read_properties().get("level-name", "")
        worlds = []
        for d in WORLDS_DIR.iterdir():
            if d.is_dir():
                size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
                worlds.append({"name": d.name, "size_mb": round(size / (1024 * 1024), 1), "active": d.name == active})
        return ok({"worlds": worlds})

    @api.route("/api/worlds/switch", methods=["POST"])
    @require_auth
    def switch_world():
        data = request.get_json()
        name = (data or {}).get("name", "").strip()
        if not name:
            return err("Nama world diperlukan")
        if not (WORLDS_DIR / name).exists():
            return err(f"World '{name}' tidak ditemukan")
        write_property("level-name", name)
        return ok(msg=f"World aktif: {name}. Restart server agar berlaku.")

    @api.route("/api/worlds/upload", methods=["POST"])
    @require_auth
    def upload_world():
        if "file" not in request.files:
            return err("File tidak ditemukan dalam request")
        f    = request.files["file"]
        name = request.form.get("world_name", "").strip()
        if not f.filename.endswith(".zip"):
            return err("File harus .zip")
        tmp = UPLOAD_DIR / f.filename
        f.save(str(tmp))
        try:
            with zipfile.ZipFile(tmp, "r") as zf:
                all_files  = zf.namelist()
                level_dats = [x for x in all_files if x.endswith("level.dat")]
                if not level_dats:
                    return err("level.dat tidak ditemukan di dalam zip")
                ld_path        = level_dats[0]
                world_root     = ld_path.rsplit("/", 1)[0] if "/" in ld_path else ""
                detected_name  = (world_root.split("/")[-1] if world_root else Path(f.filename).stem)
                world_name     = name or detected_name
                dest           = WORLDS_DIR / world_name
                WORLDS_DIR.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    shutil.rmtree(dest)
                with tempfile.TemporaryDirectory() as tmpdir:
                    zf.extractall(tmpdir)
                    src = Path(tmpdir) / world_root if world_root else Path(tmpdir)
                    shutil.copytree(str(src), str(dest))
            tmp.unlink(missing_ok=True)
            return ok({"world_name": world_name}, msg=f"World '{world_name}' berhasil diupload")
        except zipfile.BadZipFile:
            return err("File zip rusak")
        except Exception as e:
            log.exception("upload_world error")
            return err(str(e))

    @api.route("/api/worlds/delete", methods=["POST"])
    @require_auth
    def delete_world():
        data   = request.get_json()
        name   = (data or {}).get("name", "").strip()
        active = read_properties().get("level-name", "")
        if name == active:
            return err("Tidak bisa hapus world yang sedang aktif")
        dest = WORLDS_DIR / name
        if not dest.exists():
            return err(f"World '{name}' tidak ditemukan")
        shutil.rmtree(dest)
        return ok(msg=f"World '{name}' dihapus")

    @api.route("/api/packs")
    @require_auth
    def list_packs():
        if not PACKS_DIR.exists():
            return ok({"packs": []})
        packs = []
        for d in PACKS_DIR.iterdir():
            if not d.is_dir():
                continue
            info = {"folder": d.name, "name": d.name, "version": "-", "uuid": ""}
            mf   = d / "manifest.json"
            if mf.exists():
                try:
                    m            = json.loads(mf.read_text())
                    h            = m.get("header", {})
                    info["name"] = h.get("name", d.name)
                    info["uuid"] = h.get("uuid", "")
                    ver          = h.get("version", [0, 0, 0])
                    info["version"] = ".".join(str(v) for v in ver)
                except (json.JSONDecodeError, KeyError):
                    pass
            size         = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            info["size_kb"] = round(size / 1024, 1)
            packs.append(info)
        return ok({"packs": packs})

    @api.route("/api/packs/install", methods=["POST"])
    @require_auth
    def install_pack():
        if "file" not in request.files:
            return err("File tidak ditemukan")
        f = request.files["file"]
        if not f.filename.lower().endswith((".mcpack", ".zip")):
            return err("File harus .mcpack atau .zip")
        tmp = UPLOAD_DIR / f.filename
        f.save(str(tmp))
        try:
            with zipfile.ZipFile(tmp, "r") as zf:
                all_files = zf.namelist()
                manifests = [x for x in all_files if x.endswith("manifest.json") and x.count("/") <= 1]
                if not manifests:
                    return err("manifest.json tidak ditemukan")
                with zf.open(manifests[0]) as mf:
                    mdata = json.load(mf)
                h         = mdata.get("header", {})
                pack_name = h.get("name", Path(f.filename).stem)
                pack_uuid = h.get("uuid", "")
                pack_ver  = h.get("version", [0, 0, 0])
                safe      = "".join(c for c in pack_name if c.isalnum() or c in " _-").strip().replace(" ", "_")
                dest      = PACKS_DIR / safe
                PACKS_DIR.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    shutil.rmtree(dest)
                mf_in_zip = manifests[0]
                root      = mf_in_zip.rsplit("/", 1)[0] if "/" in mf_in_zip else ""
                with tempfile.TemporaryDirectory() as tmpdir:
                    zf.extractall(tmpdir)
                    src = Path(tmpdir) / root if root else Path(tmpdir)
                    shutil.copytree(str(src), str(dest))
            # Register ke world aktif
            props        = read_properties()
            active_world = props.get("level-name", "Bedrock level")
            wrp_json     = WORLDS_DIR / active_world / "world_resource_packs.json"
            if wrp_json.parent.exists():
                try:
                    existing = json.loads(wrp_json.read_text()) if wrp_json.exists() else []
                    if not any(p.get("pack_id") == pack_uuid for p in existing):
                        existing.append({"pack_id": pack_uuid, "version": pack_ver})
                        wrp_json.write_text(json.dumps(existing, indent=2))
                except (json.JSONDecodeError, OSError):
                    pass
            tmp.unlink(missing_ok=True)
            return ok({"pack_name": pack_name, "uuid": pack_uuid}, msg=f"Pack '{pack_name}' berhasil diinstall")
        except zipfile.BadZipFile:
            return err("File rusak")
        except Exception as e:
            log.exception("install_pack error")
            return err(str(e))

    @api.route("/api/packs/remove", methods=["POST"])
    @require_auth
    def remove_pack():
        data   = request.get_json()
        folder = (data or {}).get("folder", "").strip()
        dest   = PACKS_DIR / folder
        if not dest.exists():
            return err(f"Pack '{folder}' tidak ditemukan")
        pack_uuid = None
        mf = dest / "manifest.json"
        if mf.exists():
            try:
                pack_uuid = json.loads(mf.read_text()).get("header", {}).get("uuid")
            except (json.JSONDecodeError, KeyError):
                pass
        shutil.rmtree(dest)
        if pack_uuid:
            props = read_properties()
            wrp   = WORLDS_DIR / props.get("level-name", "") / "world_resource_packs.json"
            if wrp.exists():
                try:
                    existing = json.loads(wrp.read_text())
                    existing = [p for p in existing if p.get("pack_id") != pack_uuid]
                    wrp.write_text(json.dumps(existing, indent=2))
                except (json.JSONDecodeError, OSError):
                    pass
        return ok(msg=f"Pack '{folder}' dihapus")

    @api.route("/api/backups")
    @require_auth
    def list_backups():
        if not BACKUP_DIR.exists():
            return ok({"backups": []})
        backups = []
        for b in sorted(BACKUP_DIR.glob("*.tar.gz"), key=lambda x: x.stat().st_mtime, reverse=True):
            backups.append({
                "name":    b.name,
                "size_mb": round(b.stat().st_size / (1024 * 1024), 1),
                "date":    datetime.fromtimestamp(b.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
        return ok({"backups": backups})

    @api.route("/api/backups/create", methods=["POST"])
    @require_auth
    def create_backup():
        success, path_or_err, size = _do_backup()
        if success:
            return ok({"backup_name": Path(path_or_err).name, "size_mb": size}, msg="Backup selesai")
        return err("Backup gagal: " + path_or_err)

    # ── Start Flask ──
    key = get_api_key()
    print(f"""
╔══════════════════════════════════════════════════╗
║       Minecraft Bedrock Manager - API Server     ║
╚══════════════════════════════════════════════════╝

  API Key  : {key}
  Port     : {API_PORT}
  Endpoint : http://<IP_SERVER>:{API_PORT}/api/

  Salin API Key ini ke aplikasi client!
""")
    api.run(host="0.0.0.0", port=API_PORT, debug=False)

# ─── CLI PARSER ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog="mc",
        description="🎮 Minecraft Bedrock Server Manager",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Contoh:
  mc                          # Menu interaktif
  mc api                      # Jalankan REST API server
  mc install                  # Auto-install bedrock server
  mc start / stop / restart   # Kontrol server
  mc status                   # Cek status
  mc logs / logs -f           # Log (realtime)
  mc config                   # Edit properties (interaktif)
  mc config --set gamemode=creative
  mc config --get gamemode
  mc world / world --upload ~/world.zip
  mc pack / pack --install ~/pack.mcpack
  mc backup / backup list / backup restore
  mc autostop --enable 30
  mc schedule --restart 03:00
        """
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("api",     help="Jalankan REST API server")
    inst = sub.add_parser("install", help="Auto-install bedrock server dari Mojang")
    inst.add_argument("--force", action="store_true", help="Install ulang meski sudah ada")

    sub.add_parser("start")
    sub.add_parser("stop")
    sub.add_parser("restart")
    sub.add_parser("status")

    log_p = sub.add_parser("logs")
    log_p.add_argument("-f", "--follow", action="store_true")
    log_p.add_argument("-n", "--lines",  type=int, default=50)

    cfg_p = sub.add_parser("config")
    cfg_p.add_argument("--set", nargs="+", metavar="KEY=VALUE")
    cfg_p.add_argument("--get", metavar="KEY")

    world_p = sub.add_parser("world")
    wg = world_p.add_mutually_exclusive_group()
    wg.add_argument("--upload", metavar="FILE.zip")
    wg.add_argument("--list",   action="store_true")
    wg.add_argument("--switch", action="store_true")
    wg.add_argument("--delete", action="store_true")

    pack_p = sub.add_parser("pack")
    pg = pack_p.add_mutually_exclusive_group()
    pg.add_argument("--install", metavar="FILE.mcpack")
    pg.add_argument("--list",    action="store_true")
    pg.add_argument("--remove",  action="store_true")

    bak_p = sub.add_parser("backup")
    bak_sub = bak_p.add_subparsers(dest="backup_cmd")
    bak_sub.add_parser("list")
    bak_sub.add_parser("restore")

    auto_p = sub.add_parser("autostop")
    ag = auto_p.add_mutually_exclusive_group()
    ag.add_argument("--enable",  type=int, metavar="MENIT")
    ag.add_argument("--disable", action="store_true")

    sch_p = sub.add_parser("schedule")
    sg = sch_p.add_mutually_exclusive_group()
    sg.add_argument("--restart", metavar="HH:MM")
    sg.add_argument("--clear",   action="store_true")

    args = parser.parse_args()

    dispatch = {
        None:       interactive_menu,
        "api":      start_api,
        "install":  lambda: cmd_install(args),
        "start":    cmd_start,
        "stop":     cmd_stop,
        "restart":  cmd_restart,
        "status":   cmd_status,
        "logs":     lambda: cmd_logs(args),
        "config":   lambda: cmd_config(args),
        "world":    lambda: cmd_world(args),
        "pack":     lambda: cmd_pack(args),
        "autostop": lambda: cmd_autostop(args),
        "schedule": lambda: cmd_schedule(args),
        "backup":   lambda: (
            cmd_backup()          if not getattr(args, "backup_cmd", None)
            else cmd_backup_list()    if args.backup_cmd == "list"
            else cmd_backup_restore() if args.backup_cmd == "restore"
            else None
        ),
    }

    fn = dispatch.get(args.command)
    if fn:
        fn()
    else:
        parser.print_help()

if __name__ == "__main__":
    main()
