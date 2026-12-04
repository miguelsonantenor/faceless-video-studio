"""Draw the app icon (icon.ico, icon.png): the web app's blue with a white play mark."""

from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 512
img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((16, 16, SIZE - 16, SIZE - 16), radius=112, fill="#2B50E6")
d.polygon([(200, 148), (200, 364), (380, 256)], fill="white")
here = Path(__file__).parent
img.resize((256, 256), Image.LANCZOS).save(here / "icon.png")
img.save(here / "icon.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
