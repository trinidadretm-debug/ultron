"""Genera el logo de ULTRON, el icono (.ico) y los banners del instalador NSIS.

    python installer/make_assets.py

Salida:
    assets/utron_logo.png   1024×1024 con transparencia
    assets/utron.ico        icono multi-tamaño (16-256) para Ultron.exe, accesos directos e instalador
    installer/welcome.bmp   164×314  panel lateral de bienvenida / final
    installer/header.bmp    150×57   cabecera de las páginas
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
INST = ROOT / "installer"
# Paleta ámbar / naranja incandescente
CYAN = (255, 104, 0)          # color principal (nombre histórico)
HOT = (255, 186, 105)          # reflejos casi blancos
DIM = (170, 70, 0)
DIMMER = (120, 45, 0)
FONT_DISPLAY = "C:/Windows/Fonts/Orbitron-Bold.ttf"
FONT_MONO = "C:/Windows/Fonts/consola.ttf"
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").exists() else "1.0.0"


def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.truetype("C:/Windows/Fonts/bahnschrift.ttf", size)


def _add(a: Image.Image, b: Image.Image) -> Image.Image:
    """Composición aditiva (como 'lighter' del canvas del HUD)."""
    return ImageChops.add(a, b)


def draw_emblem(size: int, bold: float = 1.0, background: bool = True) -> Image.Image:
    """Emblema: anillos de precisión, hexagrama, núcleo con pupila y destellos (RGBA)."""
    S = size * 4                       # supersampling
    c = S / 2
    lines = Image.new("RGB", (S, S), (0, 0, 0))
    d = ImageDraw.Draw(lines)
    w = lambda px: max(1, int(px * S / 1024 * bold))

    def ring(r, width, col=CYAN):
        d.ellipse([c - r, c - r, c + r, c + r], outline=col, width=width)

    R = S * 0.44
    ring(R, w(10))
    ring(R * 0.90, w(4), DIM)
    # graduación
    for i in range(72):
        a = i / 72 * math.tau
        l = R * (0.07 if i % 6 == 0 else 0.03)
        r0 = R * 0.90
        d.line([(c + math.cos(a) * r0, c + math.sin(a) * r0), (c + math.cos(a) * (r0 - l), c + math.sin(a) * (r0 - l))],
               fill=CYAN if i % 6 == 0 else DIMMER, width=w(5 if i % 6 == 0 else 3))
    # arcos internos
    r_arc = R * 0.72
    for i in range(3):
        a0 = i * 120 - 90
        d.arc([c - r_arc, c - r_arc, c + r_arc, c + r_arc], a0 + 15, a0 + 75, fill=CYAN, width=w(14))
    # hexagrama
    rh = R * 0.66
    for s in range(2):
        pts = [(c + math.cos(-math.pi / 2 + s * math.pi + k * math.tau / 3) * rh,
                c + math.sin(-math.pi / 2 + s * math.pi + k * math.tau / 3) * rh) for k in range(3)]
        d.line(pts + [pts[0]], fill=HOT, width=w(12), joint="curve")
    # anillo interior del núcleo
    ring(R * 0.30, w(6))

    # brillo
    glow = lines.filter(ImageFilter.GaussianBlur(S * 0.012)).point(lambda v: min(255, int(v * 1.25)))
    img = _add(lines, glow)

    # núcleo energético
    core = Image.new("RGB", (S, S), (0, 0, 0))
    cd = ImageDraw.Draw(core)
    rc = R * 0.24
    for k in range(40, 0, -1):
        t = k / 40
        r = rc * t
        col = (255, int(130 + 115 * (1 - t)), int(230 * (1 - t) ** 1.6))
        alpha = (1 - t) ** 0.8
        cd.ellipse([c - r, c - r, c + r, c + r], fill=tuple(int(v * alpha) for v in col))
    core = core.filter(ImageFilter.GaussianBlur(S * 0.01))
    img = _add(img, core)
    big_glow = core.filter(ImageFilter.GaussianBlur(S * 0.05))
    img = _add(img, big_glow)

    # destellos de 4 puntas en los ejes cardinales
    fl = Image.new("RGB", (S, S), (0, 0, 0))
    fd = ImageDraw.Draw(fl)
    for ang in (0, 90, 180, 270):
        x = c + math.cos(math.radians(ang)) * R
        y = c + math.sin(math.radians(ang)) * R
        L, t_ = S * 0.05, S * 0.006
        fd.polygon([(x - L, y), (x, y - t_), (x + L, y), (x, y + t_)], fill=HOT)
        fd.polygon([(x, y - L), (x + t_, y), (x, y + L), (x - t_, y)], fill=HOT)
        fd.ellipse([x - t_ * 2.5, y - t_ * 2.5, x + t_ * 2.5, y + t_ * 2.5], fill=(255, 245, 220))
    img = _add(img, fl.filter(ImageFilter.GaussianBlur(S * 0.002)))
    img = _add(img, fl.filter(ImageFilter.GaussianBlur(S * 0.012)))

    # pupila oscura + retícula
    d2 = ImageDraw.Draw(img)
    rp = R * 0.085
    d2.ellipse([c - rp, c - rp, c + rp, c + rp], fill=(14, 5, 0), outline=CYAN, width=w(6))
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        d2.line([(c + dx * rp * 1.4, c + dy * rp * 1.4), (c + dx * rp * 2.1, c + dy * rp * 2.1)], fill=CYAN, width=w(5))
    d2.ellipse([c - w(6), c - w(6), c + w(6), c + w(6)], fill=CYAN)

    img = img.resize((size, size), Image.LANCZOS)
    # máscara circular: disco negro abisal bajo el emblema
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse([c - S * 0.485, c - S * 0.485, c + S * 0.485, c + S * 0.485], fill=255)
    mask = mask.resize((size, size), Image.LANCZOS)
    rgba = img.convert("RGBA")
    if background:
        base = Image.new("RGBA", (size, size), (10, 4, 0, 255))
        base.putalpha(mask)
        lum = img.convert("L").point(lambda v: min(255, v * 3))
        top = rgba.copy()
        top.putalpha(ImageChops.multiply(lum, mask))
        return Image.alpha_composite(base, top)
    rgba.putalpha(img.convert("L").point(lambda v: min(255, v * 3)))
    return rgba


def text_glow(canvas: Image.Image, xy, text: str, font, fill=CYAN, glow_radius=4, anchor="la"):
    layer = Image.new("RGB", canvas.size, (0, 0, 0))
    ImageDraw.Draw(layer).text(xy, text, font=font, fill=fill, anchor=anchor)
    canvas.paste(_add(canvas.convert("RGB"), layer.filter(ImageFilter.GaussianBlur(glow_radius))))
    canvas.paste(_add(canvas.convert("RGB"), layer))


def corner_brackets(img: Image.Image, inset=6, length=14, col=CYAN, width=2):
    d = ImageDraw.Draw(img)
    W, H = img.size
    for (x, y, sx, sy) in ((inset, inset, 1, 1), (W - inset - 1, inset, -1, 1), (inset, H - inset - 1, 1, -1), (W - inset - 1, H - inset - 1, -1, -1)):
        d.line([(x, y), (x + sx * length, y)], fill=col, width=width)
        d.line([(x, y), (x, y + sy * length)], fill=col, width=width)


def grid(img: Image.Image, step=12, col=(34, 12, 0)):
    d = ImageDraw.Draw(img)
    W, H = img.size
    for x in range(0, W, step):
        d.line([(x, 0), (x, H)], fill=col)
    for y in range(0, H, step):
        d.line([(0, y), (W, y)], fill=col)


def welcome_bmp(k: int = 1) -> Image.Image:
    """Panel lateral de bienvenida/final. k = escala (1 = 164×314, 2 = 328×628 para pantallas HiDPI)."""
    W, H = 164 * k, 314 * k
    img = Image.new("RGB", (W, H), (7, 3, 0))
    grid(img, 12 * k)
    e = 140 * k
    emblem = draw_emblem(e, background=False)
    img.paste(emblem, ((W - e) // 2, 46 * k), emblem)
    text_glow(img, (W // 2, 206 * k), "U.L.T.R.O.N.", _font(FONT_DISPLAY, 15 * k), anchor="mm", glow_radius=5 * k)
    d = ImageDraw.Draw(img)
    d.text((W // 2, 228 * k), f"V{VERSION}", font=_font(FONT_MONO, 12 * k), fill=DIM, anchor="mm")
    d.line([(24 * k, 246 * k), (W - 24 * k, 246 * k)], fill=(110, 42, 0), width=k)
    for i, line in enumerate(["ASISTENTE DE IA", "PARA WINDOWS 11", "llama.cpp · CUDA"]):
        d.text((W // 2, (262 + i * 14) * k), line, font=_font(FONT_MONO, 10 * k), fill=(255, 170, 60) if i < 2 else DIMMER, anchor="mm")
    corner_brackets(img, 6 * k, 14 * k, width=2 * k)
    return img


def small_bmp(size: int) -> Image.Image:
    """Logo de la cabecera de las páginas (Inno: 55×55 a 100 %)."""
    img = Image.new("RGB", (size, size), (7, 3, 0))
    emblem = draw_emblem(size, bold=1.6 if size < 80 else 1.2, background=False)
    img.paste(emblem, (0, 0), emblem)
    return img


def header_bmp() -> Image.Image:
    W, H = 150, 57
    img = Image.new("RGB", (W, H), (0, 0, 0))
    grid(img, 8, (28, 10, 0))
    emblem = draw_emblem(48, bold=1.6, background=False)
    img.paste(emblem, (W - 52, 4), emblem)
    text_glow(img, (8, 16), "U.L.T.R.O.N.", _font(FONT_DISPLAY, 11), glow_radius=3)
    ImageDraw.Draw(img).text((9, 36), "INSTALADOR", font=_font(FONT_MONO, 9), fill=DIM)
    corner_brackets(img, 2, 8, width=1)
    return img


def main() -> None:
    ASSETS.mkdir(exist_ok=True)
    logo = draw_emblem(1024)
    logo.save(ASSETS / "utron_logo.png")
    # iconos: trazos más gruesos en tamaños pequeños para que se lean
    sizes = [256, 128, 64, 48, 32, 24, 16]
    frames = [draw_emblem(s, bold=1.0 if s >= 128 else 1.8 if s >= 48 else 2.6) for s in sizes]
    frames[0].save(ASSETS / "utron.ico", sizes=[(s, s) for s in sizes], append_images=frames[1:])
    welcome_bmp().save(INST / "welcome.bmp")
    welcome_bmp(2).save(INST / "welcome@2x.bmp")
    header_bmp().save(INST / "header.bmp")
    small_bmp(55).save(INST / "small.bmp")
    small_bmp(110).save(INST / "small@2x.bmp")
    # vista previa conjunta
    prev = Image.new("RGB", (760, 340), (0, 0, 0))
    prev.paste(logo.resize((300, 300), Image.LANCZOS), (10, 20), logo.resize((300, 300), Image.LANCZOS))
    prev.paste(welcome_bmp(), (330, 13))
    prev.paste(header_bmp(), (510, 13))
    x = 510
    for s in (64, 48, 32, 16):
        f = draw_emblem(s, bold=1.0 if s >= 128 else 1.8 if s >= 48 else 2.6)
        prev.paste(f, (x, 100), f)
        x += s + 14
    prev.save(ASSETS / "vista_previa_logo.png")
    print("Recursos generados en", ASSETS, "e", INST)


if __name__ == "__main__":
    main()
