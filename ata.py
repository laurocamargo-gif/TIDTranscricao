"""Geração da ata de reunião: chave da API, redação com o Claude e PDF."""

import os
import re
import sys
import json
import base64
import ctypes
import ctypes.wintypes as wt

# Modelos para o modo "chave de API" (cobrança por uso)
MODELO_ECONOMICO = "claude-haiku-5-5"   # ~US$ 0,003 por ata de 1 h (padrão)
MODELO_QUALIDADE = "claude-opus-5-5"    # ~US$ 0,20 por ata de 1 h
MODELOS_API = {
    MODELO_ECONOMICO: "Econômico (Haiku)",
    MODELO_QUALIDADE: "Máxima qualidade (Opus)",
}

PASTA_CONFIG = os.path.join(
    os.environ.get("APPDATA") or os.path.expanduser("~"), "TID_Transcricao"
)
ARQUIVO_CONFIG = os.path.join(PASTA_CONFIG, "config.json")


# ---------------------------------------------------------------------------
# Chave da API (criptografada com a proteção de dados do Windows - DPAPI:
# só o mesmo usuário, no mesmo computador, consegue ler)
# ---------------------------------------------------------------------------

class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _para_blob(dados):
    buf = ctypes.create_string_buffer(dados, len(dados))
    return _Blob(len(dados), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(dados, proteger):
    entrada, _buf = _para_blob(dados)
    saida = _Blob()
    funcao = (ctypes.windll.crypt32.CryptProtectData if proteger
              else ctypes.windll.crypt32.CryptUnprotectData)
    if not funcao(ctypes.byref(entrada), None, None, None, None, 0,
                  ctypes.byref(saida)):
        raise OSError("Falha na criptografia do Windows.")
    try:
        return ctypes.string_at(saida.pbData, saida.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(saida.pbData)


def _ler_config():
    try:
        with open(ARQUIVO_CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _gravar_config(cfg):
    os.makedirs(PASTA_CONFIG, exist_ok=True)
    with open(ARQUIVO_CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def ler_chave():
    """Chave salva no programa; se não houver, a variável ANTHROPIC_API_KEY."""
    protegida = _ler_config().get("chave_api")
    if protegida:
        try:
            return _dpapi(base64.b64decode(protegida), False).decode("utf-8")
        except Exception:
            pass
    return os.environ.get("ANTHROPIC_API_KEY") or None


def ler_motor():
    """'claude_code' (conta Claude do usuário) ou 'api' (chave da API).

    Sem escolha salva: usa o Claude Code se existir; senão, a API (Haiku).
    Se a escolha salva for o Claude Code e ele sumiu do computador, cai
    para a API."""
    motor = _ler_config().get("motor")
    if motor == "azure":
        return "azure"
    tem_cc = localizar_claude_code() is not None
    if motor == "api" or (motor == "claude_code" and not tem_cc):
        return "api"
    if motor == "claude_code":
        return "claude_code"
    return "claude_code" if tem_cc else "api"


def salvar_motor(motor):
    cfg = _ler_config()
    cfg["motor"] = motor
    _gravar_config(cfg)


def ler_modelo_api():
    modelo = _ler_config().get("modelo_api")
    return modelo if modelo in MODELOS_API else MODELO_ECONOMICO


def salvar_modelo_api(modelo):
    cfg = _ler_config()
    cfg["modelo_api"] = modelo if modelo in MODELOS_API else MODELO_ECONOMICO
    _gravar_config(cfg)


def ia_configurada():
    motor = ler_motor()
    if motor == "claude_code":
        return localizar_claude_code() is not None
    if motor == "azure":
        az = ler_config_azure()
        return bool(az["endereco"] and az["chave"] and az["implantacao"])
    return bool(ler_chave())


# ---------------------------------------------------------------------------
# Azure (Claude no Microsoft Foundry): endereço do recurso, chave e o nome da
# implantação (deployment) criada no portal. A chave fica criptografada (DPAPI).
# ---------------------------------------------------------------------------

IMPLANTACAO_AZURE_PADRAO = "claude-haiku-5-5"


def ler_config_azure():
    cfg = _ler_config()
    chave = None
    if cfg.get("azure_chave"):
        try:
            chave = _dpapi(base64.b64decode(cfg["azure_chave"]), False).decode("utf-8")
        except Exception:
            chave = None
    return {
        "endereco": cfg.get("azure_endereco", ""),
        "chave": chave,
        "implantacao": cfg.get("azure_implantacao") or IMPLANTACAO_AZURE_PADRAO,
    }


def salvar_config_azure(endereco, implantacao, chave=None):
    """chave=None mantém a chave já salva."""
    cfg = _ler_config()
    cfg["azure_endereco"] = endereco.strip()
    cfg["azure_implantacao"] = implantacao.strip() or IMPLANTACAO_AZURE_PADRAO
    if chave:
        cfg["azure_chave"] = base64.b64encode(
            _dpapi(chave.strip().encode("utf-8"), True)).decode("ascii")
    _gravar_config(cfg)


def endereco_azure(texto):
    """Aceita o nome do recurso ("minha-empresa") ou a URL copiada do portal
    (ex.: https://minha-empresa.services.ai.azure.com/anthropic/v1/messages).
    Devolve ("resource", nome) ou ("base_url", url terminada em /anthropic/)."""
    t = (texto or "").strip().strip('"').rstrip("/")
    if not t:
        return None
    if "://" not in t and "." not in t:
        return ("resource", t)
    if "://" not in t:
        t = "https://" + t
    base = t.split("/anthropic")[0].rstrip("/")
    if "/" in base.split("://", 1)[1]:          # caminho estranho: usa só o host
        base = base.split("://", 1)[0] + "://" + base.split("://", 1)[1].split("/")[0]
    return ("base_url", base + "/anthropic/")


def salvar_chave(chave):
    cfg = _ler_config()
    if chave:
        cfg["chave_api"] = base64.b64encode(
            _dpapi(chave.strip().encode("utf-8"), True)
        ).decode("ascii")
    else:
        cfg.pop("chave_api", None)
    _gravar_config(cfg)


# ---------------------------------------------------------------------------
# Redação da ata com o Claude
# ---------------------------------------------------------------------------

ESQUEMA_ATA = {
    "type": "object",
    "properties": {
        "titulo": {"type": "string"},
        "data": {"type": "string"},
        "participantes": {"type": "array", "items": {"type": "string"}},
        "resumo": {"type": "string"},
        "assuntos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "titulo": {"type": "string"},
                    "discussao": {"type": "string"},
                },
                "required": ["titulo", "discussao"],
                "additionalProperties": False,
            },
        },
        "decisoes": {"type": "array", "items": {"type": "string"}},
        "acoes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "acao": {"type": "string"},
                    "responsavel": {"type": "string"},
                    "prazo": {"type": "string"},
                },
                "required": ["acao", "responsavel", "prazo"],
                "additionalProperties": False,
            },
        },
        "pendencias": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["titulo", "data", "participantes", "resumo", "assuntos",
                 "decisoes", "acoes", "pendencias"],
    "additionalProperties": False,
}

