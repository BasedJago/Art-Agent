# -*- coding: utf-8 -*-
"""Serviço de pesquisa do Art: cache, navegador próprio e arquivos .md temporários.

O fluxo é o mesmo que o Art executa ao responder com "Pesquisa na web":

1. descobrir links (cascata de motores, com Chromium como reforço);
2. baixar cada página e extrair o artigo principal;
3. gravar cada artigo como `.md` temporário (é o formato mais barato em tokens);
4. montar o contexto final para a IA;
5. **apagar** os temporários — nada de lixo acumulado.

Os arquivos existem só durante a resposta. `pesquisar_e_contextualizar` sempre
limpa no `finally`, mesmo quando algo falha no meio.
"""

from __future__ import annotations

import re
import shutil
import threading
import time
from pathlib import Path

from backend import navegador, paths

# As APIs vivem em data/API, que já está no sys.path (backend/paths.py).
import pesquisa_avancada  # noqa: E402

TEMP_PESQUISA = paths.cache_dir() / 'pesquisa'

_TTL_CACHE = 600.0
_MAX_CACHE = 40
_cache: dict = {}
_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def _chave(consulta, max_fontes, usar_navegador):
    return (consulta.strip().lower(), int(max_fontes), bool(usar_navegador))


def _cache_obter(chave):
    with _lock:
        item = _cache.get(chave)
        if not item:
            return None
        quando, valor = item
        if time.time() - quando > _TTL_CACHE:
            _cache.pop(chave, None)
            return None
        return valor


def _cache_guardar(chave, valor):
    with _lock:
        if len(_cache) >= _MAX_CACHE:
            mais_antigo = min(_cache.items(), key=lambda par: par[1][0])[0]
            _cache.pop(mais_antigo, None)
        _cache[chave] = (time.time(), valor)


def limpar_cache() -> None:
    with _lock:
        _cache.clear()


# ---------------------------------------------------------------------------
# Apoio ao navegador
# ---------------------------------------------------------------------------

def _registrar_atividade(atividade, url, quadros, ao_capturar=None):
    """Acumula o que o Chromium fez, para a interface mostrar dentro do chat."""
    if atividade is None:
        return
    quadros = list(quadros or [])
    atividade['url'] = url or atividade.get('url') or ''
    lista = atividade.setdefault('quadros', [])
    lista.extend(quadros)
    if len(lista) > 10:
        del lista[:-10]
    atividade['paginas'] = int(atividade.get('paginas') or 0) + 1
    atividade['atualizado'] = time.time()
    atividade['ativo'] = True
    if ao_capturar:
        try:
            ao_capturar(atividade)
        except Exception:  # noqa: BLE001 - aviso de progresso é opcional
            pass


def _renderizar(url: str, timeout: int = 25, atividade=None, rotulo: str = '',
                ao_capturar=None):
    """Renderiza uma URL e devolve o HTML; registra os quadros para a interface."""
    if not navegador.pronto():
        return None
    try:
        dados = navegador.renderizar_com_captura(url, timeout=timeout, rotulo=rotulo)
    except Exception:  # noqa: BLE001 - o modo leve cobre a falha
        return None
    _registrar_atividade(atividade, url, dados.get('quadros'), ao_capturar)
    return dados.get('html')


def _motor_de_pesquisa_js(_descoberta):
    """Último recurso: abrir um buscador de verdade no Chromium."""
    import urllib.parse
    consulta = (_descoberta or {}).get('consulta') or ''
    if not consulta:
        return ''
    return urllib.parse.quote_plus(consulta)


_URLS_ENGINE_JS = {
    'bing': 'https://www.bing.com/search?q={q}',
    'ddg': 'https://html.duckduckgo.com/html/?q={q}',
    'brave': 'https://search.brave.com/search?q={q}',
}


def _pagina_inicial_renderizada(_descoberta, atividade=None, ao_capturar=None):
    """Renderiza um motor no Chromium e devolve o HTML dos resultados."""
    if not navegador.pronto():
        return ''
    consulta = _motor_de_pesquisa_js(_descoberta)
    if not consulta:
        return ''
    for nome in ('bing', 'ddg', 'brave'):
        endereco = _URLS_ENGINE_JS[nome].format(q=consulta)
        html_texto = _renderizar(endereco, timeout=25, atividade=atividade,
                                 rotulo='buscando por ' + str((_descoberta or {}).get('consulta') or '')[:60],
                                 ao_capturar=ao_capturar)
        if html_texto:
            return html_texto
    return ''


# ---------------------------------------------------------------------------
# Arquivos .md temporários
# ---------------------------------------------------------------------------

def _slug(texto: str, limite: int = 40) -> str:
    limpo = re.sub(r'[^a-zA-Z0-9]+', '-', (texto or '')).strip('-').lower()
    return (limpo or 'fonte')[:limite]


