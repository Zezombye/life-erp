"""Make color variants of the pfp (../pfp/default.png).

Usage:
    python make_pfp_variants.py [--colors purple lavender ...] [--methods hsv_set_hue color_blend ...] [--force]

Writes ../pfp/variants/<color>_<method>.png for each color/method pair, plus ../pfp/variants/<color>_comparison.png with every method
side by side with the original, and ../pfp/variants/all_<method>.png with every color side by side with the original.

Images whose inputs haven't changed since the last run are skipped (see cache_key()), unless --force is given.

Also writes pfp_variants.html (from pfp_variants_template.html), which runs the same methods in the browser with sliders, the colors as
presets, previews at Discord sizes and full resolution export.

The source pfp is near-monochrome blue (hue ~180-240°, mean ~214°). Each method recolors it towards the color's hex, then the color's
tone adjustment (OKLCH lightness curve + chroma scale) is applied on top, for colors like lavender that aren't just a different hue.
"""

import argparse
import base64
import dataclasses
import hashlib
import inspect
import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from PIL.PngImagePlugin import PngInfo

PFP_DIR = Path(__file__).resolve().parent.parent / "pfp"
SOURCE = PFP_DIR / "default.png"
OUTPUT_DIR = PFP_DIR / "variants"
HTML_TEMPLATE = Path(__file__).resolve().parent / "pfp_variants_template.html"
HTML_OUTPUT = Path(__file__).resolve().parent / "pfp_variants.html"


@dataclass
class Color:
    # A list of hexes (dark to light) makes a gradient, see color_target()
    hex: str | list[str]
    # Exponent applied to OKLCH lightness after the method: < 1 lightens, > 1 darkens. Black and white stay put, so contrast is kept.
    lightness: float = 1
    # Multiplier applied to OKLCH chroma after the method: < 1 desaturates, > 1 saturates.
    chroma: float = 1


# Ordered by hue, for the all_<method>.png sheets
COLORS = {
    "deep_blue": Color("#1d4ed8", lightness=1.5, chroma=0.85),
    "indigo": Color("#4f46e5", lightness=1.2, chroma=1.2),
    "violet": Color("#7c3aed", lightness=1.15, chroma=1.2),
    "lavender": Color("#9b5cf6", lightness=0.8, chroma=0.7),
    "purple": Color("#9d4edd"),
    "magenta": Color("#d946ef"),
    "salmon_pink": Color("#e476bc"),
    "pink": Color("#ec4899"),
    "crimson": Color("#be123c", lightness=1.6, chroma=1.2),
    "red": Color("#ef4444", lightness=1.4, chroma=1.2),
    "light_red": Color("#f87171", chroma=1.1),
    "coral": Color("#ff7f50", lightness=0.9),
    "orange": Color("#f97316", lightness=1.2, chroma=1.4),
    "gold": Color("#f59e0b", lightness=1.1, chroma=1.3),
    "yellow": Color("#facc15", lightness=0.7, chroma=1.3),
    "lime": Color("#84cc16", lightness=0.85),
    "green": Color("#22c55e", lightness=1.1),
    "mint": Color("#34d399", lightness=0.8, chroma=0.8),
    "teal": Color("#14b8a6", lightness=1.2),
    "silver": Color("#808080", chroma=0),
    "black": Color("#808080", lightness=2, chroma=0),
    # Phoenix: dark red shadows -> orange -> yellow highlights
    "fire": Color(["#7f1d1d", "#dc2626", "#f97316", "#fbbf24", "#fef08a"], chroma=0.9),
}

# How much of the original hue spread (cyan to blue, ~240-270° in OKLCH) oklch_compress/oklch_swap_depth keep around the target hue:
# 0 = every pixel exactly the target hue, 1 = plain rotation (cyan parts land back on blue).
HUE_SPREAD = 0.3

TILE_SIZE = 256
COLOR_SHEET_COLUMNS = 4
METHOD_SHEET_COLUMNS = 7


# ---------- Color space conversions (all arrays are float RGB in [0, 1], last axis = channels, hues in degrees) ----------

def hex_to_rgb(hex_color: str) -> np.ndarray:
    return np.array([int(hex_color[i:i + 2], 16) for i in (1, 3, 5)], dtype=float) / 255


