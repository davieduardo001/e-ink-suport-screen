#!/usr/bin/env python3
"""
Kindle Dashboard — painel de informações estático (relógio, clima, mídia)
enviado a um Kindle com jailbreak via rede USB (USBNetLite) usando SSH/SCP.

Modos de uso:
  Loop com TUI (padrão):  python3 dashboard.py
  Uma única atualização:  python3 dashboard.py --once   (ideal para cron)

Controles da TUI (exclusivos de Linux/macOS, via termios):
  [P] Pausar / Retomar atualizações
  [Q] Sair do programa

Nota: use OU o loop com TUI OU o cron com --once. Nunca os dois ao mesmo
tempo, para não gerar transferências SSH/SCP concorrentes.
"""

import argparse
import datetime
import json
import math
import os
import re
import select
import subprocess
import sys
import termios
import time
import tty
import urllib.parse
import urllib.request
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps

# --- CONFIGURAÇÕES ---
WIDTH, HEIGHT = 800, 600            # Layout desenhado em paisagem
KINDLE_IP = "192.168.15.244"        # IP do Kindle na rede USB (USBNetLite)
KINDLE_IMG_PATH = "/mnt/us/documents/dashboard.png"
TEMP_IMG = "/tmp/dashboard_landscape.png"
TEMP_IMG_ROTATED = "/tmp/dashboard_rotated.png"
INTERVAL = 60                       # Segundos entre atualizações (modo loop)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FONT_HANDJET = os.path.join(BASE_DIR, "assets", "fonts", "Handjet[ELGR,ELSH,wght].ttf")
FONT_NUNITO = os.path.join(BASE_DIR, "assets", "fonts", "Nunito[wght].ttf")
DATA_FILE = os.path.join(BASE_DIR, "panel_data.json")

# Estilo do relógio dotted/LED (Element Shape do Handjet; 9 = pontinhos)
CLOCK_ELGR = 1
CLOCK_ELSH = 9
CLOCK_WGHT = 600
# Achatamento vertical do relógio: deixa os pontos " _ _ " em vez de " . . "
CLOCK_SQUASH = 0.72

# Datas em português sem depender do locale do sistema
DIAS_SEMANA = [
    "Segunda-feira", "Terça-feira", "Quarta-feira",
    "Quinta-feira", "Sexta-feira", "Sábado", "Domingo",
]
MESES = [
    "", "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]

# Emojis/símbolos que a fonte não tem glifo — virariam quadradinhos no e-ink
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2190-\u21FF\u2B00-\u2BFF"
    "\uFE0E\uFE0F\u200D\u20E3\u2934\u2935\u3030\u303D\u3297\u3299]+"
)

# --- ESTADO DA TUI ---
is_paused = False
last_update = "Aguardando..."
loop_count = 0
last_error = ""


# ============================================================
# Dados externos (painel, clima, mídia)
# ============================================================

def default_panel_data():
    return {
        "lat": None,
        "lon": None,
        "opencode": [
            {"label": "5-hour window", "percent": 83},
            {"label": "Weekly", "percent": 33},
            {"label": "Monthly", "percent": 16},
        ],
    }


def load_panel_data():
    """Carrega panel_data.json; cria um template na primeira execução."""
    if not os.path.exists(DATA_FILE):
        data = default_panel_data()
        save_panel_data(data)
        return data
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return default_panel_data()
    base = default_panel_data()
    base.update({k: v for k, v in data.items() if k in base})
    return base


def save_panel_data(data):
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except OSError:
        pass


