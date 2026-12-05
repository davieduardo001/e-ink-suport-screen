#!/usr/bin/env bash
# setup.sh — instala as dependências do Kindle Dashboard no PC (Linux/Debian-like)
set -euo pipefail

cd "$(dirname "$0")"

echo "==> Atualizando lista de pacotes..."
sudo apt update

echo "==> Instalando dependências do sistema (apt)..."
sudo apt install -y python3-pil playerctl curl openssh-client

echo "==> Verificando Pillow..."
if ! python3 -c "import PIL" >/dev/null 2>&1; then
    echo "    Pillow não encontrado via apt; instalando via pip..."
    pip3 install -r requirements.txt
fi

python3 -c "import PIL; print(f'    Pillow {PIL.__version__} OK')"

echo
echo "==> Próximos passos manuais:"
echo "    1. Conecte o Kindle via USB e ative o USBNetLite (;un)."
echo "    2. Descubra a interface:  ip addr show"
echo "    3. Configure o IP do PC:  sudo ip addr add 192.168.15.201/24 dev <interface_usb>"
echo "    4. Libere o SSH sem senha: ssh-copy-id root@192.168.15.244"
echo "    5. Teste:                  ping -c 4 192.168.15.244"
echo "    6. Rode:                   python3 dashboard.py"
