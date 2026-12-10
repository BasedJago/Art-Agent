# -*- coding: utf-8 -*-
"""Instalação de dependências e programas sob permissão explícita do usuário.

Regra central: **nada é instalado sem o usuário aprovar**. Este módulo nunca
executa `pip`, `winget` ou um download por conta própria. Ele apenas:

1. registra uma *solicitação de permissão* legível (`solicitar`);
2. devolve essa solicitação para a interface mostrar a pergunta;
3. só executa o comando quando a interface chama `resolver(id, aprovado=True)`.

As bibliotecas Python vão para `data/vendor`, uma pasta privada do programa, em
vez de contaminar o ambiente do sistema. Isso mantém o app portátil e permite
reverter apagando uma única pasta.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from backend import paths

# ---------------------------------------------------------------------------
# Caminhos (centralizados em backend/paths.py)
# ---------------------------------------------------------------------------

# Garante data/, data/API, data/skills... e deixa data/API importável.
paths.configurar_importacao()

ROOT = paths.RAIZ
DATA = paths.data_dir()
VENDOR = paths.vendor_dir()              # bibliotecas Python instaladas pelo app
FERRAMENTAS = paths.ferramentas_dir()    # programas baixados pelo app
REGISTRO = DATA / 'dependencias.json'

# ---------------------------------------------------------------------------
# Estado interno
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_pedidos: dict = {}
_jobs: dict = {}


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def garantir_vendor_no_path() -> Path:
    """Cria `data/vendor` e o coloca no `sys.path` (idempotente).

    Também ativa o `site-packages` do sandbox `data/.venv`, onde as bibliotecas
    instaladas pelo Art passam a morar.
    """
    VENDOR.mkdir(parents=True, exist_ok=True)
    alvo = str(VENDOR)
    if alvo not in sys.path:
        sys.path.insert(0, alvo)
    try:
        from backend import sandbox
        sandbox.ativar_no_path()
    except Exception:  # noqa: BLE001 - sandbox é opcional até ser criado
        pass
    return VENDOR


def garantir_sandbox() -> dict:
    """Garante o Python sandbox em `data/.venv` (cria/baixa se necessário)."""
    try:
        from backend import sandbox
        return sandbox.garantir()
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': '{}: {}'.format(type(e).__name__, str(e)[:300])}


def _python_executavel():
    """Interpretador usado para instalar: SEMPRE o do sandbox data/.venv.

    Rodando do código-fonte, antes de o sandbox existir, aceita o Python atual
    (ele mesmo cria o venv). No executável congelado, só o do `.venv`.
    """
    try:
        from backend import sandbox
        py = sandbox.python_path()
        if py:
            return str(py)
    except Exception:  # noqa: BLE001
        pass
    if not getattr(sys, 'frozen', False):
        return sys.executable or shutil.which('python')
    return None


def _pip_disponivel() -> bool:
    python = _python_executavel()
    if not python:
        return False
    try:
        r = subprocess.run(
            [python, '-m', 'pip', '--version'],
            capture_output=True, text=True, timeout=25,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _internet_ok(timeout: float = 2.5) -> bool:
    for host, porta in (('pypi.org', 443), ('files.pythonhosted.org', 443)):
        try:
            with socket.create_connection((host, porta), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def _registro_ler() -> dict:
    try:
        dados = json.loads(REGISTRO.read_text(encoding='utf-8'))
        if not isinstance(dados, dict):
            raise ValueError('formato inválido')
        return dados
    except (OSError, ValueError):
        return {'pacotes': {}, 'programas': {}}


def _registro_gravar(dados: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRO.with_suffix('.tmp')
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, REGISTRO)


def _anotar_pacote(pacote: str, versao: str, status: str) -> None:
    with _lock:
        reg = _registro_ler()
        reg.setdefault('pacotes', {})[pacote] = {
            'versao': versao, 'status': status,
            'quando': time.strftime('%Y-%m-%d %H:%M:%S'),
        }
        _registro_gravar(reg)


# ---------------------------------------------------------------------------
# Verificação de módulos
# ---------------------------------------------------------------------------

def modulo_disponivel(nome: str) -> bool:
    """Diz se `nome` pode ser importado agora (sem importar de verdade)."""
    garantir_vendor_no_path()
    try:
        return importlib.util.find_spec(nome) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def versao_modulo(nome: str):
    if not modulo_disponivel(nome):
        return None
    try:
        mod = importlib.import_module(nome)
    except Exception:  # noqa: BLE001 - módulo quebrado não deve derrubar o app
        return None
    return getattr(mod, '__version__', None) or getattr(mod, 'VERSION', None)


# ---------------------------------------------------------------------------
# Solicitações de permissão
# ---------------------------------------------------------------------------

def _novo_id() -> str:
    return uuid.uuid4().hex[:12]


def solicitar(tipo: str, titulo: str, detalhe: str, alvo: str,
              comandos: list, lembrar_chave: str = '', env_extra=None) -> dict:
    """Registra um pedido de permissão e devolve o pedido criado.

    A execução só acontece depois de `resolver(..., aprovado=True)`.
    """
    pedido = {
        'id': _novo_id(),
        'tipo': tipo,
        'titulo': titulo,
        'detalhe': detalhe,
        'alvo': alvo,
        'comandos': comandos,
        'lembrar_chave': lembrar_chave,
        'env_extra': dict(env_extra or {}),
        'criado': time.time(),
        'status': 'pendente',
    }
    with _lock:
        _pedidos[pedido['id']] = pedido
    return dict(pedido)


def pedidos_pendentes() -> list:
    with _lock:
        return [dict(p) for p in _pedidos.values() if p['status'] == 'pendente']


def obter_pedido(pedido_id: str):
    with _lock:
        achado = _pedidos.get(pedido_id)
        return dict(achado) if achado else None


def cancelar(pedido_id: str) -> bool:
    with _lock:
        alvo = _pedidos.get(pedido_id)
        if not alvo or alvo['status'] != 'pendente':
            return False
        alvo['status'] = 'cancelado'
        return True


def resolver(pedido_id: str, aprovado: bool, lembrar: bool = False) -> dict:
    """Aprova ou recusa um pedido. Aprovado dispara a instalação em background."""
    with _lock:
        alvo = _pedidos.get(pedido_id)
        if not alvo:
            return {'ok': False, 'erro': 'Pedido não encontrado ou já expirou.'}
        if alvo['status'] != 'pendente':
            return {'ok': False, 'erro': 'Este pedido já foi respondido.', 'pedido': dict(alvo)}
        alvo['status'] = 'aprovado' if aprovado else 'recusado'
        alvo['respondido'] = time.time()
        chave = alvo.get('lembrar_chave') or ''
        dados = dict(alvo)

    if not aprovado:
        return {
            'ok': True, 'aprovado': False, 'pedido': dados,
            'mensagem': 'Instalação recusada. Nada foi alterado no computador.',
        }

    if lembrar and chave:
        _lembrar_permissao(chave, True)

    job_id = _novo_id()
    with _lock:
        _jobs[job_id] = {
            'id': job_id, 'status': 'rodando', 'etapa': 'Preparando...',
            'saida': [], 'criado': time.time(), 'alvo': dados['alvo'],
            'tipo': dados['tipo'], 'erro': '',
        }
    threading.Thread(
        target=_executar_pedido, args=(job_id, dados), daemon=True,
        name='install-' + job_id,
    ).start()
    return {
        'ok': True, 'aprovado': True, 'pedido': dados, 'job_id': job_id,
        'mensagem': 'Permissão concedida. Instalação iniciada.',
    }


def _lembrar_permissao(chave: str, valor: bool) -> None:
    """Guarda a escolha "lembrar" no config.ini (seção [permissoes])."""
    try:
        from backend import server
        server.salvar_permissao(chave, '1' if valor else '0')
    except Exception:  # noqa: BLE001 - preferência é opcional
        pass


def permissoes_lembradas() -> dict:
    try:
        from backend import server
        return server.ler_permissoes()
    except Exception:  # noqa: BLE001
        return {}


def _executar_pedido(job_id: str, dados: dict) -> None:
    def etapa(texto: str) -> None:
        with _lock:
            job = _jobs.get(job_id)
            if job:
                job['etapa'] = texto
                job['saida'].append({'quando': time.time(), 'texto': texto})

    env_extra = dados.get('env_extra') or {}
    try:
        for comando in dados['comandos']:
            etapa('Executando: ' + _resumir_comando(comando))
            saida = _rodar(comando, etapa, env_extra)
            if dados['tipo'] == 'pip':
                _anotar_pacote(dados['alvo'], 'instalado', 'ok')
            elif dados['tipo'] == 'programa':
                with _lock:
                    reg = _registro_ler()
                    reg.setdefault('programas', {})[dados['alvo']] = {
                        'status': 'ok',
                        'quando': time.strftime('%Y-%m-%d %H:%M:%S'),
                    }
                    _registro_gravar(reg)
            with _lock:
                job = _jobs.get(job_id)
                if job:
                    job['saida'].append({'quando': time.time(), 'texto': saida[-1500:]})
        with _lock:
            job = _jobs.get(job_id)
            if job:
                job['status'] = 'ok'
                job['etapa'] = 'Concluído.'
        importlib.invalidate_caches()
        try:
            from backend import sandbox
            sandbox.ativar_no_path()
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001 - precisa reportar qualquer falha
        with _lock:
            job = _jobs.get(job_id)
            if job:
                job['status'] = 'erro'
                job['erro'] = str(exc)[:800]
                job['etapa'] = 'Falhou: ' + str(exc)[:200]


def _resumir_comando(comando) -> str:
    partes = []
    for item in comando:
        texto = str(item)
        if len(texto) > 70:
            texto = '…' + texto[-60:]
        partes.append(texto)
    return ' '.join(partes)


def _rodar(comando, etapa, env_extra=None) -> str:
    env = dict(os.environ)
    env.update({str(k): str(v) for k, v in (env_extra or {}).items()})
    garantir_vendor_no_path()
    caminhos = [str(VENDOR)]
    try:
        from backend import sandbox
        pasta = sandbox.site_packages()
        if pasta:
            caminhos.insert(0, str(pasta))
        if sandbox.pronto():
            env['VIRTUAL_ENV'] = str(sandbox.venv_dir())
            env['PATH'] = str(sandbox.venv_dir() / 'Scripts') + os.pathsep + env.get('PATH', '')
    except Exception:  # noqa: BLE001
        pass
    env['PYTHONPATH'] = os.pathsep.join(caminhos) + (
        os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env['PYTHONIOENCODING'] = 'utf-8'
    env.setdefault('PIP_DISABLE_PIP_VERSION_CHECK', '1')
    # cwd neutro (data/): no .exe, usar o diretório do bundle como cwd faria o
    # Python do sandbox importar pacotes parciais extraídos de _MEIPASS.
    try:
        DATA.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    proc = subprocess.Popen(
        list(comando), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding='utf-8', errors='replace', env=env, cwd=str(DATA),
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    linhas = []
    assert proc.stdout is not None
    for linha in proc.stdout:
        limpa = linha.rstrip()
        if limpa:
            linhas.append(limpa)
            etapa(limpa[:200])
    codigo = proc.wait(timeout=1800)
    if codigo != 0:
        raise RuntimeError('comando terminou com código {}: {}'.format(
            codigo, ' '.join(linhas[-4:])[:400]))
    return '\n'.join(linhas)


def job(job_id: str):
    with _lock:
        achado = _jobs.get(job_id)
        return dict(achado) if achado else None


# ---------------------------------------------------------------------------
# Instalação de bibliotecas Python
# ---------------------------------------------------------------------------

_NOME_PACOTE_OK = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.=[]<>,~!+')


def _pacote_valido(pacote: str) -> bool:
    return bool(pacote) and len(pacote) <= 120 and all(c in _NOME_PACOTE_OK for c in pacote)


def _comando_pip(python: str, pacote: str) -> list:
    """Instala direto no sandbox data/.venv (sem tocar no Python do sistema)."""
    return [
        python, '-m', 'pip', 'install', '--upgrade', '--no-input',
        '--disable-pip-version-check', pacote,
    ]


def instalar_pacote(pacote: str, motivo: str = '', confirmado=None) -> dict:
    """Pede permissão (ou instala, se `confirmado=True`) para um pacote pip.

    A biblioteca vai para o Python sandbox `data/.venv`. No `.exe`, se ainda não
    houver sandbox, o Art baixa um Python portátil para dentro de `data/.venv`
    na primeira vez (sem instalar nada na máquina).
    """
    pacote = (pacote or '').strip()
    if not _pacote_valido(pacote):
        return {'ok': False, 'status': 'invalido', 'erro': 'Nome de pacote inválido.'}

    preparo = garantir_sandbox()
    if not preparo.get('ok'):
        return {
            'ok': False,
            'status': 'sandbox',
            'erro': preparo.get('erro') or 'Não foi possível preparar o Python sandbox.',
            'sandbox': preparo.get('estado'),
        }

    python = _python_executavel()
    if not python:
        return {
            'ok': False, 'status': 'indisponivel',
            'erro': 'O Python sandbox de data/.venv não está disponível.',
        }
    if not _pip_disponivel():
        return {'ok': False, 'status': 'indisponivel',
                'erro': 'pip não está disponível no sandbox data/.venv.'}
    if not _internet_ok():
        return {'ok': False, 'status': 'sem_internet',
                'erro': 'Sem conexão com o PyPI para baixar o pacote.'}

    garantir_vendor_no_path()
    comando = _comando_pip(python, pacote)
    detalhe = (
        'O Art precisa baixar a biblioteca Python "{pacote}" para uma API funcionar.\n'
        'Ela será instalada apenas no Python sandbox do programa (data/.venv), sem '
        'instalar nada no Python do sistema nem no Windows. Você pode apagar essa '
        'pasta a qualquer momento para desfazer.'
    ).format(pacote=pacote)
    if motivo:
        detalhe += '\n\nMotivo: ' + motivo

    if confirmado:
        job_id = _novo_id()
        with _lock:
            _jobs[job_id] = {
                'id': job_id, 'status': 'rodando', 'etapa': 'Iniciando pip...',
                'saida': [], 'criado': time.time(), 'alvo': pacote, 'tipo': 'pip', 'erro': '',
            }
        threading.Thread(
            target=_executar_pedido, daemon=True, name='pip-' + job_id,
            args=(job_id, {'tipo': 'pip', 'alvo': pacote, 'comandos': [comando]}),
        ).start()
        return {'ok': True, 'status': 'instalando', 'job_id': job_id}

    pedido = solicitar(
        tipo='pip',
        titulo='Instalar biblioteca Python: ' + pacote,
        detalhe=detalhe,
        alvo=pacote,
        comandos=[comando],
        lembrar_chave='pip_' + pacote.split('=')[0].split('>')[0].split('<')[0].strip(),
    )
    return {
        'ok': False, 'status': 'permissao_pendente', 'pedido': pedido,
        'mensagem': 'Preciso da sua permissão para instalar "{}".'.format(pacote),
    }


def garantir_modulo(modulo: str, pacote=None, motivo: str = '', confirmado=None) -> dict:
    """Junta `modulo_disponivel` + `instalar_pacote` num passo só."""
    if modulo_disponivel(modulo):
        return {'ok': True, 'status': 'disponivel', 'modulo': modulo,
                'versao': versao_modulo(modulo)}
    return instalar_pacote(pacote or modulo, motivo=motivo, confirmado=confirmado)


# ---------------------------------------------------------------------------
# Instalação de programas externos
# ---------------------------------------------------------------------------

def _gerenciador():
    if shutil.which('winget'):
        return 'winget', ['winget', 'install', '--id', '{alvo}', '--silent',
                          '--accept-package-agreements', '--accept-source-agreements']
    if shutil.which('choco'):
        return 'choco', ['choco', 'install', '{alvo}', '-y']
    if shutil.which('scoop'):
        return 'scoop', ['scoop', 'install', '{alvo}']
    return None


def instalar_programa(nome: str, motivo: str = '', confirmado=None) -> dict:
    """Propõe instalar um programa do sistema (winget/choco/scoop) com permissão."""
    nome = (nome or '').strip()
    if not nome:
        return {'ok': False, 'status': 'invalido', 'erro': 'Informe o nome do programa.'}
    achado = _gerenciador()
    if not achado:
        return {
            'ok': False, 'status': 'indisponivel',
            'erro': 'Nenhum gerenciador de programas (winget, choco ou scoop) encontrado.',
        }
    gerenciador, modelo = achado
    comando = [parte.replace('{alvo}', nome) for parte in modelo]
    detalhe = (
        'O Art quer instalar o programa "{nome}" usando o {ger}. '
        'Isso altera o seu computador de verdade e pode levar alguns minutos de download. '
        'Você pode recusar sem prejuízo para o restante do app.'
    ).format(nome=nome, ger=gerenciador)
    if motivo:
        detalhe += '\n\nMotivo: ' + motivo

    if confirmado:
        job_id = _novo_id()
        with _lock:
            _jobs[job_id] = {
                'id': job_id, 'status': 'rodando',
                'etapa': 'Iniciando ' + gerenciador + '...',
                'saida': [], 'criado': time.time(), 'alvo': nome,
                'tipo': 'programa', 'erro': '',
            }
        threading.Thread(
            target=_executar_pedido, daemon=True, name='prog-' + job_id,
            args=(job_id, {'tipo': 'programa', 'alvo': nome, 'comandos': [comando]}),
        ).start()
        return {'ok': True, 'status': 'instalando', 'job_id': job_id}

    pedido = solicitar(
        tipo='programa',
        titulo='Instalar programa no computador: ' + nome,
        detalhe=detalhe,
        alvo=nome,
        comandos=[comando],
        lembrar_chave='programa_' + nome,
    )
    return {'ok': False, 'status': 'permissao_pendente', 'pedido': pedido,
            'mensagem': 'Preciso da sua permissão para instalar "{}".'.format(nome)}


def registrar_programa_portatil(nome: str, origem: str, motivo: str = '',
                                confirmado=None) -> dict:
    """Baixa um executável portátil para dentro de `data/ferramentas`."""
    nome = (nome or '').strip()
    if not origem.lower().startswith(('https://', 'http://')):
        return {'ok': False, 'status': 'invalido', 'erro': 'A origem deve ser uma URL http(s).'}
    destino = FERRAMENTAS / (nome or 'programa')
    detalhe = (
        'O Art quer baixar "{nome}" de {origem} e guardar em data/ferramentas. '
        'Nada é instalado no sistema; o arquivo fica só na pasta do programa.'
    ).format(nome=nome, origem=origem)
    if motivo:
        detalhe += '\n\nMotivo: ' + motivo

    if confirmado:
        job_id = _novo_id()
        with _lock:
            _jobs[job_id] = {
                'id': job_id, 'status': 'rodando', 'etapa': 'Baixando...',
                'saida': [], 'criado': time.time(), 'alvo': nome,
                'tipo': 'download', 'erro': '',
            }
        threading.Thread(
            target=_baixar_arquivo, daemon=True, name='dl-' + job_id,
            args=(job_id, origem, destino),
        ).start()
        return {'ok': True, 'status': 'baixando', 'job_id': job_id}

    pedido = solicitar(
        tipo='download', titulo='Baixar programa portátil: ' + nome,
        detalhe=detalhe, alvo=nome,
        comandos=[['download', origem, '->', str(destino)]],
        lembrar_chave='download_' + nome,
    )
    return {'ok': False, 'status': 'permissao_pendente', 'pedido': pedido}


def _baixar_arquivo(job_id: str, origem: str, destino: Path) -> None:
    import urllib.request

    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            job = _jobs.get(job_id)
            if job:
                job['etapa'] = 'Baixando ' + origem
        with urllib.request.urlopen(origem, timeout=120) as resposta, destino.open('wb') as saida:
            shutil.copyfileobj(resposta, saida)
        with _lock:
            job = _jobs.get(job_id)
            if job:
                job['status'] = 'ok'
                job['etapa'] = 'Salvo em ' + str(destino)
                job['saida'].append({'quando': time.time(), 'texto': str(destino)})
    except Exception as exc:  # noqa: BLE001
        with _lock:
            job = _jobs.get(job_id)
            if job:
                job['status'] = 'erro'
                job['erro'] = str(exc)[:600]
                job['etapa'] = 'Falhou: ' + str(exc)[:200]


# ---------------------------------------------------------------------------
# Diagnóstico usado pela interface
# ---------------------------------------------------------------------------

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


def ambiente() -> dict:
    """Retrato do ambiente: Python sandbox, pip, internet, pastas e dependências."""
    garantir_vendor_no_path()
    python = _python_executavel()
    try:
        from backend import sandbox
        info_sandbox = sandbox.estado()
    except Exception as e:  # noqa: BLE001
        info_sandbox = {'pronto': False, 'erro': str(e)[:200]}
    return {
        'python': {
            'executavel': python or '',
            'versao': sys.version.split()[0],
            'congelado': bool(getattr(sys, 'frozen', False)),
        },
        'sandbox': info_sandbox,
        'pip': _pip_disponivel(),
        'internet': _internet_ok(),
        'vendor': {
            'caminho': str(VENDOR),
            'existe': VENDOR.exists(),
            'tamanho_mb': _tamanho_mb(VENDOR),
        },
        'ferramentas': {'caminho': str(FERRAMENTAS), 'existe': FERRAMENTAS.exists()},
        'dados': {
            'caminho': str(paths.data_dir()),
            'fallback_usuario': paths.usando_fallback_usuario(),
        },
        'navegador_em': str(DATA / 'navegador'),
        'pacotes': _registro_ler().get('pacotes', {}),
        'gerenciador_programas': (_gerenciador() or [None])[0],
        'modulos': {
            'playwright': modulo_disponivel('playwright'),
            'trafilatura': modulo_disponivel('trafilatura'),
            'lxml': modulo_disponivel('lxml'),
            'bs4': modulo_disponivel('bs4'),
            'markdownify': modulo_disponivel('markdownify'),
        },
    }


def resumo_instalacoes() -> dict:
    with _lock:
        return {
            'pendentes': [dict(p) for p in _pedidos.values() if p['status'] == 'pendente'],
            'respondidos': [dict(p) for p in _pedidos.values() if p['status'] != 'pendente'][-20:],
            'jobs': list(_jobs.values())[-20:],
        }


def limpar_vendor() -> dict:
    """Remove as bibliotecas instaladas em data/vendor (reversível)."""
    liberado = _tamanho_mb(VENDOR)
    removidos = 0
    if VENDOR.exists():
        for item in VENDOR.iterdir():
            try:
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink()
                removidos += 1
            except OSError:
                continue
        try:
            if not any(VENDOR.iterdir()):
                VENDOR.rmdir()
        except OSError:
            pass
    alvo = str(VENDOR)
    while alvo in sys.path:
        sys.path.remove(alvo)
    importlib.invalidate_caches()
    return {
        'ok': True,
        'liberado_mb': liberado,
        'itens_removidos': removidos,
        'mensagem': 'Bibliotecas instaladas removidas. O Art pedirá novamente se precisar.',
    }


def limpar_sandbox() -> dict:
    """Apaga o Python sandbox `data/.venv` (inclusive o portátil baixado)."""
    try:
        from backend import sandbox
        resultado = sandbox.limpar()
        resultado['mensagem'] = (
            'Python sandbox removido. Na próxima instalação o Art recria o .venv.')
        return resultado
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'erro': str(e)[:300]}


def preparar_sandbox() -> dict:
    """Cria/baixa o Python sandbox sob demanda (usado pela interface)."""
    preparo = garantir_sandbox()
    if preparo.get('ok'):
        preparo['mensagem'] = (
            'Python sandbox pronto em data/.venv'
            + (' (criado agora)' if preparo.get('recem_criado') else '')
            + '.')
    return preparo
