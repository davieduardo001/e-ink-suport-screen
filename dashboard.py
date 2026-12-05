#!/usr/bin/env python3
"""
Kindle Dashboard — painel de informações estático (relógio, clima, mídia)
enviado a um Kindle com jailbreak via rede USB (USBNetLite) usando SSH/SCP.

Modos de uso:
  Loop com TUI (padrão):  python3 dashboard.py
  Uma única atualização:  python3 dashboard.py --once   (ideal para cron)

Controles da TUI (exclusivos de Linux/macOS, via termios):
  [P] Pausar / Retomar atualizações
  [R] Atualizar agora (sob demanda)
  [J] Rotacionar a tela do Kindle (4 modos)
  [<] [>] Alternar entre Home e Calendar
  "[", "]" Mês anterior / próximo (no Calendar)
  [T] Voltar ao mês atual (no Calendar)
  [Q] Sair do programa

Nota: use OU o loop com TUI OU o cron com --once. Nunca os dois ao mesmo
tempo, para não gerar transferências SSH/SCP concorrentes.
"""

import argparse
import calendar
import datetime
import json
import math
import os
import re
import select
import shutil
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

# Orientações: o framebuffer do Kindle é 600x800 (retrato). A "direção" é
# só a rotação aplicada à imagem antes de enviar.
ORIENTATION_MODES = [
    "landscape_right",   # atual: layout 800x600 -> rotate(90)
    "portrait",          # em pé: layout 600x800 -> rotate(0)
    "landscape_left",    # horizontal invertido -> rotate(270)
    "portrait_flip",     # cabeça para baixo: 600x800 -> rotate(180)
]
ORIENTATION_LABELS = {
    "landscape_right": "Horizontal direita (atual)",
    "portrait": "Em pé (retrato)",
    "landscape_left": "Horizontal esquerda (invertido)",
    "portrait_flip": "Cabeça para baixo",
}
ORIENTATION_ROTATION = {
    "landscape_right": 90,
    "portrait": 0,
    "landscape_left": 270,
    "portrait_flip": 180,
}

# Telas: a home é o dashboard atual; a segunda é o calendário do mês.
SCREENS = ["home", "calendar"]
SCREEN_LABELS = {
    "home": "Home",
    "calendar": "Calendar",
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Fonte única: JetBrains Mono (OFL, variável wght 100–800)
FONT_TEXT = os.path.join(BASE_DIR, "assets", "fonts", "JetBrainsMono[wght].ttf")
DATA_FILE = os.path.join(BASE_DIR, "panel_data.json")
# Anotações do calendário: um Markdown por mês (YYYY-MM.md). A pasta real é
# ignorada pelo git; a versão versionada fica em .anotacoes-exemplo/.
NOTES_DIR = os.path.join(BASE_DIR, ".anotacoes")
NOTES_EXAMPLE_DIR = os.path.join(BASE_DIR, ".anotacoes-exemplo")

# Datas em inglês sem depender do locale do sistema
WEEKDAYS = [
    "Monday", "Tuesday", "Wednesday",
    "Thursday", "Friday", "Saturday", "Sunday",
]
MONTHS = [
    "", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
WEEKDAY_ABBR = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]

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
        "orientation": "landscape_right",
        "screen": "home",
        "calendar_month": "",
        "art_cache": {},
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


def get_orientation(data=None):
    """Retorna a orientação salva (ou o padrão, se inválida)."""
    data = data if data is not None else load_panel_data()
    orientation = data.get("orientation")
    return orientation if orientation in ORIENTATION_MODES else ORIENTATION_MODES[0]


def orientation_label(orientation):
    return ORIENTATION_LABELS.get(orientation, orientation)


def cycle_orientation():
    """Avança para o próximo modo de orientação e persiste no JSON."""
    data = load_panel_data()
    current = get_orientation(data)
    nxt = ORIENTATION_MODES[(ORIENTATION_MODES.index(current) + 1) % len(ORIENTATION_MODES)]
    data["orientation"] = nxt
    save_panel_data(data)
    return nxt


def get_screen(data=None):
    """Retorna a tela salva (ou 'home', se inválida)."""
    data = data if data is not None else load_panel_data()
    screen = data.get("screen")
    return screen if screen in SCREENS else SCREENS[0]


def screen_label(screen):
    return SCREEN_LABELS.get(screen, screen)


def cycle_screen(step=1):
    """Avança/volta uma tela no ciclo Home ↔ Calendar e persiste no JSON."""
    data = load_panel_data()
    current = get_screen(data)
    nxt = SCREENS[(SCREENS.index(current) + step) % len(SCREENS)]
    data["screen"] = nxt
    save_panel_data(data)
    return nxt


# --- Anotações do calendário (.anotacoes/YYYY-MM.md) ---

# Linha com bullet ("- 26: ...") ou título ("## 26/12/2026 — ...")
NOTE_ENTRY_RE = re.compile(r"^\s*(?:[-*+]\s+|#{1,6}\s+)(.+)$")
# Formato brasileiro: 26, 26/12 ou 26/12/2026, seguido de separador.
NOTE_BR_RE = re.compile(
    r"^(\d{1,2})(?:/(\d{1,2}))?(?:/(\d{4}))?\s*[:\-–—|]\s*(.+)$"
)
# Formato ISO: 2026-12-26, seguido de separador.
NOTE_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})\s*[:\-–—|]\s*(.+)$")


def notes_file_path(year, month, example=False):
    """Caminho do Markdown de anotações do mês (real ou de exemplo)."""
    folder = NOTES_EXAMPLE_DIR if example else NOTES_DIR
    return os.path.join(folder, f"{year:04d}-{month:02d}.md")


