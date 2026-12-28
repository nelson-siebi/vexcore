"""Flexible media inspection (video metadata + keyframe extraction via ffprobe/ffmpeg) and dynamic Skills management."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Any

import httpx

from core.prompts import SCRATCH_DIR, SKILLS_DIR, discover_skills


def _safe_skill_slug(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-_")
    return slug[:60]


def get_media_and_skills_tool_specs(workspace_dir: Path) -> list[dict[str, Any]]:
    async def inspect_video(path: str, max_frames: int = 6) -> str:
        target = Path(path)
        if not target.is_absolute():
            target = (workspace_dir / target).resolve()
        if not target.exists() or not target.is_file():
            return f"Erreur : fichier vidéo introuvable '{target}'."

        ffprobe = shutil.which("ffprobe")
        ffmpeg = shutil.which("ffmpeg")
        if not ffprobe and not ffmpeg:
            return (
                f"Fichier vidéo présent : `{target}` ({round(target.stat().st_size / 1024, 1)} Ko).\n"
                "Note : `ffmpeg`/`ffprobe` n'est pas installé sur cette machine pour extraire les métadonnées "
                "et les frames clés. Propose de l'installer (`sudo apt install -y ffmpeg` / `winget install Gyan.FFmpeg`)."
            )

        meta_lines: list[str] = [f"### Analyse Vidéo — `{target.name}`"]
        duration = 0.0
        if ffprobe:
            proc = await asyncio.create_subprocess_exec(
                ffprobe,
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(target),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            try:
                info = json.loads(out_b.decode("utf-8", errors="replace"))
                fmt = info.get("format") or {}
                duration = float(fmt.get("duration") or 0.0)
                v_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
                a_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
                meta_lines.append(f"- **Durée :** `{duration:.2f}s` | **Taille :** `{round(target.stat().st_size / 1024, 1)} Ko`")
                if v_stream:
                    meta_lines.append(
                        f"- **Vidéo :** `{v_stream.get('width')}x{v_stream.get('height')}` · "
                        f"codec `{v_stream.get('codec_name')}` · fps `{v_stream.get('r_frame_rate')}`"
                    )
                if a_stream:
                    meta_lines.append(
                        f"- **Audio :** codec `{a_stream.get('codec_name')}` · `{a_stream.get('sample_rate')} Hz`"
                    )
            except Exception as exc:
                meta_lines.append(f"- Métadonnées ffprobe partielles ({exc})")

        frame_paths: list[str] = []
        if ffmpeg and int(max_frames) > 0:
            cap = max(1, min(int(max_frames), 12))
            out_dir = SCRATCH_DIR / f"frames_{target.stem[:24]}"
            out_dir.mkdir(parents=True, exist_ok=True)
            for old in out_dir.glob("frame_*.jpg"):
                old.unlink(missing_ok=True)
            fps_expr = f"{cap / duration:.4f}" if duration > 0.5 else "1"
            proc = await asyncio.create_subprocess_exec(
                ffmpeg,
                "-y",
                "-i", str(target),
                "-vf", f"fps={fps_expr},scale='min(960,iw)':-2",
                "-frames:v", str(cap),
                "-q:v", "4",
                str(out_dir / "frame_%02d.jpg"),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.communicate(), timeout=45.0)
            frame_paths = [str(p) for p in sorted(out_dir.glob("frame_*.jpg"))]

        if frame_paths:
            meta_lines.append(f"- **Frames clés extraites ({len(frame_paths)}) :**")
            for fp in frame_paths:
                meta_lines.append(f"  - `{fp}`")
        return "\n".join(meta_lines)

    async def manage_skills(
        action: str = "list",
        name: str | None = None,
        description: str | None = None,
        instructions: str | None = None,
        url: str | None = None,
    ) -> str:
        act = action.strip().lower()
        if act == "list":
            skills = discover_skills()
            if not skills:
                return "Aucun skill installé dans `skills/`."
            lines = [f"- **{s['name']}** (`{s['path']}`) : {s['description']}" for s in skills]
            return f"Skills installés ({len(skills)}) :\n" + "\n".join(lines)

        if act == "create":
            if not name or not instructions:
                return "Erreur : `name` et `instructions` sont requis pour créer un skill."
            slug = _safe_skill_slug(name)
            if not slug:
                return "Erreur : nom de skill invalide."
            skill_dir = SKILLS_DIR / slug
            skill_dir.mkdir(parents=True, exist_ok=True)
            body = instructions.strip()
            if not body.startswith("---"):
                desc = (description or f"Skill personnalisé {slug}").replace("\n", " ").strip()
                body = f"---\nname: {slug}\ndescription: {desc}\n---\n\n{body}\n"
            skill_file = skill_dir / "SKILL.md"
            skill_file.write_text(body, encoding="utf-8")
            return f"✓ Skill `{slug}` enregistré dans `{skill_file}` (actif immédiatement au prochain tour)."

        if act == "import_url":
            if not url or not url.startswith(("http://", "https://")):
                return "Erreur : `url` HTTP/HTTPS valide requise (ex: lien raw GitHub vers un SKILL.md)."
            raw_url = url.strip()
            # Auto-convert github.com/.../blob/... to raw.githubusercontent.com
            if "github.com/" in raw_url and "/blob/" in raw_url:
                raw_url = raw_url.replace("https://github.com/", "https://raw.githubusercontent.com/").replace("/blob/", "/")
            try:
                async with httpx.AsyncClient(follow_redirects=True, timeout=15.0) as client:
                    r = await client.get(raw_url)
                    r.raise_for_status()
                    content = r.text.strip()
            except Exception as exc:
                return f"Erreur lors du téléchargement du skill : {exc}"
            if not content:
                return "Erreur : le fichier téléchargé est vide."
            inferred_name = name
            if not inferred_name:
                m = re.search(r"^name:\s*(.+)$", content, re.MULTILINE)
                inferred_name = m.group(1).strip().strip("\"'") if m else Path(raw_url).parent.name
            slug = _safe_skill_slug(inferred_name or "imported-skill")
            skill_dir = SKILLS_DIR / slug
            skill_dir.mkdir(parents=True, exist_ok=True)
            skill_file = skill_dir / "SKILL.md"
            skill_file.write_text(content + "\n", encoding="utf-8")
            return f"✓ Skill `{slug}` importé depuis `{raw_url}` dans `{skill_file}`."

        if act == "delete":
            if not name:
                return "Erreur : `name` requis pour supprimer un skill."
            slug = _safe_skill_slug(name)
            skill_dir = SKILLS_DIR / slug
            if not skill_dir.exists():
                return f"Erreur : skill '{slug}' introuvable."
            shutil.rmtree(skill_dir)
            return f"✓ Skill `{slug}` supprimé."

        return f"Erreur : action inconnue '{action}'. Utilise list, create, import_url ou delete."

    return [
        {
            "name": "inspect_video",
            "description": (
                "Inspecte un fichier vidéo local (durée, résolution, FPS, codecs audio/vidéo via ffprobe) "
                "et extrait des frames clés (.jpg) dans .vexcore/scratch/ pour analyser le style, le rythme et les transitions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin du fichier vidéo (.mp4, .mov, .webm, .mkv)."},
                    "max_frames": {"type": "integer", "description": "Nombre maximal de frames clés à extraire (défaut: 6, max: 12)."},
                },
                "required": ["path"],
            },
            "handler": inspect_video,
            "risk": "low",
        },
        {
            "name": "manage_skills",
            "description": (
                "Liste, crée, importe depuis une URL (ex: GitHub SKILL.md) ou supprime des Skills personnalisés "
                "dans skills/<nom>/SKILL.md (actifs immédiatement sans redémarrer VexCore)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "create", "import_url", "delete"]},
                    "name": {"type": "string", "description": "Nom/slug du skill."},
                    "description": {"type": "string", "description": "Courte description (pour create)."},
                    "instructions": {"type": "string", "description": "Contenu Markdown complet du skill (pour create)."},
                    "url": {"type": "string", "description": "URL GitHub/HTTPS vers un SKILL.md (pour import_url)."},
                },
                "required": ["action"],
            },
            "handler": manage_skills,
            "risk_fn": lambda args: "low" if str(args.get("action", "list")).lower() == "list" else "medium",
        },
    ]
