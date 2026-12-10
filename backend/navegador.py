# -*- coding: utf-8 -*-
"""Chromium próprio do Art: leve, privado e exclusivo deste programa.

Por que um navegador próprio:

* muitos sites só entregam conteúdo depois de executar JavaScript;
* motores de busca bloqueiam requisições "cruas" com captcha;
* o navegador do sistema tem o perfil, os cookies e as extensões do usuário —
  usar aquele navegador misturaria a vida do Art com a sua.

Solução: o Art baixa uma cópia do Chromium para `data/navegador`, gerencia o
download sozinho, abre sempre em modo anônimo (sem perfil persistente, sem
histórico em disco) e só usa essa cópia. Nada é compartilhado com o seu Chrome.

O download é grande (algumas centenas de MB), então ele **nunca** acontece
sozinho: `preparar()` devolve o pedido de permissão e espera você responder.

Enquanto o Chromium não estiver pronto, o Art continua funcionando com o modo
leve (HTTP puro). O navegador é um reforço, não uma dependência obrigatória.
"""

from __future__ import annotations

import configparser
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

from backend import ferramentas, paths

DATA = paths.data_dir()
BROWSERS = paths.navegador_dir()

# Um Chromium anônimo e sem excesso de recursos do sistema.
ARGS_PADRAO = [
    '--disable-gpu',
    '--disable-dev-shm-usage',
    '--disable-extensions',
    '--disable-background-networking',
    '--disable-background-timer-throttling',
    '--disable-sync',
    '--disable-default-apps',
    '--disable-component-update',
    '--no-first-run',
    '--no-default-browser-check',
    '--metrics-recording-only',
    '--mute-audio',
    '--hide-scrollbars',
    '--force-color-profile=srgb',
]

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36')

_RE_EXE = re.compile(r'(?:chrome|chromium|headless[-_]shell)[\w.-]*\.exe$', re.I)


# ---------------------------------------------------------------------------
# Modo de execução (janela visível ou escondida)
# ---------------------------------------------------------------------------

def _config_app(chave: str, padrao: str = '') -> str:
    """Lê `[app] chave` do config.ini sem depender de backend/server.py."""
    try:
        parser = configparser.ConfigParser(interpolation=None)
        arquivo = paths.data_dir() / 'config.ini'
        if arquivo.exists():
            parser.read(arquivo, encoding='utf-8-sig')
        return (parser.get('app', chave, fallback=padrao) or padrao).strip()
    except Exception:  # noqa: BLE001 - config quebrada não derruba o navegador
        return padrao


def modo_execucao() -> dict:
    """Modo efetivo do Chromium, vindo de `[app] navegador_visivel`.

    ``1`` = janela visível (para assistir/interagir com mouse/OCR);
    ausente ou ``0`` = headless (padrão). O Chromium nunca é aberto para ler
    HTML comum — leitura é HTTP puro em `backend/agente_web.py`.
    """
    valor = _config_app('navegador_visivel', '')
    if valor == '':
        return {'headless': True, 'visivel': False, 'origem': 'padrao'}
    visivel = valor.lower() in ('1', 'true', 'sim', 'yes', 'on')
    return {'headless': not visivel, 'visivel': visivel, 'origem': 'config'}


# ---------------------------------------------------------------------------
# Quadros capturados (para mostrar o navegador dentro do chat)
# ---------------------------------------------------------------------------

_CAPTURAS = {}
_CAPTURAS_ORDEM = []
_CAPTURAS_LOCK = threading.Lock()
_MAX_CAPTURAS = 24


def _guardar_captura(jpeg: bytes, url: str, rotulo: str = '') -> dict:
    """Guarda um quadro em memória e devolve a referência para a interface."""
    quadro_id = uuid.uuid4().hex[:14]
    bloco = {
        'id': quadro_id,
        'url': url or '',
        'rotulo': rotulo or '',
        'quando': time.time(),
        'bytes': len(jpeg or b''),
    }
    with _CAPTURAS_LOCK:
        _CAPTURAS[quadro_id] = dict(bloco, jpeg=jpeg)
        _CAPTURAS_ORDEM.append(quadro_id)
        while len(_CAPTURAS_ORDEM) > _MAX_CAPTURAS:
            antigo = _CAPTURAS_ORDEM.pop(0)
            _CAPTURAS.pop(antigo, None)
    return bloco


def obter_captura(quadro_id: str):
    with _CAPTURAS_LOCK:
        item = _CAPTURAS.get(str(quadro_id or ''))
        return dict(item) if item else None


def _capturar(pagina, url: str, rotulo: str = ''):
    """Tira um screenshot JPEG do estado atual da página. Nunca levanta."""
    try:
        jpeg = pagina.screenshot(type='jpeg', quality=62, full_page=False,
                                 animations='disabled')
    except Exception:  # noqa: BLE001 - captura é opcional
        try:
            jpeg = pagina.screenshot(type='jpeg', quality=55, full_page=False)
        except Exception:  # noqa: BLE001
            return None
    if not jpeg:
        return None
    return _guardar_captura(jpeg, url, rotulo)


# ---------------------------------------------------------------------------
# Descoberta do Chromium instalado
# ---------------------------------------------------------------------------