def detect_location():
    """Detecta lat/lon aproximados pelo IP (uma vez só; fica em cache no JSON)."""
    # ip-api.com primeiro (gratuito, sem key); ipapi.co como fallback
    for url in ("http://ip-api.com/json/?fields=lat,lon,status",
                "https://ipapi.co/json/"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                info = json.loads(resp.read().decode())
            lat = info.get("lat", info.get("latitude"))
            lon = info.get("lon", info.get("longitude"))
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                return lat, lon
        except Exception:
            continue
    return None, None


WMO_CONDITIONS = {
    0: "Céu limpo", 1: "Predomínio de sol", 2: "Parcialmente nublado",
    3: "Nublado", 45: "Névoa", 48: "Névoa", 51: "Chuvisco", 53: "Chuvisco",
    55: "Chuvisco", 61: "Chuva fraca", 63: "Chuva", 65: "Chuva forte",
    66: "Chuva congelante", 67: "Chuva congelante", 71: "Neve fraca",
    73: "Neve", 75: "Neve forte", 80: "Pancadas", 81: "Pancadas",
    82: "Pancadas fortes", 85: "Neve", 86: "Neve", 95: "Tempestade",
    96: "Tempestade", 99: "Tempestade",
}

# Timeboxes do dia: (rótulo, hora inicial, hora final) — médias diárias
TIMEBOXES = [("Manhã", 6, 11), ("Tarde", 12, 17), ("Noite", 18, 23)]


def get_opencode_usage():
    """Uso real do OpenCode via API do serviço local (janelas 5h/semana/mês)."""
    code, out, _ = run_cmd(
        ["opencode", "api", "GET", "/api/experimental/usage/limits"],
        timeout=10,
    )
    if code != 0:
        return None
    try:
        go = json.loads(out)["data"]["go"]
        return [
            {"label": "5-hour window", "percent": go["rolling"]["percent"],
             "resets_at": go["rolling"].get("resetsAt")},
            {"label": "Weekly", "percent": go["weekly"]["percent"],
             "resets_at": go["weekly"].get("resetsAt")},
            {"label": "Monthly", "percent": go["monthly"]["percent"],
             "resets_at": go["monthly"].get("resetsAt")},
        ]
    except Exception:
        return None


def fmt_resets(resets_at_ms):
    """Converte o timestamp de reset em 'Resets in 1d 11h' ou 'Resets in 1h 23m'.

    Regra: >= 24h mostra dias + horas; abaixo disso, horas + minutos.
    """
    if not resets_at_ms:
        return ""
    delta = resets_at_ms / 1000 - time.time()
    if delta <= 60:
        return "Resets agora"
    total_hours = int(delta // 3600)
    days = total_hours // 24
    hours = total_hours % 24
    minutes = int((delta % 3600) // 60)
    if days > 0:
        return f"Resets in {days}d {hours}h"
    if hours > 0:
        return f"Resets in {hours}h {minutes:02d}m"
    return f"Resets in {minutes}m"


def get_weather(data):
    """Clima via Open-Meteo (sem API key): atual + previsão por timebox do dia."""
    lat, lon = data.get("lat"), data.get("lon")
    if lat is None or lon is None:
        lat, lon = detect_location()
        if lat is not None:
            data["lat"], data["lon"] = lat, lon
            save_panel_data(data)
    if lat is None:
        return None

    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,relative_humidity_2m,weather_code"
        "&hourly=temperature_2m,weather_code&forecast_days=2&timezone=auto"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            j = json.loads(resp.read().decode())
        cur = j["current"]
        now = datetime.datetime.now()

        # Série horária completa (2 dias) para agregar por timebox do dia
        series = []
        for t, temp, code in zip(
            j["hourly"]["time"],
            j["hourly"]["temperature_2m"],
            j["hourly"]["weather_code"],
        ):
            try:
                h = datetime.datetime.fromisoformat(t)
            except ValueError:
                continue
            series.append((h, temp, int(code)))

        timeboxes = []
        for label, h0, h1 in TIMEBOXES:
            slot = [
                x for x in series
                if x[0].date() == now.date() and h0 <= x[0].hour <= h1
            ]
            if not slot:  # Janela já passou hoje → usa a de amanhã
                slot = [
                    x for x in series
                    if x[0].date() > now.date() and h0 <= x[0].hour <= h1
                ]
            if not slot:
                continue
            avg_temp = round(sum(x[1] for x in slot) / len(slot))
            codes = [x[2] for x in slot]
            dominant = max(set(codes), key=codes.count)
            timeboxes.append((label, avg_temp, dominant))
        return {
            "temp": round(cur["temperature_2m"]),
            "humidity": round(cur["relative_humidity_2m"]),
            "code": int(cur["weather_code"]),
            "timeboxes": timeboxes,
        }
    except Exception:
        return None


def get_media_info():
    """Busca artista, título, capa e status de qualquer player via MPRIS."""
    code, out, err = run_cmd(
        ["playerctl", "metadata",
         "--format", "{{artist}}|{{title}}|{{mpris:artUrl}}|{{status}}"],
        timeout=5,
    )
    if code == 0:
        parts = out.strip().split("|")
        if len(parts) >= 2 and (parts[0] or parts[1]):
            return {
                "artist": clean_text(parts[0]),
                "title": clean_text(parts[1]),
                "art_url": parts[2].strip() if len(parts) > 2 else "",
                "status": parts[3].strip() if len(parts) > 3 else "",
            }
    if code in (127, 124):
        return {"error": f"playerctl: {err.strip()}"}
    return None


def clean_text(text):
    """Remove emojis/símbolos sem glifo e espaços sobrando."""
    return EMOJI_RE.sub("", text or "").strip()


# ============================================================
# Desenho
# ============================================================

def load_font(path, size, axes=None):
    """Carrega uma TTF (variável, se axes for informado) com fallback."""
    try:
        font = ImageFont.truetype(path, size)
        if axes:
            try:
                va = font.get_variation_axes()
                vals = []
                for ax in va:
                    name = ax["name"]
                    name = name.decode() if isinstance(name, bytes) else str(name)
                    if name in axes:
                        vals.append(max(ax["minimum"], min(ax["maximum"], axes[name])))
                    else:
                        vals.append(ax["default"])
                if len(vals) == len(va):
                    font.set_variation_by_axes(vals)
            except Exception:
                pass
        return font
    except Exception:
        return ImageFont.load_default()


def paste_squished_text(img, text, font, center, squash=CLOCK_SQUASH):
    """Renderiza o texto em canvas próprio e comprime verticalmente.

    O resize com NEAREST preserva o 1-bit: os pontinhos do Handjet ficam
    achatados (" _ _ ") em vez de esticados (" . . ").
    """
    pad = 10
    bbox = font.getbbox(text)
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]
    tile = Image.new("L", (w + 2 * pad, h + 2 * pad), color=255)
    td = ImageDraw.Draw(tile)
    td.fontmode = "1"
    td.text((pad - bbox[0], pad - bbox[1]), text, font=font, fill=0)
    new_h = max(1, int(tile.height * squash))
    squished = tile.resize((tile.width, new_h), Image.NEAREST)
    img.paste(
        squished,
        (int(center[0] - squished.width / 2), int(center[1] - squished.height / 2)),
    )


def card(draw, box, radius=20, width=3):
    draw.rounded_rectangle(box, radius=radius, outline=0, width=width)


def wrap_text(draw, text, font, max_width, max_lines=4):
    """Quebra o texto por largura medida, devolvendo até max_lines linhas."""
    words = (text or "").split()
    lines, cur = [], ""
    for w in words:
        candidate = f"{cur} {w}".strip()
        if draw.textlength(candidate, font=font) <= max_width or not cur:
            cur = candidate
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while lines[-1] and draw.textlength(lines[-1] + "…", font=font) > max_width:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip() + "…"
    return lines


def truncate_line(draw, text, font, max_width):
    while text and draw.textlength(text + "…", font=font) > max_width:
        text = text[:-1]
    return text if text else "…"


# --- Ícones do clima (estilo outline: contorno preto, interior branco) ---

def _cloud_shape(d, cx, cy, s, fill, inset=0):
    """Nuvem (3 círculos + base reta). Com inset>0 vira a parte interna branca."""
    def circ(x, y, r):
        r = max(2, r - inset)
        d.ellipse((x - r, y - r, x + r, y + r), fill=fill)
    circ(cx - 0.55 * s, cy - 0.05 * s, 0.45 * s)
    circ(cx + 0.55 * s, cy - 0.05 * s, 0.45 * s)
    circ(cx, cy - 0.25 * s, 0.65 * s)
    d.rectangle(
        (cx - 0.8 * s + inset, cy - 0.05 * s,
         cx + 0.8 * s - inset, cy + 0.4 * s - inset),
        fill=fill,
    )


def icon_sun(d, cx, cy, r=16):
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0)
    d.ellipse((cx - r + 4, cy - r + 4, cx + r - 4, cy + r - 4), fill=255)
    for i in range(8):
        a = math.pi / 4 * i
        d.line(
            (cx + (r + 3) * math.cos(a), cy + (r + 3) * math.sin(a),
             cx + (r + 10) * math.cos(a), cy + (r + 10) * math.sin(a)),
            fill=0, width=3,
        )


def icon_cloud(d, cx, cy, r=16):
    _cloud_shape(d, cx, cy, r, 0)
    _cloud_shape(d, cx, cy, r, 255, inset=3)


def icon_rain(d, cx, cy, r=14):
    s = r
    _cloud_shape(d, cx, cy - s * 0.55, s, 0)
    _cloud_shape(d, cx, cy - s * 0.55, s, 255, inset=3)
    for i in (-1, 0, 1):
        x = cx + i * s * 0.6
        y0 = cy + s * 0.45
        d.line((x + 2, y0, x - 2, y0 + s * 0.7), fill=0, width=3)


def icon_snow(d, cx, cy, r=14):
    s = r
    _cloud_shape(d, cx, cy - s * 0.55, s, 0)
    _cloud_shape(d, cx, cy - s * 0.55, s, 255, inset=3)
    for i in (-1, 0, 1):
        x = cx + i * s * 0.6
        y0 = cy + s * 0.75
        d.ellipse((x - 3, y0 - 3, x + 3, y0 + 3), fill=0)


def icon_fog(d, cx, cy, r=14):
    s = r
    _cloud_shape(d, cx, cy - s * 0.6, s, 0)
    _cloud_shape(d, cx, cy - s * 0.6, s, 255, inset=3)
    for i, dy in enumerate((0.55, 1.0, 1.45)):
        d.line(
            (cx - s + i * 6, cy + s * dy, cx + s - i * 6, cy + s * dy),
            fill=0, width=3,
        )


def icon_storm(d, cx, cy, r=14):
    s = r
    _cloud_shape(d, cx, cy - s * 0.6, s, 0)
    _cloud_shape(d, cx, cy - s * 0.6, s, 255, inset=3)
    d.polygon(
        [(cx + s * 0.1, cy + s * 0.3), (cx - s * 0.35, cy + s * 1.0),
         (cx + s * 0.05, cy + s * 1.0), (cx - s * 0.2, cy + s * 1.7),
         (cx + s * 0.45, cy + s * 0.85), (cx + s * 0.1, cy + s * 0.85)],
        fill=0,
    )


def icon_partly(d, cx, cy, r=16):
    s = r
    icon_sun(d, cx - s * 0.65, cy - s * 0.65, r=s * 0.5)
    _cloud_shape(d, cx + s * 0.3, cy + s * 0.35, s * 0.7, 0)
    _cloud_shape(d, cx + s * 0.3, cy + s * 0.35, s * 0.7, 255, inset=3)


def icon_for_code(code):
    if code in (0, 1):
        return icon_sun
    if code == 2:
        return icon_partly
    if code in (3, 45, 48):
        return icon_cloud
    if code in range(51, 58) or code in range(61, 68) or code in range(80, 83):
        return icon_rain
    if code in range(71, 78) or code in (85, 86):
        return icon_snow
    if code in (95, 96, 99):
        return icon_storm
    return icon_cloud


def draw_music_note(d, cx, cy, s=20):
    """Nota musical desenhada (fallback quando não há capa)."""
    d.ellipse((cx - s * 0.5, cy + s * 0.35, cx + s * 0.1, cy + s * 0.9), fill=0)
    d.ellipse((cx + s * 0.25, cy + s * 0.2, cx + s * 0.85, cy + s * 0.75), fill=0)
    d.line((cx + s * 0.1, cy + s * 0.6, cx + s * 0.1, cy - s * 0.9), fill=0, width=4)
    d.line((cx + s * 0.85, cy + s * 0.45, cx + s * 0.85, cy - s * 0.7), fill=0, width=4)
    d.line((cx + s * 0.1, cy - s * 0.9, cx + s * 0.85, cy - s * 0.7), fill=0, width=5)


def draw_usage_bar(draw, x, y, percent, total_width=190, height=20, segments=10):
    """Barra segmentada: gradiente quantizado em 4 tons (menos ruído no e-ink)."""
    seg_w = (total_width - (segments - 1) * 5) / segments
    filled = max(0, min(segments, round(percent / 100 * segments)))
    levels = [96, 64, 32, 0]
    for i in range(segments):
        x0 = x + i * (seg_w + 5)
        box = (x0, y, x0 + seg_w, y + height)
        if i < filled and filled > 0:
            # Gradiente do cinza claro ao preto, quantizado em 4 níveis
            t = i / max(1, filled - 1) if filled > 1 else 1
            raw = 120 - 120 * t
            shade = min(levels, key=lambda v: abs(v - raw))
            draw.rounded_rectangle(box, radius=4, fill=shade)
        else:
            draw.rounded_rectangle(box, radius=4, outline=0, width=2)


def draw_cover(img, draw, art_url, box):
    """Desenha a capa (file:// ou http/https) ou uma nota musical."""
    x0, y0, x1, y1 = box
    size = x1 - x0
    cover = None
    try:
        if art_url.lower().startswith("file://"):
            path = urllib.parse.unquote(urllib.parse.urlparse(art_url).path)
            cover = Image.open(path)
        elif art_url.lower().startswith(("http://", "https://")):
            req = urllib.request.Request(
                art_url, headers={"User-Agent": "Mozilla/5.0"}
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                cover = Image.open(BytesIO(resp.read()))
    except Exception:
        cover = None

    if cover is not None:
        try:
            cover = ImageOps.fit(cover.convert("L"), (size, size))
            img.paste(cover, (x0, y0))
            draw.rounded_rectangle(box, radius=10, outline=0, width=3)
            return
        except Exception:
            pass
    # Fallback: nota musical centralizada sem retângulo agressivo
    draw_music_note(draw, (x0 + x1) / 2, (y0 + y1) / 2 + 10, s=size * 0.3)


def create_dashboard():
    """Gera a imagem do painel (800x600, tons de cinza) e salva em TEMP_IMG."""
    data = load_panel_data()
    img = Image.new("L", (WIDTH, HEIGHT), color=255)
    draw = ImageDraw.Draw(img)
    # Texto 1-bit (sem anti-aliasing): nítido no e-ink, sem "amassado"
    draw.fontmode = "1"

    f_time = load_font(FONT_HANDJET, 140, {"Weight": CLOCK_WGHT, "Element Grid": CLOCK_ELGR, "Element Shape": CLOCK_ELSH})
    f_temp = load_font(FONT_NUNITO, 74, {"Weight": 800})
    f_bold = load_font(FONT_NUNITO, 26, {"Weight": 700})
    f_semi = load_font(FONT_NUNITO, 22, {"Weight": 600})
    f_reg = load_font(FONT_NUNITO, 20, {"Weight": 500})
    f_small = load_font(FONT_NUNITO, 16, {"Weight": 500})
    f_player_title = load_font(FONT_NUNITO, 20, {"Weight": 700})
    f_player_artist = load_font(FONT_NUNITO, 18, {"Weight": 500})

    # Moldura externa arredondada
    draw.rounded_rectangle((6, 6, WIDTH - 7, HEIGHT - 7), radius=26, outline=0, width=3)

    now = datetime.datetime.now()

    # ---------- Card 1: Relógio (topo esquerda) ----------
    card(draw, (24, 24, 420, 216))
    paste_squished_text(img, now.strftime("%H:%M"), f_time, (222, 112))
    data_str = f"{DIAS_SEMANA[now.weekday()]}, {now.day} de {MESES[now.month]}"
    draw.text((222, 176), data_str, font=f_bold, fill=0, anchor="ma")

    # ---------- Card 2: Clima (baixo esquerda) ----------
    card(draw, (24, 234, 420, 576))
    weather = get_weather(data)
    if weather:
        draw.text((44, 246), f"{weather['temp']}°C", font=f_temp, fill=0)
        icon_for_code(weather["code"])(draw, 356, 286, r=34)
        cond = WMO_CONDITIONS.get(weather["code"], "—")
        draw.text((44, 330), cond, font=f_semi, fill=0)
        draw.text((44, 362), f"Umidade: {weather['humidity']}%", font=f_reg, fill=0)
        draw.line((44, 398, 400, 398), fill=0, width=2)
        for i, (label, temp, code) in enumerate(weather["timeboxes"]):
            cx = 104 + i * 118
            draw.text((cx, 410), label, font=f_reg, fill=0, anchor="ma")
            icon_for_code(code)(draw, cx, 452, r=15)
            t = f"{temp}°"
            draw.text((cx, 486), t, font=f_reg, fill=0, anchor="ma")
    else:
        draw.text((44, 260), "Clima indisponível", font=f_bold, fill=0)
        draw.text((44, 300), "(sem localização — defina lat/lon em", font=f_reg, fill=0)
        draw.text((44, 326), "panel_data.json)", font=f_reg, fill=0)

    # ---------- Card 3: Uso do OpenCode (topo direita) ----------
    card(draw, (440, 24, 776, 340))
    draw.text((460, 44), "USO DO OPENCODE", font=f_bold, fill=0)
    # Ao vivo via serviço local do OpenCode; fallback: panel_data.json
    metrics = get_opencode_usage() or data.get("opencode", [])
    y0 = 92
    for metric in metrics:
        draw.text((460, y0), clean_text(metric.get("label", "")), font=f_semi, fill=0)
        resets = fmt_resets(metric.get("resets_at"))
        if resets:
            draw.text((752 - draw.textlength(resets, font=f_small), y0 + 4),
                      resets, font=f_small, fill=0)
        draw_usage_bar(draw, 460, y0 + 30, int(metric.get("percent", 0)),
                       total_width=210)
        pct_str = f"{int(metric.get('percent', 0))}%"
        draw.text((752 - draw.textlength(pct_str, font=f_semi), y0 + 30), pct_str,
                  font=f_semi, fill=0)
        y0 += 78

    # ---------- Card 4: Player (baixo direita) ----------
    card(draw, (440, 358, 776, 576))
    draw.text((460, 376), "TOCANDO AGORA", font=f_bold, fill=0)
    media = get_media_info()
    draw_cover(img, draw, (media or {}).get("art_url", ""), (458, 416, 586, 544))
    if media and (media.get("title") or media.get("artist")):
        tx, tw = 600, 156
        lines = wrap_text(draw, media.get("title", ""), f_player_title, tw, max_lines=3)
        artist_lines = wrap_text(draw, media.get("artist", ""), f_player_artist,
                                 tw, max_lines=2)
        block_h = len(lines) * 24 + (6 + len(artist_lines) * 22 if artist_lines else 0)
        ty = 416 + max(0, (128 - block_h) // 2)
        for ln in lines:
            draw.text((tx, ty), ln, font=f_player_title, fill=0)
            ty += 24
        ty += 6
        for ln in artist_lines:
            draw.text((tx, ty), ln, font=f_player_artist, fill=0)
            ty += 22
    elif media and media.get("error"):
        draw.text((600, 460), "Sem player", font=f_reg, fill=0)
    else:
        draw.text((600, 460), "Nada tocando", font=f_reg, fill=0)

    img.save(TEMP_IMG)


# ============================================================
# Envio para o Kindle
# ============================================================

def run_cmd(cmd, timeout=30):
    """Executa um comando externo retornando (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"Comando não encontrado: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Timeout ao executar: {cmd[0]}"


def send_to_kindle():
    """Rotaciona a imagem, envia via SCP e redesenha a tela do Kindle."""
    rotated_img = Image.open(TEMP_IMG).rotate(90, expand=True)
    rotated_img.save(TEMP_IMG_ROTATED)

    code, _, err = run_cmd(
        ["scp", "-q", TEMP_IMG_ROTATED, f"root@{KINDLE_IP}:{KINDLE_IMG_PATH}"],
        timeout=30,
    )
    if code != 0:
        return f"SCP falhou: {err.strip()}"

    # eips desenha a imagem; -w gc16 força um refresh limpo.
    # O suporte a -w varia entre firmwares — remova se necessário.
    code, _, err = run_cmd(
        ["ssh", f"root@{KINDLE_IP}",
         f"/usr/sbin/eips -c && /usr/sbin/eips -g {KINDLE_IMG_PATH} -w gc16"],
        timeout=30,
    )
    if code != 0:
        return f"SSH/eips falhou: {err.strip()}"
    return ""


def update_once():
    """Executa um ciclo completo de atualização. Retorna mensagem de erro."""
    global last_update, loop_count, last_error
    try:
        create_dashboard()
        err = send_to_kindle()
    except Exception as exc:  # rede, imagem corrompida, etc.
        err = f"Erro inesperado: {exc}"
    loop_count += 1
    last_update = datetime.datetime.now().strftime("%H:%M:%S")
    last_error = err
    return err


# ============================================================
# TUI
# ============================================================

def get_key(timeout):
    """Lê uma tecla de forma não bloqueante (terminal já em cbreak)."""
    rlist, _, _ = select.select([sys.stdin], [], [], timeout)
    if rlist:
        return sys.stdin.read(1).lower()
    return ""


def draw_interface():
    """Desenha o painel de controle no terminal."""
    os.system("clear")
    print("=" * 50)
    print(" 🖥️  KINDLE DASHBOARD - PAINEL DE CONTROLE")
    print("=" * 50)
    status = "⏸️  PAUSADO" if is_paused else "▶️  RODANDO"
    print(f" Status: {status}")
    print(f" Última atualização: {last_update}")
    print(f" Atualizações no Kindle: {loop_count}")
    print(f" IP do Kindle: {KINDLE_IP}")
    print(f" Último erro: {last_error or 'nenhum'}")
    print("-" * 50)
    print(" Controles:")
    print(" [P] Pausar / Retomar atualização")
    print(" [Q] Sair do programa")
    print("=" * 50)


def main():
    global is_paused, loop_count

    parser = argparse.ArgumentParser(
        description="Envia um painel de informações estático ao Kindle via USB."
    )
    parser.add_argument(
        "--once", action="store_true",
        help="Executa uma única atualização e sai (ideal para cron).",
    )
    parser.add_argument(
        "--interval", type=int, default=INTERVAL,
        help=f"Intervalo em segundos entre atualizações (padrão: {INTERVAL}).",
    )
    args = parser.parse_args()

    if args.once:
        err = update_once()
        if err:
            print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {err}")
            return 1
        print(
            f"[{datetime.datetime.now().strftime('%H:%M:%S')}] "
            "Painel horizontal atualizado!"
        )
        return 0

    # Modo loop com TUI: ativa cbreak uma única vez e restaura ao sair.
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    tty.setcbreak(fd)
    try:
        while True:
            draw_interface()

            if not is_paused:
                update_once()
                if not last_error:
                    print(
                        f"[{last_update}] Painel horizontal atualizado!"
                    )
                draw_interface()  # Mostra o resultado do ciclo
            for _ in range(max(1, args.interval * 2)):
                key = get_key(0.5)
                if key == "q":
                    print("\nSaindo do painel...")
                    return 0
                if key == "p":
                    is_paused = not is_paused
                    draw_interface()
    except KeyboardInterrupt:
        print("\nInterrompido pelo usuário. Saindo...")
        return 0
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        os.system("clear")


if __name__ == "__main__":
    sys.exit(main())
