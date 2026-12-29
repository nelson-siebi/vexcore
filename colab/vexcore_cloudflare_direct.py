"""VexCore : URL temporaire privée sans code e-mail.
Sur un runtime autorisant les tunnels ; aucun téléchargement du modèle.
Le lien contient une clé aléatoire, qui ouvre une session privée dans le navigateur.
"""
import hashlib, importlib.util, json, os, re, secrets, socket, subprocess, sys, time, urllib.request
from pathlib import Path
import requests

_GATE_SOURCE = "import asyncio, hmac, json, sys\nfrom pathlib import Path\nfrom aiohttp import web, ClientSession, ClientTimeout, WSMsgType\nCONF=Path(sys.argv[1])\ncfg=json.loads(CONF.read_text())\nUP=cfg[\"target\"]\nKEY=cfg[\"key\"]\nCOOKIE=cfg[\"cookie\"]\nNAME=\"__Host-vexcore-private\"\nHOP={\"connection\",\"keep-alive\",\"proxy-authenticate\",\"proxy-authorization\",\"te\",\"trailer\",\"transfer-encoding\",\"upgrade\",\"cookie\",\"host\"}\nSAFE={\"Cache-Control\":\"no-store\",\"Referrer-Policy\":\"no-referrer\",\"X-VexCore-Private-Gate\":\"1\"}\ndef current_host():\n    return json.loads(CONF.read_text()).get(\"public_host\",\"\")\ndef valid_host(req):\n    return req.host==f\"127.0.0.1:{cfg['port']}\" or bool(current_host() and req.host==current_host())\ndef auth(req):\n    supplied=req.cookies.get(NAME,\"\")\n    return hmac.compare_digest(supplied,COOKIE)\ndef reject():\n    return web.Response(status=403,text=\"VexCore : ouvre le lien privé complet.\",headers=SAFE)\ndef request_headers(req, websocket=False):\n    blocked=HOP | ({\"sec-websocket-key\",\"sec-websocket-version\",\"sec-websocket-extensions\",\"sec-websocket-protocol\",\"origin\"} if websocket else set())\n    headers={k:v for k,v in req.headers.items() if k.lower() not in blocked}\n    headers[\"Host\"]=req.host\n    return headers\nasync def handler(req):\n    if not valid_host(req):\n        return reject()\n    if req.path.startswith(\"/__vx_access/\"):\n        if req.method!=\"GET\" or not hmac.compare_digest(req.path.removeprefix(\"/__vx_access/\"),KEY):\n            return reject()\n        response=web.HTTPSeeOther(location=\"/\",headers=SAFE)\n        response.set_cookie(NAME,COOKIE,secure=True,httponly=True,samesite=\"Lax\",path=\"/\")\n        return response\n    if not auth(req):\n        return reject()\n    origin=req.headers.get(\"Origin\")\n    # Exact same-origin requests; permit localhost for the notebook's self-test.\n    if origin and origin not in {\"https://\"+req.host,\"http://\"+req.host if req.host.startswith(\"127.0.0.1:\") else \"\"}:\n        return reject()\n    session=req.app[\"client\"]\n    if req.headers.get(\"Upgrade\",\"\").lower()==\"websocket\":\n        if not origin:\n            return reject()\n        try:\n            remote=await session.ws_connect(UP.replace(\"http://\",\"ws://\",1)+req.raw_path,\n                headers=request_headers(req,True),origin=origin,max_msg_size=0)\n        except Exception:\n            return web.Response(status=502,text=\"WebSocket VexCore indisponible\",headers=SAFE)\n        ws=web.WebSocketResponse(max_msg_size=0)\n        for k,v in SAFE.items():ws.headers[k]=v\n        await ws.prepare(req)\n        async def pipe(a,b):\n            async for msg in a:\n                if msg.type==WSMsgType.TEXT:await b.send_str(msg.data)\n                elif msg.type==WSMsgType.BINARY:await b.send_bytes(msg.data)\n                elif msg.type in (WSMsgType.CLOSE,WSMsgType.ERROR):break\n        tasks=[asyncio.create_task(pipe(ws,remote)),asyncio.create_task(pipe(remote,ws))]\n        try:\n            await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)\n        finally:\n            for task in tasks:task.cancel()\n            await asyncio.gather(*tasks,return_exceptions=True)\n            await remote.close()\n            await ws.close()\n        return ws\n    try:\n        body=await req.read() if req.can_read_body else None\n        async with session.request(req.method,UP+req.raw_path,data=body,headers=request_headers(req),allow_redirects=False) as response:\n            headers={k:v for k,v in response.headers.items() if k.lower() not in HOP and k.lower() not in {\"set-cookie\",\"cache-control\",\"referrer-policy\"}}\n            headers.update(SAFE)\n            out=web.StreamResponse(status=response.status,headers=headers)\n            await out.prepare(req)\n            async for c in response.content.iter_chunked(65536):await out.write(c)\n            await out.write_eof()\n            return out\n    except Exception:\n        return web.Response(status=502,text=\"Serveur VexCore indisponible\",headers=SAFE)\nasync def startup(app):\n    app[\"client\"]=ClientSession(auto_decompress=False,timeout=ClientTimeout(total=None,connect=10),trust_env=False)\nasync def cleanup(app):\n    await app[\"client\"].close()\napp=web.Application(client_max_size=64*1024**2)\napp.router.add_route(\"*\",\"/{tail:.*}\",handler)\napp.on_startup.append(startup)\napp.on_cleanup.append(cleanup)\nweb.run_app(app,host=\"127.0.0.1\",port=cfg[\"port\"],access_log=None,print=None)\n"

