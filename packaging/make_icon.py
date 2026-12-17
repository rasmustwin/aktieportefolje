"""Tegner programikonet (ikon.ico) med Pillow."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
grad = Image.new("RGBA", (S, S))
px = grad.load()
c1, c2, c3 = (51, 140, 237), (152, 135, 239), (0, 168, 136)
for y in range(S):
    for x in range(S):
        t = (x + y) / (2 * S)
        a, b, u = (c1, c2, t * 2) if t < .5 else (c2, c3, (t - .5) * 2)
        px[x, y] = tuple(int(a[i] + (b[i] - a[i]) * u) for i in range(3)) + (255,)
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle((8, 8, S - 8, S - 8), radius=58, fill=255)
img.paste(grad, (0, 0), mask)
d = ImageDraw.Draw(img)
d.rounded_rectangle((48, 48, S - 48, S - 48), radius=34, fill=(10, 14, 24, 235))
pts = [(70, 168), (104, 138), (130, 150), (160, 104), (190, 86)]
glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(glow).line(pts, fill=(124, 200, 255, 255), width=14, joint="curve")
img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(6)))
d.line(pts, fill=(255, 255, 255, 255), width=9, joint="curve")
d.ellipse((180, 76, 200, 96), fill=(47, 191, 113, 255))
out = Path(__file__).with_name("ikon.ico")
img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
img.save(out.with_suffix(".png"))
print(out)
