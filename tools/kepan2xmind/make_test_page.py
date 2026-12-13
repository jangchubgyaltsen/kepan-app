"""打包自测用：画一张小的表格式科判图片（Windows 自带宋体）。"""
import sys
from PIL import Image, ImageDraw, ImageFont

font = ImageFont.truetype(sys.argv[2] if len(sys.argv) > 2 else "C:/Windows/Fonts/simsun.ttc", 40)
im = Image.new("RGB", (1400, 900), "white")
d = ImageDraw.Draw(im)
d.text((60, 40), "表1：测试科判（总1表）", font=font, fill="black")
L, T, R, B = 60, 110, 1340, 860
d.rectangle([L, T, R, B], outline="black", width=3)
d.line([L + 120, T, L + 120, B], fill="black", width=3)          # 甲一 | 乙
d.line([L + 120, T + 375, R, T + 375], fill="black", width=3)    # 乙一 / 乙二
d.line([L + 240, T, L + 240, T + 375], fill="black", width=3)    # 乙一 | 丙
d.line([L + 240, T + 125, R, T + 125], fill="black", width=3)
d.line([L + 240, T + 250, R, T + 250], fill="black", width=3)
for i, ch in enumerate("甲一（总说）分二"):
    d.text((L + 40, T + 20 + i * 48), ch, font=font, fill="black")
for i, ch in enumerate("乙一（略）分三"):
    d.text((L + 160, T + 10 + i * 46), ch, font=font, fill="black")
for k, t in enumerate(["丙一、第一", "丙二、第二", "丙三、第三"]):
    d.text((L + 270, T + 40 + k * 125), t, font=font, fill="black")
d.text((L + 150, T + 480), "乙二、结尾", font=font, fill="black")
im.save(sys.argv[1])
