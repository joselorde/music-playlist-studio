"""Gera o ícone multi-resolução assets/app_icon.ico combinando YouTube Music (Vermelho) e Spotify (Verde)."""

from pathlib import Path
from PIL import Image, ImageDraw

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
ASSETS_DIR.mkdir(parents=True, exist_ok=True)
ICON_PATH = ASSETS_DIR / "app_icon.ico"
PNG_PATH = ASSETS_DIR / "app_icon.png"


def build_icon() -> Path:
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Fundo quadrado arredondado escuro estilo Windows 11
    draw.rounded_rectangle(
        [(14, 14), (size - 14, size - 14)],
        radius=112,
        fill=(18, 18, 22, 255),
        outline=(65, 65, 75, 255),
        width=6,
    )

    # Barra superior bicolor Vermelho (#FF0033) + Verde (#1DB954) dentro do cartão
    draw.rounded_rectangle([(46, 36), (256, 54)], radius=9, fill=(255, 0, 51, 255))
    draw.rounded_rectangle([(256, 36), (size - 46, 54)], radius=9, fill=(29, 185, 84, 255))

    # Círculo YouTube Music (esquerda-cima, #FF0033)
    yt_cx, yt_cy, yt_r = 185, 225, 118
    draw.ellipse(
        [(yt_cx - yt_r, yt_cy - yt_r), (yt_cx + yt_r, yt_cy + yt_r)],
        fill=(255, 0, 51, 255),
        outline=(18, 18, 22, 255),
        width=8,
    )
    draw.ellipse(
        [(yt_cx - 82, yt_cy - 82), (yt_cx + 82, yt_cy + 82)],
        outline=(255, 255, 255, 235),
        width=9,
    )
    draw.polygon(
        [(yt_cx - 26, yt_cy - 42), (yt_cx - 26, yt_cy + 42), (yt_cx + 44, yt_cy)],
        fill=(255, 255, 255, 255),
    )

    # Círculo Spotify (direita-baixo sobreposto, #1DB954 com as 3 ondas curvas pretas)
    sp_cx, sp_cy, sp_r = 332, 312, 122
    draw.ellipse(
        [(sp_cx - sp_r, sp_cy - sp_r), (sp_cx + sp_r, sp_cy + sp_r)],
        fill=(29, 185, 84, 255),
        outline=(18, 18, 22, 255),
        width=12,
    )
    # 3 arcos curvos estilo Spotify
    for offset_y, half_w, arc_h, stroke_w in [
        (-36, 72, 38, 16),
        (2, 60, 32, 14),
        (36, 46, 26, 12),
    ]:
        bbox = [
            sp_cx - half_w,
            sp_cy + offset_y - arc_h // 2,
            sp_cx + half_w,
            sp_cy + offset_y + arc_h + 18,
        ]
        draw.arc(bbox, start=205, end=335, fill=(14, 14, 16, 255), width=stroke_w)

    img.save(PNG_PATH, format="PNG")
    img.save(
        ICON_PATH,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"Ícone duplo YTM + Spotify gerado em: {ICON_PATH}")
    return ICON_PATH


if __name__ == "__main__":
    build_icon()