def parse_note_line(line, year, month):
    """Interpreta uma linha de anotação; retorna (dia, texto) ou None."""
    entry = NOTE_ENTRY_RE.match(line)
    if not entry:
        return None
    body = entry.group(1).strip()

    iso = NOTE_ISO_RE.match(body)
    if iso:
        note_year, note_month = int(iso.group(1)), int(iso.group(2))
        day, label = int(iso.group(3)), iso.group(4).strip()
    else:
        br = NOTE_BR_RE.match(body)
        if not br:
            return None
        day = int(br.group(1))
        note_month = int(br.group(2)) if br.group(2) else month
        note_year = int(br.group(3)) if br.group(3) else year
        label = br.group(4).strip()

    if (note_year, note_month) != (year, month):
        return None
    if not (1 <= day <= 31) or not label:
        return None
    return day, label


def load_month_notes(year, month):
    """Lê .anotacoes/YYYY-MM.md e devolve {dia: [textos]}."""
    notes = {}
    path = notes_file_path(year, month)
    if not os.path.exists(path):
        return notes
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                parsed = parse_note_line(line, year, month)
                if parsed:
                    day, label = parsed
                    notes.setdefault(day, []).append(label)
    except OSError:
        return {}
    return notes


def get_calendar_month(data=None):
    """Retorna (ano, mês) visualizados no calendário; padrão: mês atual."""
    data = data if data is not None else load_panel_data()
    raw = data.get("calendar_month")
    if isinstance(raw, str):
        match = re.match(r"^(\d{4})-(\d{2})$", raw)
        if match:
            year, month = int(match.group(1)), int(match.group(2))
            if 1 <= month <= 12:
                return year, month
    today = datetime.date.today()
    return today.year, today.month


def set_calendar_month(year, month):
    """Persiste o mês visualizado, normalizando meses fora de 1..12."""
    index = int(year) * 12 + (int(month) - 1)
    year, month = divmod(index, 12)
    month += 1
    data = load_panel_data()
    data["calendar_month"] = f"{year:04d}-{month:02d}"
    save_panel_data(data)
    return year, month


def step_calendar_month(step):
    """Avança/volta o mês visualizado e persiste no JSON."""
    year, month = get_calendar_month()
    return set_calendar_month(year, month + step)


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
    0: "Clear sky", 1: "Mostly sunny", 2: "Partly cloudy",
    3: "Overcast", 45: "Fog", 48: "Fog", 51: "Light drizzle",
    53: "Drizzle", 55: "Drizzle", 61: "Light rain", 63: "Rain",
    65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 80: "Showers",
    81: "Showers", 82: "Heavy showers", 85: "Snow", 86: "Snow",
    95: "Thunderstorm", 96: "Thunderstorm", 99: "Thunderstorm",
}

# Frases do dia: rotacionam por dia do ano; sobrescreva em panel_data.json
# com "phrases": [{"text": "...", "author": "..."}]
BUILTIN_PHRASES = [
    {"text": "Stay hungry, stay foolish.", "author": "Steve Jobs"},
    {"text": "Talk is cheap. Show me the code.", "author": "Linus Torvalds"},
    {"text": "Simplicity is the soul of efficiency.", "author": "Austin Freeman"},
    {"text": "Make it work, make it right, make it fast.", "author": "Kent Beck"},
    {"text": "The best way to predict the future is to invent it.", "author": "Alan Kay"},
    {"text": "Programs must be written for people to read.", "author": "Harold Abelson"},
    {"text": "Simplicity is prerequisite for reliability.", "author": "Edsger W. Dijkstra"},
    {"text": "First, solve the problem. Then, write the code.", "author": "John Johnson"},
    {"text": "Experience is the name everyone gives to their mistakes.", "author": "Oscar Wilde"},
    {"text": "Quality is not an act, it is a habit.", "author": "Aristotle"},
    {"text": "Well begun is half done.", "author": "Aristotle"},
    {"text": "Action is the foundational key to all success.", "author": "Pablo Picasso"},
    {"text": "Perfection is achieved when there is nothing left to take away.", "author": "Antoine de Saint-Exupéry"},
    {"text": "The only way to do great work is to love what you do.", "author": "Steve Jobs"},
]


