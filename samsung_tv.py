"""Samsung Tizen Smart TV Controller for FRIDAY: ON, OFF, YouTube, Disney+, Amazon Prime."""

from pathlib import Path
import re
import socket
import subprocess
import time
import urllib3
import requests

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    from samsungtvws import SamsungTVWS
except Exception:
    SamsungTVWS = None

try:
    from wakeonlan import send_magic_packet
except Exception:
    send_magic_packet = None

BASE_DIR = Path(__file__).resolve().parent
TOKEN_FILE = BASE_DIR / "tv_token.txt"

# Official Samsung Tizen App IDs (Crystal UHD / Tizen 2019-2025)
TIZEN_APPS = {
    "youtube": {
        "label": "YouTube",
        "ids": ["111299001912"],
        "dial": "YouTube",
    },
    "disney": {
        "label": "Disney+",
        "ids": ["3201901017640", "MCmYXNxgcu.DisneyPlus"],
        "dial": "",
    },
    "disney_plus": {
        "label": "Disney+",
        "ids": ["3201901017640", "MCmYXNxgcu.DisneyPlus"],
        "dial": "",
    },
    "prime": {
        "label": "Amazon Prime Video",
        "ids": ["3201910019365", "org.tizen.ignition"],
        "dial": "AmazonInstantVideo",
    },
    "amazon_prime": {
        "label": "Amazon Prime Video",
        "ids": ["3201910019365", "org.tizen.ignition"],
        "dial": "AmazonInstantVideo",
    },
}


def _send_wol_burst(mac: str, ip: str = ""):
    """Send redundant Wake-on-LAN magic packets across UDP ports 9 & 7 and subnet broadcast."""
    clean_mac = mac.replace(":", "").replace("-", "").upper()
    if len(clean_mac) != 12:
        return
    pkt = bytes.fromhex("FF" * 6 + clean_mac * 16)
    targets = ["255.255.255.255"]
    if ip and "." in ip:
        targets.append(".".join(ip.split(".")[:3]) + ".255")
        targets.append(ip)

    for _ in range(3):
        if send_magic_packet is not None:
            try:
                send_magic_packet(mac)
            except Exception:
                pass
        for t_ip in targets:
            for port in (9, 7):
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        s.sendto(pkt, (t_ip, port))
                except Exception:
                    pass
        time.sleep(0.12)


def discover_samsung_tv(target_mac: str = "") -> dict:
    """Find Samsung Tizen TV on local Wi-Fi ARP table (matches MAC first if known)."""
    candidates = []
    norm_target = (target_mac or "").replace("-", ":").upper()
    try:
        arp_out = subprocess.check_output(
            ["arp", "-a"],
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in arp_out.splitlines():
            m = re.search(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F\-]{17})\s+dynamic", line)
            if m:
                ip, mac = m.group(1), m.group(2).replace("-", ":").upper()
                if norm_target and mac == norm_target:
                    return {"ok": True, "ip": ip, "mac": mac, "name": '65" Crystal UHD', "online": is_tv_awake(ip)}
                candidates.append((ip, mac))
    except Exception:
        pass

    for ip, mac in candidates:
        try:
            r = requests.get(f"http://{ip}:8001/api/v2/", timeout=1.1)
            if r.status_code == 200:
                dev = r.json().get("device", {})
                name = dev.get("name", "Samsung Smart TV").replace("&quot;", '"')
                return {"ok": True, "ip": ip, "mac": mac, "name": name, "online": True}
        except Exception:
            continue
    return {"ok": False, "error": "Samsung TV is currently asleep or offline on Wi-Fi."}


def is_tv_awake(ip: str) -> bool:
    if not ip:
        return False
    try:
        r = requests.get(f"http://{ip}:8001/api/v2/", timeout=1.2)
        return r.status_code == 200
    except Exception:
        return False


def _connect_ws(ip: str):
    if SamsungTVWS is None:
        return None
    return SamsungTVWS(host=ip, port=8002, token_file=str(TOKEN_FILE), timeout=7, name="FRIDAY")


