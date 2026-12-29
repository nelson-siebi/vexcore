"""VexCore Web via ngrok, sur un environnement autorisant les tunnels.
Utilise le serveur Web existant et une passerelle privée (un lien, sans login VexCore).
Le jeton ngrok est saisi localement et n'est jamais affiché.
"""
import ast as _ng_ast
import asyncio as _ng_async
import getpass as _ng_getpass
import importlib.util as _ng_import
import inspect as _ng_inspect
import json as _ng_json
import os as _ng_os
import re as _ng_re
import secrets as _ng_secrets
import socket as _ng_socket
import subprocess as _ng_sub
import sys as _ng_sys
import time as _ng_time
import urllib.request as _ng_url
from pathlib import Path as _NGPath
from urllib.parse import urlparse as _ng_parse

async def stop_vexcore_ngrok():
    global VEXCORE_NGROK, VEXCORE_NGROK_GATE
    listener=globals().get("VEXCORE_NGROK")
    if listener is not None:
        try:
            result=listener.close()
            if _ng_inspect.isawaitable(result):await result
        except Exception:pass
    VEXCORE_NGROK=None
    proc=globals().get("VEXCORE_NGROK_GATE")
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:proc.wait(timeout=8)
        except _ng_sub.TimeoutExpired:proc.kill();proc.wait(timeout=8)
    VEXCORE_NGROK_GATE=None

