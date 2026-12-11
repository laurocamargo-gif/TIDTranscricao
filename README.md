# TID Software · Transcrição de Reuniões

Aplicativo para Windows que transcreve áudio e vídeo de reuniões no próprio computador e gera a ata da reunião em PDF com a IA Claude.

## O que faz

- **Transcreve no próprio computador:** usa o faster-whisper (modelo `small`), com uma linha por frase no formato `[hh:mm:ss] texto`. O áudio não sai da máquina.
- **Gera a ata em PDF:** traz resumo, assuntos, decisões, ações (com responsável e prazo) e pendências.
- **Revisão antes do PDF:** a ata abre numa tela de conferência e edição. Ela permite reordenar assuntos, pré-visualizar o PDF e salvar rascunhos (`.tidata`) para continuar depois.
- **Importa transcrições prontas:** aceita `.txt`, `.vtt` e `.srt` exportados do Teams, Zoom ou Meet.
- **Ata de várias gravações:** junta várias gravações numa ata única, organizada por dia e sessão.
- **Três formas de usar a IA** (em "Configurar IA"):
  - **Minha conta Claude:** usa o Claude Code instalado na máquina, com o login da assinatura. Não tem custo por ata.
  - **Chave de API da Anthropic:** cobra por uso. O padrão é o Haiku; o Opus é opcional.
  - **Azure:** usa o Claude no Microsoft Foundry, faturado na assinatura Azure da empresa.

As chaves ficam salvas criptografadas com a proteção de dados do Windows (DPAPI), em `%APPDATA%\TID_Transcricao\config.json`.

## Estrutura

| Arquivo | Função |
|---|---|
| `transcricao.py` | Programa principal: interface (CustomTkinter), transcrição e telas da ata |
| `ata.py` | Motores de IA (Claude Code, API, Azure), rascunhos, leitura de VTT/SRT e geração do PDF (reportlab) |
| `assets/` | Logos e ícone da TID |
| `Gerar_Executavel.BAT` | Gera `dist\TID_Transcricao\TID_Transcricao.exe` com o PyInstaller |
| `Iniciar.BAT` | Roda o programa direto pelo Python |
| `LEIA-ME.txt` | Instruções para o usuário final (vai junto com o `.exe`) |

## Desenvolvimento

Requer Windows e Python 3.11.

```powershell
py -m pip install -r requirements.txt
py transcricao.py
```

## Gerar o executável

1. Coloque as pastas `ffmpeg\` (com `ffmpeg.exe` e `ffprobe.exe`) e `modelo\small\` (o modelo do faster-whisper) dentro de `dist\TID_Transcricao\`. Elas não estão no repositório por serem grandes (cerca de 900 MB). Dá para copiar essas pastas de uma instalação existente do programa.
2. Feche o programa, se estiver aberto, e rode `Gerar_Executavel.BAT`.
3. Para instalar em outro computador, copie a pasta `dist\TID_Transcricao` inteira.
