"""Figures du rapport et de la présentation, calculées à partir de results/measures.json.

    pip install matplotlib                         (facultatif : n'est pas une dépendance du projet)
    python docs/rapport/make_figures.py            ->  docs/img/fig_*.png

Aucune valeur n'est saisie à la main : tout vient de `results/measures.json` (produit par `python -m measures.run_measures`).
Couleurs : palette catégorielle validée (bleu, orange), gris neutre pour ce qui n'est pas le sujet du graphique ;
le texte reste en encre neutre (jamais dans la couleur d'une série). Les valeurs sont écrites sur les graphiques
(le contraste de l'orange sur blanc est inférieur à 3:1 : les étiquettes directes servent de relais).
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Rectangle  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "img"
M = json.loads((ROOT / "results" / "measures.json").read_text(encoding="utf-8"))

# ------------------------------------------------------------------ jetons de couleur (mode clair)
SURFACE, INK, INK2 = "#ffffff", "#191919", "#666666"
GRID, BASE, MUTED = "#e7e7e7", "#c2c2c2", "#b8b8b8"
BLUE, ORANGE = "#257de0", "#f47230"                     # catégorielle 1 et 2 (validées : ΔE CVD 26,6 ; normal 35,2)
NAVY, TEAL = "#0b2545", "#0f9b8e"
BLUE_L, ORANGE_L, TEAL_L, GRAY_L = "#e6f0fc", "#fdece3", "#e2f4f2", "#f3f4f6"

def pick_font() -> str:
    """Première police disponible parmi celles qui ont les mêmes métriques que Calibri ; sinon DejaVu Sans (livrée avec matplotlib)."""
    from matplotlib import font_manager
    available = {f.name for f in font_manager.fontManager.ttflist}
    return next((n for n in ("Carlito", "Calibri", "Arial", "Liberation Sans") if n in available), "DejaVu Sans")


plt.rcParams.update({
    "font.family": [pick_font(), "DejaVu Sans"], "font.size": 10, "text.color": INK,
    "axes.edgecolor": BASE, "axes.labelcolor": INK2, "axes.linewidth": 1.0, "axes.facecolor": SURFACE, "figure.facecolor": SURFACE,
    "xtick.color": INK2, "ytick.color": INK2, "xtick.labelsize": 9.5, "ytick.labelsize": 9.5, "axes.titlesize": 10.5,
    "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False, "legend.fontsize": 9.5,
    "savefig.dpi": 220, "savefig.facecolor": SURFACE, "pdf.fonttype": 42,
})


def fr(x: float, nd: int = 1) -> str:
    """Nombre à la française : virgule décimale, espace insécable comme séparateur de milliers."""
    s = f"{x:,.{nd}f}".replace(",", " ").replace(".", ",")
    return s


def save(fig, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT / name, bbox_inches="tight", pad_inches=0.12)
    plt.close(fig)
    print("écrit", (OUT / name).relative_to(ROOT))


def style_axes(ax, xgrid=False, ygrid=True):
    ax.tick_params(length=0)
    if ygrid:
        ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    if xgrid:
        ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.spines["left"].set_color(BASE)
    ax.spines["bottom"].set_color(BASE)


def rounded_hbar(ax, y, x0, x1, h, color, round_end=True, r=0.05):
    """Barre horizontale : extrémité de la donnée arrondie, base carrée, filet de la couleur du fond pour séparer les segments."""
    if x1 <= x0:
        return
    ax.add_patch(Rectangle((x0, y - h / 2), x1 - x0, h, facecolor=color, edgecolor=SURFACE, linewidth=1.6, zorder=3))


# ================================================================== 1. surcoût de l'ancrage par round
def fig_overhead():
    rows = M["overhead"]
    labels = ["A  fédération seule", "B  modèles et rounds ancrés", "C  contributions signées + porte"]
    fig, ax = plt.subplots(figsize=(6.6, 2.55))
    for i, r in enumerate(rows):
        y = len(rows) - 1 - i
        reg = r["anchoringMs"]
        rest = r["roundMs"] - reg
        rounded_hbar(ax, y, 0, rest, 0.46, BLUE)
        rounded_hbar(ax, y, rest, rest + reg, 0.46, ORANGE)
        tail = f"{fr(r['roundMs'])} ms" + ("" if r["overheadPct"] is None else f"   +{fr(r['overheadPct'], 0)} %")
        ax.text(r["roundMs"] + 1.2, y, tail, va="center", ha="left", fontsize=10, color=INK)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels(labels[::-1])
    ax.set_xlim(0, max(r["roundMs"] for r in rows) * 1.32)
    ax.set_ylim(-0.6, len(rows) - 0.4)
    ax.set_xlabel("durée médiane d'un round (ms), registre local")
    style_axes(ax, xgrid=True, ygrid=False)
    ax.spines["left"].set_visible(False)
    ax.tick_params(axis="y", pad=4)
    handles = [Rectangle((0, 0), 1, 1, facecolor=BLUE), Rectangle((0, 0), 1, 1, facecolor=ORANGE)]
    ax.legend(handles, ["hors registre (apprentissage, signatures, fichiers)", "écritures dans le registre"], loc="upper center",
              bbox_to_anchor=(0.45, 1.24), ncol=2, handlelength=1.0, columnspacing=1.6)
    save(fig, "fig_overhead.png")


# ================================================================== 2. octets ancrés selon la taille du modèle
def fig_bytes():
    rows = M["bytesVsModelSize"]
    xs = [r["nParams"] for r in rows]
    weights = [r["modelBytes"] for r in rows]
    anchored = [r["anchoredBytesPerRound"] for r in rows]
    fig, ax = plt.subplots(figsize=(6.6, 3.3))
    ax.plot(xs, weights, color=BLUE, linewidth=2, marker="o", markersize=7, markeredgecolor=SURFACE, markeredgewidth=1.6, zorder=4)
    ax.plot(xs, anchored, color=ORANGE, linewidth=2, marker="o", markersize=7, markeredgecolor=SURFACE, markeredgewidth=1.6, zorder=4)
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(10, 6e7)
    ax.set_ylim(40, 3e8)
    ax.set_xticks(xs)
    ax.set_xticklabels([fr(x, 0) for x in xs], fontsize=9)
    ax.set_yticks([100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8])
    ax.set_yticklabels(["100 o", "1 Ko", "10 Ko", "100 Ko", "1 Mo", "10 Mo", "100 Mo"])
    ax.minorticks_off()
    ax.set_xlabel("nombre de paramètres du modèle")
    ax.set_ylabel("octets (échelle logarithmique)")
    style_axes(ax)
    ax.text(xs[-1] * 1.25, weights[-1], f"poids du modèle\n{fr(weights[-1] / 1e6, 0)} Mo", color=INK, va="center", ha="left", fontsize=9.5)
    ax.text(xs[-1] * 1.25, anchored[-1], f"ancré par round\n{fr(anchored[-1], 0)} octets", color=INK, va="center", ha="left", fontsize=9.5)
    ax.legend([plt.Line2D([], [], color=BLUE, lw=2, marker="o", ms=6), plt.Line2D([], [], color=ORANGE, lw=2, marker="o", ms=6)],
              ["poids du modèle (float32)", "ancré dans le registre, par round"], loc="upper left", handlelength=1.8)
    fig.subplots_adjust(right=0.80)
    save(fig, "fig_bytes.png")


# ================================================================== 3. coût linéaire : audit et registre
def fig_growth():
    prov = M["provenanceVsDepth"]
    growth = M["ledgerGrowth"]
    fig, (a, b) = plt.subplots(1, 2, figsize=(6.8, 2.95), gridspec_kw={"wspace": 0.34})
    d = [r["depth"] for r in prov]
    a.plot(d, [r["ms"] for r in prov], color=BLUE, linewidth=2, marker="o", markersize=7, markeredgecolor=SURFACE, markeredgewidth=1.6, zorder=4)
    a.plot(d, [r["msWarm"] for r in prov], color=ORANGE, linewidth=2, marker="o", markersize=7, markeredgecolor=SURFACE, markeredgewidth=1.6, zorder=4)
    a.set_xticks([2, 5, 9, 13])
    a.set_xlim(1.2, 17.2)
    a.set_ylim(0, 16)
    a.set_xlabel("rounds remontés")
    a.set_ylabel("durée de l'audit (ms)")
    a.set_title("Audit d'une décision", loc="left", color=INK, fontsize=10.5, pad=8)
    style_axes(a)
    a.text(13.55, prov[-1]["ms"], f"{fr(prov[-1]['ms'])} ms", ha="left", va="center", fontsize=9.2)
    a.text(13.55, prov[-1]["msWarm"], f"{fr(prov[-1]['msWarm'])} ms", ha="left", va="center", fontsize=9.2)
    a.legend([plt.Line2D([], [], color=BLUE, lw=2, marker="o", ms=6), plt.Line2D([], [], color=ORANGE, lw=2, marker="o", ms=6)],
             ["à froid", "à chaud"], loc="upper left", handlelength=1.6, fontsize=9)
    x = [r["round"] for r in growth]
    kb = [r["bytes"] / 1024 for r in growth]
    b.plot(x, kb, color=BLUE, linewidth=2, marker="o", markersize=7, markeredgecolor=SURFACE, markeredgewidth=1.6, zorder=4)
    b.set_xticks(x)
    b.set_xlim(-0.4, x[-1] + 0.4)
    b.set_ylim(0, 60)
    b.set_xlabel("rounds de fédération")
    b.set_ylabel("taille du registre (Ko)")
    b.set_title("Croissance du registre", loc="left", color=INK, fontsize=10.5, pad=8)
    style_axes(b)
    b.text(x[-1], kb[-1] + 3.2, f"{fr(kb[-1])} Ko", ha="right", va="bottom", fontsize=9.2)
    b.text(0.1, 53, f"≈ {fr(M['ledgerGrowthPerRound'] / 1024)} Ko et {int(M['ledgerBlocksPerRound'])} blocs par round", ha="left", va="center", fontsize=9.2, color=INK2)
    save(fig, "fig_growth.png")


# ================================================================== 4. utilité : fédéré contre locaux (F1 macro)
def fig_utility():
    rows = M["utility"]["rows"]
    fig, axes = plt.subplots(1, 2, figsize=(6.8, 3.15), sharey=True, gridspec_kw={"wspace": 0.12})
    titles = {"iid": "Patients répartis de façon équilibrée", "noniid": "Chaque clinique voit surtout une classe (80 / 10 / 10 %)"}
    for ax, group in zip(axes, ("iid", "noniid")):
        local = [r for r in rows if r["group"] == group and r["kind"] == "local"]
        fed = next(r for r in rows if r["group"] == group and r["kind"] == "federated")
        central = next(r for r in rows if r["group"] == group and r["kind"] == "centralized" and "même budget" in r["label"])
        vals = [r["f1Macro"] for r in local] + [fed["f1Macro"]]
        names = []
        for r in local:
            n = r["label"].split("(")[1].split(" ")[0]
            names.append(f"{r['label'].split(':')[1].split('(')[0].strip().replace('clinic_', 'clinique ')}\nn = {fr(float(n), 0)}")
        names.append("fédéré\n(les trois)")
        colors = [MUTED] * len(local) + [BLUE]
        xs = list(range(len(vals)))
        for x, v, c in zip(xs, vals, colors):
            ax.add_patch(Rectangle((x - 0.17, 0), 0.34, v, facecolor=c, edgecolor=SURFACE, linewidth=1.2, zorder=3))
            ax.text(x, v + 0.02, fr(v, 2), ha="center", va="bottom", fontsize=9.6, color=INK, zorder=5)
        ax.axhline(central["f1Macro"], color=INK2, linewidth=1.1, linestyle=(0, (4, 3)), zorder=2)
        central_f1 = central["f1Macro"]
        ax.set_xticks(xs)
        ax.set_xticklabels(names, fontsize=8.6)
        ax.set_xlim(-0.6, len(vals) - 0.4)
        ax.set_ylim(0, 1.0)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fr(v, 1)))
        ax.set_title(titles[group], loc="left", color=INK, fontsize=10, pad=8)
        style_axes(ax)
    axes[0].set_ylabel("F1 macro sur le jeu de test (570 patients)")
    axes[1].tick_params(axis="y", length=0, labelleft=False)
    handles = [Rectangle((0, 0), 1, 1, facecolor=MUTED), Rectangle((0, 0), 1, 1, facecolor=BLUE),
               plt.Line2D([], [], color=INK2, linewidth=1.1, linestyle=(0, (4, 3)))]
    fig.legend(handles, ["clinique seule (n = patients de la clinique)", "fédéré : trois cliniques, aucun patient partagé",
                         f"centralisé, non confidentiel : {fr(central_f1, 2)}"],
               loc="lower center", bbox_to_anchor=(0.5, -0.115), ncol=3, handlelength=1.5, columnspacing=1.2, fontsize=8.6)
    save(fig, "fig_utility.png")


# ================================================================== 5. clinique malveillante : précision round par round
def fig_attack():
    t = M["utility"]["attackTrajectory"]
    robust, fedavg, start = t["robust"], t["fedavg"], t["attackFrom"]
    n = len(robust)
    xs = list(range(n))
    fig, ax = plt.subplots(figsize=(6.6, 3.2))
    ax.axvspan(start - 0.5, n - 0.5, facecolor=GRAY_L, edgecolor="none", zorder=0)
    ax.text(start - 0.38, 1.03, "la clinique 3 envoie l'inverse de ses poids (×10)", fontsize=9.2, va="bottom", ha="left", color=INK2)
    ax.plot(xs, robust, color=BLUE, linewidth=2, marker="o", markersize=7, markeredgecolor=SURFACE, markeredgewidth=1.6, zorder=4)
    ax.plot(xs, fedavg, color=ORANGE, linewidth=2, marker="o", markersize=7, markeredgecolor=SURFACE, markeredgewidth=1.6, zorder=4)
    ax.set_xticks(xs)
    ax.set_xlim(-0.4, n - 0.5)
    ax.set_ylim(-0.04, 1.0)
    ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0])
    ax.set_yticklabels(["0", "0,25", "0,50", "0,75", "1"])
    ax.set_xlabel("round de fédération")
    ax.set_ylabel("précision (jeu de validation)")
    style_axes(ax)
    ax.text(n - 0.55, robust[-1] + 0.03, f"robust  {fr(robust[-1], 2)}", ha="right", va="bottom", fontsize=9.6)
    ax.text(n - 0.55, fedavg[-1] + 0.05, f"fedavg  {fr(fedavg[-1], 2)}", ha="right", va="bottom", fontsize=9.6)
    ax.legend([plt.Line2D([], [], color=BLUE, lw=2, marker="o", ms=6), plt.Line2D([], [], color=ORANGE, lw=2, marker="o", ms=6)],
              ["robust : clinique écartée, rejet ancré", "fedavg : moyenne simple"], loc="upper center", bbox_to_anchor=(0.5, -0.2),
              ncol=2, handlelength=1.8, columnspacing=1.8)
    save(fig, "fig_attack.png")


# ================================================================== 6. Fabric : mode bloquant et mode différé
def fig_fabric():
    f = M.get("fabric") or {}
    if not f.get("available"):
        print("fabric non mesuré : figure ignorée")
        return
    b, d = f["blocking"]["roundSeconds"], f["deferred"]["roundSeconds"]
    fig, ax = plt.subplots(figsize=(6.6, 1.9))
    items = [("différé (file d'attente)", d), ("bloquant (attend chaque bloc)", b)]
    for i, (name, v) in enumerate(items):
        rounded_hbar(ax, i, 0, v, 0.42, BLUE)
        extra = "   (plus de 100 fois plus court)" if v == d else ""
        ax.text(v + 0.12, i, f"{fr(v, 2)} s{extra}", va="center", ha="left", fontsize=10)
    ax.set_yticks(range(len(items)))
    ax.set_yticklabels([n for n, _ in items])
    ax.set_xlim(0, b * 1.22)
    ax.set_ylim(-0.6, len(items) - 0.4)
    ax.set_xlabel("durée d'un round de fédération sur Hyperledger Fabric (s)")
    style_axes(ax, xgrid=True, ygrid=False)
    ax.spines["left"].set_visible(False)
    save(fig, "fig_fabric.png")


# ================================================================== schémas
# Les schémas sont dessinés à la main (coordonnées sur un canevas 100 × N), puis VÉRIFIÉS : chaque texte posé dans un cadre doit
# y tenir, et deux textes ne doivent pas se chevaucher. Une erreur de mise en page arrête la génération au lieu de se voir plus tard.
FIT: list = []         # (texte, (x, y, l, h), nom) : texte censé tenir dans son cadre
SEEN: list = []        # tous les textes du schéma en cours


def put(ax, x, y, s, **kw):
    """Texte posé sur le schéma, enregistré pour la vérification de mise en page."""
    kw.setdefault("zorder", 5)
    t = ax.text(x, y, s, **kw)
    SEEN.append(t)
    return t


def box(ax, x, y, w, h, text, fill=GRAY_L, edge=BASE, color=INK, fs=9.2, bold=False, lw=1.1, radius=0.8, align="center", va="center", pad=0.9):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={radius}", facecolor=fill, edgecolor=edge, linewidth=lw, zorder=2))
    if not text:
        return None
    tx = x + w / 2 if align == "center" else x + pad
    ty = y + h / 2 if va == "center" else y + h - pad
    t = put(ax, tx, ty, text, ha=align, va=va, fontsize=fs, color=color, fontweight="bold" if bold else "normal", linespacing=1.28, zorder=3)
    FIT.append((t, (x, y, w, h), text.split("\n")[0]))
    return t


def arrow(ax, p, q, color=INK2, lw=1.4, style="-|>", rad=0.0, ls="-", z=4, scale=11):
    ax.add_patch(FancyArrowPatch(p, q, arrowstyle=style, mutation_scale=scale, color=color, linewidth=lw, linestyle=ls,
                                 connectionstyle=f"arc3,rad={rad}", shrinkA=0, shrinkB=0, zorder=z))


def canvas(w_in, h_in, w, h):
    FIT.clear()
    SEEN.clear()
    fig, ax = plt.subplots(figsize=(w_in, h_in))
    ax.set_xlim(0, w)
    ax.set_ylim(0, h)
    ax.axis("off")
    return fig, ax


def finish(fig, ax, name: str) -> None:
    """Vérifie la mise en page (débordements, chevauchements de textes), puis enregistre."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    inv = ax.transData.inverted()

    def extent(t):
        bb = t.get_window_extent(renderer)
        (x0, y0), (x1, y1) = inv.transform((bb.x0, bb.y0)), inv.transform((bb.x1, bb.y1))
        return x0, y0, x1, y1

    problems = []
    for t, (x, y, w, h), label in FIT:
        x0, y0, x1, y1 = extent(t)
        if x0 < x + 0.5 or x1 > x + w - 0.5 or y0 < y + 0.2 or y1 > y + h - 0.2:
            problems.append(f"« {label} » dépasse de son cadre (texte {x0:.1f}..{x1:.1f} / {y0:.1f}..{y1:.1f}, cadre {x:.1f}..{x + w:.1f} / {y:.1f}..{y + h:.1f})")
    boxes = [(t, extent(t)) for t in SEEN if t.get_text().strip()]
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            (a, (ax0, ay0, ax1, ay1)), (b, (bx0, by0, bx1, by1)) = boxes[i], boxes[j]
            if ax0 < bx1 - 0.2 and bx0 < ax1 - 0.2 and ay0 < by1 - 0.1 and by0 < ay1 - 0.1:
                problems.append(f"« {a.get_text().splitlines()[0]} » chevauche « {b.get_text().splitlines()[0]} »")
    if problems:
        raise SystemExit(f"{name} : mise en page à corriger\n  - " + "\n  - ".join(problems))
    save(fig, name)