def escrever_markdowns(resultado: dict) -> list:
    """Grava cada fonte como .md temporário e devolve os caminhos."""
    TEMP_PESQUISA.mkdir(parents=True, exist_ok=True)
    arquivos = []
    for indice, item in enumerate((resultado or {}).get('resultados') or [], start=1):
        corpo = item.get('markdown') or ''
        if not corpo:
            titulo = item.get('titulo') or ''
            partes = []
            if titulo:
                partes.append('# ' + titulo.strip())
            if item.get('url'):
                partes.append('Fonte: ' + item['url'])
            partes.append(item.get('conteudo') or '')
            corpo = '\n\n'.join(partes)
        if not corpo.strip():
            continue
        nome = '{:02d}-{}.md'.format(indice, _slug(item.get('dominio') or item.get('titulo') or 'fonte'))
        caminho = TEMP_PESQUISA / nome
        try:
            caminho.write_text(corpo, encoding='utf-8')
            arquivos.append(str(caminho))
        except OSError:
            continue
    return arquivos


def limpar_temporarios() -> int:
    """Apaga os .md temporários da pesquisa. Devolve quantos arquivos sumiram."""
    if not TEMP_PESQUISA.exists():
        return 0
    removidos = 0
    for item in TEMP_PESQUISA.glob('*.md'):
        try:
            item.unlink()
            removidos += 1
        except OSError:
            continue
    try:
        if not any(TEMP_PESQUISA.iterdir()):
            shutil.rmtree(TEMP_PESQUISA, ignore_errors=True)
    except OSError:
        pass
    return removidos


# ---------------------------------------------------------------------------
# Contexto para a IA
# ---------------------------------------------------------------------------

def montar_contexto(resultado: dict, max_chars: int = 16000) -> str:
    """Monta o bloco de contexto citável a partir do resultado da pesquisa."""
    resultado = resultado or {}
    fontes = [r for r in (resultado.get('resultados') or []) if not r.get('erro')]
    if not fontes:
        diagnostico = resultado.get('diagnostico') or {}
        motores = ', '.join(
            '{}={}'.format(e.get('motor'), e.get('status'))
            for e in (diagnostico.get('engines') or [])
        ) or 'nenhum'
        return (
            '[PESQUISA SEM RESULTADO]\n'
            'Nenhuma página pôde ser lida. Motores consultados: {}. Status: {}.\n'
            'Não invente fatos: diga que a pesquisa falhou e ofereça responder com '
            'conhecimento próprio, deixando claro que não foi verificado.'
        ).format(motores, resultado.get('status') or 'vazio')

    blocos = ['[CONTEXTO DE PESQUISA — use como única fonte de fatos externos]']
    usado = 0
    for indice, item in enumerate(fontes, start=1):
        espaco = max_chars - usado
        if espaco <= 300:
            break
        texto = item.get('markdown') or item.get('conteudo') or ''
        texto = texto[:espaco]
        usado += len(texto)
        blocos.append('\n### Fonte {n}: {titulo}\nURL: {url}\nRelevância estimada: {rel}/100\n\n{texto}'.format(
            n=indice,
            titulo=(item.get('titulo') or item.get('url') or '?)')[:200],
            url=item.get('url') or '',
            rel=item.get('relevancia', 0),
            texto=texto,
        ))
    confianca = resultado.get('confianca') or 'baixa'
    lacunas = resultado.get('lacunas') or []
    blocos.append('\n[CONFIABILIDADE DA PESQUISA]')
    blocos.append('Nível: {}. Fontes utilizáveis: {}.'.format(confianca, len(fontes)))
    if lacunas:
        blocos.append('Lacunas: ' + '; '.join(lacunas) + '.')
    blocos.append('Cite as URLs acima. Se algo não estiver no contexto, diga que não encontrou.')
    return '\n'.join(blocos)


def montar_fontes(resultado: dict) -> list:
    """Lista enxuta de fontes para a interface (título, url, trecho)."""
    fontes = []
    for item in (resultado or {}).get('resultados') or []:
        if item.get('erro'):
            continue
        texto = item.get('conteudo') or ''
        fontes.append({
            'title': (item.get('titulo') or item.get('url') or '')[:240],
            'url': item.get('url') or '',
            'content': texto[:1200],
            'chars': item.get('chars', len(texto)),
            'relevance': item.get('relevancia', 0),
            'rendered': bool(item.get('renderizado')),
            'error': '',
        })
    return fontes


# ---------------------------------------------------------------------------
# Entrada principal
# ---------------------------------------------------------------------------

