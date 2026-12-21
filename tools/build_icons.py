"""Render Switch-it's code-native icon artwork. Requires Pillow; no GUI needed."""

from pathlib import Path

from PIL import Image, ImageDraw

DESTINATION = Path(__file__).resolve().parents[1] / "switch_it_lib/assets"


def mark(size, colors):
    image = Image.new("RGBA", (size, size))
    draw = ImageDraw.Draw(image)
    scale = size / 1024

    def stroke(points, fill):
        points = [(round(x * scale), round(y * scale)) for x, y in points]
        width = round(64 * scale)
        draw.line(points, fill=fill, width=width, joint="curve")
        radius = width / 2
        for x, y in (points[0], points[-1]):
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)

    upper = [(256, 432), (256, 368)]
    for i in range(1, 25):
        t = i / 24
        upper.append(
            (
                (1 - t) ** 2 * 256 + 2 * (1 - t) * t * 256 + t * t * 320,
                (1 - t) ** 2 * 368 + 2 * (1 - t) * t * 304 + t * t * 304,
            )
        )
    upper.append((736, 304))
    stroke(upper, colors[0])
    stroke([(640, 208), (736, 304), (640, 400)], colors[0])
    stroke([(1024 - x, 1024 - y) for x, y in upper], colors[1])
    stroke([(384, 816), (288, 720), (384, 624)], colors[1])
    return image


def build():
    size = 1024
    image = Image.new("RGBA", (size, size))
    pixels = image.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (size * 2)
            glow = (
                max(0, 1 - ((x / size - 0.8) ** 2 + (y / size - 0.1) ** 2) ** 0.5) * 12
            )
            pixels[x, y] = (
                round(17 + 8 * t),
                round(25 + 18 * t + glow),
                round(40 + 19 * t + glow),
                255,
            )
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).rounded_rectangle((48, 48, 976, 976), radius=212, fill=255)
    image.putalpha(mask)
    edge = ImageDraw.Draw(image)
    edge.rounded_rectangle(
        (50, 50, 974, 974), radius=210, outline=(109, 170, 179, 80), width=3
    )
    image.alpha_composite(mark(size, ("#8cf4d5", "#f1f8fa")))
    DESTINATION.mkdir(parents=True, exist_ok=True)
    image.save(DESTINATION / "switch-it.png")
    image.save(DESTINATION / "switch-it.icns")
    image.save(
        DESTINATION / "switch-it.ico",
        sizes=[
            (16, 16),
            (24, 24),
            (32, 32),
            (48, 48),
            (64, 64),
            (128, 128),
            (256, 256),
        ],
    )
    mark(256, ("black", "black")).save(DESTINATION / "switch-it-tray.png")
    print(DESTINATION)


if __name__ == "__main__":
    build()