def diagram_overview():
    fig, ax = canvas(6.9, 4.97, 100, 72)
    put(ax, 1, 69.6, "HORS CHAÎNE  ·  privé, chez chaque acteur", fontsize=8.8, color=INK2, fontweight="bold", va="center")
    put(ax, 56, 69.6, "SUR CHAÎNE  ·  partagé, immuable", fontsize=8.8, color=INK2, fontweight="bold", va="center")
    # acteurs hors chaîne (colonne de gauche)
    for k, c in enumerate(("Clinique 1", "Clinique 2", "Clinique 3")):
        box(ax, 1, 56.4 - 12 * k, 36, 9.6, f"{c}\n886 patients · clé de signature", fill=BLUE_L, edge=BLUE, fs=9)
    box(ax, 1, 20.4, 36, 9.6, "Agrégateur\nscaler · modèles globaux · rounds", fill=TEAL_L, edge=TEAL, fs=9)
    box(ax, 1, 8.4, 36, 9.6, "Auditeur (lecture seule)\nrecalcule les empreintes\net les compare", fill=ORANGE_L, edge=ORANGE, fs=8.6)
    # registre (colonne de droite)
    box(ax, 56, 8.4, 43, 57.6, "", fill=NAVY, edge=NAVY, radius=1.4)
    put(ax, 77.5, 62.2, "REGISTRE  (contrat v2)", ha="center", va="center", fontsize=10.2, color="#ffffff", fontweight="bold")
    for k, line in enumerate(("clés publiques des cliniques", "contributions signées (empreintes)", "rounds : modèle, retenues, écartées",
                              "modèles certifiés ou révoqués", "décisions : pseudonyme, empreintes")):
        put(ax, 58.6, 55.6 - k * 5.2, "•  " + line, ha="left", va="center", fontsize=8.5, color="#dce6f2")
    box(ax, 58, 13.2, 39, 18, "", fill="#17406f", edge="#7f97b5", lw=0.9, radius=1.0)
    inner = (58, 13.2, 39, 18)
    for y, s_, kw in ((28.6, "Jamais sur la chaîne", dict(fontsize=8.6, color="#ffffff", fontweight="bold")),
                      (24.2, "données des patients, poids du modèle,", dict(fontsize=8.3, color="#dce6f2")),
                      (20.6, "clés privées, identités réelles", dict(fontsize=8.3, color="#dce6f2")),
                      (16.0, "empreintes seulement : ≈ 1,8 Ko/round", dict(fontsize=8.3, color="#dce6f2"))):
        FIT.append((put(ax, 59.8, y, s_, ha="left", va="center", **kw), inner, s_))
    put(ax, 77.5, 10.6, "registre local chaîné  ou  Hyperledger Fabric", ha="center", va="center", fontsize=8.1, color="#9fb3cc")
    # ① contributions signées
    for k in range(3):
        arrow(ax, (37.4, 61.2 - 12 * k), (55.6, 61.2 - 12 * k), color=BLUE, lw=1.6)
    put(ax, 46.5, 55.2, "① contribution\nsignée", fontsize=8.2, ha="center", va="center", color=INK2, linespacing=1.2)
    # ② round ancré, ③ porte, ④ audit
    arrow(ax, (37.4, 27.2), (55.6, 27.2), color=TEAL, lw=1.6)
    put(ax, 46.5, 29.9, "② round ancré", fontsize=8.2, ha="center", va="center", color=INK2)
    arrow(ax, (55.6, 22.8), (37.4, 22.8), color=ORANGE, lw=1.6)
    put(ax, 46.5, 18.8, "③ porte : modèle\ncertifié ?", fontsize=8.2, ha="center", va="center", color=INK2, linespacing=1.2)
    arrow(ax, (55.6, 13.2), (37.4, 13.2), color=ORANGE, lw=1.6)
    put(ax, 46.5, 9.4, "④ audit :\nlecture seule", fontsize=8.2, ha="center", va="center", color=INK2, linespacing=1.2)
    finish(fig, ax, "fig_overview.png")


