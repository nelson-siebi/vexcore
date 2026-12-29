"""Prévisualisation temporaire de l'interface originale VexCore dans Colab.
Utilise uniquement le mécanisme intégré à Colab, sans tunnel public.
Exécuter après la validation du notebook Qwen3-Coder 30B V7.
"""
import json as _web_json
import os as _web_os
import secrets as _web_secrets
import socket as _web_socket
import subprocess as _web_subprocess
import sys as _web_sys
import time as _web_time
import urllib.request as _web_urllib
from pathlib import Path as _WebPath

async def vexcore_web_preview(reuse_prepared=False):
    global VEXCORE_WEB_PROC, VEXCORE_WEB_PORT, VEXCORE_CLI
    if not globals().get("READY"):
        raise RuntimeError("Termine d'abord les tests de validation 6 et 7.")
    ensure_server()
    # Arrêter uniquement une ancienne prévisualisation lancée par ce script.
    _old = globals().get("VEXCORE_WEB_PROC")
    if _old is not None and _old.poll() is None:
        _old.terminate()
        try:
            _old.wait(timeout=10)
        except _web_subprocess.TimeoutExpired:
            _old.kill()
            _old.wait(timeout=10)
    if not reuse_prepared:
        # Prépare le vrai client et le contexte pour tous les outils.
        url = "https://raw.githubusercontent.com/nelson-siebi/vexcore/2f23c49846e27a26ca09ba3c35fa4aed16d9be0c/colab/vexcore_native_session.py"
        with _web_urllib.urlopen(url, timeout=30) as response:
            exec(compile(response.read(), "vexcore_native_session.py", "exec"), globals())
        await vexcore_start()
        if not getattr(globals().get("VEXCORE_CLI"), "_colab_full_ready", False):
            print("Prévisualisation non lancée : le contexte complet n'a pas été validé.")
            return
    else:
        print("Configuration déjà préparée : aucun rechargement des poids ni réinstallation.")
        if CONTEXT < 8192:
            raise RuntimeError("Contexte insuffisant : lance vexcore_web_preview() sans reuse_prepared.")
    # L'application Web crée son propre moteur; ne pas conserver celui de la CLI.
    if globals().get("VEXCORE_CLI") is not None:
        await VEXCORE_CLI.engine.shutdown()
        await VEXCORE_CLI.engine.llm.client.close()
    VEXCORE_CLI = None
    _repo = _WebPath(REPO_PATH).resolve()
    _cfg = _web_json.loads((_repo / "config.json").read_text())
    assert _cfg["active_profile"] == "qwen3_coder_30b"
    assert _cfg["profiles"]["qwen3_coder_30b"]["base_url"] == BASE_URL
    assert _cfg["profiles"]["qwen3_coder_30b"]["context_window"] == CONTEXT
    assert _cfg["profiles"]["qwen3_coder_30b"]["model"] == ALIAS
    assert _cfg["approval_mode"] == "ask_all"
    assert _cfg["profiles"]["qwen3_coder_30b"]["api_key"] == "${VEXCORE_LLM_KEY}"
    assert _web_os.environ.get("VEXCORE_LLM_KEY")
    with _web_socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        VEXCORE_WEB_PORT = sock.getsockname()[1]
    _log = _WebPath(ROOT) / "vexcore_web_preview.log"
    # Le vrai serveur VexCore accepte VEXCORE_WEB_TOKEN dans son environnement.
    # Le jeton ne figure jamais dans le notebook, l’URL ou la sortie.
    _session_token = _web_secrets.token_urlsafe(32)
    _child_env = {**_web_os.environ, "VEXCORE_WEB_TOKEN": _session_token}
    print("Démarrage de l'interface Web VexCore originale…", flush=True)
    with _log.open("w") as out:
        VEXCORE_WEB_PROC = _web_subprocess.Popen(
            [_web_sys.executable, "-u", str(_repo / "main.py"), "--web", "--profile",
             "qwen3_coder_30b", "--mode", "ask_all", "--host", "127.0.0.1",
             "--port", str(VEXCORE_WEB_PORT)], cwd=str(_repo),
            stdout=out, stderr=_web_subprocess.STDOUT, env=_child_env)
    local = f"http://127.0.0.1:{VEXCORE_WEB_PORT}"
    for i in range(90):
        if VEXCORE_WEB_PROC.poll() is not None:
            raise RuntimeError("VexCore s'est arrêté :\n" + _log.read_text(errors="replace")[-2500:])
        try:
            response = HTTP.get(local + "/api/config", headers={"x-vexcore-token": _session_token}, timeout=2)
            if response.status_code == 401:
                VEXCORE_WEB_PROC.terminate()
                raise RuntimeError("Le jeton de session Web a été refusé ; authentification non désactivée.")
            if response.ok and response.json().get("active_profile") == "qwen3_coder_30b":
                unauth = HTTP.get(local + "/api/config", timeout=2)
                if unauth.status_code != 401:
                    VEXCORE_WEB_PROC.terminate()
                    raise RuntimeError("Protection de l’API Web non vérifiée.")
                page = HTTP.get(local + "/", timeout=5)
                if not page.ok or _session_token not in page.text:
                    VEXCORE_WEB_PROC.terminate()
                    raise RuntimeError("Page Web d’origine ou jeton intégré indisponible.")
                print("✓ API Web authentifiée et page d’origine vérifiées.")
                break
        except RuntimeError:
            raise
        except Exception:
            pass
        _web_time.sleep(1)
    else:
        VEXCORE_WEB_PROC.terminate()
        raise RuntimeError("VexCore n'est pas prêt :\n" + _log.read_text(errors="replace")[-2500:])
    print("✓ VexCore Web prêt ; profil Qwen 30B actif par défaut.")
    print("Prévisualisation temporaire privée, pas un hébergement ou un lien permanent.")
    from google.colab import output
    # La méthode lien est dépréciée ; l'iframe est l'alternative officielle.
    try:
        output.serve_kernel_port_as_window(VEXCORE_WEB_PORT, anchor_text="Ouvrir VexCore Web (test temporaire)")
    except Exception:
        print("Lien externe indisponible ; utilise la prévisualisation ci-dessous.")
    output.serve_kernel_port_as_iframe(VEXCORE_WEB_PORT, height="800")