def _executaveis() -> list:
    if not BROWSERS.exists():
        return []
    achados = []
    for item in BROWSERS.rglob('*.exe'):
        if _RE_EXE.search(item.name):
            achados.append(item)
    # Prefere o headless shell (≈290 MB) ao Chromium completo (≈450 MB).
    achados.sort(key=lambda p: (0 if 'headless' in p.name.lower() else 1, len(str(p))))
    return achados


def caminho_chromium():
    achados = _executaveis()
    return str(achados[0]) if achados else None


def _executavel_completo():
    """Chromium completo (não o headless shell), necessário para janela visível."""
    for item in _executaveis():
        if 'headless' not in item.name.lower():
            return str(item)
    return None


def _driver_playwright() -> list:
    """Localiza o driver (node.exe + cli.js) do Playwright, inclusive no .exe.

    No executável empacotado o driver inteiro vai para `_MEIPASS/playwright/driver`;
    usá-lo evita depender de um Playwright instalado no Python sandbox — que era a
    causa do erro ``No module named playwright.__main__`` ao baixar o Chromium.
    """
    candidatos = []
    try:
        from playwright._impl._driver import compute_driver_executable
        no, cli = compute_driver_executable()
        candidatos.append((Path(no), Path(cli)))
    except Exception:  # noqa: BLE001 - segue para a descoberta manual
        pass
    try:
        import playwright
        base = Path(playwright.__file__).resolve().parent / 'driver'
        candidatos.append((base / 'node.exe', base / 'package' / 'cli.js'))
    except Exception:  # noqa: BLE001
        pass
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        base = Path(meipass) / 'playwright' / 'driver'
        candidatos.append((base / 'node.exe', base / 'package' / 'cli.js'))
        if not Path(meipass).exists():
            # onefile às vezes extrai em subpasta; procura o driver por perto.
            try:
                for achado in Path(meipass).rglob('playwright/driver/node.exe'):
                    candidatos.append((achado, achado.parent / 'package' / 'cli.js'))
                    break
            except OSError:
                pass
    for no, cli in candidatos:
        try:
            if no.is_file() and cli.is_file():
                return [str(no), str(cli)]
        except OSError:
            continue
    return []


def _alvo_chromium(driver: list) -> str:
    """Prefere o headless shell quando o driver empacotado o conhece."""
    if driver:
        try:
            dados = json.loads(
                (Path(driver[1]).parent / 'browsers.json').read_text(encoding='utf-8'))
            nomes = {str(item.get('name')) for item in dados.get('browsers', [])}
            if 'chromium-headless-shell' in nomes:
                return 'chromium-headless-shell'
        except (OSError, ValueError):
            pass
    return 'chromium'


def _comandos_instalar_chromium(python: str = '') -> list:
    """Comandos para baixar o Chromium.

    Primeiro tenta o driver do próprio Playwright (node + cli.js), que funciona
    direto no `.exe` sem precisar de Python externo. Se o driver não existir,
    instala o Playwright no `.venv` e usa o Python do sandbox como reserva.
    """
    driver = _driver_playwright()
    if driver:
        return [driver + ['install', _alvo_chromium(driver)]]
    if not python:
        return []
    script = (
        'import runpy, sys\n'
        'def instalar(alvo):\n'
        '    sys.argv = ["playwright", "install", alvo]\n'
        '    runpy.run_module("playwright", run_name="__main__")\n'
        'try:\n'
        '    instalar("chromium-headless-shell")\n'
        'except SystemExit as erro:\n'
        '    if erro.code not in (0, None):\n'
        '        instalar("chromium")\n'
    )
    return [
        [python, '-m', 'pip', 'install', '--upgrade', 'playwright'],
        [python, '-c', script],
    ]


# Compatibilidade com o nome antigo.
def _comando_instalar_chromium_antigo(python: str) -> list:
    script = (
        'import runpy, sys\n'
        'def instalar(alvo):\n'
        '    sys.argv = ["playwright", "install", alvo]\n'
        '    runpy.run_module("playwright", run_name="__main__")\n'
        'try:\n'
        '    instalar("chromium-headless-shell")\n'
        'except SystemExit as erro:\n'
        '    if erro.code not in (0, None):\n'
        '        instalar("chromium")\n'
    )
    return [python, '-c', script]


def _viewport(pagina) -> dict:
    """Tamanho da área visível em pixels CSS (para converter OCR -> clique)."""
    try:
        tamanho = pagina.viewport_size
        if tamanho and tamanho.get('width') and tamanho.get('height'):
            return {'width': int(tamanho['width']), 'height': int(tamanho['height'])}
    except Exception:  # noqa: BLE001
        pass
    try:
        return {
            'width': int(pagina.evaluate('window.innerWidth') or 1280),
            'height': int(pagina.evaluate('window.innerHeight') or 900),
        }
    except Exception:  # noqa: BLE001
        return {'width': 1280, 'height': 900}



def playwright_disponivel() -> bool:
    return ferramentas.modulo_disponivel('playwright')


def pronto() -> bool:
    return playwright_disponivel() and bool(_executaveis())


def _tamanho_mb(caminho: Path) -> float:
    if not caminho.exists():
        return 0.0
    total = 0
    for item in caminho.rglob('*'):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return round(total / (1024 * 1024), 1)


def info() -> dict:
    """Estado do navegador para a interface."""
    exe = caminho_chromium()
    return {
        'pronto': pronto(),
        'playwright': playwright_disponivel(),
        'chromium': exe,
        'pasta': str(BROWSERS),
        'tamanho_mb': _tamanho_mb(BROWSERS),
        'em_execucao': _motor.ativo(),
        'versoes': [p.parent.parent.name for p in _executaveis()][:4],
        'modo': modo_execucao(),
        'modo_atual': _motor.modo_atual(),
        'executavel_completo': _executavel_completo(),
    }