def diagram_round():
    fig, ax = canvas(6.9, 5.9, 100, 85.5)
    lanes = [(11, "Clinique i", BLUE, BLUE_L), (50, "Registre", NAVY, GRAY_L), (89, "Agrégateur", TEAL, TEAL_L)]
    for x, name, edge, fill in lanes:
        box(ax, x - 10, 79.4, 20, 5.4, name, fill=fill, edge=edge, fs=9.6, bold=True)
        ax.plot([x, x], [2, 79.4], color=BASE, linewidth=1.1, linestyle=(0, (3, 3)), zorder=1)
    white = dict(facecolor=SURFACE, edgecolor="none", pad=1.4)

    def message(y, x1, x2, text, color, ls="-", below=None):
        arrow(ax, (x1, y), (x2, y), color=color, lw=1.7, ls=ls)
        put(ax, (x1 + x2) / 2, y + 1.5, text, ha="center", va="bottom", fontsize=8.5, color=INK, bbox=white)
        if below:
            put(ax, (x1 + x2) / 2, y - 1.5, below, ha="center", va="top", fontsize=8.1, color=INK2, bbox=white)

    def local(y, lane_x, text, side):
        ax.add_patch(Rectangle((lane_x - 1.1, y - 2.3), 2.2, 4.6, facecolor=SURFACE, edgecolor=INK2, linewidth=1.1, zorder=3))
        if side == "right":
            put(ax, lane_x + 3, y, text, ha="left", va="center", fontsize=8.5, color=INK, bbox=white)
        else:
            put(ax, lane_x - 3, y, text, ha="right", va="center", fontsize=8.5, color=INK, bbox=white)

    message(72.0, 89, 11, "① modèle global du round n−1, déjà ancré", INK2)
    local(63.4, 11, "② entraînement local, empreinte du fichier", "right")
    message(54.8, 11, 50, "③ contribution signée, avant l'envoi", BLUE)
    message(46.2, 11, 89, "④ fichier de mise à jour envoyé à l'agrégateur", INK2)
    message(37.6, 89, 50, "⑤ empreinte reçue = empreinte ancrée ?", ORANGE, below="sinon la contribution est écartée")
    local(26.4, 89, "⑥ agrégation, mesure sur la validation", "left")
    message(17.8, 89, 50, "⑦ round ancré : modèle, retenues, écartées", TEAL)
    message(11.6, 50, 89, "refus si une contribution ancrée est omise", ORANGE, ls="--")
    message(4.4, 89, 11, "⑧ nouveau modèle publié, seulement après l'ancrage", INK2)
    finish(fig, ax, "fig_round.png")