INSTRUCOES = """Você é o secretário responsável por redigir atas de reunião da TID Software.

Você receberá a transcrição automática de uma reunião, em português, com marcas de tempo. Redija a ata em português formal e objetivo, preenchendo os campos pedidos:

- titulo: um título curto que descreva a reunião. Se o usuário informou um título, use-o.
- data: a data informada pelo usuário; se ele não informou, a data citada na reunião; se nenhuma, deixe vazio.
- participantes: os nomes informados pelo usuário somados aos que aparecem na transcrição (quem fala, quem cumprimenta, quem é chamado pelo nome). Não invente nomes.
- Se a transcrição indicar quem está falando (ex.: "[00:01:02] Ana Souza: vou enviar o relatório"), use essa informação para identificar participantes e responsáveis pelas ações.
- resumo: um parágrafo com o objetivo e os principais resultados da reunião.
- assuntos: cada tema tratado, na ordem em que apareceu, com o que foi discutido (números, valores e argumentos relevantes).
- decisoes: apenas o que foi efetivamente decidido ou aprovado.
- acoes: tarefas combinadas. "responsavel" é a pessoa ou área citada; se ninguém foi citado, escreva "A definir". "prazo" é o prazo dito na reunião (ex.: "sexta-feira", "15/12"); se nenhum, escreva "A definir".
- pendencias: questões que ficaram em aberto ou para a próxima reunião.

Regras:
- Use somente o que está na transcrição e nas informações do usuário. Nunca invente decisões, prazos, nomes ou números.
- A transcrição automática pode ter erros de reconhecimento de fala. Corrija palavras claramente mal reconhecidas pelo contexto (ex.: "a Lugel" quando o assunto é custo fixo provavelmente é "aluguel"), mas não mude o sentido.
- Se uma lista não tiver itens, devolva uma lista vazia.
- Não cite as marcas de tempo na ata."""


# ---------------------------------------------------------------------------
# Ata única de várias gravações (ex.: visita de dois dias), por dia/sessão
# ---------------------------------------------------------------------------

_ASSUNTO = ESQUEMA_ATA["properties"]["assuntos"]
_ACAO = ESQUEMA_ATA["properties"]["acoes"]
_LISTA = {"type": "array", "items": {"type": "string"}}

ESQUEMA_ATA_SESSOES = {
    "type": "object",
    "properties": {
        "titulo": {"type": "string"},
        "periodo": {"type": "string"},
        "local": {"type": "string"},
        "participantes": _LISTA,
        "resumo": {"type": "string"},
        "sessoes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "titulo": {"type": "string"},
                    "data": {"type": "string"},
                    "resumo": {"type": "string"},
                    "assuntos": _ASSUNTO,
                },
                "required": ["titulo", "data", "resumo", "assuntos"],
                "additionalProperties": False,
            },
        },
        "decisoes": _LISTA,
        "acoes": _ACAO,
        "pendencias": _LISTA,
    },
    "required": ["titulo", "periodo", "local", "participantes", "resumo",
                 "sessoes", "decisoes", "acoes", "pendencias"],
    "additionalProperties": False,
}