def rgb_to_hsv(rgb: np.ndarray) -> np.ndarray:
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    maxc = rgb.max(-1)
    delta = maxc - rgb.min(-1)
    safe_delta = np.where(delta > 0, delta, 1)
    rc, gc, bc = (maxc - r) / safe_delta, (maxc - g) / safe_delta, (maxc - b) / safe_delta
    h = np.where(r == maxc, bc - gc, np.where(g == maxc, 2 + rc - bc, 4 + gc - rc))
    h = np.where(delta > 0, (h * 60) % 360, 0)
    s = np.where(maxc > 0, delta / np.where(maxc > 0, maxc, 1), 0)
    return np.stack([h, s, maxc], -1)


def hsv_to_rgb(hsv: np.ndarray) -> np.ndarray:
    h, s, v = hsv[..., 0] / 60, hsv[..., 1], hsv[..., 2]
    i = np.floor(h).astype(int) % 6
    f = h - np.floor(h)
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    r = np.choose(i, [v, q, p, p, t, v])
    g = np.choose(i, [t, v, v, q, p, p])
    b = np.choose(i, [p, p, t, v, v, q])
    return np.stack([r, g, b], -1)


# OKLab matrices from https://bottosson.github.io/posts/oklab/
RGB_TO_LMS = np.array([
    [0.4122214708, 0.5363325363, 0.0514459929],
    [0.2119034982, 0.6806995451, 0.1073969566],
    [0.0883024619, 0.2817188376, 0.6299787005],
])
LMS_TO_LAB = np.array([
    [0.2104542553, 0.7936177850, -0.0040720468],
    [1.9779984951, -2.4285922050, 0.4505937099],
    [0.0259040371, 0.7827717662, -0.8086757660],
])
LMS_TO_RGB = np.linalg.inv(RGB_TO_LMS)
LAB_TO_LMS = np.linalg.inv(LMS_TO_LAB)


def srgb_to_linear(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.maximum(c, 0) ** (1 / 2.4) - 0.055)


def rgb_to_oklab(rgb: np.ndarray) -> np.ndarray:
    return np.cbrt(srgb_to_linear(rgb) @ RGB_TO_LMS.T) @ LMS_TO_LAB.T


def oklab_to_rgb_unclipped(lab: np.ndarray) -> np.ndarray:
    return linear_to_srgb((lab @ LAB_TO_LMS.T) ** 3 @ LMS_TO_RGB.T)


def rgb_to_oklch(rgb: np.ndarray) -> np.ndarray:
    lab = rgb_to_oklab(rgb)
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    return np.stack([L, np.hypot(a, b), np.degrees(np.arctan2(b, a)) % 360], -1)


def oklch_to_rgb_unclipped(lch: np.ndarray) -> np.ndarray:
    L, C, h = lch[..., 0], lch[..., 1], np.radians(lch[..., 2])
    return oklab_to_rgb_unclipped(np.stack([L, C * np.cos(h), C * np.sin(h)], -1))


def in_gamut(rgb: np.ndarray) -> np.ndarray:
    return ((rgb >= -1e-6) & (rgb <= 1 + 1e-6)).all(-1)


def search_max_chroma(L: np.ndarray, h: np.ndarray) -> np.ndarray:
    """Highest OKLCH chroma that still fits in sRGB at this lightness and hue (binary search)."""
    lo, hi = np.zeros_like(L), np.full_like(L, 0.5)
    for _ in range(20):
        mid = (lo + hi) / 2
        ok = in_gamut(oklch_to_rgb_unclipped(np.stack([L, mid, h], -1)))
        lo, hi = np.where(ok, mid, lo), np.where(ok, hi, mid)
    return lo


# search_max_chroma over the whole image is slow (~1s per call), so it's precomputed on a lightness x hue grid
MAX_CHROMA_L_STEPS = 256
MAX_CHROMA_H_STEPS = 360
MAX_CHROMA_TABLE = search_max_chroma(*np.meshgrid(
    np.linspace(0, 1, MAX_CHROMA_L_STEPS + 1), np.linspace(0, 360, MAX_CHROMA_H_STEPS + 1), indexing="ij",
))


def max_chroma(L: np.ndarray, h: np.ndarray) -> np.ndarray:
    """search_max_chroma, bilinearly interpolated from MAX_CHROMA_TABLE."""
    l = np.clip(L, 0, 1) * MAX_CHROMA_L_STEPS
    hh = (h % 360) * MAX_CHROMA_H_STEPS / 360
    l0 = np.minimum(np.floor(l).astype(int), MAX_CHROMA_L_STEPS - 1)
    h0 = np.minimum(np.floor(hh).astype(int), MAX_CHROMA_H_STEPS - 1)
    fl, fh = l - l0, hh - h0
    t = MAX_CHROMA_TABLE
    return (t[l0, h0] * (1 - fl) * (1 - fh) + t[l0 + 1, h0] * fl * (1 - fh)
            + t[l0, h0 + 1] * (1 - fl) * fh + t[l0 + 1, h0 + 1] * fl * fh)