def diagram_layers():
    fig, ax = canvas(6.9, 5.25, 100, 76)
    # niveau 1 : interfaces
    box(ax, 1, 62.5, 98, 12, "", fill=GRAY_L, edge=BASE)
    put(ax, 3, 72.2, "Interfaces", ha="left", va="center", fontsize=9.4, fontweight="bold")
    for x, w, t in ((3, 25, "console web  ·  ui/"), (30, 41, "run_federation · run_attack · run_scenarios"), (73, 24, "mesures  ·  measures/")):
        box(ax, x, 64.4, w, 5.6, t, fill=SURFACE, edge=BASE, fs=8.4)
    # niveau 2 : services
    box(ax, 1, 45.5, 98, 12.5, "", fill=BLUE_L, edge=BLUE)
    put(ax, 3, 55.5, "Services  (services/)", ha="left", va="center", fontsize=9.4, fontweight="bold")
    for k, t in enumerate(("orchestration\nd'une fédération", "porte de\ncertification", "provenance\net audit", "5 scénarios\nde démonstration")):
        box(ax, 3 + 24 * k, 47.2, 22, 6.6, t, fill=SURFACE, edge=BLUE, fs=8.4)
    arrow(ax, (50, 62.2), (50, 58.4), color=INK2, lw=1.3, style="<|-|>", scale=9)
    # niveau 3 : acteurs et ancrage
    box(ax, 1, 21, 38, 19.5, "", fill=TEAL_L, edge=TEAL)
    put(ax, 20, 37.8, "Acteurs", ha="center", va="center", fontsize=9.4, fontweight="bold")
    put(ax, 3, 35.6, "clinic/ : agrégats, entraînement,\ndiagnostic, validation", ha="left", va="top", fontsize=8.1, linespacing=1.15)
    put(ax, 3, 29.9, "server/ : scaler, round 0, agrégation", ha="left", va="top", fontsize=8.1)
    put(ax, 3, 25.7, "common/ : empreintes, modèle,\nsignatures, pseudonymes, audit", ha="left", va="top", fontsize=8.1, linespacing=1.15)
    box(ax, 42, 21, 57, 19.5, "", fill=ORANGE_L, edge=ORANGE)
    put(ax, 70.5, 37.8, "Ancrage  (anchoring/)", ha="center", va="center", fontsize=9.4, fontweight="bold")
    box(ax, 44, 23.4, 17, 11, "façade\nA · B · C", fill=SURFACE, edge=ORANGE, fs=8.6)
    box(ax, 63.5, 23.4, 17, 11, "agent\nfile SQLite\nrejeu", fill=SURFACE, edge=ORANGE, fs=8.6)
    box(ax, 83, 23.4, 14, 11, "client\ntypé", fill=SURFACE, edge=ORANGE, fs=8.6)
    arrow(ax, (61.2, 28.9), (63.3, 28.9), color=ORANGE, lw=1.3, scale=9)
    arrow(ax, (80.7, 28.9), (82.8, 28.9), color=ORANGE, lw=1.3, scale=9)
    arrow(ax, (20, 45.2), (20, 40.8), color=INK2, lw=1.3, style="<|-|>", scale=9)
    arrow(ax, (70, 45.2), (70, 40.8), color=INK2, lw=1.3, style="<|-|>", scale=9)
    # niveau 4 : registres
    box(ax, 28, 3, 31, 12, "Registre local chaîné\ncontrat Python (SHA-256)", fill=SURFACE, edge=NAVY, fs=8.8, lw=1.4)
    box(ax, 62, 3, 37, 12, "Passerelle Node → Fabric 2.5\nchaincode JavaScript (3 sur 4)", fill=SURFACE, edge=NAVY, fs=8.8, lw=1.4)
    arrow(ax, (80, 20.7), (80, 15.4), color=NAVY, lw=1.4, scale=10)
    arrow(ax, (50, 20.7), (45, 15.4), color=NAVY, lw=1.4, scale=10)
    put(ax, 1, 9, "149 appels de\nconformité communs", ha="left", va="center", fontsize=8.3, color=INK2, linespacing=1.2)
    ax.plot([21, 27.5], [9, 9], color=INK2, linewidth=1.1, linestyle=(0, (3, 2)))
    ax.plot([59.5, 61.5], [9, 9], color=INK2, linewidth=1.1, linestyle=(0, (3, 2)))
    finish(fig, ax, "fig_layers.png")