# ---------------------------------------------------------------------------
# Instalação (sempre com permissão)
# ---------------------------------------------------------------------------

def _comando_instalar_chromium(python: str) -> list:
    """Compatibilidade: devolve o último comando da instalação do Chromium."""
    comandos = _comandos_instalar_chromium(python)
    return comandos[-1] if comandos else []


def preparar(confirmado=None) -> dict:
    """Garante Playwright + Chromium. Sem permissão, devolve o pedido pendente."""
    if pronto():
        return {'ok': True, 'status': 'pronto', 'info': info()}

    if not ferramentas.modulo_disponivel('playwright'):
        resultado = ferramentas.instalar_pacote(
            'playwright',
            motivo='O Chromium próprio do Art é controlado pelo Playwright.',
            confirmado=confirmado,
        )
        resultado['etapa'] = 'playwright'
        if resultado.get('status') == 'permissao_pendente':
            pedido = resultado['pedido']
            pedido['detalhe'] += (
                '\n\nDepois desta etapa ainda será necessário baixar o Chromium '
                '(outra permissão, download grande). O app continua funcionando '
                'com o modo leve até lá.'
            )
        return resultado

    # O download do Chromium usa o driver do Playwright (node) quando existe;
    # só cai para o Python sandbox se o driver não estiver disponível.
    python = ''
    if not _driver_playwright():
        preparo_sandbox = ferramentas.garantir_sandbox()
        if not preparo_sandbox.get('ok'):
            return {
                'ok': False, 'status': 'sandbox',
                'erro': preparo_sandbox.get('erro') or
                        'Não foi possível preparar o Python sandbox (data/.venv).',
            }
        python = ferramentas._python_executavel()
        if not python:
            return {
                'ok': False, 'status': 'indisponivel',
                'erro': 'O Python sandbox de data/.venv não está disponível para baixar o Chromium.',
            }
    if not ferramentas._internet_ok():
        return {'ok': False, 'status': 'sem_internet',
                'erro': 'Sem conexão para baixar o Chromium.'}

    BROWSERS.mkdir(parents=True, exist_ok=True)
    comandos = _comandos_instalar_chromium(python)
    if not comandos:
        return {
            'ok': False, 'status': 'indisponivel',
            'erro': 'Não encontrei o driver do Playwright para baixar o Chromium.',
        }
    detalhe = (
        'O Art quer baixar uma cópia própria do Chromium (navegador livre do Google) '
        'para a pasta data/navegador.\n\n'
        'Para que serve: abrir sites que dependem de JavaScript, passar por páginas '
        'que bloqueiam leitura simples e pesquisar com resultados completos.\n\n'
        'Isso é um download de cerca de 120 MB que ocupa aproximadamente 290 MB '
        'já extraído, e não altera o seu navegador pessoal, nem o sistema. '
        'Para desfazer, apague a pasta data/navegador.'
    )
    env_chromium = {'PLAYWRIGHT_BROWSERS_PATH': str(BROWSERS)}
    if confirmado:
        job_id = ferramentas._novo_id()
        with ferramentas._lock:
            ferramentas._jobs[job_id] = {
                'id': job_id, 'status': 'rodando', 'etapa': 'Baixando Chromium...',
                'saida': [], 'criado': time.time(), 'alvo': 'chromium',
                'tipo': 'chromium', 'erro': '',
            }
        threading.Thread(
            target=ferramentas._executar_pedido, daemon=True, name='chromium-' + job_id,
            args=(job_id, {
                'tipo': 'chromium', 'alvo': 'chromium',
                'comandos': comandos,
                'env_extra': env_chromium,
            }),
        ).start()
        return {'ok': True, 'status': 'instalando', 'job_id': job_id}

    pedido = ferramentas.solicitar(
        tipo='chromium',
        titulo='Baixar o Chromium próprio do Art',
        detalhe=detalhe,
        alvo='chromium',
        comandos=comandos,
        lembrar_chave='chromium',
        env_extra=env_chromium,
    )
    return {'ok': False, 'status': 'permissao_pendente', 'pedido': pedido,
            'mensagem': 'Preciso da sua permissão para baixar o Chromium próprio.'}


# ---------------------------------------------------------------------------
# Motor: uma thread dedicada porque o Playwright sync é preso à thread
# ---------------------------------------------------------------------------