def oklch_to_rgb(lch: np.ndarray) -> np.ndarray:
    """Out-of-gamut colors get their chroma reduced until they fit in sRGB, keeping lightness and hue."""
    rgb = oklch_to_rgb_unclipped(lch)
    out = ~in_gamut(rgb)
    if out.any():
        sub = lch[out].copy()
        sub[:, 1] = np.minimum(sub[:, 1], max_chroma(sub[:, 0], sub[:, 2]))
        rgb[out] = oklch_to_rgb_unclipped(sub)
    return np.clip(rgb, 0, 1)


def mean_hue(hue: np.ndarray, weights: np.ndarray) -> float:
    """Weighted circular mean, so that eg. 350° and 10° average to 0° and not 180°."""
    rad = np.radians(hue)
    return float(np.degrees(np.arctan2((np.sin(rad) * weights).sum(), (np.cos(rad) * weights).sum())) % 360)


def set_hue_relative(lch: np.ndarray, hue: np.ndarray | float) -> np.ndarray:
    """Set the OKLCH hue, keeping lightness, and chroma relative to the sRGB gamut edge: a pixel at 80% of the most saturated blue
    possible at its lightness becomes 80% of the most saturated purple possible (absolute chroma looks greyish, since bright purples
    can't reach the chroma of bright cyans)."""
    source_max = max_chroma(lch[..., 0], lch[..., 2])
    relative = np.where(source_max > 0, lch[..., 1] / np.where(source_max > 0, source_max, 1), 0)
    lch = lch.copy()
    lch[..., 2] = hue
    lch[..., 1] = relative * max_chroma(lch[..., 0], lch[..., 2])
    return oklch_to_rgb(lch)


def compress_hue(lch: np.ndarray, target: np.ndarray) -> np.ndarray:
    """OKLCH hues moved onto the target hue, with their offset from the image mean hue scaled by HUE_SPREAD."""
    offset = (lch[..., 2] - mean_hue(lch[..., 2], lch[..., 1]) + 180) % 360 - 180
    return (rgb_to_oklch(target)[..., 2] + offset * HUE_SPREAD) % 360


def color_target(color: Color, rgb: np.ndarray) -> np.ndarray:
    """The target passed to the methods: an RGB color, or for gradients an RGB image where each pixel gets the gradient color at its
    lightness in the original. The stops are placed at evenly spaced lightness percentiles of the original, so each one covers the same
    area, and interpolated in OKLab."""
    if isinstance(color.hex, str):
        return hex_to_rgb(color.hex)
    L = rgb_to_oklch(rgb)[..., 0]
    stop_lightnesses = np.percentile(L, np.linspace(0, 100, len(color.hex)))
    stops = rgb_to_oklab(np.array([hex_to_rgb(h) for h in color.hex]))
    lab = np.stack([np.interp(L, stop_lightnesses, stops[:, i]) for i in range(3)], -1)
    return np.clip(oklab_to_rgb_unclipped(lab), 0, 1)


def adjust_tone(rgb: np.ndarray, color: Color) -> np.ndarray:
    if color.lightness == 1 and color.chroma == 1:
        return rgb
    lch = rgb_to_oklch(rgb)
    lch[..., 0] = np.clip(lch[..., 0], 0, 1) ** color.lightness
    lch[..., 1] *= color.chroma
    return oklch_to_rgb(lch)


def swap_red_green(rgb: np.ndarray) -> np.ndarray:
    """Blue (low R, mid G, high B) becomes a deep violet (mid R, low G, high B): G is much brighter than R, so moving the mid value
    from G to R darkens and saturates colored pixels, while whites (R = G) stay put. Cyan flips to magenta though."""
    return rgb[..., [1, 0, 2]]


# ---------- W3C compositing blend modes (https://www.w3.org/TR/compositing-1/#blendingnonseparable) ----------

def lum(c: np.ndarray) -> np.ndarray:
    return c @ np.array([0.3, 0.59, 0.11])


def clip_color(c: np.ndarray) -> np.ndarray:
    l = lum(c)[..., None]
    n = c.min(-1, keepdims=True)
    x = c.max(-1, keepdims=True)
    c = np.where(n < 0, l + (c - l) * l / np.where(n < 0, l - n, 1), c)
    return np.where(x > 1, l + (c - l) * (1 - l) / np.where(x > 1, x - l, 1), c)


