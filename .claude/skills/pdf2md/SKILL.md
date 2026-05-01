---
name: pdf2md
description: >
  Converte PDFs e imagens para Markdown usando a ferramenta pdf2md (CLI ou Python API).
  Use esta skill SEMPRE que o usuário pedir para: converter um PDF para texto ou markdown,
  extrair texto de uma imagem, fazer OCR de um escaneado, transformar um documento em markdown,
  usar a biblioteca pdf_to_md em um script Python, ou qualquer variação dessas tarefas.
  Frases que ativam esta skill: "converta esse pdf", "extrair texto de", "converter para markdown",
  "OCR dessa imagem", "pdf para markdown", "use pdf2md", "usar a api pdf_to_md", "quero converter",
  "transformar pdf em texto", "converter imagem em texto". Esta skill cobre DOIS contextos:
  (1) conversão direta via CLI no terminal, e (2) integração da conversão em scripts Python
  via a biblioteca pdf_to_md. Sempre use esta skill quando PDF ou imagem → texto/markdown for o objetivo.
---

# pdf2md — Conversão de PDF/Imagem para Markdown

Ferramenta que converte PDFs e imagens em Markdown usando visão LLM (OpenRouter, Opencode Go, ou qualquer provedor OpenAI-compatible).
Disponível como **CLI** (instalada globalmente) e **biblioteca Python** (importável em scripts).

---

## Pré-requisitos

### Credenciais
Necessário: chave de API + modelo. Resolvidos nesta ordem:

**Modo padrão (OpenRouter):**
```
OPENROUTER_API_KEY=sk-or-v1-...
OPENROUTER_MODEL=google/gemini-2.5-flash-lite-preview-09-2025
```

**Modo preset por provedor (recomendado para múltiplos provedores):**
```
# Opencode Go
OPENCODE_GO_API_KEY=sk-...
OPENCODE_GO_MODEL=qwen3.5-plus

# Opencode Zen
OPENCODE_ZEN_API_KEY=sk-...
OPENCODE_ZEN_MODEL=hy3-preview-free
```
Use com `--provider opencode-go` ou `--provider opencode-zen`.

**Modo genérico (qualquer provedor OpenAI-compatible):**
```
API_BASE_URL=https://opencode.ai/zen/go/v1/chat/completions
API_KEY=...
MODEL=kimi-k2.6
```

> Ao usar `--provider`, as variáveis com prefixo (e.g. `OPENCODE_GO_API_KEY`) têm prioridade.  
> Ao usar `API_BASE_URL`, o provedor é detectado automaticamente e os headers são adaptados.  
> Variáveis `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` funcionam como fallback legado.  
> Se o usuário não mencionou credenciais, verifique se existe `.env` antes de pedir. Se não houver, pergunte onde estão.

### Instalação da CLI (caso não esteja disponível)
```bash
uv tool install pdf2md
```
Instala globalmente — funciona de qualquer pasta no terminal.

---

## CLI — Uso no terminal

Use quando o usuário quiser converter diretamente no terminal, em scripts shell, ou sem escrever código Python.

### Comandos comuns

```bash
# Converter PDF → arquivo
pdf2md document.pdf -o document.md

# Converter PDF → stdout (pode redirecionar ou fazer pipe)
pdf2md document.pdf
pdf2md document.pdf > output.md
pdf2md document.pdf | grep "seção"

# OCR de imagem
pdf2md scan.png -o scan.md

# Múltiplas imagens (processadas em paralelo, ordenadas)
pdf2md page1.png page2.png page3.png -o documento.md

# Apenas páginas específicas
pdf2md manual.pdf -o manual.md --pages 1-50
pdf2md manual.pdf -o manual.md --pages 1,5,10

# PDF escaneado (sem camada de texto)
pdf2md scan.pdf -o scan.md --no-grounding --dpi 200

# Com Sumário (Table of Contents)
pdf2md document.pdf -o document.md --toc

# Retomar conversão interrompida
pdf2md big_doc.pdf -o big_doc.md --resume big_doc.md.partial

# Modelo diferente
pdf2md doc.pdf -o doc.md --model qwen/qwen2.5-vl-72b-instruct
```

