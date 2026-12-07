"""Genera el icono de Mimir: el mismo orbe de la interfaz (núcleo brillante + anillos de energía)."""

import math

from PIL import Image, ImageDraw, ImageFilter

CYAN = (53, 208, 255)
GOLD = (255, 181, 71)
BG = (5, 11, 20)


def render(size: int = 256) -> Image.Image:
    if size <= 32:
        return render_small(size)
    S = size * 4  # supermuestreo: bordes suaves al reducir
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    c = S / 2

    # Fondo: cuadrado redondeado oscuro con un leve degradado azul hacia el centro.
    base = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(base).rounded_rectangle((0, 0, S - 1, S - 1), radius=int(S * 0.22), fill=BG + (255,))
    glow_bg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(glow_bg).ellipse((S * 0.12, S * 0.12, S * 0.88, S * 0.88), fill=(14, 40, 70, 255))
    base.alpha_composite(glow_bg.filter(ImageFilter.GaussianBlur(S * 0.12)))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=int(S * 0.22), fill=255)
    img.paste(base, (0, 0), mask)

    # Halo cian
    halo = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse((c - S * 0.30, c - S * 0.30, c + S * 0.30, c + S * 0.30), fill=CYAN + (120,))
    img.alpha_composite(halo.filter(ImageFilter.GaussianBlur(S * 0.07)))

    # Anillos de energía ondulados (como el orbe animado), con distinto desfase.
    rings = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(rings)
    for layer, (radius, amp, alpha, width) in enumerate([(0.33, 0.035, 150, 0.012), (0.29, 0.03, 200, 0.016),
                                                          (0.25, 0.025, 255, 0.022)]):
        pts = []
        for i in range(361):
            a = math.radians(i)
            wob = (math.sin(a * 3 + layer * 1.7) * 0.5 + math.sin(a * 5 - layer) * 0.3
                   + math.sin(a * 7 + layer * 0.6) * 0.2)
            r = S * (radius + amp * wob)
            pts.append((c + math.cos(a) * r, c + math.sin(a) * r))
        d.line(pts, fill=CYAN + (alpha,), width=max(2, int(S * width)), joint="curve")
    # Arco dorado: el toque de "chispa" de Mimir.
    d.arc((c - S * 0.37, c - S * 0.37, c + S * 0.37, c + S * 0.37), 205, 300, fill=GOLD + (230,),
          width=int(S * 0.022))
    img.alpha_composite(rings.filter(ImageFilter.GaussianBlur(S * 0.004)))

    # Núcleo: degradado blanco → cian.
    core = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cd = ImageDraw.Draw(core)
    for i in range(40, 0, -1):
        t = i / 40
        r = S * 0.17 * t
        col = tuple(int(255 + (CYAN[k] - 255) * t) for k in range(3))
        cd.ellipse((c - r, c - r, c + r, c + r), fill=col + (int(255 * (1 - t * 0.35)),))
    img.alpha_composite(core.filter(ImageFilter.GaussianBlur(S * 0.006)))

    return img.resize((size, size), Image.LANCZOS)


def render_small(size: int) -> Image.Image:
    """Versión simplificada para 16–32 px (bandeja del sistema): anillo grueso y núcleo grande."""
    S = size * 8
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    c = S / 2
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, S - 1, S - 1), radius=int(S * 0.22), fill=BG + (255,))
    halo = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(halo).ellipse((c - S * 0.36, c - S * 0.36, c + S * 0.36, c + S * 0.36), fill=CYAN + (110,))
    img.alpha_composite(halo.filter(ImageFilter.GaussianBlur(S * 0.06)))
    d = ImageDraw.Draw(img)
    d.ellipse((c - S * 0.33, c - S * 0.33, c + S * 0.33, c + S * 0.33), outline=CYAN + (255,), width=int(S * 0.085))
    d.arc((c - S * 0.43, c - S * 0.43, c + S * 0.43, c + S * 0.43), 200, 300, fill=GOLD + (255,), width=int(S * 0.07))
    for i in range(20, 0, -1):
        t = i / 20
        r = S * 0.2 * t
        col = tuple(int(255 + (CYAN[k] - 255) * t) for k in range(3))
        d.ellipse((c - r, c - r, c + r, c + r), fill=col + (255,))
    return img.resize((size, size), Image.LANCZOS)


SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def save_ico(path, png_preview=None):
    frames = {s: render(s) for s in SIZES}
    # Cada tamaño con su propio dibujo (los pequeños, simplificados).
    frames[256].save(path, format="ICO", sizes=[(s, s) for s in SIZES],
                     append_images=[frames[s] for s in SIZES if s != 256])
    if png_preview:
        frames[256].save(png_preview)


if __name__ == "__main__":
    import sys

    save_ico(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
