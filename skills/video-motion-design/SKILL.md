---
name: video-motion-design
description: Méthodologie flexible et adaptative pour analyser une vidéo de référence et concevoir/rendre une vidéo motion design, promo produit ou animation en choisissant librement le meilleur moteur selon le besoin de l'utilisateur.
---
# Skill : Vidéo & Motion Design Adaptatif

Ce skill est **volontairement ouvert et flexible** : tu décides librement de la meilleure chaîne technique selon l'objectif de l'utilisateur, les outils installés sur la machine et le rendu recherché.

## 1. Comprendre la référence & l'intention
- Si l'utilisateur fournit une vidéo de référence (`.mp4`, `.mov`, `.webm`), appelle d'abord `inspect_video(path=..., max_frames=6)` pour récupérer la durée, le ratio (16:9, 9:16, 1:1), le FPS, la piste audio et les frames clés.
- Identifie le style (rythme des coupes, palette, typographie, transitions, effets 2D/3D, voix-off/musique) et clarifie brièvement avec `ask_choices` uniquement si un choix créatif majeur (format 9:16 vs 16:9, durée, assets produit) est ambigu.

## 2. Choisir librement le moteur le plus adapté
Ne te limite jamais à un seul outil — choisis le plus pertinent selon le cas :
- **Motion design produit / SaaS / UI animée (60 fps propre) :** **Remotion** (React/TypeScript → MP4), ou scène HTML/CSS/GSAP/Canvas capturée et encodée en MP4 via **Playwright + FFmpeg**.
- **Animations techniques, schémas, data-viz ou maths :** **Manim** (Python) ou **SVG/Canvas + FFmpeg**.
- **Montage rapide, habillage texte, sous-titres dynamiques, transitions, recadrage TikTok/Reels :** **FFmpeg** / **MoviePy** (Python).
- **Scènes 3D ou génération vidéo IA :** **Blender** en mode headless (`blender -b --python ...`), **Three.js**, ou un serveur **MCP / API vidéo** configuré par l'utilisateur.

## 3. Production & Vérification
- Travaille proprement dans le Workspace (ou `.vexcore/scratch/` pour les frames temporaires) et exporte le rendu final `.mp4` dans `.vexcore/artifacts/` (ou le dossier demandé).
- Vérifie toujours le fichier généré avec `inspect_video` (durée, résolution, absence de frames noires/corrompues) avant de le livrer à l'utilisateur.