INSTRUCOES_SESSOES = """Você é o secretário responsável por redigir atas da TID Software.

Você receberá as transcrições automáticas de várias gravações (sessões) feitas em sequência — por exemplo, as reuniões de uma visita de dois dias a um cliente. Cada sessão vem identificada com número, nome e data. Redija UMA ÚNICA ata, em português formal e objetivo, organizada por dia/sessão:

- titulo: o título informado pelo usuário; se não houver, um título curto que descreva o conjunto (ex.: "Visita técnica ao Cliente X").
- periodo: o período informado pelo usuário; se não houver, monte a partir das datas das sessões (ex.: "24 e 25/11/2026").
- local: o local informado pelo usuário ou citado nas gravações; se nenhum, deixe vazio.
- participantes: os nomes informados pelo usuário somados aos que aparecem nas transcrições. Não invente nomes.
- resumo: um parágrafo com o objetivo e os principais resultados do conjunto de sessões.
- sessoes: UMA entrada para cada sessão recebida, na mesma ordem, mantendo o nome e a data informados. Para cada uma: "resumo" (2 a 3 frases sobre a sessão) e "assuntos" (cada tema tratado nela, com o que foi discutido: números, valores e argumentos relevantes).
- decisoes: o que foi efetivamente decidido em todas as sessões, consolidado e sem repetições. Indique a sessão entre parênteses no fim, ex.: "(Dia 1 – Reunião com o financeiro)".
- acoes: todas as tarefas combinadas, consolidadas e sem repetições. "responsavel" é a pessoa ou área citada, ou "A definir". "prazo" é o prazo dito, ou "A definir".
- pendencias: o que ficou em aberto ao final de tudo (se algo pendente numa sessão foi resolvido numa sessão seguinte, não é pendência).

Regras:
- Use somente o que está nas transcrições e nas informações do usuário. Nunca invente decisões, prazos, nomes ou números.
- Se a transcrição indicar quem está falando (ex.: "[00:01:02] Ana Souza: ..."), use isso para identificar participantes e responsáveis.
- As transcrições automáticas podem ter erros de reconhecimento de fala. Corrija palavras claramente mal reconhecidas pelo contexto, sem mudar o sentido.
- Se uma lista não tiver itens, devolva uma lista vazia.
- Não cite as marcas de tempo na ata."""


def montar_pedido_sessoes(sessoes, titulo="", periodo="", local="",
                          participantes="", observacoes=""):
    """sessoes: lista de dicts {"nome", "data", "texto"} já na ordem final."""
    info = []
    for rotulo, valor in (("Título informado", titulo), ("Período informado", periodo),
                          ("Local informado", local),
                          ("Participantes informados", participantes),
                          ("Observações do usuário", observacoes)):
        if valor.strip():
            info.append(f"{rotulo}: {valor.strip()}")
    def attr(v):
        return str(v).replace('"', "'").strip()

    blocos = [
        f'<sessao numero="{i}" nome="{attr(s["nome"])}" data="{attr(s["data"])}">\n'
        f'{s["texto"]}\n</sessao>'
        for i, s in enumerate(sessoes, 1)
    ]
    return (
        "<informacoes_do_usuario>\n"
        + ("\n".join(info) or "O usuário não informou dados adicionais.")
        + "\n</informacoes_do_usuario>\n\n"
        + "\n\n".join(blocos)
        + f"\n\nRedija a ata única destas {len(sessoes)} sessões, organizada por dia/sessão."
    )


def gerar_ata_sessoes_auto(sessoes, **dados):
    pedido = montar_pedido_sessoes(sessoes, **dados)
    return _executar_auto(pedido, INSTRUCOES_SESSOES, ESQUEMA_ATA_SESSOES)


class ErroAta(Exception):
    """Erro com mensagem pronta para mostrar ao usuário."""


# ---------------------------------------------------------------------------
# Rascunho da revisão (para continuar a conferência depois)
# ---------------------------------------------------------------------------

EXT_RASCUNHO = ".tidata"
_TIPO_RASCUNHO = "rascunho_ata_tid"


def salvar_rascunho(caminho, dados):
    """Grava o rascunho (JSON) de forma segura: escreve num temporário e só
    então substitui o arquivo, para não corromper o anterior."""
    from datetime import datetime
    conteudo = dict(dados, tipo=_TIPO_RASCUNHO, versao=1,
                    salvo_em=datetime.now().isoformat(timespec="seconds"))
    temporario = caminho + ".tmp"
    with open(temporario, "w", encoding="utf-8") as f:
        json.dump(conteudo, f, ensure_ascii=False, indent=1)
    os.replace(temporario, caminho)


def ler_rascunho(caminho):
    try:
        with open(caminho, encoding="utf-8") as f:
            dados = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise ErroAta(f"Não foi possível abrir o rascunho:\n{e}")
    if dados.get("tipo") != _TIPO_RASCUNHO or not isinstance(dados.get("ata"), dict):
        raise ErroAta("Este arquivo não é um rascunho de ata do TID Transcrição.")
    return dados


# ---------------------------------------------------------------------------
# Leitura de transcrições: .txt (deste programa ou qualquer texto),
# .vtt (Teams, Zoom, Meet) e .srt (legendas)
# ---------------------------------------------------------------------------

EXTENSOES_TRANSCRICAO = (".txt", ".vtt", ".srt")

_TEMPO_LEGENDA = re.compile(
    r"(\d{1,2}:)?(\d{1,2}):(\d{2})[.,]\d{1,3}\s*-->\s*[\d:.,]+")


