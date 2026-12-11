
import os
import re
import sys
import time
from datetime import datetime
import subprocess
import tempfile
import threading
from tkinter import filedialog, messagebox

import customtkinter as ctk
import ata
from faster_whisper import WhisperModel, BatchedInferencePipeline

arquivo = None
processando = False
ultimo_destino = None
ultima_origem = None        # gravação que gerou a última transcrição
inicio_processo = None      # quando o usuário clicou em Iniciar
inicio_transcricao = None   # quando o modelo começou a transcrever
progresso_atual = 0.0       # 0 a 100

# Ajustes de velocidade (medidos num i5 de 4 núcleos)
TAMANHO_LOTE = 8   # trechos processados em paralelo pelo modo em lote
BEAM_SIZE = 1      # 1 = mais rápido; 3 ou 5 = um pouco mais preciso
FIM_DE_FRASE = (".", "?", "!", "…")  # quebra de linha a cada frase

EXTENSOES = "*.mp4 *.mp3 *.wav *.m4a *.mkv *.mov *.webm *.ogg *.aac *.wma"
EXTENSOES_TRANSCRICAO = "*.txt *.vtt *.srt"


def nucleos_fisicos():
    # Usar só os núcleos físicos foi mais rápido que usar todas as threads
    try:
        import psutil
        n = psutil.cpu_count(logical=False)
        if n:
            return n
    except Exception:
        pass
    return max(1, (os.cpu_count() or 2) // 2)


# Pasta base: ao lado do .exe (versão empacotada) ou do script (.py)
if getattr(sys, "frozen", False):
    PASTA_BASE = os.path.dirname(sys.executable)
else:
    PASTA_BASE = os.path.dirname(os.path.abspath(__file__))

# Usa ffmpeg/modelo embutidos se existirem; senão, os do sistema
PASTA_FFMPEG = os.path.join(PASTA_BASE, "ffmpeg")
FFMPEG = os.path.join(PASTA_FFMPEG, "ffmpeg.exe")
FFPROBE = os.path.join(PASTA_FFMPEG, "ffprobe.exe")
if not os.path.isfile(FFMPEG):
    FFMPEG = "ffmpeg"
if not os.path.isfile(FFPROBE):
    FFPROBE = "ffprobe"

PASTA_MODELO = os.path.join(PASTA_BASE, "modelo", "small")
MODELO = PASTA_MODELO if os.path.isfile(
    os.path.join(PASTA_MODELO, "model.bin")
) else "small"

# Evita abrir janelas de console do ffmpeg no Windows
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# Diagnóstico sem janela: TID_Transcricao.exe --teste-ata <transcricao.txt> <saida.pdf>
# Gera a ata com a chave configurada e grava o PDF (útil para suporte).
if len(sys.argv) == 4 and sys.argv[1] == "--teste-ata":
    import ata as _ata
    _log = os.path.splitext(sys.argv[3])[0] + "_log.txt"
    try:
        with open(sys.argv[2], encoding="utf-8") as _f:
            _texto = _f.read()
        _res = _ata.gerar_ata_auto(_texto)
        _ata.gerar_pdf(
            _res, sys.argv[3],
            logo=os.path.join(getattr(sys, "_MEIPASS", PASTA_BASE), "assets", "logo_tid.png"),
            transcricao=_texto)
        _msg = "OK"
    except Exception as _e:
        _msg = f"ERRO: {_e.__class__.__name__}: {_e}"
    with open(_log, "w", encoding="utf-8") as _f:
        _f.write(_msg)
    sys.exit(0)


# ---------------------------------------------------------------------------
# Visual
# ---------------------------------------------------------------------------

FONTE = "Segoe UI"

# Paleta da TID Software (tidsoftware.com.br) — (claro, escuro)
COR_FUNDO = ("#F2F2F2", "#1A1A1A")
COR_CARTAO = ("#FFFFFF", "#262626")
COR_BORDA = ("#E2E2E2", "#383838")
COR_TEXTO = ("#333333", "#EDEDED")
COR_SUAVE = ("#7A7A7A", "#A3A3A3")
COR_DESTAQUE = ("#B70E0C", "#D8312B")         # vermelho TID
COR_DESTAQUE_HOVER = ("#A6241D", "#B70E0C")
COR_ICONE_FUNDO = ("#FBEBEA", "#3A2120")
COR_SUCESSO = ("#2E7D32", "#4CAF50")
COR_SUCESSO_FUNDO = ("#EEF7EE", "#1E2B1F")
COR_ERRO = ("#B70E0C", "#F07167")
COR_TRILHO = ("#E6E6E6", "#383838")

# Logo e ícone: dentro do .exe (_MEIPASS) ou na pasta assets ao lado do .py
PASTA_RECURSOS = os.path.join(
    getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))),
    "assets"
)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def obter_duracao(caminho):
    comando = [
        FFPROBE,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        caminho
    ]

    resultado = subprocess.run(
        comando,
        capture_output=True,
        text=True,
        check=True,
        creationflags=SEM_JANELA
    )

    return float(resultado.stdout.strip())


def extrair_audio(origem, destino):
    comando = [
        FFMPEG,
        "-nostdin",
        "-y",
        "-loglevel", "error",
        "-i", origem,
        "-vn",
        "-ac", "1",
        "-ar", "16000",
        "-c:a", "pcm_s16le",
        destino
    ]

    subprocess.run(
        comando,
        check=True,
        capture_output=True,
        text=True,
        creationflags=SEM_JANELA
    )


def formatar_tempo(segundos):
    total = int(segundos)

    horas = total // 3600
    minutos = (total % 3600) // 60
    segundos = total % 60

    return f"{horas:02d}:{minutos:02d}:{segundos:02d}"


def formatar_duracao_curta(segundos):
    total = int(round(segundos))
    h, resto = divmod(total, 3600)
    m, s = divmod(resto, 60)
    if h:
        return f"{h}h {m:02d}min"
    if m:
        return f"{m}min {s:02d}s"
    return f"{s}s"


def formatar_tamanho(caminho):
    try:
        b = os.path.getsize(caminho)
    except OSError:
        return ""
    for unidade in ("B", "KB", "MB", "GB"):
        if b < 1024 or unidade == "GB":
            return f"{b:.0f} {unidade}" if unidade in ("B", "KB") else f"{b:.1f} {unidade}"
        b /= 1024


def abrir_no_sistema(caminho):
    try:
        os.startfile(caminho)
    except Exception as e:
        messagebox.showerror("Erro", f"Não foi possível abrir:\n{e}")


def mostrar_na_pasta(caminho):
    try:
        subprocess.Popen(["explorer", "/select,", os.path.normpath(caminho)])
    except Exception:
        abrir_no_sistema(os.path.dirname(caminho))


# ---------------------------------------------------------------------------
# Transcrição (roda em segundo plano)
# ---------------------------------------------------------------------------

_pipeline = None
_trava_pipeline = threading.Lock()


def obter_pipeline():
    """Carrega o modelo uma vez e reaproveita (útil ao transcrever vários
    arquivos em sequência)."""
    global _pipeline
    with _trava_pipeline:
        if _pipeline is None:
            modelo = WhisperModel(
                MODELO,
                device="cpu",
                compute_type="int8",
                cpu_threads=nucleos_fisicos(),
                num_workers=1
            )
            _pipeline = BatchedInferencePipeline(model=modelo)
        return _pipeline


def transcrever(caminho):
    """Transcrição da tela principal."""
    try:
        destino = transcrever_arquivo(caminho, atualizar)
        janela.after(0, lambda: finalizar(destino=destino))
    except Exception as e:
        erro = str(e) or e.__class__.__name__
        janela.after(0, lambda: finalizar(erro=erro))


def transcrever_arquivo(caminho, progresso):
    """Transcreve um áudio/vídeo e devolve o caminho do _transcricao.txt.

    progresso(mensagem, valor=None, comecou_transcricao=False) recebe o
    andamento (valor de 0 a 100)."""
    progresso("Analisando a gravação...", 0)

    duracao_total = obter_duracao(caminho)

    if duracao_total <= 0:
        raise ValueError("A gravação não possui duração válida.")

    progresso("Carregando o modelo de transcrição...")
    pipeline = obter_pipeline()

    destino = os.path.splitext(caminho)[0] + "_transcricao.txt"

    # Arquivo parcial para preservar o trabalho
    parcial = destino + ".parcial"

    with tempfile.TemporaryDirectory() as pasta_temporaria:
        audio = os.path.join(pasta_temporaria, "audio.wav")

        # Extrai o áudio uma única vez (sem cortes no meio das frases)
        progresso("Extraindo o áudio...")
        extrair_audio(caminho, audio)

        progresso("Transcrevendo...", 0, comecou_transcricao=True)

        segmentos, info = pipeline.transcribe(
            audio,
            language="pt",
            beam_size=BEAM_SIZE,
            batch_size=TAMANHO_LOTE,
            vad_filter=True,
            condition_on_previous_text=False,
            word_timestamps=True
        )

        with open(parcial, "w", encoding="utf-8") as saida:
            # Frase em montagem. Pode continuar de um trecho para o seguinte.
            frase_inicio = None
            frase_texto = ""

            def gravar_frase():
                texto = frase_texto.strip()
                if texto:
                    saida.write(
                        f"[{formatar_tempo(frase_inicio)}] {texto}\n"
                    )
                    saida.flush()

            for segmento in segmentos:
                palavras = segmento.words or []

                if not palavras and segmento.text.strip():
                    # Sem tempo por palavra: grava o trecho inteiro
                    gravar_frase()
                    frase_inicio, frase_texto = segmento.start, segmento.text
                    gravar_frase()
                    frase_inicio, frase_texto = None, ""

                for palavra in palavras:
                    if frase_inicio is None:
                        frase_inicio = palavra.start
                    frase_texto += palavra.word

                    if palavra.word.strip().endswith(FIM_DE_FRASE):
                        gravar_frase()
                        frase_inicio, frase_texto = None, ""

                feito = min(segmento.end / duracao_total * 100, 99)
                progresso(
                    f"Transcrevendo  ·  {formatar_tempo(segmento.end)} "
                    f"de {formatar_tempo(duracao_total)}",
                    feito
                )

            # Última frase, se terminou sem pontuação
            gravar_frase()

    os.replace(parcial, destino)
    return destino


# ---------------------------------------------------------------------------
# Ações da interface
# ---------------------------------------------------------------------------

def selecionar(_evento=None):
    global arquivo

    if processando:
        return

    caminho = filedialog.askopenfilename(
        title="Selecionar gravação ou transcrição",
        filetypes=[
            ("Áudio, vídeo ou transcrição", EXTENSOES + " " + EXTENSOES_TRANSCRICAO),
            ("Áudio e vídeo", EXTENSOES),
            ("Transcrição (TXT, VTT, SRT)", EXTENSOES_TRANSCRICAO),
            ("Rascunho de ata TID", "*.tidata"),
            ("Todos os arquivos", "*.*")
        ]
    )

    if not caminho:
        return

    # Rascunho de ata salvo: reabre a revisão
    if caminho.lower().endswith(ata.EXT_RASCUNHO):
        abrir_rascunho(caminho)
        return

    # Arquivo de transcrição: pula a transcrição e vai direto para a ata
    if os.path.splitext(caminho)[1].lower() in ata.EXTENSOES_TRANSCRICAO:
        abrir_dados_ata(caminho, None)
        return

    escolher_arquivo(caminho)


def escolher_arquivo(caminho):
    global arquivo

    arquivo = caminho
    mostrar_arquivo(caminho)
    mostrar_estado("pronto")

    # Duração em segundo plano para não travar a janela
    def buscar_duracao():
        try:
            d = formatar_duracao_curta(obter_duracao(caminho))
        except Exception:
            d = None
        if arquivo == caminho:
            janela.after(0, lambda: atualizar_detalhes(caminho, d))

    threading.Thread(target=buscar_duracao, daemon=True).start()


def mostrar_arquivo(caminho):
    icone_arquivo.configure(text="♪")
    titulo_arquivo.configure(text=os.path.basename(caminho))
    atualizar_detalhes(caminho, None)
    link_trocar.grid()