### Todas as opções

| Flag | Descrição | Padrão |
|------|-----------|--------|
| `-o, --output PATH` | Arquivo de saída `.md` | stdout |
| `--pages TEXT` | Páginas: `"all"`, `"1-50"`, `"1,5,10"` | `all` |
| `--dpi INT` | DPI para rasterização (PDF) | `150` |
| `--grounding/--no-grounding` | Usar camada de texto como contexto | ativado |
| `--toc` | Adicionar Sumário ao início | desativado |
| `--model TEXT` | ID do modelo | `OPENROUTER_MODEL` / `MODEL` |
| `--key TEXT` | Chave da API | `OPENROUTER_API_KEY` / `API_KEY` |
| `--base-url TEXT` | URL da API (ex: `https://opencode.ai/zen/go/v1/chat/completions`) | `API_BASE_URL` |
| `--provider TEXT` | Preset do provedor: `openrouter`, `opencode-go`, `opencode-zen` | — |
| `--resume PATH` | Retomar de arquivo `.md.partial` | — |
| `--progress/--no-progress` | Barra de progresso no stderr | ativado |

---

## Python API — Integração em scripts

Use quando o usuário estiver **escrevendo ou modificando um script Python** e precisar da conversão embutida.

### Instalação como biblioteca
```bash
pip install pdf2md
# ou em projetos uv:
uv add pdf2md
```

### Uso básico

```python
from pdf_to_md import convert_sync

# PDF → salva em arquivo e retorna string
md = convert_sync("document.pdf", output_path="document.md")

# PDF → apenas string, sem salvar em disco
md = convert_sync("document.pdf")

# Imagem → markdown
md = convert_sync("scan.png", output_path="scan.md")

# Múltiplas imagens
md = convert_sync(["page1.png", "page2.png", "page3.png"], output_path="doc.md")
```

### Assinatura completa

```python
md = convert_sync(
    input,               # str | Path | list[str|Path] — PDF, imagem, ou lista de imagens
    api_key=None,        # str — substitui OPENROUTER_API_KEY / API_KEY
    model=None,          # str — substitui OPENROUTER_MODEL / MODEL
    output_path=None,    # str | Path — onde salvar (None = só retornar a string)
    pages="all",         # str — "all", "1-50", "1,5,10" (só PDF)
    dpi=150,             # int — DPI da rasterização (só PDF)
    grounding=True,      # bool — usar camada de texto para reduzir alucinações (só PDF)
    toc=False,           # bool — adicionar Sumário
    show_progress=True,  # bool — barra de progresso no stderr
    resume_path=None,    # str | Path — retomar de .md.partial (só PDF)
    base_url=None,       # str — URL da API (ex: https://opencode.ai/zen/go/v1/chat/completions)
    provider=None,       # str — preset: "openrouter", "opencode-go", "opencode-zen"
)
```

### Uso assíncrono (dentro de código async)

```python
from pdf_to_md import convert

async def processar():
    md = await convert("document.pdf", output_path="document.md")
    return md
```

`convert` e `convert_sync` têm parâmetros idênticos.

### Exemplos de integração real

**Processar todos os PDFs de uma pasta:**
```python
from pathlib import Path
from pdf_to_md import convert_sync

for pdf in Path("documentos/").glob("*.pdf"):
    saida = pdf.with_suffix(".md")
    if not saida.exists():
        print(f"Convertendo {pdf.name}...")
        convert_sync(pdf, output_path=saida)
```

**Extrair texto e processar no mesmo script:**
```python
from pdf_to_md import convert_sync

# Converte sem salvar em disco
md = convert_sync("relatorio.pdf", show_progress=False)

# Usa o resultado diretamente
titulos = [linha for linha in md.split("\n") if linha.startswith("# ")]
print(f"Encontrados {len(titulos)} títulos de nível 1")
```

