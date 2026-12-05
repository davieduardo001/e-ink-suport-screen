# Anotações do calendário — exemplo

Esta pasta é só um **modelo** versionado. As suas anotações de verdade ficam em
`../.anotacoes/`, que é ignorada pelo git.

## Como funciona

- Um arquivo por mês, nomeado `YYYY-MM.md` (ex.: `2026-12.md`).
- Cada linha com data vira uma marcação no calendário do Kindle e aparece no
  painel do terminal (tela **Calendar**).
- Várias anotações no mesmo dia são permitidas.

## Formato aceito

```markdown
# Dezembro 2026

- 26: Grande Dia
- 26/12: Outra anotação no mesmo dia
- 2026-12-26: Também vale
## 26/12/2026 — E esta forma com título
```

- Separadores aceitos: `:`, `-`, `—` ou `|`.
- Linhas sem data (títulos comuns, texto solto) são ignoradas.
- Se a data trouxer mês/ano explícito e não bater com o arquivo, a linha é
  ignorada.

## Para começar

```bash
mkdir -p .anotacoes
cp .anotacoes-exemplo/2026-12.md .anotacoes/2026-12.md
```

Depois é só editar `.anotacoes/2026-12.md` (ou criar o arquivo do mês desejado).