def atualizar_detalhes(caminho, duracao):
    partes = []
    if duracao:
        partes.append(duracao)
    tamanho = formatar_tamanho(caminho)
    if tamanho:
        partes.append(tamanho)
    if not partes:
        partes.append("Pronto para transcrever")
    detalhe_arquivo.configure(text="  ·  ".join(partes))


def atualizar(mensagem, valor=None, comecou_transcricao=False):
    def aplicar():
        global progresso_atual, inicio_transcricao

        if comecou_transcricao:
            inicio_transcricao = time.time()

        etapa.configure(text=mensagem)

        if valor is not None:
            progresso_atual = valor
            barra.set(valor / 100)
            percentual.configure(text=f"{valor:.0f}%")

    janela.after(0, aplicar)


def atualizar_relogio():
    if not processando:
        return

    agora = time.time()
    texto = f"Tempo decorrido  {formatar_tempo(agora - inicio_processo)}"

    if inicio_transcricao and progresso_atual >= 3:
        gasto = agora - inicio_transcricao
        restante = gasto * (100 - progresso_atual) / progresso_atual
        texto += f"     ·     Restante  ~{formatar_tempo(restante)}"
    elif inicio_transcricao:
        texto += "     ·     Calculando tempo restante..."

    relogio.configure(text=texto)
    janela.after(500, atualizar_relogio)


def iniciar():
    global processando, inicio_processo, inicio_transcricao, progresso_atual

    if not arquivo:
        selecionar()
        return

    if processando:
        return
    if lote_em_andamento:
        messagebox.showinfo("Aguarde", "Uma ata de várias gravações está sendo "
                            "preparada. Aguarde terminar.")
        return

    processando = True
    inicio_processo = time.time()
    inicio_transcricao = None
    progresso_atual = 0

    barra.set(0)
    percentual.configure(text="0%")
    etapa.configure(text="Preparando...")
    mostrar_estado("processando")
    atualizar_relogio()

    threading.Thread(
        target=transcrever,
        args=(arquivo,),
        daemon=True
    ).start()


def finalizar(destino=None, erro=None):
    global processando, ultimo_destino

    processando = False

    if erro:
        mostrar_estado("pronto")
        aviso.configure(text="A transcrição foi interrompida. Tente novamente.")
        aviso.grid()
        messagebox.showerror("Erro na transcrição", erro)
        return

    global ultima_origem
    ultimo_destino = destino
    ultima_origem = arquivo
    total = time.time() - inicio_processo
    titulo_sucesso.configure(text="Transcrição concluída")
    detalhe_sucesso.configure(
        text=f"{os.path.basename(destino)}\nConcluída em {formatar_duracao_curta(total)}"
    )
    mostrar_estado("concluido")


def nova_transcricao():
    global arquivo
    arquivo = None
    icone_arquivo.configure(text="+")
    titulo_arquivo.configure(text="Selecione um áudio ou vídeo")
    detalhe_arquivo.configure(text="MP4, MP3, WAV, M4A, MKV, MOV e outros")
    link_trocar.grid_remove()
    mostrar_estado("inicial")


def mostrar_estado(estado):
    """inicial | pronto | processando | concluido"""
    aviso.grid_remove()

    painel_progresso.grid_remove()
    painel_sucesso.grid_remove()
    botao_iniciar.grid_remove()
    botao_importar.grid_remove()

    clicavel = estado in ("inicial", "pronto", "concluido")
    cursor = "hand2" if clicavel else "arrow"
    for w in (cartao_arquivo, icone_arquivo, titulo_arquivo, detalhe_arquivo):
        w.configure(cursor=cursor)
    link_trocar.configure(state="normal" if clicavel else "disabled")

    if estado == "inicial":
        botao_iniciar.configure(state="normal", text="Selecionar gravação")
        botao_iniciar.grid()
        botao_importar.grid()
    elif estado == "pronto":
        botao_iniciar.configure(state="normal", text="Iniciar transcrição")
        botao_iniciar.grid()
        botao_importar.grid()
    elif estado == "processando":
        painel_progresso.grid()
    elif estado == "concluido":
        painel_sucesso.grid()

    # A janela cresce conforme o estado; garante que continue visível
    janela.after(50, lambda: caber_na_tela(janela))


def ao_passar_mouse(entrou):
    if processando:
        return
    cartao_arquivo.configure(
        border_color=COR_DESTAQUE if entrou else COR_BORDA
    )


# ---------------------------------------------------------------------------
# Ata da reunião
# ---------------------------------------------------------------------------

def nova_janela(titulo, largura):
    jan = ctk.CTkToplevel(janela, fg_color=COR_FUNDO)
    jan.title(titulo)
    jan.resizable(False, False)
    jan.transient(janela)
    jan.grid_columnconfigure(0, weight=1)
    # O CTkToplevel troca o ícone logo após abrir; reaplica o da TID
    jan.after(250, lambda: _icone(jan))
    jan.after(100, jan.grab_set)
    # centraliza depois que o conteúdo foi montado (antes disso a altura é falsa)
    jan.after(60, lambda: caber_na_tela(jan, centralizar=True))
    jan.after(350, lambda: caber_na_tela(jan, centralizar=True))
    corpo = ctk.CTkFrame(jan, fg_color="transparent")
    corpo.grid(row=0, column=0, sticky="nsew", padx=28, pady=24)
    corpo.grid_columnconfigure(0, weight=1, minsize=largura)
    return jan, corpo


def area_util():
    """Área da tela sem a barra de tarefas (x0, y0, x1, y1), em pixels."""
    try:
        import ctypes
        import ctypes.wintypes as wt
        r = wt.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)
        return r.left, r.top, r.right, r.bottom
    except Exception:
        return 0, 0, janela.winfo_screenwidth(), janela.winfo_screenheight() - 48


