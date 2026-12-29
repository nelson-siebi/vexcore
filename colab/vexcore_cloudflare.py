"""Lien Cloudflare temporaire protégé pour un VexCore déjà démarré.
À utiliser uniquement sur un runtime dont les conditions autorisent les tunnels.
Aucune relance du modèle, aucune exposition sans authentification Cloudflare.
"""
import hashlib as _cf_hash
import os as _cf_os
import re as _cf_re
import subprocess as _cf_sub
import time as _cf_time
import urllib.request as _cf_url
from pathlib import Path as _CFPath
from urllib.parse import urlparse as _cf_parse
import requests as _cf_requests

def stop_vexcore_tunnel():
    global VEXCORE_CF_PROC
    proc = globals().get("VEXCORE_CF_PROC")
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except _cf_sub.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=8)
    VEXCORE_CF_PROC = None

def start_vexcore_tunnel(email=None):
    global VEXCORE_CF_PROC, VEXCORE_CF_URL
    port = globals().get("VEXCORE_WEB_PORT")
    if not isinstance(port,int):
        raise RuntimeError("Lance d'abord la prévisualisation Web de VexCore.")
    if globals().get("VEXCORE_WEB_PROC") is None or VEXCORE_WEB_PROC.poll() is not None:
        raise RuntimeError("Le serveur Web VexCore n'est pas démarré.")
    if "ensure_server" in globals():
        ensure_server(auto_recover=False)
    session = _cf_requests.Session()
    session.trust_env = False
    local = f"http://127.0.0.1:{port}"
    page = session.get(local+"/",timeout=8)
    page.raise_for_status()
    m = _cf_re.search(r'<meta\s+name="vexcore-token"\s+content="([^"]+)"',page.text)
    if not m:
        raise RuntimeError("Impossible de vérifier la session Web VexCore.")
    header={"x-vexcore-token":m.group(1)}
    config=session.get(local+"/api/config",headers=header,timeout=8)
    config.raise_for_status()
    cfg=config.json()
    if cfg.get("active_profile")!="qwen3_coder_30b" or cfg.get("approval_mode")!="ask_all":
        raise RuntimeError("Le profil Qwen local et la validation manuelle doivent être actifs.")
    health=session.get(local+"/api/profiles/health?force=1",headers=header,timeout=20)
    health.raise_for_status()
    if "qwen3_coder_30b" not in health.json().get("operational",[]):
        raise RuntimeError("Le vrai modèle Qwen n'est pas reconnu opérationnel.")
    print("1/4 — VexCore Web et Qwen 30B vérifiés ; modèle inchangé.",flush=True)
    if email is None:
        email=input("Ton adresse e-mail autorisée (Cloudflare enverra un code de connexion) : ").strip()
    if not _cf_re.fullmatch(r"[A-Za-z0-9._+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",email or ""):
        raise ValueError("Adresse e-mail individuelle requise (pas de domaine générique ni wildcard).")
    root=_CFPath(ROOT)
    version="2026.12.0"
    binary=root/f"cloudflared-{version}"
    digest="55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef"
    if not binary.is_file() or _cf_hash.sha256(binary.read_bytes()).hexdigest()!=digest:
        print("2/4 — Téléchargement du petit binaire Cloudflare, pas du modèle…",flush=True)
        url=f"https://github.com/cloudflare/cloudflared/releases/download/{version}/cloudflared-linux-amd64"
        temp=binary.with_suffix(".download")
        try:
            with _cf_url.urlopen(url,timeout=60) as resp, temp.open("wb") as out:
                while True:
                    chunk=resp.read(1024*1024)
                    if not chunk:
                        break
                    out.write(chunk)
            if _cf_hash.sha256(temp.read_bytes()).hexdigest()!=digest:
                raise RuntimeError("Empreinte Cloudflare différente : téléchargement rejeté.")
            temp.replace(binary)
        finally:
            temp.unlink(missing_ok=True)
    else:
        print("2/4 — Binaire Cloudflare déjà disponible et vérifié.",flush=True)
    binary.chmod(0o700)
    help_text=_cf_sub.run([str(binary),"tunnel","--help"],capture_output=True,text=True,timeout=15)
    if "--allowed-mail" not in help_text.stdout+help_text.stderr:
        raise RuntimeError("Ce binaire ne prend pas en charge l'authentification e-mail. Aucun tunnel non protégé ne sera créé.")
    stop_vexcore_tunnel()
    log=root/"cloudflared_vexcore.log"
    VEXCORE_CF_URL=None
    print("3/4 — Création d'un lien temporaire protégé par e-mail…",flush=True)
    with log.open("w") as f:
        VEXCORE_CF_PROC=_cf_sub.Popen([str(binary),"tunnel","--url",local,"--allowed-mail",email],
                    stdout=f,stderr=_cf_sub.STDOUT)
    passed=False
    try:
        candidate=None
        for _ in range(60):
            if VEXCORE_CF_PROC.poll() is not None:
                raise RuntimeError("Cloudflare s'est arrêté avant de créer le lien. Vérifie que le runtime autorise les tunnels.")
            text=log.read_text(errors="replace")
            match=_cf_re.search(r"https://[a-z0-9-]+\.trycloudflare\.com",text)
            if match:
                candidate=match.group(0)
                break
            _cf_time.sleep(1)
        if not candidate:
            raise RuntimeError("Aucun lien Cloudflare reçu après 60 secondes. Aucun autre proxy ne sera utilisé.")
        # Refuser un tunnel qui renvoie l'interface publiquement. Une redirection
        # vers la connexion Cloudflare Access est attendue avant d'afficher le lien.
        for _ in range(15):
            if VEXCORE_CF_PROC.poll() is not None:
                raise RuntimeError("Le tunnel s'est arrêté.")
            try:
                check=session.get(candidate+"/",allow_redirects=False,timeout=10)
                if "vexcore-token" in check.text.lower():
                    raise RuntimeError("Interface accessible sans connexion : tunnel fermé immédiatement.")
                loc=check.headers.get("Location","")
                parsed=_cf_parse(loc)
                host=parsed.hostname or ""
                login=((host=="cloudflareaccess.com" or host.endswith(".cloudflareaccess.com")) and "/cdn-cgi/access/" in parsed.path) or (loc.startswith("/cdn-cgi/access/") and "login" in loc)
                if check.status_code in (301,302,303,307,308) and login:
                    # Vérifier aussi qu'une requête directe d'API ne contourne pas Access.
                    api=session.get(candidate+"/api/config",allow_redirects=False,timeout=10)
                    if api.ok and api.status_code==200:
                        raise RuntimeError("API publique détectée : tunnel fermé.")
                    VEXCORE_CF_URL=candidate
                    passed=True
                    break
            except _cf_requests.RequestException:
                pass
            _cf_time.sleep(2)
        if not passed:
            raise RuntimeError("Impossible de confirmer la protection e-mail de Cloudflare. Le tunnel a été fermé par sécurité.")
    finally:
        if not passed:
            stop_vexcore_tunnel()
    print("4/4 — Protection Cloudflare vérifiée avant partage du lien.",flush=True)
    print("Ouvrir VexCore Web :",VEXCORE_CF_URL,flush=True)
    try:
        from IPython.display import display, HTML
        display(HTML(f'<a href="{VEXCORE_CF_URL}" target="_blank" rel="noopener">Ouvrir VexCore Web — accès privé</a>'))
    except ImportError:
        pass
    print("Connecte-toi avec ton e-mail autorisé et le code reçu. Pour fermer uniquement le tunnel : stop_vexcore_tunnel().")
