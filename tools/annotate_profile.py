"""Render a profile over a full-screen screenshot, without connecting to a device."""

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from controller_mapper.model import Profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("screenshot", type=Path)
    parser.add_argument("profile", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    profile = Profile.load(args.profile)
    image = Image.open(args.screenshot).convert("RGB")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 30)
    w, h = image.size
    for name, stick in (("LEFT", profile.left_stick), ("RIGHT", profile.right_stick)):
        if stick:
            cx, cy = stick.center.x*w, stick.center.y*h
            rx, ry = stick.radius.x*w, stick.radius.y*h
            draw.ellipse((cx-rx, cy-ry, cx+rx, cy+ry), outline="#55ffd1", width=5)
            draw.line((cx-20,cy,cx+20,cy),fill="#55ffd1",width=4)
            draw.line((cx,cy-20,cx,cy+20),fill="#55ffd1",width=4)
            draw.text((cx-45,cy-ry-40),name,font=font,fill="#55ffd1",stroke_width=2,stroke_fill="#001a15")
    for name, point in profile.buttons.items():
        cx, cy = point.x*w, point.y*h
        draw.ellipse((cx-24,cy-24,cx+24,cy+24),outline="#ffca75",width=5)
        draw.text((cx+28,cy-20),name.upper(),font=font,fill="#ffca75",stroke_width=2,stroke_fill="#241000")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    image.save(args.output)
    print(args.output)


if __name__ == "__main__":
    main()