def get_phrase(data):
    """Frase do dia: rotação diária; use 'phrases' no panel_data.json para customizar."""
    user_list = data.get("phrases") or []
    idx = datetime.date.today().timetuple().tm_yday
    if user_list:
        item = user_list[idx % len(user_list)]
        if isinstance(item, str):
            return {"text": item, "author": ""}
        return {"text": item.get("text", ""), "author": item.get("author", "")}
    return BUILTIN_PHRASES[idx % len(BUILTIN_PHRASES)]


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
    """Converte o timestamp de reset em tempo restante: '1d 11h' ou '1h 23m'.

    Regra: >= 24h mostra dias + horas; abaixo disso, horas + minutos.
    """
    if not resets_at_ms:
        return ""
    delta = resets_at_ms / 1000 - time.time()
    if delta <= 60:
        return "now"
    total_hours = int(delta // 3600)
    days = total_hours // 24
    hours = total_hours % 24
    minutes = int((delta % 3600) // 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def get_weather(data):
    """Clima via Open-Meteo (sem API key): temperatura e umidade atuais."""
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
        "&current=temperature_2m,relative_humidity_2m,weather_code&timezone=auto"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            j = json.loads(resp.read().decode())
        cur = j["current"]
        return {
            "temp": round(cur["temperature_2m"]),
            "humidity": round(cur["relative_humidity_2m"]),
            "code": int(cur["weather_code"]),
        }
    except Exception:
        return None


def get_media_info():
    """Busca artista, título, capa e status de qualquer player via MPRIS."""
    # Separador ASCII US (0x1f): títulos podem conter "|", quebrando um split simples.
    sep = "\x1f"
    code, out, err = run_cmd(
        ["playerctl", "metadata",
         "--format", sep.join(
             ["{{artist}}", "{{title}}", "{{mpris:artUrl}}",
              "{{status}}", "{{xesam:url}}"]
         )],
        timeout=5,
    )
    if code == 0:
        parts = out.strip().split(sep)
        if len(parts) >= 2 and (parts[0] or parts[1]):
            return {
                "artist": clean_text(parts[0]),
                "title": clean_text(parts[1]),
                "art_url": parts[2].strip() if len(parts) > 2 else "",
                "status": parts[3].strip() if len(parts) > 3 else "",
                "url": parts[4].strip() if len(parts) > 4 else "",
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

def fetch_youtube_thumb(title, artist):
    """Busca o vídeo no YouTube e retorna a URL da thumbnail (sem API key)."""
    query = urllib.parse.quote_plus(f"{artist} {title}".strip())
    url = f"https://www.youtube.com/results?search_query={query}&hl=en"
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode("utf-8", "ignore")
        match = re.search(r"watch\?v=([A-Za-z0-9_-]{11})", html)
        if match:
            return f"https://i.ytimg.com/vi/{match.group(1)}/hqdefault.jpg"
    except Exception:
        pass
    return None


def youtube_video_id(url):
    """Extrai o ID de 11 caracteres de uma URL do YouTube."""
    match = re.search(
        r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})", url or ""
    )
    return match.group(1) if match else None


def thumb_from_youtube_url(url):
    """Extrai a thumbnail de uma URL watch?v=... do YouTube, se houver."""
    vid = youtube_video_id(url)
    if vid:
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    return None


def fetch_channel_avatar(video_id):
    """Foto (avatar) do canal dono do vídeo, direto da página do YouTube.

    O avatar fica em yt3.ggpht.com e aparece no videoOwnerRenderer do HTML.
    Pedimos a versão =s400 para ficar nítida no quadrado da capa.
    """
    if not video_id:
        return None
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode("utf-8", "ignore")
        match = re.search(
            r'"videoOwnerRenderer":\{.{0,1500}?"thumbnails":\[\{"url":"'
            r'(https://yt3\.ggpht\.com/[^"]+)"',
            html, re.S,
        )
        if not match:
            # fallback: primeiro avatar do canal presente na página
            match = re.search(
                r"(https://yt3\.ggpht\.com/[A-Za-z0-9_\-%/=.\?]+)", html
            )
        if match:
            return re.sub(r"=s\d+.*$", "=s400-c-k-c0x0", match.group(1))
    except Exception:
        pass
    return None


def resolve_art_url(media, data):
    """Resolve a capa: foto do canal (YouTube), art_url do player ou thumbnail."""
    if not media:
        return ""
    cache = data.setdefault("art_cache", {})
    key = f"{media.get('artist', '')}|{media.get('title', '')}"
    video_id = youtube_video_id(media.get("url", ""))

    # 1) Tocando YouTube: foto do canal (preferência do painel).
    if video_id:
        channel_key = f"channel:{video_id}"
        if channel_key in cache:
            return cache[channel_key]
        avatar = fetch_channel_avatar(video_id)
        if avatar:
            cache[channel_key] = avatar
            while len(cache) > 50:  # mantém as 50 mais recentes
                cache.pop(next(iter(cache)))
            save_panel_data(data)
            return avatar

    # 2) Capa fornecida pelo player (arquivo local existente ou http).
    local = media.get("art_url", "")
    if local.lower().startswith("file://"):
        path = urllib.parse.unquote(urllib.parse.urlparse(local).path)
        if os.path.exists(path):
            return local
    elif local.lower().startswith(("http://", "https://")):
        return local

    # 3) Cache por faixa, thumbnail do vídeo ou busca "artista + título".
    if key in cache:
        return cache[key]
    thumb = thumb_from_youtube_url(media.get("url", ""))
    if not thumb and media.get("title"):
        thumb = fetch_youtube_thumb(media.get("title", ""), media.get("artist", ""))
    if thumb:
        cache[key] = thumb
        while len(cache) > 50:
            cache.pop(next(iter(cache)))
        save_panel_data(data)
    return thumb or ""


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


def text_ink_box(draw, text, font):
    """Bounding box da tinta real do texto (independente das métricas do anchor)."""
    return draw.textbbox((0, 0), text, font=font)


def draw_text_vcenter(draw, x, cy, text, font, fill=0):
    """Desenha texto à esquerda centralizando a tinta real no eixo vertical cy."""
    box = text_ink_box(draw, text, font)
    draw.text((x, cy - (box[1] + box[3]) / 2), text, font=font, fill=fill)


def draw_text_vcenter_right(draw, right, cy, text, font, fill=0):
    """Desenha texto à direita centralizando a tinta real no eixo vertical cy."""
    box = text_ink_box(draw, text, font)
    width = box[2] - box[0]
    draw.text((right - width - box[0], cy - (box[1] + box[3]) / 2),
              text, font=font, fill=fill)


def draw_text_center_ink(draw, cx, cy, text, font, fill=0):
    """Centraliza a tinta real do texto nos dois eixos em (cx, cy)."""
    box = text_ink_box(draw, text, font)
    width = box[2] - box[0]
    height = box[3] - box[1]
    draw.text((cx - width / 2 - box[0], cy - height / 2 - box[1]),
              text, font=font, fill=fill)


def draw_lines_vcenter(draw, x, cy, lines, gap=12):
    """Desenha várias linhas centralizando o bloco inteiro no eixo cy."""
    metrics = []
    for text, font in lines:
        box = text_ink_box(draw, text, font)
        metrics.append((text, font, box[1], box[3]))
    total = sum(bottom - top for _, _, top, bottom in metrics)
    total += gap * max(0, len(metrics) - 1)
    cursor = cy - total / 2
    for text, font, top, bottom in metrics:
        draw.text((x, cursor - top), text, font=font, fill=0)
        cursor += (bottom - top) + gap


# --- Ícones desenhados (primitives 1-bit) ---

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
    """Gera a imagem da tela/orientação salvas e grava em TEMP_IMG."""
    data = load_panel_data()
    portrait = get_orientation(data) in ("portrait", "portrait_flip")
    if get_screen(data) == "calendar":
        if portrait:
            create_calendar_portrait(data)
        else:
            create_calendar_landscape(data)
    elif portrait:
        create_portrait_dashboard(data)
    else:
        create_landscape_dashboard(data)


def create_landscape_dashboard(data):
    """Layout horizontal 800x600 (modo atual)."""
    img = Image.new("L", (WIDTH, HEIGHT), color=255)
    draw = ImageDraw.Draw(img)
    # Texto 1-bit (sem anti-aliasing): nítido no e-ink, sem "amassado"
    draw.fontmode = "1"

    f_time = load_font(FONT_TEXT, 100, {"Weight": 800})
    f_temp = load_font(FONT_TEXT, 84, {"Weight": 800})
    f_bold = load_font(FONT_TEXT, 26, {"Weight": 700})
    f_semi = load_font(FONT_TEXT, 22, {"Weight": 600})
    f_reg = load_font(FONT_TEXT, 20, {"Weight": 500})
    f_label = load_font(FONT_TEXT, 20, {"Weight": 600})
    f_small = load_font(FONT_TEXT, 13, {"Weight": 500})
    f_quote = load_font(FONT_TEXT, 22, {"Weight": 600})
    f_player_title = load_font(FONT_TEXT, 20, {"Weight": 700})
    f_player_artist = load_font(FONT_TEXT, 18, {"Weight": 500})

    # Moldura externa arredondada
    draw.rounded_rectangle((6, 6, WIDTH - 7, HEIGHT - 7), radius=26, outline=0, width=3)

    now = datetime.datetime.now()

    # ---------- Card 1: Relógio (topo esquerda) ----------
    card(draw, (24, 24, 420, 216))
    draw.text((222, 100), now.strftime("%H:%M"), font=f_time, fill=0, anchor="mm")
    date_str = f"{WEEKDAYS[now.weekday()]}, {MONTHS[now.month]} {now.day}"
    draw.text((222, 176), date_str, font=f_bold, fill=0, anchor="ma")

    # ---------- Card 2: Clima compacto (esquerda, meio) ----------
    card(draw, (24, 234, 420, 386))
    weather = get_weather(data)
    if weather:
        # Temperatura e bloco de condição/umidade compartilham o mesmo eixo
        # óptico (centro do card), corrigindo a sensação de temperatura "alta".
        mid_y = (234 + 386) / 2
        draw_text_vcenter(draw, 44, mid_y, f"{weather['temp']}°C", f_temp)
        draw_lines_vcenter(draw, 252, mid_y, [
            (WMO_CONDITIONS.get(weather["code"], "—"), f_label),
            (f"Humidity: {weather['humidity']}%", f_reg),
        ], gap=12)
    else:
        draw.text((44, 268), "Weather unavailable", font=f_bold, fill=0)
        draw.text((44, 304), "(no location — set lat/lon in panel_data.json)",
                  font=f_reg, fill=0)

    # ---------- Card 3: Phrase of the day (esquerda, base) ----------
    card(draw, (24, 404, 420, 576))
    phrase = get_phrase(data)
    draw.text((44, 424), "PHRASE OF THE DAY", font=f_bold, fill=0)
    lines = wrap_text(draw, f"“{phrase.get('text', '')}”", f_quote, 356, max_lines=4)
    ty = 464
    for ln in lines:
        draw.text((44, ty), ln, font=f_quote, fill=0)
        ty += 28
    author = phrase.get("author", "")
    if author:
        draw.text((44, ty + 4), f"— {author}", font=f_reg, fill=0)

    # ---------- Card 3: Uso do OpenCode (topo direita) ----------
    card(draw, (440, 24, 776, 340))
    draw.text((460, 44), "OPENCODE USAGE", font=f_bold, fill=0)
    # Ao vivo via serviço local do OpenCode; fallback: panel_data.json
    metrics = get_opencode_usage() or data.get("opencode", [])
    y0 = 92
    for metric in metrics:
        draw.text((460, y0), clean_text(metric.get("label", "")), font=f_label, fill=0)
        resets = fmt_resets(metric.get("resets_at"))
        if resets:
            draw.text((752 - draw.textlength(resets, font=f_small), y0 + 6),
                      resets, font=f_small, fill=0)
        draw_usage_bar(draw, 460, y0 + 30, int(metric.get("percent", 0)),
                       total_width=210)
        pct_str = f"{int(metric.get('percent', 0))}%"
        draw.text((752 - draw.textlength(pct_str, font=f_semi), y0 + 30), pct_str,
                  font=f_semi, fill=0)
        y0 += 78

    # ---------- Card 4: Player (baixo direita) ----------
    card(draw, (440, 358, 776, 576))
    draw.text((460, 376), "NOW PLAYING", font=f_bold, fill=0)
    media = get_media_info()
    art_url = resolve_art_url(media, data)
    draw_cover(img, draw, art_url, (458, 416, 586, 544))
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
        draw.text((600, 460), "No player", font=f_reg, fill=0)
    else:
        draw.text((600, 460), "No Music", font=f_reg, fill=0)

    img.save(TEMP_IMG)


def create_portrait_dashboard(data):
    """Layout retrato 600x800, sem títulos de card (economiza espaço)."""
    w, h = 600, 800
    img = Image.new("L", (w, h), color=255)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"

    f_time = load_font(FONT_TEXT, 100, {"Weight": 800})
    f_temp = load_font(FONT_TEXT, 64, {"Weight": 800})
    f_date = load_font(FONT_TEXT, 26, {"Weight": 700})
    f_semi = load_font(FONT_TEXT, 20, {"Weight": 600})
    f_reg = load_font(FONT_TEXT, 19, {"Weight": 500})
    f_label = load_font(FONT_TEXT, 20, {"Weight": 600})
    f_small = load_font(FONT_TEXT, 13, {"Weight": 500})
    f_quote = load_font(FONT_TEXT, 19, {"Weight": 600})
    f_player_title = load_font(FONT_TEXT, 22, {"Weight": 700})
    f_player_artist = load_font(FONT_TEXT, 18, {"Weight": 500})

    # Moldura externa arredondada
    draw.rounded_rectangle((6, 6, w - 7, h - 7), radius=26, outline=0, width=3)

    now = datetime.datetime.now()

    # ---------- Relógio (topo, largura total) ----------
    card(draw, (24, 24, 576, 174))
    draw.text((300, 84), now.strftime("%H:%M"), font=f_time, fill=0, anchor="mm")
    date_str = f"{WEEKDAYS[now.weekday()]}, {MONTHS[now.month]} {now.day}"
    draw.text((300, 136), date_str, font=f_date, fill=0, anchor="ma")

    # ---------- Clima (esquerda, meio; sem título) ----------
    card(draw, (24, 188, 294, 358))
    weather = get_weather(data)
    if weather:
        draw.text((44, 248), f"{weather['temp']}°C", font=f_temp, fill=0, anchor="lm")
        cond = WMO_CONDITIONS.get(weather["code"], "—")
        draw.text((44, 296), cond, font=f_semi, fill=0)
        draw.text((44, 324), f"Humidity: {weather['humidity']}%", font=f_reg, fill=0)
    else:
        draw.text((44, 250), "Weather", font=f_semi, fill=0)
        draw.text((44, 278), "unavailable", font=f_semi, fill=0)

    # ---------- Frase do dia (direita, meio; sem título) ----------
    card(draw, (306, 188, 576, 358))
    phrase = get_phrase(data)
    lines = wrap_text(draw, f"“{phrase.get('text', '')}”", f_quote, 230, max_lines=4)
    ty = 208
    for ln in lines:
        draw.text((326, ty), ln, font=f_quote, fill=0)
        ty += 24
    author = phrase.get("author", "")
    if author:
        draw.text((326, ty + 4), f"— {author}", font=f_reg, fill=0)

    # ---------- Uso do OpenCode (sem título; barra abaixo do label) ----------
    card(draw, (24, 372, 576, 562))
    metrics = get_opencode_usage() or data.get("opencode", [])
    y0 = 392
    for metric in metrics:
        draw.text((44, y0), clean_text(metric.get("label", "")), font=f_label, fill=0)
        resets = fmt_resets(metric.get("resets_at"))
        if resets:
            draw.text((556 - draw.textlength(resets, font=f_small), y0 + 4),
                      resets, font=f_small, fill=0)
        draw_usage_bar(draw, 44, y0 + 28, int(metric.get("percent", 0)),
                       total_width=360)
        pct_str = f"{int(metric.get('percent', 0))}%"
        draw.text((556 - draw.textlength(pct_str, font=f_semi), y0 + 26), pct_str,
                  font=f_semi, fill=0)
        y0 += 56

    # ---------- Player (base, largura total; sem título) ----------
    card(draw, (24, 576, 576, 776))
    media = get_media_info()
    art_url = resolve_art_url(media, data)
    draw_cover(img, draw, art_url, (44, 596, 174, 726))
    if media and (media.get("title") or media.get("artist")):
        tx, tw = 192, 360
        lines = wrap_text(draw, media.get("title", ""), f_player_title, tw, max_lines=3)
        artist_lines = wrap_text(draw, media.get("artist", ""), f_player_artist,
                                 tw, max_lines=2)
        block_h = len(lines) * 26 + (6 + len(artist_lines) * 22 if artist_lines else 0)
        ty = 596 + max(0, (130 - block_h) // 2)
        for ln in lines:
            draw.text((tx, ty), ln, font=f_player_title, fill=0)
            ty += 26
        ty += 6
        for ln in artist_lines:
            draw.text((tx, ty), ln, font=f_player_artist, fill=0)
            ty += 22
    elif media and media.get("error"):
        draw.text((192, 650), "No player", font=f_reg, fill=0)
    else:
        draw.text((192, 650), "No Music", font=f_reg, fill=0)

    img.save(TEMP_IMG)


# ============================================================
# Tela de calendário
# ============================================================

def draw_calendar_header(draw, box, now, f_label, f_time):
    """Card do topo: label da tela à esquerda e hora pequena à direita."""
    x0, y0, x1, y1 = box
    cy = (y0 + y1) / 2
    draw_text_vcenter(draw, x0 + 20, cy, "CALENDAR", f_label)
    draw_text_vcenter_right(draw, x1 - 20, cy, now.strftime("%H:%M"), f_time)


def draw_month_grid(draw, box, year, month, today, note_days,
                    f_title, f_weekday, f_day):
    """Mês/ano, cabeçalho dos dias e grade fixa de 6 semanas.

    Destaca o dia de hoje (só quando o mês visualizado é o atual) e desenha
    um ponto abaixo dos dias que têm anotação.
    """
    x0, y0, x1, y1 = box
    pad_x = (x1 - x0) * 0.045
    gx0, gx1 = x0 + pad_x, x1 - pad_x
    col_w = (gx1 - gx0) / 7

    draw_text_center_ink(draw, (x0 + x1) / 2, y0 + 44,
                         f"{MONTHS[month]} {year}", f_title)

    header_cy = y0 + 104
    for i, name in enumerate(WEEKDAY_ABBR):
        draw_text_center_ink(draw, gx0 + col_w * (i + 0.5), header_cy,
                             name, f_weekday)

    grid_top = y0 + 136
    grid_bottom = y1 - 18
    row_h = (grid_bottom - grid_top) / 6
    is_current = (today.year == year and today.month == month)
    weeks = calendar.Calendar(firstweekday=0).monthdayscalendar(year, month)
    for r in range(6):
        for c in range(7):
            day = weeks[r][c] if r < len(weeks) else 0
            if not day:
                continue
            cx = gx0 + col_w * (c + 0.5)
            cy = grid_top + row_h * (r + 0.5)
            cell = min(col_w, row_h)
            is_today = is_current and day == today.day
            if is_today:
                size = cell * 0.76
                draw.rounded_rectangle(
                    (cx - size / 2, cy - size / 2,
                     cx + size / 2, cy + size / 2),
                    radius=size * 0.24, fill=0,
                )
                draw_text_center_ink(draw, cx, cy, str(day), f_day, fill=255)
            else:
                draw_text_center_ink(draw, cx, cy, str(day), f_day)
            if day in note_days:
                # Ponto discreto abaixo do número; branco quando cai no
                # quadrado preto do "hoje", para continuar visível.
                dot_r = max(2, cell * 0.055)
                dot_cy = cy + cell * 0.30
                fill = 255 if is_today else 0
                draw.ellipse(
                    (cx - dot_r, dot_cy - dot_r,
                     cx + dot_r, dot_cy + dot_r),
                    fill=fill,
                )


def create_calendar_landscape(data):
    """Calendário do mês em 800x600, com hora pequena no topo."""
    img = Image.new("L", (WIDTH, HEIGHT), color=255)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"

    f_label = load_font(FONT_TEXT, 26, {"Weight": 700})
    f_time = load_font(FONT_TEXT, 34, {"Weight": 800})
    f_title = load_font(FONT_TEXT, 38, {"Weight": 700})
    f_weekday = load_font(FONT_TEXT, 17, {"Weight": 700})
    f_day = load_font(FONT_TEXT, 28, {"Weight": 600})

    draw.rounded_rectangle((6, 6, WIDTH - 7, HEIGHT - 7), radius=26,
                           outline=0, width=3)
    now = datetime.datetime.now()
    year, month = get_calendar_month(data)
    notes = load_month_notes(year, month)

    card(draw, (24, 24, 776, 108))
    draw_calendar_header(draw, (24, 24, 776, 108), now, f_label, f_time)

    card(draw, (24, 124, 776, 576))
    draw_month_grid(draw, (24, 124, 776, 576), year, month, now.date(),
                    set(notes), f_title, f_weekday, f_day)

    img.save(TEMP_IMG)


def create_calendar_portrait(data):
    """Calendário do mês em 600x800, com hora pequena no topo."""
    w, h = 600, 800
    img = Image.new("L", (w, h), color=255)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"

    f_label = load_font(FONT_TEXT, 26, {"Weight": 700})
    f_time = load_font(FONT_TEXT, 36, {"Weight": 800})
    f_title = load_font(FONT_TEXT, 34, {"Weight": 700})
    f_weekday = load_font(FONT_TEXT, 16, {"Weight": 700})
    f_day = load_font(FONT_TEXT, 28, {"Weight": 600})

    draw.rounded_rectangle((6, 6, w - 7, h - 7), radius=26, outline=0, width=3)
    now = datetime.datetime.now()
    year, month = get_calendar_month(data)
    notes = load_month_notes(year, month)

    card(draw, (24, 24, 576, 126))
    draw_calendar_header(draw, (24, 24, 576, 126), now, f_label, f_time)

    card(draw, (24, 142, 576, 776))
    draw_month_grid(draw, (24, 142, 576, 776), year, month, now.date(),
                    set(notes), f_title, f_weekday, f_day)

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
    """Rotaciona a imagem conforme a orientação, envia e redesenha o Kindle."""
    angle = ORIENTATION_ROTATION.get(get_orientation(), 90)
    rotated_img = Image.open(TEMP_IMG)
    if angle:
        rotated_img = rotated_img.rotate(angle, expand=True)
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


def _canvas_new(width, height):
    return [[" "] * width for _ in range(height)]


def _canvas_write(canvas, x, y, text):
    if not canvas or not (0 <= y < len(canvas)):
        return
    row = canvas[y]
    for i, ch in enumerate(text):
        px = x + i
        if 0 <= px < len(row):
            row[px] = ch


def _ascii_box(canvas, x0, y0, x1, y1, label=""):
    """Desenha uma caixa ASCII e centraliza o rótulo dentro dela."""
    if not canvas:
        return
    height, width = len(canvas), len(canvas[0])
    x0 = max(0, min(width - 1, int(x0)))
    x1 = max(0, min(width - 1, int(x1)))
    y0 = max(0, min(height - 1, int(y0)))
    y1 = max(0, min(height - 1, int(y1)))
    if x0 > x1:
        x0, x1 = x1, x0
    if y0 > y1:
        y0, y1 = y1, y0
    if x1 - x0 < 2 or y1 - y0 < 2:
        return

    for x in range(x0 + 1, x1):
        canvas[y0][x] = "-"
        canvas[y1][x] = "-"
    for y in range(y0 + 1, y1):
        canvas[y][x0] = "|"
        canvas[y][x1] = "|"
    canvas[y0][x0] = canvas[y0][x1] = "+"
    canvas[y1][x0] = canvas[y1][x1] = "+"

    if label:
        inner = x1 - x0 - 1
        text = label if len(label) <= inner else label[:inner]
        start = x0 + 1 + max(0, (inner - len(text)) // 2)
        _canvas_write(canvas, start, y0 + 1, text)


def _draw_home_summary(canvas, portrait):
    """Esquema do dashboard com as mesmas proporções dos cards reais."""
    height, width = len(canvas), len(canvas[0])
    if width < 8 or height < 8:
        _ascii_box(canvas, 0, 0, width - 1, height - 1, "HOME")
        return

    if not portrait:
        split = max(3, int(width * 0.52))
        lx0, lx1 = 0, min(width - 1, split)
        rx0, rx1 = min(width - 1, split + 2), width - 1

        top_h = max(3, int(height * 0.38))
        mid_h = max(3, int(height * 0.26))
        y = 0
        y1 = min(height - 1, y + top_h - 1)
        _ascii_box(canvas, lx0, y, lx1, y1, "CLOCK")
        y = y1
        y1 = min(height - 1, y + mid_h - 1)
        _ascii_box(canvas, lx0, y, lx1, y1, "WEATHER")
        _ascii_box(canvas, lx0, y1, lx1, height - 1, "PHRASE OF THE DAY")

        right_h = max(3, int(height * 0.58))
        _ascii_box(canvas, rx0, 0, rx1, min(height - 1, right_h - 1),
                   "OPENCODE USAGE")
        _ascii_box(canvas, rx0, min(height - 1, right_h - 1), rx1, height - 1,
                   "NOW PLAYING")
    else:
        clock_h = max(3, int(height * 0.20))
        _ascii_box(canvas, 0, 0, width - 1, min(height - 1, clock_h - 1),
                   "CLOCK")

        row_y = min(height - 1, clock_h + 1)
        row_h = max(3, int(height * 0.20))
        mid_x = max(3, int(width * 0.48))
        _ascii_box(canvas, 0, row_y, min(width - 1, mid_x),
                   min(height - 1, row_y + row_h - 1), "WEATHER")
        _ascii_box(canvas, min(width - 1, mid_x + 2), row_y, width - 1,
                   min(height - 1, row_y + row_h - 1), "PHRASE")

        oc_y = min(height - 1, row_y + row_h + 1)
        oc_h = max(3, int(height * 0.20))
        oc_y1 = min(height - 1, oc_y + oc_h - 1)
        _ascii_box(canvas, 0, oc_y, width - 1, oc_y1, "OPENCODE USAGE")

        _ascii_box(canvas, 0, oc_y1, width - 1, height - 1, "NOW PLAYING")


def _draw_calendar_summary(canvas, year, month, today, note_days):
    """Esquema do calendário, com mês, dias da semana, hoje e anotações."""
    height, width = len(canvas), len(canvas[0])
    if width < 14 or height < 10:
        _ascii_box(canvas, 0, 0, width - 1, height - 1, "CALENDAR")
        return

    # Card do topo: label à esquerda, hora à direita.
    _ascii_box(canvas, 0, 0, width - 1, 2)
    _canvas_write(canvas, 2, 1, "CALENDAR")
    _canvas_write(canvas, max(2, width - 6), 1, "TIME")

    # Card principal: mês, cabeçalho e grade (borda compartilhada com o topo).
    my0, my1 = 2, height - 1
    _ascii_box(canvas, 0, my0, width - 1, my1)
    inner_x0, inner_x1 = 1, width - 2
    inner_w = inner_x1 - inner_x0 + 1
    col_w = max(2, inner_w // 7)

    title = f"{MONTHS[month]} {year}"
    title = title[:inner_w]
    _canvas_write(canvas, inner_x0 + max(0, (inner_w - len(title)) // 2),
                  my0 + 1, title)

    header_y = my0 + 3
    if col_w >= 4:
        headers = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
    elif col_w == 3:
        headers = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
    else:
        headers = ["M", "T", "W", "T", "F", "S", "S"]
    for i, name in enumerate(headers):
        cell_x = inner_x0 + i * col_w
        text = name[:col_w]
        _canvas_write(canvas, cell_x + max(0, (col_w - len(text)) // 2),
                      header_y, text)

    grid_top = header_y + 2
    grid_bottom = my1 - 1
    span = max(1, grid_bottom - grid_top + 1)
    is_current = (today.year == year and today.month == month)
    weeks = calendar.Calendar(firstweekday=0).monthdayscalendar(
        year, month
    )[:6]
    nrows = max(1, len(weeks))
    for r, week in enumerate(weeks):
        row_y = grid_top + int((r + 0.5) * span / nrows)
        if row_y > grid_bottom:
            break
        for c, day in enumerate(week):
            if not day:
                continue
            cell_x = inner_x0 + c * col_w
            if is_current and day == today.day:
                if col_w >= 4:
                    text = f"[{day}]"
                elif day >= 10:
                    text = f"*{day}"
                else:
                    text = f"[{day}]"
            elif day in note_days:
                text = f"{day}*"
            else:
                text = str(day)
            text = text[:col_w]
            _canvas_write(canvas, cell_x + max(0, (col_w - len(text)) // 2),
                          row_y, text)


def render_layout_summary(screen, orientation, width, height):
    """Retorna o resumo esquemático em ASCII da tela/orientação atuais."""
    canvas = _canvas_new(width, height)
    portrait = orientation in ("portrait", "portrait_flip")
    if screen == "calendar":
        year, month = get_calendar_month()
        notes = load_month_notes(year, month)
        _draw_calendar_summary(canvas, year, month, datetime.date.today(),
                               set(notes))
    else:
        _draw_home_summary(canvas, portrait)
    return ["".join(row).rstrip() for row in canvas]


def format_notes_panel(year, month, notes, width):
    """Linhas do bloco de anotações do mês, exibido apenas na TUI."""
    lines = [f" ANOTAÇÕES — {MONTHS[month]} {year}"[:width], "-" * width]
    if not notes:
        lines.append(" (sem anotações neste mês)")
        return lines
    for day in sorted(notes):
        for label in notes[day]:
            text = f"  {day:02d}  {label}"
            if len(text) > width:
                text = text[:max(0, width - 1)] + "…"
            lines.append(text)
    return lines


def draw_interface():
    """Desenha o painel de controle com o resumo esquemático da tela atual."""
    os.system("clear")
    data = load_panel_data()
    screen = get_screen(data)
    orientation = get_orientation(data)
    portrait = orientation in ("portrait", "portrait_flip")
    term = shutil.get_terminal_size(fallback=(80, 24))
    panel_w = max(40, min(term.columns, 80))

    # Anotações do mês visualizado: detalhe só no terminal, nunca no Kindle.
    view_year, view_month = get_calendar_month(data)
    notes = load_month_notes(view_year, view_month) if screen == "calendar" else {}
    notes_lines = (format_notes_panel(view_year, view_month, notes, panel_w)
                   if screen == "calendar" else [])

    home_txt = "[HOME]" if screen == "home" else " Home "
    cal_txt = "[CALENDAR]" if screen == "calendar" else "Calendar"
    status_txt = "[PAUSADO]" if is_paused else "[RODANDO]"

    header = [
        "=" * panel_w,
        " KINDLE DASHBOARD - PAINEL DE CONTROLE",
        f" Tela ativa: {home_txt}  {cal_txt}  "
        f"({SCREENS.index(screen) + 1}/{len(SCREENS)})",
        f" Modo: {orientation_label(orientation)}",
        f" Status: {status_txt} | Última: {last_update} | Envios: {loop_count}",
    ]
    if screen == "calendar":
        header.append(f" Mês visualizado: {MONTHS[view_month]} {view_year}")
    if last_error:
        header.append(f" Erro: {last_error}"[:panel_w])
    header.append(" [P] Pausar  [R] Atualizar  [J] Rotacionar  [<][>] Tela  [Q] Sair")
    if screen == "calendar":
        header.append(" Mês: [ anterior   ] próximo   [T] mês atual")
    header.append("-" * panel_w)
    for line in header:
        print(line)

    header_lines = len(header)
    reserved = len(notes_lines) + (1 if notes_lines else 0)
    max_rows = min(24, max(12, term.lines - header_lines - 1 - reserved))
    aspect = (600 / 800) if portrait else (800 / 600)
    max_cols = max(24, min(term.columns - 2, 88))
    rows = max_rows
    cols = round(rows * 2 * aspect)
    if cols > max_cols:
        cols = max_cols
        rows = max(1, round(cols / (2 * aspect)))
    if portrait:
        cols = max(cols, 24)

    for line in render_layout_summary(screen, orientation, cols, rows):
        print(line)

    if notes_lines:
        print()
        for line in notes_lines:
            print(line)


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
            f"Painel atualizado! Tela: {screen_label(get_screen())} | "
            f"Modo: {orientation_label(get_orientation())}"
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
                        f"[{last_update}] Painel atualizado! "
                        f"Tela: {screen_label(get_screen())} | "
                        f"Modo: {orientation_label(get_orientation())}"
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
                if key == "r":
                    if not is_paused:
                        break  # atualiza já e reinicia a contagem do intervalo
                    # Pausado: atualiza sob demanda sem retomar o loop
                    update_once()
                    draw_interface()
                if key == "j":
                    cycle_orientation()
                    draw_interface()
                    if is_paused:
                        # Pausado: aplica na hora, sem retomar o loop
                        update_once()
                        draw_interface()
                    else:
                        # Deixa o loop externo redesenhar já com o novo modo
                        break
                if key in ("<", ">", ",", "."):
                    cycle_screen(-1 if key in ("<", ",") else 1)
                    draw_interface()
                    if is_paused:
                        # Pausado: aplica na hora, sem retomar o loop
                        update_once()
                        draw_interface()
                    else:
                        # Deixa o loop externo desenhar a nova tela
                        break
                if key in ("[", "]") and get_screen() == "calendar":
                    step_calendar_month(-1 if key == "[" else 1)
                    draw_interface()
                    if is_paused:
                        # Pausado: aplica na hora, sem retomar o loop
                        update_once()
                        draw_interface()
                    else:
                        # Deixa o loop externo redesenhar com o novo mês
                        break
                if key == "t" and get_screen() == "calendar":
                    today = datetime.date.today()
                    set_calendar_month(today.year, today.month)
                    draw_interface()
                    if is_paused:
                        # Pausado: aplica na hora, sem retomar o loop
                        update_once()
                        draw_interface()
                    else:
                        # Deixa o loop externo redesenhar o mês atual
                        break
    except KeyboardInterrupt:
        print("\nInterrompido pelo usuário. Saindo...")
        return 0
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        os.system("clear")


if __name__ == "__main__":
    sys.exit(main())