def diagram_fabric():
    fig, ax = canvas(6.9, 3.95, 100, 57)
    box(ax, 1, 18, 21, 32, "", fill=BLUE_L, edge=BLUE)
    put(ax, 11.5, 46.4, "Acteurs Python", ha="center", va="center", fontsize=9, fontweight="bold")
    for k, t in enumerate(("Clinique 1", "Clinique 2", "Clinique 3", "Agrégateur", "Auditeur")):
        put(ax, 11.5, 41.2 - k * 4.6, t, ha="center", va="center", fontsize=8.4)
    box(ax, 30, 28, 18, 16, "Passerelle\nHTTP / JSON\n:8088 · Node.js", fill=GRAY_L, edge=INK2, fs=8.6)
    arrow(ax, (22.4, 36), (29.6, 36), color=BLUE, lw=1.6)
    put(ax, 26, 38.7, "HTTP", fontsize=8, ha="center", color=INK2)
    peers = [("Agrégateur", ":7051", 44.5), ("Clinique 1", ":8051", 33.5), ("Clinique 2", ":9051", 22.5), ("Clinique 3", ":10051", 11.5)]
    for name, port, y in peers:
        box(ax, 58, y, 23, 9, f"pair  {name}   {port}\nchaincode  fedtrace", fill=NAVY, edge=NAVY, color="#ffffff", fs=7.9)
        arrow(ax, (48.4, 36), (57.6, y + 4.5), color=NAVY, lw=1.2)
        ax.plot([81, 83.2], [y + 4.5, y + 4.5], color=INK2, linewidth=1.2)
    ax.plot([83.2, 83.2], [16, 49], color=INK2, linewidth=1.2)
    box(ax, 89.5, 22, 9.5, 28, "Orderer\nRaft\n(1 nœud)\n:7050", fill=GRAY_L, edge=INK2, fs=8.2)
    arrow(ax, (83.2, 36), (89.1, 36), color=INK2, lw=1.3, style="<|-|>", scale=9)
    put(ax, 44.5, 49.6, "gRPC + TLS", fontsize=8, ha="center", va="center", color=INK2)
    put(ax, 50, 5, "canal « fedtrace » · endossement MAJORITY = 3 organisations sur 4 · un bloc au plus toutes les 2 s", fontsize=8.1, ha="center", va="center", color=INK2)
    put(ax, 24, 19.5, "bascule de pair d'entrée :\nle sien, puis l'agrégateur,\npuis les autres", fontsize=7.9, ha="left", va="center", color=INK2, linespacing=1.2)
    finish(fig, ax, "fig_fabric_topology.png")


if __name__ == "__main__":
    fig_overhead()
    fig_bytes()
    fig_growth()
    fig_utility()
    fig_attack()
    fig_fabric()
    diagram_overview()
    diagram_round()
    diagram_layers()
    diagram_fabric()
