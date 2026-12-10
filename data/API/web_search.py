# -*- coding: utf-8 -*-
"""Pesquisa web automática do Art (API interna `web_search`).

A pesquisa é **automática e multi-rodada**: quem decide se pesquisa é o
backend (não há botão/modo na interface). O nível de esforço da conversa
(1 a 5) define quantas rodadas, fontes e páginas a pesquisa pode usar.

A implementação principal vive em ``backend/agente_web.py`` (HTTP puro em
`pesquisa_avancada`, com o Chromium entrando apenas para interagir quando uma
página exige login/captcha/cookies/JavaScript). Se o módulo novo não estiver
disponível, esta API cai para `pesquisa_avancada` para nunca quebrar.
"""

import pesquisa_avancada

# API interna: pesquisa resultados na web e extrai o texto das páginas.
API_PROMPT = {
    "rascunho": (
        "Pesquisa automática na internet em várias rodadas, guiada pelo esforço "
        "(1 a 5): cascata de motores (DuckDuckGo HTML/Lite, Bing, Mojeek, Brave, "
        "Searx e Wikipédia), leitura das páginas por HTTP puro, extração do texto "
        "principal, deduplicação por URL, limite por domínio e novas consultas "
        "derivadas das lacunas encontradas. O Chromium próprio só é aberto para "
        "interagir (aceitar cookies, fechar banner, rolar) quando a página exige."
    ),
    "como_ativar": (
        "É automática: o backend decide pesquisar quando o assunto pede. Também "
        "pode ser acionada via "
        '<art_actions>[{"type": "call_api", "name": "web_search", "function": '
        '"pesquisar", "args": {"query": "sua consulta"}}]</art_actions>. '
        "Use `nivel` (1-5) apenas quando quiser forçar o orçamento."
    ),
    "formato_resposta": (
        "Lista de objetos JSON: [{\"title\": \"...\", \"url\": \"https://...\", "
        "\"content\": \"texto extraído\", \"reach\": 0-100, "
        "\"error\": \"opcional\", \"rounds\": 2, \"confidence\": \"alta\"}]. "
        "O módulo também expõe ULTIMA_PESQUISA com {rounds, confidence, gaps, "
        "pages, searches, sources} da última execução."
    ),
    "como_interpretar": (
        "Use somente os trechos retornados em content e os links em url como "
        "evidência; cite as fontes relevantes, ignore páginas com error e "
        "sinalize qualquer lacuna ou incerteza sem inventar fatos. Se a lista "
        "vier vazia, é falha de ferramenta, não ausência de informação: relate "
        "a falha. `confidence` alta indica várias fontes de domínios distintos; "
        "`rounds` mostra quantas rodadas de pesquisa foram necessárias."
    ),
}

# Metadados da última execução (a lista em si continua compatível).
ULTIMA_PESQUISA = {}


def _paginas_de_avancado(resultado):
    paginas = []
    for item in resultado.get('resultados') or []:
        paginas.append({
            'title': item.get('titulo') or item.get('url') or '',
            'url': item.get('url') or '',
            'content': item.get('conteudo') or '',
            'reach': item.get('relevancia', 0),
            'error': item.get('erro'),
        })
    for falha in resultado.get('falhas') or []:
        paginas.append({'title': falha.get('url', ''), 'url': falha.get('url', ''),
                        'content': '', 'reach': 0, 'error': falha.get('erro')})
    return paginas


def _normalizar_nivel(nivel):
    try:
        numero = int(nivel)
    except (TypeError, ValueError):
        return 3
    return max(1, min(5, numero))


def pesquisar(query=None, nivel=3, consulta=None):
    """Pesquisa `query` e devolve a lista de páginas (título, url, texto).

    Cada página traz também ``rounds`` e ``confidence`` da execução, para a
    interface e a IA mostrarem o esforço gasto. A lista é compatível com o
    formato antigo ``[{title, url, content, reach, error}]``.
    """
    global ULTIMA_PESQUISA
    if query is None:
        query = consulta
    consulta = str(query or '').strip()
    nivel_n = _normalizar_nivel(nivel)
    if not consulta:
        ULTIMA_PESQUISA = {'rounds': 0, 'confidence': 'baixa', 'gaps': ['consulta vazia'],
                           'pages': 0, 'searches': 0, 'sources': 0}
        return []
    pacote = {}
    paginas = []
    try:
        from backend import agente_web
        pacote = agente_web.pesquisar(consulta, nivel=nivel_n)
        for fonte in pacote.get('fontes') or []:
            paginas.append({
                'title': fonte.get('title') or fonte.get('url') or '',
                'url': fonte.get('url') or '',
                'content': fonte.get('content') or '',
                'reach': fonte.get('reach') or fonte.get('relevance') or 0,
                'error': fonte.get('error') or None,
            })
    except Exception:  # noqa: BLE001 - fallback textual cobre a falha
        pacote = {}
        paginas = []
    if not paginas:
        # Fallback: pesquisa puramente textual (sem multi-rodada).
        try:
            resultado = pesquisa_avancada.pesquisar(
                consulta, max_fontes=max(3, nivel_n), timeout=12)
            paginas = _paginas_de_avancado(resultado)
            pacote = {
                'total_rodadas': 1,
                'confianca': resultado.get('confianca') or 'baixa',
                'lacunas': list(resultado.get('lacunas') or []),
                'paginas': int((resultado.get('diagnostico') or {}).get('urls_tentadas') or 0),
                'buscas': 1,
                'fontes': [],
            }
        except Exception:  # noqa: BLE001
            paginas = []
            pacote = {}
    rodadas = int(pacote.get('total_rodadas') or 0)
    confianca = pacote.get('confianca') or 'baixa'
    for pagina in paginas:
        pagina['rounds'] = rodadas
        pagina['confidence'] = confianca
    ULTIMA_PESQUISA = {
        'rounds': rodadas,
        'confidence': confianca,
        'gaps': list(pacote.get('lacunas') or []),
        'pages': int(pacote.get('paginas') or 0),
        'searches': int(pacote.get('buscas') or 0),
        'sources': len([p for p in paginas if not p.get('error')]),
        'level': nivel_n,
        'query': consulta,
    }
    return paginas
