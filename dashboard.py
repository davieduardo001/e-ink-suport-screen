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
import os
import select
import subprocess
import sys
import termios
import tty
import urllib.request
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

# --- CONFIGURAÇÕES ---
WIDTH, HEIGHT = 800, 600            # Layout desenhado em paisagem
KINDLE_IP = "192.168.15.244"        # IP do Kindle na rede USB (USBNetLite)
KINDLE_IMG_PATH = "/mnt/us/documents/dashboard.png"
TEMP_IMG = "/tmp/dashboard_landscape.png"
TEMP_IMG_ROTATED = "/tmp/dashboard_rotated.png"
INTERVAL = 60                       # Segundos entre atualizações (modo loop)

FONT_PATH_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_PATH_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

# Datas em português sem depender do locale do sistema
DIAS_SEMANA = [
    "Segunda-feira", "Terça-feira", "Quarta-feira",
    "Quinta-feira", "Sexta-feira", "Sábado", "Domingo",
]
MESES = [
    "", "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]

# --- ESTADO DA TUI ---
is_paused = False
last_update = "Aguardando..."
loop_count = 0
last_error = ""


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


def get_media_info():
    """Busca metadados de qualquer player ativo via MPRIS (playerctl)."""
    code, out, err = run_cmd(
        ["playerctl", "metadata",
         "--format", "{{artist}}|{{title}}|{{mpris:artUrl}}"],
        timeout=5,
    )
    # Código 1 = nenhum player ativo: estado normal, não é erro.
    if code == 0:
        parts = out.strip().split("|")
        if len(parts) >= 2 and parts[0] and parts[1]:
            artist = parts[0]
            title = parts[1]
            art_url = parts[2] if len(parts) > 2 else ""
            return artist, title, art_url, ""
    elif code in (127, 124):
        return "Nenhum artista", "Mídia pausada", "", f"playerctl: {err.strip()}"
    return "Nenhum artista", "Mídia pausada", "", ""


def get_weather():
    """Puxa o clima em formato simples do wttr.in."""
    code, out, err = run_cmd(
        ["curl", "-s", "--max-time", "8", "wttr.in/?format=%t+|+%C"],
        timeout=10,
    )
    if code == 0 and out.strip():
        return out.strip(), ""
    return "Clima indisponível", f"curl: {err.strip() or 'sem resposta'}"


def create_dashboard():
    """Gera a imagem do painel (800x600, tons de cinza) e salva em TEMP_IMG."""
    img = Image.new("L", (WIDTH, HEIGHT), color=255)
    draw = ImageDraw.Draw(img)

    # Carregamento de fontes com fallback
    try:
        font_huge = ImageFont.truetype(FONT_PATH_BOLD, 100)
        font_bold = ImageFont.truetype(FONT_PATH_BOLD, 28)
        font_regular = ImageFont.truetype(FONT_PATH_REGULAR, 20)
    except OSError:
        font_huge = font_bold = font_regular = ImageFont.load_default()

    now = datetime.datetime.now()

    # Bloco 1: Relógio e Data
    draw.text((30, 20), now.strftime("%H:%M"), font=font_huge, fill=0)
    data = f"{DIAS_SEMANA[now.weekday()]}, {now.day} de {MESES[now.month]}"
    draw.text((30, 140), data, font=font_regular, fill=0)
    clima, _ = get_weather()
    draw.text((30, 190), clima, font=font_bold, fill=0)

    # Bloco 2: Informações customizadas (Exemplo: OpenCode)
    draw.multiline_text(
        (400, 30),
        "Uso do OpenCode\n\n5-hour window: 83%\nWeekly: 33%\nMonthly: 16%",
        font=font_regular, fill=0, spacing=8,
    )
    draw.line((380, 20, 380, 300), fill=0, width=2)

    # Bloco 3: Mídia / Música
    draw.line((30, 350, WIDTH - 30, 350), fill=0, width=2)
    artist, title, art_url, _ = get_media_info()

    if art_url.lower().startswith(("http://", "https://")):
        try:
            req = urllib.request.Request(
                art_url, headers={"User-Agent": "Mozilla/5.0"}
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw_img = resp.read()
            cover = Image.open(BytesIO(raw_img)).convert("L")
            cover = cover.resize((150, 150))
            img.paste(cover, (40, 400))
        except Exception:
            draw.rectangle((40, 400, 190, 550), outline=0, width=2)
            draw.text((60, 460), "Sem Capa", font=font_regular, fill=0)
    else:
        # Placeholder riscado quando não há capa disponível
        draw.rectangle((40, 400, 190, 550), outline=0, width=2)
        draw.line((40, 400, 190, 550), fill=0, width=2)
        draw.line((190, 400, 40, 550), fill=0, width=2)

    draw.text((220, 420), "TOCANDO AGORA", font=font_bold, fill=0)
    draw.text((220, 470), title[:35], font=font_regular, fill=0)
    draw.text((220, 510), artist, font=font_regular, fill=0)

    img.save(TEMP_IMG)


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