def _launch_tizen_app(ip: str, app_key: str) -> dict:
    meta = TIZEN_APPS.get(app_key)
    if not meta:
        return {"ok": False, "error": f"Unsupported TV app: {app_key}"}
    label = meta["label"]

    # 1. Try Samsung REST v2 Applications API (:8001 HTTP & :8002 HTTPS — often works without remote popup!)
    for aid in meta["ids"]:
        for base_url in (f"http://{ip}:8001", f"https://{ip}:8002"):
            try:
                r = requests.post(f"{base_url}/api/v2/applications/{aid}", verify=False, timeout=3.5)
                if r.status_code in (200, 201, 204):
                    return {"ok": True, "message": f"Opened {label} on your Samsung TV."}
            except Exception:
                pass

    # 2. Try DIAL endpoint if supported (YouTube / Prime)
    if meta.get("dial"):
        try:
            r = requests.post(f"http://{ip}:8080/ws/apps/{meta['dial']}", timeout=3)
            if r.status_code in (200, 201, 204):
                return {"ok": True, "message": f"Opened {label} on your Samsung TV."}
        except Exception:
            pass

    # 3. Fallback: SamsungTVWS TLS WebSocket ed.apps.launch
    if SamsungTVWS is not None:
        last_err = ""
        for aid in meta["ids"]:
            try:
                tv = _connect_ws(ip)
                tv.run_app(aid)
                return {"ok": True, "message": f"Opened {label} on your Samsung TV."}
            except Exception as e:
                last_err = str(e)
        return {
            "ok": False,
            "error": f"Could not launch {label} ({last_err}). Check your TV screen and press 'Allow' on the remote if prompted!",
        }
    return {"ok": False, "error": f"Could not reach Samsung TV to launch {label}."}


def control_tv(ip: str, mac: str, action: str) -> dict:
    """Supported actions: on, off, youtube, disney, prime."""
    act = (action or "").strip().lower()
    # Normalize aliases
    alias_map = {
        "power_on": "on", "wake": "on", "turn_on": "on", "switch_on": "on", "no": "on",
        "power_off": "off", "sleep": "off", "turn_off": "off", "switch_off": "off", "power": "off",
        "go_to_youtube": "youtube", "open_youtube": "youtube", "yt": "youtube",
        "disney_plus": "disney", "disney+": "disney", "disneyplus": "disney", "go_to_disney": "disney",
        "amazon_prime": "prime", "amazon": "prime", "prime_video": "prime", "go_to_prime": "prime",
    }
    act = alias_map.get(act, act)

    tv_ip = (ip or "").strip()
    tv_mac = (mac or "").strip().replace("-", ":").upper()

    # Refresh IP via MAC if needed
    if tv_mac and (not tv_ip or not is_tv_awake(tv_ip)):
        disc = discover_samsung_tv(tv_mac)
        if disc.get("ok") and disc.get("ip"):
            tv_ip = disc["ip"]

    # 1. TV ON (Wake-on-LAN)
    if act == "on":
        if tv_ip and is_tv_awake(tv_ip):
            return {"ok": True, "message": "Your 65\" Samsung TV is already ON, Boss."}
        if not tv_mac:
            return {"ok": False, "error": "TV MAC address not configured."}
        _send_wol_burst(tv_mac, tv_ip)
        return {"ok": True, "message": "Sent Power ON signal to your 65\" Samsung TV."}

    # 2. TV OFF
    if act == "off":
        if not tv_ip or not is_tv_awake(tv_ip):
            return {"ok": True, "message": "Your Samsung TV is already OFF, Boss."}
        try:
            tv = _connect_ws(tv_ip)
            tv.send_key("KEY_POWER")
            return {"ok": True, "message": "Switched OFF your Samsung TV."}
        except Exception as e:
            return {
                "ok": False,
                "error": f"TV Power OFF needs one-time pairing ({e}). Look at your TV screen and click 'Allow' with the TV remote!",
            }

    # 3. GO TO YOUTUBE / DISNEY+ / AMAZON PRIME (auto-wakes TV first if asleep!)
    if act in ("youtube", "disney", "prime"):
        if not is_tv_awake(tv_ip):
            if tv_mac:
                _send_wol_burst(tv_mac, tv_ip)
                # Wait up to 8s for Samsung Tizen OS network stack to wake
                for _ in range(8):
                    time.sleep(1.0)
                    if tv_ip and is_tv_awake(tv_ip):
                        break
            if not tv_ip or not is_tv_awake(tv_ip):
                return {
                    "ok": False,
                    "error": f"Sent Power ON signal to wake the TV first — wait a few seconds for it to boot, then tap {act.upper()} again!",
                }
        return _launch_tizen_app(tv_ip, act)

    return {"ok": False, "error": f"Unsupported TV command: {act}. Use on, off, youtube, disney, or prime."}