def _ler_texto(caminho):
    for cod in ("utf-8-sig", "cp1252"):
        try:
            with open(caminho, encoding=cod) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(caminho, encoding="utf-8", errors="replace") as f:
        return f.read()


def _hms(h, m, s):
    return f"{int(h or 0):02d}:{int(m):02d}:{int(s):02d}"


def _legenda_para_texto(conteudo):
    """Converte .vtt/.srt em linhas "[hh:mm:ss] Nome: fala", juntando
    falas seguidas da mesma pessoa."""
    falas = []  # [tempo, nome, texto]
    for bloco in re.split(r"\n\s*\n", conteudo.replace("\r", "")):
        linhas = [l.strip() for l in bloco.strip().split("\n") if l.strip()]
        tempo, texto = None, []
        for l in linhas:
            m = _TEMPO_LEGENDA.search(l)
            if m and tempo is None:
                h = (m.group(1) or "0:").rstrip(":")
                tempo = _hms(h, m.group(2), m.group(3))
            elif tempo is not None:
                texto.append(l)
        if not tempo or not texto:
            continue
        frase = " ".join(texto)
        nome = ""
        v = re.match(r"<v\s+([^>]+)>", frase)          # Teams: <v Ana Souza>fala</v>
        if v:
            nome = v.group(1).strip()
        frase = re.sub(r"<[^>]+>", "", frase).strip()  # remove marcações
        if not nome:
            p = re.match(r"^([A-ZÀ-Ý][\wÀ-ÿ .'-]{1,40}):\s+(.+)$", frase)  # "Ana: fala"
            if p:
                nome, frase = p.group(1).strip(), p.group(2).strip()
        if not frase:
            continue
        if falas and falas[-1][1] == nome and nome:
            falas[-1][2] += " " + frase
        else:
            falas.append([tempo, nome, frase])
    return "\n".join(
        f"[{t}] {n}: {f}" if n else f"[{t}] {f}" for t, n, f in falas)


def ler_transcricao(caminho):
    """Lê um arquivo de transcrição e devolve o texto para a IA."""
    conteudo = _ler_texto(caminho)
    ext = os.path.splitext(caminho)[1].lower()
    if ext in (".vtt", ".srt") or (
            ext == ".txt" and "-->" in conteudo[:2000]):
        convertido = _legenda_para_texto(conteudo)
        if convertido.strip():
            return convertido
    return conteudo.strip()


class ErroLoginClaude(ErroAta):
    """O Claude Code está instalado, mas sem login válido."""


# ---------------------------------------------------------------------------
# Motor 1: Claude Code instalado no computador (usa a conta/assinatura Claude
# do usuário, sem chave de API e sem cobrança por uso)
# ---------------------------------------------------------------------------

SEM_JANELA = 0x08000000  # CREATE_NO_WINDOW


def _mais_recente(caminhos):
    existentes = [c for c in caminhos if os.path.isfile(c)]
    return max(existentes, key=os.path.getmtime) if existentes else None


def localizar_claude_code():
    """Procura o claude.exe: caminho escolhido pelo usuário, Claude Code
    instalado à parte (PATH, .local\\bin, npm) ou a cópia que o app Claude
    para desktop mantém em %LOCALAPPDATA%."""
    import glob
    import shutil

    manual = _ler_config().get("caminho_claude")
    if manual and os.path.isfile(manual):
        return manual

    casa = os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA", os.path.join(casa, "AppData", "Local"))
    roaming = os.environ.get("APPDATA", os.path.join(casa, "AppData", "Roaming"))

    for c in (shutil.which("claude"),
              os.path.join(casa, ".local", "bin", "claude.exe"),
              os.path.join(roaming, "npm", "claude.cmd")):
        if c and os.path.isfile(c):
            return c

    # App Claude para desktop (instalador comum e versão da Microsoft Store).
    # A pasta muda a cada atualização, então pega a versão mais recente.
    padroes = [
        os.path.join(local, "Claude-Data", "*", "claude-code", "*", "*", "claude.exe"),
        os.path.join(local, "Claude-Data", "*", "claude-code", "*", "claude.exe"),
        os.path.join(local, "Packages", "*Claude*", "LocalCache", "Local",
                     "Claude-Data", "*", "claude-code", "*", "*", "claude.exe"),
        os.path.join(local, "AnthropicClaude", "**", "claude-code", "**", "claude.exe"),
        os.path.join(roaming, "Claude", "**", "claude-code", "**", "claude.exe"),
    ]
    achados = []
    for p in padroes:
        achados += glob.glob(p, recursive="**" in p)
    return _mais_recente(achados)


def definir_caminho_claude(caminho):
    """Guarda o caminho do claude.exe escolhido manualmente (None limpa)."""
    cfg = _ler_config()
    if caminho:
        cfg["caminho_claude"] = caminho
    else:
        cfg.pop("caminho_claude", None)
    _gravar_config(cfg)


def abrir_login_claude_code():
    """Abre uma janela de terminal com o login da conta Claude."""
    import subprocess
    exe = localizar_claude_code()
    if not exe:
        raise ErroAta("O Claude Code não está instalado neste computador.")
    subprocess.Popen(
        ["cmd", "/k", exe, "auth", "login"],
        creationflags=0x00000010,  # CREATE_NEW_CONSOLE
    )


