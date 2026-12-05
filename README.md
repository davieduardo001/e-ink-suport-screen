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

## 🎨 Preview

![Preview do painel](assets/preview.png)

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

O terminal mostra um painel de controle com o status, horário da última atualização, contagem de envios, a tela ativa e um **resumo esquemático em ASCII** do layout que está no Kindle (cards nomeados, calendário e dia atual). O resumo muda junto com a tela e com a orientação. As teclas são lidas de forma não bloqueante (`termios` + `select`):

| Tecla | Ação |
|-------|------|
| `P`   | Pausar / retomar as atualizações (congela a tela atual do Kindle) |
| `R`   | Atualizar agora, sob demanda (reinicia a contagem do intervalo) |
| `J`   | Rotacionar a tela do Kindle (cicla 4 orientações) |
| `<` / `>` | Trocar de tela: **Home** (dashboard) ↔ **Calendar** (calendário do mês) |
| `[` / `]` | No **Calendar**: mês anterior / próximo mês |
| `T`   | No **Calendar**: voltar ao mês atual |
| `Q`   | Sair do programa de forma limpa |

A tecla `J` cicla entre: **horizontal direita** (padrão), **em pé (retrato)**, **horizontal esquerda (invertida)** e **cabeça para baixo**. A escolha fica salva no `panel_data.json` e é respeitada pelo modo `--once`/cron. No modo retrato o layout se adapta (cards empilhados e sem títulos, para caber melhor).

As teclas `<` e `>` alternam entre a **Home** (relógio, clima, frase, uso do OpenCode e player) e o **Calendar**, que mostra o mês em grade, com o dia de hoje destacado (quando o mês é o atual) e a hora pequena no topo. A tela ativa também fica salva no `panel_data.json`. As teclas `,` e `.` funcionam como atalhos alternativos.