async def start_vexcore_ngrok():
    global VEXCORE_NGROK, VEXCORE_NGROK_GATE, VEXCORE_NGROK_URL
    import requests
    if globals().get("VEXCORE_WEB_PROC") is None or VEXCORE_WEB_PROC.poll() is not None:
        raise RuntimeError("Le serveur Web original doit être démarré (étape 8 V8).")
    if "ensure_server" in globals():ensure_server(auto_recover=False)
    local=f"http://127.0.0.1:{VEXCORE_WEB_PORT}"
    http=requests.Session();http.trust_env=False
    r=http.get(local+"/",timeout=8);r.raise_for_status()
    match=_ng_re.search(r'<meta\s+name="vexcore-token"\s+content="([^"]+)"',r.text)
    if not match:raise RuntimeError("Impossible de vérifier la page VexCore.")
    h={"x-vexcore-token":match.group(1)}
    conf=http.get(local+"/api/config",headers=h,timeout=8);conf.raise_for_status()
    cfg=conf.json()
    if cfg.get("active_profile")!="qwen3_coder_30b" or cfg.get("approval_mode")!="ask_all":
        raise RuntimeError("Qwen local et validation manuelle requis.")
    health=http.get(local+"/api/profiles/health?force=1",headers=h,timeout=15);health.raise_for_status()
    if "qwen3_coder_30b" not in health.json().get("operational",[]):
        raise RuntimeError("Qwen non opérationnel dans VexCore.")
    print("1/4 — Qwen et VexCore prêts. Aucun rechargement.",flush=True)
    token=_ng_getpass.getpass("Colle ton authtoken ngrok (la saisie reste masquée) : ").strip()
    if not token:raise ValueError("Jeton ngrok requis.")
    for package in ("ngrok","aiohttp"):
        if _ng_import.find_spec(package) is None:
            _ng_sub.run([_ng_sys.executable,"-m","pip","install","-q",package],check=True)
    import ngrok
    print("2/4 — SDK ngrok prêt.",flush=True)
    await stop_vexcore_ngrok()
    if "stop_vexcore_direct_link" in globals():stop_vexcore_direct_link()
    if "stop_vexcore_tunnel" in globals():stop_vexcore_tunnel()
    root=_NGPath(ROOT)
    # Réutiliser exactement la passerelle déjà vérifiée, sans exécuter le lanceur Cloudflare.
    gateway_src_url="https://raw.githubusercontent.com/nelson-siebi/vexcore/ed5ad825be9c4f02ee5c4d16c9ec3dd7922e3384/colab/vexcore_cloudflare_direct.py"
    with _ng_url.urlopen(gateway_src_url,timeout=30) as response:
        module=_ng_ast.parse(response.read())
    gate_src=None
    for node in module.body:
        if isinstance(node,_ng_ast.Assign) and any(isinstance(t,_ng_ast.Name) and t.id=="_GATE_SOURCE" for t in node.targets):
            gate_src=_ng_ast.literal_eval(node.value);break
    if not isinstance(gate_src,str):raise RuntimeError("Passerelle privée introuvable.")
    with _ng_socket.socket() as sock:
        sock.bind(("127.0.0.1",0));gate_port=sock.getsockname()[1]
    gateway_file=root/"vexcore_ngrok_gateway.py";gateway_file.write_text(gate_src)
    key=_ng_secrets.token_urlsafe(32);cookie=_ng_secrets.token_urlsafe(32)
    settings={"target":local,"port":gate_port,"key":key,"cookie":cookie,"public_host":""}
    path=root/".vexcore_ngrok_gateway.json"
    def save_settings():
        fd=_ng_os.open(path,_ng_os.O_WRONLY|_ng_os.O_CREAT|_ng_os.O_TRUNC,0o600)
        with _ng_os.fdopen(fd,"w") as f:_ng_json.dump(settings,f)
    save_settings()
    VEXCORE_NGROK_URL=None
    success=False
    try:
        with (root/"vexcore_ngrok_gateway.log").open("w") as log:
            VEXCORE_NGROK_GATE=_ng_sub.Popen([_ng_sys.executable,str(gateway_file),str(path)],stdout=log,stderr=_ng_sub.STDOUT)
        gate_local=f"http://127.0.0.1:{gate_port}"
        for _ in range(20):
            if VEXCORE_NGROK_GATE.poll() is not None:raise RuntimeError("Passerelle privée arrêtée.")
            try:
                denied=http.get(gate_local+"/",timeout=2)
                if denied.status_code==403 and denied.headers.get("X-VexCore-Private-Gate")=="1":break
            except requests.RequestException:pass
            await _ng_async.sleep(.5)
        else:raise RuntimeError("Passerelle privée non disponible.")
        allowed=http.get(gate_local+"/",headers={"Cookie":"__Host-vexcore-private="+cookie},timeout=8)
        if not allowed.ok or 'name="vexcore-token"' not in allowed.text:raise RuntimeError("Test local de la passerelle échoué.")
        print("3/4 — Connexion ngrok (HTTPS)…",flush=True)
        try:
            result=ngrok.forward(f"127.0.0.1:{gate_port}",authtoken=token)
            VEXCORE_NGROK=await _ng_async.wait_for(result,timeout=40) if _ng_inspect.isawaitable(result) else result
        except Exception as exc:
            raise RuntimeError("Connexion ngrok échouée : "+type(exc).__name__+". Vérifie le jeton et les restrictions réseau du runtime.") from None
        finally:
            del token
        candidate=VEXCORE_NGROK.url().rstrip("/")
        parsed=_ng_parse(candidate)
        if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password:
            raise RuntimeError("URL HTTPS ngrok non valide.")
        settings["public_host"]=parsed.netloc
        save_settings()
        # Requête non-navigateur ; ngrok peut montrer un avertissement informatif dans Chrome.
        for _ in range(10):
            try:
                denied=http.get(candidate+"/",timeout=8,allow_redirects=False)
                if denied.status_code==403 and denied.headers.get("X-VexCore-Private-Gate")=="1":break
                if denied.ok and 'name="vexcore-token"' in denied.text:raise RuntimeError("Fuite de l'interface publique : tunnel fermé.")
            except requests.RequestException:pass
            await _ng_async.sleep(2)
        else:raise RuntimeError("Adresse ngrok non joignable ou passerelle non confirmée.")
        private_url=candidate+"/__vx_access/"+key
        login=http.get(private_url,timeout=15,allow_redirects=False)
        if login.status_code!=303 or "__Host-vexcore-private" not in login.cookies:raise RuntimeError("Connexion privée non confirmée.")
        check=http.get(candidate+"/",timeout=15)
        if not check.ok or 'name="vexcore-token"' not in check.text:raise RuntimeError("Interface inaccessible après connexion.")
        VEXCORE_NGROK_URL=private_url
        success=True
    finally:
        if not success:await stop_vexcore_ngrok()
    print("4/4 — Accès HTTPS privé vérifié.",flush=True)
    from IPython.display import display,HTML
    display(HTML(f'<a href="{VEXCORE_NGROK_URL}" target="_blank" rel="noopener noreferrer">Ouvrir VexCore Web sur Chrome</a>'))
    print("Si ngrok affiche son avertissement gratuit, clique sur « Visit Site ». Ne partage pas publiquement le lien privé.")
