"""Draw the JARVIS icon: a listening display. A glowing ring in segments
around voice bars (the same five bars as the on-screen sign), on a dark
rounded square. Two masters: the full one, and a bolder one with fewer parts
for 16 to 32 pixels, where thin rings turn to mud.

    python clients/windows/assets/draw_icon.py   # writes jarvis.png, jarvis-small.png
"""

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
S = 2048  # drawn large, saved at a quarter
CYAN, DEEP, WHITE, GOLD = (41, 211, 255), (18, 112, 168), (232, 251, 255), (255, 190, 60)


def mask(draw_on) -> Image.Image:
    m = Image.new("L", (S, S), 0)
    draw_on(ImageDraw.Draw(m))
    return m


def arc(r: float, width: float, *spans):
    """Ring segments: radius and width as fractions of the icon, spans in degrees."""
    ro, w = r * S, round(width * S)
    box = [S / 2 - ro, S / 2 - ro, S / 2 + ro, S / 2 + ro]
    return mask(lambda d: [d.arc(box, a, b, fill=255, width=w) for a, b in spans])


def bars(heights, width: float, gap: float) -> Image.Image:
    def draw(d):
        for i, h in enumerate(heights):
            x = S / 2 + (i - (len(heights) - 1) / 2) * gap * S
            w, hh = width * S / 2, h * S / 2
            d.rounded_rectangle([x - w, S / 2 - hh, x + w, S / 2 + hh], radius=w, fill=255)

    return mask(draw)


def lay(base: Image.Image, m: Image.Image, color, glow: float = 0.0, strength: float = 1.0) -> None:
    """Paint `color` through `m`, over a soft light of the same color."""
    if glow:
        for spread, part in ((glow, 0.55), (glow * 2.6, 0.45)):
            light = m.filter(ImageFilter.GaussianBlur(spread * S)).point(
                lambda v, p=part: int(min(255, v * p * strength))
            )
            tint = Image.new("RGB", (S, S), (0, 0, 0))
            tint.paste(Image.new("RGB", (S, S), color), mask=light)
            base.paste(ImageChops.screen(base, tint))
    base.paste(Image.new("RGB", (S, S), color), mask=m)


def ground() -> Image.Image:
    """Deep blue, lighter behind the ring."""
    base = Image.new("RGB", (S, S), (6, 10, 22))
    halo = mask(lambda d: d.ellipse([S * 0.16, S * 0.16, S * 0.84, S * 0.84], fill=200))
    base.paste(Image.new("RGB", (S, S), (14, 44, 78)), mask=halo.filter(ImageFilter.GaussianBlur(S * 0.11)))
    return base


def finish(base: Image.Image, corner: float, edge: bool) -> Image.Image:
    square = mask(lambda d: d.rounded_rectangle([0, 0, S - 1, S - 1], radius=corner * S, fill=255))
    if edge:
        inner = mask(
            lambda d: d.rounded_rectangle(
                [S * 0.008, S * 0.008, S * 0.992, S * 0.992], radius=(corner - 0.008) * S, fill=255
            )
        )
        base.paste(Image.new("RGB", (S, S), (30, 74, 112)), mask=ImageChops.subtract(square, inner))
    out = base.convert("RGBA")
    out.putalpha(square)
    return out.resize((S // 4, S // 4), Image.Resampling.LANCZOS)


def full() -> Image.Image:
    base = ground()
    ticks = [(a - 0.9, a + 0.9) for a in range(0, 360, 10)]
    lay(base, arc(0.425, 0.018, *ticks), DEEP)
    lay(base, arc(0.375, 0.048, (-62, 62), (118, 242), (74, 106), (254, 286)), CYAN, glow=0.012, strength=1.1)
    lay(base, arc(0.298, 0.010, (20, 160), (200, 340)), DEEP)
    lay(base, arc(0.298, 0.016, (-12, 12), (168, 192)), GOLD, glow=0.008)
    lay(base, bars((0.13, 0.25, 0.37, 0.25, 0.13), 0.046, 0.084), WHITE, glow=0.014)
    return finish(base, 0.225, edge=True)


def small() -> Image.Image:
    base = ground()
    lay(base, arc(0.455, 0.105, (-62, 62), (118, 242), (72, 108), (252, 288)), CYAN, glow=0.01, strength=0.7)
    lay(base, bars((0.24, 0.46, 0.24), 0.105, 0.175), WHITE)
    return finish(base, 0.22, edge=False)


if __name__ == "__main__":
    full().save(HERE / "jarvis.png", optimize=True)
    small().save(HERE / "jarvis-small.png", optimize=True)