def pesquisar(consulta, max_fontes=5, max_chars_por_fonte=4500, max_chars_total=18000,
              timeout=12, usar_navegador=True, usar_cache=True, motores=None,
              atividade=None, ao_capturar=None) -> dict:
    """Pesquisa com cache e Chromium opcional. Devolve o dicionário completo.

    `atividade` é um dicionário opcional preenchido com os quadros do navegador;
    `ao_capturar` é chamado a cada quadro novo, para a interface atualizar ao vivo.
    """
    consulta = (consulta or '').strip()
    if not consulta:
        return pesquisa_avancada.pesquisar('')
    chave = _chave(consulta, max_fontes, usar_navegador)
    if usar_cache:
        guardado = _cache_obter(chave)
        if guardado is not None:
            saida = dict(guardado)
            diagnostico = dict(saida.get('diagnostico') or {})
            diagnostico['cache_hit'] = True
            saida['diagnostico'] = diagnostico
            return saida

    def ao_render(url, timeout=25, rotulo=''):
        return _renderizar(url, timeout=timeout, atividade=atividade,
                           rotulo=rotulo or 'abrindo página', ao_capturar=ao_capturar)

    def pagina_js(descoberta):
        return _pagina_inicial_renderizada(descoberta, atividade=atividade,
                                           ao_capturar=ao_capturar)

    resultado = pesquisa_avancada.pesquisar(
        consulta,
        max_fontes=max_fontes,
        max_chars_por_fonte=max_chars_por_fonte,
        max_chars_total=max_chars_total,
        timeout=timeout,
        motores=motores,
        usar_cache=False,
        renderizar=ao_render if usar_navegador else None,
        pagina_inicial=pagina_js if usar_navegador else None,
    )
    if usar_cache and resultado.get('total_fontes'):
        _cache_guardar(chave, resultado)
    return resultado


def _resultado_de_autonomo(autonomo: dict, max_chars_total: int = 16000) -> dict:
    """Converte a saída de `agente_web.pesquisar` no formato antigo do app."""
    fontes = list((autonomo or {}).get('fontes') or [])
    resultados, chars = [], 0
    for fonte in fontes:
        if chars >= max_chars_total:
            break
        limite = max(0, int(max_chars_total) - chars)
        if limite <= 200:
            break
        conteudo = str(fonte.get('content') or '')[:limite]
        chars += len(conteudo)
        resultados.append({
            'titulo': fonte.get('title') or fonte.get('url') or '',
            'url': fonte.get('url') or '',
            'dominio': fonte.get('domain') or '',
            'conteudo': conteudo,
            'markdown': conteudo,
            'chars': len(conteudo),
            'relevancia': int(fonte.get('reach') or fonte.get('relevance') or 0),
            'renderizado': bool(fonte.get('rendered')),
            'erro': None,
        })
    diagnostico_auto = (autonomo or {}).get('diagnostico') or {}
    engines, motor_usado = [], None
    for rodada in diagnostico_auto.get('engines') or []:
        for engine in rodada.get('engines') or []:
            engines.append(engine)
            if motor_usado is None and engine.get('status') == 'ok':
                motor_usado = engine.get('motor')
    return {
        'consulta': (autonomo or {}).get('consulta') or '',
        'resultados': resultados,
        'falhas': [],
        'total_fontes': len(resultados),
        'chars_totais': chars,
        'truncado': len(fontes) > len(resultados),
        'confianca': (autonomo or {}).get('confianca') or 'baixa',
        'lacunas': list((autonomo or {}).get('lacunas') or []),
        'diagnostico': {
            'engines': engines,
            'motor_usado': motor_usado,
            'urls_tentadas': int((autonomo or {}).get('paginas') or 0),
            'urls_falhas': 0,
            'renderizadas': int((autonomo or {}).get('total_interacoes')
                                or len((autonomo or {}).get('interacoes') or [])),
            'cache_hit': bool(diagnostico_auto.get('cache_hit')),
            'rodadas': int((autonomo or {}).get('total_rodadas') or 0),
            'paginas': int((autonomo or {}).get('paginas') or 0),
            'buscas': int((autonomo or {}).get('buscas') or 0),
            'autonomo': {
                'nivel': diagnostico_auto.get('nivel'),
                'orcamento': diagnostico_auto.get('orcamento'),
                'consultas': diagnostico_auto.get('consultas'),
                'avisos': diagnostico_auto.get('avisos'),
            },
        },
        'status': (autonomo or {}).get('status') or 'vazio',
        'erro': None,
    }