def _montar_pedido(transcricao, titulo, data, participantes, observacoes):
    info = []
    if titulo.strip():
        info.append(f"Título informado: {titulo.strip()}")
    if data.strip():
        info.append(f"Data informada: {data.strip()}")
    if participantes.strip():
        info.append(f"Participantes informados: {participantes.strip()}")
    if observacoes.strip():
        info.append(f"Observações do usuário: {observacoes.strip()}")
    bloco_info = "\n".join(info) or "O usuário não informou dados adicionais."
    return (
        f"<informacoes_do_usuario>\n{bloco_info}\n</informacoes_do_usuario>\n\n"
        f"<transcricao>\n{transcricao}\n</transcricao>\n\n"
        "Redija a ata desta reunião."
    )


def gerar_ata_claude_code(transcricao, titulo="", data="", participantes="",
                          observacoes=""):
    pedido = _montar_pedido(transcricao, titulo, data, participantes, observacoes)
    return _executar_claude_code(pedido, INSTRUCOES, ESQUEMA_ATA)


def _executar_claude_code(pedido, instrucoes, esquema):
    import subprocess
    import tempfile

    exe = localizar_claude_code()
    if not exe:
        raise ErroAta("O Claude Code não foi encontrado neste computador. "
                      "Instale-o ou use uma chave de API em \"Configurar IA\".")

    comando = [
        exe, "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(esquema),
        "--system-prompt", instrucoes,
        "--tools", "",                 # só redige; não executa nada
        "--no-session-persistence",
        "--model", "opus",
        "--fallback-model", "sonnet",
    ]

    try:
        r = subprocess.run(
            comando, input=pedido, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=900,
            cwd=tempfile.gettempdir(), creationflags=SEM_JANELA,
        )
    except subprocess.TimeoutExpired:
        raise ErroAta("A IA demorou demais para responder. Tente novamente.")
    except OSError as e:
        raise ErroAta(f"Não foi possível executar o Claude Code:\n{e}")

    try:
        saida = json.loads(r.stdout)
    except json.JSONDecodeError:
        detalhe = (r.stderr or r.stdout or "").strip()[:400]
        raise ErroAta(f"Resposta inesperada do Claude Code.\n{detalhe}")

    if saida.get("is_error"):
        msg = str(saida.get("result") or "")
        baixo = msg.lower()
        if ("authenticate" in baixo or "login" in baixo or "oauth" in baixo
                or "not logged" in baixo or "401" in baixo):
            raise ErroLoginClaude(
                "Sua conta Claude não está conectada neste computador "
                "(ou o login expirou).")
        if "limit" in baixo or "usage" in baixo or "429" in baixo:
            raise ErroAta("O limite de uso da sua assinatura Claude foi "
                          "atingido. Tente novamente mais tarde.\n\n" + msg[:300])
        raise ErroAta(f"O Claude Code retornou um erro:\n{msg[:400]}")

    ata = saida.get("structured_output")
    if not isinstance(ata, dict):
        try:
            ata = json.loads(saida.get("result") or "")
        except (json.JSONDecodeError, TypeError):
            raise ErroAta("A resposta da IA veio em formato inesperado. "
                          "Tente novamente.")
    return ata


def _executar_auto(pedido, instrucoes, esquema):
    """Usa o motor escolhido em "Configurar IA"."""
    motor = ler_motor()
    if motor == "claude_code":
        return _executar_claude_code(pedido, instrucoes, esquema)
    if motor == "azure":
        return _executar_api(pedido, instrucoes, esquema, None, azure=ler_config_azure())
    return _executar_api(pedido, instrucoes, esquema, ler_chave())


def gerar_ata_auto(transcricao, titulo="", data="", participantes="",
                   observacoes=""):
    pedido = _montar_pedido(transcricao, titulo, data, participantes, observacoes)
    return _executar_auto(pedido, INSTRUCOES, ESQUEMA_ATA)


# ---------------------------------------------------------------------------
# Motor 2: API da Anthropic com chave (cobrança por uso)
# ---------------------------------------------------------------------------

def gerar_ata(transcricao, chave, titulo="", data="", participantes="",
              observacoes="", modelo=None):
    conteudo = _montar_pedido(transcricao, titulo, data, participantes, observacoes)
    return _executar_api(conteudo, INSTRUCOES, ESQUEMA_ATA, chave, modelo)


