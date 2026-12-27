# Builds assets/brand.gif from an organisation logo PNG (needs Pillow and ffmpeg):
#   python3 assets/make_brand_gif.py logo.png && ffmpeg -framerate 16 -i assets/fr/%03d.png -vf "split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=bayer:bayer_scale=5" -loop 0 assets/brand.gif
# Crop boxes below assume a 1568x427 logo; adjust them for other proportions.
import math, random, os
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageChops
import sys
SRC = sys.argv[1] if len(sys.argv) > 1 else 'logo.png'  # horizontal logo PNG with transparency: mark on the left, wordmark on the right
OUT = os.path.join(os.path.dirname(__file__), 'fr')
W, H, N = 760, 250, 48
BG = (3, 6, 13); CY = (27, 231, 255); MG = (255, 43, 214); LIME = (125, 255, 106)
logo = Image.open(SRC).convert('RGBA')
hexi = logo.crop((0, 0, 395, 427)); word = logo.crop((515, 135, 1568, 295))
s = 150 / 427
hexi = hexi.resize((int(395 * s), 150), Image.LANCZOS)
ws = 0.40
word = word.resize((int(word.width * ws), int(word.height * ws)), Image.LANCZOS)
# recolour the dark wordmark to light so it reads on the dark theme; keep its alpha
wa = word.split()[3]
word = Image.merge('RGBA', (*Image.new('RGB', word.size, (225, 250, 255)).split(), wa))
word_cy = Image.merge('RGBA', (*Image.new('RGB', word.size, CY).split(), wa))
try:
    font = ImageFont.truetype('/System/Library/Fonts/Menlo.ttc', 13)
    fsm = ImageFont.truetype('/System/Library/Fonts/Menlo.ttc', 10)
except Exception:
    font = fsm = ImageFont.load_default()
HX, HY = 58, 50
cx, cy = HX + hexi.width / 2, HY + 75
WX, WY = 250, 92
random.seed(7)
parts = [(random.uniform(0, W), random.randint(0, 5), random.choice([CY, MG, LIME]), random.choice([1, 2])) for _ in range(26)]
msg = "AGENTIC OPS NODE // UPLINK ESTABLISHED"
label = "SYS.ID  UF-MC-01   ·   STATUS  "
os.makedirs(OUT, exist_ok=True)
for i in range(N):
    t = i / N
    im = Image.new('RGBA', (W, H), BG + (255,))
    L1 = Image.new('RGBA', (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(L1)
    g = Image.new('RGBA', (W, H), (0, 0, 0, 0)); gd = ImageDraw.Draw(g)
    gd.ellipse((cx - 120, cy - 120, cx + 120, cy + 120), fill=CY + (int(40 + 25 * math.sin(2 * math.pi * t)),))
    gd.ellipse((W - 260, -80, W + 80, 200), fill=MG + (28,))
    im.alpha_composite(g.filter(ImageFilter.GaussianBlur(50)))
    off = int(t * 24)
    for x in range(-24 + off, W, 24):
        d.line((x, 0, x, H), fill=CY + (22,))
    for y in range(0, H, 24):
        d.line((0, y, W, y), fill=CY + (22,))
    # data particles: integer speeds so the loop is seamless
    for x0, lane, col, sp in parts:
        x = (x0 + t * (W + 40) * sp) % (W + 40) - 20
        y = 222 + lane * 6 if lane < 3 else 10 + (lane - 3) * 6
        d.line((x - 14, y, x, y), fill=col + (90,))
        d.ellipse((x - 1.5, y - 1.5, x + 1.5, y + 1.5), fill=col + (230,))
    R1, R2 = 92, 104
    ang = t * 360
    for k in range(6):
        st = ang + k * 60
        d.arc((cx - R1, cy - R1, cx + R1, cy + R1), st, st + 34, fill=CY + (200,), width=2)
    for k in range(3):
        st = -ang + k * 120
        d.arc((cx - R2, cy - R2, cx + R2, cy + R2), st, st + 70, fill=MG + (150,), width=1)
    for k in range(24):
        aa = math.radians(k * 15 + ang / 6 * 1)
        r0, r1 = R2 + 5, R2 + (10 if k % 2 else 6)
        d.line((cx + r0 * math.cos(aa), cy + r0 * math.sin(aa), cx + r1 * math.cos(aa), cy + r1 * math.sin(aa)), fill=CY + (90,))
    oa = 2 * math.pi * t
    ox, oy = cx + R1 * math.cos(oa), cy + R1 * math.sin(oa)
    d.ellipse((ox - 4, oy - 4, ox + 4, oy + 4), fill=LIME + (255,))
    d.ellipse((ox - 8, oy - 8, ox + 8, oy + 8), outline=LIME + (90,))
    im.alpha_composite(L1)
    glow = Image.new('RGBA', (W, H), (0, 0, 0, 0)); glow.alpha_composite(hexi, (HX, HY))
    glow = glow.filter(ImageFilter.GaussianBlur(9))
    p = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(2 * math.pi * t))
    glow.putalpha(glow.split()[3].point(lambda v: int(v * p)))
    im.alpha_composite(glow); im.alpha_composite(hexi, (HX, HY))
    wg = Image.new('RGBA', (W, H), (0, 0, 0, 0)); wg.alpha_composite(word_cy, (WX, WY))
    im.alpha_composite(wg.filter(ImageFilter.GaussianBlur(6)))
    im.alpha_composite(word, (WX, WY))
    sx = int(-60 + t * (word.width + 160))
    band = Image.new('L', word.size, 0)
    ImageDraw.Draw(band).polygon([(sx, 0), (sx + 26, 0), (sx + 6, word.height), (sx - 20, word.height)], fill=255)
    band = ImageChops.multiply(band.filter(ImageFilter.GaussianBlur(4)), wa)
    im.alpha_composite(Image.merge('RGBA', (*Image.new('RGB', word.size, (255, 255, 255)).split(), band)), (WX, WY))
    L2 = Image.new('RGBA', (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(L2)
    n = min(len(msg), int(len(msg) * min(1, t * 1.6)) + 1)
    ty = WY + word.height + 16
    d.text((WX + 2, ty), msg[:n], font=font, fill=CY + (235,))
    if (i // 6) % 2 == 0:
        tw = d.textlength(msg[:n], font=font)
        d.rectangle((WX + 4 + tw, ty + 1, WX + 11 + tw, ty + 15), fill=CY + (220,))
    d.text((WX + 2, WY - 24), label, font=fsm, fill=(111, 143, 168, 255))
    lw = d.textlength(label, font=fsm)
    d.text((WX + 2 + lw, WY - 24), "● ONLINE", font=fsm, fill=LIME + (255 if (i // 8) % 2 == 0 else 120,))
    for y in range(0, H, 3):
        d.line((0, y, W, y), fill=(255, 255, 255, 10))
    for (x, y, dx, dy) in [(4, 4, 1, 1), (W - 5, 4, -1, 1), (4, H - 5, 1, -1), (W - 5, H - 5, -1, -1)]:
        col = CY if dy == 1 else MG
        d.line((x, y, x + 18 * dx, y), fill=col + (255,), width=2)
        d.line((x, y, x, y + 18 * dy), fill=col + (255,), width=2)
    im.alpha_composite(L2)
    im.convert('RGB').save(os.path.join(OUT, f'{i:03d}.png'))
print('frames', N)
