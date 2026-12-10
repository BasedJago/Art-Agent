# -*- coding: utf-8 -*-
"""Python sandbox do Art: um `.venv` dentro de `data/`.

Regra: o Art não instala nada no Python do sistema. Quando precisa de um
interpretador para instalar bibliotecas ou programas, ele usa **`data/.venv`**:

* rodando do código-fonte, o `.venv` é criado com o Python atual (rápido);
* no `.exe` (congelado, sem Python na máquina), o Art baixa uma cópia
  portátil do CPython 3.13 (python-build-standalone), extrai em
  `data/.venv/base` e cria o `.venv` a partir dela — tudo dentro de `data/`.

A partir daí `pip install` e o download do Chromium usam o Python do `.venv`,
e o `site-packages` dele entra no `sys.path` do programa para as APIs
conseguirem importar o que foi instalado.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from backend import paths

_LOCK = threading.Lock()
_REPO_PYTHON = 'astral-sh/python-build-standalone'
# Fallback fixo (hardcoded no backend) caso a API do GitHub não responda.
_URL_PYTHON_FALLBACK = (
    'https://github.com/astral-sh/python-build-standalone/releases/download/'
    '20261208/cpython-3.13.18+20261208-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'
)
_CACHE = paths.cache_dir() / 'python'
_estado = {
    'em_curso': False,
    'ultimo_erro': '',
    'ultima_vez': 0.0,
    'origem': '',
}
_TIMEOUT_DOWNLOAD = 900
_TIMEOUT_VENV = 300
_TIMEOUT_PIP = 1800


# ---------------------------------------------------------------------------
# Caminhos
# ---------------------------------------------------------------------------

def venv_dir() -> Path:
    return paths.data_dir() / '.venv'


def base_dir() -> Path:
    """Interpretador portátil usado como base do .venv (só no .exe)."""
    return venv_dir() / 'base'


def python_path() -> Path | None:
    candidato = venv_dir() / 'Scripts' / 'python.exe'
    return candidato if candidato.is_file() else None


def site_packages() -> Path | None:
    candidato = venv_dir() / 'Lib' / 'site-packages'
    return candidato if candidato.is_dir() else None


def pronto() -> bool:
    return python_path() is not None


def ativar_no_path() -> bool:
    """Coloca o site-packages do sandbox no sys.path (idempotente)."""
    pasta = site_packages()
    if not pasta:
        return False
    alvo = str(pasta)
    if alvo not in sys.path:
        sys.path.insert(0, alvo)
    return True


# ---------------------------------------------------------------------------
# Estado para a interface
# ---------------------------------------------------------------------------

def _tamanho_mb(caminho: Path) -> float:
    if not caminho.exists():
        return 0.0
    total = 0
    try:
        for item in caminho.rglob('*'):
            try:
                if item.is_file():
                    total += item.stat().st_size
            except OSError:
                continue
    except OSError:
        return 0.0
    return round(total / (1024 * 1024), 1)


def _versao_python(caminho: Path) -> str:
    try:
        proc = subprocess.run(
            [str(caminho), '-c', 'import sys; print(sys.version.split()[0])'],
            capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        return (proc.stdout or '').strip() if proc.returncode == 0 else ''
    except Exception:  # noqa: BLE001
        return ''


def _pip_ok(caminho: Path) -> bool:
    try:
        proc = subprocess.run(
            [str(caminho), '-m', 'pip', '--version'],
            capture_output=True, text=True, timeout=60,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        return proc.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def estado() -> dict:
    """Retrato do sandbox para a interface (rápido: não baixa nada)."""
    py = python_path()
    base = base_dir() / 'python.exe'
    return {
        'pronto': bool(py),
        'venv': str(venv_dir()),
        'python': str(py) if py else '',
        'versao': _versao_python(py) if py else '',
        'pip': _pip_ok(py) if py else False,
        'site_packages': str(site_packages()) if site_packages() else '',
        'base_portatil': base.is_file(),
        'base': str(base_dir()),
        'tamanho_mb': _tamanho_mb(venv_dir()),
        'em_curso': _estado['em_curso'],
        'origem': _estado['origem'],
        'erro': _estado['ultimo_erro'],
        'congelado': bool(getattr(sys, 'frozen', False)),
    }


# ---------------------------------------------------------------------------
# Criação do .venv
# ---------------------------------------------------------------------------

def _executar(cmd, timeout, cwd=None):
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    return proc


def _criar_venv_com(base_python: Path) -> dict:
    """Cria `data/.venv` usando o interpretador base e garante o pip dentro."""
    destino = venv_dir()
    destino.mkdir(parents=True, exist_ok=True)
    try:
        proc = _executar([str(base_python), '-m', 'venv', str(destino)], _TIMEOUT_VENV)
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': 'não foi possível criar o .venv: {}'.format(e)}
    if proc.returncode != 0:
        return {'ok': False,
                'erro': 'o venv falhou: {}'.format((proc.stderr or proc.stdout or '').strip()[:400])}
    if not python_path():
        return {'ok': False, 'erro': 'o .venv foi criado, mas o python.exe não apareceu.'}

    # O pip TEM de existir desde o primeiro uso do sandbox.
    if not _pip_ok(python_path()):
        for tentativa in (1, 2):
            try:
                _executar([str(python_path()), '-m', 'ensurepip', '--upgrade'],
                          _TIMEOUT_VENV)
            except Exception:  # noqa: BLE001
                pass
            if _pip_ok(python_path()):
                break
            if tentativa == 1:
                # Última alternativa: ensurepip pelo interpretador base.
                try:
                    _executar([str(base_python), '-m', 'ensurepip', '--upgrade'],
                              _TIMEOUT_VENV)
                except Exception:  # noqa: BLE001
                    pass
    if not _pip_ok(python_path()):
        return {'ok': False,
                'erro': 'o .venv foi criado, mas o pip não pôde ser instalado nele.'}
    return {'ok': True, 'pip': True}


# ---------------------------------------------------------------------------
# Download do Python portátil (necessário no .exe sem Python na máquina)
# ---------------------------------------------------------------------------

def _escolher_asset(assets: list) -> dict | None:
    """Escolhe o CPython 3.13 x86_64 install_only (prefere o "stripped")."""
    candidatos = []
    for asset in assets or []:
        nome = str(asset.get('name') or '')
        if not nome.endswith('.tar.gz'):
            continue
        if 'x86_64-pc-windows-msvc' not in nome:
            continue
        if 'install_only' not in nome:
            continue
        if not re.search(r'cpython-3\.13\.', nome):
            continue
        if 'freethreaded' in nome:
            continue
        if 'debug' in nome:
            continue
        prioridade = 0 if 'stripped' in nome else 1
        candidatos.append((prioridade, nome, asset))
    if not candidatos:
        return None
    candidatos.sort(key=lambda item: item[0])
    return candidatos[0][2]


def _url_python_portatil() -> dict:
    """Consulta a release mais nova do python-build-standalone no GitHub.

    Se a API falhar, usa a URL fixa acima (hardcoded no backend) — a criação do
    sandbox não depende de configuração, prompt ou decisão da IA.
    """
    try:
        api = 'https://api.github.com/repos/{}/releases/latest'.format(_REPO_PYTHON)
        req = urllib.request.Request(
            api, headers={'User-Agent': 'ArtAgent', 'Accept': 'application/vnd.github+json'})
        with urllib.request.urlopen(req, timeout=60) as resposta:
            dados = json.loads(resposta.read().decode('utf-8', 'replace'))
        asset = _escolher_asset(dados.get('assets') or [])
        if asset:
            return {'url': asset['browser_download_url'], 'nome': asset['name'],
                    'bytes': int(asset.get('size') or 0)}
    except Exception:  # noqa: BLE001 - cai no fallback fixo
        pass
    nome = _URL_PYTHON_FALLBACK.rsplit('/', 1)[-1]
    return {'url': _URL_PYTHON_FALLBACK, 'nome': nome, 'bytes': 0}


def _baixar(url: str, destino: Path, ao_progresso=None) -> dict:
    destino.parent.mkdir(parents=True, exist_ok=True)
    parcial = destino.with_suffix(destino.suffix + '.part')
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'ArtAgent'})
        with urllib.request.urlopen(req, timeout=120) as resposta, parcial.open('wb') as saida:
            total = int(resposta.headers.get('Content-Length') or 0)
            baixado = 0
            while True:
                bloco = resposta.read(1024 * 128)
                if not bloco:
                    break
                saida.write(bloco)
                baixado += len(bloco)
                if ao_progresso and total:
                    try:
                        ao_progresso({'baixado': baixado, 'total': total})
                    except Exception:  # noqa: BLE001
                        pass
        os.replace(parcial, destino)
        return {'ok': True, 'caminho': str(destino), 'bytes': destino.stat().st_size}
    except Exception as e:  # noqa: BLE001
        try:
            parcial.unlink(missing_ok=True)
        except OSError:
            pass
        return {'ok': False, 'erro': 'download do Python falhou: {}'.format(e)}


def _extrair_python(arquivo: Path) -> dict:
    """Extrai o tar.gz do python-build-standalone em `data/.venv/base`."""
    base = base_dir()
    tmp = Path(tempfile.mkdtemp(prefix='art_py_', dir=str(paths.cache_dir())))
    try:
        try:
            with tarfile.open(arquivo, 'r:gz') as tar:
                tar.extractall(tmp)
        except Exception as e:  # noqa: BLE001
            return {'ok': False, 'erro': 'não foi possível extrair o Python: {}'.format(e)}
        raiz = tmp / 'python' if (tmp / 'python').is_dir() else tmp
        if not (raiz / 'python.exe').is_file():
            # Às vezes o arquivo tem uma pasta intermediária a mais.
            achados = list(raiz.glob('*/python.exe')) + list(raiz.glob('*/*/python.exe'))
            if achados:
                raiz = achados[0].parent
        if not (raiz / 'python.exe').is_file():
            return {'ok': False, 'erro': 'o pacote baixado não contém python.exe.'}
        if base.exists():
            shutil.rmtree(base, ignore_errors=True)
        base.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(raiz), str(base))
        return {'ok': True, 'base': str(base)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _garantir_base_portatil(ao_progresso=None) -> dict:
    base_py = base_dir() / 'python.exe'
    if base_py.is_file():
        return {'ok': True, 'origem': 'base_existente'}
    _CACHE.mkdir(parents=True, exist_ok=True)
    # Aproveita um arquivo já baixado antes (cache).
    cacheado = sorted(_CACHE.glob('cpython-3.13*x86_64*install_only*.tar.gz'))
    if cacheado:
        extraido = _extrair_python(cacheado[-1])
        if extraido.get('ok'):
            return {'ok': True, 'origem': 'cache'}
    try:
        info = _url_python_portatil()
    except Exception as e:  # noqa: BLE001
        return {'ok': False,
                'erro': 'não foi possível localizar o Python portátil (sem internet?): {}'.format(e)}
    destino = _CACHE / info['nome']
    if not destino.is_file():
        baixado = _baixar(info['url'], destino, ao_progresso=ao_progresso)
        if not baixado.get('ok'):
            return baixado
    extraido = _extrair_python(destino)
    if not extraido.get('ok'):
        return extraido
    return {'ok': True, 'origem': 'download'}


# ---------------------------------------------------------------------------
# Entrada principal
# ---------------------------------------------------------------------------

def garantir(ao_progresso=None, forcar_base_portatil: bool = False) -> dict:
    """Garante `data/.venv` funcionando. Nunca levanta.

    Rodando do código-fonte, cria o venv com o Python atual; no executável
    congelado, baixa o Python portátil na primeira vez. É seguro chamar em
    qualquer thread: só uma criação acontece por vez.
    """
    if pronto() and not forcar_base_portatil:
        ativar_no_path()
        return {'ok': True, 'estado': estado(), 'recem_criado': False}
    with _LOCK:
        if pronto() and not forcar_base_portatil:
            ativar_no_path()
            return {'ok': True, 'estado': estado(), 'recem_criado': False}
        _estado['em_curso'] = True
        _estado['ultimo_erro'] = ''
        _estado['origem'] = ''
        try:
            congelado = bool(getattr(sys, 'frozen', False))
            if not congelado and getattr(sys, 'executable', ''):
                resultado = _criar_venv_com(Path(sys.executable))
                if resultado.get('ok'):
                    _estado['origem'] = 'python do sistema (código-fonte)'
            else:
                base = _garantir_base_portatil(ao_progresso=ao_progresso)
                if not base.get('ok'):
                    _estado['ultimo_erro'] = base.get('erro') or 'falha ao preparar o Python portátil.'
                    return {'ok': False, 'erro': _estado['ultimo_erro'], 'estado': estado()}
                _estado['origem'] = 'python portátil ({})'.format(base.get('origem') or 'download')
                resultado = _criar_venv_com(base_dir() / 'python.exe')
            if not resultado.get('ok'):
                _estado['ultimo_erro'] = resultado.get('erro') or 'falha ao criar o .venv.'
                return {'ok': False, 'erro': _estado['ultimo_erro'], 'estado': estado()}
            ativar_no_path()
            _estado['ultima_vez'] = time.time()
            return {'ok': True, 'estado': estado(), 'recem_criado': True}
        except Exception as e:  # noqa: BLE001
            _estado['ultimo_erro'] = '{}: {}'.format(type(e).__name__, str(e)[:300])
            return {'ok': False, 'erro': _estado['ultimo_erro'], 'estado': estado()}
        finally:
            _estado['em_curso'] = False


def pip_instalar(pacotes, ao_progresso=None) -> dict:
    """Instala pacotes dentro do .venv (nunca no Python do sistema)."""
    preparo = garantir()
    if not preparo.get('ok'):
        return {'ok': False, 'erro': preparo.get('erro') or 'sandbox indisponível'}
    if isinstance(pacotes, str):
        pacotes = [pacotes]
    cmd = [str(python_path()), '-m', 'pip', 'install', '--upgrade', '--no-input',
           '--disable-pip-version-check'] + [str(p) for p in pacotes]
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding='utf-8', errors='replace',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        linhas = []
        assert proc.stdout is not None
        for linha in proc.stdout:
            limpa = linha.rstrip()
            if limpa:
                linhas.append(limpa)
                if ao_progresso:
                    try:
                        ao_progresso(limpa[:200])
                    except Exception:  # noqa: BLE001
                        pass
        codigo = proc.wait(timeout=_TIMEOUT_PIP)
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': 'pip falhou: {}'.format(e)}
    ativar_no_path()
    try:
        import importlib
        importlib.invalidate_caches()
    except Exception:  # noqa: BLE001
        pass
    if codigo != 0:
        return {'ok': False, 'codigo': codigo,
                'erro': 'pip terminou com código {}: {}'.format(codigo, ' | '.join(linhas[-4:])[:500]),
                'saida': '\n'.join(linhas[-40:])}
    return {'ok': True, 'saida': '\n'.join(linhas[-40:])}


def executar(cmd: list, timeout: int = 1800, cwd: str = '', env_extra: dict = None) -> dict:
    """Roda um comando usando o ambiente do .venv (ex.: instalar Chromium)."""
    preparo = garantir()
    if not preparo.get('ok'):
        return {'ok': False, 'erro': preparo.get('erro') or 'sandbox indisponível'}
    ambiente = dict(os.environ)
    ambiente.update({str(k): str(v) for k, v in (env_extra or {}).items()})
    ambiente['VIRTUAL_ENV'] = str(venv_dir())
    ambiente['PATH'] = str(venv_dir() / 'Scripts') + os.pathsep + ambiente.get('PATH', '')
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout,
                              cwd=cwd or None, env=ambiente,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': str(e)[:400]}
    return {'ok': proc.returncode == 0, 'codigo': proc.returncode,
            'saida': (proc.stdout or '')[-3000:], 'erro_saida': (proc.stderr or '')[-2000:]}


def limpar() -> dict:
    """Apaga o .venv (e o Python portátil que estiver dentro dele)."""
    liberado = _tamanho_mb(venv_dir())
    try:
        if venv_dir().exists():
            for item in venv_dir().iterdir():
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
            try:
                venv_dir().rmdir()
            except OSError:
                pass
        # Remove o site-packages do sys.path atual.
        global _estado
        _estado['ultimo_erro'] = ''
        _estado['origem'] = ''
        return {'ok': True, 'liberado_mb': liberado, 'estado': estado()}
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': str(e)[:300], 'estado': estado()}


def testar() -> dict:
    """Autoteste: garante o sandbox e confere python/pip."""
    preparo = garantir()
    if not preparo.get('ok'):
        return {'ok': False, 'erro': preparo.get('erro'), 'estado': estado()}
    py = python_path()
    return {
        'ok': bool(py and _pip_ok(py)),
        'versoes': {'sandbox': _versao_python(py) if py else '',
                    'programa': sys.version.split()[0]},
        'estado': estado(),
        'origem': _estado['origem'],
    }
