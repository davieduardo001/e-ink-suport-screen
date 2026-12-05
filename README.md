# 📋 Kindle como Painel de Apoio (Dashboard) via USB

## 🎯 Visão Geral

Este projeto transforma um Kindle (10ª geração ou similar) desbloqueado em um **painel de informações estático** (relógio, clima, status e player de mídia).

A grande vantagem desta abordagem é que ela é **100% local e via cabo USB**. O Wi-Fi permanece desligado (Modo Avião) para evitar atualizações automáticas da Amazon (OTA) que quebrariam o jailbreak. A comunicação é feita via rede USB (USBNetLite) e o envio de imagens é feito via SSH/SCP.

```
┌─────────────┐   rede USB (SSH/SCP)   ┌────────────────┐
│  PC (Linux) │ ─────────────────────► │ Kindle (e-ink) │
│ dashboard.py │   imagem 600x800      │  eips desenha  │
└─────────────┘                        └────────────────┘
```

## 🛠️ 1. Preparação do Ambiente (Kindle)

1. **Instalação do USBNetLite:**
   Baixe o arquivo `Update_usbnetlite_1.0.M_install_khf.bin` (para modelos de 10ª geração), coloque na pasta `mrpackages` do Kindle e instale via MRPI digitando na barra de busca:
   ```text
   ;log mrpi
   ```
2. **Ativação da Rede USB:**
   No KUAL, acesse `USBNetLite` → `Toggle USBNetwork` (ou digite `;un` na barra de busca).
3. **Acesso SSH:**
   O IP padrão do Kindle via USBNet é `192.168.15.244`. A senha padrão de root é `kindle`. Para configurar chaves SSH sem senha:
   ```bash
   ssh-copy-id root@192.168.15.244
   ```

   > ⚠️ **Importante (USBNetLite):** o dropbear do USBNetLite tem o caminho das chaves **hardcoded** — ele lê apenas `/mnt/us/usbnetlite/etc/dropbear/authorized_keys` e ignora `~/.ssh`, `/root/.ssh` e `/etc/dropbear`. O `ssh-copy-id` sozinho **não funciona**. Depois de rodá-lo (vai gravar no lugar errado, tudo bem), copie a chave manualmente:
   > ```bash
   > cat ~/.ssh/id_rsa.pub | ssh root@192.168.15.244 'mkdir -p /mnt/us/usbnetlite/etc/dropbear && cat >> /mnt/us/usbnetlite/etc/dropbear/authorized_keys && echo KEY-PLACED'
   > ```
   > *(o dropbear do USBNetLite não checa permissões do arquivo, então o vfat de `/mnt/us` não é problema)*

## 💻 2. Preparação do Ambiente (PC / Linux)

O sistema hospedeiro precisa de ferramentas para gerar a imagem e se comunicar com o Kindle via rede USB.

1. **Instalação automática (recomendado):**
   ```bash
   ./setup.sh
   ```
2. **Instalação manual:**
   ```bash
   sudo apt update
   sudo apt install python3-pil playerctl curl openssh-client
   ```
3. **Configuração da Rede USB no PC:**
   Identifique a nova interface de rede criada ao conectar o cabo (ex: `usb0`, `enx...`):
   ```bash
   ip addr show
   ```
   Atribua um IP estático para o PC na mesma sub-rede do Kindle (temporário):
   ```bash
   sudo ip addr add 192.168.15.201/24 dev <interface_usb>
   ```
   *(Para tornar permanente, configure "IPv4 Manual" nas configurações de rede gráficas do sistema, usando IP `192.168.15.201` e máscara `255.255.255.0`.)*
4. **Teste de Conexão:**
   ```bash
   ping -c 4 192.168.15.244
   ssh root@192.168.15.244
   ```

## 🚀 3. Como Usar o Script

### Modo 1 — Loop com interface no terminal (TUI)

```bash
python3 dashboard.py
```

O terminal mostra um painel de controle com o status, horário da última atualização e contagem de envios. As teclas são lidas de forma não bloqueante (`termios` + `select`):

| Tecla | Ação |
|-------|------|
| `P`   | Pausar / retomar as atualizações (congela a tela atual do Kindle) |
| `Q`   | Sair do programa de forma limpa |

Opções úteis:

```bash
python3 dashboard.py --interval 120   # atualiza a cada 2 minutos
```

### Modo 2 — Atualização única (para cron)

```bash
python3 dashboard.py --once
```