def stop_vexcore_direct_link():
    global VEXCORE_DIRECT_CF, VEXCORE_DIRECT_GATE
    for name in ("VEXCORE_DIRECT_CF","VEXCORE_DIRECT_GATE"):
        p=globals().get(name)
        if p is not None and p.poll() is None:
            p.terminate()
            try:p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=8)
        globals()[name]=None

def start_vexcore_direct_link():
    global VEXCORE_DIRECT_CF, VEXCORE_DIRECT_GATE, VEXCORE_DIRECT_URL
    if globals().get("VEXCORE_WEB_PROC") is None or VEXCORE_WEB_PROC.poll() is not None:
        raise RuntimeError("Démarre d'abord VexCore Web avec le profil Qwen.")
    port=VEXCORE_WEB_PORT
    root=Path(ROOT)
    if "ensure_server" in globals():ensure_server(auto_recover=False)
    http=requests.Session()
    http.trust_env=False
    local=f"http://127.0.0.1:{port}"
    page=http.get(local+"/",timeout=8);page.raise_for_status()
    m=re.search(r'<meta\s+name="vexcore-token"\s+content="([^"]+)"',page.text)
    if not m:raise RuntimeError("Session VexCore Web non vérifiée.")
    headers={"x-vexcore-token":m.group(1)}
    config=http.get(local+"/api/config",headers=headers,timeout=8);config.raise_for_status()
    cfg=config.json()
    if cfg.get("active_profile")!="qwen3_coder_30b" or cfg.get("approval_mode")!="ask_all":
        raise RuntimeError("Active le profil Qwen local et la validation manuelle avant de créer le lien.")
    print("1/4 — VexCore et Qwen prêts ; modèle inchangé.",flush=True)
    stop_vexcore_direct_link()
    if "stop_vexcore_tunnel" in globals():stop_vexcore_tunnel()
    VEXCORE_DIRECT_URL=None
    if importlib.util.find_spec("aiohttp") is None:
        subprocess.run([sys.executable,"-m","pip","install","-q","aiohttp"],check=True)
    version="2026.12.0"
    binary=root/f"cloudflared-{version}"
    digest="55a73f40dfac9bee4a3bde83d8e8ff9364ba35816c4921adca949dc4fb9ba3ef"
    if not binary.is_file() or hashlib.sha256(binary.read_bytes()).hexdigest()!=digest:
        print("2/4 — Installation du binaire Cloudflare (pas du modèle)…",flush=True)
        temp=binary.with_suffix(".download")
        try:
            with urllib.request.urlopen(f"https://github.com/cloudflare/cloudflared/releases/download/{version}/cloudflared-linux-amd64",timeout=60) as response, temp.open("wb") as out:
                while True:
                    c=response.read(1024*1024)
                    if not c:break
                    out.write(c)
            if hashlib.sha256(temp.read_bytes()).hexdigest()!=digest:raise RuntimeError("Empreinte Cloudflare incorrecte.")
            temp.replace(binary)
        finally:temp.unlink(missing_ok=True)
    else:print("2/4 — Cloudflare déjà installé et vérifié.",flush=True)
    binary.chmod(0o700)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0)); gate_port=sock.getsockname()[1]
    gate_file=root/"vexcore_private_gateway.py"
    gate_file.write_text(_GATE_SOURCE)
    key=secrets.token_urlsafe(32)
    cookie=secrets.token_urlsafe(32)
    settings=dict(target=local,port=gate_port,key=key,cookie=cookie,public_host="")
    conf=root/".vexcore_gateway.json"
    def save_settings():
        fd=os.open(conf,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,"w") as f:json.dump(settings,f)
    save_settings()
    success=False
    try:
        with (root/"vexcore_private_gateway.log").open("w") as out:
            VEXCORE_DIRECT_GATE=subprocess.Popen([sys.executable,str(gate_file),str(conf)],stdout=out,stderr=subprocess.STDOUT)
        gate_local=f"http://127.0.0.1:{gate_port}"
        for _ in range(20):
            if VEXCORE_DIRECT_GATE.poll() is not None:raise RuntimeError("La passerelle privée s'est arrêtée.")
            try:
                r=http.get(gate_local+"/",timeout=2)
                if r.status_code==403 and r.headers.get("X-VexCore-Private-Gate")=="1":break
            except requests.RequestException:pass
            time.sleep(.5)
        else:raise RuntimeError("Passerelle privée non disponible.")
        # Tester le vrai VexCore derrière la passerelle avant de l'exposer.
        r=http.get(gate_local+"/",headers={"Cookie":"__Host-vexcore-private="+cookie},timeout=8)
        if not r.ok or 'name="vexcore-token"' not in r.text:raise RuntimeError("Test local de la passerelle échoué.")
        print("3/4 — Création du lien HTTPS temporaire, sans e-mail…",flush=True)
        log=root/"cloudflared_direct.log"
        with log.open("w") as out:
            VEXCORE_DIRECT_CF=subprocess.Popen([str(binary),"tunnel","--url",gate_local],stdout=out,stderr=subprocess.STDOUT)
        candidate=None
        for _ in range(60):
            if VEXCORE_DIRECT_CF.poll() is not None:raise RuntimeError("Cloudflare a arrêté le tunnel.")
            match=re.search(r"https://[a-z0-9-]+\.trycloudflare\.com",log.read_text(errors="replace"))
            if match:candidate=match.group(0);break
            time.sleep(1)
        if not candidate:raise RuntimeError("Cloudflare n'a pas généré de lien. Aucun contournement automatique.")
        settings["public_host"]=candidate.removeprefix("https://")
        save_settings()
        # Le DNS public et le routage Cloudflare peuvent mettre un peu de temps.
        # Un domaine annoncé dans le journal seul ne prouve pas qu'il est utilisable.
        deadline=time.monotonic()+75
        last_check="aucune réponse DNS/HTTP"
        tick=0
        while time.monotonic()<deadline:
            if VEXCORE_DIRECT_CF.poll() is not None:
                raise RuntimeError("Le processus Cloudflare a quitté après l'annonce du domaine.")
            try:
                denied=http.get(candidate+"/",timeout=(5,8),allow_redirects=False)
                last_check=f"HTTP {denied.status_code}; passerelle reconnue : {denied.headers.get('X-VexCore-Private-Gate')=='1'}"
                if denied.status_code==403 and denied.headers.get("X-VexCore-Private-Gate")=="1":break
                if denied.ok and 'name="vexcore-token"' in denied.text:raise RuntimeError("Interface non protégée.")
            except requests.RequestException as exc:
                last_check=type(exc).__name__ + " (DNS ou connexion HTTPS)"
            if tick%3==0:
                print("  Attente Cloudflare :",last_check,flush=True)
            tick+=1
            time.sleep(3)
        else:
            print("Dernier contrôle Cloudflare :",last_check,flush=True)
            print("Le modèle et VexCore Web local restent opérationnels.",flush=True)
            raise RuntimeError("Domaine Cloudflare non joignable ou protection privée non confirmée après 75 s. Tunnel fermé.")
        private_url=candidate+"/__vx_access/"+key
        # Vérifier le lien de connexion, puis l'interface avec le cookie de session.
        login=http.get(private_url,allow_redirects=False,timeout=15)
        if login.status_code!=303 or "__Host-vexcore-private" not in login.cookies:
            raise RuntimeError("La connexion privée n'a pas fonctionné.")
        verification=http.get(candidate+"/",timeout=15)
        if not verification.ok or 'name="vexcore-token"' not in verification.text:
            raise RuntimeError("L'interface n'est pas accessible après connexion.")
        # Vérifier le canal de messages sur le domaine HTTPS, sans afficher les jetons.
        ws_verified=False
        try:
            from websockets.sync.client import connect as ws_connect
            from urllib.parse import quote
            browser_token=re.search(r'<meta\\s+name="vexcore-token"\\s+content="([^"]+)"',verification.text).group(1)
            ws_url=candidate.replace("https://","wss://",1)+"/ws?token="+quote(browser_token,safe="")
            with ws_connect(ws_url,origin=candidate,additional_headers={"Cookie":"__Host-vexcore-private="+cookie},open_timeout=12,close_timeout=3) as ws:
                for _ in range(10):
                    event=json.loads(ws.recv(timeout=12))
                    if event.get("type")=="init":
                        if event["payload"]["config"]["active_profile"]!="qwen3_coder_30b":
                            raise RuntimeError("Le WebSocket distant ne sélectionne pas Qwen.")
                        print("✓ WebSocket distant vérifié ;",len(event["payload"].get("tools",[])),"outils.",flush=True)
                        ws_verified=True
                        break
        except Exception:
            print("⚠ Canal WebSocket externe non confirmé ; teste les messages dans Chrome.",flush=True)
        if not ws_verified:
            print("L’accès HTTP privé fonctionne ; le chat Web reste à confirmer.",flush=True)
        VEXCORE_DIRECT_URL=private_url
        success=True
    finally:
        if not success:stop_vexcore_direct_link()
    print("4/4 — Lien direct prêt. Pas de code e-mail, pas de mot de passe.",flush=True)
    from IPython.display import display, HTML
    display(HTML(f'<a href="{VEXCORE_DIRECT_URL}" target="_blank" rel="noopener noreferrer">Ouvrir VexCore Web (lien privé)</a>'))
    print("Garde ce lien privé : il donne l'accès à ton terminal. Fermer : stop_vexcore_direct_link().")
