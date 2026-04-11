# pdf_to_md — Project Summary

## O que é

**pdf_to_md** é um conversor de PDFs e imagens para Markdown usando uma vision LLM via OpenRouter.

Funciona como:
1. **API Python** — importar e usar em seus scripts
2. **CLI tool** — usar direto da linha de comando via `uv tool install`

---

## Status

✅ **Pronto para produção**

- API enxuta (2 funções públicas: `convert`, `convert_sync`)
- CLI funcional (um único comando `pdf2md`)
- Documentação completa (USAGE.md para usuários, DEVELOPMENT.md para devs)
- Adaptive concurrency automático (sem configuração manual)
- Crash-safe com resume via `.md.partial`

---

## Estrutura do Projeto

```
pdf2md/
  ├── pdf_to_md/                 (módulo Python)
  │   ├── __init__.py            (exports públicos)
  │   ├── api.py                 (convert_sync, convert, parse_pages)
  │   ├── cli.py                 (CLI entry point — pdf2md command)
  │   ├── converter.py           (OpenRouter HTTP calls)
  │   ├── throttle.py            (adaptive concurrency)
  │   ├── rasterizer.py          (PDF → PNG)
  │   ├── extractor.py           (PDF text layer)
  │   ├── assembler.py           (PageResult[] → Markdown)
  │   ├── prompts.py             (prompt templates)
  │   └── models.py              (Pydantic models)
  ├── README.md                  (landing page)
  ├── USAGE.md                   (guia completo de usuário)
  ├── DEVELOPMENT.md             (documentação técnica)
  ├── pyproject.toml             ([project.scripts] + dependências)
  ├── .env                       (credenciais: API key + model)
  └── .gitignore                 (.venv, .env, *.partial, etc.)
```

---

## Como usar

### Como API Python

```python
from pdf_to_md import convert_sync

md = convert_sync("document.pdf", output_path="output.md")
md = convert_sync("scan.png")
md = convert_sync(["page1.png", "page2.png"])  # batch
```

### Como CLI

```bash
# Instalar globalmente (uma só vez)
uv tool install --editable .

# Usar de qualquer lugar
pdf2md document.pdf -o result.md
pdf2md scan.png
pdf2md page1.png page2.png page3.png -o doc.md --toc

# Ver todas as opções
pdf2md --help
```

---

## Recuros principais

### Adaptive Concurrency
- Começa com concurrency = número de páginas (dispara tudo de uma vez)
- Reduz 40% cada vez que recebe HTTP 429
- Sobe 10% do cap original após 8s sem 429s
- **Zero configuração manual**

### Crash Safety
- Cada página concluída é escrita em `.md.partial` imediatamente
- Resume: `convert_sync(..., resume_path="doc.md.partial")`
- Arquivo é deletado automaticamente ao sucesso

### Grounding Context
Para PDFs, a camada de texto é extraída e enviada junto com a imagem para reduzir hallucinations em valores de tabelas, identificadores, etc.

### Output Quality
- Markdown tables, fenced code blocks, LaTeX, footnotes preservadas
- Hierarquia de headings respeitada
- Table of Contents automática (flag `--toc`)

---

## Configuração

### Credenciais (escolha uma)

**Opção 1: `.env` no diretório de trabalho**
```
OPENROUTER_API_KEY=sk-or-v1-...
OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

**Opção 2: Variáveis de ambiente**
```bash
export OPENROUTER_API_KEY=sk-or-v1-...
export OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

**Opção 3: Inline (CLI)**
```bash
pdf2md doc.pdf --key sk-or-v1-... --model google/gemini-2.5-flash-lite-preview-09-2025
```

**Opção 4: Inline (Python)**
```python
convert_sync("doc.pdf", api_key="sk-or-v1-...", model="...")
```

---

## Dependências

- **pymupdf** — PDF rendering
- **pymupdf4llm** — PDF text extraction
- **httpx** — HTTP client
- **tenacity** — retry logic
- **rich** — progress bars + formatted output
- **pydantic** — data validation
- **python-dotenv** — .env loading
- **typer** — CLI framework

---

## Próximos passos (opcional)

### Publicar no PyPI

1. Atualizar versão em `pyproject.toml`
2. Tag: `git tag v0.2.0`
3. Build: `uv build`
4. Upload: `twine upload dist/*`

Depois, qualquer pessoa instala com:
```bash
uv tool install pdf2md
```

### Estender

- Novos modelos: basta passar `model=...` (funciona com qualquer model OpenRouter com vision)
- Novos formatos: criar `assembler_html.py`, etc.
- Novos provedores: criar `converter_anthropic.py`, etc.

Veja DEVELOPMENT.md para detalhes.

---

## Arquitetura

```
User input (PDF ou imagem)
    ↓
[convert_sync / convert]
    ↓
[_run_pdf / _run_images]
    ├─→ Rasterização (thread pool, fora do slot)
    ├─→ Extração de grounding (thread pool, fora do slot)
    ├─→ AdaptiveThrottler (controle de concurrency)
    └─→ convert_page (chamada HTTP OpenRouter)
    ↓
[Assembler]
    ↓
Markdown (string ± arquivo salvo)
```

**Princípio-chave:** CPU work (rasterização) acontece em thread pool, nunca dentro de um slot de concurrency. Slots são só para rede.

---

## Performance

- **Velocidade:** 50 páginas em ~10-30s (com adaptive concurrency)
- **Custo:** ~$0.04 por 100 páginas no modelo padrão
- **Taxa de sucesso:** páginas que falham são marcadas `<!-- CONVERSION_FAILED -->`, mas não abortam a execução

---

## Documentação

- **README.md** — landing page, quick start, features
- **USAGE.md** — guia completo do usuário (CLI + Python)
- **DEVELOPMENT.md** — documentação técnica (arquitetura, design decisions)
- **PROJECT_SUMMARY.md** — este arquivo

---

## Licença

[Sua licença aqui]

---

## Autor

[Seu nome aqui]

---

**Última atualização:** 10 de Abril de 2026