def set_lum(c: np.ndarray, l: np.ndarray) -> np.ndarray:
    return clip_color(c + (l - lum(c))[..., None])


def sat(c: np.ndarray) -> np.ndarray:
    return c.max(-1) - c.min(-1)


def set_sat(c: np.ndarray, s: np.ndarray) -> np.ndarray:
    cmin = c.min(-1, keepdims=True)
    rng = c.max(-1, keepdims=True) - cmin
    return np.where(rng > 0, (c - cmin) * s[..., None] / np.where(rng > 0, rng, 1), 0)


# ---------- Methods: (rgb image, target rgb color or per-pixel rgb image) -> rgb image ----------

def hsv_set_hue(rgb: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Set every pixel's HSV hue to the target hue. Flattens the cyan/blue hue variation."""
    hsv = rgb_to_hsv(rgb)
    hsv[..., 0] = rgb_to_hsv(target)[..., 0]
    return hsv_to_rgb(hsv)


def oklch_set_hue(rgb: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Keep only each pixel's perceived lightness and saturation and set the hue to exactly the target hue: like converting to black and
    white (plus a saturation map) and recoloring that. See set_hue_relative."""
    return set_hue_relative(rgb_to_oklch(rgb), rgb_to_oklch(target)[..., 2])


def oklch_compress(rgb: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Like oklch_set_hue, but keeps HUE_SPREAD of the original's hue variation around the target hue."""
    lch = rgb_to_oklch(rgb)
    return set_hue_relative(lch, compress_hue(lch, target))


def oklch_swap_depth(rgb: np.ndarray, target: np.ndarray) -> np.ndarray:
    """OKLCH lightness + chroma from swap_red_green, with hues from oklch_compress instead of swap_red_green's cyan -> magenta flip."""
    lch = rgb_to_oklch(swap_red_green(rgb))
    lch[..., 2] = compress_hue(rgb_to_oklch(rgb), target)
    return oklch_to_rgb(lch)


def color_blend(rgb: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Solid target color layer in "Color" blend mode (Photoshop/CSS): hue + saturation of the target, luminosity of the image."""
    return set_lum(np.broadcast_to(target, rgb.shape), lum(rgb))


def hue_blend(rgb: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Solid target color layer in "Hue" blend mode (Photoshop/CSS): hue of the target, saturation + luminosity of the image."""
    return set_lum(set_sat(np.broadcast_to(target, rgb.shape), sat(rgb)), lum(rgb))


def gradient_map(rgb: np.ndarray, target: np.ndarray) -> np.ndarray:
    """Map each pixel's OKLab lightness onto a black -> target -> white gradient (target sits at its own lightness). Pure black and
    white -> target, the original's saturation is discarded."""
    L = rgb_to_oklch(rgb)[..., 0, None]
    target_l = rgb_to_oklch(target)[..., 0, None]
    return np.where(L <= target_l, target * L / target_l, target + (1 - target) * (L - target_l) / (1 - target_l))


METHODS = {f.__name__: f for f in [hsv_set_hue, oklch_set_hue, oklch_compress, oklch_swap_depth, color_blend, hue_blend, gradient_map]}

# PNG text chunk holding the cache_key() an image was generated with
CACHE_KEY_CHUNK = "make_pfp_variants_cache_key"


def shared_code() -> str:
    """This script's code minus the COLORS block, the methods and the functions that don't affect the images, ie. the code that every
    color/method pair depends on."""
    code = Path(__file__).read_text(encoding="utf-8")
    colors_block = re.search(r"^COLORS = \{\n.*?^\}\n", code, re.MULTILINE | re.DOTALL)
    if colors_block is None:
        raise ValueError("Could not find the COLORS block in the script, fix the regex")
    code = code.replace(colors_block.group(), "")
    for function in [*METHODS.values(), comparison_sheet, write_html]:
        function_code = inspect.getsource(function)
        if function_code not in code:
            raise ValueError(f"Could not find the code of {function.__name__} in the script")
        code = code.replace(function_code, "")
    return code


def cache_key(shared: str, method: str, color: Color, source: bytes) -> str:
    """Hash of everything an image depends on, so that changing a color or a method only regenerates that color or method's images
    (changing the shared code regenerates everything). Methods calling other methods aren't tracked."""
    return hashlib.sha256("\0".join([shared, inspect.getsource(METHODS[method]), repr(color)]).encode() + source).hexdigest()


def load_image(path: Path) -> Image.Image:
    # Copied and closed, as Windows can't overwrite a file that is still open
    with Image.open(path) as image:
        return image.copy()


def write_html() -> None:
    """Fills HTML_TEMPLATE with the source pfp (embedded, as browsers can't read the pixels of local files), the colors and the
    constants the JS port of the methods needs."""
    values = {
        "__PRESETS__": json.dumps({name: dataclasses.asdict(color) for name, color in COLORS.items()}),
        "__HUE_SPREAD__": json.dumps(HUE_SPREAD),
    }
    html = HTML_TEMPLATE.read_text(encoding="utf-8")
    for placeholder, value in values.items():
        if placeholder not in html:
            raise ValueError(f"{placeholder} not found in {HTML_TEMPLATE}")
        html = html.replace(placeholder, value)
    HTML_OUTPUT.write_text(html, encoding="utf-8")
    print(f"Wrote {HTML_OUTPUT}")


def comparison_sheet(tiles: list[tuple[str, Image.Image]], columns: int) -> Image.Image:
    font = ImageFont.load_default(size=20)
    label_height = 30
    columns = min(columns, len(tiles))
    rows = -(-len(tiles) // columns)
    sheet = Image.new("RGB", (columns * TILE_SIZE, rows * (TILE_SIZE + label_height)), "#202020")
    draw = ImageDraw.Draw(sheet)
    for i, (label, image) in enumerate(tiles):
        x, y = (i % columns) * TILE_SIZE, (i // columns) * (TILE_SIZE + label_height)
        tile = image.resize((TILE_SIZE, TILE_SIZE), Image.Resampling.LANCZOS)
        sheet.paste(tile, (x, y), tile)
        draw.text((x + TILE_SIZE / 2, y + TILE_SIZE + label_height / 2), label, fill="#dddddd", font=font, anchor="mm")
    return sheet


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--colors", nargs="+", choices=COLORS, default=list(COLORS), help="colors to generate (default: all)")
    parser.add_argument("--methods", nargs="+", choices=METHODS, default=list(METHODS), help="methods to use (default: all)")
    parser.add_argument("--force", action="store_true", help="regenerate images even if their inputs haven't changed")
    args = parser.parse_args()

    source_bytes = SOURCE.read_bytes()
    source = Image.open(SOURCE).convert("RGBA")
    pixels = np.asarray(source).astype(float) / 255
    rgb, alpha = pixels[..., :3], pixels[..., 3:]
    OUTPUT_DIR.mkdir(exist_ok=True)
    shared = shared_code()

    changed_colors, changed_methods = set(), set()
    for color_name in args.colors:
        color = COLORS[color_name]
        target = None
        for method in args.methods:
            path = OUTPUT_DIR / f"{color_name}_{method}.png"
            key = cache_key(shared, method, color, source_bytes)
            if not args.force and path.exists():
                with Image.open(path) as existing:
                    if existing.text.get(CACHE_KEY_CHUNK) == key:
                        continue
            if target is None:
                target = color_target(color, rgb)
            recolored = adjust_tone(np.clip(METHODS[method](rgb, target), 0, 1), color)
            image = Image.fromarray(np.round(np.concatenate([recolored, alpha], -1) * 255).astype(np.uint8), "RGBA")
            png_info = PngInfo()
            png_info.add_text(CACHE_KEY_CHUNK, key)
            image.save(path, pnginfo=png_info)
            print(f"Wrote {path}")
            changed_colors.add(color_name)
            changed_methods.add(method)

    # Sheets are built from the files on disk, so that a run with only some --colors/--methods doesn't drop the others from them
    def save_sheet(names: list[tuple[str, Path]], columns: int, sheet_name: str) -> None:
        tiles = [("original", source)] + [(name, load_image(path)) for name, path in names if path.exists()]
        path = OUTPUT_DIR / f"{sheet_name}.png"
        comparison_sheet(tiles, columns).save(path)
        print(f"Wrote {path}")

    for color_name in COLORS:
        if color_name in changed_colors or not (OUTPUT_DIR / f"{color_name}_comparison.png").exists():
            save_sheet([(m, OUTPUT_DIR / f"{color_name}_{m}.png") for m in METHODS], COLOR_SHEET_COLUMNS, f"{color_name}_comparison")
    for method in METHODS:
        if method in changed_methods or not (OUTPUT_DIR / f"all_{method}.png").exists():
            save_sheet([(c, OUTPUT_DIR / f"{c}_{method}.png") for c in COLORS], METHOD_SHEET_COLUMNS, f"all_{method}")
    write_html()


if __name__ == "__main__":
    main()
