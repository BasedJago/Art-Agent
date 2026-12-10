"""Caminhos do Art e preparação da pasta `data`.

Regra do projeto: **código fica em `backend/`, conteúdo fica em `data/`.**

Tudo que o Art cria ou personaliza (APIs, skills, prompts, memórias, bibliotecas
instaladas, Chromium) vive em `data/`. A pasta preferida é ao lado do programa;
se esse lugar não puder ser escrito (por exemplo, o executável instalado em
`C:\\Program Files`), o Art cai automaticamente para
`%LOCALAPPDATA%\\ArtAgent\\data`, que é sempre gravável pelo seu usuário.
`ART_AGENT_DATA` continua tendo prioridade sobre tudo.

Quando alguma dessas pastas não existe, ela é criada no primeiro uso. No modo
empacotado (PyInstaller), apenas os recursos nativos do programa (APIs nativas,
ícone e textos) são materializados ali — skills, memórias e `.venv` nascem
vazios e são criados pelo próprio Art.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
_caminho_dados_cache: Path | None = None


def _testar_escrita(pasta: Path) -> bool:
    """Diz se dá para criar e escrever um arquivo de teste em `pasta`."""
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        teste = pasta / '.art_teste_escrita.tmp'
        teste.write_text('ok', encoding='utf-8')
        teste.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _pasta_local_usuario() -> Path:
    """Pasta gravável do usuário, usada quando o programa está em local protegido."""
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
    if not base:
        base = str(Path.home() / 'AppData' / 'Local')
    return Path(base) / 'ArtAgent' / 'data'


def app_data_dir() -> Path:
    """Pasta `data` do programa congelado (ao lado do exe quando possível).

    Instalações em `C:\\Program Files` (ou qualquer pasta sem permissão de
    escrita) usam `%LOCALAPPDATA%\\ArtAgent\\data` automaticamente, para o
    programa funcionar mesmo sem privilégios de administrador.
    """
    global _caminho_dados_cache
    if not getattr(sys, 'frozen', False):
        return RAIZ / 'data'
    if _caminho_dados_cache is not None:
        return _caminho_dados_cache
    ao_lado = Path(sys.executable).resolve().parent / 'data'
    if _testar_escrita(ao_lado):
        _caminho_dados_cache = ao_lado
        return ao_lado
    alternativo = _pasta_local_usuario()
    try:
        alternativo.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    _caminho_dados_cache = alternativo
    return alternativo


def usando_fallback_usuario() -> bool:
    """True quando a `data` foi para %LOCALAPPDATA% por falta de permissão."""
    if not getattr(sys, 'frozen', False):
        return False
    pasta = app_data_dir()
    try:
        return pasta.resolve() != (Path(sys.executable).resolve().parent / 'data').resolve()
    except OSError:
        return False


def data_dir() -> Path:
    """Pasta de dados efetiva, respeitando `ART_AGENT_DATA`."""
    escolhida = os.environ.get('ART_AGENT_DATA')
    caminho = Path(escolhida).expanduser() if escolhida else app_data_dir()
    caminho.mkdir(parents=True, exist_ok=True)
    return caminho


def _sub(nome: str) -> Path:
    pasta = data_dir() / nome
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def api_dir() -> Path:
    """APIs internas e as criadas pelo próprio Art."""
    return _sub('API')


def skills_dir() -> Path:
    return _sub('skills')


def cache_dir() -> Path:
    return _sub('cache')


def vendor_dir() -> Path:
    return _sub('vendor')


def navegador_dir() -> Path:
    return _sub('navegador')


def ferramentas_dir() -> Path:
    return _sub('ferramentas')


def voz_dir() -> Path:
    """Recursos de voz (script de reconhecimento, modelos, instruções)."""
    return _sub('voz')


def icone_path() -> Path:
    """Ícone do programa (bandeja do sistema, instalador e janela)."""
    return data_dir() / 'icon.ico'


def ensure_data_dirs() -> dict:
    """Cria todas as pastas de dados que o programa usa."""
    return {
        'data': data_dir(),
        'API': api_dir(),
        'skills': skills_dir(),
        'cache': cache_dir(),
        'vendor': vendor_dir(),
        'navegador': navegador_dir(),
        'ferramentas': ferramentas_dir(),
        'voz': voz_dir(),
    }


def semear_recursos() -> list:
    """Cria o conteúdo nativo de uma `data/` nova, a partir do backend.

    O executável **não carrega** `data/`: nem APIs/skills/memórias do usuário,
    nem `.venv`. Na primeira execução, `backend/nativas.py` materializa somente
    os recursos que são do programa (APIs nativas + ícone + textos) e todo o
    resto nasce vazio e novo. Nunca sobrescreve o que já existe.
    """
    try:
        from backend import nativas
        return nativas.materializar(data_dir())
    except Exception:  # noqa: BLE001 - sem pacote embutido, segue sem semear
        return []


def configurar_importacao() -> Path:
    """Deixa `data/API` importável e garante as pastas.

    Fica no fim do `sys.path` de propósito: um arquivo do usuário nunca deve
    sombrear a biblioteca padrão do Python.
    """
    ensure_data_dirs()
    semear_recursos()
    pasta = str(api_dir())
    if pasta not in sys.path:
        sys.path.append(pasta)
    return Path(pasta)


def caminho_exibicao(caminho: Path) -> str:
    """Caminho relativo bonito para mostrar na interface (`data/API/x.py`)."""
    try:
        return Path(caminho).resolve().relative_to(data_dir().resolve().parent).as_posix()
    except ValueError:
        return str(caminho)
