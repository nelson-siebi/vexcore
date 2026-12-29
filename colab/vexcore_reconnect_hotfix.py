"""Install the paired Web UI/server reconnect update without touching llama.cpp or ngrok."""
import hashlib as _reconnect_hash
import os as _reconnect_os
import secrets as _reconnect_secrets
import subprocess as _reconnect_sub
import sys as _reconnect_sys
import time as _reconnect_time
import urllib.request as _reconnect_url
from pathlib import Path as _ReconnectPath
from urllib.parse import urlparse as _reconnect_parse
import requests as _reconnect_requests

def vexcore_reconnect_hotfix():
    global VEXCORE_WEB_PROC
    root = _ReconnectPath(REPO_PATH).resolve()
    port = globals().get("VEXCORE_WEB_PORT")
    if not isinstance(port, int) or not (root / "main.py").is_file():
        raise RuntimeError("Démarre d'abord VexCore Web (cellule 8).")
    if not _reconnect_os.environ.get("VEXCORE_LLM_KEY"):
        raise RuntimeError("Configuration du modèle local absente. Aucun fichier modifié.")
    old = globals().get("VEXCORE_WEB_PROC")
    if old is None:
        raise RuntimeError("Le processus Web d'origine est inconnu. Aucun fichier modifié.")
    revision = "7b7407c742ebd74d2e415c5f2d61954da20f7b5b"
    manifest = {
        "ui/web/server.py": (
            {"3da932afab34a371f116db710209599b6860ab79"},
            "52f2f0ce641bfc165f554fb950cec947dc67573b",
        ),
        "ui/web/index.html": (
            {"1518725c63e002a1961391707da6a0eeb663e92d", "cc09fd554f29ac4fa7c50b6e3d33386d5d182583"},
            "f46918af4368a7b7e0cbe7abe9231e72a862f5b0",
        ),
    }
    def blob(data):
        return _reconnect_hash.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    original, updates = {}, {}
    print("1/3 — Vérification du correctif Web...", flush=True)
    for path, (old_shas, new_sha) in manifest.items():
        target = root / path
        before = target.read_bytes()
        have = {blob(before), blob(before.rstrip(b"\n")), blob(before.rstrip(b"\n") + b"\n")}
        if not have.intersection(old_shas | {new_sha}):
            raise RuntimeError(f"{path} contient des modifications locales inconnues. Aucun fichier remplacé.")
        url = f"https://raw.githubusercontent.com/nelson-siebi/vexcore/{revision}/{path}"
        with _reconnect_url.urlopen(url, timeout=30) as response:
            data = response.read()
        if blob(data) != new_sha:
            raise RuntimeError(f"Empreinte incorrecte : {path}. Aucun fichier remplacé.")
        if path.endswith(".py"):
            compile(data, path, "exec")
        original[target], updates[target] = before, data

    token = _reconnect_secrets.token_urlsafe(32)
    origin = _reconnect_os.environ.get("VEXCORE_WEB_ALLOWED_ORIGIN", "")
    listener = globals().get("VEXCORE_NGROK")
    if listener is not None:
        u = _reconnect_parse(listener.url())
        if u.scheme == "https" and u.hostname:
            origin = "https://" + u.netloc
    env = {**_reconnect_os.environ, "VEXCORE_WEB_TOKEN": token, "VEXCORE_WEB_ALLOWED_ORIGIN": origin}
    argv = [_reconnect_sys.executable, "-u", str(root / "main.py"), "--web", "--profile",
            "qwen3_coder_30b", "--mode", "ask_all", "--host", "127.0.0.1", "--port", str(port)]
    log = _ReconnectPath(ROOT) / "vexcore_web_preview.log"
    def stop(proc):
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except _reconnect_sub.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=8)
    def write(files):
        for target, data in files.items():
            tmp = target.with_suffix(target.suffix + ".reconnect.tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
    def start():
        with log.open("a") as out:
            return _reconnect_sub.Popen(argv, cwd=root, env=env, stdout=out, stderr=_reconnect_sub.STDOUT)
    def ready(proc, patched):
        http = _reconnect_requests.Session()
        http.trust_env = False
        try:
            local = f"http://127.0.0.1:{port}"
            for _ in range(30):
                if proc.poll() is not None:
                    return False
                try:
                    r = http.get(local + "/api/config", headers={"x-vexcore-token": token}, timeout=2)
                    if r.ok and r.json().get("active_profile") == "qwen3_coder_30b":
                        if not patched:
                            return True
                        html = http.get(local + "/", timeout=2)
                        if html.ok and "vexcore_client_v1" in html.text:
                            return True
                except (_reconnect_requests.RequestException, ValueError):
                    pass
                _reconnect_time.sleep(1)
            return False
        finally:
            http.close()

    print("2/3 — Redémarrage de VexCore Web uniquement (même port)...", flush=True)
    stop(old)
    new = None
    try:
        write(updates)
        new = start()
        VEXCORE_WEB_PROC = new
        if not ready(new, True):
            raise RuntimeError("Le serveur Web mis à jour ne répond pas.")
    except Exception as exc:
        stop(new)
        write(original)
        VEXCORE_WEB_PROC = start()
        restored = ready(VEXCORE_WEB_PROC, False)
        raise RuntimeError(f"Correctif non appliqué ; ancienne interface {'restaurée' if restored else 'à relancer'}. Modèle et ngrok inchangés.") from exc
    print("3/3 — ✓ VexCore Web prêt. Recharge Chrome dans le même onglet.", flush=True)
    print("✓ Modèle et ngrok conservés. Les nouvelles tâches continueront pendant une déconnexion du navigateur.", flush=True)