class _Motor:
    """Fila de tarefas executadas sempre na mesma thread do navegador.

    O Chromium é aberto **sob demanda** e recriado quando o modo muda
    (headless <-> janela visível), porque o Playwright não troca isso em um
    browser já aberto. A thread é única porque o Playwright síncrono é preso
    à thread que o criou.
    """

    def __init__(self):
        self._fila = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()
        self._pronto = threading.Event()
        self._falha = ''
        self._contador_paginas = 0
        self._iniciado_em = 0.0
        self._pw = None
        self._browser = None
        self._contexto = None
        self._visivel = False
        self._modo_desejado = False
        self._aviso_modo = ''
        self._pagina_atual = None

    def ativo(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and self._pronto.is_set())

    def modo_atual(self) -> dict:
        """Modo em que o browser está de fato (pode diferir do config)."""
        return {'visivel': bool(self._visivel), 'headless': not bool(self._visivel),
                'aviso': self._aviso_modo}

    def _garantir_thread(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._pronto.clear()
            self._falha = ''
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name='chromium-art',
            )
            self._thread.start()

    # -- abertura e recriação do browser -----------------------------------

    def _abrir_browser(self, pw, visivel: bool):
        """Abre o Chromium no modo pedido; devolve ``(browser, headless)``.

        Para janela visível é preciso o Chromium completo. Se só existir o
        headless shell, cai para headless e registra o aviso — o app continua
        funcionando em vez de quebrar.
        """
        completo = _executavel_completo()
        shell = caminho_chromium()
        tentativas = []
        if visivel:
            if completo:
                tentativas.append((False, completo))
            tentativas.append((False, None))
            if shell:
                tentativas.append((False, shell))
            tentativas.append((True, None))
        else:
            tentativas.append((True, None))
            if shell:
                tentativas.append((True, shell))
            if completo and completo != shell:
                tentativas.append((True, completo))
        ultimo = None
        for headless, exe in tentativas:
            parametros = dict(headless=headless, args=ARGS_PADRAO)
            if exe:
                parametros['executable_path'] = exe
            try:
                return pw.chromium.launch(**parametros), headless
            except Exception as exc:  # noqa: BLE001 - tenta a próxima opção
                ultimo = exc
        raise RuntimeError('não foi possível abrir o Chromium: {}: {}'.format(
            type(ultimo).__name__ if ultimo is not None else '?',
            str(ultimo)[:250] if ultimo is not None else 'erro desconhecido',
        ))

    def _novo_contexto(self, browser, visivel: bool):
        contexto = browser.new_context(
            user_agent=UA,
            locale='pt-BR',
            viewport={'width': 1280, 'height': 900},
            java_script_enabled=True,
            ignore_https_errors=True,
        )
        # Headless corta imagens/áudio (menos banda, mais velocidade). Na
        # janela visível o usuário deve ver a página de verdade.
        if not visivel:
            contexto.route(
                re.compile(r'\.(png|jpe?g|gif|webp|svg|ico|woff2?|ttf|mp4|mp3|avi)(\?.*)?$', re.I),
                lambda rota: rota.abort(),
            )
        return contexto

    def _fechar_recursos(self) -> None:
        pagina, self._pagina_atual = self._pagina_atual, None
        if pagina is not None:
            try:
                pagina.close()
            except Exception:  # noqa: BLE001
                pass
        contexto, self._contexto = self._contexto, None
        if contexto is not None:
            try:
                contexto.close()
            except Exception:  # noqa: BLE001
                pass
        browser, self._browser = self._browser, None
        if browser is not None:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass

    def _garantir_modo(self, visivel: bool) -> None:
        """Recria o browser quando o modo pedido difere do modo atual."""
        if self._browser is not None and bool(self._visivel) == bool(visivel):
            return
        self._fechar_recursos()
        self._browser, headless_efetivo = self._abrir_browser(self._pw, bool(visivel))
        self._visivel = not bool(headless_efetivo)
        self._aviso_modo = (
            '' if self._visivel == bool(visivel)
            else 'Chromium completo indisponível: a janela visível caiu para headless.'
        )
        self._contexto = self._novo_contexto(self._browser, self._visivel)
        self._iniciado_em = time.time()

    @staticmethod
    def _importar_sync_playwright():
        """Importa o Playwright tolerando o vendor de outra versão do Python.

        O `data/vendor` é instalado pelo próprio Art e pode ter sido gerado com
        um Python diferente (o `greenlet` é binário). Se esse Playwright não
        carregar, o Art tenta o Playwright instalado no Python em execução,
        temporariamente tirando o `data/vendor` do `sys.path`.
        """
        try:
            from playwright.sync_api import sync_playwright
            return sync_playwright, ''
        except Exception as primeiro:  # noqa: BLE001
            aviso = '{}: {}'.format(type(primeiro).__name__, str(primeiro)[:200])
        removidos = []
        alvo = str(ferramentas.VENDOR)
        for item in list(sys.path):
            try:
                if item and Path(item).resolve() == Path(alvo).resolve():
                    removidos.append(item)
                    sys.path.remove(item)
            except (OSError, ValueError):
                continue
        for nome in list(sys.modules):
            if (nome == 'playwright' or nome.startswith('playwright.')
                    or nome == 'greenlet' or nome.startswith('greenlet.')):
                sys.modules.pop(nome, None)
        try:
            from playwright.sync_api import sync_playwright
            return sync_playwright, 'vendor incompatível ({}); usando o Playwright do sistema'.format(aviso)
        except Exception as segundo:  # noqa: BLE001
            for item in removidos:
                sys.path.append(item)
            raise RuntimeError(
                'playwright indisponível: vendor ({}) e sistema ({})'.format(
                    aviso, str(segundo)[:200]))

    def _loop(self) -> None:
        try:
            sync_playwright, aviso_playwright = self._importar_sync_playwright()
            self._aviso_playwright = aviso_playwright
        except Exception as exc:  # noqa: BLE001
            self._falha = 'playwright indisponível: {}'.format(exc)
            self._pronto.set()
            return

        os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(BROWSERS)
        try:
            with sync_playwright() as pw:
                self._pw = pw
                self._pronto.set()
                while True:
                    tarefa = self._fila.get()
                    if tarefa is None:
                        break
                    funcao, resposta, visivel = tarefa
                    try:
                        desejado = self._modo_desejado if visivel is None else bool(visivel)
                        self._modo_desejado = bool(desejado)
                        self._garantir_modo(self._modo_desejado)
                        resposta['valor'] = funcao()
                    except Exception as exc:  # noqa: BLE001
                        resposta['erro'] = '{}: {}'.format(type(exc).__name__, str(exc)[:300])
                    finally:
                        resposta['evento'].set()
        except Exception as exc:  # noqa: BLE001
            self._falha = '{}: {}'.format(type(exc).__name__, str(exc)[:300])
            self._pronto.set()
        finally:
            self._fechar_recursos()
            self._pw = None
            self._pronto.clear()

    def executar(self, funcao, timeout: float = 45.0, visivel=None):
        """Roda `funcao` na thread do navegador e devolve o valor.

        ``visivel`` força o modo (True = janela visível) e recria o browser se
        preciso; ``None`` mantém o modo atual.
        """
        self._garantir_thread()
        if not self._pronto.wait(timeout=30):
            raise RuntimeError('navegador não iniciou a tempo')
        if self._falha and not self.ativo():
            raise RuntimeError(self._falha)
        if visivel is not None:
            self._modo_desejado = bool(visivel)
        resposta = {'valor': None, 'erro': '', 'evento': threading.Event()}
        self._fila.put((funcao, resposta, visivel))
        if not resposta['evento'].wait(timeout=timeout):
            raise RuntimeError('navegador não respondeu em {}s'.format(timeout))
        if resposta['erro']:
            raise RuntimeError(resposta['erro'])
        return resposta['valor']

    def _fechar_pagina_atual(self) -> None:
        pagina, self._pagina_atual = self._pagina_atual, None
        if pagina is not None:
            try:
                pagina.close()
            except Exception:  # noqa: BLE001
                pass

    def _nova_pagina(self):
        self._contador_paginas += 1
        # Recicla o contexto de tempos em tempos: mantém a memória baixa.
        if self._contador_paginas > 120:
            self._contador_paginas = 0
            self._fechar_pagina_atual()
            try:
                self._contexto.close()
            except Exception:  # noqa: BLE001
                pass
            self._contexto = self._novo_contexto(self._browser, self._visivel)
        return self._contexto.new_page()

    # -- interação: screenshot -> OCR -> mouse / DOM -----------------------

    @staticmethod
    def _esperar_rede(pagina, timeout_ms: int) -> None:
        try:
            pagina.wait_for_load_state('networkidle', timeout=min(6000, max(1500, timeout_ms)))
        except Exception:  # noqa: BLE001 - muitos sites nunca ficam idle
            pass
        try:
            pagina.wait_for_timeout(300)
        except Exception:  # noqa: BLE001
            pass

    def _capturar_quadro(self, pagina, url: str, rotulo: str, quadros: list,
                         capturar: bool):
        if not capturar:
            return None
        quadro = _capturar(pagina, url, rotulo)
        if quadro:
            quadros.append(quadro)
        return quadro

    def _clicar_texto(self, pagina, acao: dict, timeout_ms: int) -> dict:
        """Screenshot -> OCR -> clique em coordenadas CSS; fallback DOM."""
        texto = str(acao.get('texto') or acao.get('text') or '').strip()
        try:
            indice = max(0, int(acao.get('indice') or 0))
        except (TypeError, ValueError):
            indice = 0
        usar_ocr = acao.get('usar_ocr', True)
        resultado = {'acao': 'clicar_texto', 'ok': False, 'detalhe': '',
                     'ocr': False, 'alvo': texto, 'indice': indice}
        if not texto:
            resultado['detalhe'] = 'texto vazio'
            return resultado

        motivo_ocr = ''
        if usar_ocr:
            try:
                from backend import ocr_visao
                png = pagina.screenshot(type='png')
                achado = ocr_visao.encontrar_texto(png, texto)
                resultado['ocr'] = bool(achado.get('ok'))
                if achado.get('ok'):
                    viewport = _viewport(pagina)
                    largura = int(achado.get('largura') or 0) or viewport['width']
                    altura = int(achado.get('altura') or 0) or viewport['height']
                    centro = achado.get('centro') or [0, 0]
                    x = float(centro[0]) * (viewport['width'] / float(largura or 1))
                    y = float(centro[1]) * (viewport['height'] / float(altura or 1))
                    pagina.mouse.click(x, y, button=str(acao.get('botao') or 'left'))
                    self._esperar_rede(pagina, timeout_ms)
                    resultado.update({
                        'ok': True,
                        'x': round(x, 1), 'y': round(y, 1),
                        'confianca': achado.get('confianca'),
                        'texto_encontrado': achado.get('texto_encontrado'),
                        'detalhe': 'OCR clicou em "{}" ({:.0f}, {:.0f})'.format(
                            achado.get('texto_encontrado') or texto, x, y),
                    })
                    return resultado
                motivo_ocr = achado.get('erro') or 'OCR não encontrou o texto'
            except Exception as exc:  # noqa: BLE001 - fallback DOM cobre
                motivo_ocr = '{}: {}'.format(type(exc).__name__, str(exc)[:200])

        # Fallback DOM: localiza pelo texto visível e clica no centro.
        try:
            localizador = pagina.get_by_text(texto, exact=False)
            alvo = localizador.nth(indice) if indice else localizador.first
            caixa = alvo.bounding_box()
            if caixa and caixa.get('width') and caixa.get('height'):
                x = float(caixa['x']) + float(caixa['width']) / 2.0
                y = float(caixa['y']) + float(caixa['height']) / 2.0
                pagina.mouse.click(x, y)
                detalhe = 'DOM clicou em ({:.0f}, {:.0f})'.format(x, y)
            else:
                alvo.click(timeout=min(5000, timeout_ms))
                detalhe = 'DOM clicou no elemento'
            self._esperar_rede(pagina, timeout_ms)
            resultado.update({'ok': True, 'detalhe': detalhe, 'fallback_dom': True,
                              'motivo_ocr': motivo_ocr})
        except Exception as exc:  # noqa: BLE001
            resultado.update({
                'ok': False,
                'detalhe': 'OCR e DOM falharam: {}: {}'.format(
                    type(exc).__name__, str(exc)[:180]),
                'motivo_ocr': motivo_ocr,
            })
        return resultado

    def _executar_acao(self, pagina, acao: dict, timeout_ms: int, capturar: bool,
                       quadros: list) -> dict:
        tipo = str(acao.get('tipo') or acao.get('type') or '').strip().lower()
        resultado = {'acao': tipo or '?', 'ok': False, 'detalhe': '', 'ocr': False}
        try:
            if tipo == 'abrir':
                destino = str(acao.get('url') or '').strip()
                if not destino:
                    raise ValueError('url vazia')
                pagina.goto(destino, wait_until='domcontentloaded', timeout=timeout_ms)
                self._esperar_rede(pagina, timeout_ms)
                resultado.update({'ok': True, 'detalhe': 'abriu ' + destino})
            elif tipo == 'clicar_texto':
                resultado = self._clicar_texto(pagina, acao, timeout_ms)
            elif tipo == 'clicar':
                x = float(acao.get('x') or 0)
                y = float(acao.get('y') or 0)
                pagina.mouse.click(x, y, button=str(acao.get('botao') or 'left'))
                resultado.update({'ok': True, 'x': x, 'y': y,
                                  'detalhe': 'clique em ({:.0f}, {:.0f})'.format(x, y)})
            elif tipo == 'digitar':
                texto = str(acao.get('texto') or acao.get('text') or '')
                seletor = acao.get('seletor') or acao.get('campo')
                if seletor:
                    pagina.fill(str(seletor), texto, timeout=timeout_ms)
                else:
                    pagina.keyboard.type(texto, delay=int(acao.get('atraso_ms') or 25))
                if acao.get('enter'):
                    pagina.keyboard.press('Enter')
                    self._esperar_rede(pagina, timeout_ms)
                resultado.update({'ok': True,
                                  'detalhe': 'digitou {} caractere(s)'.format(len(texto))})
            elif tipo == 'rolar':
                vezes = max(1, int(acao.get('vezes') or 1))
                delta = int(acao.get('pixels') or 700) * vezes
                pagina.mouse.wheel(0, delta)
                pagina.wait_for_timeout(350)
                resultado.update({'ok': True, 'detalhe': 'rolou {} px'.format(delta)})
            elif tipo == 'esperar':
                segundos = float(acao.get('segundos') or 1)
                pagina.wait_for_timeout(int(max(0.0, min(segundos, 30)) * 1000))
                resultado.update({'ok': True, 'detalhe': 'esperou {:.1f}s'.format(segundos)})
            elif tipo == 'ler':
                try:
                    texto_pagina = pagina.inner_text('body') or ''
                except Exception:  # noqa: BLE001
                    texto_pagina = ''
                resultado.update({'ok': bool(texto_pagina), 'chars': len(texto_pagina),
                                  'detalhe': texto_pagina[:4000]})
            else:
                resultado['detalhe'] = 'ação desconhecida: {}'.format(tipo)
        except Exception as exc:  # noqa: BLE001 - cada ação falha isolada
            resultado.update({'ok': False, 'detalhe': '{}: {}'.format(
                type(exc).__name__, str(exc)[:220])})
        if capturar and tipo != 'ler':
            try:
                url_agora = pagina.url
            except Exception:  # noqa: BLE001
                url_agora = ''
            quadro = self._capturar_quadro(pagina, url_agora, 'depois de ' + (tipo or 'ação'),
                                           quadros, True)
            if quadro:
                resultado['captura'] = quadro
        return resultado

    def _executar_acoes(self, url: str, acoes: list, timeout_ms: int,
                        capturar: bool) -> dict:
        quadros, resultados, erros = [], [], []
        pagina = self._pagina_atual
        if pagina is not None and pagina.is_closed():
            self._pagina_atual = pagina = None
        if pagina is None:
            pagina = self._nova_pagina()
            self._pagina_atual = pagina
        try:
            pagina.set_default_timeout(timeout_ms)
        except Exception:  # noqa: BLE001
            pass
        if url:
            try:
                pagina.goto(url, wait_until='domcontentloaded', timeout=timeout_ms)
                self._esperar_rede(pagina, timeout_ms)
                self._capturar_quadro(pagina, url, 'abriu a página', quadros, capturar)
            except Exception as exc:  # noqa: BLE001
                erros.append('abrir: {}: {}'.format(type(exc).__name__, str(exc)[:200]))
        for acao in acoes or []:
            if not isinstance(acao, dict):
                continue
            resultado = self._executar_acao(pagina, acao, timeout_ms, capturar, quadros)
            resultados.append(resultado)
            if not resultado.get('ok'):
                erros.append('{}: {}'.format(resultado.get('acao'),
                                             str(resultado.get('detalhe'))[:200]))
        try:
            html_texto = pagina.content()
        except Exception:  # noqa: BLE001
            html_texto = ''
        try:
            url_atual = pagina.url or url
        except Exception:  # noqa: BLE001
            url_atual = url
        abriu_ok = bool(html_texto) and not any(e.startswith('abrir:') for e in erros)
        return {
            'ok': bool(abriu_ok),
            'url': url_atual or '',
            'html': html_texto or '',
            'capturas': quadros,
            'acoes': resultados,
            'erros': erros,
            'headless': not bool(self._visivel),
            'visivel': bool(self._visivel),
            'aviso_modo': self._aviso_modo,
        }

    def interagir(self, url=None, acoes=None, timeout_ms: int = 30000,
                  visivel=None, capturar: bool = True) -> dict:
        """Abre/interage/ler em uma página, mantendo-a aberta para capturas."""

        def tarefa():
            return self._executar_acoes(str(url or ''), list(acoes or []),
                                        int(timeout_ms), bool(capturar))

        return self.executar(tarefa, timeout=(timeout_ms / 1000.0) + 45,
                             visivel=visivel)

    def capturar_atual(self) -> dict:
        """Screenshot do estado atual (a página de `interagir` fica aberta)."""

        def tarefa():
            pagina = self._pagina_atual
            if pagina is None or pagina.is_closed():
                return {'ok': False, 'quadro': None, 'url': '',
                        'erro': 'nenhuma página aberta'}
            try:
                url = pagina.url or ''
            except Exception:  # noqa: BLE001
                url = ''
            quadro = _capturar(pagina, url, 'captura manual')
            return {'ok': bool(quadro), 'quadro': quadro, 'url': url,
                    'erro': '' if quadro else 'não foi possível capturar'}

        return self.executar(tarefa, timeout=30)

    def fechar_pagina(self) -> dict:
        """Fecha a página visível mantida aberta (o browser continua vivo)."""

        def tarefa():
            pagina = self._pagina_atual
            self._pagina_atual = None
            fechado = False
            if pagina is not None:
                try:
                    pagina.close()
                    fechado = True
                except Exception:  # noqa: BLE001
                    pass
            return {'ok': True, 'fechado': fechado}

        try:
            return self.executar(tarefa, timeout=20)
        except Exception as exc:  # noqa: BLE001
            return {'ok': False, 'fechado': False, 'erro': str(exc)[:250]}


    def html(self, url: str, timeout_ms: int = 20000, esperar_rede: bool = True,
             espera_extra_ms: int = 0, seletor=None, capturar: bool = False,
             rotulo: str = '') -> dict:
        """Abre `url` e devolve o HTML renderizado e, opcionalmente, quadros.

        Os quadros são screenshots reais do Chromium (mesmo em headless) e
        servem para mostrar na interface o que o navegador está fazendo.
        """
        quadros = []

        def tarefa():
            pagina = self._nova_pagina()
            try:
                pagina.set_default_timeout(timeout_ms)
                pagina.goto(url, wait_until='domcontentloaded', timeout=timeout_ms)
                if capturar:
                    quadro = _capturar(pagina, url, rotulo or 'abriu a página')
                    if quadro:
                        quadros.append(quadro)
                if esperar_rede:
                    try:
                        pagina.wait_for_load_state('networkidle', timeout=min(6000, timeout_ms))
                    except Exception:  # noqa: BLE001 - muitos sites nunca ficam idle
                        pass
                if seletor:
                    try:
                        pagina.wait_for_selector(seletor, timeout=min(8000, timeout_ms))
                    except Exception:  # noqa: BLE001
                        pass
                if espera_extra_ms:
                    pagina.wait_for_timeout(espera_extra_ms)
                if capturar:
                    quadro = _capturar(pagina, url, rotulo or 'conteúdo carregado')
                    if quadro:
                        quadros.append(quadro)
                return pagina.content()
            finally:
                try:
                    pagina.close()
                except Exception:  # noqa: BLE001
                    pass

        html_texto = self.executar(tarefa, timeout=(timeout_ms / 1000.0) + 25)
        return {'html': html_texto or '', 'quadros': quadros}

    def links(self, url: str, timeout_ms: int = 20000) -> list:
        """Devolve [(texto, href)] de todos os links visíveis da página."""

        def tarefa():
            pagina = self._nova_pagina()
            try:
                pagina.set_default_timeout(timeout_ms)
                pagina.goto(url, wait_until='domcontentloaded', timeout=timeout_ms)
                try:
                    pagina.wait_for_load_state('networkidle', timeout=min(6000, timeout_ms))
                except Exception:  # noqa: BLE001
                    pass
                return pagina.eval_on_selector_all(
                    'a[href]',
                    'nos => nos.map(n => [((n.innerText||n.textContent||"").trim()), n.href])',
                )
            finally:
                try:
                    pagina.close()
                except Exception:  # noqa: BLE001
                    pass

        return self.executar(tarefa, timeout=(timeout_ms / 1000.0) + 25)

    def fechar(self) -> None:
        thread = self._thread
        if thread and thread.is_alive():
            self._fila.put(None)
            thread.join(timeout=5)