No **Calendar**, use `[` / `]` para trocar de mês e `T` para voltar ao mês atual. O mês visualizado fica salvo no `panel_data.json` e, no terminal, aparece um bloco **ANOTAÇÕES** com o detalhe das datas marcadas. Esse detalhe é **só no PC** — no Kindle a anotação é apenas um ponto abaixo do dia (veja [4.2](#-42-anotações-do-calendário)).

Opções úteis:

```bash
python3 dashboard.py --interval 120   # atualiza a cada 2 minutos
```

### Atalho no shell (opcional)

Para não digitar o caminho do projeto toda vez, adicione ao seu `~/.bashrc`:

```bash
# Kindle Dashboard — atalho para iniciar o painel
kindle-dash() {
    ( cd "/caminho/para/e-ink-suport-screen" && python3 dashboard.py "$@" )
}
```

Depois de reabrir o terminal (ou rodar `source ~/.bashrc`):

```bash
kindle-dash              # inicia o loop com TUI
kindle-dash --once       # uma única atualização
kindle-dash --interval 120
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
   - Relógio/data: `datetime` (em inglês, sem depender do locale do sistema).
   - Clima: API **Open-Meteo** (gratuita, sem chave) — temperatura e umidade atuais. A localização é detectada pelo IP na primeira execução e fica em cache no `panel_data.json`.
   - **Uso do OpenCode ao vivo**: consulta o serviço local via `opencode api GET /api/experimental/usage/limits` — janelas de 5h/semana/mês com percentual real e tempo restante até o reset, exibido **apenas como tempo** (`1d 11h`, `1h 23m` ou `59m`). Se o serviço não estiver rodando, usa os valores manuais do `panel_data.json`.
   - **Phrase of the Day**: frase rotacionada por dia (lista embutida ou customizável no `panel_data.json`), com o autor logo após o texto.
   - Mídia: `playerctl metadata` (MPRIS — funciona com Firefox/LibreWolf, ncspot, Spotify, etc.), incluindo a capa do álbum (aceita `file://` local e `http(s)`).
   - **Capa via foto do canal (YouTube)**: quando o player está tocando um vídeo do YouTube (URL em `xesam:url`), o painel busca a **foto do canal** na página do vídeo (`yt3.ggpht.com`, sem API key). Se não achar, usa a capa do player e, por fim, a thumbnail do vídeo via busca "artista + título". Tudo fica em cache (`art_cache` no `panel_data.json`).
2. **Renderização (Pillow)**
   - Texto em **1-bit** (`draw.fontmode = "1"`): sem anti-aliasing — nítido no e-ink de 167ppi.
   - Dois layouts em tons de cinza (`modo L`), conforme a orientação:
     - **Horizontal (800×600)**: cards em duas colunas — relógio, clima, *Phrase of the Day*, uso do OpenCode e player.
     - **Retrato (600×800)**: cards empilhados e **sem títulos** (economiza espaço), com a barra de uso sempre abaixo do label.
   - **Tela de calendário**: grade do mês visualizado em 6 semanas (segunda a domingo), com o dia de hoje invertido (fundo preto/número branco) quando o mês é o atual, uma **bolinha** abaixo dos dias que têm anotação e hora pequena no card do topo. Também tem versão horizontal e retrato, seguindo a mesma moldura, fontes e cards do dashboard.
   - Fonte única **JetBrains Mono** (variável, pesos 100–800) em todo o painel — relógio, temperatura, labels e texto. Licença OFL, commitada em `assets/fonts/`.
   - Clima compacto: temperatura em destaque + condição + umidade.
   - Barra de uso do OpenCode: 10 quadradinhos por métrica, gradiente quantizado em 4 tons de cinza.
3. **Envio**
   - A imagem é rotacionada conforme a orientação escolhida com `J` (90° no padrão horizontal, 0°/180° no retrato, 270° no horizontal invertido) para preencher o framebuffer 600×800 do Kindle.
   - Enviada via `scp` para `/mnt/us/documents/dashboard.png`.
4. **Redesenho no Kindle**
   - `ssh root@<ip> '/usr/sbin/eips -c && /usr/sbin/eips -g /mnt/us/documents/dashboard.png -w gc16'`
   - `eips -c` limpa o framebuffer e `-w gc16` força um refresh completo (sem "fantasmas"). **Nota:** o suporte à flag `-w` varia entre firmwares — se o refresh ficar sujo no seu modelo, remova `-w gc16`.

## ✏️ 4.1 Personalização (`panel_data.json`)

Criado automaticamente na primeira execução, na pasta do projeto:

```json
{
  "lat": -15.7798,
  "lon": -47.9331,
  "orientation": "landscape_right",
  "screen": "home",
  "calendar_month": "",
  "opencode": [
    {"label": "5-hour window", "percent": 83},
    {"label": "Weekly", "percent": 33},
    {"label": "Monthly", "percent": 16}
  ]
}
```

- **`lat`/`lon`**: coordenadas do clima. Detectadas pelo IP na primeira execução — edite para a sua cidade se a detecção errar.
- **`orientation`**: orientação atual da tela (`landscape_right`, `portrait`, `landscape_left` ou `portrait_flip`). Alterada pela tecla `J`.
- **`screen`**: tela ativa (`home` ou `calendar`). Alterada pelas teclas `<`/`>`. O modo `--once`/cron respeita essa escolha.
- **`calendar_month`**: mês visualizado no calendário (`"2026-12"`). Alterado pelas teclas `[`/`]`; vazio significa “mês atual”. O modo `--once`/cron respeita essa escolha.
- **`opencode`**: **apenas fallback** — por padrão o painel busca os valores ao vivo do serviço local do OpenCode (`opencode api`). Se o serviço não estiver rodando, estes valores manuais são usados.
- **`phrases`** (opcional): lista de frases para o bloco *Phrase of the Day*, rotacionadas por dia. Sem ela, usa uma lista embutida no script. Formato: `[{"text": "...", "author": "..."}]` ou apenas strings.
- **`art_cache`** (gerenciado automaticamente): cache das fotos de canal/thumbnails do YouTube (até 50 entradas). Pode apagar para forçar nova busca.

## 📝 4.2 Anotações do calendário

As anotações são arquivos Markdown, **um por mês**, em `.anotacoes/`:

```text
.anotacoes/
├── 2026-12.md
└── 2027-01.md
```

Formato do arquivo (ex.: `.anotacoes/2026-12.md`):

```markdown
# Dezembro 2026

- 26: Grande Dia
- 26/12: Outra anotação no mesmo dia
- 2026-12-26: Também vale
## 26/12/2026 — E esta forma com título
```

- Separadores aceitos: `:`, `-`, `—` ou `|`.
- Várias linhas no mesmo dia viram várias anotações.
- Linhas sem data (títulos, texto solto) são ignoradas.
- Se a data trouxer mês/ano e não bater com o arquivo, a linha é ignorada.

No Kindle, cada data anotada recebe uma **bolinha** abaixo do número. O texto aparece apenas no terminal, na tela **Calendar**, no bloco **ANOTAÇÕES — Mês Ano**. Para navegar, use `[` / `]` e `T`.

> A pasta `.anotacoes/` fica no `.gitignore` (são seus dados pessoais). O repositório versiona apenas `.anotacoes-exemplo/`, com o modelo e as instruções.

Para começar:

```bash
mkdir -p .anotacoes
cp .anotacoes-exemplo/2026-12.md .anotacoes/2026-12.md
```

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

- [x] ~~Criar um instalador `setup.sh` para automatizar a instalação das dependências no PC.~~ ✅
- [x] ~~Validar a extração da capa pelo Firefox/LibreWolf (MPRIS expõe `file://`).~~ ✅
- [x] ~~Uso do OpenCode ao vivo com contagem de reset.~~ ✅
- [ ] Modo "fast": partial refresh sem flash branco — [#1](https://github.com/davieduardo001/e-ink-suport-screen/issues/1)
- [ ] Suporte a múltiplas resoluções (Paperwhite 4/5, Scribe, etc.) — [#2](https://github.com/davieduardo001/e-ink-suport-screen/issues/2)
- [ ] Editor web (Flask) para o `panel_data.json` — [#3](https://github.com/davieduardo001/e-ink-suport-screen/issues/3)
- [ ] Auto-detecção da interface USB no `setup.sh` — [#4](https://github.com/davieduardo001/e-ink-suport-screen/issues/4)

## 📄 Licença

Distribuído sob a licença MIT — veja [LICENSE](LICENSE).