def _executar_api(conteudo, instrucoes, esquema, chave, modelo=None, azure=None):
    """API da Anthropic (chave sk-ant-) ou, com `azure`, Claude no Microsoft
    Foundry: mesmo pedido, só muda o cliente e o modelo vira o nome da
    implantação."""
    import anthropic

    onde = "Azure" if azure else "Anthropic"
    if azure:
        destino = endereco_azure(azure.get("endereco"))
        if not destino or not azure.get("chave"):
            raise ErroAta("A conexão com a Azure não está completa. Abra "
                          "\"Configurar IA\" e informe o endereço e a chave.")
        cliente = anthropic.AnthropicFoundry(
            api_key=azure["chave"], timeout=600.0, **{destino[0]: destino[1]})
        modelo = azure.get("implantacao") or IMPLANTACAO_AZURE_PADRAO
    else:
        if not chave:
            raise ErroAta("Nenhuma chave de API configurada. Abra \"Configurar IA\".")
        cliente = anthropic.Anthropic(api_key=chave, timeout=600.0)
        modelo = modelo or ler_modelo_api()
    pedido = dict(
        model=modelo,
        max_tokens=16000,
        system=instrucoes,
        messages=[{"role": "user", "content": conteudo}],
        output_config={
            "effort": "medium",
            "format": {"type": "json_schema", "schema": esquema},
        },
    )

    try:
        if modelo == MODELO_QUALIDADE and not azure:
            # Opus: se recusar por política, outro modelo assume (no Haiku
            # esse recurso não existe, então vai pelo pedido normal)
            resposta = cliente.beta.messages.create(
                **pedido,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        else:
            resposta = cliente.messages.create(**pedido)
    except anthropic.AuthenticationError:
        raise ErroAta(f"A chave da {onde} foi recusada. Confira em "
                      "\"Configurar IA\" e tente novamente.")
    except anthropic.PermissionDeniedError:
        raise ErroAta(f"A chave da {onde} não tem permissão para usar este "
                      "modelo. Verifique a conta.")
    except anthropic.NotFoundError:
        if azure:
            raise ErroAta(f"A implantação \"{modelo}\" não foi encontrada na "
                          "Azure. Confira o nome da implantação (deployment) e o "
                          "endereço do recurso em \"Configurar IA\".")
        raise ErroAta("Modelo não encontrado na API da Anthropic.")
    except anthropic.RateLimitError:
        raise ErroAta("Limite de uso da API atingido no momento. Aguarde "
                      "alguns minutos e tente novamente.")
    except anthropic.BadRequestError as e:
        msg = str(getattr(e, "message", e))
        if not azure and ("credit" in msg.lower() or "billing" in msg.lower()):
            raise ErroAta("A conta da API está sem créditos. Adicione "
                          "créditos no console da Anthropic.")
        raise ErroAta(f"A API recusou o pedido:\n{msg}")
    except anthropic.APIStatusError as e:
        raise ErroAta(f"Erro no serviço de IA ({e.status_code}). "
                      "Tente novamente em instantes.")
    except anthropic.APIConnectionError:
        if azure:
            raise ErroAta("Não foi possível conectar à Azure. Verifique a "
                          "internet e o endereço do recurso em \"Configurar IA\".")
        raise ErroAta("Sem conexão com o serviço de IA. Verifique a "
                      "internet e tente novamente.")

    if resposta.stop_reason == "refusal":
        raise ErroAta("A IA não pôde redigir a ata desta transcrição.")
    if resposta.stop_reason == "max_tokens":
        raise ErroAta("A ata ficou maior que o limite. Tente novamente.")

    # Usa o último bloco de texto (se houve troca de modelo, é o da resposta final)
    textos = [b.text for b in resposta.content if b.type == "text"]
    texto = textos[-1] if textos else ""
    try:
        ata = json.loads(texto)
    except json.JSONDecodeError:
        raise ErroAta("A resposta da IA veio em formato inesperado. "
                      "Tente novamente.")
    return ata


# ---------------------------------------------------------------------------
# Texto editável <-> ata (usado na janela de revisão)
# ---------------------------------------------------------------------------

def assuntos_para_texto(assuntos):
    return "\n\n".join(f"# {a['titulo']}\n{a['discussao']}" for a in assuntos)


def texto_para_assuntos(texto):
    assuntos = []
    for bloco in re.split(r"\n(?=#)", texto.strip()):
        linhas = bloco.strip().splitlines()
        if not linhas:
            continue
        if linhas[0].startswith("#"):
            titulo = linhas[0].lstrip("#").strip()
            corpo = "\n".join(linhas[1:]).strip()
        else:
            titulo, corpo = "Assunto", "\n".join(linhas).strip()
        if titulo or corpo:
            assuntos.append({"titulo": titulo, "discussao": corpo})
    return assuntos


def acoes_para_texto(acoes):
    return "\n".join(
        f"{a['acao']} | {a['responsavel']} | {a['prazo']}" for a in acoes
    )


def texto_para_acoes(texto):
    acoes = []
    for linha in texto.splitlines():
        if not linha.strip():
            continue
        partes = [p.strip() for p in linha.split("|")]
        partes += ["A definir"] * (3 - len(partes))
        acoes.append({
            "acao": partes[0],
            "responsavel": partes[1] or "A definir",
            "prazo": " | ".join(partes[2:]) or "A definir",
        })
    return acoes


def linhas_para_lista(texto):
    return [l.strip().lstrip("•-").strip() for l in texto.splitlines()
            if l.strip()]


# ---------------------------------------------------------------------------
# PDF com a identidade da TID Software
# ---------------------------------------------------------------------------

VERMELHO = "#B70E0C"
CINZA_TEXTO = "#333333"
CINZA_SUAVE = "#7A7A7A"
CINZA_LINHA = "#E2E2E2"
CINZA_FUNDO = "#F5F5F5"


def _registrar_fontes():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    pasta = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    try:
        pdfmetrics.registerFont(TTFont("TID", os.path.join(pasta, "segoeui.ttf")))
        pdfmetrics.registerFont(TTFont("TID-Bold", os.path.join(pasta, "segoeuib.ttf")))
        from reportlab.lib.fonts import addMapping
        addMapping("TID", 0, 0, "TID")
        addMapping("TID", 1, 0, "TID-Bold")
        return "TID", "TID-Bold"
    except Exception:
        return "Helvetica", "Helvetica-Bold"


def _esc(texto):
    return (str(texto).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace("\n", "<br/>"))


def gerar_pdf(ata, destino, logo=None, duracao="", arquivo_origem="",
              transcricao=None):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_JUSTIFY
    from reportlab.platypus import (
        BaseDocTemplate, Frame, PageTemplate, Paragraph, Spacer, Table,
        TableStyle, Image, KeepTogether, PageBreak
    )

    fonte, fonte_negrito = _registrar_fontes()
    vermelho = colors.HexColor(VERMELHO)
    texto_cor = colors.HexColor(CINZA_TEXTO)
    suave = colors.HexColor(CINZA_SUAVE)
    linha = colors.HexColor(CINZA_LINHA)
    fundo = colors.HexColor(CINZA_FUNDO)

    est = {
        "titulo": ParagraphStyle("titulo", fontName=fonte_negrito, fontSize=18,
                                 leading=23, textColor=texto_cor, spaceAfter=2),
        "rotulo": ParagraphStyle("rotulo", fontName=fonte_negrito, fontSize=8,
                                 leading=10, textColor=vermelho),
        "secao": ParagraphStyle("secao", fontName=fonte_negrito, fontSize=12,
                                leading=16, textColor=vermelho,
                                spaceBefore=14, spaceAfter=6,
                                keepWithNext=1),  # título nunca fica sozinho no pé da página
        "sub": ParagraphStyle("sub", fontName=fonte_negrito, fontSize=10.5,
                              leading=14, textColor=texto_cor, spaceBefore=6,
                              spaceAfter=2, keepWithNext=1),
        "corpo": ParagraphStyle("corpo", fontName=fonte, fontSize=10,
                                leading=14.5, textColor=texto_cor,
                                alignment=TA_JUSTIFY),
        "item": ParagraphStyle("item", fontName=fonte, fontSize=10,
                               leading=14.5, textColor=texto_cor,
                               leftIndent=14, bulletIndent=2, spaceAfter=3,
                               alignment=TA_JUSTIFY),
        "celula": ParagraphStyle("celula", fontName=fonte, fontSize=9,
                                 leading=12, textColor=texto_cor),
        "cab": ParagraphStyle("cab", fontName=fonte_negrito, fontSize=9,
                              leading=12, textColor=colors.white),
        "info": ParagraphStyle("info", fontName=fonte, fontSize=9.5,
                               leading=13, textColor=texto_cor),
        "vazio": ParagraphStyle("vazio", fontName=fonte, fontSize=10,
                                leading=14, textColor=suave),
        "transc": ParagraphStyle("transc", fontName=fonte, fontSize=8.5,
                                 leading=11.5, textColor=texto_cor,
                                 spaceAfter=2),
    }

    largura, altura = A4
    margem = 18 * mm
    util = largura - 2 * margem

    def decorar(canvas, doc):
        canvas.saveState()
        # faixa vermelha no topo
        canvas.setFillColor(vermelho)
        canvas.rect(0, altura - 5, largura, 5, stroke=0, fill=1)
        # rodapé
        canvas.setStrokeColor(linha)
        canvas.setLineWidth(0.6)
        canvas.line(margem, 14 * mm, largura - margem, 14 * mm)
        canvas.setFont(fonte, 7.5)
        canvas.setFillColor(suave)
        canvas.drawString(margem, 10 * mm,
                          "TID Software")
        canvas.drawRightString(largura - margem, 10 * mm, f"Página {doc.page}")
        canvas.restoreState()

    doc = BaseDocTemplate(
        destino, pagesize=A4, leftMargin=margem, rightMargin=margem,
        topMargin=16 * mm, bottomMargin=20 * mm,
        title=ata.get("titulo") or "Ata de reunião", author="TID Software",
    )
    doc.addPageTemplates([PageTemplate(
        id="ata", onPage=decorar,
        frames=[Frame(margem, 20 * mm, util, altura - 36 * mm, id="f",
                      leftPadding=0, rightPadding=0, topPadding=0,
                      bottomPadding=0)],
    )])

    h = []

    # Cabeçalho: logo + "ATA DE REUNIÃO"
    if logo and os.path.isfile(logo):
        from reportlab.lib.utils import ImageReader
        iw, ih = ImageReader(logo).getSize()
        alt = 13 * mm
        img = Image(logo, width=alt * iw / ih, height=alt)
        img.hAlign = "LEFT"
        cab = Table([[img, Paragraph("ATA DE REUNIÃO", ParagraphStyle(
            "ata", fontName=fonte_negrito, fontSize=10, textColor=suave,
            alignment=2))]], colWidths=[util * 0.6, util * 0.4])
        cab.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ]))
        h.append(cab)
        h.append(Spacer(1, 8 * mm))

    h.append(Paragraph(_esc(ata.get("titulo") or "Ata de reunião"), est["titulo"]))
    h.append(Spacer(1, 4 * mm))

    # Quadro de informações
    participantes = ", ".join(ata.get("participantes") or []) or "Não identificados"
    sessoes = ata.get("sessoes")          # presente na ata de várias gravações
    if sessoes is not None:
        dados = [("PERÍODO", ata.get("periodo") or "Não informado")]
        if (ata.get("local") or "").strip():
            dados.append(("LOCAL", ata["local"]))
        dados.append(("PARTICIPANTES", participantes))
        dados.append(("SESSÕES", "; ".join(
            f"{i}. {s.get('titulo', '')}" + (f" ({s['data']})" if s.get("data") else "")
            for i, s in enumerate(sessoes, 1)) or "—"))
    else:
        dados = [
            ("DATA", ata.get("data") or "Não informada"),
            ("PARTICIPANTES", participantes),
        ]
    quadro = Table(
        [[Paragraph(r, est["rotulo"]), Paragraph(_esc(v), est["info"])]
         for r, v in dados],
        colWidths=[32 * mm, util - 32 * mm],
    )
    quadro.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), fundo),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("LINEBEFORE", (0, 0), (0, -1), 2.5, vermelho),
    ]))
    h.append(quadro)

    def secao(nome):
        h.append(Paragraph(nome, est["secao"]))

    def lista(itens, vazio):
        if not itens:
            h.append(Paragraph(vazio, est["vazio"]))
        for i in itens:
            h.append(Paragraph(_esc(i), est["item"], bulletText="•"))

    secao("Resumo")
    h.append(Paragraph(_esc(ata.get("resumo") or "—"), est["corpo"]))

    def assuntos_numerados(assuntos, prefixo=""):
        if not assuntos:
            h.append(Paragraph("Nenhum assunto registrado.", est["vazio"]))
        for n, a in enumerate(assuntos, 1):
            h.append(KeepTogether([
                Paragraph(f"{prefixo}{n}. {_esc(a.get('titulo', ''))}", est["sub"]),
                Paragraph(_esc(a.get("discussao", "")), est["corpo"]),
            ]))

    if sessoes is not None:
        # Uma seção por dia/sessão
        secao("Sessões")
        estilo_sessao = ParagraphStyle(
            "sessao", parent=est["sub"], fontSize=11.5, leading=15,
            spaceBefore=12, spaceAfter=2, textColor=texto_cor)
        estilo_resumo_sessao = ParagraphStyle(
            "resumo_sessao", parent=est["corpo"], textColor=suave, spaceAfter=4)
        for i, s in enumerate(sessoes, 1):
            data_s = f" &nbsp;·&nbsp; {_esc(s['data'])}" if s.get("data") else ""
            cab = Table([[Paragraph(
                f'<font color="{VERMELHO}">Sessão {i}</font> &nbsp;—&nbsp; '
                f"{_esc(s.get('titulo', ''))}{data_s}", estilo_sessao)]],
                colWidths=[util])
            cab.setStyle(TableStyle([
                ("LINEBELOW", (0, 0), (-1, -1), 0.8, linha),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            bloco = [Spacer(1, 4 * mm), cab]
            if (s.get("resumo") or "").strip():
                bloco.append(Paragraph(_esc(s["resumo"]), estilo_resumo_sessao))
            h.append(KeepTogether(bloco))
            assuntos_numerados(s.get("assuntos") or [], prefixo=f"{i}.")
    else:
        secao("Assuntos tratados")
        assuntos_numerados(ata.get("assuntos") or [])

    secao("Decisões")
    lista(ata.get("decisoes") or [], "Nenhuma decisão registrada.")

    secao("Ações combinadas")
    acoes = ata.get("acoes") or []
    if not acoes:
        h.append(Paragraph("Nenhuma ação registrada.", est["vazio"]))
    else:
        linhas = [[Paragraph("Ação", est["cab"]),
                   Paragraph("Responsável", est["cab"]),
                   Paragraph("Prazo", est["cab"])]]
        for a in acoes:
            linhas.append([Paragraph(_esc(a.get("acao", "")), est["celula"]),
                           Paragraph(_esc(a.get("responsavel", "")), est["celula"]),
                           Paragraph(_esc(a.get("prazo", "")), est["celula"])])
        tabela = Table(linhas, colWidths=[util * 0.58, util * 0.24, util * 0.18],
                       repeatRows=1)
        tabela.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), vermelho),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, fundo]),
            ("LINEBELOW", (0, 1), (-1, -1), 0.5, linha),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ]))
        h.append(tabela)

    secao("Pendências e próximos passos")
    lista(ata.get("pendencias") or [], "Nenhuma pendência registrada.")

    if transcricao:
        h.append(PageBreak())
        secao("Anexo · Transcrição completa")
        for l in transcricao.splitlines():
            if l.strip():
                m = re.match(r"\[(\d\d:\d\d:\d\d)\]\s*(.*)", l)
                if m:
                    h.append(Paragraph(
                        f'<font color="{CINZA_SUAVE}">{m.group(1)}</font>&nbsp;&nbsp;'
                        f"{_esc(m.group(2))}", est["transc"]))
                elif l.startswith("=== ") and l.rstrip().endswith(" ==="):
                    # cabeçalho de sessão no anexo de várias gravações
                    h.append(Paragraph(_esc(l.strip("= ").strip()), est["sub"]))
                else:
                    h.append(Paragraph(_esc(l), est["transc"]))

    doc.build(h)
    return destino
