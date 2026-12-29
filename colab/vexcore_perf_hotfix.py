"""Hotfix préremplissage Qwen et chat rapide. Ne redémarre que VexCore Web."""
import hashlib as _perf_hash
import json as _perf_json
import os as _perf_os
import secrets as _perf_secrets
import subprocess as _perf_sub
import sys as _perf_sys
import time as _perf_time
import urllib.request as _perf_url
from pathlib import Path as _PerfPath
from urllib.parse import urlparse as _perf_parse
import requests as _perf_requests

def vexcore_perf_hotfix():
    global VEXCORE_WEB_PROC
    if not isinstance(globals().get("VEXCORE_WEB_PORT"), int):
        raise RuntimeError("Le port VexCore Web est inconnu. Démarre d'abord la cellule 8.")
    ensure_server(auto_recover=False)
    root=_PerfPath(REPO_PATH).resolve()
    revision="ee3bc0be3cfec6445c9d5d9c0478a03db3b4c152"
    manifest={"core/llm.py":{"old":"9dd931f02f0720294a8252d53c96ee89cd662720","new":"5f25f5a08034ae3809fa31eadb8c5ef77a8d2d57"},"core/engine.py":{"old":"93f899757e3e2d0f4556d2b19f41cbdb628797e9","new":"1fd5ce84aefd27e72a888d189e515d71ff4c406f"}}
    def blob(data):
        return _perf_hash.sha1(("blob "+str(len(data))).encode()+bytes([0])+data).hexdigest()
    pending={}
    for path, fingerprints in manifest.items():
        target=root/path
        current=blob(target.read_bytes())
        if current==fingerprints["new"]:continue
        if current!=fingerprints["old"]:
            raise RuntimeError(f"Le fichier {path} a été modifié localement ; arrêt pour préserver tes changements.")
        url=f"https://raw.githubusercontent.com/nelson-siebi/vexcore/{revision}/{path}"
        with _perf_url.urlopen(url,timeout=30) as response:content=response.read()
        if blob(content)!=fingerprints["new"]:
            raise RuntimeError(f"Empreinte du correctif {path} incorrecte.")
        compile(content,path,"exec")
        pending[target]=content
    config_path=root/"config.json"
    config=_perf_json.loads(config_path.read_text())
    p=config["profiles"]["qwen3_coder_30b"]
    p.update(base_url=BASE_URL,model=ALIAS,context_window=CONTEXT,
             api_key="${VEXCORE_LLM_KEY}",request_timeout=360,stream_idle_timeout=90)
    config.update(active_profile="qwen3_coder_30b",fallback_profiles=[],approval_mode="ask_all")
    if not _perf_os.environ.get("VEXCORE_LLM_KEY"):
        raise RuntimeError("La clé du serveur d'inférence est absente.")
    old=globals().get("VEXCORE_WEB_PROC")
    # Les changements ne concernent que le serveur Web ; llama.cpp et ngrok restent intacts.
    if old is not None and old.poll() is None:
        old.terminate()
        try:old.wait(timeout=12)
        except _perf_sub.TimeoutExpired:
            old.kill();old.wait(timeout=10)
    for target,content in pending.items():target.write_bytes(content)
    config_path.write_text(_perf_json.dumps(config,ensure_ascii=False,indent=2),encoding="utf-8")
    web_token=_perf_secrets.token_urlsafe(32)
    origin=""
    listener=globals().get("VEXCORE_NGROK")
    if listener is not None:
        u=_perf_parse(listener.url())
        if u.scheme=="https" and u.hostname:origin="https://"+u.netloc
    env={**_perf_os.environ,"VEXCORE_WEB_TOKEN":web_token,"VEXCORE_WEB_ALLOWED_ORIGIN":origin}
    log=_PerfPath(ROOT)/"vexcore_web_preview.log"
    print("Redémarrage du Web uniquement, port conservé :",VEXCORE_WEB_PORT,flush=True)
    with log.open("a") as out:
        VEXCORE_WEB_PROC=_perf_sub.Popen([_perf_sys.executable,"-u",str(root/"main.py"),"--web","--profile",
            "qwen3_coder_30b","--mode","ask_all","--host","127.0.0.1","--port",str(VEXCORE_WEB_PORT)],
            cwd=root,env=env,stdout=out,stderr=_perf_sub.STDOUT)
    http=_perf_requests.Session();http.trust_env=False
    local=f"http://127.0.0.1:{VEXCORE_WEB_PORT}"
    for _ in range(30):
        if VEXCORE_WEB_PROC.poll() is not None:
            raise RuntimeError("VexCore Web s'est arrêté. Le modèle reste chargé.")
        try:
            response=http.get(local+"/api/config",headers={"x-vexcore-token":web_token},timeout=2)
            if response.ok and response.json().get("active_profile")=="qwen3_coder_30b":
                check=http.get(local+"/api/profiles/health?force=1",headers={"x-vexcore-token":web_token},timeout=15)
                if check.ok and "qwen3_coder_30b" in check.json().get("operational",[]):break
        except _perf_requests.RequestException:pass
        _perf_time.sleep(1)
    else:raise RuntimeError("Le Web ne détecte pas le modèle. Le GPU n'a pas été redémarré.")
    print("✓ Qwen opérationnel : délai 360 s ; mode chat rapide actif.",flush=True)
    print("✓ Même adresse ngrok. Actualise la page Chrome, puis démarre une nouvelle discussion.",flush=True)