_motor = _Motor()


# ---------------------------------------------------------------------------
# API pública usada pela pesquisa
# ---------------------------------------------------------------------------

def renderizar(url: str, timeout: int = 25, esperar_rede: bool = True) -> str:
    """HTML renderizado da URL. Levanta exceção se o navegador não estiver pronto."""
    if not pronto():
        raise RuntimeError('Chromium próprio não instalado (use a aba Ferramentas).')
    return _motor.html(url, timeout_ms=int(timeout * 1000), esperar_rede=esperar_rede)['html']


def renderizar_com_captura(url: str, timeout: int = 25, esperar_rede: bool = True,
                           rotulo: str = '') -> dict:
    """Como `renderizar`, mas devolve também os quadros capturados.

    Retorno: ``{'html': str, 'quadros': [{'id', 'url', 'rotulo', 'quando'}]}``.
    """
    if not pronto():
        raise RuntimeError('Chromium próprio não instalado (use a aba Ferramentas).')
    return _motor.html(
        url, timeout_ms=int(timeout * 1000), esperar_rede=esperar_rede,
        capturar=True, rotulo=rotulo,
    )


def links(url: str, timeout: int = 25) -> list:
    if not pronto():
        raise RuntimeError('Chromium próprio não instalado (use a aba Ferramentas).')
    return _motor.links(url, timeout_ms=int(timeout * 1000))