**Apenas páginas específicas (documentos grandes):**
```python
from pdf_to_md import convert_sync

md = convert_sync(
    "livro.pdf",
    pages="1-50",
    output_path="capitulo1.md",
)
```

**PDF escaneado sem camada de texto:**
```python
from pdf_to_md import convert_sync

md = convert_sync(
    "scan.pdf",
    pages="1-50",
    grounding=False,   # desativa uso da camada de texto (não existe em escaneados)
    dpi=200,           # DPI maior para melhor qualidade
    output_path="scan.md",
)
```

---

## Formato da saída gerada

- Marcadores de página: `<!-- page N -->` antes de cada página
- Separação entre páginas: `\n\n---\n\n`
- Cabeçalhos: hierarquia `#`, `##`, `###` preservada
- Tabelas: sintaxe Markdown padrão
- Código: blocos fenced com tag de linguagem
- Matemática: LaTeX — inline `$x=y$` ou bloco `$$x=y$$`
- Figuras: placeholder `[FIGURE: descrição do diagrama]`
- Omitidos: cabeçalhos/rodapés de página, números de página

---

## Modelos disponíveis

### OpenRouter
| Modelo | Recomendado para |
|--------|-----------------|
| `google/gemini-2.5-flash-lite-preview-09-2025` | Padrão — melhor custo-benefício |
| `google/gemini-2.5-flash` | Alta qualidade, mais caro |
| `qwen/qwen2.5-vl-72b-instruct` | Melhor precisão OCR |
| `mistralai/pixtral-12b` | Modelo compacto da Mistral |

### Opencode Go
| Modelo | Recomendado para |
|--------|-----------------|
| `kimi-k2.6` | Excelente para código e OCR |
| `kimi-k2.5` | Bom equilíbrio custo/benefício |
| `glm-5.1` | Alta qualidade geral |
| `glm-5` | Custo mais baixo |
| `deepseek-v4-flash` | Muito rápido e econômico |
| `deepseek-v4-pro` | Alta qualidade |
| `qwen3.6-plus` / `qwen3.5-plus` | Modelos Alibaba Qwen |
| `minimax-m2.7` / `minimax-m2.5` | Modelos MiniMax |

---

## Erros comuns e soluções

| Erro | Causa | Solução |
|------|-------|---------|
| `No API key provided` | Chave não encontrada | Criar `.env` com `OPENROUTER_API_KEY`, `OPENCODE_GO_API_KEY`, ou `API_KEY` |
| `No model specified` | Modelo não definido | Adicionar `OPENROUTER_MODEL`, `OPENCODE_GO_MODEL`, ou `MODEL` no `.env` ou passar `model=` |
| `File not found` | Caminho incorreto | Verificar o caminho do arquivo |
| `FatalAPIError` (401) | Chave inválida | Verificar a chave no dashboard do provedor |
| `FatalAPIError` (402) | Sem créditos | Recarregar créditos no provedor |
| `FatalAPIError` (404) | Modelo não encontrado | Verificar se o ID do modelo existe no provedor configurado |
| Páginas com `<!-- CONVERSION_FAILED page N -->` | Falha pontual | A conversão continua; re-rodar com `--resume` resolve |

---

## Comportamento ao responder o usuário

Quando o usuário pede para converter um PDF ou imagem:

1. **Identifique o contexto**: está escrevendo Python? → mostre código Python. Quer conversão direta no terminal? → use a CLI.
2. **Verifique credenciais**: se não há `.env` mencionado, pergunte antes de gerar o comando final.
3. **Execute ou gere**: se tiver acesso ao terminal e ao arquivo, rode diretamente. Senão, gere o comando/código pronto para usar.
4. **Confirme**: se rodou via CLI, confirme o arquivo de saída. Se gerou código, explique os parâmetros relevantes.
