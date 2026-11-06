"""Organize wallpapers into tier subdirectories.

Usage:
    python organize_wallpapers.py --generate [--output wallpapers.html]
        Generate an HTML page to vote S/A/B/C/D/F on every wallpaper in WALLPAPER_DIR (top level only).
        Votes are stored in the browser's localStorage and exported to a JSON file from the page.

    python organize_wallpapers.py --tiers wallpaper_tiers.json
        Move each voted wallpaper into the "<tier> tier" subdirectory of WALLPAPER_DIR.
		
S: kinda shit I'd hang at home. Extremely good. Makes you want to stare at it endlessly
A: very good art
B: Good art, most of the wallpapers will be here, more of "averagely good"
C: Meh art (obvious videogame screenshots go here), only good as filler
D: Close to being deleted
F: Marked for deletion, either low res or ugly. Do not use
"""

import argparse
import datetime
import json
import shutil
from pathlib import Path

WALLPAPER_DIR = Path(r"D:\mega\wallpapers")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".jfif"}
TIERS = ["S", "A", "B", "C", "D", "F"]

HTML_TEMPLATE = r"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Wallpaper tiers</title>
<style>
  * { box-sizing: border-box; }
  html, body { margin: 0; height: 100%; background: #111; color: #ddd; font-family: sans-serif; }
  body { display: flex; flex-direction: column; }
  #view { flex: 1; position: relative; overflow: hidden; display: flex; align-items: center; justify-content: center; }
  #view img { max-width: 100%; max-height: 100%; object-fit: contain; cursor: zoom-in; }
  #view.zoomed { display: block; }
  #view.zoomed img { max-width: none; max-height: none; position: absolute; left: 0; top: 0; cursor: zoom-out; }
  #done { display: none; text-align: center; }
  #done button { font-size: 20px; padding: 10px 24px; }
  #bar { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 8px 12px; background: #222; border-top: 1px solid #333; }
  #info { flex: 1; display: flex; gap: 16px; overflow: hidden; white-space: nowrap; }
  #name { overflow: hidden; text-overflow: ellipsis; }
  #res, #date, #progress { color: #999; }
  button { background: #333; color: #ddd; border: 1px solid #555; border-radius: 4px; padding: 6px 12px; cursor: pointer; font-size: 14px; }
  button:hover { background: #444; }
  .tier { font-weight: bold; min-width: 36px; }
  .tier.voted { outline: 2px solid #fff; }
  .tier[data-tier=S] { color: #ff7f7f; } .tier[data-tier=A] { color: #ffbf7f; } .tier[data-tier=B] { color: #ffdf7f; }
  .tier[data-tier=C] { color: #ffff7f; } .tier[data-tier=D] { color: #bfff7f; } .tier[data-tier=F] { color: #7fbfff; }
</style>
</head>
<body>
<div id="view">
  <img id="img" alt="">
  <div id="done"><p>All wallpapers reviewed.</p><button id="export-end">Export JSON</button></div>
</div>
<div id="bar">
  <div id="info"><span id="res"></span><span id="name"></span><span id="date"></span><span id="progress"></span></div>
  <div style="flex: 1; justify-content: center; display: flex; gap: 12px;">
	  <div id="tiers"></div>
	  <button id="prev">&larr; Prev</button>
	  <button id="next">Next &rarr;</button>
	</div>
	<div style="flex: 1; justify-content: end; display: flex;">
  <button id="export">Export JSON</button>
  </div>
</div>
<script>
const WALLPAPERS = __WALLPAPERS__;
const TIERS = __TIERS__;
const STORAGE_KEY = "wallpaper_tiers";

const view = document.getElementById("view");
const img = document.getElementById("img");
const done = document.getElementById("done");
let votes = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
let index = 0;
let zoomed = false;
let lastMouse = null;

const tiersDiv = document.getElementById("tiers");
for (const tier of TIERS) {
  const b = document.createElement("button");
  b.className = "tier";
  b.dataset.tier = tier;
  b.textContent = tier;
  b.onclick = () => vote(tier);
  tiersDiv.appendChild(b);
}

function show(i) {
  index = Math.max(0, Math.min(i, WALLPAPERS.length));
  setZoom(false);
  const atEnd = index === WALLPAPERS.length;
  img.style.display = atEnd ? "none" : "";
  done.style.display = atEnd ? "block" : "none";
  const voted = WALLPAPERS.filter(w => votes[w.name]).length;
  document.getElementById("progress").textContent = `${Math.min(index + 1, WALLPAPERS.length)}/${WALLPAPERS.length} (${voted} voted)`;
  if (atEnd) {
    document.getElementById("res").textContent = "";
    document.getElementById("name").textContent = "";
    document.getElementById("date").textContent = "";
    updateTierButtons(null);
    return;
  }
  const w = WALLPAPERS[index];
  //document.getElementById("res").textContent = "…";
  img.onload = () => { document.getElementById("res").textContent = `${img.naturalWidth}×${img.naturalHeight}`; };
  img.onerror = () => { document.getElementById("res").textContent = "LOAD ERROR"; };
  img.src = w.uri;
  document.getElementById("name").textContent = w.name;
  document.getElementById("name").title = w.name;
  document.getElementById("date").textContent = w.date;
  updateTierButtons(votes[w.name]);
  if (index + 1 < WALLPAPERS.length) new Image().src = WALLPAPERS[index + 1].uri;
}

function updateTierButtons(current) {
  for (const b of tiersDiv.children) b.classList.toggle("voted", b.dataset.tier === current);
}

function vote(tier) {
  if (index >= WALLPAPERS.length) return;
  votes[WALLPAPERS[index].name] = tier;
  localStorage.setItem(STORAGE_KEY, JSON.stringify(votes));
  show(index + 1);
}

function setZoom(z) {
  zoomed = z;
  view.classList.toggle("zoomed", z);
  if (z) pan();
  else { img.style.left = ""; img.style.top = ""; }
}

// Map mouse position over the view to image offset, so the mouse at an edge shows that edge of the image.
// Axes where the image is smaller than the view are centered.
function pan() {
  const vw = view.clientWidth, vh = view.clientHeight;
  const iw = img.naturalWidth, ih = img.naturalHeight;
  const mx = lastMouse ? lastMouse.x : vw / 2, my = lastMouse ? lastMouse.y : vh / 2;
  const x = iw > vw ? (vw - iw) * (mx / vw) : (vw - iw) / 2;
  const y = ih > vh ? (vh - ih) * (my / vh) : (vh - ih) / 2;
  img.style.left = x + "px";
  img.style.top = y + "px";
}

img.onclick = () => setZoom(!zoomed);
view.addEventListener("mousemove", e => {
  const r = view.getBoundingClientRect();
  lastMouse = { x: e.clientX - r.left, y: e.clientY - r.top };
  if (zoomed) pan();
});
window.addEventListener("resize", () => { if (zoomed) pan(); });

function exportJson() {
  const data = {};
  for (const w of WALLPAPERS) if (votes[w.name]) data[w.name] = votes[w.name];
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "wallpaper_tiers.json";
  a.click();
  URL.revokeObjectURL(a.href);
}

document.getElementById("prev").onclick = () => show(index - 1);
document.getElementById("next").onclick = () => show(index + 1);
document.getElementById("export").onclick = exportJson;
document.getElementById("export-end").onclick = exportJson;

document.addEventListener("keydown", e => {
  if (e.ctrlKey || e.altKey || e.metaKey) return;
  const key = e.key.toUpperCase();
  if (TIERS.includes(key)) vote(key);
  else if (e.key === "ArrowLeft") show(index - 1);
  else if (e.key === "ArrowRight") show(index + 1);
  else if (e.key === " ") { e.preventDefault(); if (index < WALLPAPERS.length) setZoom(!zoomed); }
});

// Resume at first unvoted wallpaper
const firstUnvoted = WALLPAPERS.findIndex(w => !votes[w.name]);
show(firstUnvoted === -1 ? WALLPAPERS.length : firstUnvoted);
</script>
</body>
</html>
"""


def creation_time(path: Path) -> float:
    st = path.stat()
    # st_birthtime is the real creation time (Windows on Python 3.12+, macOS); st_ctime is creation time on older Windows Pythons
    return getattr(st, "st_birthtime", st.st_ctime)


def list_wallpapers() -> list[Path]:
    files = [p for p in WALLPAPER_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS]
    return sorted(files, key=creation_time)


def generate(output: Path) -> None:
    wallpapers = [
        {
            "name": p.name,
            "uri": p.resolve().as_uri(),
            "date": datetime.datetime.fromtimestamp(creation_time(p)).strftime("%Y-%m-%d %H:%M"),
        }
        for p in list_wallpapers()
    ]
    # Escape "</" so a filename can't close the <script> tag
    html = (
        HTML_TEMPLATE
        .replace("__WALLPAPERS__", json.dumps(wallpapers).replace("</", "<\\/"))
        .replace("__TIERS__", json.dumps(TIERS))
    )
    output.write_text(html, encoding="utf-8")
    print(f"Generated {output.resolve()} with {len(wallpapers)} wallpapers")


def apply_tiers(tiers_file: Path) -> None:
    votes: dict[str, str] = json.loads(tiers_file.read_text(encoding="utf-8"))

    # Validate everything before moving anything
    moves = []
    for name, tier in votes.items():
        if tier not in TIERS:
            raise ValueError(f"Invalid tier {tier!r} for {name!r}")
        src = WALLPAPER_DIR / name
        if not src.is_file():
            raise FileNotFoundError(f"Wallpaper not found: {src}")
        dst = WALLPAPER_DIR / f"{tier} tier" / name
        if dst.exists():
            raise FileExistsError(f"Destination already exists: {dst}")
        moves.append((src, dst))

    for src, dst in moves:
        dst.parent.mkdir(exist_ok=True)
        shutil.move(src, dst)
        print(f"{src.name} -> {dst.parent.name}")
    print(f"Moved {len(moves)} wallpapers")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--generate", action="store_true", help="generate the voting HTML page")
    group.add_argument("--tiers", type=Path, metavar="JSON", help="move wallpapers into tier subdirs according to the exported JSON")
    parser.add_argument("--output", type=Path, default=Path("wallpapers.html"), help="HTML output path for --generate (default: wallpapers.html)")
    args = parser.parse_args()

    if args.generate:
        generate(args.output)
    else:
        apply_tiers(args.tiers)


if __name__ == "__main__":
    main()