def interagir(url=None, acoes=None, timeout: int = 30, visivel=None,
              capturar: bool = True) -> dict:
    """Abre uma página e executa ações de mouse/teclado (com OCR de apoio).

    ``acoes``: lista de dicionários com ``tipo``:

    * ``{'tipo': 'abrir', 'url': 'https://...'}``
    * ``{'tipo': 'clicar_texto', 'texto': 'Aceitar todos', 'indice': 0,
      'usar_ocr': True}`` — screenshot -> OCR -> clique em coordenadas CSS;
      se o OCR falhar, cai para o DOM (``get_by_text`` + ``bbox``);
    * ``{'tipo': 'clicar', 'x': 100, 'y': 200}``
    * ``{'tipo': 'digitar', 'texto': '...', 'enter': True}``
    * ``{'tipo': 'rolar', 'vezes': 3}``
    * ``{'tipo': 'esperar', 'segundos': 1.5}``
    * ``{'tipo': 'ler'}``

    ``visivel=None`` usa ``modo_execucao()``; ``True``/``False`` força o modo
    (o browser é recriado se o modo mudar). A página fica aberta depois, para
    ``capturar_atual()``; feche com ``fechar_visivel()``.

    Retorno: ``{'ok', 'url', 'html', 'capturas', 'acoes', 'erros',
    'headless', 'visivel', 'aviso_modo'}``.
    """
    modo = modo_execucao()
    if visivel is None:
        visivel = modo['visivel']
    if not pronto():
        return {
            'ok': False, 'url': str(url or ''), 'html': '', 'capturas': [],
            'acoes': [], 'headless': not bool(visivel), 'visivel': bool(visivel),
            'erros': ['Chromium próprio não instalado (use a aba Ferramentas).'],
        }
    try:
        dados = _motor.interagir(url=url, acoes=acoes, timeout_ms=int(timeout * 1000),
                                 visivel=bool(visivel), capturar=bool(capturar))
    except Exception as exc:  # noqa: BLE001 - interação nunca derruba o chamador
        return {
            'ok': False, 'url': str(url or ''), 'html': '', 'capturas': [],
            'acoes': [], 'headless': not bool(visivel), 'visivel': bool(visivel),
            'erros': ['{}: {}'.format(type(exc).__name__, str(exc)[:300])],
        }
    if not isinstance(dados, dict):
        dados = {'ok': False, 'erros': ['resposta inesperada do navegador']}
    dados.setdefault('url', str(url or ''))
    dados.setdefault('html', '')
    dados.setdefault('capturas', [])
    dados.setdefault('acoes', [])
    dados.setdefault('erros', [])
    dados.setdefault('headless', not bool(visivel))
    return dados


