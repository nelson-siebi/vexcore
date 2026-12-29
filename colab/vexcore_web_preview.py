"""Prévisualisation temporaire de l'interface originale VexCore dans Colab.
Utilise uniquement le mécanisme intégré à Colab, sans tunnel public.
Exécuter après la validation du notebook Qwen3-Coder 30B V7.
"""
import asyncio as _web_asyncio
import hashlib as _web_hashlib
import json as _web_json
import os as _web_os
import secrets as _web_secrets
import socket as _web_socket
import subprocess as _web_subprocess
import sys as _web_sys
import time as _web_time
import urllib.request as _web_urllib
from pathlib import Path as _WebPath
from urllib.parse import urlparse as _web_parse

async def vexcore_web_preview(reuse_prepared=False, preview_origin=None):
    global VEXCORE_WEB_PROC, VEXCORE_WEB_PORT, VEXCORE_CLI
    if not globals().get("READY"):
        raise RuntimeError("Termine d'abord les tests de validation 6 et 7.")
    ensure_server()
    # Arrêter uniquement une ancienne prévisualisation lancée par ce script.
    _old_port = globals().get("VEXCORE_WEB_PORT")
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
    # Appliquer uniquement le correctif Web au checkout épinglé, sans écraser
    # une éventuelle modification locale ni déplacer la révision du moteur.
    server_file = _repo / "ui/web/server.py"
    old_sha = "510a6101eb4a9fb299515e7e677db618dbdbebc2"
    previous_fix = "5742af8064548c1025185f1c4158394f55526174"
    new_sha = "3da932afab34a371f116db710209599b6860ab79"
    # Git hashes include a literal NUL after the blob length.
    def blob_sha(data):
        return _web_hashlib.sha1(("blob "+str(len(data))).encode()+bytes([0])+data).hexdigest()
    actual_sha = blob_sha(server_file.read_bytes())
    if actual_sha in (old_sha, previous_fix):
        patch_url = "https://raw.githubusercontent.com/nelson-siebi/vexcore/829731ddf9cdc3ae77a8af18e7f7a19e2fed2b86/ui/web/server.py"
        with _web_urllib.urlopen(patch_url, timeout=30) as response:
            patched_server = response.read()
        if blob_sha(patched_server) != new_sha:
            raise RuntimeError("Le correctif Web téléchargé ne correspond pas au blob Git vérifié.")
        server_file.write_bytes(patched_server)
    elif actual_sha != new_sha:
        raise RuntimeError("server.py a été modifié localement : correctif automatique interrompu.")
    # Le navigateur a pu basculer vers OpenRouter lors du faux échec de santé.
    # Conserver les autres profils dans la mémoire du notebook, puis ne proposer
    # que le profil local dans CET environnement de prévisualisation.
    cfg_path = _repo / "config.json"
    _cfg = _web_json.loads(cfg_path.read_text())
    _profiles = _cfg["profiles"]
    _local = _profiles["qwen3_coder_30b"]
    globals().setdefault("VEXCORE_SAVED_PROFILES", dict(_profiles))
    _local.update(base_url=BASE_URL, model=ALIAS, context_window=CONTEXT,
                  api_key="${VEXCORE_LLM_KEY}", fallback_tool_parsing=False)
    _cfg.update(active_profile="qwen3_coder_30b", fallback_profiles=[],
                approval_mode="ask_all", profiles={"qwen3_coder_30b":_local})
    cfg_path.write_text(_web_json.dumps(_cfg, ensure_ascii=False, indent=2))
    assert _web_os.environ.get("VEXCORE_LLM_KEY")
    # Réutiliser le même port pour conserver le lien privé déjà généré.
    if reuse_prepared and isinstance(_old_port, int) and 1024 < _old_port < 65536:
        VEXCORE_WEB_PORT = _old_port
    else:
        with _web_socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            VEXCORE_WEB_PORT = sock.getsockname()[1]
    from google.colab import output
    explicit_origin = preview_origin is not None
    if preview_origin is None:
        try:
            preview_origin = output.eval_js(f"google.colab.kernel.proxyPort({VEXCORE_WEB_PORT})")
        except Exception:
            preview_origin = None
    allowed_origin = ""
    if preview_origin:
        parsed = _web_parse(preview_origin)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or not host.endswith(".colab.dev")
                or not host.startswith(str(VEXCORE_WEB_PORT)+"-")
                or parsed.username or parsed.password or parsed.port not in (None,443)):
            if explicit_origin:
                raise RuntimeError("L’origine fournie ne correspond pas au port privé Colab utilisé.")
            print("Origine de prévisualisation indisponible ; le serveur local reste utilisable.")
        else:
            allowed_origin = "https://" + host
    print("✓ Profil Qwen local restauré ; OpenRouter non proposé dans cette prévisualisation.")
    _log = _WebPath(ROOT) / "vexcore_web_preview.log"
    # Le vrai serveur VexCore accepte VEXCORE_WEB_TOKEN dans son environnement.
    # Le jeton ne figure jamais dans le notebook, l’URL ou la sortie.
    _session_token = _web_secrets.token_urlsafe(32)
    _child_env = {**_web_os.environ, "VEXCORE_WEB_TOKEN": _session_token,
                  "VEXCORE_WEB_ALLOWED_ORIGIN": allowed_origin}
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
                health = HTTP.get(local + "/api/profiles/health?force=1", headers={"x-vexcore-token": _session_token}, timeout=15)
                if not health.ok or "qwen3_coder_30b" not in health.json().get("operational", []):
                    VEXCORE_WEB_PROC.terminate()
                    raise RuntimeError("VexCore Web ne détecte toujours pas le modèle Qwen ; garde la session GPU ouverte.")
                print("✓ API Web authentifiée ; Qwen Colab détecté opérationnel.")
                break
        except RuntimeError:
            raise
        except Exception:
            pass
        _web_time.sleep(1)
    else:
        VEXCORE_WEB_PROC.terminate()
        raise RuntimeError("VexCore n'est pas prêt :\n" + _log.read_text(errors="replace")[-2500:])
    # Valider la vraie connexion WebSocket et l'initialisation des outils,
    # avec la même origine que le navigateur si elle est connue.
    import websockets as _web_ws
    from urllib.parse import quote as _web_quote
    async def check_ws():
        uri = f"ws://127.0.0.1:{VEXCORE_WEB_PORT}/ws?token={_web_quote(_session_token,safe='')}"
        async with _web_ws.connect(uri, origin=allowed_origin or local, open_timeout=10) as ws:
            for _ in range(15):
                event = _web_json.loads(await _web_asyncio.wait_for(ws.recv(), timeout=15))
                if event.get("type") == "init":
                    info = event["payload"]
                    if info["config"]["active_profile"] != "qwen3_coder_30b":
                        raise RuntimeError("Le WebSocket n'utilise pas le profil Qwen.")
                    print(f"✓ WebSocket local vérifié : {len(info.get('tools',[]))} outils dans le client Web.")
                    return
            raise RuntimeError("Le WebSocket n'a pas envoyé le message init.")
    try:
        await _web_asyncio.wait_for(check_ws(), timeout=30)
    except Exception as exc:
        VEXCORE_WEB_PROC.terminate()
        raise RuntimeError("Test interne WebSocket échoué ("+type(exc).__name__+"). Aucun jeton affiché.") from None
    print("✓ VexCore Web prêt ; profil Qwen 30B actif par défaut.")
    print("Prévisualisation temporaire privée, pas un hébergement ou un lien permanent.")
    from google.colab import output
    # La méthode lien est dépréciée ; l'iframe est l'alternative officielle.
    try:
        output.serve_kernel_port_as_window(VEXCORE_WEB_PORT, anchor_text="Ouvrir VexCore Web (test temporaire)")
    except Exception:
        print("Lien externe indisponible ; utilise la prévisualisation ci-dessous.")
    try:
        output.serve_kernel_port_as_iframe(VEXCORE_WEB_PORT, height="800")
    except Exception:
        print("Prévisualisation Colab indisponible ; le serveur Web local reste actif.")