def pesquisar_autonomo(consulta, nivel=3, historico=None, gerar_consultas=None,
                       atividade=None, ao_capturar=None, ao_progresso=None,
                       timeout=12, usar_cache=True) -> dict:
    """Pesquisa autônoma multi-rodada, com cache por (consulta, nível).

    Delega a `backend.agente_web.pesquisar` — que usa HTTP puro e só abre o
    Chromium para interagir quando a página exige (login/captcha/cookies/JS).
    """
    from backend import agente_web  # import tardio: evita ciclo de importação

    consulta = ' '.join(str(consulta or '').split())
    try:
        nivel_n = int(nivel)
    except (TypeError, ValueError):
        nivel_n = 3
    nivel_n = max(1, min(5, nivel_n))
    chave = ('autonomo', consulta.lower(), nivel_n)
    if usar_cache:
        guardado = _cache_obter(chave)
        if guardado is not None:
            saida = dict(guardado)
            diagnostico = dict(saida.get('diagnostico') or {})
            diagnostico['cache_hit'] = True
            saida['diagnostico'] = diagnostico
            return saida
    resultado = agente_web.pesquisar(
        consulta,
        nivel=nivel_n,
        historico=historico,
        gerar_consultas=gerar_consultas,
        permitir_interacao=True,
        atividade=atividade,
        ao_capturar=ao_capturar,
        ao_progresso=ao_progresso,
        timeout=timeout,
    )
    if usar_cache and resultado.get('fontes'):
        _cache_guardar(chave, resultado)
    return resultado


def pesquisar_e_contextualizar(consulta, max_fontes=5, max_chars_total=16000,
                               usar_navegador=True, guardar_markdown=True, timeout=12,
                               atividade=None, ao_capturar=None, nivel=3,
                               historico=None, gerar_consultas=None,
                               ao_progresso=None) -> dict:
    """Pesquisa, grava .md temporários, monta o contexto e apaga os arquivos.

    Com ``usar_navegador=True`` delega à pesquisa autônoma (`agente_web`):
    páginas comuns continuam sendo lidas por HTTP puro e o Chromium só entra
    para interagir quando a página exige. ``usar_navegador=False`` mantém o
    caminho estritamente textual antigo (sem navegador nenhum).
    """
    inicio = time.time()
    atividade = atividade if atividade is not None else {}
    atividade.setdefault('quadros', [])
    atividade['consulta'] = consulta

    autonomo = {}
    if usar_navegador:
        atividade['ativo'] = True
        autonomo = pesquisar_autonomo(
            consulta,
            nivel=nivel,
            historico=historico,
            gerar_consultas=gerar_consultas,
            atividade=atividade,
            ao_capturar=ao_capturar,
            ao_progresso=ao_progresso,
            timeout=timeout,
        )
        atividade['ativo'] = False
        resultado = _resultado_de_autonomo(autonomo, max_chars_total)
        contexto = autonomo.get('contexto') or montar_contexto(resultado, max_chars_total)
    else:
        atividade['ativo'] = False
        resultado = pesquisar(
            consulta,
            max_fontes=max_fontes,
            max_chars_total=max_chars_total,
            timeout=timeout,
            usar_navegador=False,
            atividade=atividade,
            ao_capturar=ao_capturar,
        )
        contexto = montar_contexto(resultado, max_chars_total)

    arquivos = []
    if guardar_markdown and resultado.get('total_fontes'):
        arquivos = escrever_markdowns(resultado)
    removidos = 0
    if arquivos:
        removidos = limpar_temporarios()
    capturas = list(autonomo.get('capturas') or []) if autonomo else []
    return {
        'resultado': resultado,
        'contexto': contexto,
        'fontes': montar_fontes(resultado),
        'arquivos_md': len(arquivos),
        'arquivos_limpos': removidos,
        'segundos': round(time.time() - inicio, 2),
        'navegador_usado': bool(autonomo.get('interacoes')) if autonomo
        else bool((resultado.get('diagnostico') or {}).get('renderizadas')),
        'navegador_atividade': atividade if atividade.get('quadros') else {},
        'autonomo': autonomo,
        'interacoes': (int(autonomo.get('total_interacoes') or 0)
                       or len(autonomo.get('interacoes') or [])) if autonomo else 0,
        'capturas': capturas,
        'pesquisa': {
            'total_fontes': resultado.get('total_fontes', 0),
            'rodadas': int(autonomo.get('total_rodadas') or 0) if autonomo else 1,
            'paginas': int(autonomo.get('paginas') or 0) if autonomo else 0,
            'buscas': int(autonomo.get('buscas') or 0) if autonomo else 0,
            'confianca': resultado.get('confianca') or 'baixa',
            'lacunas': list(resultado.get('lacunas') or []),
        },
    }


def diagnostico() -> dict:
    """Estado resumido da pesquisa para a interface."""
    return {
        'navegador': navegador.info(),
        'motores': list(pesquisa_avancada._MOTORES),
        'cache_itens': len(_cache),
        'temporarios': len(list(TEMP_PESQUISA.glob('*.md'))) if TEMP_PESQUISA.exists() else 0,
        'temporarios_em': str(TEMP_PESQUISA),
    }
