"""Lancement du véritable moteur VexCore dans un notebook Colab V7 chargé.
Exécuter ce script dans les globals du notebook, puis await vexcore_start().
Aucun tunnel ni nouvelle installation du modèle. Les outils restent soumis à validation.
"""
import sys as _vx_sys
import subprocess as _vx_subprocess
import json as _vx_json
import math as _vx_math
from pathlib import Path as _VX_Path

async def vexcore_start():
    global VEXCORE_CLI, VEXCORE_WORKSPACE, PROFILES, RECOVERY_USED
    if not globals().get("READY"):
        raise RuntimeError("Valide d'abord les étapes 6 et 7 du notebook.")
    ensure_server()
    _repo = _VX_Path(REPO_PATH).resolve()
    if not (_repo / "main.py").is_file():
        raise RuntimeError("Copie VexCore absente : relance la cellule 7.")
    print("1/4 — Installation des dépendances du vrai VexCore (pas des poids)…", flush=True)
    _vx_subprocess.run([_vx_sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "-q", "-r", str(_repo / "requirements.txt")], check=True)
    if str(_repo) not in _vx_sys.path:
        _vx_sys.path.insert(0, str(_repo))
    from core.config import ConfigManager
    from core.prompts import build_system_prompt, discover_skills
    from ui.cli import CLIInterface

    class ColabNativeCLI(CLIInterface):
        async def _handle_approval(self, tool_name, arguments, risk):
            print("\nVALIDATION REQUISE :", tool_name, "| risque :", risk, flush=True)
            print(_vx_json.dumps(arguments, ensure_ascii=False, indent=2), flush=True)
            return input("Autoriser cette action ? (oui/non, défaut non) : ").strip().lower() in {"oui", "o", "yes", "y"}
        async def _handle_question(self, question):
            print(question, flush=True)
            return input("Ta réponse : ")
        async def _handle_choices(self, question, options):
            print(question, flush=True)
            for i, option in enumerate(options, 1):
                print(f"{i}. {option}")
            answer = input("Ton choix : ").strip()
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return options[int(answer)-1]
            return answer
        async def _handle_event(self, event_type, payload):
            if event_type == "stream_start":
                print("\nVexCore réfléchit / génère…", flush=True)
            await super()._handle_event(event_type, payload)

    VEXCORE_WORKSPACE = _VX_Path(ROOT) / "vexcore_demo"
    VEXCORE_WORKSPACE.mkdir(exist_ok=True)
    config = ConfigManager(_repo / "config.json")
    config.data.update(active_profile="qwen3_coder_30b", fallback_profiles=[],
                       approval_mode="ask_all", workspace_dir=str(VEXCORE_WORKSPACE),
                       max_iterations=8)
    config.data["permissions"] = {"allow": [], "ask": [], "deny": ["write_file(.env*)", "edit_file(.env*)"]}
    config.data["hooks"] = {}
    def sync_profile():
        config.data["profiles"]["qwen3_coder_30b"].update(
            base_url=BASE_URL, model=ALIAS, context_window=CONTEXT,
            api_key="${VEXCORE_LLM_KEY}", temperature=0.0, fallback_tool_parsing=False)
        config.save()
    sync_profile()
    if globals().get("VEXCORE_CLI") is not None:
        await VEXCORE_CLI.engine.shutdown()
        await VEXCORE_CLI.engine.llm.client.close()
    VEXCORE_CLI = ColabNativeCLI(config)
    await VEXCORE_CLI.engine.initialize()
    await VEXCORE_CLI.engine.ensure_mcp_ready()
    registry = VEXCORE_CLI.engine.registry
    print("2/4 — Registre natif :", len(registry.list_tool_names()), "outils ;", len(discover_skills()), "skills.", flush=True)
    print(", ".join(registry.list_tool_names()), flush=True)

    # Mesure de la place nécessaire au prompt réel et aux schémas natifs.
    system = build_system_prompt(workspace_dir=config.workspace_dir,
        extensions=registry.loaded_extensions, tools_catalog=registry.get_tools_catalog(),
        fallback_tool_instructions=False, approval_mode="ask_all")
    schemas = registry.get_openai_schemas()
    messages = [{"role":"system","content":system},
                {"role":"user","content":"Crée un petit projet Python de démonstration."}]
    def count_tokens(content):
        r = HTTP.post(BASE_URL.removesuffix("/v1") + "/tokenize", headers=HEADERS,
                      json={"content":content, "add_special":True}, timeout=30)
        r.raise_for_status()
        return len(r.json()["tokens"])
    try:
        r = HTTP.post(BASE_URL.removesuffix("/v1") + "/apply-template", headers=HEADERS,
                      json={"messages":messages,"tools":schemas}, timeout=30)
        r.raise_for_status()
        prompt = r.json()["prompt"]
        if "parameters" not in prompt:
            raise ValueError("Le template ne semble pas inclure les schémas.")
        needed = count_tokens(prompt)
        print("Prompt complet mesuré :", needed, "tokens.")
    except Exception:
        needed = count_tokens(system + "\n" + _vx_json.dumps(schemas, ensure_ascii=False)) + 512
        print("Estimation prudente du prompt :", needed, "tokens.")
    reserve = 2500
    required = needed + reserve
    print(f"3/4 — Contexte : {CONTEXT} tokens, besoin initial estimé : {required}.", flush=True)
    if CONTEXT < required:
        target = max(8192, _vx_math.ceil(required / 2048) * 2048)
        previous = PROFILES[PROFILE_INDEX]
        print(f"Trop de schémas pour le contexte actuel. Pour conserver TOUS les outils, il faut relancer uniquement llama.cpp à {target} tokens. Aucun téléchargement des poids. Cela peut prendre plusieurs minutes.", flush=True)
        if input("Redémarrer seulement le serveur du modèle ? (oui/non) : ").strip().lower() not in {"oui","o","yes","y"}:
            print("Arrêt demandé : modèle d'origine conservé. Relance await vexcore_start() pour continuer.")
            return
        layers, _, batch, ubatch = previous
        # Deux profils larges, puis restauration du profil initial en cas d'échec.
        PROFILES = list(dict.fromkeys([(layers,target,batch,ubatch),
                                      (max(24,layers-6),target,batch,ubatch),previous]))
        RECOVERY_USED = False
        try:
            start_supervised(0)
        except Exception:
            print("Le contexte large a échoué. Tentative de restauration du profil initial.", flush=True)
            PROFILES = [previous]
            start_supervised(0)
        sync_profile()
        VEXCORE_CLI.engine.refresh_llm()
        if CONTEXT < required:
            print("Le GPU n'a pas pu fournir assez de contexte pour tous les outils. Le chat simple reste disponible. Le moteur complet n'est pas déclaré prêt.")
            return
    VEXCORE_CLI._colab_full_ready = True
    print("4/4 — VexCore natif initialisé. Outils chargés ; fonctionnement réel à tester.", flush=True)
    print("Workspace :", VEXCORE_WORKSPACE, "| Profil :", config.active_profile_name)
    print("Commandes : await vexcore('/tools'), await vexcore('/skills'), await vexcore('/status'), await vexcore('ta demande').")
    print("Pour une nouvelle discussion : await vexcore('/new'). Aucune action sensible sans ton accord.")

async def vexcore(message):
    """Un tour du vrai VexCore, événements CLI natifs et mémoire persistante."""
    cli = globals().get("VEXCORE_CLI")
    if not cli or not getattr(cli,"_colab_full_ready",False):
        raise RuntimeError("Lance d'abord await vexcore_start() jusqu'à l'étape 4/4.")
    ensure_server()
    if cli.config.active_profile.get("base_url") != BASE_URL or cli.config.active_profile.get("context_window") != CONTEXT:
        raise RuntimeError("Le profil serveur a changé ; relance await vexcore_start().")
    message = message.strip()
    if not message:
        return
    if message.startswith("/"):
        if message.split()[0] not in {"/tools","/skills","/status","/help","/usage","/new","/clear","/sessions","/versions","/tasks","/scope"}:
            print("Commande non proposée dans ce lanceur de test. Utilise les commandes affichées ou la CLI locale.")
            return
        await cli._handle_slash(message)
    else:
        await cli._run_turn_persisted(message)