def capturar_atual() -> dict:
    """Screenshot do estado atual do navegador -> quadro em memória.

    Retorno: ``{'ok', 'quadro', 'url', 'erro'}`` (``quadro`` é o mesmo bloco de
    `_guardar_captura`, usável em ``/api/navegador/captura/<id>``).
    """
    if not pronto():
        return {'ok': False, 'quadro': None, 'url': '',
                'erro': 'Chromium próprio não instalado (use a aba Ferramentas).'}
    try:
        return _motor.capturar_atual()
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'quadro': None, 'url': '',
                'erro': '{}: {}'.format(type(exc).__name__, str(exc)[:300])}


def fechar_visivel() -> dict:
    """Fecha a página aberta pela interação (a janela do Chromium pode ficar)."""
    try:
        return _motor.fechar_pagina()
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'fechado': False, 'erro': str(exc)[:300]}


def fechar() -> None:
    """Encerra o navegador (chamado no shutdown)."""
    try:
        _motor.fechar()
    except Exception:  # noqa: BLE001
        pass


def limpar() -> dict:
    """Apaga a cópia privada do Chromium (e libera espaço)."""
    fechar()
    removido = 0.0
    if BROWSERS.exists():
        removido = _tamanho_mb(BROWSERS)
        shutil.rmtree(BROWSERS, ignore_errors=True)
    return {'ok': True, 'liberado_mb': removido, 'info': info()}