Executa um único ciclo (gera a imagem, envia e redesenha) e sai — sem TUI, sem travar o terminal. Ideal para agendamento:

```bash
crontab -e
```

```text
*/5 * * * * /usr/bin/python3 /home/<seu_usuario>/dashboard.py --once > /dev/null 2>&1
```

> ⚠️ **Escolha um modo, não os dois.** O loop com TUI já agenda as atualizações sozinho. Se você ativar também o cron com `--once`, as transferências SSH/SCP vão rodar concorrentes e falhar de forma intermitente.

## 📜 4. Como o Código Funciona

O script roda no PC e executa, a cada ciclo:

1. **Coleta de dados**
   - Relógio/data: `datetime` (dias e meses em português, sem depender do locale do sistema).
   - Clima: `curl wttr.in/?format=%t+|+%C` (temperatura + condição).
   - Mídia: `playerctl metadata` (MPRIS — funciona com Firefox, ncspot, Spotify, etc.), incluindo a URL da capa do álbum.
2. **Renderização (Pillow)**
   - Imagem 800×600 em tons de cinza (`modo L`), com capa do álbum baixada via `urllib` (apenas URLs `http/https`, com fallback visual se falhar).
3. **Envio**
   - A imagem é rotacionada 90° (`rotate(90, expand=True)`) para a orientação retrato da tela do Kindle.
   - Enviada via `scp` para `/mnt/us/documents/dashboard.png`.
4. **Redesenho no Kindle**
   - `ssh root@<ip> '/usr/sbin/eips -c && /usr/sbin/eips -g /mnt/us/documents/dashboard.png -w gc16'`
   - `eips -c` limpa o framebuffer e `-w gc16` força um refresh completo (sem "fantasmas"). **Nota:** o suporte à flag `-w` varia entre firmwares — se o refresh ficar sujo no seu modelo, remova `-w gc16`.

## 🔙 5. Como Voltar o Kindle ao Normal

1. Deslize o dedo na tela (ou aperte o botão Home) para sair da imagem estática.
2. Para voltar a transferir arquivos via USB (modo pendrive), digite `;un` na barra de pesquisa do Kindle (ou desative o `USBNetLite` no KUAL).

## 📚 6. Referências e Ecossistema de Jailbreak

### Ferramentas Utilizadas Neste Projeto
- **[KOReader](https://github.com/koreader/koreader):** leitor de documentos open-source que pode ser usado no lugar da interface nativa.
- **[USBNetLite](https://github.com/notmarek/kindle-usbnetlite):** responsável por criar a rede via USB.
- **[KUAL (Kindle Unified Application Launcher)](https://github.com/KindleModding/KUAL):** lançador usado para acessar o USBNetLite.
- **MRPI (MobileRead Package Installer):** instalador do pacote USBNetLite.

### Ecossistema Moderno de Jailbreak (KindleModding)
O **[KindleModding](https://kindlemodding.org/)** é o grupo central que mantém as ferramentas de desbloqueio hoje. Para novos projetos, recomenda-se olhar:
- **Site Oficial:** [kindlemodding.org](https://kindlemodding.org/) — possui um assistente que indica o jailbreak exato para o seu modelo e firmware.
- **WinterBreak / SpringBreak:** métodos de jailbreak para firmwares recentes.
- **KPM (Kindle Package Manager):** gerenciador de pacotes moderno que está substituindo o KUAL em novos fluxos.
- **Hotfix:** correções pós-jailbreak essenciais para manter o sistema estável.

## ⚠️ Avisos

- O script foi feito para **Linux** (testado em Zorin OS/Ubuntu-like), pois utiliza `termios` para a leitura não bloqueante do teclado na TUI. No macOS deve funcionar; no Windows, não.
- As configurações (IP do Kindle, intervalo, caminhos) ficam no topo do `dashboard.py`.
- Não exponha o endereço MAC nem o nome da sua interface de rede em screenshots ao publicar.

## 🚧 7. Próximos Passos (To-Do)

- [ ] Validar a extração da capa do YouTube pelo navegador Firefox (pode exigir fallback).
- [ ] Adicionar suporte a múltiplas resoluções (Paperwhite 4, Paperwhite 5, etc.) de forma dinâmica.
- [ ] Criar uma interface web simples (via Flask) para editar as informações do bloco do OpenCode sem precisar abrir o código Python.
- [ ] Detectar automaticamente a interface USB e configurar o IP no `setup.sh`.

## 📄 Licença

Distribuído sob a licença MIT — veja [LICENSE](LICENSE).