def caber_na_tela(jan, centralizar=False):
    """Move a janela para que fique inteira acima da barra de tarefas."""
    jan.update_idletasks()
    x0, y0, x1, y1 = area_util()
    w = jan.winfo_width()
    h = jan.winfo_height() + 40  # barra de título
    if centralizar:
        x = x0 + max(0, (x1 - x0 - w) // 2)
        y = y0 + max(0, (y1 - y0 - h) // 2)
    else:
        x, y = jan.winfo_x(), jan.winfo_y()
        if y + h <= y1:
            return
        y = max(y0, y1 - h)
    # wm geometry direto (o CTk reescalaria a posição)
    jan.tk.call("wm", "geometry", jan._w, f"+{x}+{y}")


def _icone(jan):
    try:
        jan.iconbitmap(os.path.join(PASTA_RECURSOS, "icone_tid.ico"))
    except Exception:
        pass
    icone_windows(jan)


def icone_windows(jan):
    """Define os ícones pequeno (barra de título) e grande (barra de tarefas,
    Alt+Tab) direto no Windows; o Tk só define o pequeno."""
    try:
        import ctypes
        u32 = ctypes.windll.user32
        u32.LoadImageW.restype = ctypes.c_void_p
        u32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                     ctypes.c_void_p, ctypes.c_void_p]
        u32.GetParent.restype = ctypes.c_void_p
        u32.GetParent.argtypes = [ctypes.c_void_p]

        ico = os.path.join(PASTA_RECURSOS, "icone_tid.ico")
        hwnd = u32.GetParent(jan.winfo_id()) or jan.winfo_id()
        WM_SETICON, IMAGE_ICON, LR_LOADFROMFILE = 0x0080, 1, 0x0010
        for tipo, metrica in ((1, 11), (0, 49)):  # ICON_BIG/SM_CXICON, ICON_SMALL/SM_CXSMICON
            tam = u32.GetSystemMetrics(metrica)
            h = u32.LoadImageW(None, ico, IMAGE_ICON, tam, tam, LR_LOADFROMFILE)
            if h:
                u32.SendMessageW(hwnd, WM_SETICON, tipo, h)
    except Exception:
        pass


def rotulo(pai, texto, linha, topo=12):
    ctk.CTkLabel(pai, text=texto, text_color=COR_TEXTO, font=(FONTE, 12, "bold"),
                 anchor="w").grid(row=linha, column=0, sticky="w", pady=(topo, 4))


def campo(pai, linha, valor="", dica="", oculto=False):
    e = ctk.CTkEntry(pai, height=36, corner_radius=8, border_color=COR_BORDA,
                     fg_color=COR_CARTAO, text_color=COR_TEXTO,
                     placeholder_text=dica, font=(FONTE, 12),
                     show="•" if oculto else "")
    e.grid(row=linha, column=0, sticky="ew")
    if valor:
        e.insert(0, valor)
    return e


def caixa_texto(pai, linha, valor="", altura=90):
    t = ctk.CTkTextbox(pai, height=altura, corner_radius=8, border_width=1,
                       border_color=COR_BORDA, fg_color=COR_CARTAO,
                       text_color=COR_TEXTO, font=(FONTE, 12), wrap="word")
    t.grid(row=linha, column=0, sticky="ew")
    if valor:
        t.insert("1.0", valor)
    return t


def botoes_rodape(pai, linha, texto_ok, ao_ok, ao_cancelar):
    f = ctk.CTkFrame(pai, fg_color="transparent")
    f.grid(row=linha, column=0, sticky="ew", pady=(22, 0))
    f.grid_columnconfigure(0, weight=1)
    ctk.CTkButton(f, text="Cancelar", width=110, height=40, corner_radius=10,
                  fg_color="transparent", border_width=1, border_color=COR_BORDA,
                  hover_color=COR_CARTAO, text_color=COR_TEXTO, font=(FONTE, 13),
                  command=ao_cancelar).grid(row=0, column=1, padx=(0, 8))
    ok = ctk.CTkButton(f, text=texto_ok, height=40, corner_radius=10,
                       fg_color=COR_DESTAQUE, hover_color=COR_DESTAQUE_HOVER,
                       text_color="#FFFFFF", font=(FONTE, 13, "bold"),
                       command=ao_ok)
    ok.grid(row=0, column=2)
    return ok


def abrir_config_ia(depois=None):
    jan, corpo = nova_janela("Configurar IA", 440)

    ctk.CTkLabel(corpo, text="Como redigir a ata", text_color=COR_TEXTO,
                 font=(FONTE, 18, "bold"), anchor="w").grid(row=0, column=0, sticky="w")
    ctk.CTkLabel(
        corpo,
        text=("A ata é redigida pela IA Claude, da Anthropic. Só o texto da "
              "transcrição é enviado; o áudio e o vídeo nunca saem do computador."),
        text_color=COR_SUAVE, font=(FONTE, 12), anchor="w", justify="left",
        wraplength=440
    ).grid(row=1, column=0, sticky="w", pady=(6, 4))

    caminho_cc = ata.localizar_claude_code()
    tem_claude_code = caminho_cc is not None
    motor = ctk.StringVar(value=ata.ler_motor())
    if not tem_claude_code and motor.get() == "claude_code":
        motor.set("api")

    def opcao(texto, valor, linha, explicacao, habilitada=True):
        ctk.CTkRadioButton(
            corpo, text=texto, variable=motor, value=valor,
            text_color=COR_TEXTO, font=(FONTE, 13, "bold"),
            fg_color=COR_DESTAQUE, hover_color=COR_DESTAQUE_HOVER,
            border_color=COR_BORDA, command=lambda: atualizar_campos(),
            state="normal" if habilitada else "disabled"
        ).grid(row=linha, column=0, sticky="w", pady=(12, 0))
        ctk.CTkLabel(corpo, text=explicacao, text_color=COR_SUAVE,
                     font=(FONTE, 11), anchor="w", justify="left",
                     wraplength=410).grid(row=linha + 1, column=0, sticky="w",
                                          padx=(30, 0))

    if tem_claude_code:
        explicacao_cc = ("Usa o Claude deste computador com o login da sua "
                         f"assinatura.\nEncontrado em: {caminho_cc}")
    else:
        explicacao_cc = ("Claude não encontrado neste computador. Instale o app "
                         "Claude para desktop (claude.ai/download) e abra-o uma vez, "
                         "ou use \"Localizar claude.exe\".")
    opcao("Minha conta Claude (sem custo por ata)", "claude_code", 2,
          explicacao_cc, habilitada=tem_claude_code)

    def localizar_manual():
        caminho = filedialog.askopenfilename(
            parent=jan, title="Localizar claude.exe",
            initialdir=os.environ.get("LOCALAPPDATA", ""),
            filetypes=[("Claude Code", "claude.exe claude.cmd"),
                       ("Programas", "*.exe *.cmd")])
        if not caminho:
            return
        ata.definir_caminho_claude(caminho)
        ata.salvar_motor("claude_code")
        jan.destroy()
        abrir_config_ia(depois)   # reabre já com o Claude habilitado

    botoes_cc = ctk.CTkFrame(corpo, fg_color="transparent")
    botoes_cc.grid(row=4, column=0, sticky="w", padx=(30, 0), pady=(6, 0))
    botao_login = ctk.CTkButton(
        botoes_cc, text="Entrar / reconectar minha conta Claude", height=32,
        corner_radius=8, fg_color="transparent", border_width=1,
        border_color=COR_BORDA, hover_color=COR_CARTAO, text_color=COR_DESTAQUE,
        font=(FONTE, 12, "bold"),
        command=lambda: _login_claude(jan)
    )
    if tem_claude_code:
        botao_login.grid(row=0, column=0, padx=(0, 8))
    ctk.CTkButton(
        botoes_cc, text="Localizar claude.exe", height=32, width=10,
        corner_radius=8, fg_color="transparent", hover_color=COR_ICONE_FUNDO,
        text_color=COR_DESTAQUE, font=(FONTE, 12, "underline"),
        command=localizar_manual
    ).grid(row=0, column=1)

    opcao("Chave de API da Anthropic (cobrança por uso)", "api", 5,
          "Para computadores sem o Claude Code. Crie a chave em "
          "console.anthropic.com; ela fica salva criptografada.\n"
          "Econômico: cerca de US$ 0,003 por ata  ·  Máxima qualidade: cerca de US$ 0,20.")

    atual = ata.ler_chave()
    entrada = ctk.CTkEntry(corpo, height=34, corner_radius=8, border_color=COR_BORDA,
                           fg_color=COR_CARTAO, text_color=COR_TEXTO,
                           font=(FONTE, 12), show="•",
                           placeholder_text="Chave já configurada (deixe em branco para manter)"
                           if atual else "sk-ant-...")
    entrada.grid(row=7, column=0, sticky="ew", padx=(30, 0), pady=(6, 0))

    # Modelo usado com a chave de API
    nomes_modelos = list(ata.MODELOS_API.values())
    modelo_var = ctk.StringVar(value=ata.MODELOS_API[ata.ler_modelo_api()])
    seletor_modelo = ctk.CTkSegmentedButton(
        corpo, values=nomes_modelos, variable=modelo_var, height=32,
        font=(FONTE, 12), selected_color=COR_DESTAQUE,
        selected_hover_color=COR_DESTAQUE_HOVER, unselected_color=("#9A9A9A", "#4A4A4A"),
        unselected_hover_color=("#858585", "#5A5A5A"), text_color="#FFFFFF",
        text_color_disabled=("#F2F2F2", "#9A9A9A"), fg_color=("#9A9A9A", "#4A4A4A")
    )
    seletor_modelo.grid(row=8, column=0, sticky="w", padx=(30, 0), pady=(8, 0))

    # Azure: Claude contratado pelo Microsoft Foundry (faturado na conta Azure)
    opcao("Azure · Claude no Microsoft Foundry (conta da empresa)", "azure", 9,
          "Usa os modelos Claude implantados no Microsoft Foundry, com a cobrança "
          "na assinatura Azure da empresa. Os dados estão no portal do Foundry, "
          "na implantação do modelo (Endpoint, Key e nome da implantação).")
    az = ata.ler_config_azure()
    campos_az = ctk.CTkFrame(corpo, fg_color="transparent")
    campos_az.grid(row=11, column=0, sticky="ew", padx=(30, 0), pady=(6, 0))
    campos_az.grid_columnconfigure(0, weight=1)

    def _campo_az(linha, rotulo_txt, valor="", dica="", oculto=False):
        ctk.CTkLabel(campos_az, text=rotulo_txt, text_color=COR_SUAVE,
                     font=(FONTE, 11, "bold"), anchor="w"
                     ).grid(row=linha, column=0, sticky="w", pady=(4, 0))
        e = ctk.CTkEntry(campos_az, height=32, corner_radius=8, border_color=COR_BORDA,
                         fg_color=COR_CARTAO, text_color=COR_TEXTO, font=(FONTE, 12),
                         placeholder_text=dica, show="•" if oculto else "")
        if valor:
            e.insert(0, valor)
        e.grid(row=linha + 1, column=0, sticky="ew")
        return e

    e_az_end = _campo_az(0, "Endereço (Endpoint) ou nome do recurso", az["endereco"],
                         "https://minha-empresa.services.ai.azure.com/anthropic/")
    e_az_chave = _campo_az(2, "Chave (Key)", "",
                           "Chave já configurada (deixe em branco para manter)"
                           if az["chave"] else "Cole a chave da implantação", oculto=True)
    e_az_impl = _campo_az(4, "Nome da implantação (deployment)", az["implantacao"],
                          ata.IMPLANTACAO_AZURE_PADRAO)

    def atualizar_campos():
        api = motor.get() == "api"
        entrada.configure(state="normal" if api else "disabled")
        seletor_modelo.configure(state="normal" if api else "disabled")
        estado_az = "normal" if motor.get() == "azure" else "disabled"
        for e in (e_az_end, e_az_chave, e_az_impl):
            e.configure(state=estado_az)
        if motor.get() != "claude_code" and tem_claude_code:
            botoes_cc.grid_remove()
        else:
            botoes_cc.grid()   # sem Claude encontrado, "Localizar" fica sempre visível

    def salvar():
        if motor.get() == "api":
            chave = entrada.get().strip()
            if chave:
                if not chave.startswith("sk-ant-"):
                    messagebox.showwarning("Chave inválida",
                                           "A chave da API começa com \"sk-ant-\".",
                                           parent=jan)
                    return
                try:
                    ata.salvar_chave(chave)
                except Exception as e:
                    messagebox.showerror("Erro", f"Não foi possível salvar a chave:\n{e}",
                                         parent=jan)
                    return
            elif not atual:
                messagebox.showwarning("Chave necessária",
                                       "Informe a chave da API.", parent=jan)
                return
        if motor.get() == "azure":
            endereco = e_az_end.get().strip()
            chave_az = e_az_chave.get().strip()
            if not ata.endereco_azure(endereco):
                messagebox.showwarning("Endereço necessário",
                                       "Informe o endereço (Endpoint) do recurso "
                                       "no Microsoft Foundry.", parent=jan)
                return
            if not chave_az and not az["chave"]:
                messagebox.showwarning("Chave necessária",
                                       "Informe a chave (Key) da Azure.", parent=jan)
                return
            try:
                ata.salvar_config_azure(endereco, e_az_impl.get(), chave_az or None)
            except Exception as e:
                messagebox.showerror("Erro", f"Não foi possível salvar:\n{e}",
                                     parent=jan)
                return
        ata.salvar_motor(motor.get())
        for id_modelo, nome in ata.MODELOS_API.items():
            if nome == modelo_var.get():
                ata.salvar_modelo_api(id_modelo)
        jan.destroy()
        if depois:
            depois()

    atualizar_campos()
    botoes_rodape(corpo, 12, "Salvar", salvar, jan.destroy)
    jan.bind("<Return>", lambda e: salvar())


def _login_claude(pai):
    try:
        ata.abrir_login_claude_code()
    except ata.ErroAta as e:
        messagebox.showerror("Claude Code", str(e), parent=pai)
        return
    messagebox.showinfo(
        "Entrar na conta Claude",
        "Uma janela de terminal foi aberta e o navegador vai pedir para você "
        "entrar na sua conta Claude.\n\nDepois de concluir, feche o terminal e "
        "tente gerar a ata novamente.", parent=pai)


def ata_de_transcricao_existente():
    if processando:
        return
    caminho = filedialog.askopenfilename(
        title="Importar transcrição",
        filetypes=[("Transcrição (TXT, VTT do Teams/Zoom/Meet, SRT)",
                    EXTENSOES_TRANSCRICAO),
                   ("Todos os arquivos", "*.*")]
    )
    if caminho:
        abrir_dados_ata(caminho, None)



def abrir_dados_ata(caminho_txt, origem):
    if not ata.ia_configurada():
        abrir_config_ia(depois=lambda: abrir_dados_ata(caminho_txt, origem))
        return

    try:
        transcricao = ata.ler_transcricao(caminho_txt)
    except Exception as e:
        messagebox.showerror("Erro", f"Não foi possível ler a transcrição:\n{e}")
        return
    if not transcricao.strip():
        messagebox.showwarning("Transcrição vazia", "Esta transcrição não tem texto.")
        return

    referencia = origem if origem and os.path.isfile(origem) else caminho_txt
    data_padrao = datetime.fromtimestamp(os.path.getmtime(referencia)).strftime("%d/%m/%Y")

    jan, corpo = nova_janela("Gerar ata da reunião", 460)
    ctk.CTkLabel(corpo, text="Dados da ata", text_color=COR_TEXTO,
                 font=(FONTE, 18, "bold"), anchor="w").grid(row=0, column=0, sticky="w")
    ctk.CTkLabel(corpo, text=f"Transcrição: {os.path.basename(caminho_txt)}\n"
                             "Todos os campos são opcionais; a IA completa o que faltar.",
                 text_color=COR_SUAVE, font=(FONTE, 12), anchor="w",
                 justify="left").grid(row=1, column=0, sticky="w", pady=(4, 0))

    rotulo(corpo, "Título da reunião", 2)
    e_titulo = campo(corpo, 3, dica="Ex.: Reunião mensal de resultados")
    rotulo(corpo, "Data", 4)
    e_data = campo(corpo, 5, valor=data_padrao)
    rotulo(corpo, "Participantes", 6)
    e_part = campo(corpo, 7, dica="Ex.: Ana (Financeiro), Bruno, Carla")
    rotulo(corpo, "Observações para a IA", 8)
    t_obs = caixa_texto(corpo, 9, altura=64)

    anexo = ctk.BooleanVar(value=False)  # anexo só se o usuário pedir
    ctk.CTkCheckBox(corpo, text="Incluir a transcrição completa como anexo",
                    variable=anexo, text_color=COR_TEXTO, font=(FONTE, 12),
                    fg_color=COR_DESTAQUE, hover_color=COR_DESTAQUE_HOVER,
                    border_color=COR_BORDA, corner_radius=4
                    ).grid(row=10, column=0, sticky="w", pady=(14, 0))

    estado = ctk.CTkLabel(corpo, text="", text_color=COR_SUAVE, font=(FONTE, 12),
                          anchor="w")
    estado.grid(row=11, column=0, sticky="w", pady=(12, 0))
    barra_ata = ctk.CTkProgressBar(corpo, height=6, mode="indeterminate",
                                   progress_color=COR_DESTAQUE, fg_color=COR_TRILHO)

    def gerar():
        dados = dict(titulo=e_titulo.get(), data=e_data.get(),
                     participantes=e_part.get(),
                     observacoes=t_obs.get("1.0", "end").strip())
        botao_ok.configure(state="disabled", text="Gerando...")
        estado.configure(text="A IA está redigindo a ata. Isso leva cerca de 1 minuto...")
        barra_ata.grid(row=12, column=0, sticky="ew", pady=(8, 0))
        barra_ata.start()

        def trabalho():
            try:
                resultado = ata.gerar_ata_auto(transcricao, **dados)
                erro = None
            except ata.ErroLoginClaude as e:
                resultado, erro = None, ("LOGIN", str(e))
            except ata.ErroAta as e:
                resultado, erro = None, str(e)
            except Exception as e:
                resultado, erro = None, f"Erro inesperado: {e}"
            janela.after(0, lambda: concluir(resultado, erro))

        threading.Thread(target=trabalho, daemon=True).start()

    def concluir(resultado, erro):
        if not jan.winfo_exists():
            return
        barra_ata.stop()
        barra_ata.grid_remove()
        if erro:
            estado.configure(text="")
            botao_ok.configure(state="normal", text="Gerar ata")
            if isinstance(erro, tuple) and erro[0] == "LOGIN":
                if messagebox.askyesno(
                        "Conta Claude desconectada",
                        f"{erro[1]}\n\nDeseja entrar na sua conta agora?",
                        parent=jan):
                    _login_claude(jan)
                return
            messagebox.showerror("Não foi possível gerar a ata", erro, parent=jan)
            return
        com_anexo, data_digitada = anexo.get(), e_data.get()  # ler antes de fechar
        jan.destroy()
        abrir_revisao(resultado, caminho_txt, origem, transcricao,
                      com_anexo, dados_usuario_data=data_digitada)

    botao_ok = botoes_rodape(corpo, 13, "Gerar ata", gerar, jan.destroy)


def _altura_texto(texto, largura_chars=100, minimo=2, maximo=10):
    linhas = sum(max(1, -(-len(l) // largura_chars)) for l in (texto or "").split("\n"))
    return 22 * max(minimo, min(maximo, linhas)) + 12


class RolagemSuave(ctk.CTkScrollableFrame):
    """Área rolável com rolagem animada, que também rola sobre as caixas de texto."""

    PASSO = 110          # pixels por "clique" da roda do mouse

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._alvo = None
        self._animando = False

    def _check_if_valid_scroll(self, widget):
        w = widget
        while w is not None:
            if w is self:
                return True
            if isinstance(w, ctk.CTkScrollableFrame):
                return False      # outra área rolável
            w = getattr(w, "master", None)
        return False

    def _mouse_wheel_all(self, event):
        if self._check_if_valid_scroll(event.widget):
            self.rolar(-event.delta / 120 * self.PASSO)

    def _medidas(self):
        cv = self._parent_canvas
        total = max(1, self.winfo_height())
        visivel = max(1, cv.winfo_height())
        topo = cv.yview()[0] * total
        return cv, total, visivel, topo

    def rolar(self, delta_px):
        cv, total, visivel, topo = self._medidas()
        base = self._alvo if self._animando and self._alvo is not None else topo
        self._ir_para(base + delta_px)

    def _ir_para(self, px):
        cv, total, visivel, topo = self._medidas()
        self._alvo = max(0, min(px, total - visivel))
        if not self._animando:
            self._animando = True
            self._quadro()

    def _quadro(self):
        try:
            cv, total, visivel, topo = self._medidas()
        except Exception:
            self._animando = False
            return
        falta = self._alvo - topo
        if abs(falta) < 1.5:
            cv.yview_moveto(self._alvo / total)
            self._animando = False
            return
        cv.yview_moveto((topo + falta * 0.35) / total)
        self.after(12, self._quadro)

    def mostrar(self, widget, margem=40):
        """Rola o mínimo necessário para o widget ficar visível."""
        self.update_idletasks()
        cv, total, visivel, topo = self._medidas()
        y = widget.winfo_rooty() - self.winfo_rooty()
        h = widget.winfo_height()
        if y - margem < topo:
            self._ir_para(y - margem)
        elif y + h + margem > topo + visivel:
            self._ir_para(min(y - margem, y + h + margem - visivel))


def _area_rolavel(w):
    while w is not None and not isinstance(w, RolagemSuave):
        w = getattr(w, "master", None)
    return w


def _botao_pequeno(pai, texto, comando, perigo=False, dica=None):
    return ctk.CTkButton(
        pai, text=texto, width=30 if len(texto) <= 2 else 10, height=30,
        corner_radius=8, fg_color="transparent",
        hover_color=COR_ICONE_FUNDO, text_color=COR_ERRO if perigo else COR_DESTAQUE,
        font=(FONTE, 12, "bold"), command=comando)


def _cartao_secao(pai, linha, titulo, dica=""):
    cartao = ctk.CTkFrame(pai, fg_color=COR_CARTAO, corner_radius=14,
                          border_width=1, border_color=COR_BORDA)
    cartao.grid(row=linha, column=0, sticky="ew", pady=(0, 14))
    cartao.grid_columnconfigure(0, weight=1)
    ctk.CTkLabel(cartao, text=titulo, text_color=COR_DESTAQUE,
                 font=(FONTE, 14, "bold"), anchor="w"
                 ).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 0))
    if dica:
        ctk.CTkLabel(cartao, text=dica, text_color=COR_SUAVE, font=(FONTE, 11),
                     anchor="w").grid(row=1, column=0, sticky="w", padx=18)
    corpo = ctk.CTkFrame(cartao, fg_color="transparent")
    corpo.grid(row=2, column=0, sticky="ew", padx=18, pady=(8, 14))
    corpo.grid_columnconfigure(0, weight=1)
    return corpo


def _entrada(pai, valor="", dica=""):
    e = ctk.CTkEntry(pai, height=34, corner_radius=8, border_color=COR_BORDA,
                     fg_color=COR_FUNDO, text_color=COR_TEXTO, font=(FONTE, 12),
                     placeholder_text=dica)
    if valor:
        e.insert(0, valor)
    return e


def _caixa(pai, valor="", minimo=2):
    """Caixa de texto que cresce com o conteúdo (sem barra própria):
    a roda do mouse rola sempre a tela inteira."""
    t = ctk.CTkTextbox(pai, height=_altura_texto(valor), corner_radius=8,
                       border_width=1, border_color=COR_BORDA, fg_color=COR_FUNDO,
                       text_color=COR_TEXTO, font=(FONTE, 12), wrap="word",
                       activate_scrollbars=False)
    if valor:
        t.insert("1.0", valor)
    interno = t._textbox
    pendente = {"id": None}

    def ajustar():
        pendente["id"] = None
        try:
            interno.tk.call(interno._w, "sync")      # garante a medida das linhas
            px = interno.count("1.0", "end", "ypixels")
            px = (px[0] if isinstance(px, tuple) else px) or 0
            linha = interno.tk.call("font", "metrics", interno.cget("font"), "-linespace")
            altura_px = max(minimo * linha, px + linha // 2)
            escala = t._get_widget_scaling()
            nova = int(altura_px / escala) + 16
            if abs(nova - t.cget("height")) > 2:
                t.configure(height=nova)
            interno.yview_moveto(0)
        except Exception:
            pass

    def agendar(_=None):
        if pendente["id"] is None:
            pendente["id"] = t.after(30, ajustar)

    def roda(evento):
        area = _area_rolavel(t)
        if area is not None:
            area.rolar(-evento.delta / 120 * area.PASSO)
        return "break"

    interno.bind("<KeyRelease>", agendar, add=True)
    interno.bind("<<Paste>>", agendar, add=True)
    interno.bind("<Configure>", agendar, add=True)
    interno.bind("<MouseWheel>", roda)
    t.ajustar = agendar
    return t


class ListaSimples:
    """Lista de frases (decisões, pendências) com adicionar/remover."""

    def __init__(self, pai, itens, dica_novo):
        self.pai, self.dica, self.linhas = pai, dica_novo, []
        self.area = ctk.CTkFrame(pai, fg_color="transparent")
        self.area.grid(row=0, column=0, sticky="ew")
        self.area.grid_columnconfigure(0, weight=1)
        for i in itens:
            self.adicionar(i)
        _botao_pequeno(pai, "+ Adicionar", lambda: self.adicionar("", foco=True)
                       ).grid(row=1, column=0, sticky="w", pady=(6, 0))

    def _organizar(self):
        for n, (f, _) in enumerate(self.linhas):
            f.grid(row=n, column=0, sticky="ew", pady=3)

    def adicionar(self, texto, foco=False):
        f = ctk.CTkFrame(self.area, fg_color="transparent")
        f.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(f, text="•", text_color=COR_DESTAQUE, font=(FONTE, 16, "bold"),
                     width=14).grid(row=0, column=0, padx=(0, 6))
        e = _entrada(f, texto, self.dica)
        e.grid(row=0, column=1, sticky="ew")
        item = (f, e)
        _botao_pequeno(f, "✕", lambda: self.remover(item), perigo=True
                       ).grid(row=0, column=2, padx=(6, 0))
        self.linhas.append(item)
        self._organizar()
        if foco:
            e.focus_set()
            area = _area_rolavel(f)
            if area:
                area.after(50, lambda: area.mostrar(f))

    def remover(self, item):
        item[0].destroy()
        self.linhas.remove(item)
        self._organizar()

    def valores(self):
        return [e.get().strip() for _, e in self.linhas if e.get().strip()]


class ListaAssuntos:
    """Assuntos: título + texto, com adicionar, inserir abaixo, mover e remover.
    Atalhos com o cursor num assunto: Alt+↑ / Alt+↓ movem o assunto."""

    def __init__(self, pai, assuntos):
        self.linhas = []
        self.area = ctk.CTkFrame(pai, fg_color="transparent")
        self.area.grid(row=0, column=0, sticky="ew")
        self.area.grid_columnconfigure(0, weight=1)
        for a in assuntos:
            self.adicionar(a.get("titulo", ""), a.get("discussao", ""))
        _botao_pequeno(pai, "+ Adicionar assunto no final",
                       lambda: self.adicionar("", "", foco=True)
                       ).grid(row=1, column=0, sticky="w", pady=(6, 0))

    def _organizar(self):
        total = len(self.linhas)
        for n, item in enumerate(self.linhas):
            item["frame"].grid(row=n, column=0, sticky="ew", pady=(4, 8))
            item["numero"].configure(text=f"{n + 1}.")
            item["subir"].configure(state="normal" if n > 0 else "disabled")
            item["descer"].configure(state="normal" if n < total - 1 else "disabled")

    def adicionar(self, titulo, texto, foco=False, posicao=None):
        f = ctk.CTkFrame(self.area, fg_color="transparent")
        f.grid_columnconfigure(0, weight=1)
        topo = ctk.CTkFrame(f, fg_color="transparent")
        topo.grid(row=0, column=0, sticky="ew")
        topo.grid_columnconfigure(1, weight=1)
        numero = ctk.CTkLabel(topo, text="", width=26, anchor="w",
                              text_color=COR_DESTAQUE, font=(FONTE, 13, "bold"))
        numero.grid(row=0, column=0, padx=(0, 4))
        e = _entrada(topo, titulo, "Título do assunto")
        e.configure(font=(FONTE, 12, "bold"))
        e.grid(row=0, column=1, sticky="ew")
        t = _caixa(f, texto)
        t.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        item = {"frame": f, "titulo": e, "texto": t, "numero": numero}
        item["subir"] = _botao_pequeno(topo, "↑", lambda: self.mover(item, -1))
        item["descer"] = _botao_pequeno(topo, "↓", lambda: self.mover(item, +1))
        inserir = _botao_pequeno(topo, "+", lambda: self.inserir_abaixo(item))
        excluir = _botao_pequeno(topo, "✕", lambda: self.remover(item), perigo=True)
        for col, b in enumerate((item["subir"], item["descer"], inserir, excluir), 2):
            b.grid(row=0, column=col, padx=(4 if col == 2 else 0, 0))
        _Dica(item["subir"], "Mover para cima (Alt+↑)")
        _Dica(item["descer"], "Mover para baixo (Alt+↓)")
        _Dica(inserir, "Inserir um novo assunto logo abaixo")
        _Dica(excluir, "Excluir este assunto")
        for w in (e, t._textbox):
            w.bind("<Alt-Up>", lambda ev: (self.mover(item, -1), "break")[1])
            w.bind("<Alt-Down>", lambda ev: (self.mover(item, +1), "break")[1])
        if posicao is None:
            self.linhas.append(item)
        else:
            self.linhas.insert(posicao, item)
        self._organizar()
        if foco:
            e.focus_set()
            self._mostrar(f)

    def _mostrar(self, f):
        area = _area_rolavel(f)
        if area:
            area.after(50, lambda: area.mostrar(f))

    def inserir_abaixo(self, item):
        self.adicionar("", "", foco=True, posicao=self.linhas.index(item) + 1)

    def mover(self, item, direcao):
        i = self.linhas.index(item)
        j = i + direcao
        if not 0 <= j < len(self.linhas):
            return
        self.linhas[i], self.linhas[j] = self.linhas[j], self.linhas[i]
        self._organizar()
        foco = item["frame"].focus_get()
        if foco is None or not str(foco).startswith(str(item["frame"])):
            item["titulo"].focus_set()
        # destaque rápido para o olho acompanhar o assunto movido
        item["frame"].configure(fg_color=COR_ICONE_FUNDO)
        item["frame"].after(450, lambda: item["frame"].winfo_exists()
                            and item["frame"].configure(fg_color="transparent"))
        self._mostrar(item["frame"])

    def remover(self, item):
        item["frame"].destroy()
        self.linhas.remove(item)
        self._organizar()

    def valores(self):
        r = []
        for item in self.linhas:
            titulo = item["titulo"].get().strip()
            texto = item["texto"].get("1.0", "end").strip()
            if titulo or texto:
                r.append({"titulo": titulo or "Assunto", "discussao": texto})
        return r


class _Dica:
    """Balão de dica ao parar o mouse sobre um botão."""

    def __init__(self, widget, texto):
        self.w, self.texto, self.jan, self.id = widget, texto, None, None
        widget.bind("<Enter>", self._agendar, add=True)
        widget.bind("<Leave>", self._esconder, add=True)
        widget.bind("<ButtonPress>", self._esconder, add=True)

    def _agendar(self, _=None):
        self.id = self.w.after(600, self._mostrar)

    def _mostrar(self):
        import tkinter as tk
        if self.jan or not self.w.winfo_exists():
            return
        self.jan = tk.Toplevel(self.w)
        self.jan.wm_overrideredirect(True)
        self.jan.attributes("-topmost", True)
        tk.Label(self.jan, text=self.texto, bg="#333333", fg="white",
                 font=(FONTE, 9), padx=8, pady=3).pack()
        x = self.w.winfo_rootx()
        y = self.w.winfo_rooty() + self.w.winfo_height() + 4
        self.jan.wm_geometry(f"+{x}+{y}")

    def _esconder(self, _=None):
        if self.id:
            self.w.after_cancel(self.id)
            self.id = None
        if self.jan:
            self.jan.destroy()
            self.jan = None


class TabelaAcoes:
    """Ações: ação | responsável | prazo, com adicionar/remover."""

    def __init__(self, pai, acoes):
        self.linhas = []
        self.area = ctk.CTkFrame(pai, fg_color="transparent")
        self.area.grid(row=0, column=0, sticky="ew")
        self._colunas(self.area)
        for i, txt in enumerate(("Ação", "Responsável", "Prazo")):
            ctk.CTkLabel(self.area, text=txt, text_color=COR_SUAVE,
                         font=(FONTE, 11, "bold"), anchor="w"
                         ).grid(row=0, column=i, sticky="w", padx=(0, 6))
        for a in acoes:
            self.adicionar(a.get("acao", ""), a.get("responsavel", ""), a.get("prazo", ""))
        _botao_pequeno(pai, "+ Adicionar ação",
                       lambda: self.adicionar("", "", "", foco=True)
                       ).grid(row=1, column=0, sticky="w", pady=(6, 0))

    @staticmethod
    def _colunas(f):
        # a ação ocupa todo o espaço livre; responsável e prazo têm largura fixa
        f.grid_columnconfigure(0, weight=1)
        f.grid_columnconfigure(1, weight=0)
        f.grid_columnconfigure(2, weight=0)

    def _organizar(self):
        for n, (ea, er, ep, b) in enumerate(self.linhas, 1):
            ea.grid(row=n, column=0, sticky="ew", padx=(0, 6), pady=3)
            er.grid(row=n, column=1, sticky="ew", padx=(0, 6), pady=3)
            ep.grid(row=n, column=2, sticky="ew", pady=3)
            b.grid(row=n, column=3, padx=(6, 0))

    def adicionar(self, acao, resp, prazo, foco=False):
        ea = _entrada(self.area, acao, "O que será feito")
        er = _entrada(self.area, resp, "Quem")
        ep = _entrada(self.area, prazo, "Quando")
        er.configure(width=140)
        ep.configure(width=155)
        item = [ea, er, ep]
        b = _botao_pequeno(self.area, "✕", lambda: self.remover(item), perigo=True)
        item.append(b)
        self.linhas.append(item)
        self._organizar()
        if foco:
            ea.focus_set()
            area = _area_rolavel(ea)
            if area:
                area.after(50, lambda: area.mostrar(ea))

    def remover(self, item):
        for w in item:
            w.destroy()
        self.linhas.remove(item)
        self._organizar()

    def valores(self):
        r = []
        for ea, er, ep, _ in self.linhas:
            if ea.get().strip():
                r.append({"acao": ea.get().strip(),
                          "responsavel": er.get().strip() or "A definir",
                          "prazo": ep.get().strip() or "A definir"})
        return r


def abrir_revisao(resultado, caminho_txt, origem, transcricao, com_anexo,
                  dados_usuario_data="", arquivo_rascunho=None):
    jan = ctk.CTkToplevel(janela, fg_color=COR_FUNDO)
    jan.title("Revisar ata")
    rascunho = {"arquivo": arquivo_rascunho}   # onde o rascunho é salvo
    jan.transient(janela)
    jan.after(250, lambda: _icone(jan))
    jan.after(100, jan.grab_set)
    jan.grid_columnconfigure(0, weight=1)
    jan.grid_rowconfigure(1, weight=1)

    x0, y0, x1, y1 = area_util()
    escala = janela._get_window_scaling() if hasattr(janela, "_get_window_scaling") else 1
    alt_tela = int((y1 - y0) / escala)
    largura = 800
    altura = max(460, min(900, alt_tela - 70))
    jan.geometry(f"{largura}x{altura}")
    jan.minsize(640, 420)

    # Cabeçalho
    cab = ctk.CTkFrame(jan, fg_color="transparent")
    cab.grid(row=0, column=0, sticky="ew", padx=28, pady=(20, 8))
    cab.grid_columnconfigure(0, weight=1)
    ctk.CTkLabel(cab, text="Confira e edite a ata", text_color=COR_TEXTO,
                 font=(FONTE, 20, "bold"), anchor="w").grid(row=0, column=0, sticky="w")
    ctk.CTkLabel(cab, text="Tudo pode ser alterado. Use \"Pré-visualizar\" para ver o "
                           "PDF antes de salvar.",
                 text_color=COR_SUAVE, font=(FONTE, 12), anchor="w"
                 ).grid(row=1, column=0, sticky="w")

    # Conteúdo rolável
    rol = RolagemSuave(jan, fg_color="transparent")
    rol.grid(row=1, column=0, sticky="nsew", padx=(20, 12))
    rol.grid_columnconfigure(0, weight=1)

    por_sessoes = "sessoes" in resultado   # ata de várias gravações

    c = _cartao_secao(rol, 0, "Informações")
    c.grid_columnconfigure(0, weight=1)
    rotulo(c, "Título", 0, topo=0)
    e_titulo = _entrada(c, resultado.get("titulo", ""))
    e_titulo.grid(row=1, column=0, sticky="ew")
    if por_sessoes:
        rotulo(c, "Período", 2, topo=8)
        e_data = _entrada(c, resultado.get("periodo", ""))
        e_data.grid(row=3, column=0, sticky="ew")
        rotulo(c, "Local", 6, topo=8)
        e_local = _entrada(c, resultado.get("local", ""))
        e_local.grid(row=7, column=0, sticky="ew")
    else:
        rotulo(c, "Data", 2, topo=8)
        e_data = _entrada(c, resultado.get("data") or dados_usuario_data)
        e_data.grid(row=3, column=0, sticky="ew")
    rotulo(c, "Participantes (separados por vírgula)", 4, topo=8)
    e_part = _entrada(c, ", ".join(resultado.get("participantes", [])),
                      "Ex.: Ana (Financeiro), Bruno, Carla")
    e_part.grid(row=5, column=0, sticky="ew")

    c = _cartao_secao(rol, 1, "Resumo geral" if por_sessoes else "Resumo")
    t_resumo = _caixa(c, resultado.get("resumo", ""))
    t_resumo.grid(row=0, column=0, sticky="ew")

    sessoes_ui = []
    if por_sessoes:
        area_s = ctk.CTkFrame(rol, fg_color="transparent")
        area_s.grid(row=2, column=0, sticky="ew")
        area_s.grid_columnconfigure(0, weight=1)
        for i, s in enumerate(resultado.get("sessoes", []), 1):
            cs = _cartao_secao(area_s, i, f"Sessão {i}")
            linha_s = ctk.CTkFrame(cs, fg_color="transparent")
            linha_s.grid(row=0, column=0, sticky="ew")
            linha_s.grid_columnconfigure(0, weight=1)
            e_nome_s = _entrada(linha_s, s.get("titulo", ""), "Nome da sessão")
            e_nome_s.configure(font=(FONTE, 12, "bold"))
            e_nome_s.grid(row=0, column=0, sticky="ew", padx=(0, 6))
            e_data_s = _entrada(linha_s, s.get("data", ""), "Data")
            e_data_s.configure(width=120)
            e_data_s.grid(row=0, column=1)
            rotulo(cs, "Resumo da sessão", 1, topo=8)
            t_res_s = _caixa(cs, s.get("resumo", ""))
            t_res_s.grid(row=2, column=0, sticky="ew")
            rotulo(cs, "Assuntos", 3, topo=8)
            sub = ctk.CTkFrame(cs, fg_color="transparent")
            sub.grid(row=4, column=0, sticky="ew")
            sub.grid_columnconfigure(0, weight=1)
            sessoes_ui.append((e_nome_s, e_data_s, t_res_s,
                               ListaAssuntos(sub, s.get("assuntos", []))))
        assuntos = None
    else:
        assuntos = ListaAssuntos(_cartao_secao(rol, 2, "Assuntos tratados"),
                                 resultado.get("assuntos", []))
    decisoes = ListaSimples(_cartao_secao(rol, 3, "Decisões"),
                            resultado.get("decisoes", []), "Decisão tomada")
    acoes = TabelaAcoes(_cartao_secao(rol, 4, "Ações combinadas",
                                      "Responsável e prazo vazios aparecem como \"A definir\"."),
                        resultado.get("acoes", []))
    pendencias = ListaSimples(_cartao_secao(rol, 5, "Pendências e próximos passos"),
                              resultado.get("pendencias", []), "Pendência")

    anexo = ctk.BooleanVar(value=com_anexo)
    ctk.CTkCheckBox(rol, text="Incluir a transcrição completa como anexo no PDF",
                    variable=anexo, text_color=COR_TEXTO, font=(FONTE, 12),
                    fg_color=COR_DESTAQUE, hover_color=COR_DESTAQUE_HOVER,
                    border_color=COR_BORDA, corner_radius=4
                    ).grid(row=6, column=0, sticky="w", pady=(0, 10))

    def montar():
        final = {
            "titulo": e_titulo.get().strip(),
            "participantes": [p.strip() for p in e_part.get().split(",") if p.strip()],
            "resumo": t_resumo.get("1.0", "end").strip(),
            "decisoes": decisoes.valores(),
            "acoes": acoes.valores(),
            "pendencias": pendencias.valores(),
        }
        if por_sessoes:
            final["periodo"] = e_data.get().strip()
            final["local"] = e_local.get().strip()
            final["sessoes"] = [
                {"titulo": n.get().strip(), "data": d.get().strip(),
                 "resumo": r.get("1.0", "end").strip(), "assuntos": l.valores()}
                for n, d, r, l in sessoes_ui]
        else:
            final["data"] = e_data.get().strip()
            final["assuntos"] = assuntos.valores()
        return final

    def criar_pdf(destino):
        ata.gerar_pdf(
            montar(), destino,
            logo=os.path.join(PASTA_RECURSOS, "logo_tid.png"),
            transcricao=transcricao if anexo.get() else None,
        )

    def previsualizar():
        import glob
        import tempfile
        # apaga prévias antigas (as que ainda estiverem abertas ficam)
        for antiga in glob.glob(os.path.join(tempfile.gettempdir(), "previa_ata_*.pdf")):
            try:
                os.remove(antiga)
            except OSError:
                pass
        destino = os.path.join(
            tempfile.gettempdir(),
            f"previa_ata_{datetime.now().strftime('%H%M%S')}.pdf")
        try:
            criar_pdf(destino)
        except Exception as e:
            messagebox.showerror("Erro ao gerar a prévia", str(e), parent=jan)
            return
        abrir_no_sistema(destino)

    def salvar():
        if por_sessoes:
            # várias gravações: pergunta onde salvar, com nome pelo título
            nome = re.sub(r'[\\/:*?"<>|]+', " ", e_titulo.get().strip() or "Ata").strip()
            destino = filedialog.asksaveasfilename(
                parent=jan, title="Salvar ata",
                initialdir=os.path.dirname(caminho_txt),
                initialfile=f"Ata - {nome}.pdf", defaultextension=".pdf",
                filetypes=[("PDF", "*.pdf")])
            if not destino:
                return
        else:
            base = re.sub(r"_transcricao$", "", os.path.splitext(caminho_txt)[0])
            destino = base + "_ata.pdf"
        try:
            criar_pdf(destino)
        except PermissionError:
            messagebox.showerror(
                "Arquivo em uso",
                f"Feche o PDF aberto e tente novamente:\n{destino}", parent=jan)
            return
        except Exception as e:
            messagebox.showerror("Erro ao gerar o PDF", str(e), parent=jan)
            return
        jan.destroy()
        abrir_no_sistema(destino)

    def caminho_rascunho_padrao():
        pasta = os.path.dirname(caminho_txt)
        if por_sessoes:
            nome = re.sub(r'[\\/:*?"<>|]+', " ", e_titulo.get().strip() or "Ata").strip()
            return os.path.join(pasta, f"Rascunho - {nome}{ata.EXT_RASCUNHO}")
        base = re.sub(r"_transcricao$", "", os.path.splitext(caminho_txt)[0])
        return base + "_ata_rascunho" + ata.EXT_RASCUNHO

    def salvar_rascunho(_evento=None):
        """Grava tudo o que está na tela para continuar depois. Devolve True
        se salvou."""
        destino = rascunho["arquivo"]
        if not destino:
            sugerido = caminho_rascunho_padrao()
            destino = filedialog.asksaveasfilename(
                parent=jan, title="Salvar rascunho da ata",
                initialdir=os.path.dirname(sugerido),
                initialfile=os.path.basename(sugerido),
                defaultextension=ata.EXT_RASCUNHO,
                filetypes=[("Rascunho de ata TID", "*" + ata.EXT_RASCUNHO)])
            if not destino:
                return False
        try:
            ata.salvar_rascunho(destino, {
                "ata": montar(),
                "caminho_txt": caminho_txt,
                "origem": origem,
                "transcricao": transcricao,
                "com_anexo": anexo.get(),
            })
        except Exception as e:
            messagebox.showerror("Erro ao salvar o rascunho", str(e), parent=jan)
            return False
        rascunho["arquivo"] = destino
        aviso_rascunho.configure(
            text=f"Rascunho salvo às {datetime.now().strftime('%H:%M')}\n"
                 f"{os.path.basename(destino)}")
        return True

    def cancelar():
        resp = messagebox.askyesnocancel(
            "Fechar a revisão",
            "Deseja salvar um rascunho para continuar a conferência depois?\n\n"
            "Sim: salva e fecha  ·  Não: fecha sem salvar  ·  Cancelar: continua aqui",
            parent=jan)
        if resp is None:
            return
        if resp and not salvar_rascunho():
            return
        jan.destroy()

    # Barra de botões fixa no rodapé
    barra_bt = ctk.CTkFrame(jan, fg_color=COR_CARTAO, corner_radius=0,
                            border_width=0, height=64)
    barra_bt.grid(row=2, column=0, sticky="ew")
    barra_bt.grid_columnconfigure(0, weight=1)
    aviso_rascunho = ctk.CTkLabel(
        barra_bt, text=(f"Rascunho: {os.path.basename(arquivo_rascunho)}"
                        if arquivo_rascunho else "Ctrl+S salva um rascunho"),
        text_color=COR_SUAVE, font=(FONTE, 11), anchor="w", justify="left")
    aviso_rascunho.grid(row=0, column=0, sticky="w", padx=(24, 8))
    ctk.CTkButton(barra_bt, text="Fechar", width=90, height=40, corner_radius=10,
                  fg_color="transparent", border_width=1, border_color=COR_BORDA,
                  hover_color=COR_FUNDO, text_color=COR_TEXTO, font=(FONTE, 13),
                  command=cancelar).grid(row=0, column=1, padx=(0, 8), pady=12)
    ctk.CTkButton(barra_bt, text="Salvar rascunho", width=140, height=40,
                  corner_radius=10, fg_color="transparent", border_width=1,
                  border_color=COR_BORDA, hover_color=COR_FUNDO,
                  text_color=COR_TEXTO, font=(FONTE, 13, "bold"),
                  command=salvar_rascunho).grid(row=0, column=2, padx=(0, 8), pady=12)
    jan.bind("<Control-s>", salvar_rascunho)
    jan.bind("<Control-S>", salvar_rascunho)
    ctk.CTkButton(barra_bt, text="Pré-visualizar PDF", width=150, height=40,
                  corner_radius=10, fg_color="transparent", border_width=1,
                  border_color=COR_DESTAQUE, hover_color=COR_ICONE_FUNDO,
                  text_color=COR_DESTAQUE, font=(FONTE, 13, "bold"),
                  command=previsualizar).grid(row=0, column=3, padx=(0, 8), pady=12)
    ctk.CTkButton(barra_bt, text="Salvar PDF", width=120, height=40, corner_radius=10,
                  fg_color=COR_DESTAQUE, hover_color=COR_DESTAQUE_HOVER,
                  text_color="#FFFFFF", font=(FONTE, 13, "bold"),
                  command=salvar).grid(row=0, column=4, padx=(0, 24), pady=12)

    jan.protocol("WM_DELETE_WINDOW", cancelar)
    jan.after(350, lambda: caber_na_tela(jan, centralizar=True))


def abrir_rascunho(caminho=None):
    """Reabre a tela de revisão exatamente como foi salva."""
    if not caminho:
        caminho = filedialog.askopenfilename(
            title="Continuar rascunho de ata",
            filetypes=[("Rascunho de ata TID", "*" + ata.EXT_RASCUNHO),
                       ("Todos os arquivos", "*.*")])
        if not caminho:
            return
    try:
        d = ata.ler_rascunho(caminho)
    except ata.ErroAta as e:
        messagebox.showerror("Rascunho", str(e))
        return
    abrir_revisao(d["ata"], d.get("caminho_txt") or caminho, d.get("origem"),
                  d.get("transcricao") or "", bool(d.get("com_anexo")),
                  arquivo_rascunho=caminho)


# ---------------------------------------------------------------------------
# Ata de várias gravações (uma sessão por arquivo, organizada por dia/sessão)
# ---------------------------------------------------------------------------

EXT_MIDIA = tuple(e.lstrip("*") for e in EXTENSOES.split())
lote_em_andamento = False


def _nome_sessao_padrao(caminho):
    nome = os.path.splitext(os.path.basename(caminho))[0]
    nome = re.sub(r"_transcricao$", "", nome, flags=re.I)
    return re.sub(r"[_]+", " ", nome).strip()


def _periodo_das_datas(datas):
    """['24/11/2026', '25/11/2026'] -> '24 e 25/11/2026'."""
    validas = []
    for d in datas:
        try:
            validas.append(datetime.strptime(d.strip(), "%d/%m/%Y"))
        except ValueError:
            pass
    if not validas:
        return ""
    validas = sorted(set(validas))
    if len(validas) == 1:
        return validas[0].strftime("%d/%m/%Y")
    ini, fim = validas[0], validas[-1]
    if (ini.month, ini.year) == (fim.month, fim.year):
        dias = [v.strftime("%d") for v in validas]
        return ", ".join(dias[:-1]) + " e " + fim.strftime("%d/%m/%Y")
    return f"{ini.strftime('%d/%m/%Y')} a {fim.strftime('%d/%m/%Y')}"


def abrir_ata_varias():
    if processando:
        messagebox.showinfo("Aguarde", "Há uma transcrição em andamento. Aguarde terminar.")
        return
    if not ata.ia_configurada():
        abrir_config_ia(depois=abrir_ata_varias)
        return

    jan = ctk.CTkToplevel(janela, fg_color=COR_FUNDO)
    jan.title("Ata de várias gravações")
    jan.transient(janela)
    jan.after(250, lambda: _icone(jan))
    jan.after(100, jan.grab_set)
    jan.grid_columnconfigure(0, weight=1)
    jan.grid_rowconfigure(1, weight=1)
    x0, y0, x1, y1 = area_util()
    escala = janela._get_window_scaling() if hasattr(janela, "_get_window_scaling") else 1
    jan.geometry(f"780x{max(460, min(820, int((y1 - y0) / escala) - 70))}")
    jan.minsize(640, 420)

    cab = ctk.CTkFrame(jan, fg_color="transparent")
    cab.grid(row=0, column=0, sticky="ew", padx=28, pady=(20, 8))
    ctk.CTkLabel(cab, text="Ata de várias gravações", text_color=COR_TEXTO,
                 font=(FONTE, 20, "bold"), anchor="w").grid(row=0, column=0, sticky="w")
    ctk.CTkLabel(cab, text="Cada arquivo vira uma sessão da ata, na ordem abaixo. "
                           "Vídeos e áudios são transcritos automaticamente antes.",
                 text_color=COR_SUAVE, font=(FONTE, 12), anchor="w"
                 ).grid(row=1, column=0, sticky="w")

    rol = RolagemSuave(jan, fg_color="transparent")
    rol.grid(row=1, column=0, sticky="nsew", padx=(20, 12))
    rol.grid_columnconfigure(0, weight=1)

    # --- Lista de sessões --------------------------------------------------
    c_sessoes = _cartao_secao(rol, 0, "Sessões",
                              "Dê um nome a cada sessão (ex.: \"Dia 1 – Reunião com o "
                              "financeiro\") e confira a data e a ordem.")
    area = ctk.CTkFrame(c_sessoes, fg_color="transparent")
    area.grid(row=0, column=0, sticky="ew")
    area.grid_columnconfigure(1, weight=1)
    vazio = ctk.CTkLabel(c_sessoes, text="Nenhum arquivo adicionado.",
                         text_color=COR_SUAVE, font=(FONTE, 12), anchor="w")
    itens = []   # dicts: caminho, widgets, e_nome, e_data

    def redesenhar():
        for i, it in enumerate(itens):
            it["num"].configure(text=f"{i + 1}.")
            for col, w in enumerate(it["widgets"]):
                w.grid(row=i * 2, column=col, sticky="ew" if col == 1 else "w",
                       padx=(0, 6), pady=(4, 0))
            it["tipo"].grid(row=i * 2 + 1, column=1, sticky="w", pady=(0, 2))
        if itens:
            vazio.grid_remove()
        else:
            vazio.grid(row=1, column=0, sticky="w", pady=(4, 0))
        atualizar_periodo()

    def mover(it, passo):
        i = itens.index(it)
        j = i + passo
        if 0 <= j < len(itens):
            itens[i], itens[j] = itens[j], itens[i]
            redesenhar()

    def remover(it):
        for w in it["widgets"] + [it["tipo"]]:
            w.destroy()
        itens.remove(it)
        redesenhar()

    def adicionar_arquivos(caminhos):
        novos = [c for c in caminhos
                 if c and os.path.isfile(c) and c not in [i["caminho"] for i in itens]]
        novos.sort(key=os.path.getmtime)   # ordem cronológica de gravação
        for c in novos:
            ext = os.path.splitext(c)[1].lower()
            midia = ext in EXT_MIDIA
            it = {"caminho": c, "midia": midia}
            num = ctk.CTkLabel(area, text="", width=24, text_color=COR_DESTAQUE,
                               font=(FONTE, 13, "bold"))
            e_nome = _entrada(area, _nome_sessao_padrao(c), "Nome da sessão")
            e_data = _entrada(area, datetime.fromtimestamp(os.path.getmtime(c))
                              .strftime("%d/%m/%Y"), "dd/mm/aaaa")
            e_data.configure(width=110)
            e_data.bind("<FocusOut>", lambda e: atualizar_periodo())
            b_sobe = _botao_pequeno(area, "↑", lambda it=it: mover(it, -1))
            b_desce = _botao_pequeno(area, "↓", lambda it=it: mover(it, 1))
            b_rem = _botao_pequeno(area, "✕", lambda it=it: remover(it), perigo=True)
            tipo = ctk.CTkLabel(
                area, text=(("Vídeo/áudio · será transcrito  ·  " if midia else
                             "Transcrição  ·  ") + os.path.basename(c)),
                text_color=COR_SUAVE, font=(FONTE, 10), anchor="w")
            it.update(num=num, e_nome=e_nome, e_data=e_data, tipo=tipo,
                      widgets=[num, e_nome, e_data, b_sobe, b_desce, b_rem])
            itens.append(it)
        redesenhar()

    def escolher_arquivos():
        caminhos = filedialog.askopenfilenames(
            parent=jan, title="Selecionar gravações ou transcrições",
            filetypes=[("Áudio, vídeo ou transcrição",
                        EXTENSOES + " " + EXTENSOES_TRANSCRICAO),
                       ("Transcrição (TXT, VTT, SRT)", EXTENSOES_TRANSCRICAO),
                       ("Áudio e vídeo", EXTENSOES),
                       ("Todos os arquivos", "*.*")])
        adicionar_arquivos(list(caminhos))

    _botao_pequeno(c_sessoes, "+ Adicionar arquivos", escolher_arquivos
                   ).grid(row=2, column=0, sticky="w", pady=(8, 0))

    # --- Dados gerais -------------------------------------------------------
    c_dados = _cartao_secao(rol, 1, "Dados da ata",
                            "Opcionais; a IA completa o que faltar.")
    rotulo(c_dados, "Título", 0, topo=0)
    e_titulo = _entrada(c_dados, "", "Ex.: Visita técnica ao Cliente X")
    e_titulo.grid(row=1, column=0, sticky="ew")
    rotulo(c_dados, "Período", 2, topo=8)
    e_periodo = _entrada(c_dados, "", "Ex.: 24 e 25/11/2026")
    e_periodo.grid(row=3, column=0, sticky="ew")
    periodo_auto = {"valor": ""}
    rotulo(c_dados, "Local", 4, topo=8)
    e_local = _entrada(c_dados, "", "Ex.: Campinas – SP")
    e_local.grid(row=5, column=0, sticky="ew")
    rotulo(c_dados, "Participantes", 6, topo=8)
    e_part = _entrada(c_dados, "", "Ex.: Ana (TID), Bruno (TID), Carlos (Cliente)")
    e_part.grid(row=7, column=0, sticky="ew")
    rotulo(c_dados, "Observações para a IA", 8, topo=8)
    t_obs = _caixa(c_dados, "")
    t_obs.grid(row=9, column=0, sticky="ew")

    def atualizar_periodo():
        # Preenche o período pelas datas, sem apagar o que o usuário digitou
        novo = _periodo_das_datas([i["e_data"].get() for i in itens])
        atual = e_periodo.get().strip()
        if not atual or atual == periodo_auto["valor"]:
            e_periodo.delete(0, "end")
            if novo:
                e_periodo.insert(0, novo)
        periodo_auto["valor"] = novo

    # --- Rodapé: andamento + botões ----------------------------------------
    rodape_v = ctk.CTkFrame(jan, fg_color=COR_CARTAO, corner_radius=0)
    rodape_v.grid(row=2, column=0, sticky="ew")
    rodape_v.grid_columnconfigure(0, weight=1)
    estado = ctk.CTkLabel(rodape_v, text="", text_color=COR_SUAVE, font=(FONTE, 12),
                          anchor="w", justify="left", wraplength=420)
    estado.grid(row=0, column=0, sticky="w", padx=(24, 8), pady=(10, 0))
    barra_lote = ctk.CTkProgressBar(rodape_v, height=6, progress_color=COR_DESTAQUE,
                                    fg_color=COR_TRILHO)
    bt_cancelar = ctk.CTkButton(
        rodape_v, text="Cancelar", width=110, height=40, corner_radius=10,
        fg_color="transparent", border_width=1, border_color=COR_BORDA,
        hover_color=COR_FUNDO, text_color=COR_TEXTO, font=(FONTE, 13),
        command=lambda: fechar())
    bt_cancelar.grid(row=0, column=1, rowspan=2, padx=(0, 8), pady=12)
    bt_gerar = ctk.CTkButton(
        rodape_v, text="Gerar ata única", width=150, height=40, corner_radius=10,
        fg_color=COR_DESTAQUE, hover_color=COR_DESTAQUE_HOVER, text_color="#FFFFFF",
        font=(FONTE, 13, "bold"), command=lambda: gerar())
    bt_gerar.grid(row=0, column=2, rowspan=2, padx=(0, 24), pady=12)

    def fechar():
        if lote_em_andamento:
            if not messagebox.askyesno(
                    "Em andamento", "A ata ainda está sendo preparada. Deseja fechar "
                    "mesmo assim? As transcrições já concluídas ficam salvas.",
                    parent=jan):
                return
        jan.destroy()

    jan.protocol("WM_DELETE_WINDOW", fechar)

    def mostrar(texto, valor=None):
        def aplicar():
            if not jan.winfo_exists():
                return
            estado.configure(text=texto)
            if valor is None:
                barra_lote.configure(mode="indeterminate")
                barra_lote.start()
            else:
                barra_lote.stop()
                barra_lote.configure(mode="determinate")
                barra_lote.set(valor)
        janela.after(0, aplicar)

    def gerar():
        global lote_em_andamento
        if not itens:
            messagebox.showwarning("Sem arquivos", "Adicione as gravações ou "
                                   "transcrições da ata.", parent=jan)
            return
        if processando:
            messagebox.showinfo("Aguarde", "Há uma transcrição em andamento na tela "
                                "principal.", parent=jan)
            return
        lista = [{"caminho": i["caminho"], "midia": i["midia"],
                  "nome": i["e_nome"].get().strip() or _nome_sessao_padrao(i["caminho"]),
                  "data": i["e_data"].get().strip()} for i in itens]
        dados = dict(titulo=e_titulo.get(), periodo=e_periodo.get(),
                     local=e_local.get(), participantes=e_part.get(),
                     observacoes=t_obs.get("1.0", "end").strip())
        bt_gerar.configure(state="disabled", text="Gerando...")
        barra_lote.grid(row=1, column=0, sticky="ew", padx=(24, 8), pady=(6, 10))
        lote_em_andamento = True

        def trabalho():
            global lote_em_andamento
            try:
                midias = [s for s in lista if s["midia"]]
                for n, s in enumerate(midias):
                    def prog(msg, valor=None, comecou_transcricao=False, n=n, s=s):
                        frac = (n + (valor or 0) / 100) / len(midias)
                        mostrar(f"Transcrevendo {n + 1} de {len(midias)} "
                                f"({s['nome']}): {msg}", frac)
                    s["txt"] = transcrever_arquivo(s["caminho"], prog)
                sessoes = []
                for s in lista:
                    texto = ata.ler_transcricao(s.get("txt") or s["caminho"])
                    if texto.strip():
                        sessoes.append({"nome": s["nome"], "data": s["data"],
                                        "texto": texto})
                if not sessoes:
                    raise ata.ErroAta("Nenhuma das gravações tem texto transcrito.")
                mostrar(f"A IA está redigindo a ata única de {len(sessoes)} sessões. "
                        "Isso pode levar de 1 a 3 minutos...")
                resultado = ata.gerar_ata_sessoes_auto(sessoes, **dados)
                anexo = "\n\n".join(
                    f"=== Sessão {i}: {s['nome']}"
                    + (f" ({s['data']})" if s["data"] else "") + f" ===\n{s['texto']}"
                    for i, s in enumerate(sessoes, 1))
                janela.after(0, lambda: concluir(resultado, None, anexo))
            except ata.ErroLoginClaude as e:
                janela.after(0, lambda e=e: concluir(None, ("LOGIN", str(e)), None))
            except ata.ErroAta as e:
                janela.after(0, lambda e=e: concluir(None, str(e), None))
            except Exception as e:
                janela.after(0, lambda e=e: concluir(None, f"Erro inesperado: {e}", None))
            finally:
                lote_em_andamento = False

        threading.Thread(target=trabalho, daemon=True).start()

    def concluir(resultado, erro, anexo):
        if not jan.winfo_exists():
            return
        barra_lote.stop()
        barra_lote.grid_remove()
        estado.configure(text="")
        bt_gerar.configure(state="normal", text="Gerar ata única")
        if erro:
            if isinstance(erro, tuple) and erro[0] == "LOGIN":
                if messagebox.askyesno("Conta Claude desconectada",
                                       f"{erro[1]}\n\nDeseja entrar na sua conta agora?",
                                       parent=jan):
                    _login_claude(jan)
                return
            messagebox.showerror("Não foi possível gerar a ata", erro, parent=jan)
            return
        pasta = os.path.dirname(itens[0]["caminho"])
        jan.destroy()
        abrir_revisao(resultado, os.path.join(pasta, "ata_sessoes.txt"), None,
                      anexo, False)

    redesenhar()
    jan.after(350, lambda: caber_na_tela(jan, centralizar=True))
    jan.after(400, escolher_arquivos)   # já abre o seletor de arquivos


def ao_fechar():
    if processando and not messagebox.askyesno(
        "Transcrição em andamento",
        "Uma transcrição está em andamento. Deseja mesmo sair?\n"
        "O texto já transcrito fica salvo no arquivo .parcial."
    ):
        return
    janela.destroy()


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------

# Identidade própria na barra de tarefas (não agrupa como "Python"/genérico)
try:
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
        "TIDSoftware.TranscricaoReunioes")
except Exception:
    pass

ctk.set_appearance_mode("system")   # segue o tema claro/escuro do Windows
ctk.set_default_color_theme("blue")

janela = ctk.CTk(fg_color=COR_FUNDO)
janela.title("TID · Transcrição de Reuniões")
janela.resizable(False, False)   # a altura se ajusta sozinha ao conteúdo
try:
    janela.iconbitmap(os.path.join(PASTA_RECURSOS, "icone_tid.ico"))
except Exception:
    pass
# o CustomTkinter reaplica o próprio ícone logo após abrir; reforça o da TID
janela.after(400, lambda: icone_windows(janela))
janela.protocol("WM_DELETE_WINDOW", ao_fechar)
janela.grid_columnconfigure(0, weight=1)

conteudo = ctk.CTkFrame(janela, fg_color="transparent")
conteudo.grid(row=0, column=0, sticky="nsew", padx=36, pady=(32, 24))
conteudo.grid_columnconfigure(0, weight=1, minsize=540)

# Cabeçalho -----------------------------------------------------------------
cabecalho = ctk.CTkFrame(conteudo, fg_color="transparent")
cabecalho.grid(row=0, column=0, sticky="ew")

try:
    from PIL import Image
    claro = Image.open(os.path.join(PASTA_RECURSOS, "logo_tid.png"))
    escuro = Image.open(os.path.join(PASTA_RECURSOS, "logo_tid_escuro.png"))
    altura_logo = 46
    largura_logo = round(claro.width * altura_logo / claro.height)
    logo = ctk.CTkImage(claro, escuro, size=(largura_logo, altura_logo))
    ctk.CTkLabel(cabecalho, image=logo, text="").grid(
        row=0, column=0, sticky="w"
    )
except Exception:
    # Sem o arquivo do logo, mostra o nome em texto
    ctk.CTkLabel(
        cabecalho, text="TID Software", text_color=COR_DESTAQUE,
        font=(FONTE, 22, "bold"), anchor="w"
    ).grid(row=0, column=0, sticky="w")

ctk.CTkFrame(cabecalho, height=1, corner_radius=0, fg_color=COR_BORDA).grid(
    row=1, column=0, sticky="ew", pady=(20, 20)
)
cabecalho.grid_columnconfigure(0, weight=1)

ctk.CTkLabel(
    cabecalho, text="Transcrição de Reuniões", text_color=COR_TEXTO,
    font=(FONTE, 22, "bold"), anchor="w"
).grid(row=2, column=0, sticky="w")

ctk.CTkLabel(
    cabecalho, text="Converta gravações em texto, direto no seu computador",
    text_color=COR_SUAVE, font=(FONTE, 13), anchor="w"
).grid(row=3, column=0, sticky="w")

# Cartão do arquivo -----------------------------------------------------------
cartao_arquivo = ctk.CTkFrame(
    conteudo, fg_color=COR_CARTAO, corner_radius=16,
    border_width=2, border_color=COR_BORDA
)
cartao_arquivo.grid(row=1, column=0, sticky="ew", pady=(28, 0))
cartao_arquivo.grid_columnconfigure(1, weight=1)

icone_arquivo = ctk.CTkLabel(
    cartao_arquivo, text="+", width=52, height=52, corner_radius=14,
    fg_color=COR_ICONE_FUNDO, text_color=COR_DESTAQUE,
    font=(FONTE, 24, "bold")
)
icone_arquivo.grid(row=0, column=0, rowspan=2, padx=(22, 16), pady=24)

titulo_arquivo = ctk.CTkLabel(
    cartao_arquivo, text="Selecione um áudio ou vídeo",
    text_color=COR_TEXTO, font=(FONTE, 15, "bold"),
    anchor="w", justify="left", wraplength=340
)
titulo_arquivo.grid(row=0, column=1, sticky="sw", padx=(0, 16), pady=(24, 0))

detalhe_arquivo = ctk.CTkLabel(
    cartao_arquivo, text="MP4, MP3, WAV, M4A, MKV, MOV e outros",
    text_color=COR_SUAVE, font=(FONTE, 12),
    anchor="w", justify="left", wraplength=340
)
detalhe_arquivo.grid(row=1, column=1, sticky="nw", padx=(0, 16), pady=(2, 24))

link_trocar = ctk.CTkButton(
    cartao_arquivo, text="Trocar", width=70, height=32, corner_radius=8,
    fg_color="transparent", hover_color=COR_ICONE_FUNDO,
    text_color=COR_DESTAQUE, font=(FONTE, 13, "bold"),
    command=selecionar
)
link_trocar.grid(row=0, column=2, rowspan=2, padx=(0, 18))
link_trocar.grid_remove()

for w in (cartao_arquivo, icone_arquivo, titulo_arquivo, detalhe_arquivo):
    w.bind("<Button-1>", selecionar)
    w.bind("<Enter>", lambda e: ao_passar_mouse(True))
    w.bind("<Leave>", lambda e: ao_passar_mouse(False))

# Aviso de erro ---------------------------------------------------------------
aviso = ctk.CTkLabel(
    conteudo, text="", text_color=COR_ERRO, font=(FONTE, 12), anchor="w"
)
aviso.grid(row=2, column=0, sticky="w", pady=(10, 0))
aviso.grid_remove()

# Botão principal -------------------------------------------------------------
botao_iniciar = ctk.CTkButton(
    conteudo, text="Iniciar transcrição", height=48, corner_radius=12,
    fg_color=COR_DESTAQUE, hover_color=COR_DESTAQUE_HOVER,
    text_color="#FFFFFF", text_color_disabled=("#FFFFFF", "#C9D6F5"),
    font=(FONTE, 15, "bold"), command=iniciar
)
botao_iniciar.grid(row=3, column=0, sticky="ew", pady=(20, 0))

# Atalho para quem já tem a transcrição (TXT, VTT do Teams/Zoom/Meet, SRT).
# Fica na linha 4, que o painel de progresso só usa durante a transcrição.
botao_importar = ctk.CTkFrame(conteudo, fg_color="transparent")
botao_importar.grid(row=4, column=0, sticky="ew", pady=(10, 0))
botao_importar.grid_columnconfigure((0, 1), weight=1, uniform="bt")
for _col, (_texto, _cmd) in enumerate((
        ("Já tenho a transcrição", lambda: ata_de_transcricao_existente()),
        ("Ata de várias gravações", lambda: abrir_ata_varias()))):
    ctk.CTkButton(
        botao_importar, text=_texto, height=42, corner_radius=12,
        fg_color="transparent", border_width=1, border_color=COR_DESTAQUE,
        hover_color=COR_ICONE_FUNDO, text_color=COR_DESTAQUE,
        font=(FONTE, 13, "bold"), command=_cmd
    ).grid(row=0, column=_col, sticky="ew", padx=(0, 5) if _col == 0 else (5, 0))

# Painel de progresso ---------------------------------------------------------
painel_progresso = ctk.CTkFrame(
    conteudo, fg_color=COR_CARTAO, corner_radius=16,
    border_width=1, border_color=COR_BORDA
)
painel_progresso.grid(row=4, column=0, sticky="ew", pady=(20, 0))
painel_progresso.grid_columnconfigure(0, weight=1)

etapa = ctk.CTkLabel(
    painel_progresso, text="Preparando...", text_color=COR_TEXTO,
    font=(FONTE, 14, "bold"), anchor="w"
)
etapa.grid(row=0, column=0, sticky="w", padx=22, pady=(20, 0))

percentual = ctk.CTkLabel(
    painel_progresso, text="0%", text_color=COR_DESTAQUE,
    font=(FONTE, 22, "bold"), anchor="e"
)
percentual.grid(row=0, column=1, sticky="e", padx=22, pady=(16, 0))

barra = ctk.CTkProgressBar(
    painel_progresso, height=10, corner_radius=5,
    progress_color=COR_DESTAQUE, fg_color=COR_TRILHO
)
barra.grid(row=1, column=0, columnspan=2, sticky="ew", padx=22, pady=(12, 0))
barra.set(0)

relogio = ctk.CTkLabel(
    painel_progresso, text="", text_color=COR_SUAVE,
    font=(FONTE, 12), anchor="w"
)
relogio.grid(row=2, column=0, columnspan=2, sticky="w", padx=22, pady=(10, 18))

painel_progresso.grid_remove()

# Painel de sucesso -----------------------------------------------------------
painel_sucesso = ctk.CTkFrame(
    conteudo, fg_color=COR_SUCESSO_FUNDO, corner_radius=16,
    border_width=1, border_color=COR_SUCESSO
)
painel_sucesso.grid(row=5, column=0, sticky="ew", pady=(20, 0))
painel_sucesso.grid_columnconfigure(1, weight=1)

ctk.CTkLabel(
    painel_sucesso, text="✓", width=44, height=44, corner_radius=12,
    fg_color=COR_SUCESSO, text_color="#FFFFFF", font=(FONTE, 18, "bold")
).grid(row=0, column=0, rowspan=2, padx=(22, 14), pady=(20, 0), sticky="n")

titulo_sucesso = ctk.CTkLabel(
    painel_sucesso, text="Transcrição concluída", text_color=COR_TEXTO,
    font=(FONTE, 15, "bold"), anchor="w"
)
titulo_sucesso.grid(row=0, column=1, sticky="w", pady=(20, 0))

detalhe_sucesso = ctk.CTkLabel(
    painel_sucesso, text="", text_color=COR_SUAVE,
    font=(FONTE, 12), anchor="w", justify="left", wraplength=380
)
detalhe_sucesso.grid(row=1, column=1, sticky="w")

botoes_sucesso = ctk.CTkFrame(painel_sucesso, fg_color="transparent")
botoes_sucesso.grid(row=2, column=0, columnspan=2, sticky="ew", padx=22, pady=(16, 20))
botoes_sucesso.grid_columnconfigure((0, 1, 2), weight=1)

ctk.CTkButton(
    botoes_sucesso, text="Abrir transcrição", height=40, corner_radius=10,
    fg_color=COR_SUCESSO, hover_color=("#15803D", "#16A34A"),
    text_color="#FFFFFF", font=(FONTE, 13, "bold"),
    command=lambda: ultimo_destino and abrir_no_sistema(ultimo_destino)
).grid(row=0, column=0, sticky="ew", padx=(0, 6))

ctk.CTkButton(
    botoes_sucesso, text="Mostrar na pasta", height=40, corner_radius=10,
    fg_color="transparent", border_width=1, border_color=COR_BORDA,
    hover_color=COR_CARTAO, text_color=COR_TEXTO, font=(FONTE, 13),
    command=lambda: ultimo_destino and mostrar_na_pasta(ultimo_destino)
).grid(row=0, column=1, sticky="ew", padx=6)

ctk.CTkButton(
    botoes_sucesso, text="Nova transcrição", height=40, corner_radius=10,
    fg_color="transparent", border_width=1, border_color=COR_BORDA,
    hover_color=COR_CARTAO, text_color=COR_TEXTO, font=(FONTE, 13),
    command=nova_transcricao
).grid(row=0, column=2, sticky="ew", padx=(6, 0))

ctk.CTkButton(
    painel_sucesso, text="Gerar ata da reunião (PDF)", height=44,
    corner_radius=10, fg_color=COR_DESTAQUE, hover_color=COR_DESTAQUE_HOVER,
    text_color="#FFFFFF", font=(FONTE, 14, "bold"),
    command=lambda: ultimo_destino and abrir_dados_ata(ultimo_destino, ultima_origem)
).grid(row=3, column=0, columnspan=2, sticky="ew", padx=22, pady=(0, 20))

painel_sucesso.grid_remove()

# Rodapé ----------------------------------------------------------------------
conteudo.grid_rowconfigure(6, weight=1)
rodape = ctk.CTkFrame(conteudo, fg_color="transparent")
rodape.grid(row=7, column=0, sticky="ew", pady=(20, 0))
rodape.grid_columnconfigure(0, weight=1)

ctk.CTkLabel(
    rodape,
    text="Áudio processado localmente",
    text_color=COR_SUAVE, font=(FONTE, 11), anchor="w"
).grid(row=0, column=0, sticky="w")


def link_rodape(texto, comando, coluna):
    ctk.CTkButton(
        rodape, text=texto, width=10, height=24, corner_radius=6,
        fg_color="transparent", hover_color=COR_ICONE_FUNDO,
        text_color=COR_DESTAQUE, font=(FONTE, 11, "underline"),
        command=comando
    ).grid(row=0, column=coluna, padx=(6, 0))


link_rodape("Continuar rascunho", lambda: abrir_rascunho(), 1)
link_rodape("Importar transcrição", ata_de_transcricao_existente, 2)
link_rodape("Configurar IA", lambda: abrir_config_ia(), 3)

mostrar_estado("inicial")

# Enter = botão principal (selecionar ou iniciar)
janela.bind(
    "<Return>",
    lambda e: botao_iniciar.winfo_ismapped() and iniciar()
)

# Carrega a biblioteca da IA em segundo plano (deixa a 1ª ata mais rápida)
threading.Thread(target=lambda: __import__("anthropic"), daemon=True).start()

# Permite abrir arrastando um arquivo sobre o .exe
if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
    _arg = sys.argv[1]
    if _arg.lower().endswith(ata.EXT_RASCUNHO):
        janela.after(300, lambda: abrir_rascunho(_arg))   # dois cliques no rascunho
    elif os.path.splitext(_arg)[1].lower() in ata.EXTENSOES_TRANSCRICAO:
        janela.after(300, lambda: abrir_dados_ata(_arg, None))
    else:
        escolher_arquivo(_arg)

janela.mainloop()
